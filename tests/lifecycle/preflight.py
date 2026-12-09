#!/usr/bin/env python3
"""Fail-closed isolation and scenario validation for the Level 3 lifecycle canary."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

PRIMARY = "imanpr33trai/pizzabi-rdp"
PRODUCTION = "im4npr33trai/pizzabi-rdp"
PRODUCTION_WORKFLOW = ".github/workflows/arch-remote.yml"
PRODUCTION_ARTIFACT_PREFIX = "linux-remote-workspace-pizzabi-remote-01-"
PRODUCTION_DRIVE_SCOPE = "pizzabi-rdp/runners/pizzabi-remote-01"
SCENARIOS = (
    "baseline", "overlap", "hermes-exclusion", "inject-workspace-failure",
    "inject-opencode-failure", "predecessor-failure", "predecessor-cancel", "gate-timeout",
)
CHAIN_SCENARIOS = {"baseline", "overlap"}
MOCK_PREDECESSOR_SCENARIOS = {"predecessor-failure", "predecessor-cancel", "gate-timeout"}
CONFIG = Path(__file__).resolve().parents[2] / ".github" / "runner-persistence.arch-remote-canary.json"


class PreflightError(ValueError):
    pass


def load_config(path: Path = CONFIG) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def artifact_allowed(selector: str, workflow_path: str, name: str, config: dict) -> bool:
    if selector == "production":
        return workflow_path == PRODUCTION_WORKFLOW and name.startswith(PRODUCTION_ARTIFACT_PREFIX)
    if selector == "canary":
        return workflow_path == config["restore"]["workflow_path"] and name.startswith(
            config["restore"]["artifact_prefix"]
        )
    raise PreflightError(f"Unknown selector: {selector}")


def bounded(name: str, value: str, minimum: int, maximum: int) -> int:
    if not value.isdigit():
        raise PreflightError(f"{name} must be an integer")
    parsed = int(value)
    if not minimum <= parsed <= maximum:
        raise PreflightError(f"{name} must be between {minimum} and {maximum}")
    return parsed


def validate(
    config: dict,
    *,
    repository: str,
    ref: str,
    scenario: str,
    remaining_handoffs: str,
    predecessor_run_id: str = "",
    current_run_id: str = "0",
    session_seconds: str = "300",
    lead_seconds: str = "100",
    gate_cap_seconds: str = "300",
    source_token_present: bool = False,
) -> None:
    if repository == PRODUCTION or repository != PRIMARY:
        raise PreflightError("Lifecycle canary runs only in the primary repository")
    if not ref.startswith("refs/heads/canary/"):
        raise PreflightError("Lifecycle canary requires a canary/* ref")
    if scenario not in SCENARIOS:
        raise PreflightError("Unknown lifecycle scenario")
    if not config["runner"]["id"].startswith("pizzabi-canary-"):
        raise PreflightError("Runner ID is not canary-scoped")
    if config["restore"]["source_repository"] != repository:
        raise PreflightError("restore.source_repository must be this repository")
    if config["restore"]["workflow_path"] != ".github/workflows/arch-remote-canary.yml":
        raise PreflightError("Unexpected canary workflow path")
    if not config["restore"]["artifact_prefix"].startswith("linux-remote-workspace-pizzabi-canary-"):
        raise PreflightError("Artifact prefix is not canary-scoped")
    if config["restore"]["retention_days"] != 1:
        raise PreflightError("Canary artifacts must use one-day retention")
    if source_token_present:
        raise PreflightError("SOURCE_REPO_TOKEN must be unset")

    remaining = bounded("remaining_handoffs", remaining_handoffs, 0, 2)
    if scenario not in CHAIN_SCENARIOS and remaining != 0:
        raise PreflightError("Only baseline and overlap may create handoffs")
    if predecessor_run_id and not predecessor_run_id.isdigit():
        raise PreflightError("predecessor_run_id must be numeric")
    if predecessor_run_id and predecessor_run_id == str(current_run_id):
        raise PreflightError("A run cannot be its own predecessor")
    if scenario.startswith("inject-") and not predecessor_run_id:
        raise PreflightError("Failure-injection scenarios require a verified canary predecessor")
    if scenario in MOCK_PREDECESSOR_SCENARIOS and not predecessor_run_id:
        raise PreflightError("This scenario needs a synthetic predecessor_run_id such as 1")

    bounded("session_seconds", session_seconds, 60, 300)
    bounded("early_handoff_lead_seconds", lead_seconds, 30, 180)
    bounded("handoff_gate_cap_seconds", gate_cap_seconds, 1, 300)
    storage = config["storage"]
    scope = f"{storage['root_folder']}/{storage['runners_folder']}/{config['runner']['id']}"
    if storage["drive_enabled"] or storage["provider"] != "none":
        raise PreflightError("Level 3 canary Drive must be disabled")
    if scope == PRODUCTION_DRIVE_SCOPE or storage["root_folder"] == "pizzabi-rdp":
        raise PreflightError("Canary Drive scope overlaps production")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--ref", default=os.environ.get("GITHUB_REF", ""))
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--remaining-handoffs", required=True)
    parser.add_argument("--predecessor-run-id", default="")
    parser.add_argument("--current-run-id", default="0")
    parser.add_argument("--session-seconds", default="300")
    parser.add_argument("--lead-seconds", default="100")
    parser.add_argument("--gate-cap-seconds", default="300")
    parser.add_argument("--source-token-present", action="store_true")
    args = parser.parse_args()
    try:
        validate(
            load_config(args.config), repository=args.repository, ref=args.ref,
            scenario=args.scenario, remaining_handoffs=args.remaining_handoffs,
            predecessor_run_id=args.predecessor_run_id, current_run_id=args.current_run_id,
            session_seconds=args.session_seconds, lead_seconds=args.lead_seconds,
            gate_cap_seconds=args.gate_cap_seconds,
            source_token_present=args.source_token_present,
        )
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(f"::error::Lifecycle preflight failed: {error}")
        return 1
    print("Lifecycle preflight passed: primary canary, synthetic state, capped chain, no production access.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
