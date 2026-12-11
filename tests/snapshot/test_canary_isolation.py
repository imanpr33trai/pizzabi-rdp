#!/usr/bin/env python3
"""Static safety checks for the isolated Hermes checkout-exclusion canary.

The checks are intentionally local: no workflow is dispatched, no artifact or
Drive object is read, and no runner or user directory is touched.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/arch-remote.yml"
PERSISTENCE = ROOT / ".github/runner-persistence.json"
EXCLUSIONS = ROOT / ".github/scripts/snapshot-exclusions.txt"
SELECTOR = ROOT / ".github/scripts/select-previous-runner-artifact.js"

CANARY_RUNNER_ID = "pizzabi-canary-exclusion-01"
CANARY_DISPLAY_NAME = "Pizzabi Hermes exclusion canary"
CANARY_SOURCE_REPOSITORY = "imanpr33trai/pizzabi-rdp"
SECONDARY_REPOSITORY = "im4npr33trai/pizzabi-rdp"
HERMES_PIN = "1432f26bd6df5474ce36fb3c77acf4555de283c7"
PRODUCTION_MARKERS = (
    "pizzabi-remote-01",
    "47467788256",
    "15923029277",
    "Pizzabi Ubuntu Remote Runner",
)


def workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def extract_step(step_name: str) -> str:
    lines = workflow_text().splitlines()
    try:
        start = next(
            index
            for index, line in enumerate(lines)
            if line.strip() == "- name: " + step_name
        )
    except StopIteration as error:
        raise AssertionError(f"workflow step not found: {step_name}") from error
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if re.match(r"^      - name: ", lines[index]):
            end = index
            break
    return "\n".join(lines[start:end]) + "\n"


def current_branch_is_canary() -> bool | None:
    for candidate in (
        os.environ.get("GITHUB_HEAD_REF", "").strip(),
        os.environ.get("GITHUB_REF_NAME", "").strip(),
    ):
        if candidate and not candidate.endswith("/merge"):
            return candidate.startswith("canary/") or candidate == "canary"
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    branch = completed.stdout.strip()
    if not branch or branch == "HEAD":
        return None
    return branch.startswith("canary/") or branch == "canary"


class CanaryProfileTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads(PERSISTENCE.read_text(encoding="utf-8"))
        self.text = PERSISTENCE.read_text(encoding="utf-8")

    def test_profile_identity_is_unique_and_isolated(self):
        if current_branch_is_canary() is False:
            self.skipTest("production branch keeps the production profile")
        self.assertEqual(self.config["runner"]["id"], CANARY_RUNNER_ID)
        self.assertEqual(
            self.config["runner"]["display_name"], CANARY_DISPLAY_NAME
        )
        self.assertNotEqual(self.config["runner"]["id"], "pizzabi-remote-01")
        for marker in PRODUCTION_MARKERS:
            self.assertNotIn(marker, self.text)

    def test_restore_profile_has_no_pinned_production_source(self):
        if current_branch_is_canary() is False:
            self.skipTest("production branch keeps the production profile")
        restore = self.config["restore"]
        self.assertEqual(restore["mode"], "latest")
        self.assertIs(restore["allow_empty_initial"], True)
        self.assertEqual(restore["source_repository"], CANARY_SOURCE_REPOSITORY)
        self.assertNotEqual(restore["source_repository"], SECONDARY_REPOSITORY)
        self.assertEqual(
            restore["workflow_path"], ".github/workflows/arch-remote.yml"
        )
        for key in (
            "github_run_id",
            "github_run_number",
            "github_artifact_id",
            "github_artifact_name",
        ):
            self.assertNotIn(key, restore)

    def test_storage_namespace_is_separate_and_disabled(self):
        if current_branch_is_canary() is False:
            self.skipTest("production branch keeps the production profile")
        storage = self.config["storage"]
        self.assertIs(storage["enabled"], False)
        self.assertEqual(storage["root_folder"], "pizzabi-rdp-canary-exclusion")
        self.assertEqual(storage["snapshots_folder"], "canary-exclusion-snapshots")
        self.assertEqual(storage["latest_pointer"], "canary-exclusion-latest.json")
        self.assertNotEqual(storage["root_folder"], "pizzabi-rdp")
        self.assertLessEqual(storage["retention_count"], 2)

    def test_exclusion_rule_is_still_exactly_component_root_scoped(self):
        rules = [
            line.strip()
            for line in EXCLUSIONS.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertEqual(
            [rule for rule in rules if ":" in rule],
            ["hermes-data:/hermes-agent"],
        )


class CanaryWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = workflow_text()

    def test_hermes_pin_is_canary_gated_and_used_by_both_installers(self):
        self.assertIn(
            "HERMES_INSTALL_COMMIT: ${{ startsWith(github.ref, 'refs/heads/canary/') "
            f"&& '{HERMES_PIN}' || '' }}",
            self.workflow,
        )
        self.assertEqual(
            self.workflow.count(
                'HERMES_INSTALL_ARGS+=(--commit "$HERMES_INSTALL_COMMIT")'
            ),
            2,
            "both pre-restore and post-restore install paths must use the pin",
        )
        self.assertEqual(
            self.workflow.count('bash -s -- "${HERMES_INSTALL_ARGS[@]}"'),
            2,
        )
        self.assertEqual(
            self.workflow.count(
                '"$actual_commit" != "$HERMES_INSTALL_COMMIT"'
            ),
            2,
            "both install paths must verify the checked-out commit",
        )

    def test_precondition_blocks_unsafe_canary_dispatch(self):
        step = extract_step("Verify Hermes Exclusion Canary Preconditions")
        self.assertIn("startsWith(steps.persistence.outputs.runner_id, "
                      "'pizzabi-canary-exclusion-')", step)
        self.assertIn("continue_runner", step)
        self.assertIn("predecessor_run_id", step)
        self.assertIn("overlap must be disabled", step.lower())
        self.assertIn("early handoff must be disabled", step.lower())
        self.assertIn("must not pin a production run", step)
        self.assertIn("must not pin a production artifact", step)
        self.assertIn("drive_backup_enabled", step)
        self.assertIn("hermes_checkout_exclusion", step)
        self.assertIn('"$GITHUB_REPOSITORY" = "${{ steps.persistence.outputs.source_repository }}"',
                      step)

    def test_restore_selection_evidence_rejects_production_candidates(self):
        step = extract_step(
            "Verify Hermes Exclusion Canary Restore Selection"
        )
        self.assertIn("CANDIDATES", step)
        self.assertIn("ALLOW_EMPTY_INITIAL", step)
        for marker in PRODUCTION_MARKERS:
            self.assertIn(marker, step)
        self.assertIn(SECONDARY_REPOSITORY, step)
        self.assertIn("linux-remote-workspace-", step)
        self.assertIn("GITHUB_REF_NAME", step)
        self.assertIn("GITHUB_REPOSITORY", step)

    def test_seed_and_state_verification_are_canary_only(self):
        seed = extract_step("Seed Synthetic Hermes Canary State")
        verify = extract_step("Verify Hermes Exclusion Canary State")
        for step in (seed, verify):
            self.assertIn("startsWith(github.ref, 'refs/heads/canary/')", step)
            self.assertIn("pizzabi-canary-exclusion-", step)
            self.assertIn("hermes_checkout_exclusion", step)
        self.assertIn(".hermes/canary-fixture", seed)
        self.assertIn("sessions/canary-session.json", seed)
        self.assertIn("memories/canary-memory.md", seed)
        self.assertNotIn("rm -rf", seed)
        self.assertIn(HERMES_PIN in self.workflow and "HERMES_INSTALL_COMMIT", verify)
        self.assertIn("seed_run_id", verify)
        self.assertIn("CANARY_RESTORE_SELECTED", verify)
        self.assertIn("du -sh --exclude=hermes-agent", verify)

    def test_snapshot_evidence_reports_sizes_and_requires_hermes_data(self):
        step = extract_step("Report Hermes Exclusion Canary Snapshot")
        self.assertIn("hermes-data", step)
        self.assertIn("du -h", step)
        self.assertIn("du -ch", step)
        self.assertIn("pizzabi-canary-exclusion-", step)
        self.assertIn("startsWith(github.ref, 'refs/heads/canary/')", step)

    def test_empty_initial_is_canary_only_in_loader_and_selector(self):
        self.assertIn(
            'if allow_empty_initial and not os.environ.get("GITHUB_REF", "").startswith("refs/heads/canary/")',
            self.workflow,
        )
        selector = SELECTOR.read_text(encoding="utf-8")
        self.assertIn("ALLOW_EMPTY_INITIAL", selector)
        self.assertIn('targetBranch.startsWith("canary/")', selector)
        self.assertIn(
            "Empty-initial restore cannot follow a Drive restore", selector
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
