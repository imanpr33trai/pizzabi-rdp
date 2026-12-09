#!/usr/bin/env python3
"""Deterministic synthetic lifecycle for the Level 3 canary workflow."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

from lifecycle_common import (
    CanaryError, REPO, SCRIPTS, SeedState, archive_members, artifact_name,
    build_manifest, carry_forward, enforce_coverage, restore_snapshot, run,
    seed_state, stage_archive,
)

COMPONENT_DIRS = {
    "workspace": "remote-workspace",
    "opencode-data": "remote-opencode-data",
    "opencode-config": "remote-opencode-config",
    "hermes-data": "remote-hermes-data",
}
CONTAINER_MOUNTS = {
    "workspace": "/workspace",
    "opencode-data": "/home/remote/.local/share/opencode",
    "opencode-config": "/home/remote/.config/opencode",
    "hermes-data": "/home/remote/.hermes",
}


def component_paths(root: Path) -> dict[str, Path]:
    paths = {name: root / directory for name, directory in COMPONENT_DIRS.items()}
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    return paths


def generation_path(root: Path) -> Path:
    return root / "remote-workspace" / "generation.json"


def read_generation(root: Path) -> int:
    try:
        value = json.loads(generation_path(root).read_text(encoding="utf-8"))["generation"]
    except (OSError, ValueError, KeyError) as error:
        raise CanaryError(f"Cannot read lifecycle generation: {error}") from error
    if not isinstance(value, int) or value < 0:
        raise CanaryError("Lifecycle generation is not a non-negative integer")
    return value


def write_generation(root: Path, generation: int, run_id: str) -> None:
    payload = {
        "generation": generation,
        "run_id": run_id,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    generation_path(root).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def mutate_state(root: Path, expected_generation: int, run_id: str) -> int:
    current = read_generation(root)
    if current != expected_generation:
        raise CanaryError(f"Generation mismatch: expected {expected_generation}, found {current}")
    generation = current + 1
    write_generation(root, generation, run_id)
    database = root / COMPONENT_DIRS["opencode-data"] / "opencode.sqlite"
    connection = sqlite3.connect(database)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS lifecycle (id TEXT PRIMARY KEY, generation INTEGER, run_id TEXT)"
        )
        connection.execute(
            "INSERT OR REPLACE INTO lifecycle(id, generation, run_id) VALUES(?, ?, ?)",
            (f"session-{run_id}", generation, run_id),
        )
        connection.commit()
    finally:
        connection.close()
    (root / COMPONENT_DIRS["workspace"] / f"session-{run_id}.json").write_text(
        json.dumps({"generation": generation, "run_id": run_id}) + "\n",
        encoding="utf-8",
    )
    return generation


def verify_state(root: Path, expected_generation: int, run_id: str) -> str:
    generation = read_generation(root)
    if generation != expected_generation:
        raise CanaryError(f"Expected generation {expected_generation}, found {generation}")
    database = root / COMPONENT_DIRS["opencode-data"] / "opencode.sqlite"
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "SELECT generation, run_id FROM lifecycle WHERE id=?", (f"session-{run_id}",)
        ).fetchone()
        if row is None:
            raise CanaryError(f"Session row for run {run_id} is missing")
        if tuple(row) != (expected_generation, run_id):
            raise CanaryError(f"Unexpected lifecycle row: {row}")
    finally:
        connection.close()
    return f"generation={generation}; run_id={run_id}; sqlite_row=ok"


class LifecycleContainer:
    def __init__(self, name: str, root: Path):
        self.name = name
        self.root = root
        self.paths = component_paths(root)

    def __enter__(self):
        run(["docker", "rm", "-f", self.name], check=False)
        command = ["docker", "run", "-d", "--name", self.name]
        for component, path in self.paths.items():
            command += ["--volume", f"{path}:{CONTAINER_MOUNTS[component]}"]
        command += ["--volume", f"{REPO}:/repo:ro", "python:3.12-slim", "sleep", "infinity"]
        run(command)
        return self

    def __exit__(self, *_):
        run(["docker", "rm", "-f", self.name], check=False)

    def exec(self, command: str, *, user: str | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        command_line = ["docker", "exec"]
        if user:
            command_line += ["--user", user]
        command_line += [self.name, "bash", "-lc", command]
        return run(command_line, check=check)

    def background(self, command: str, *, user: str | None = None) -> str:
        result = self.exec(
            f"nohup {command} >/tmp/canary-process-{user or 'root'}.log 2>&1 </dev/null & echo $!",
            user=user,
        )
        return result.stdout.strip().splitlines()[-1]

    def alive(self, pid: str) -> bool:
        result = self.exec(
            f"kill -0 {pid} 2>/dev/null && "
            f"[ \"$(awk '/^State:/{{print $2; exit}}' /proc/{pid}/status 2>/dev/null)\" != Z ]",
            check=False,
        )
        return result.returncode == 0


def snapshot_state(
    live: Path,
    output: Path,
    run_id: str,
    attempt: str,
    *,
    inject: str | None = None,
    hermes_exclusion: bool = False,
    previous: Path | None = None,
    previous_target: Path | None = None,
) -> dict:
    paths = component_paths(live)
    output.mkdir(parents=True, exist_ok=True)
    successful: list[str] = []
    failure = None
    for name, source in paths.items():
        build_excludes = name == "workspace"
        use_hermes = name == "hermes-data" and hermes_exclusion
        try:
            stage_archive(
                name, source, output, build_excludes=build_excludes,
                hermes_exclusion=use_hermes,
                inject=inject if name == inject else None,
            )
            successful.append(name)
        except CanaryError as error:
            if name == inject:
                failure = (name, str(error))
                continue
            raise
    failed = []
    if failure:
        failed.append(
            f"{failure[0]} (staging failed)" if inject == "workspace"
            else f"{failure[0]} (archive/validation failed)"
        )
    previous_target = previous_target or Path("/nonexistent")
    if failure:
        if previous is None or not previous.is_dir():
            raise CanaryError(f"{failure[1]}; no verified previous snapshot available for carry-forward")
        success_file, failed_file, carried_file = carry_forward(
            output, previous, previous_target, run_id, failed, successful,
        )
        successful = success_file.read_text(encoding="utf-8").splitlines()
        failed = failed_file.read_text(encoding="utf-8").splitlines()
    manifest = build_manifest(
        output, run_id, successful, scenario="baseline",
        failed=failed,
        carried_file=output / "carried-forward.json" if failure else None,
        attempt=attempt,
    )
    if failure:
        enforce_coverage(
            output / "successful.txt", previous, previous_target, SeedState(live, paths, None),
        )
    return {
        "status": "created",
        "successful_archives": successful,
        "failed_archives": failed,
        "carried_forward": bool(failure),
        "manifest": str(manifest),
        "artifact_name": artifact_name(run_id, "baseline", attempt),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)

    prepare = commands.add_parser("prepare")
    prepare.add_argument("--target-root", type=Path, required=True)
    prepare.add_argument("--run-id", required=True)
    prepare.add_argument("--generation", type=int, default=0)

    mutate = commands.add_parser("mutate")
    mutate.add_argument("--target-root", type=Path, required=True)
    mutate.add_argument("--run-id", required=True)
    mutate.add_argument("--expected-generation", type=int, required=True)

    verify = commands.add_parser("verify")
    verify.add_argument("--target-root", type=Path, required=True)
    verify.add_argument("--run-id", required=True)
    verify.add_argument("--expected-generation", type=int, required=True)

    restore = commands.add_parser("restore")
    restore.add_argument("--snapshot", type=Path, required=True)
    restore.add_argument("--target-root", type=Path, required=True)
    restore.add_argument("--run-id", required=True)
    restore.add_argument("--attempt", default="1")
    restore.add_argument("--hermes-exclusion", action="store_true")

    snapshot = commands.add_parser("snapshot")
    snapshot.add_argument("--live-root", type=Path, required=True)
    snapshot.add_argument("--output", type=Path, required=True)
    snapshot.add_argument("--run-id", required=True)
    snapshot.add_argument("--attempt", default="1")
    snapshot.add_argument("--inject", choices=("workspace", "opencode-data"))
    snapshot.add_argument("--hermes-exclusion", action="store_true")
    snapshot.add_argument("--previous", type=Path)
    snapshot.add_argument("--previous-target", type=Path)

    args = parser.parse_args()
    try:
        if args.command == "prepare":
            paths = component_paths(args.target_root)
            seed_state(args.target_root, f"generation-{args.generation}")
            write_generation(args.target_root, args.generation, args.run_id)
            print(json.dumps({"paths": {key: str(value) for key, value in paths.items()}}))
        elif args.command == "mutate":
            generation = mutate_state(args.target_root, args.expected_generation, args.run_id)
            print(json.dumps({"generation": generation, "run_id": args.run_id}))
        elif args.command == "verify":
            print(json.dumps({
                "verified": verify_state(
                    args.target_root, args.expected_generation, args.run_id
                )
            }))
        elif args.command == "restore":
            restore_snapshot(
                args.snapshot, args.target_root, args.run_id, attempt=args.attempt,
                hermes_exclusion=args.hermes_exclusion,
            )
        elif args.command == "snapshot":
            result = snapshot_state(
                args.live_root, args.output, args.run_id, args.attempt,
                inject=args.inject, hermes_exclusion=args.hermes_exclusion,
                previous=args.previous, previous_target=args.previous_target,
            )
            print(json.dumps(result, indent=2))
    except CanaryError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
