#!/usr/bin/env python3
"""Static safety tests for default-off runner feature flags and legacy queue behaviour."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/arch-remote.yml"
RESTORE = ROOT / ".github/scripts/restore-snapshot.sh"
EXCLUSIONS = ROOT / ".github/scripts/snapshot-exclusions.txt"

class FeatureFlagTests(unittest.TestCase):
    def test_experimental_flags_default_off_and_are_canary_scoped(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        for name in ("RUNNER_ENABLE_OVERLAP", "RUNNER_ENABLE_EARLY_HANDOFF"):
            self.assertIn(name, workflow)
            self.assertIn("vars." + name + " == 'true'", workflow)
            self.assertIn("|| 'false' }}", workflow)
        self.assertIn("RUNNER_ENABLE_PRODUCTION_FEATURES == 'true'", workflow)
        self.assertIn("startsWith(github.ref, 'refs/heads/canary/')", workflow)

    def test_hermes_exclusion_flag_is_read_from_the_persistence_config(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        # The Hermes exclusion is configuration-driven, not repository-variable
        # driven. It must stay absent from the job-level flag expressions and
        # default to disabled when the config omits it.
        self.assertIn("RUNNER_ENABLE_HERMES_EXCLUSION", workflow)
        self.assertNotIn("vars.RUNNER_ENABLE_HERMES_EXCLUSION", workflow)
        self.assertIn(
            'hermes_checkout_exclusion = features.get("hermes_checkout_exclusion", False)',
            workflow,
        )
        self.assertIn(
            'f"RUNNER_ENABLE_HERMES_EXCLUSION={str(hermes_checkout_exclusion).lower()}\\n"',
            workflow,
        )

    def test_default_path_keeps_global_queue_and_sequential_dispatch(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("|| 'ubuntu-remote-session' }}", workflow)
        self.assertIn("Start Next Remote Runner Session (serialized fallback)", workflow)
        self.assertIn("env.RUNNER_ENABLE_EARLY_HANDOFF != 'true' || env.RUNNER_ENABLE_OVERLAP != 'true'", workflow)
        maintain = workflow[workflow.index("      - name: Maintain Remote Linux Session"):
                            workflow.index("      - name: Flush Herdr Sessions Before Snapshot")]
        condition = maintain[maintain.index('if [[ "$CONTINUE_RUNNER"'):maintain.index("SLEEP_FOR=")]
        self.assertIn('"$RUNNER_ENABLE_EARLY_HANDOFF" == "true"', condition)
        self.assertIn('"$RUNNER_ENABLE_OVERLAP" == "true"', condition)

    def test_hermes_exclusion_is_opt_in_and_exclusion_rules_are_unchanged(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        restore = RESTORE.read_text(encoding="utf-8")
        self.assertIn('[ "$RUNNER_ENABLE_HERMES_EXCLUSION" = "true" ]', workflow)
        self.assertIn('[ "${RUNNER_ENABLE_HERMES_EXCLUSION:-false}" = "true" ]', restore)
        self.assertIn("hermes-data:/hermes-agent", EXCLUSIONS.read_text(encoding="utf-8"))

if __name__ == "__main__":
    unittest.main(verbosity=2)
