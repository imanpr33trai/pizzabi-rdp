#!/usr/bin/env python3
"""Validate Level 2 canary identity, storage, and artifact isolation."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

PRIMARY_REPOSITORY = "imanpr33trai/pizzabi-rdp"
PRODUCTION_REPOSITORY = "im4npr33trai/pizzabi-rdp"
PRODUCTION_WORKFLOW = ".github/workflows/arch-remote.yml"
PRODUCTION_ARTIFACT_PREFIX = "linux-remote-workspace-"
PRODUCTION_DRIVE_SCOPE = "pizzabi-rdp/runners/pizzabi-remote-01"
CONFIG = Path(__file__).resolve().parents[2] / ".github" / "runner-persistence.canary-real-scripts.json"


class PreflightError(ValueError):
    pass


def load_config(path: Path = CONFIG) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def artifact_allowed(selector: str, workflow_path: str, name: str, config: dict) -> bool:
    """Independent artifact policy used by canary tests; no GitHub calls are made."""
    if selector == "production":
        if workflow_path != PRODUCTION_WORKFLOW or not name.startswith(PRODUCTION_ARTIFACT_PREFIX):
            return False
        return config["runner"]["id"] not in name and "pizzabi-canary-" not in name
    if selector == "canary":
        return (
            workflow_path == config["restore"]["workflow_path"]
            and name.startswith(config["restore"]["artifact_prefix"])
            and PRODUCTION_ARTIFACT_PREFIX not in name
        )
    raise PreflightError(f"Unknown selector: {selector}")


def validate(
    config: dict,
    *,
    repository: str,
    ref: str,
    source_token_present: bool = False,
    drive_enabled: bool | None = None,
    drive_scope: str = "",
) -> None:
    if repository == PRODUCTION_REPOSITORY or repository != PRIMARY_REPOSITORY:
        raise PreflightError("Canary runs only in the primary account repository, never the production fork")
    if not ref.startswith("refs/heads/canary/"):
        raise PreflightError("Canary ref must match canary/*")
    if not config["runner"]["id"].startswith("pizzabi-canary-"):
        raise PreflightError("Canary runner ID must start with pizzabi-canary-")
    if config["restore"]["source_repository"] != repository:
        raise PreflightError("restore.source_repository must be the current primary repository")
    if config["restore"]["workflow_path"] != ".github/workflows/canary-real-scripts.yml":
        raise PreflightError("Unexpected canary workflow path")
    if source_token_present:
        raise PreflightError("SOURCE_REPO_TOKEN must be unset")
    if config["handoff"]["remaining_handoffs"] != 0:
        raise PreflightError("Level 2 cannot create a handoff chain")
    if config["restore"]["retention_days"] != 1:
        raise PreflightError("Canary artifacts must use one-day retention")
    if not config["restore"]["artifact_prefix"].startswith("pizzabi-canary-"):
        raise PreflightError("Canary artifact prefix is not isolated")

    storage = config["storage"]
    enabled = storage["drive_enabled"] if drive_enabled is None else drive_enabled
    root = storage["root_folder"]
    scope = drive_scope or f"{root}/{storage['runners_folder']}/{config['runner']['id']}"
    if scope == PRODUCTION_DRIVE_SCOPE or root == "pizzabi-rdp":
        raise PreflightError("Canary cannot use the production Drive scope")
    if enabled and (storage["provider"] != "google_drive" or not root.startswith("pizzabi-rdp-canary")):
        raise PreflightError("Enabled Drive requires an isolated canary provider/root")
    if not enabled and storage["provider"] != "none":
        raise PreflightError("Drive-disabled canary storage provider must be none")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--ref", default=os.environ.get("GITHUB_REF", ""))
    parser.add_argument("--source-token-present", action="store_true")
    parser.add_argument("--drive-enabled", action="store_true")
    parser.add_argument("--drive-scope", default="")
    args = parser.parse_args()
    try:
        validate(
            load_config(args.config), repository=args.repository, ref=args.ref,
            source_token_present=args.source_token_present,
            drive_enabled=args.drive_enabled, drive_scope=args.drive_scope,
        )
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(f"::error::Canary preflight failed: {error}")
        return 1
    print("Canary preflight passed: primary repository, canary ref, synthetic scope, no handoffs or cross-scope access.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
