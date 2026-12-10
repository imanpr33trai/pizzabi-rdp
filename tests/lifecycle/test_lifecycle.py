#!/usr/bin/env python3
"""Synthetic and real-container tests for the Level 3 lifecycle driver."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

import yaml

from lifecycle_driver import (
    COMPONENT_DIRS, LifecycleContainer, read_generation, snapshot_state,
)
from preflight import (
    PRIMARY, PRODUCTION, PRODUCTION_DRIVE_SCOPE, PreflightError,
    artifact_allowed, load_config, validate,
)
from lifecycle_common import archive_members, restore_snapshot

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "arch-remote-canary.yml"
BASE = "0412237164149e0bd16cd2af24585cb0ce6ea491"


def valid(**overrides):
    config = load_config()
    values = dict(
        repository=PRIMARY, ref="refs/heads/canary/full-lifecycle",
        scenario="baseline", remaining_handoffs="2",
    )
    values.update(overrides)
    return validate(config, **values)


class LifecyclePreflightTests(unittest.TestCase):
    def test_valid_baseline_and_capped_handoff(self):
        valid()
        self.assertEqual(load_config()["handoff"]["maximum_remaining_handoffs"], 2)

    def test_rejects_fork_ref_scope_and_overflow(self):
        with self.assertRaises(PreflightError):
            valid(repository=PRODUCTION)
        with self.assertRaises(PreflightError):
            valid(ref="refs/heads/Singh")
        with self.assertRaises(PreflightError):
            valid(remaining_handoffs="3")
        with self.assertRaises(PreflightError):
            valid(remaining_handoffs="-1")
        with self.assertRaises(PreflightError):
            valid(source_token_present=True)
        changed = load_config()
        changed["storage"]["drive_enabled"] = True
        with self.assertRaises(PreflightError):
            validate(
                changed, repository=PRIMARY, ref="refs/heads/canary/full-lifecycle",
                scenario="baseline", remaining_handoffs="0",
            )

    def test_failure_and_injection_scenarios_are_chainless(self):
        for scenario in (
            "hermes-exclusion", "inject-workspace-failure", "inject-opencode-failure",
            "predecessor-failure", "predecessor-cancel", "gate-timeout",
        ):
            with self.assertRaises(PreflightError):
                valid(scenario=scenario, remaining_handoffs="1")
        with self.assertRaises(PreflightError):
            valid(scenario="inject-workspace-failure", remaining_handoffs="0")

    def test_artifact_selection_is_isolated_in_both_directions(self):
        config = load_config()
        canary_name = config["restore"]["artifact_prefix"] + "1-1"
        production_name = "linux-remote-workspace-pizzabi-remote-01-1-1"
        self.assertTrue(artifact_allowed(
            "canary", config["restore"]["workflow_path"], canary_name, config,
        ))
        self.assertFalse(artifact_allowed(
            "canary", ".github/workflows/arch-remote.yml", production_name, config,
        ))
        self.assertTrue(artifact_allowed(
            "production", ".github/workflows/arch-remote.yml", production_name, config,
        ))
        self.assertFalse(artifact_allowed(
            "production", config["restore"]["workflow_path"], canary_name, config,
        ))


class LifecycleContractTests(unittest.TestCase):
    def test_dispatch_only_12_minute_isolated_workflow(self):
        data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        trigger = data.get("on", data.get(True))
        self.assertEqual(set(trigger), {"workflow_dispatch"})
        job = data["jobs"]["lifecycle"]
        self.assertEqual(job["timeout-minutes"], 12)
        self.assertEqual(job["steps"][0]["name"], "Preflight isolation before checkout")
        self.assertEqual(job["steps"][1]["uses"], "actions/checkout@v4")
        report = job["steps"][-1]
        self.assertIn("pizzabi-lifecycle-", report["with"]["name"])
        self.assertEqual(report["with"]["retention-days"], 1)
        self.assertIn("github.repository == 'imanpr33trai/pizzabi-rdp'", report["if"])

    def test_allowed_production_files_are_unchanged(self):
        subprocess.run([
            "git", "diff", "--exit-code", BASE, "--",
            ".github/workflows/arch-remote.yml", ".github/runner-persistence.json",
            ".github/scripts/snapshot-exclusions.txt", ".github/scripts/restore-snapshot.sh",
            ".github/scripts/check-mount-visibility.sh", ".github/scripts/check_sqlite_integrity.py",
            ".github/scripts/quiesce-writers.sh", ".github/scripts/audit_archive.py",
            ".github/scripts/build_manifest.py", ".github/scripts/carry_forward.py",
            ".github/scripts/archive_safety.py", ".github/scripts/enforce_snapshot_coverage.py",
        ], cwd=REPO, check=True)

    def test_workflow_coverage_guard_uses_manifest_success_list(self):
        content = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('--successful-file "$SNAPSHOT_DIR/snapshot-successful-archives.txt"', content)
        self.assertNotIn('--successful-file "$SNAPSHOT_DIR/successful.txt"', content)

    def test_workflow_file_default_is_backward_compatible(self):
        dispatch = (REPO / ".github/scripts/dispatch-next-runner.js").read_text(encoding="utf-8")
        handoff = (REPO / ".github/scripts/runner-handoff.js").read_text(encoding="utf-8")
        selector = (REPO / ".github/scripts/select-previous-runner-artifact.js").read_text(encoding="utf-8")
        for content in (dispatch, handoff, selector):
            self.assertIn(".github/workflows/arch-remote.yml", content)
            self.assertIn("RUNNER_WORKFLOW_PATH", content)
        self.assertNotIn("extraInputs", selector)
        self.assertIn("extraInputs = {}", dispatch)


@unittest.skipUnless(__import__("shutil").which("docker"), "Docker is not available")
class LifecycleContainerTests(unittest.TestCase):
    def test_generation_continuity_snapshot_restore_and_carry(self):
        with tempfile.TemporaryDirectory(prefix="level3-lifecycle-") as temporary:
            root = Path(temporary)
            previous_root = root / "previous"
            paths = {name: previous_root / directory for name, directory in COMPONENT_DIRS.items()}
            for path in paths.values():
                path.mkdir(parents=True)
            container = LifecycleContainer("pizzabi-level3-test", previous_root)
            with container:
                subprocess.run([
                    "python3", str(REPO / "tests/lifecycle/lifecycle_driver.py"), "prepare",
                    "--target-root", str(previous_root), "--run-id", "101", "--generation", "0",
                ], cwd=REPO, check=True)
                subprocess.run([
                    "python3", str(REPO / "tests/lifecycle/lifecycle_driver.py"), "mutate",
                    "--target-root", str(previous_root), "--run-id", "101", "--expected-generation", "0",
                ], cwd=REPO, check=True)
                self.assertEqual(read_generation(previous_root), 1)
            previous = root / "previous-snapshot"
            result = snapshot_state(previous_root, previous, "101", "1")
            self.assertEqual(result["status"], "created")
            self.assertEqual(result["successful_archives"], list(COMPONENT_DIRS))
            manifest = json.loads((previous / "snapshot-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["successful_archives"], list(COMPONENT_DIRS))
            for line in (previous / "checksums.sha256").read_text(encoding="utf-8").splitlines():
                expected, name = line.split("  ", 1)
                self.assertEqual(
                    subprocess.run(["sha256sum", str(previous / name)], cwd=REPO, check=True,
                                   capture_output=True, text=True).stdout.split()[0], expected,
                )

            successor_root = root / "successor"
            successor_paths = {
                name: successor_root / directory for name, directory in COMPONENT_DIRS.items()
            }
            for path in successor_paths.values():
                path.mkdir(parents=True)
            with LifecycleContainer("pizzabi-level3-successor", successor_root):
                restore_snapshot(previous, successor_root, "101")
                subprocess.run([
                    "python3", str(REPO / "tests/lifecycle/lifecycle_driver.py"), "mutate",
                    "--target-root", str(successor_root), "--run-id", "102",
                    "--expected-generation", "1",
                ], cwd=REPO, check=True)
                self.assertEqual(read_generation(successor_root), 2)
                verify = subprocess.run([
                    "python3", str(REPO / "tests/lifecycle/lifecycle_driver.py"), "verify",
                    "--target-root", str(successor_root), "--run-id", "102",
                    "--expected-generation", "2",
                ], cwd=REPO, text=True, capture_output=True, check=True)
                self.assertIn("sqlite_row=ok", verify.stdout)

            current = root / "current"
            injected = None
            try:
                snapshot_state(successor_root, current, "102", "1", inject="workspace")
            except Exception as error:
                injected = error
            self.assertIsNotNone(injected)
            self.assertFalse((current / "workspace.tar.gz").exists())
            carried = snapshot_state(
                successor_root, root / "carry", "103", "1",
                inject="workspace", previous=previous, previous_target=successor_root,
            )
            self.assertTrue(carried["carried_forward"])
            self.assertIn("workspace", carried["successful_archives"])
            manifest = json.loads((root / "carry" / "snapshot-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["carried_forward"]["workspace"]["source"], "artifact")
            self.assertEqual(manifest["carried_forward"]["workspace"]["generation"], 1)

    def test_opencode_corruption_rejects_archive_and_carries(self):
        with tempfile.TemporaryDirectory(prefix="level3-opencode-carry-") as temporary:
            root = Path(temporary)
            seed_root = root / "seed"
            paths = {name: seed_root / directory for name, directory in COMPONENT_DIRS.items()}
            for path in paths.values():
                path.mkdir(parents=True)
            with LifecycleContainer("pizzabi-level3-opencode", seed_root):
                subprocess.run([
                    "python3", str(REPO / "tests/lifecycle/lifecycle_driver.py"), "prepare",
                    "--target-root", str(seed_root), "--run-id", "201", "--generation", "0",
                ], cwd=REPO, check=True)
            previous = root / "previous"
            snapshot_state(seed_root, previous, "201", "1")
            restore_snapshot(previous, seed_root, "201")
            with self.assertRaises(Exception):
                snapshot_state(seed_root, root / "corrupt", "202", "1", inject="opencode-data")
            self.assertFalse((root / "corrupt" / "opencode-data.tar.gz").exists())
            carried = snapshot_state(
                seed_root, root / "carry", "203", "1",
                inject="opencode-data", previous=previous, previous_target=seed_root,
            )
            self.assertTrue(carried["carried_forward"])
            self.assertIn("opencode-data", carried["successful_archives"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
