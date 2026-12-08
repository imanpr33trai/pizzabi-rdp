#!/usr/bin/env python3
"""Dispatch-only Level 2 canary scenarios using the real repository helpers."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
import tarfile
from pathlib import Path

from canary_common import (
    CanaryError, REPO, SCRIPTS, SeedState, archive_members, artifact_name,
    build_manifest, carry_forward, digest, enforce_coverage, restore_snapshot,
    run, seed_state, stage_archive,
)

SCENARIOS = (
    "restore-in-place", "quiesce-and-snapshot", "opencode-integrity",
    "carry-forward", "hermes-exclusion", "flags-off-regression",
)


class Checks:
    def __init__(self, scenario: str, summary: Path | None):
        self.scenario = scenario
        self.summary = summary
        self.rows: list[tuple[str, str, str]] = []

    def check(self, name: str, function) -> bool:
        try:
            detail = function()
            self.rows.append((name, "PASS", str(detail or "ok")))
            return True
        except Exception as error:
            self.rows.append((name, "FAIL", f"{type(error).__name__}: {error}"))
            traceback.print_exc()
            return False

    def require(self, condition: bool, message: str) -> None:
        if not condition:
            raise CanaryError(message)

    def finish(self, started: float) -> int:
        lines = [
            f"## Level 2 real-script canary: `{self.scenario}`", "",
            "| Check | Result | Evidence |", "|---|---|---|",
        ]
        lines += [f"| {name} | **{result}** | {detail.replace('|', '/')} |"
                  for name, result, detail in self.rows]
        failed = [name for name, result, _ in self.rows if result == "FAIL"]
        lines += ["", f"Elapsed: {time.monotonic() - started:.1f}s", ""]
        text = "\n".join(lines) + "\n"
        sys.stdout.write(text)
        if self.summary:
            with self.summary.open("a", encoding="utf-8") as handle:
                handle.write(text)
        return 1 if failed or not self.rows else 0


class Container:
    def __init__(self, name: str, paths: dict[str, Path]):
        self.name = name
        self.paths = paths

    def __enter__(self):
        run(["docker", "rm", "-f", self.name], check=False)
        mounts = {
            "workspace": "/workspace",
            "opencode-data": "/home/remote/.local/share/opencode",
            "opencode-config": "/home/remote/.config/opencode",
            "hermes-data": "/home/remote/.hermes",
        }
        command = ["docker", "run", "-d", "--name", self.name]
        for component, path in self.paths.items():
            command += ["--volume", f"{path}:{mounts[component]}"]
        command += ["--volume", f"{REPO}:/repo:ro", "python:3.12-slim", "sleep", "infinity"]
        run(command)
        return self

    def __exit__(self, *_):
        run(["docker", "rm", "-f", self.name], check=False)

    def exec(self, command: str, *, check: bool = True, user: str | None = None) -> subprocess.CompletedProcess[str]:
        command_line = ["docker", "exec"]
        if user:
            command_line += ["--user", user]
        command_line += [self.name, "bash", "-lc", command]
        return run(command_line, check=check)

    def background(self, command: str, *, user: str | None = None) -> str:
        result = self.exec(
            f"nohup {command} >/tmp/canary-process-{user or 'root'}.log 2>&1 </dev/null & echo $!",
            user=user,
        )
        return result.stdout.strip().splitlines()[-1]

    def alive(self, pid: str) -> bool:
        result = self.exec(
            f"kill -0 {pid} 2>/dev/null && "
            f"[ \"$(awk '/^State:/{{print $2; exit}}' /proc/{pid}/status 2>/dev/null)\" != Z ]",
            check=False,
        )
        return result.returncode == 0

    def process_evidence(self, pids: list[str]) -> str:
        states = self.exec(
            "for p in " + " ".join(pids) + "; do "
            "if [ -r /proc/$p/status ]; then echo PID=$p; "
            "grep -E '^(Name|State|Uid):' /proc/$p/status; "
            "tr '\\0' ' ' < /proc/$p/cmdline; echo; else echo PID=$p missing; fi; done",
            check=False,
        ).stdout
        logs = self.exec(
            "for f in /tmp/canary-process*.log; do "
            "[ -f \"$f\" ] || continue; echo LOG=$f; tail -20 \"$f\"; done",
            check=False,
        ).stdout
        return states + logs


def prepare_container(root: Path, name: str) -> tuple[dict[str, Path], Container]:
    paths = {
        "workspace": root / "remote-workspace",
        "opencode-data": root / "remote-opencode-data",
        "opencode-config": root / "remote-opencode-config",
        "hermes-data": root / "remote-hermes-data",
    }
    for path in paths.values():
        path.mkdir(parents=True)
    return paths, Container(name, paths)


def sqlite_value(path: Path) -> str:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise CanaryError("SQLite integrity_check failed")
        row = connection.execute("SELECT payload FROM sessions WHERE id='session-1'").fetchone()
        if row is None:
            raise CanaryError("Synthetic SQLite row is missing")
        return str(row[0])
    finally:
        connection.close()


def wait_for_writer_output(seed: SeedState, timeout: float = 10.0) -> str:
    deadline = time.monotonic() + timeout
    database = seed.paths["opencode-data"] / "opencode.sqlite"
    log = seed.paths["workspace"] / "writer.log"
    while time.monotonic() < deadline:
        text_ready = log.is_file() and log.stat().st_size > 0
        database_ready = False
        try:
            connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=0.2)
            try:
                database_ready = connection.execute(
                    "SELECT COUNT(*) FROM sessions WHERE id LIKE 'writer-%'"
                ).fetchone()[0] > 0
            finally:
                connection.close()
        except sqlite3.Error:
            pass
        if text_ready and database_ready:
            return "workspace and SQLite writers produced rows before quiesce"
        time.sleep(0.1)
    raise CanaryError("writers did not produce workspace and SQLite output before the readiness deadline")


def sqlite_value_from_archive(archive: Path, work: Path) -> str:
    destination = work / "sqlite-archive-check"
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir()
    with tarfile.open(archive, "r:gz") as handle:
        handle.extractall(destination, filter="data")
    run(["python3", str(SCRIPTS / "check_sqlite_integrity.py"), str(destination)])
    return sqlite_value(destination / "opencode.sqlite")


def failure_wrapper(root: Path) -> Path:
    """Canary-only mid-promotion fault; never present in production scripts."""
    wrapper = root / "injected-bin"
    wrapper.mkdir()
    python = wrapper / "python3"
    real_python = sys.executable
    python.write_text(f"""#!{real_python}
