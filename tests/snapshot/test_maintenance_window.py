#!/usr/bin/env python3
"""Regression tests for the bounded workflow_dispatch maintenance window."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/arch-remote.yml"


def extract_step_run(step_name: str) -> str:
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    try:
        step_start = next(
            index
            for index, line in enumerate(lines)
            if line.strip() == "- name: " + step_name
        )
    except StopIteration as error:
        raise AssertionError(f"workflow step not found: {step_name}") from error

    run_start = None
    for index in range(step_start, len(lines)):
        if lines[index].strip() == "run: |":
            run_start = index
            break
    if run_start is None:
        raise AssertionError(f"workflow step has no run block: {step_name}")

    run_indent = len(lines[run_start]) - len(lines[run_start].lstrip())
    block = []
    for line in lines[run_start + 1:]:
        if line.strip() and (len(line) - len(line.lstrip())) <= run_indent:
            break
        block.append(line[run_indent + 2:] if line.strip() else "")
    return "\n".join(block) + "\n"


def run_validation(value: str | None) -> subprocess.CompletedProcess:
    script = extract_step_run("Validate Maintenance Duration")
    env = {
        **os.environ,
        "JOB_STARTED_EPOCH": str(int(time.time())),
    }
    if value is not None:
        env["MAINTENANCE_MINUTES_INPUT"] = value
    else:
        env.pop("MAINTENANCE_MINUTES_INPUT", None)
    with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8") as output:
        env["GITHUB_OUTPUT"] = output.name
        completed = subprocess.run(
            ["bash", "-c", script],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        output.seek(0)
        completed.github_output = output.read()
    return completed


class MaintenanceWindowTests(unittest.TestCase):
    def test_default_is_340_minutes(self):
        completed = run_validation(None)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn("minutes=340", completed.github_output)
        self.assertIn("Configured maintenance duration: 340 minutes", completed.stdout)

    def test_empty_input_keeps_default(self):
        completed = run_validation("")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn("minutes=340", completed.github_output)

    def test_test_window_resolves_to_20_minutes(self):
        completed = run_validation("20")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn("minutes=20", completed.github_output)
        self.assertNotIn("minutes=340", completed.github_output)

    def test_upper_bound_is_accepted(self):
        completed = run_validation("340")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn("minutes=340", completed.github_output)

    def test_invalid_values_are_rejected_before_container_start(self):
        for value in ("19", "341", "0", "-1", "abc", "20.5", " 20", "20 ", "020", "1e2"):
            with self.subTest(value=value):
                completed = run_validation(value)
                self.assertNotEqual(
                    completed.returncode,
                    0,
                    f"{value!r} should be rejected\n{completed.stdout}\n{completed.stderr}",
                )
                self.assertIn("::error::maintenance_minutes", completed.stdout)
                self.assertNotIn("minutes=", completed.github_output)

    def test_validation_precedes_container_start(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertLess(
            workflow.index("Validate Maintenance Duration"),
            workflow.index("Start Headless Ubuntu 24.04 Container"),
        )

    def test_dispatch_input_defaults_to_340(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertRegex(
            workflow,
            re.compile(
                r"maintenance_minutes:\s*\n\s+description: .*\n\s+required: false\s*\n"
                r'\s+default: "340"\s*\n\s+type: string',
            ),
        )

    def test_maintain_step_uses_validated_window_and_job_start(self):
        maintain = extract_step_run("Maintain Remote Linux Session")
        self.assertIn(
            "MAINTENANCE_MINUTES: ${{ steps.maintenance_window.outputs.minutes }}",
            WORKFLOW.read_text(encoding="utf-8"),
        )
        self.assertIn("SESSION_LIFETIME_SECONDS=$((MAINTENANCE_MINUTES * 60))", maintain)
        self.assertIn(
            "ROTATION_DEADLINE_EPOCH=$((JOB_STARTED_EPOCH + SESSION_LIFETIME_SECONDS))",
            maintain,
        )
        self.assertNotIn("340 * 60", maintain)
        self.assertEqual(
            maintain.count("while (( $(date +%s) < ROTATION_DEADLINE_EPOCH ))"),
            1,
            "the workflow must keep exactly one maintenance timer",
        )

    def test_maintain_revalidates_missing_output_and_prints_deadline(self):
        maintain = extract_step_run("Maintain Remote Linux Session")
        self.assertIn("Maintenance duration was not validated", maintain)
        self.assertIn("Calculated rotation deadline:", maintain)
        self.assertIn('date -u -d "@$ROTATION_DEADLINE_EPOCH"', maintain)

    def test_experimental_flags_remain_disabled_in_default_path(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        for name in (
            "RUNNER_ENABLE_OVERLAP",
            "RUNNER_ENABLE_EARLY_HANDOFF",
        ):
            self.assertIn(
                name + ": ${{ (startsWith(github.ref, 'refs/heads/canary/') || "
                "vars.RUNNER_ENABLE_PRODUCTION_FEATURES == 'true') && vars." + name +
                " == 'true' || 'false' }}",
                workflow,
            )
        # The Hermes exclusion no longer comes from a repository variable. It is
        # read from the persistence profile and defaults to disabled when the
        # feature key is absent.
        self.assertNotIn("vars.RUNNER_ENABLE_HERMES_EXCLUSION", workflow)
        self.assertIn(
            'hermes_checkout_exclusion = features.get("hermes_checkout_exclusion", False)',
            workflow,
        )

    def test_successor_dispatch_still_requires_continue_runner(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        dispatch = workflow[workflow.index("Start Next Remote Runner Session"):]
        self.assertIn("inputs.continue_runner", dispatch)
        self.assertIn("steps.maintain.outputs.rotation_due == 'true'", dispatch)


if __name__ == "__main__":
    unittest.main(verbosity=2)
