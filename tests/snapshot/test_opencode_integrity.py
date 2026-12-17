#!/usr/bin/env python3
"""Synthetic OpenCode SQLite/WAL integrity and snapshot non-regression tests."""
from __future__ import annotations
import hashlib
import json
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INTEGRITY = ROOT / ".github/scripts/check_sqlite_integrity.py"
COVERAGE = ROOT / ".github/scripts/enforce_snapshot_coverage.py"
RESTORE = ROOT / ".github/scripts/restore-snapshot.sh"
CARRY = ROOT / ".github/scripts/carry_forward.py"
MANIFEST = ROOT / ".github/scripts/build_manifest.py"
WORKFLOW = ROOT / ".github/workflows/arch-remote.yml"

def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()

def create_wal_fixture(root: Path) -> tuple[Path, sqlite3.Connection]:
    root.mkdir(parents=True, exist_ok=True)
    database = root / "opencode.sqlite"
    connection = sqlite3.connect(database)
    mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    if str(mode).lower() != "wal":
        raise AssertionError(f"SQLite did not enter WAL mode: {mode}")
    connection.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, payload TEXT)")
    connection.execute(
        "INSERT OR REPLACE INTO sessions(id, payload) VALUES(?, ?)",
        ("session-1", "synthetic-session-data"),
    )
    connection.commit()
    if not Path(str(database) + "-wal").is_file() or not Path(str(database) + "-shm").is_file():
        connection.close()
        raise AssertionError("WAL and SHM sidecars must exist while the fixture writer is open")
    return database, connection

