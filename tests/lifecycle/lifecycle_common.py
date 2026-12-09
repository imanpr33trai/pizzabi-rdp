#!/usr/bin/env python3
"""Synthetic fixtures and thin drivers for the real snapshot helper CLIs."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / ".github" / "scripts"
EXCLUSIONS = SCRIPTS / "snapshot-exclusions.txt"
COMPONENT_DIRS = {
    "workspace": "remote-workspace",
    "opencode-data": "remote-opencode-data",
    "opencode-config": "remote-opencode-config",
    "hermes-data": "remote-hermes-data",
}


class CanaryError(RuntimeError):
    """A canary assertion or helper invocation failed."""


@dataclass
class SeedState:
    root: Path
    paths: dict[str, Path]
    connection: sqlite3.Connection

    def close(self) -> None:
        self.connection.close()


def run(command: list[str], *, env: dict[str, str] | None = None,
        timeout: int = 120, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [str(item) for item in command], text=True, capture_output=True,
        env=env, timeout=timeout, check=False,
    )
    if check and result.returncode != 0:
        raise CanaryError(
            f"Command failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stdout}{result.stderr}"
        )
    return result


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def seed_state(root: Path, marker: str = "old") -> SeedState:
    """Create deterministic synthetic state and keep a real WAL sidecar open."""
    paths = {name: root / directory for name, directory in COMPONENT_DIRS.items()}
    workspace = paths["workspace"]
    (workspace / "src").mkdir(parents=True, exist_ok=True)
    (workspace / "src" / "main.py").write_text(f"print({marker!r})\n", encoding="utf-8")
    (workspace / "rproxy.sh").write_text("#!/usr/bin/env bash\nprintf 'synthetic-proxy\\n'\n", encoding="utf-8")
    (workspace / "rproxy.sh").chmod(0o755)
    (workspace / "nested" / "hermes-agent").mkdir(parents=True, exist_ok=True)
    (workspace / "nested" / "hermes-agent" / "keep.txt").write_text("workspace-checkout\n", encoding="utf-8")
    for name in ("target", "node_modules", "dist"):
        (workspace / name).mkdir(exist_ok=True)
        (workspace / name / "junk.txt").write_text("exclude-me\n", encoding="utf-8")
    (workspace / "source.txt").write_text(f"workspace-{marker}\n", encoding="utf-8")
    (workspace / "absolute-link").symlink_to("/workspace/source.txt")
    (workspace / "relative-link").symlink_to("source.txt")

    hermes = paths["hermes-data"]
    (hermes / "hermes-agent").mkdir(parents=True, exist_ok=True)
    (hermes / "hermes-agent" / "installer.py").write_text("synthetic-checkout\n", encoding="utf-8")
    (hermes / "config.yaml").write_text(f"generation: {marker}\n", encoding="utf-8")
    (hermes / "sessions").mkdir(exist_ok=True)
    (hermes / "sessions" / "session.json").write_text('{"synthetic": true}\n', encoding="utf-8")

    config = paths["opencode-config"]
    config.mkdir(parents=True, exist_ok=True)
    (config / "config.json").write_text('{"synthetic": true}\n', encoding="utf-8")
    data = paths["opencode-data"]
    data.mkdir(parents=True, exist_ok=True)
    database = data / "opencode.sqlite"
    connection = sqlite3.connect(database)
    mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    if str(mode).lower() != "wal":
        raise CanaryError(f"Synthetic database did not enter WAL mode: {mode}")
    connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    connection.execute("INSERT INTO sessions VALUES ('session-1', ?)", (marker,))
    connection.commit()
    if not Path(str(database) + "-wal").is_file():
        connection.close()
        raise CanaryError("Synthetic WAL sidecar was not created")
    return SeedState(root, paths, connection)


def exclusion_args(component: str, exclusions: Path, kind: str) -> list[str]:
    result = run([
        "python3", str(SCRIPTS / "audit_archive.py"),
        "--exclusions", str(exclusions), "--component", component, f"--print-{kind}-args",
    ])
    return result.stdout.splitlines()


def stage_archive(
    component: str,
    source: Path,
    output_dir: Path,
    *,
    build_excludes: bool = False,
    hermes_exclusion: bool = False,
    inject: str | None = None,
) -> Path:
    """Run the production rsync/tar/audit/SQLite sequence for one component."""
    if not source.is_dir():
        raise CanaryError(f"{component}: source directory is missing")
    if inject not in (None, "rsync", "corrupt-sqlite", "audit"):
        raise CanaryError(f"Unknown snapshot failure injection: {inject}")
    use_exclusions = build_excludes or (component == "hermes-data" and hermes_exclusion)
    exclusions = EXCLUSIONS if use_exclusions else Path("/dev/null")
    output_dir.mkdir(parents=True, exist_ok=True)
    staged = output_dir / f".staged-{component}"
    if staged.exists():
        import shutil
        shutil.rmtree(staged)
    staged.mkdir()
    archive = output_dir / f"{component}.tar.gz"
    temporary = output_dir / f".{component}.tar.gz.tmp"
    archive.unlink(missing_ok=True)
    temporary.unlink(missing_ok=True)
    try:
        rsync_args = exclusion_args(component, exclusions, "rsync")
        tar_args = exclusion_args(component, exclusions, "tar")
        if inject == "rsync":
            raise CanaryError(f"{component} (staging failed): injected canary rsync failure")
        run(["rsync", "-aH", *rsync_args, str(source) + "/", str(staged) + "/"])
        if component in ("opencode-data", "opencode-config"):
            if inject == "corrupt-sqlite":
                databases = sorted(staged.glob("*.sqlite"))
                if not databases:
                    raise CanaryError("SQLite corruption injection needs a .sqlite fixture")
                databases[0].write_bytes(b"corrupt-canary-data-not-a-sqlite-database")
                Path(str(databases[0]) + "-wal").unlink(missing_ok=True)
                Path(str(databases[0]) + "-shm").unlink(missing_ok=True)
                Path(str(databases[0]) + "-journal").unlink(missing_ok=True)
            checked = run(
                ["python3", str(SCRIPTS / "check_sqlite_integrity.py"), str(staged)],
                check=False,
            )
            if checked.returncode != 0:
                raise CanaryError(f"{component} (archive/validation failed): staged SQLite integrity failed")
        if inject == "audit":
            raise CanaryError(f"{component} (archive/validation failed): injected canary audit failure")
        with temporary.open("wb") as output:
            producer = subprocess.Popen(
                ["tar", *tar_args, "-cf", "-", "-C", str(staged), "."],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            consumer = subprocess.Popen(
                ["gzip", "-1"], stdin=producer.stdout, stdout=output, stderr=subprocess.PIPE,
            )
            assert producer.stdout is not None
            producer.stdout.close()
            _, consumer_error = consumer.communicate(timeout=120)
            producer_error = producer.stderr.read() if producer.stderr else b""
            producer_code = producer.wait(timeout=10)
            if producer.stderr:
                producer.stderr.close()
            if consumer.stderr:
                consumer.stderr.close()
        if producer_code != 0 or consumer.returncode != 0:
            raise CanaryError(
                f"{component} (archive/validation failed): tar/gzip failed: "
                f"{producer_error.decode()}{consumer_error.decode()}"
            )
        audited = run([
            "python3", str(SCRIPTS / "audit_archive.py"), "--source", str(staged),
            "--archive", str(temporary), "--exclusions", str(exclusions),
            "--component", component,
        ], check=False)
        if audited.returncode != 0:
            raise CanaryError(f"{component} (archive/validation failed): audit rejected archive")
        os.replace(temporary, archive)
        return archive
    finally:
        import shutil
        shutil.rmtree(staged, ignore_errors=True)
        temporary.unlink(missing_ok=True)


def artifact_name(run_id: str, scenario: str = "baseline", attempt: str = "1") -> str:
    return f"linux-remote-workspace-pizzabi-canary-lifecycle-{run_id}-{attempt}"


def build_manifest(
    directory: Path,
    run_id: str,
    components: list[str],
    *,
    scenario: str = "snapshot",
    failed: list[str] | None = None,
    carried_file: Path | None = None,
    attempt: str = "1",
) -> Path:
    command = [
        "python3", str(SCRIPTS / "build_manifest.py"), "--dir", str(directory),
        "--runner-id", "pizzabi-canary-lifecycle", "--run-id", run_id,
        "--run-number", run_id, "--run-attempt", attempt,
        "--artifact-name", artifact_name(run_id, scenario, attempt), "--sha", "synthetic-canary",
        "--ref", "refs/heads/canary/full-lifecycle", "--ok", *components,
        "--failed", *(failed or []),
    ]
    if carried_file is not None:
        command += ["--carried-forward-file", str(carried_file)]
    run(command)
    manifest = directory / "snapshot-manifest.json"
    parsed = json.loads(manifest.read_text(encoding="utf-8"))
    if parsed.get("successful_archives") != components:
        raise CanaryError("Current-format manifest successful_archives mismatch")
    for line in (directory / "checksums.sha256").read_text(encoding="utf-8").splitlines():
        expected, name = line.split("  ", 1)
        if digest(directory / name) != expected:
            raise CanaryError(f"Manifest checksum mismatch: {name}")
    return manifest


def restore_snapshot(
    snapshot: Path,
    target: Path,
    run_id: str,
    *,
    scenario: str = "snapshot",
    hermes_exclusion: bool = False,
    env_extra: dict[str, str] | None = None,
    check: bool = True,
    attempt: str = "1",
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("RUNNER_ENABLE_HERMES_EXCLUSION", None)
    if hermes_exclusion:
        env["RUNNER_ENABLE_HERMES_EXCLUSION"] = "true"
    if env_extra:
        env.update(env_extra)
    return run([
        "bash", str(SCRIPTS / "restore-snapshot.sh"), str(snapshot), str(target),
        run_id, artifact_name(run_id, scenario, attempt), str(target.parent / (target.name + "-summary.txt")),
        str(target.parent / (target.name + "-verified.txt")),
    ], env=env, check=check)


def carry_forward(
    output: Path,
    previous: Path,
    previous_target: Path,
    run_id: str,
    failed: list[str],
    successful: list[str],
) -> tuple[Path, Path, Path]:
    success_file = output / "successful.txt"
    failed_file = output / "failed.txt"
    carried_file = output / "carried-forward.json"
    success_file.write_text("".join(f"{name}\n" for name in successful), encoding="utf-8")
    failed_file.write_text("".join(f"{name}\n" for name in failed), encoding="utf-8")
    carried_file.write_text("{}\n", encoding="utf-8")
    run([
        "python3", str(SCRIPTS / "carry_forward.py"),
        "--snapshot-dir", str(output), "--successful-file", str(success_file),
        "--failed-file", str(failed_file), "--carried-forward-file", str(carried_file),
        "--restore-script", str(SCRIPTS / "restore-snapshot.sh"),
        "--artifact-dir", str(previous),
        "--artifact-summary", str(previous_target.parent / (previous_target.name + "-summary.txt")),
        "--artifact-verified", str(previous_target.parent / (previous_target.name + "-verified.txt")),
        "--timeout-seconds", "30",
    ])
    return success_file, failed_file, carried_file


def enforce_coverage(success_file: Path, previous: Path, previous_target: Path, live: SeedState) -> None:
    run([
        "python3", str(SCRIPTS / "enforce_snapshot_coverage.py"),
        "--successful-file", str(success_file),
        "--restored-file", str(previous_target.parent / (previous_target.name + "-verified.txt")),
        "--manifest-dir", str(previous),
        "--source", f"workspace={live.paths['workspace']}",
        "--source", f"opencode-data={live.paths['opencode-data']}",
        "--source", f"opencode-config={live.paths['opencode-config']}",
    ])


def archive_members(archive: Path) -> dict[str, str]:
    with tarfile.open(archive, "r:gz") as handle:
        return {
            member.name: member.linkname
            for member in handle.getmembers()
        }
