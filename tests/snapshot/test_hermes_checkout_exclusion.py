#!/usr/bin/env python3
"""Fixture-based validation of the Hermes checkout exclusion feature flag.

Every test works on synthetic directories created inside a temporary folder.
No runner directory, mounted volume, credential store, or real user state is
read or written.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import socket
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github/scripts"
WORKFLOW = ROOT / ".github/workflows/arch-remote.yml"
EXCLUSIONS = SCRIPTS / "snapshot-exclusions.txt"
AUDIT = SCRIPTS / "audit_archive.py"
RESTORE = SCRIPTS / "restore-snapshot.sh"
PERSISTENCE = ROOT / ".github/runner-persistence.json"

# Synthetic representative content. None of it is real user data.
HERMES_FIXTURE_FILES = {
    "hermes-agent/.git/HEAD": "ref: refs/heads/main\n",
    "hermes-agent/.git/config": "[core]\n\trepositoryformatversion = 0\n",
    "hermes-agent/source-files/main.py": "print('synthetic hermes source')\n",
    "config.yaml": "model: synthetic-hermes\n",
    ".env": "HERMES_API_KEY=synthetic-placeholder\n",
    "credentials/auth.json": '{"token": "synthetic-placeholder"}\n',
    "databases/hermes.db": "synthetic-database-bytes\n",
    "memories/notes.md": "synthetic memory\n",
    "sessions/session-1.json": '{"session": "synthetic"}\n',
    "plugins/plugin.py": "# synthetic plugin\n",
    "tools/tool.sh": "#!/bin/sh\necho synthetic root tool\n",
    "plugins/tools/plugin-tool.sh": "#!/bin/sh\necho synthetic nested tool\n",
}

RETAINED_FIXTURE_PATHS = [
    "config.yaml",
    ".env",
    "credentials/auth.json",
    "databases/hermes.db",
    "memories/notes.md",
    "sessions/session-1.json",
    "plugins/plugin.py",
    "plugins/tools/plugin-tool.sh",
]


def workflow_lines() -> list[str]:
    return WORKFLOW.read_text(encoding="utf-8").splitlines()


def extract_step_run(step_name: str) -> str:
    """Return the dedented `run:` body of a workflow step."""
    lines = workflow_lines()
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
    body = []
    for line in lines[run_start + 1:]:
        if line.strip() and (len(line) - len(line.lstrip())) <= run_indent:
            break
        body.append(line[run_indent + 2:] if line.strip() else "")
    return "\n".join(body) + "\n"


def extract_heredoc(marker: str) -> str:
    """Return the dedented body of a quoted heredoc in the workflow."""
    lines = workflow_lines()
    try:
        start = next(
            index
            for index, line in enumerate(lines)
            if line.rstrip().endswith("<<'" + marker + "'")
        )
    except StopIteration as error:
        raise AssertionError(f"heredoc not found: {marker}") from error
    body = []
    for line in lines[start + 1:]:
        if line.strip() == marker:
            break
        body.append(line)
    indents = [len(line) - len(line.lstrip()) for line in body if line.strip()]
    indent = min(indents) if indents else 0
    return "\n".join(line[indent:] if line.strip() else "" for line in body) + "\n"


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def make_tar(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))


def build_fixture(root: Path) -> Path:
    """Create a synthetic .hermes tree and return its path."""
    for relative, payload in HERMES_FIXTURE_FILES.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload, encoding="utf-8")
    (root / "hermes-agent" / ".git" / "objects").mkdir(parents=True, exist_ok=True)
    return root


def audit_args(component: str, exclusions: Path, kind: str) -> list[str]:
    completed = subprocess.run(
        ["python3", str(AUDIT), "--exclusions", str(exclusions),
         "--component", component, f"--print-{kind}-args"],
        text=True, capture_output=True, check=True,
    )
    return completed.stdout.splitlines()


def stage_and_archive(source: Path, staged: Path, archive: Path,
                      exclusions: Path, component: str = "hermes-data"):
    """Run the production staging (rsync) and archiving (tar) commands."""
    staged.mkdir(parents=True, exist_ok=True)
    rsync_args = audit_args(component, exclusions, "rsync")
    subprocess.run(
        ["rsync", "-a", *rsync_args, str(source) + "/", str(staged) + "/"],
        check=True, text=True, capture_output=True,
    )
    tar_args = audit_args(component, exclusions, "tar")
    subprocess.run(
        ["tar", *tar_args, "-czf", str(archive), "-C", str(staged), "."],
        check=True, text=True, capture_output=True,
    )
    return staged, archive


def run_audit(source: Path, archive: Path, exclusions: Path,
              component: str = "hermes-data"):
    return subprocess.run(
        ["python3", str(AUDIT), "--source", str(source), "--archive", str(archive),
         "--exclusions", str(exclusions), "--component", component],
        text=True, capture_output=True, check=False,
    )


def archive_names(archive: Path) -> set[str]:
    with tarfile.open(archive, "r:gz") as handle:
        return set(handle.getnames())


def write_snapshot(root: Path, members: dict[str, bytes], run_id: str) -> Path:
    """Build a manifest snapshot exactly like the runner publishes."""
    root.mkdir(parents=True, exist_ok=True)
    make_tar(root / "hermes-data.tar.gz", members)
    manifest = {
        "artifact_name": f"artifact-{run_id}",
        "runner_id": "runner",
        "run_id": run_id,
        "run_number": run_id,
        "run_attempt": "1",
        "sha": "deadbeef",
        "ref": "refs/heads/canary/hermes-exclusion-fix",
        "created_at": "2026-12-11T00:00:00Z",
        "successful_archives": ["hermes-data"],
        "failed_archives": [],
        "carried_forward": {},
    }
    manifest_path = root / "snapshot-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    files = [manifest_path, root / "hermes-data.tar.gz"]
    (root / "checksums.sha256").write_text(
        "".join(f"{digest(path)}  {path.name}\n" for path in files), encoding="utf-8"
    )
    return root


def persistence_config(features) -> dict:
    config = json.loads(PERSISTENCE.read_text(encoding="utf-8"))
    if features is None:
        config.pop("features", None)
    else:
        config["features"] = features
    return config


class HermesFixtureExclusionTests(unittest.TestCase):
    """The rules drop only the root checkout and root tools cache."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hermes-fixture-")
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_enabled_exclusion_drops_only_the_root_agent_checkout(self):
        source = build_fixture(self.root / "hermes")
        staged, archive = stage_and_archive(
            source, self.root / "staged", self.root / "hermes-data.tar.gz", EXCLUSIONS
        )

        self.assertFalse(staged.joinpath("hermes-agent").exists())
        self.assertFalse(staged.joinpath("tools").exists())
        self.assertTrue(staged.joinpath("plugins/tools/plugin-tool.sh").is_file())
        for relative in RETAINED_FIXTURE_PATHS:
            self.assertTrue(staged.joinpath(relative).is_file(), relative)

        names = archive_names(archive)
        self.assertFalse(
            any(name == "./hermes-agent" or name.startswith("./hermes-agent/")
                for name in names),
            names,
        )
        for relative in RETAINED_FIXTURE_PATHS:
            self.assertIn("./" + relative, names)

    def test_archive_audit_agrees_with_staging_exclusion(self):
        source = build_fixture(self.root / "hermes")
        staged, archive = stage_and_archive(
            source, self.root / "staged", self.root / "hermes-data.tar.gz", EXCLUSIONS
        )
        audited = run_audit(staged, archive, EXCLUSIONS)
        self.assertEqual(audited.returncode, 0, audited.stdout + audited.stderr)
        self.assertIn("AUDIT OK", audited.stdout)

        # The audit is meaningful: state that is missing from the archive must
        # be detected instead of silently accepted.
        (staged / "memories" / "new-note.md").write_text("new", encoding="utf-8")
        broken = run_audit(staged, archive, EXCLUSIONS)
        self.assertEqual(broken.returncode, 1, broken.stdout + broken.stderr)
        self.assertIn("AUDIT FAIL", broken.stdout)
        self.assertIn("memories/new-note.md", broken.stdout)

    def test_disabled_flag_keeps_the_full_hermes_snapshot(self):
        source = build_fixture(self.root / "hermes")
        # The workflow passes /dev/null for the hermes component when the
        # feature flag is disabled.
        staged, archive = stage_and_archive(
            source, self.root / "staged", self.root / "hermes-data.tar.gz",
            Path("/dev/null"),
        )
        self.assertTrue(staged.joinpath("hermes-agent/source-files/main.py").is_file())
        self.assertTrue(staged.joinpath("tools/tool.sh").is_file())
        names = archive_names(archive)
        self.assertIn("./hermes-agent/source-files/main.py", names)
        for relative in RETAINED_FIXTURE_PATHS:
            self.assertIn("./" + relative, names)
        audited = run_audit(staged, archive, Path("/dev/null"))
        self.assertEqual(audited.returncode, 0, audited.stdout + audited.stderr)

    def test_rule_stays_scoped_to_the_hermes_component(self):
        source = build_fixture(self.root / "hermes")
        staged, _ = stage_and_archive(
            source, self.root / "staged-workspace", self.root / "workspace.tar.gz",
            EXCLUSIONS, component="workspace",
        )
        self.assertTrue(staged.joinpath("hermes-agent/source-files/main.py").is_file())

    def test_nested_directory_named_hermes_agent_is_retained(self):
        # Only the component-root checkout may be dropped. A nested directory
        # with the same name is user state and must survive the snapshot.
        source = build_fixture(self.root / "hermes")
        nested = source / "plugins" / "hermes-agent" / "plugin.py"
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_text("# synthetic nested plugin\n", encoding="utf-8")
        nested_state = source / "sessions" / "hermes-agent" / "session.json"
        nested_state.parent.mkdir(parents=True, exist_ok=True)
        nested_state.write_text('{"session": "synthetic"}\n', encoding="utf-8")

        staged, archive = stage_and_archive(
            source, self.root / "staged", self.root / "hermes-data.tar.gz", EXCLUSIONS
        )
        self.assertTrue(staged.joinpath("plugins/hermes-agent/plugin.py").is_file())
        self.assertTrue(staged.joinpath("sessions/hermes-agent/session.json").is_file())
        names = archive_names(archive)
        self.assertIn("./plugins/hermes-agent/plugin.py", names)
        self.assertIn("./sessions/hermes-agent/session.json", names)
        # Only the root checkout and root tools cache are excluded.
        self.assertFalse(staged.joinpath("hermes-agent").exists())
        self.assertFalse(staged.joinpath("tools").exists())
        self.assertTrue(staged.joinpath("plugins/tools/plugin-tool.sh").is_file())

    def test_exclusions_file_contains_expected_component_scoped_rules(self):
        rules = [
            line.strip()
            for line in EXCLUSIONS.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        scoped = [rule for rule in rules if ":" in rule]
        self.assertEqual(
            scoped,
            [
                "omp-data:/run/daemon/daemon.sock",
                "omp-data:/run/daemon/touch.sock",
                "hermes-data:/hermes-agent",
                "hermes-data:/tools",
            ],
        )

    def test_omp_daemon_sockets_are_excluded_but_agent_state_is_archived(self):
        with tempfile.TemporaryDirectory(prefix="omp-socket-fixture-") as temp:
            root = Path(temp)
            source = root / "omp"
            daemon = source / "run" / "daemon"
            daemon.mkdir(parents=True)
            state = source / "sessions" / "session.json"
            state.parent.mkdir(parents=True)
            state.write_text('{"session": "synthetic"}\\n', encoding="utf-8")

            sockets = []
            try:
                for name in ("daemon.sock", "touch.sock"):
                    endpoint = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    endpoint.bind(str(daemon / name))
                    sockets.append(endpoint)

                staged, archive = stage_and_archive(
                    source, root / "staged", root / "omp-data.tar.gz",
                    EXCLUSIONS, component="omp-data",
                )
                self.assertFalse((staged / "run" / "daemon" / "daemon.sock").exists())
                self.assertFalse((staged / "run" / "daemon" / "touch.sock").exists())
                self.assertEqual(
                    (staged / "sessions" / "session.json").read_text(encoding="utf-8"),
                    '{"session": "synthetic"}\\n',
                )
                audited = run_audit(staged, archive, EXCLUSIONS, component="omp-data")
                self.assertEqual(audited.returncode, 0, audited.stdout + audited.stderr)
            finally:
                for endpoint in sockets:
                    endpoint.close()


class PersistenceFeatureFlagTests(unittest.TestCase):
    """The persistence step must export exactly one valid env entry."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hermes-persistence-")
        self.root = Path(self.temp.name)
        (self.root / ".github").mkdir(parents=True, exist_ok=True)
        self.env_file = self.root / "github-env"
        self.output_file = self.root / "github-output"
        self.env_file.write_text("", encoding="utf-8")
        self.output_file.write_text("", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def run_step(self, features, ref="refs/heads/Singh"):
        (self.root / ".github" / "runner-persistence.json").write_text(
            json.dumps(persistence_config(features), indent=2) + "\n", encoding="utf-8"
        )
        env = {
            **os.environ,
            "GITHUB_ENV": str(self.env_file),
            "GITHUB_OUTPUT": str(self.output_file),
            "GITHUB_REF": ref,
        }
        return subprocess.run(
            ["bash", "-c", extract_step_run("Load Runner Persistence Configuration")],
            cwd=self.root, env=env, text=True, capture_output=True, check=False,
        )

    def test_enabled_flag_writes_all_validated_env_entries_with_real_newlines(self):
        completed = self.run_step({"hermes_checkout_exclusion": True})
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        entries = [
            "RUNNER_ENABLE_PRODUCTION_FEATURES=false",
            "RUNNER_ENABLE_OVERLAP=false",
            "RUNNER_ENABLE_EARLY_HANDOFF=false",
            "RUNNER_ENABLE_HERMES_EXCLUSION=true",
        ]
        self.assertEqual(
            self.env_file.read_bytes(),
            ("\n".join(entries) + "\n").encode(),
            "each validated feature must be exported as one terminated environment entry",
        )
        self.assertEqual(self.env_file.read_text(encoding="utf-8").splitlines(), entries)
        for entry in entries:
            key, separator, value = entry.partition("=")
            self.assertEqual(separator, "=")
            self.assertTrue(key.startswith("RUNNER_ENABLE_"))
            self.assertIn(value, ("true", "false"))
            self.assertNotIn("\n", value)

    def test_diagnostic_reports_the_configured_value(self):
        completed = self.run_step({"hermes_checkout_exclusion": True})
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn(
            "Hermes checkout exclusion from config: true", completed.stdout
        )
        self.assertNotIn("sed:", completed.stderr)

    def test_missing_feature_flag_disables_the_exclusion(self):
        completed = self.run_step(None)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(
            self.env_file.read_text(encoding="utf-8").splitlines(),
            [
                "RUNNER_ENABLE_PRODUCTION_FEATURES=false",
                "RUNNER_ENABLE_OVERLAP=false",
                "RUNNER_ENABLE_EARLY_HANDOFF=false",
                "RUNNER_ENABLE_HERMES_EXCLUSION=false",
            ],
        )
        self.assertIn(
            "Hermes checkout exclusion from config: false", completed.stdout
        )

    def test_malformed_feature_flag_fails_without_excluding_anything(self):
        for malformed in ("true", 1, ["true"], {"enabled": True}):
            with self.subTest(value=malformed):
                self.env_file.write_text("", encoding="utf-8")
                completed = self.run_step({"hermes_checkout_exclusion": malformed})
                self.assertNotEqual(completed.returncode, 0, completed.stdout)
                self.assertIn(
                    "features.hermes_checkout_exclusion must be true or false",
                    completed.stderr + completed.stdout,
                )
                self.assertEqual(
                    self.env_file.read_bytes(), b"",
                    "a rejected configuration must not export a partial flag",
                )

    def test_production_profile_enables_exclusion_without_changing_restore_identity(self):
        config = json.loads(PERSISTENCE.read_text(encoding="utf-8"))
        self.assertIs(
            config.get("features", {}).get("hermes_checkout_exclusion"), True
        )
        self.assertEqual(config["runner"]["id"], "pizzabi-remote-01")
        self.assertEqual(
            config["restore"]["source_repository"], "im4npr33trai/pizzabi-rdp"
        )
        restore = config["restore"]
        self.assertIn(restore["mode"], ("latest", "pinned"))
        if restore["mode"] == "pinned":
            for key in (
                "github_run_number",
                "github_run_id",
                "github_artifact_id",
                "github_artifact_name",
            ):
                with self.subTest(pinned_restore_identity=key):
                    self.assertTrue(restore.get(key), f"pinned restore is missing {key}")



if __name__ == "__main__":
    unittest.main(verbosity=2)
