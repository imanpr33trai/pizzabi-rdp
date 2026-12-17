#!/usr/bin/env python3
"""Prevent snapshots from dropping previously restored workspace and agent state."""
from __future__ import annotations
import argparse
import sys
from pathlib import Path

REQUIRED_COMPONENTS = ("workspace", "opencode-data", "opencode-config", "omp-data")

def read_names(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}

def advertised_components(root: Path) -> set[str]:
    manifest_path = root / "snapshot-manifest.json"
    if not root.is_dir() or not manifest_path.is_file():
        return set()
    try:
        import json
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"Could not read selected snapshot manifest ({type(error).__name__}).") from error

    names: set[str] = set()
    declared = manifest.get("successful_archives")
    if isinstance(declared, list):
        names.update(
            item for item in declared
            if isinstance(item, str) and item not in ("", ".", "..")
            and "/" not in item and "\\\\" not in item
        )
    else:
        # Legacy manifests name their archive set in checksums.sha256.
        checksums = root / "checksums.sha256"
        if checksums.is_file():
            for line in checksums.read_text(encoding="utf-8").splitlines():
                fields = line.split()
                if len(fields) != 2 or not fields[1].endswith(".tar.gz"):
                    continue
                component = fields[1][:-7]
                if component and "/" not in component and "\\\\" not in component:
                    names.add(component)
    return names


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--successful-file", required=True, type=Path)
    parser.add_argument("--restored-file", action="append", default=[], type=Path)
    parser.add_argument("--manifest-dir", action="append", default=[], type=Path)
    parser.add_argument("--source", action="append", default=[], metavar="COMPONENT=PATH")
    args = parser.parse_args()

    restored: set[str] = set()
    for path in args.restored_file:
        restored.update(read_names(path))
    for root in args.manifest_dir:
        try:
            restored.update(advertised_components(root))
        except ValueError as error:
            print(f"::error::{error}", file=sys.stderr)
            return 1
    successful = read_names(args.successful_file)

    sources: dict[str, Path] = {}
    for value in args.source:
        component, separator, raw_path = value.partition("=")
        if not separator or component not in REQUIRED_COMPONENTS or not raw_path:
            print("Invalid --source mapping; expected a protected component and path.", file=sys.stderr)
            return 2
        if component in sources:
            print(f"Duplicate source mapping for {component}.", file=sys.stderr)
            return 2
        sources[component] = Path(raw_path)
    missing = set(REQUIRED_COMPONENTS) - set(sources)
    if missing:
        print("Missing source mappings: " + ", ".join(sorted(missing)), file=sys.stderr)
        return 2

    failures: list[str] = []
    for component in REQUIRED_COMPONENTS:
        if component not in restored:
            continue
        source = sources[component]
        if source.is_symlink():
            failures.append(f"{component}: persistence source became a symlink")
            continue
        if not source.exists():
            print(f"::notice::{component}: previously restored source is genuinely absent; omission allowed.")
            continue
        if component not in successful:
            failures.append(
                f"{component}: it existed in a verified restored snapshot but neither the current "
                "archive nor a verified carry-forward was produced"
            )

    if failures:
        for message in failures:
            print(f"::error::Snapshot non-regression guard: {message}.", file=sys.stderr)
        print("::error::Refusing to publish this snapshot; preserve the previous artifact.", file=sys.stderr)
        return 1
    print("Snapshot non-regression guard passed for workspace, OpenCode and OMP state.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
