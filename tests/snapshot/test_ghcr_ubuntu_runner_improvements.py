#!/usr/bin/env python3
"""Acceptance tests for the GHCR Ubuntu runner improvements.

The tests use repository text and temporary synthetic directories only. They
never start a runner, mount real state, or touch OpenCode/Herdr user data.
The GHCR workflow assertions are intentionally red until the implementation
prompt is applied on this branch.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/ghcr-state-remote.yml"
DOCKERFILE = ROOT / "docker/ubuntu-remote/Dockerfile"
EXCLUSIONS = ROOT / ".github/scripts/snapshot-exclusions.txt"
OPENCODE_EXCLUSIONS = ROOT / ".github/scripts/opencode-data-exclusions.txt"

sys.path.insert(0, str(ROOT / ".github/scripts"))
import audit_archive  # noqa: E402


def extract_step_run(workflow: Path, step_name: str) -> str:
    lines = workflow.read_text(encoding="utf-8").splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.strip() == "- name: " + step_name),
        None,
    )
    if start is None:
        raise AssertionError(f"workflow step not found: {step_name}")
    run_start = next(
        (i for i in range(start, len(lines)) if lines[i].strip() == "run: |"),
        None,
    )
    if run_start is None:
        raise AssertionError(f"workflow step has no run block: {step_name}")
    indent = len(lines[run_start]) - len(lines[run_start].lstrip())
    body = []
    for line in lines[run_start + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        body.append(line[indent + 2:] if line.strip() else "")
    return "\n".join(body) + "\n"


class GhcrHerdrStartupTests(unittest.TestCase):
    def test_herdr_starts_after_proxy_setup_and_before_environment_verification(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        ordered_steps = [
            "      - name: Verify Agent Proxy Services",
            "      - name: Start Herdr Server",
            "      - name: Verify Full Development Environment",
            "      - name: Connect Tailscale",
        ]
        positions = [workflow.index(name) for name in ordered_steps]
        self.assertEqual(positions, sorted(positions))

        startup = extract_step_run(WORKFLOW, "Start Herdr Server")
        self.assertIn("herdr status server", startup)
        self.assertIn("--json", startup)
        self.assertIn('nohup "$HERDR_BIN" server', startup)
        self.assertIn("running", startup)
        self.assertIn("tail -80", startup)

    def test_restored_running_herdr_server_is_left_untouched(self):
        startup = extract_step_run(WORKFLOW, "Start Herdr Server")
        self.assertRegex(startup, r"(?is)already running.{0,240}return 0")
        self.assertIn("herdr status server", startup)

    def test_herdr_is_gracefully_stopped_before_snapshot_archiving(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        stop_name = "      - name: Stop Herdr Server Before Snapshot"
        snapshot_name = "      - name: Snapshot, encrypt, verify and publish state"
        self.assertIn(stop_name, workflow)
        self.assertLess(workflow.index(stop_name), workflow.index(snapshot_name))
        stop = extract_step_run(WORKFLOW, "Stop Herdr Server Before Snapshot")
        self.assertIn("herdr server stop", stop)
        # Failures surface loudly instead of being downgraded to a notice.
        self.assertNotRegex(stop, r"(?is)else\s*$.{0,200}::notice")

    def test_herdr_stop_failure_prints_container_log(self):
        stop = extract_step_run(WORKFLOW, "Stop Herdr Server Before Snapshot")
        # The log is read inside the container as the remote user, with the
        # literal container home path rather than a host-expanded $HOME.
        self.assertRegex(stop, r"(?is)docker exec[^\n]*tail -80[^\n]*pizzabi-herdr/server\.log")
        self.assertNotIn("tail -80 \"$HOME", stop)


class GhcrSnapshotExclusionTests(unittest.TestCase):
    def test_ghcr_snapshot_uses_staging_and_existing_exclusion_policies(self):
        snapshot = extract_step_run(
            WORKFLOW, "Snapshot, encrypt, verify and publish state"
        )
        self.assertIn("audit_archive.py", snapshot)
        self.assertIn("snapshot-exclusions.txt", snapshot)
        self.assertIn("opencode-data-exclusions.txt", snapshot)
        self.assertIn("--component", snapshot)
        self.assertIn("rsync", snapshot)
        self.assertIn("staged_source", snapshot)
        self.assertIn("tar", snapshot)
        self.assertNotIn(
            'sudo tar -czf "$OUT/$name.tar.gz" -C "$source" .',
            snapshot,
            "archives must be built from filtered staging, never directly from live mounts",
        )

    def test_opencode_targets_are_excluded_without_mutating_live_state(self):
        with tempfile.TemporaryDirectory(prefix="ghcr-opencode-exclusions-") as temp:
            source = Path(temp) / "opencode-data"
            (source / "worktree" / "repo-a" / ".git").mkdir(parents=True)
            (source / "worktree" / "repo-a" / "src").mkdir()
            (source / "worktree" / "repo-a" / "target" / "debug").mkdir(parents=True)
            (source / "storage").mkdir()
            (source / "worktree" / "repo-a" / ".git" / "config").write_text(
                "[core]\n", encoding="utf-8"
            )
            (source / "worktree" / "repo-a" / "src" / "main.rs").write_text(
                "fn main() {}", encoding="utf-8"
            )
            (source / "worktree" / "repo-a" / "target" / "debug" / "app").write_text(
                "synthetic generated output", encoding="utf-8"
            )
            (source / "storage" / "session.db").write_text(
                "synthetic session state", encoding="utf-8"
            )

            patterns = audit_archive.load(str(OPENCODE_EXCLUSIONS), "opencode-data")
            included = audit_archive.expected(str(source), patterns)

            self.assertIn("worktree/repo-a/src/main.rs", included)
            self.assertIn("worktree/repo-a/.git/config", included)
            self.assertIn("storage/session.db", included)
            self.assertFalse(
                any(path.startswith("worktree/") and "/target/" in path for path in included),
                included,
            )
            # The policy filters an archive view; it must not delete live build output.
            self.assertTrue(
                (source / "worktree" / "repo-a" / "target" / "debug" / "app").is_file()
            )

    def test_workspace_target_exclusion_policy_remains_available_for_ghcr(self):
        patterns = audit_archive.load(str(EXCLUSIONS), "workspace")
        self.assertTrue(audit_archive.excluded("project/target/debug/app", patterns))
        self.assertTrue(audit_archive.excluded("nested/crate/target/release/app", patterns))


class GhcrImageScopeTests(unittest.TestCase):
    def test_database_installation_is_not_added_to_the_prebuilt_image(self):
        dockerfile = DOCKERFILE.read_text(encoding="utf-8").lower()
        self.assertNotIn("postgresql", dockerfile)
        self.assertNotIn("postgres", dockerfile)


if __name__ == "__main__":
    unittest.main(verbosity=2)