def build_snapshot(root: Path, run_id: str, component_dir: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    archive = root / "opencode-data.tar.gz"
    with tarfile.open(archive, "w:gz") as handle:
        for item in sorted(component_dir.iterdir()):
            handle.add(item, arcname=item.name, recursive=True)
    result = subprocess.run(
        ["python3", str(MANIFEST), "--dir", str(root),
         "--runner-id", "synthetic-opencode", "--run-id", str(run_id),
         "--run-number", str(run_id), "--run-attempt", "1",
         "--artifact-name", f"artifact-{run_id}", "--sha", "synthetic",
         "--ref", "refs/heads/synthetic", "--ok", "opencode-data"],
        text=True, capture_output=True, check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)
    return root

def restore_snapshot(snapshot: Path, target: Path, run_id: str):
    summary = target.parent / f"summary-{run_id}.txt"
    verified = target.parent / f"verified-{run_id}.txt"
    result = subprocess.run(
        ["bash", str(RESTORE), str(snapshot), str(target), str(run_id),
         f"artifact-{run_id}", str(summary), str(verified)],
        text=True, capture_output=True, check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)
    return summary, verified

def sqlite_read_command(container_path: str) -> str:
    return (
        "import sqlite3; "
        f"db=sqlite3.connect('file:{container_path}?mode=ro', uri=True); "
        "db.execute('PRAGMA query_only=ON'); "
        "assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'; "
        "row=db.execute('SELECT payload FROM sessions WHERE id=?', ('session-1',)).fetchone(); "
        "assert row == ('synthetic-session-data',), row; "
        "print('OpenCode WAL snapshot readable and intact')"
    )

@unittest.skipUnless(shutil.which("docker"), "Docker is not available")
class OpenCodeSqliteContainerTests(unittest.TestCase):
    def test_staged_wal_archive_restore_and_container_readonly_integrity(self):
        with tempfile.TemporaryDirectory(prefix="opencode-wal-roundtrip-") as temp:
            root = Path(temp)
            live = root / "synthetic-live-opencode-data"
            _, live_connection = create_wal_fixture(live)
            try:
                live_before = {
                    item.name: digest(item)
                    for item in live.iterdir() if item.is_file()
                }
                staged = root / "staged-opencode-data"
                shutil.copytree(live, staged)
                self.assertTrue((staged / "opencode.sqlite-wal").is_file())
                self.assertTrue((staged / "opencode.sqlite-shm").is_file())

                checked = subprocess.run(
                    ["python3", str(INTEGRITY), str(staged)],
                    text=True, capture_output=True, check=False,
                )
                self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
                live_after = {
                    item.name: digest(item)
                    for item in live.iterdir() if item.is_file()
                }
                self.assertEqual(live_before, live_after)
                live_connection.execute(
                    "INSERT INTO sessions(id, payload) VALUES(?, ?)",
                    ("still-writable", "the staged checker did not open the live database"),
                )
                live_connection.commit()

                snapshot = build_snapshot(root / "snapshot", "901", staged)
                target = root / "restored-target"
                restore_snapshot(snapshot, target, "901")
                mount = target / "remote-opencode-data"
                result = subprocess.run(
                    ["docker", "run", "--rm", "-v", f"{mount}:/persist:ro",
                     "python:3.12-slim", "python", "-c", sqlite_read_command("/persist/opencode.sqlite")],
                    text=True, capture_output=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("readable and intact", result.stdout)
            finally:
                live_connection.close()

    def test_corrupt_staged_database_fails_and_verified_opencode_archive_is_carried(self):
        with tempfile.TemporaryDirectory(prefix="opencode-corrupt-carry-") as temp:
            root = Path(temp)
            good_live = root / "old-opencode-data"
            _, good_connection = create_wal_fixture(good_live)
            try:
                good_staged = root / "old-opencode-staged"
                shutil.copytree(good_live, good_staged)
                old_snapshot = build_snapshot(root / "old-artifact", "910", good_staged)
                old_summary = root / "old-summary.txt"
                old_verified = root / "old-verified.txt"
                old_summary.write_text("run_id=910\nrestored=1\nskipped=0\n", encoding="utf-8")
                old_verified.write_text("opencode-data\n", encoding="utf-8")

                corrupt_stage = root / "new-staged-opencode-data"
                corrupt_stage.mkdir()
                (corrupt_stage / "opencode.sqlite").write_bytes(b"not a valid sqlite database")
                failed_check = subprocess.run(
                    ["python3", str(INTEGRITY), str(corrupt_stage)],
                    text=True, capture_output=True, check=False,
                )
                self.assertNotEqual(failed_check.returncode, 0)
                self.assertIn("integrity check failed", failed_check.stderr.lower())

                current = root / "current-snapshot"
                current.mkdir()
                success = current / "successful.txt"
                failed = current / "failed.txt"
                carried = current / "carried-forward.json"
                success.write_text("", encoding="utf-8")
                failed.write_text("opencode-data (archive/validation failed)\n", encoding="utf-8")
                carried.write_text("{}\n", encoding="utf-8")
                carry_result = subprocess.run(
                    ["python3", str(CARRY), "--snapshot-dir", str(current),
                     "--successful-file", str(success), "--failed-file", str(failed),
                     "--carried-forward-file", str(carried), "--restore-script", str(RESTORE),
                     "--artifact-dir", str(old_snapshot), "--artifact-summary", str(old_summary),
                     "--artifact-verified", str(old_verified)],
                    text=True, capture_output=True, check=False,
                )
                self.assertEqual(carry_result.returncode, 0,
                                 carry_result.stdout + carry_result.stderr)
                self.assertEqual(success.read_text().splitlines(), ["opencode-data"])
                metadata = json.loads(carried.read_text(encoding="utf-8"))
                self.assertEqual(metadata["opencode-data"]["source"], "artifact")

                manifest_result = subprocess.run(
                    ["python3", str(MANIFEST), "--dir", str(current),
                     "--runner-id", "synthetic-opencode", "--run-id", "911",
                     "--run-number", "911", "--run-attempt", "1",
                     "--artifact-name", "artifact-911", "--sha", "synthetic",
                     "--ref", "refs/heads/synthetic", "--ok", "opencode-data",
                     "--failed", *failed.read_text(encoding="utf-8").splitlines(),
                     "--carried-forward-file", str(carried)],
                    text=True, capture_output=True, check=False,
                )
                self.assertEqual(manifest_result.returncode, 0,
                                 manifest_result.stdout + manifest_result.stderr)
                manifest = json.loads((current / "snapshot-manifest.json").read_text())
                self.assertEqual(manifest["successful_archives"], ["opencode-data"])
                self.assertIn("opencode-data", manifest["carried_forward"])

                target = root / "successor-target"
                restore_snapshot(current, target, "911")
                mount = target / "remote-opencode-data"
                container_result = subprocess.run(
                    ["docker", "run", "--rm", "-v", f"{mount}:/persist:ro",
                     "python:3.12-slim", "python", "-c", sqlite_read_command("/persist/opencode.sqlite")],
                    text=True, capture_output=True, check=False,
                )
                self.assertEqual(container_result.returncode, 0,
                                 container_result.stdout + container_result.stderr)
                self.assertIn("readable and intact", container_result.stdout)
            finally:
                good_connection.close()

class SnapshotCoverageTests(unittest.TestCase):
    def run_guard(self, success: Path, restored: Path, roots: dict[str, Path],
                  manifests: tuple[Path, ...] = ()):
        command = ["python3", str(COVERAGE), "--successful-file", str(success),
                   "--restored-file", str(restored)]
        for manifest in manifests:
            command += ["--manifest-dir", str(manifest)]
        for name, path in roots.items():
            command += ["--source", f"{name}={path}"]
        return subprocess.run(command, text=True, capture_output=True, check=False)

    def test_previously_restored_protected_components_cannot_disappear(self):
        with tempfile.TemporaryDirectory(prefix="snapshot-coverage-") as temp:
            root = Path(temp)
            success = root / "successful.txt"
            restored = root / "restored.txt"
            success.write_text("workspace\n", encoding="utf-8")
            restored.write_text("workspace\nopencode-data\nopencode-config\n", encoding="utf-8")
            sources = {name: root / name for name in ("workspace", "opencode-data", "opencode-config", "omp-data")}
            for path in sources.values():
                path.mkdir()
            result = self.run_guard(success, restored, sources)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("opencode-data", result.stderr)
            self.assertIn("opencode-config", result.stderr)

            sources["opencode-data"].rmdir()
            sources["opencode-config"].rmdir()
            result = self.run_guard(success, restored, sources)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_manifest_advertised_components_are_protected_even_if_not_restored(self):
        with tempfile.TemporaryDirectory(prefix="snapshot-advertised-coverage-") as temp:
            root = Path(temp)
            prior = root / "prior-artifact"
            prior.mkdir()
            (prior / "snapshot-manifest.json").write_text(
                json.dumps({
                    "run_id": "701",
                    "successful_archives": ["workspace", "opencode-data", "opencode-config"],
                }),
                encoding="utf-8",
            )
            success = root / "successful.txt"
            restored = root / "restored.txt"
            success.write_text("workspace\\n", encoding="utf-8")
            restored.write_text("", encoding="utf-8")
            sources = {
                "workspace": root / "workspace",
                "opencode-data": root / "opencode-data",
                "opencode-config": root / "opencode-config",
                "omp-data": root / "omp-data",
            }
            for path in sources.values():
                path.mkdir()
            result = self.run_guard(success, restored, sources, (prior,))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("opencode-data", result.stderr)
            self.assertIn("opencode-config", result.stderr)

    def test_empty_directory_is_not_mistaken_for_missing_source(self):
        with tempfile.TemporaryDirectory(prefix="snapshot-empty-source-") as temp:
            root = Path(temp)
            success = root / "successful.txt"
            restored = root / "restored.txt"
            success.write_text("", encoding="utf-8")
            restored.write_text("workspace\n", encoding="utf-8")
            sources = {name: root / name for name in ("workspace", "opencode-data", "opencode-config", "omp-data")}
            for path in sources.values():
                path.mkdir()
            result = self.run_guard(success, restored, sources)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("workspace", result.stderr)

class WorkflowReadOnlyStagingTests(unittest.TestCase):
    def test_open_code_quiesce_precedes_stage_and_stage_never_targets_live_source(self):
        content = WORKFLOW.read_text(encoding="utf-8")
        stop = content.index("      - name: Stop Remote Agent and Proxy Processes")
        quiesce = content.index("      - name: Quiesce Remote Writers Before Snapshot")
        snapshot = content.index("      - name: Create Workspace Snapshot")
        self.assertLess(stop, quiesce)
        self.assertLess(quiesce, snapshot)
        self.assertIn("'(^|/)(opencode|claude|codex|hermes|herdr|omp)([[:space:]]|$)'", content)
        snapshot_step = content[snapshot:content.index("\n      - name:", snapshot + 10)]
        stage_start = snapshot_step.index("          snapshot_archive() {")
        stage = snapshot_step[stage_start:]
        self.assertIn('rsync -aH "${RSYNC_EXCLUDES[@]}" "$source_dir/" "$staged_source/"', stage)
        self.assertNotIn("rsync --remove-source-files", stage)
        self.assertIn("opencode-data|opencode-config", stage)
        self.assertIn('staged_source="$RUNNER_TEMP/snapshot-source-$name"', stage)
        self.assertIn('check_sqlite_integrity.py" "$staged_source"', stage)

if __name__ == "__main__":
    unittest.main(verbosity=2)
