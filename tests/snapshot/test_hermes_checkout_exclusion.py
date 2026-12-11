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
    "tools/tool.sh": "#!/bin/sh\necho synthetic\n",
}

RETAINED_FIXTURE_PATHS = [
    "config.yaml",
    ".env",
    "credentials/auth.json",
    "databases/hermes.db",
    "memories/notes.md",
    "sessions/session-1.json",
    "plugins/plugin.py",
    "tools/tool.sh",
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
    """The exclusion rule must drop only the root hermes-agent checkout."""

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
        # The root checkout is still excluded.
        self.assertFalse(staged.joinpath("hermes-agent").exists())

    def test_exclusions_file_keeps_only_the_root_agent_rule(self):
        rules = [
            line.strip()
            for line in EXCLUSIONS.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        scoped = [rule for rule in rules if ":" in rule]
        self.assertEqual(scoped, ["hermes-data:/hermes-agent"])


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

    def run_step(self, features, ref="refs/heads/canary/hermes-exclusion-fix"):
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

    def test_enabled_flag_writes_one_env_entry_with_a_real_newline(self):
        completed = self.run_step({"hermes_checkout_exclusion": True})
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(
            self.env_file.read_bytes(),
            b"RUNNER_ENABLE_HERMES_EXCLUSION=true\n",
            "the environment file must contain exactly one terminated entry",
        )
        entries = self.env_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(entries, ["RUNNER_ENABLE_HERMES_EXCLUSION=true"])
        key, _, value = entries[0].partition("=")
        self.assertEqual(key, "RUNNER_ENABLE_HERMES_EXCLUSION")
        self.assertEqual(value, "true")
        self.assertNotIn("\\n", value)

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
            self.env_file.read_bytes(), b"RUNNER_ENABLE_HERMES_EXCLUSION=false\n"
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

    def test_repository_config_declares_a_boolean_feature_flag(self):
        config = json.loads(PERSISTENCE.read_text(encoding="utf-8"))
        features = config.get("features", {})
        self.assertIsInstance(features, dict)
        if "hermes_checkout_exclusion" in features:
            self.assertIsInstance(features["hermes_checkout_exclusion"], bool)

    def test_canary_example_config_enables_the_hermes_checkout_exclusion(self):
        config = json.loads(
            (ROOT / ".github/runner-persistence.canary.example.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIs(
            config.get("features", {}).get("hermes_checkout_exclusion"), True,
            "the canary persistence profile must enable the feature",
        )

    def test_canary_branch_enables_the_hermes_checkout_exclusion(self):
        config = json.loads(PERSISTENCE.read_text(encoding="utf-8"))
        enabled = config.get("features", {}).get("hermes_checkout_exclusion", False)
        self.assertIsInstance(enabled, bool)
        on_canary = current_branch_is_canary()
        if on_canary is True:
            self.assertIs(
                enabled, True,
                "the canary branch must enable the feature; production stays disabled",
            )
        elif on_canary is False:
            self.assertIs(
                enabled, False,
                "a non-canary branch must keep the exclusion disabled",
            )

    def test_empty_initial_bootstrap_is_reported_on_canary(self):
        completed = self.run_step({"hermes_checkout_exclusion": True})
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn(
            "Canary empty-initial restore allowed: true", completed.stdout
        )
        outputs = self.output_file.read_text(encoding="utf-8")
        self.assertIn("allow_empty_initial=true", outputs)

    def test_empty_initial_bootstrap_is_rejected_outside_canary(self):
        completed = self.run_step(
            {"hermes_checkout_exclusion": True}, ref="refs/heads/Singh"
        )
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn(
            "restore.allow_empty_initial is only supported on canary/* branches",
            completed.stderr + completed.stdout,
        )


def current_branch_is_canary() -> bool | None:
    """Best-effort branch detection for branch-specific config assertions.

    Returns True on a canary branch, False on a known non-canary branch, and
    None when the branch cannot be determined (detached CI checkouts, exports
    without git metadata). An unknown branch skips the branch-specific
    assertion instead of guessing.
    """
    candidates = [
        os.environ.get("GITHUB_HEAD_REF", "").strip(),
        os.environ.get("GITHUB_REF_NAME", "").strip(),
    ]
    for candidate in candidates:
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


class RestoreSafetyTests(unittest.TestCase):
    """Restoring an archive without hermes-agent must not erase the checkout."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hermes-restore-")
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_absent_agent_entry_keeps_the_existing_checkout(self):
        source = write_snapshot(
            self.root / "snapshot",
            {
                "config.yaml": b"restored-config",
                ".env": b"HERMES_API_KEY=synthetic-placeholder\n",
                "credentials/auth.json": b'{"token": "synthetic-placeholder"}\n',
                "databases/hermes.db": b"synthetic-database-bytes\n",
                "memories/notes.md": b"synthetic memory\n",
                "sessions/session-1.json": b'{"session": "synthetic"}\n',
                "plugins/plugin.py": b"# synthetic plugin\n",
                "tools/tool.sh": b"#!/bin/sh\n",
            },
            "61",
        )
        target = self.root / "target"
        hermes = target / "remote-hermes-data"
        (hermes / "hermes-agent" / ".git").mkdir(parents=True)
        (hermes / "hermes-agent" / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        (hermes / "hermes-agent" / "prepared.py").write_text("prepared", encoding="utf-8")
        (hermes / "stale.txt").write_text("replace-me", encoding="utf-8")

        result = subprocess.run(
            ["bash", str(RESTORE), str(source), str(target), "61", "artifact-61",
             str(self.root / "summary"), str(self.root / "verified")],
            env={**os.environ, "RUNNER_ENABLE_HERMES_EXCLUSION": "true"},
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            (hermes / "hermes-agent" / "prepared.py").read_text(), "prepared"
        )
        self.assertEqual(
            (hermes / "hermes-agent" / ".git" / "HEAD").read_text(), "ref: refs/heads/main\n"
        )
        self.assertEqual((hermes / "config.yaml").read_bytes(), b"restored-config")
        self.assertEqual(
            (hermes / "credentials" / "auth.json").read_bytes(),
            b'{"token": "synthetic-placeholder"}\n',
        )
        self.assertEqual(
            (hermes / "databases" / "hermes.db").read_bytes(), b"synthetic-database-bytes\n"
        )
        self.assertTrue((hermes / "memories" / "notes.md").is_file())
        self.assertTrue((hermes / "sessions" / "session-1.json").is_file())
        self.assertTrue((hermes / "plugins" / "plugin.py").is_file())
        self.assertTrue((hermes / "tools" / "tool.sh").is_file())
        self.assertFalse((hermes / "stale.txt").exists())

    def test_archived_agent_entry_never_replaces_the_preserved_checkout(self):
        source = write_snapshot(
            self.root / "snapshot",
            {
                "config.yaml": b"restored-config",
                "hermes-agent/old.py": b"archived-code",
            },
            "62",
        )
        target = self.root / "target"
        hermes = target / "remote-hermes-data"
        (hermes / "hermes-agent").mkdir(parents=True)
        (hermes / "hermes-agent" / "prepared.py").write_text("prepared", encoding="utf-8")

        result = subprocess.run(
            ["bash", str(RESTORE), str(source), str(target), "62", "artifact-62",
             str(self.root / "summary"), str(self.root / "verified")],
            env={**os.environ, "RUNNER_ENABLE_HERMES_EXCLUSION": "true"},
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            (hermes / "hermes-agent" / "prepared.py").read_text(), "prepared"
        )
        self.assertFalse((hermes / "hermes-agent" / "old.py").exists())


class InstallerRecreationTests(unittest.TestCase):
    """The post-restore installer must recreate a missing hermes-agent checkout."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hermes-installer-")
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        (self.home / ".hermes").mkdir(parents=True)
        (self.home / ".local" / "bin").mkdir(parents=True)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.installer_marker = self.root / "installer-ran"
        self.curl = self.bin / "curl"
        self.curl.write_text(
            "#!/usr/bin/env bash\n"
            f"printf 'ran\\n' >> '{self.installer_marker}'\n"
            "cat <<'INSTALL'\n"
            'mkdir -p "$HOME/.hermes/hermes-agent/.git"\n'
            'printf "ref: refs/heads/main\\n" > "$HOME/.hermes/hermes-agent/.git/HEAD"\n'
            'mkdir -p "$HOME/.local/bin"\n'
            "cat > \"$HOME/.local/bin/hermes\" <<'CLI'\n"
            "#!/usr/bin/env bash\n"
            'if [ "${1:-}" = "--help" ]; then echo "hermes help"; exit 0; fi\n'
            'if [ "${1:-}" = "gateway" ]; then sleep 30; exit 0; fi\n'
            "exit 0\n"
            "CLI\n"
            "chmod +x \"$HOME/.local/bin/hermes\"\n"
            "INSTALL\n",
            encoding="utf-8",
        )
        self.curl.chmod(0o755)

    def tearDown(self):
        self.temp.cleanup()

    def run_post_restore(self) -> subprocess.CompletedProcess:
        script = extract_heredoc("HERMES_POST_RESTORE")
        env = {
            **os.environ,
            "HOME": str(self.home),
            "PATH": f"{self.bin}:{self.home / '.local' / 'bin'}:{os.environ['PATH']}",
        }
        return subprocess.run(
            ["bash", "-c", script], env=env, text=True, capture_output=True, check=False,
        )

    def test_installer_recreates_a_missing_checkout(self):
        completed = self.run_post_restore()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn("installing after restore", completed.stdout)
        self.assertTrue(self.installer_marker.exists())
        self.assertTrue((self.home / ".hermes" / "hermes-agent" / ".git").is_dir())
        self.assertTrue((self.home / ".local" / "bin" / "hermes").is_file())

    def test_intact_checkout_is_kept_and_the_installer_is_skipped(self):
        checkout = self.home / ".hermes" / "hermes-agent" / ".git"
        checkout.mkdir(parents=True)
        (checkout / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        cli = self.home / ".local" / "bin" / "hermes"
        cli.write_text(
            "#!/usr/bin/env bash\n"
            'if [ "${1:-}" = "--help" ]; then echo "hermes help"; exit 0; fi\n'
            "exit 0\n",
            encoding="utf-8",
        )
        cli.chmod(0o755)

        completed = self.run_post_restore()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn("skipping a second install", completed.stdout)
        self.assertFalse(
            self.installer_marker.exists(),
            "an intact checkout must not trigger a reinstall",
        )
        self.assertTrue((checkout / "HEAD").is_file())


class WorkflowWiringTests(unittest.TestCase):
    """The workflow must pass the flag into staging and archive auditing."""

    def test_snapshot_step_uses_the_exclusions_file_for_both_paths(self):
        snapshot_step = extract_step_run("Create Workspace Snapshot")
        self.assertIn('[ "$name" = "hermes-data" ]', snapshot_step)
        self.assertIn('[ "$RUNNER_ENABLE_HERMES_EXCLUSION" = "true" ]', snapshot_step)
        self.assertIn(
            'exclusions_file="$GITHUB_WORKSPACE/.github/scripts/snapshot-exclusions.txt"',
            snapshot_step,
        )
        self.assertIn(
            '--exclusions "$exclusions_file" --component "$name" --print-tar-args',
            snapshot_step,
        )
        self.assertIn(
            '--exclusions "$exclusions_file" --component "$name" --print-rsync-args',
            snapshot_step,
        )

    def test_restore_helper_honours_the_exclusion_flag(self):
        restore = RESTORE.read_text(encoding="utf-8")
        self.assertIn('[ "${RUNNER_ENABLE_HERMES_EXCLUSION:-false}" = "true" ]', restore)
        self.assertIn('preserve_top_level="hermes-agent"', restore)


if __name__ == "__main__":
    unittest.main(verbosity=2)
