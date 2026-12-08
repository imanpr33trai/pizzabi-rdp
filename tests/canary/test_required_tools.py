#!/usr/bin/env python3
"""Prove required-tool absence fails the public canary entrypoint, never skips."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from canary_common import REPO

RUNNER = REPO / "tests" / "canary" / "run_real_scripts.py"
TOOLS = ("rsync", "sqlite3", "tar", "gzip", "git", "docker")


class RequiredToolFailureTests(unittest.TestCase):
    def run_without(self, missing: str, root: Path) -> tuple[subprocess.CompletedProcess[str], dict]:
        binary = root / "bin"
        binary.mkdir()
        for tool in TOOLS:
            if tool == missing:
                continue
            path = binary / tool
            path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            path.chmod(0o755)
        report = root / "report.json"
        env = dict(os.environ)
        env["PATH"] = str(binary)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = subprocess.run(
            [sys.executable, str(RUNNER), "--scenario", "restore-in-place",
             "--report", str(report)],
            cwd=REPO, env=env, text=True, capture_output=True, check=False,
        )
        self.assertTrue(report.is_file(), "missing-tool run did not emit its failure report")
        return result, json.loads(report.read_text(encoding="utf-8"))

    def test_missing_required_tools_fail_before_scenario(self):
        for missing in ("rsync", "sqlite3", "docker"):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory(
                prefix=f"canary-missing-{missing}-"
            ) as temporary:
                result, report = self.run_without(missing, Path(temporary))
                combined = result.stdout + result.stderr
                self.assertEqual(result.returncode, 1, combined)
                self.assertIn("required tools / Docker", result.stdout)
                self.assertIn("**FAIL**", result.stdout)
                self.assertNotIn("**SKIP**", result.stdout)
                self.assertEqual(report["result"], "FAIL")
                self.assertFalse(report["runtime_verified"])
                self.assertEqual(
                    [check["name"] for check in report["checks"]],
                    ["required tools / Docker"],
                )
                self.assertIn(missing, combined.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
