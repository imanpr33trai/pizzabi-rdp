#!/usr/bin/env python3
"""Enforce the documented canary/production difference allow-list."""
from __future__ import annotations

from pathlib import Path
import subprocess
import unittest

REPO = Path(__file__).resolve().parents[2]
BASE = "0412237164149e0bd16cd2af24585cb0ce6ea491"
PRODUCTION_UNCHANGED = (
    ".github/workflows/arch-remote.yml",
    ".github/runner-persistence.json",
    ".github/scripts/snapshot-exclusions.txt",
    ".github/scripts/restore-snapshot.sh",
    ".github/scripts/check-mount-visibility.sh",
    ".github/scripts/check_sqlite_integrity.py",
    ".github/scripts/quiesce-writers.sh",
    ".github/scripts/audit_archive.py",
    ".github/scripts/build_manifest.py",
    ".github/scripts/carry_forward.py",
    ".github/scripts/archive_safety.py",
    ".github/scripts/enforce_snapshot_coverage.py",
)
CANARY_WORKFLOW = REPO / ".github" / "workflows" / "arch-remote-canary.yml"
CANARY_DRIVER = REPO / "tests" / "lifecycle" / "lifecycle_common.py"
CANARY_GATE = REPO / "tests" / "lifecycle" / "gate.js"


class ProductionParityTests(unittest.TestCase):
    def run_git(self, *arguments):
        return subprocess.run(
            ["git", *arguments], cwd=REPO, text=True, capture_output=True, check=False,
        )

    def test_allowed_production_files_are_unchanged(self):
        result = self.run_git(
            "diff", "--exit-code", BASE, "--", *PRODUCTION_UNCHANGED,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_production_helpers_use_the_documented_default(self):
        for name in (
            "dispatch-next-runner.js", "runner-handoff.js",
            "select-previous-runner-artifact.js",
        ):
            content = (REPO / ".github/scripts" / name).read_text(encoding="utf-8")
            self.assertIn('.github/workflows/arch-remote.yml', content)
            self.assertIn("RUNNER_WORKFLOW_PATH", content)

    def test_canary_uses_real_snapshot_helpers_and_sequence(self):
        workflow = CANARY_WORKFLOW.read_text(encoding="utf-8")
        driver = CANARY_DRIVER.read_text(encoding="utf-8")
        for name in (
            "restore-snapshot.sh", "check-mount-visibility.sh",
            "quiesce-writers.sh", "audit_archive.py", "build_manifest.py",
            "carry_forward.py", "check_sqlite_integrity.py",
            "enforce_snapshot_coverage.py",
        ):
            self.assertIn(name, driver + workflow, name)
        self.assertIn('rsync", "-aH', driver)
        self.assertIn('tar", *tar_args', driver)
        self.assertIn('gzip", "-1"', driver)
        self.assertIn('snapshot-manifest.json', driver)
        self.assertIn('checksums.sha256', driver)

    def test_canary_lifecycle_step_order_matches_production(self):
        workflow = CANARY_WORKFLOW.read_text(encoding="utf-8")
        required = [
            "Preflight isolation before checkout",
            "Run lifecycle handoff gate",
            "Start Session Container and Restore State",
            "Maintain Remote Linux Session",
            "Quiesce Remote Writers Before Snapshot",
            "Verify Bind Mount Visibility Before Snapshot",
            "Create Workspace Snapshot",
            "Upload Workspace Artifact",
            "Start Next Remote Runner Session",
            "Record Handoff Metrics and Scenario Result",
        ]
        positions = [workflow.index("      - name: " + name) for name in required]
        self.assertEqual(positions, sorted(positions))

    def test_canary_does_not_install_production_profile(self):
        workflow = CANARY_WORKFLOW.read_text(encoding="utf-8")
        for forbidden in (
            "android-sdk", "rustup", "claude.ai/install", "opencode.ai/install",
            "herdr.dev/install", "codex/install", "anthropic-prox", "responses_prox",
        ):
            self.assertNotIn(forbidden, workflow)

    def test_canary_identity_and_mock_scope_are_isolated(self):
        workflow = CANARY_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("pizzabi-canary-lifecycle", workflow)
        # The production scope is allowed only as the explicit preflight denylist constant.
        self.assertEqual(workflow.count("pizzabi-remote-01"), 1)
        self.assertIn("PRODUCTION_DRIVE_SCOPE: pizzabi-rdp/runners/pizzabi-remote-01", workflow)
        gate = CANARY_GATE.read_text(encoding="utf-8")
        self.assertIn('["predecessor-failure", "predecessor-cancel", "gate-timeout"]', gate)
        self.assertIn("arch-remote-canary.yml dispatch", gate)


if __name__ == "__main__":
    unittest.main(verbosity=2)
