#!/usr/bin/env python3
"""Unit tests for synthetic canary fixtures and isolation controls."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import yaml

from canary_common import REPO, archive_members, seed_state, stage_archive
from preflight import (
    CONFIG, PRIMARY_REPOSITORY, PRODUCTION_DRIVE_SCOPE, PRODUCTION_REPOSITORY,
    PRODUCTION_WORKFLOW, PreflightError, artifact_allowed, load_config, validate,
)
from run_real_scripts import Checks

WORKFLOW = REPO / ".github" / "workflows" / "canary-real-scripts.yml"
BASE = "0412237164149e0bd16cd2af24585cb0ce6ea491"


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config()

    def valid(self, **overrides):
        values = dict(repository=PRIMARY_REPOSITORY, ref="refs/heads/canary/real-scripts")
        values.update(overrides)
        return validate(self.config, **values)

    def test_valid_primary_canary_configuration(self):
        self.valid()
        self.assertFalse(self.config["storage"]["drive_enabled"])
        self.assertEqual(self.config["handoff"]["remaining_handoffs"], 0)

    def test_rejects_production_fork_and_non_canary_ref(self):
        with self.assertRaises(PreflightError):
            self.valid(repository=PRODUCTION_REPOSITORY)
        with self.assertRaises(PreflightError):
            self.valid(ref="refs/heads/Singh")

    def test_rejects_cross_repository_token_and_restore_source(self):
        with self.assertRaises(PreflightError):
            self.valid(source_token_present=True)
        changed = copy.deepcopy(self.config)
        changed["restore"]["source_repository"] = PRODUCTION_REPOSITORY
        with self.assertRaises(PreflightError):
            validate(changed, repository=PRIMARY_REPOSITORY, ref="refs/heads/canary/x")

    def test_rejects_production_drive_and_any_level2_chain(self):
        with self.assertRaises(PreflightError):
            self.valid(drive_scope=PRODUCTION_DRIVE_SCOPE)
        changed = copy.deepcopy(self.config)
        changed["handoff"]["remaining_handoffs"] = 1
        with self.assertRaises(PreflightError):
            validate(changed, repository=PRIMARY_REPOSITORY, ref="refs/heads/canary/x")

    def test_artifact_policies_reject_both_cross_scope_directions(self):
        canary_path = self.config["restore"]["workflow_path"]
        canary_name = self.config["restore"]["artifact_prefix"] + "scenario-1-1"
        production_name = "linux-remote-workspace-pizzabi-remote-01-1-1"
        self.assertTrue(artifact_allowed("canary", canary_path, canary_name, self.config))
        self.assertFalse(artifact_allowed("canary", PRODUCTION_WORKFLOW, production_name, self.config))
        self.assertFalse(artifact_allowed("canary", canary_path, production_name, self.config))
        self.assertTrue(artifact_allowed("production", PRODUCTION_WORKFLOW, production_name, self.config))
        self.assertFalse(artifact_allowed("production", PRODUCTION_WORKFLOW, canary_name, self.config))
        self.assertFalse(artifact_allowed("production", canary_path, canary_name, self.config))


class WorkflowContractTests(unittest.TestCase):
    def test_dispatch_preflight_timeout_and_artifact_contract(self):
        data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        trigger = data.get("on", data.get(True))
        self.assertEqual(set(trigger), {"workflow_dispatch"})
        job = data["jobs"]["real-scripts"]
        self.assertEqual(job["timeout-minutes"], 10)
        self.assertEqual(job["steps"][0]["name"], "Preflight isolation before checkout")
        self.assertEqual(job["steps"][1]["uses"], "actions/checkout@v4")
        preflight = job["steps"][0]["run"]
        self.assertIn("runner-persistence.canary-real-scripts.json", preflight)
        self.assertIn("tests/canary/preflight.py", preflight)
        self.assertIn("SOURCE_REPO_TOKEN_PRESENT", preflight)
        upload = job["steps"][-1]
        self.assertEqual(upload["with"]["retention-days"], 1)
        self.assertIn("pizzabi-canary-real-scripts-", upload["with"]["name"])
        self.assertIn("github.repository == 'imanpr33trai/pizzabi-rdp'", upload["if"])
        self.assertNotIn("TS_AUTHKEY", WORKFLOW.read_text(encoding="utf-8"))
        self.assertNotIn("tailscale up", WORKFLOW.read_text(encoding="utf-8"))

    def test_canary_files_and_injections_do_not_change_production(self):
        subprocess.run([
            "git", "diff", "--exit-code", BASE, "--",
            ".github/workflows/arch-remote.yml", ".github/runner-persistence.json",
            ".github/scripts",
        ], cwd=REPO, check=True)
        result = subprocess.run([
            "git", "cat-file", "-e", f"{BASE}:.github/runner-persistence.canary-real-scripts.json",
        ], cwd=REPO, check=False, capture_output=True)
        self.assertNotEqual(result.returncode, 0, "canary config leaked into production base")


class SyntheticFixtureTests(unittest.TestCase):
    def test_seed_has_required_state_without_credentials(self):
        with tempfile.TemporaryDirectory(prefix="canary-seed-test-") as temporary:
            seed = seed_state(Path(temporary) / "live", "fixture")
            try:
                workspace = seed.paths["workspace"]
                self.assertTrue((workspace / "rproxy.sh").is_file())
                self.assertEqual(workspace.joinpath("absolute-link").readlink(), Path("/workspace/source.txt"))
                self.assertEqual(workspace.joinpath("relative-link").readlink(), Path("source.txt"))
                for name in ("target", "node_modules", "dist"):
                    self.assertTrue((workspace / name).is_dir())
                self.assertTrue((workspace / "nested" / "hermes-agent" / "keep.txt").is_file())
                self.assertTrue((seed.paths["hermes-data"] / "hermes-agent" / "installer.py").is_file())
                mode = seed.connection.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(mode, "wal")
                self.assertTrue(Path(str(seed.paths["opencode-data"] / "opencode.sqlite") + "-wal").is_file())
                for path in seed.paths.values():
                    for file in path.rglob("*"):
                        if file.is_file():
                            self.assertNotIn(file.name, (".env", "auth.json", "credentials.json"))
            finally:
                seed.close()

    def test_real_stage_exclusions_symlinks_and_corruption_rejection(self):
        with tempfile.TemporaryDirectory(prefix="canary-stage-test-") as temporary:
            root = Path(temporary)
            seed = seed_state(root / "live", "fixture")
            try:
                stage_archive("workspace", seed.paths["workspace"], root / "snapshot", build_excludes=True)
                stage_archive(
                    "hermes-data", seed.paths["hermes-data"], root / "snapshot",
                    hermes_exclusion=True,
                )
                workspace = archive_members(root / "snapshot" / "workspace.tar.gz")
                hermes = archive_members(root / "snapshot" / "hermes-data.tar.gz")
                self.assertTrue(any("nested/hermes-agent/keep.txt" in name for name in workspace))
                self.assertFalse(any("node_modules" in name or "/dist/" in name or "/target/" in name for name in workspace))
                self.assertEqual(workspace.get("absolute-link", workspace.get("./absolute-link")), "/workspace/source.txt")
                self.assertEqual(workspace.get("relative-link", workspace.get("./relative-link")), "source.txt")
                self.assertFalse(any(name.startswith("hermes-agent/") or name.startswith("./hermes-agent/") for name in hermes))
                with self.assertRaises(Exception):
                    stage_archive(
                        "opencode-data", seed.paths["opencode-data"], root / "corrupt",
                        inject="corrupt-sqlite",
                    )
                self.assertFalse((root / "corrupt" / "opencode-data.tar.gz").exists())
            finally:
                seed.close()

    def test_failed_check_is_visible_in_summary_and_exit_status(self):
        with tempfile.TemporaryDirectory(prefix="canary-summary-test-") as temporary:
            summary = Path(temporary) / "summary.md"
            checks = Checks("unit-test", summary)
            checks.check("deliberate failure", lambda: (_ for _ in ()).throw(AssertionError("red")))
            self.assertEqual(checks.finish(time.monotonic()), 1)
            content = summary.read_text(encoding="utf-8")
            self.assertIn("**FAIL**", content)
            self.assertIn("deliberate failure", content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