import os, runpy, sys
from pathlib import Path
REAL = {real_python!r}
if len(sys.argv) > 1 and sys.argv[1].endswith('/replace_directory_contents.py'):
    script = sys.argv[1]
    sys.argv = [script, *sys.argv[2:]]
    original = os.replace
    def fail_once(source, destination):
        source_path, destination_path = Path(source), Path(destination)
        if (source_path.parent.name == 'payload' and
                destination_path.parent.name == 'remote-workspace' and
                source_path.name == 'new-b.txt'):
            partial = (destination_path.parent / 'new-a.txt').is_file()
            print(f'CANARY_INJECTION_FIRED new-a-present={{partial}}', file=sys.stderr, flush=True)
            raise OSError('explicit canary mid-promotion failure')
        return original(source, destination)
    os.replace = fail_once
    runpy.run_path(script, run_name='__main__')
else:
    os.execv(REAL, [REAL, *sys.argv[1:]])
""", encoding="utf-8")
    python.chmod(0o755)
    return wrapper


def scenario_restore(checks: Checks, work: Path) -> None:
    seed = seed_state(work / "seed", "old")
    snapshot = work / "snapshot"
    target_root = work / "live"
    paths, container = prepare_container(target_root, f"pizzabi-canary-restore-{os.getpid()}")
    try:
        for name, source in seed.paths.items():
            stage_archive(name, source, snapshot, build_excludes=name == "workspace")
        build_manifest(snapshot, "101", list(seed.paths))
        inode = paths["workspace"].stat().st_ino
        with container:
            restored = None
            def do_restore():
                nonlocal restored
                restored = restore_snapshot(snapshot, target_root, "101")
                return "real restore-snapshot.sh completed"
            checks.check("restore into already-running container", do_restore)
            if restored is None or restored.returncode != 0:
                return
            checks.check("restored workspace and WAL visible in container", lambda: (
                checks.require(container.exec("cat /workspace/source.txt").stdout == "workspace-old\n", "workspace not visible"),
                checks.require("old" in container.exec(
                    "python -c \"import sqlite3; c=sqlite3.connect('/home/remote/.local/share/opencode/opencode.sqlite'); print(c.execute('SELECT payload FROM sessions').fetchone()[0])\""
                ).stdout, "WAL row not visible"),
                "workspace and SQLite row readable",
            )[-1])
            checks.check("mounted directory inode preserved", lambda: (
                checks.require(paths["workspace"].stat().st_ino == inode, "mount inode changed"),
                f"inode={inode}",
            )[-1])

            def mount_tokens():
                mappings = {
                    "workspace": "/workspace", "opencode-data": "/home/remote/.local/share/opencode",
                    "opencode-config": "/home/remote/.config/opencode", "hermes-data": "/home/remote/.hermes",
                }
                run([str(SCRIPTS / "check-mount-visibility.sh"), container.name,
                     *[f"{paths[name]}={target}" for name, target in mappings.items()]])
                container.exec("printf container-write > /workspace/from-container.txt")
                checks.require((paths["workspace"] / "from-container.txt").read_text() == "container-write", "container write missing on host")
                return "real token check and container-to-host write passed"
            checks.check("bidirectional live mounts", mount_tokens)

            (paths["workspace"] / "old-a.txt").write_text("old-a", encoding="utf-8")
            (paths["workspace"] / "old-b.txt").write_text("old-b", encoding="utf-8")
            second_seed = seed_state(work / "second-seed", "new")
            second_snapshot = work / "second-snapshot"
            try:
                (second_seed.paths["workspace"] / "new-a.txt").write_text("new-a", encoding="utf-8")
                (second_seed.paths["workspace"] / "new-b.txt").write_text("new-b", encoding="utf-8")
                stage_archive("workspace", second_seed.paths["workspace"], second_snapshot, build_excludes=True)
                build_manifest(second_snapshot, "102", ["workspace"])
                wrapper = failure_wrapper(work)
                failed = restore_snapshot(
                    second_snapshot, target_root, "102", check=False,
                    env_extra={"PATH": str(wrapper) + os.pathsep + os.environ["PATH"]},
                )

                def rollback():
                    combined = failed.stdout + failed.stderr
                    checks.require(failed.returncode == 1, f"expected graceful rollback exit 1, got {failed.returncode}: {combined}")
                    checks.require("CANARY_INJECTION_FIRED new-a-present=True" in combined, "mid-promotion injection did not fire after new-a installation")
                    checks.require("previous contents restored" in combined, "production rollback success marker missing")
                    checks.require((paths["workspace"] / "old-a.txt").read_text() == "old-a", "old-a lost")
                    checks.require((paths["workspace"] / "old-b.txt").read_text() == "old-b", "old-b lost")
                    checks.require(not (paths["workspace"] / "new-a.txt").exists(), "partial new-a remained")
                    checks.require(not (paths["workspace"] / "new-b.txt").exists(), "new-b remained")
                    checks.require(paths["workspace"].stat().st_ino == inode, "inode changed during rollback")
                    checks.require(not list(target_root.glob(".restore-rollback-*")), "rollback copy retained unexpectedly")
                    checks.require(not list(paths["workspace"].glob(".restore-rollback-*")), "rollback copy entered mount")
                    checks.require(container.exec("cat /workspace/old-a.txt").stdout == "old-a", "rollback not visible in container")
                    return "previous contents intact; rollback parent stayed outside mount and was cleaned"
                checks.check("mid-restore failure rolls back in place", rollback)
            finally:
                second_seed.close()
    finally:
        seed.close()


def scenario_quiesce(checks: Checks, work: Path) -> None:
    seed = seed_state(work / "live", "quiesced")
    container = Container(f"pizzabi-canary-quiesce-{os.getpid()}", seed.paths)
    service_pids: list[str] = []
    writer_pids: list[str] = []
    try:
        with container:
            container.exec("cp \"$(command -v sleep)\" /tmp/sshd && cp \"$(command -v sleep)\" /tmp/tailscaled")
            container.exec("cp \"$(command -v python)\" /tmp/opencode")
            writer_identity = container.exec("stat -c '%u:%g' /workspace").stdout.strip()
            writer_uid, writer_gid = writer_identity.split(":", 1)
            checks.require(writer_uid.isdigit() and writer_gid.isdigit(), f"invalid mount owner: {writer_identity}")
            container.exec(f"printf 'remote:x:{writer_uid}:{writer_gid}:remote:/home/remote:/bin/bash\\n' >> /etc/passwd")
            service_pids = [container.background("/tmp/sshd 1200"), container.background("/tmp/tailscaled 1200")]
            writer_pids = [
                container.background("/tmp/opencode /repo/tests/canary/writer.py --text-file /workspace/writer.log", user=writer_identity),
                container.background("/tmp/opencode /repo/tests/canary/writer.py --database /home/remote/.local/share/opencode/opencode.sqlite", user=writer_identity),
            ]
            write_error = None
            try:
                wait_for_writer_output(seed)
            except CanaryError as error:
                write_error = error
            started = all(container.alive(pid) for pid in service_pids + writer_pids) and write_error is None
            startup_evidence = "" if started else container.process_evidence(service_pids + writer_pids)
            checks.check("stand-in writers and protected services started", lambda: (
                checks.require(started, f"a stand-in failed readiness: {write_error}\n" + startup_evidence),
                f"writers={','.join(writer_pids)} protected={','.join(service_pids)}; real writes observed",
            )[-1])
            paths = "/workspace /home/remote/.local/share/opencode /home/remote/.config/opencode /home/remote/.hermes"
            result = run([
                "docker", "exec", "-e", "REMOTE_USER=remote", "-e", "QUIESCE_GRACE_SECONDS=1",
                "-e", f"QUIESCE_PATHS={paths}", container.name,
                "bash", "/repo/.github/scripts/quiesce-writers.sh",
            ], check=False)
            writer_states = container.exec(
                "for p in " + " ".join(writer_pids) + "; do "
                "if [ -r /proc/$p/status ]; then echo PID=$p; "
                "grep -E '^(Name|State|Uid):' /proc/$p/status; fi; done",
                check=False,
            ).stdout
            checks.check("real quiesce script stops writers", lambda: (
                checks.require(result.returncode == 0, result.stdout + result.stderr),
                checks.require(
                    all(not container.alive(pid) for pid in writer_pids),
                    "writer survived quiesce\n" + result.stdout + result.stderr + writer_states,
                ),
                "all stand-in writers stopped",
            )[-1])
            checks.check("sshd and tailscaled remain untouched", lambda: (
                checks.require(all(container.alive(pid) for pid in service_pids), "protected service was signaled"),
                f"both protected PIDs remain alive: {','.join(service_pids)}",
            )[-1])

        snapshot = work / "snapshot"
        for name, source in seed.paths.items():
            stage_archive(name, source, snapshot, build_excludes=name == "workspace")
        build_manifest(snapshot, "201", list(seed.paths))

        def archive_contents():
            members = archive_members(snapshot / "workspace.tar.gz")
            checks.require("writer.log" in members or "./writer.log" in members, "active workspace writes were not staged")
            checks.require(not any("node_modules" in name or "/dist/" in name or "/target/" in name for name in members), "build output leaked")
            checks.require(any("nested/hermes-agent/keep.txt" in name for name in members), "nested Hermes checkout dropped")
            checks.require(members.get("absolute-link", members.get("./absolute-link")) == "/workspace/source.txt", "absolute symlink changed")
            checks.require(members.get("relative-link", members.get("./relative-link")) == "source.txt", "relative symlink changed")
            wal_value = sqlite_value_from_archive(snapshot / "opencode-data.tar.gz", work)
            checks.require(wal_value == "quiesced", f"staged WAL payload mismatch: {wal_value}")
            return "exclusions, nested checkout, symlinks, WAL, current manifest and checksums valid"
        checks.check("real rsync/tar/audit/manifest pipeline", archive_contents)

        bad_root = work / "bad-mount"
        bad_paths, bad_container = prepare_container(bad_root, f"pizzabi-canary-bad-mount-{os.getpid()}")
        with bad_container:
            moved = bad_root / "detached-workspace"
            bad_paths["workspace"].rename(moved)
            bad_paths["workspace"].mkdir()
            token = run([
                str(SCRIPTS / "check-mount-visibility.sh"), bad_container.name,
                f"{bad_paths['workspace']}=/workspace",
            ], check=False)
            published = work / "must-not-publish"
            if token.returncode == 0:
                published.mkdir()
                stage_archive("workspace", moved, published, build_excludes=True)
                build_manifest(published, "202", ["workspace"])
            checks.check("failed mount token blocks publication", lambda: (
                checks.require(token.returncode != 0, "detached mount token unexpectedly passed"),
                checks.require(not published.exists(), "snapshot was published after token failure"),
                "no archive or manifest publication directory created",
            )[-1])
    finally:
        seed.close()


def scenario_opencode(checks: Checks, work: Path) -> None:
    seed = seed_state(work / "live", "wal-good")
    target_root = work / "restored"
    paths, container = prepare_container(target_root, f"pizzabi-canary-opencode-{os.getpid()}")
    try:
        good = work / "good-snapshot"
        stage_archive("opencode-data", seed.paths["opencode-data"], good)
        build_manifest(good, "301", ["opencode-data"])
        checks.check("staged WAL database passes real integrity check", lambda: (
            checks.require(sqlite_value_from_archive(good / "opencode-data.tar.gz", work) == "wal-good", "WAL payload changed"),
            "WAL sidecars staged; integrity_check=ok",
        )[-1])
        with container:
            restore_snapshot(good, target_root, "301")
            checks.check("restored WAL database is readable in container", lambda: (
                checks.require(container.exec(
                    "python -c \"import sqlite3; c=sqlite3.connect('/home/remote/.local/share/opencode/opencode.sqlite'); assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'; print(c.execute('SELECT payload FROM sessions').fetchone()[0])\""
                ).stdout.strip() == "wal-good", "container SQLite value mismatch"),
                "restored database integrity and payload passed",
            )[-1])

        corrupt = work / "corrupt-snapshot"
        rejected = None
        try:
            stage_archive(
                "opencode-data", seed.paths["opencode-data"], corrupt,
                inject="corrupt-sqlite",
            )
        except CanaryError as error:
            rejected = error
        checks.check("corrupted staged database rejects archive publication", lambda: (
            checks.require(rejected is not None, "corrupt SQLite archive unexpectedly succeeded"),
            checks.require(not (corrupt / "opencode-data.tar.gz").exists(), "corrupt archive was promoted"),
            checks.require(not (corrupt / "snapshot-manifest.json").exists(), "corrupt snapshot was published"),
            str(rejected),
        )[-1])
    finally:
        seed.close()


def scenario_carry(checks: Checks, work: Path) -> None:
    previous_seed = seed_state(work / "previous-live", "previous")
    previous = work / "previous-snapshot"
    previous_target = work / "previous-target"
    live = seed_state(work / "current-live", "current")
    try:
        for name, source in previous_seed.paths.items():
            stage_archive(name, source, previous, build_excludes=name == "workspace")
        build_manifest(previous, "400", list(previous_seed.paths))
        restore_snapshot(previous, previous_target, "400")

        def one_failure(component: str, run_id: str, injection: str, reason: str):
            current = work / f"current-{component}"
            successful: list[str] = []
            for name, source in live.paths.items():
                if name == component:
                    continue
                stage_archive(name, source, current, build_excludes=name == "workspace")
                successful.append(name)
            rejected = None
            try:
                stage_archive(
                    component, live.paths[component], current,
                    build_excludes=component == "workspace", inject=injection,
                )
            except CanaryError as error:
                rejected = error
            checks.check(f"force {component} archive failure", lambda: (
                checks.require(rejected is not None, "failure injection did not fire"),
                checks.require(not (current / f"{component}.tar.gz").exists(), "failed archive exists"),
                str(rejected),
            )[-1])
            success_file, failed_file, carried_file = carry_forward(
                current, previous, previous_target, run_id,
                [f"{component} ({reason})"], successful,
            )

            def carried():
                metadata = json.loads(carried_file.read_text(encoding="utf-8"))
                checks.require(component in metadata, "carry-forward metadata missing")
                checks.require(component in success_file.read_text().splitlines(), "component not marked successful")
                checks.require(digest(current / f"{component}.tar.gz") == digest(previous / f"{component}.tar.gz"), "carried bytes differ")
                return f"source={metadata[component]['source']} generation={metadata[component]['generation']}"
            checks.check(f"real carry-forward restores previous {component} archive", carried)
            enforce_coverage(success_file, previous, previous_target, live)
            components = success_file.read_text().splitlines()
            build_manifest(
                current, run_id, components, failed=failed_file.read_text().splitlines(),
                carried_file=carried_file,
            )
            manifest = json.loads((current / "snapshot-manifest.json").read_text(encoding="utf-8"))
            checks.check(f"manifest marks {component} successful and carried", lambda: (
                checks.require(component in manifest["successful_archives"], "successful_archives omission"),
                checks.require(component in manifest["carried_forward"], "carried_forward omission"),
                "current-format manifest and checksums valid",
            )[-1])
            successor = work / f"successor-{component}"
            restore_snapshot(current, successor, run_id)
            successor_paths = {
                "workspace": successor / "remote-workspace",
                "opencode-data": successor / "remote-opencode-data",
                "opencode-config": successor / "remote-opencode-config",
                "hermes-data": successor / "remote-hermes-data",
            }
            container = Container(f"pizzabi-canary-carry-{run_id}-{os.getpid()}", successor_paths)

            def restored_old():
                if component == "workspace":
                    value = (successor / "remote-workspace" / "source.txt").read_text()
                    checks.require(value == "workspace-previous\n", f"unexpected workspace contents: {value}")
                    checks.require(container.exec("cat /workspace/source.txt").stdout == value, "carried workspace not visible in container")
                else:
                    value = sqlite_value(successor / "remote-opencode-data" / "opencode.sqlite")
                    checks.require(value == "previous", f"unexpected SQLite contents: {value}")
                    checks.require(container.exec(
                        "python -c \"import sqlite3; c=sqlite3.connect('/home/remote/.local/share/opencode/opencode.sqlite'); print(c.execute('SELECT payload FROM sessions').fetchone()[0])\""
                    ).stdout.strip() == value, "carried SQLite value not visible in container")
                return "following real restore returned previous verified contents in a running container"
            with container:
                checks.check(f"following restore returns old {component} contents", restored_old)

        one_failure("workspace", "401", "rsync", "staging failed")
        one_failure("opencode-data", "402", "corrupt-sqlite", "archive/validation failed")

        dropped = work / "dropped-success.txt"
        dropped.write_text("opencode-data\nopencode-config\nhermes-data\n", encoding="utf-8")
        guard = run([
            "python3", str(SCRIPTS / "enforce_snapshot_coverage.py"),
            "--successful-file", str(dropped),
            "--restored-file", str(previous_target.parent / (previous_target.name + "-verified.txt")),
            "--manifest-dir", str(previous),
            "--source", f"workspace={live.paths['workspace']}",
            "--source", f"opencode-data={live.paths['opencode-data']}",
            "--source", f"opencode-config={live.paths['opencode-config']}",
        ], check=False)
        checks.check("previous component cannot be silently dropped", lambda: (
            checks.require(guard.returncode != 0, "coverage guard allowed workspace omission"),
            "coverage guard refused publication",
        )[-1])
    finally:
        previous_seed.close()
        live.close()


def scenario_hermes(checks: Checks, work: Path) -> None:
    seed = seed_state(work / "live", "hermes")
    try:
        old_archive = work / "old-archive"
        stage_archive("hermes-data", seed.paths["hermes-data"], old_archive)
        build_manifest(old_archive, "500", ["hermes-data"])
        checks.check("flags-off archive retains legacy checkout", lambda: (
            checks.require(any("hermes-agent/installer.py" in name for name in archive_members(old_archive / "hermes-data.tar.gz")), "checkout missing from default archive"),
            "matches last-known-good default inclusion",
        )[-1])

        target_root = work / "mounted-target"
        paths, container = prepare_container(target_root, f"pizzabi-canary-hermes-{os.getpid()}")
        (paths["hermes-data"] / "hermes-agent").mkdir()
        (paths["hermes-data"] / "hermes-agent" / "prepared.py").write_text("prepared", encoding="utf-8")
        with container:
            restore_snapshot(old_archive, target_root, "500", hermes_exclusion=True)
            checks.check("old archive restores with prepared checkout preserved", lambda: (
                checks.require((paths["hermes-data"] / "config.yaml").is_file(), "Hermes config not restored"),
                checks.require((paths["hermes-data"] / "hermes-agent" / "prepared.py").read_text() == "prepared", "prepared checkout replaced"),
                checks.require(not (paths["hermes-data"] / "hermes-agent" / "installer.py").exists(), "archived checkout was not skipped"),
                checks.require(container.exec("cat /home/remote/.hermes/hermes-agent/prepared.py").stdout == "prepared", "prepared checkout not visible in container"),
                "old archive config restored; archived and prepared checkouts handled correctly",
            )[-1])

        excluded = work / "excluded-archive"
        stage_archive(
            "hermes-data", seed.paths["hermes-data"], excluded,
            hermes_exclusion=True,
        )
        build_manifest(excluded, "501", ["hermes-data"])
        checks.check("flag-on stage/tar/audit excludes only Hermes root checkout", lambda: (
            checks.require(not any(name.startswith("hermes-agent/") or name.startswith("./hermes-agent/") for name in archive_members(excluded / "hermes-data.tar.gz")), "root checkout leaked"),
            checks.require(any("config.yaml" in name for name in archive_members(excluded / "hermes-data.tar.gz")), "Hermes user state excluded"),
            "component-anchored exclusion preserved user state",
        )[-1])

        default_target = work / "default-target"
        restore_snapshot(old_archive, default_target, "500")
        checks.check("flag-off restore keeps archived checkout", lambda: (
            checks.require((default_target / "remote-hermes-data" / "hermes-agent" / "installer.py").is_file(), "default restore dropped checkout"),
            "old archive checkout restored with flags unset",
        )[-1])
    finally:
        seed.close()


def tree_fingerprint(root: Path) -> dict[str, tuple[str, str]]:
    result: dict[str, tuple[str, str]] = {}
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        if path.is_symlink():
            result[relative] = ("symlink", str(path.readlink()))
        elif path.is_file():
            result[relative] = ("file", digest(path))
    return result


def scenario_flags_off(checks: Checks, work: Path) -> None:
    base = "0412237164149e0bd16cd2af24585cb0ce6ea491"
    checks.check("production files unchanged from last-known-good Singh", lambda: (
        run(["git", "merge-base", "--is-ancestor", base, "HEAD"]),
        run(["git", "diff", "--exit-code", base, "--",
             ".github/workflows/arch-remote.yml", ".github/runner-persistence.json",
             ".github/scripts"]),
        f"production files identical to {base[:7]}; flags unset changes nothing",
    )[-1])
    checks.check("PR #3 default-off regression suite", lambda: (
        run(["python3", "-m", "unittest", "discover", "-s", "tests/snapshot",
             "-p", "test_feature_flags.py", "-v"]),
        "default flags, queue fallback, and exclusion rules passed",
    )[-1])

    seed = seed_state(work / "live", "default")
    try:
        snapshot = work / "snapshot"
        stage_archive("hermes-data", seed.paths["hermes-data"], snapshot)
        build_manifest(snapshot, "600", ["hermes-data"])
        unset = work / "unset-target"
        explicit = work / "explicit-target"
        restore_snapshot(snapshot, unset, "600")
        restore_snapshot(
            snapshot, explicit, "600",
            env_extra={"RUNNER_ENABLE_HERMES_EXCLUSION": "false"},
        )
        explicit_paths = {
            "workspace": explicit / "remote-workspace",
            "opencode-data": explicit / "remote-opencode-data",
            "opencode-config": explicit / "remote-opencode-config",
            "hermes-data": explicit / "remote-hermes-data",
        }
        container = Container(f"pizzabi-canary-default-{os.getpid()}", explicit_paths)
        with container:
            checks.check("unset and explicit-false restore are identical", lambda: (
                checks.require(tree_fingerprint(unset) == tree_fingerprint(explicit), "default and false outputs differ"),
                checks.require(container.exec("test -f /home/remote/.hermes/hermes-agent/installer.py", check=False).returncode == 0, "default checkout missing in container"),
                "byte-for-byte file and symlink parity, verified through a real bind mount",
            )[-1])
    finally:
        seed.close()


SCENARIO_FUNCTIONS = {
    "restore-in-place": scenario_restore,
    "quiesce-and-snapshot": scenario_quiesce,
    "opencode-integrity": scenario_opencode,
    "carry-forward": scenario_carry,
    "hermes-exclusion": scenario_hermes,
    "flags-off-regression": scenario_flags_off,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=SCENARIOS)
    parser.add_argument("--soak-seconds", type=int, default=0)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--temp-parent", type=Path)
    args = parser.parse_args()
    if not 0 <= args.soak_seconds <= 600:
        parser.error("--soak-seconds must be between 0 and 600")
    started = time.monotonic()
    checks = Checks(args.scenario, args.summary)
    try:
        for tool in ("rsync", "sqlite3", "tar", "gzip", "git"):
            run([tool, "--version"])
        run(["docker", "info", "--format", "{{.ServerVersion}}"])
        if run(["docker", "image", "inspect", "python:3.12-slim"], check=False).returncode != 0:
            run(["docker", "pull", "python:3.12-slim"], timeout=300)
        with tempfile.TemporaryDirectory(
            prefix=f"pizzabi-canary-{args.scenario}-", dir=args.temp_parent,
        ) as temporary:
            try:
                SCENARIO_FUNCTIONS[args.scenario](checks, Path(temporary))
            except Exception as error:
                checks.rows.append(("scenario driver", "FAIL", f"{type(error).__name__}: {error}"))
                traceback.print_exc()
        if args.soak_seconds:
            time.sleep(args.soak_seconds)
            checks.rows.append(("optional soak", "PASS", f"{args.soak_seconds}s requested"))
    except Exception as error:
        checks.rows.append(("required tools / Docker", "FAIL", f"{type(error).__name__}: {error}"))
        traceback.print_exc()
    code = checks.finish(started)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps({
            "scenario": args.scenario,
            "result": "FAIL" if code else "PASS",
            "checks": [{"name": name, "result": result, "detail": detail}
                       for name, result, detail in checks.rows],
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "runtime_verified": code == 0,
        }, indent=2) + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
