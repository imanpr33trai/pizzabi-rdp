#!/usr/bin/env python3
"""Record Level 3 handoff metrics and per-step durations without exposing secrets."""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

SCHEMA = 1


def read_inputs(args) -> dict:
    metrics: dict[str, str] = {
        "scenario": args.scenario,
        "remaining_handoffs": args.remaining_handoffs,
        "gate_reason": args.gate_reason,
        "gate_opened_at": args.gate_opened_at,
        "predecessor_session_ended_at": args.predecessor_session_ended_at,
        "services_started_at": args.services_started_at,
        "services_ready_at": args.services_ready_at,
        "session_started_at": args.session_started_at,
        "session_ended_at": args.session_ended_at,
        "early_dispatch_reason": args.early_dispatch_reason,
        "snapshot_status": args.snapshot_status,
    }
    for path in sorted(Path(args.metrics_dir).glob("*.json")) if Path(args.metrics_dir).is_dir() else []:
        metrics[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return metrics


def parse_epoch(value: str) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def handoff_gap(metrics: dict) -> dict:
    predecessor_end = parse_epoch(metrics.get("predecessor_session_ended_at", ""))
    ready = parse_epoch(metrics.get("services_ready_at", ""))
    gap = None
    if predecessor_end is not None and ready is not None:
        gap = round(ready - predecessor_end, 3)
    return {
        "predecessor_end": metrics.get("predecessor_session_ended_at", ""),
        "services_ready": metrics.get("services_ready_at", ""),
        "handoff_gap_seconds": gap,
    }


def workflow_steps() -> tuple[list[dict], str]:
    repository = os.environ["GITHUB_REPOSITORY"]
    run_id = os.environ["GITHUB_RUN_ID"]
    token = os.environ["GITHUB_TOKEN"]
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/actions/runs/{run_id}/jobs?per_page=100",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as error:
        return [], f"step-duration lookup failed: {type(error).__name__}"
    steps: list[dict] = []
    maintain_end = ""
    for job in payload.get("jobs", []):
        for step in job.get("steps", []):
            if step.get("completed_at") and step.get("started_at"):
                seconds = round(
                    datetime.fromisoformat(step["completed_at"].replace("Z", "+00:00")).timestamp() -
                    datetime.fromisoformat(step["started_at"].replace("Z", "+00:00")).timestamp(),
                    3,
                )
            else:
                seconds = None
            steps.append({
                "job": job.get("name", ""),
                "step": step.get("name", ""),
                "status": step.get("status", ""),
                "conclusion": step.get("conclusion"),
                "duration_seconds": seconds,
            })
            if step.get("name") == "Maintain Remote Linux Session" and step.get("completed_at"):
                maintain_end = step["completed_at"]
    return steps, maintain_end


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--remaining-handoffs", required=True)
    parser.add_argument("--gate-reason", default="")
    parser.add_argument("--gate-opened-at", default="")
    parser.add_argument("--predecessor-session-ended-at", default="")
    parser.add_argument("--services-started-at", default="")
    parser.add_argument("--services-ready-at", default="")
    parser.add_argument("--session-started-at", default="")
    parser.add_argument("--session-ended-at", default="")
    parser.add_argument("--early-dispatch-reason", default="")
    parser.add_argument("--snapshot-status", default="")
    parser.add_argument("--metrics-dir", default="")
    parser.add_argument("--summary", required=True)
    parser.add_argument("--report", required=True)
    args = parser.parse_args()

    metrics = read_inputs(args)
    if not metrics.get("predecessor_session_ended_at"):
        metrics["predecessor_session_ended_at"] = args.predecessor_session_ended_at
    steps, maintain_end = workflow_steps()
    if maintain_end:
        metrics["predecessor_session_ended_at"] = maintain_end
    result = {
        "schema_version": SCHEMA,
        "recorded_at": datetime.utcnow().isoformat() + "Z",
        "handoff": handoff_gap(metrics),
        "metrics": metrics,
        "steps": steps,
    }
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    table = [
        "## Level 3 handoff metrics", "",
        f"- Scenario: `{metrics.get('scenario', '')}`",
        f"- Gate: `{metrics.get('gate_reason', '')}`",
        f"- Services ready: `{metrics.get('services_ready_at', '')}`",
        f"- Handoff gap: `{result['handoff']['handoff_gap_seconds']}` seconds",
        f"- Snapshot: `{metrics.get('snapshot_status', '')}`",
        "", "### Per-step durations", "",
        "| Job | Step | Duration (s) |", "|---|---|---:|",
    ]
    for step in steps:
        duration = step["duration_seconds"]
        table.append(f"| {step['job']} | {step['step']} | {'-' if duration is None else duration} |")
    Path(args.summary).write_text("\n".join(table) + "\n", encoding="utf-8")
    print(json.dumps(result["handoff"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
