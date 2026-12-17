#!/usr/bin/env bash
# Restore validated snapshot components independently. Missing/invalid components
# never erase existing state; replacement keeps a rollback copy until install succeeds.
set -Eeuo pipefail

VERIFY_ONLY=false
if [ "${1:-}" = "--verify-archive" ]; then
  VERIFY_ONLY=true
  RESTORE_DIR="$2"
  VERIFY_NAME="$3"
  EXPECTED_RUN_ID="${4:-}"
  EXPECTED_ARTIFACT_NAME="${5:-}"
  TARGET_ROOT=""
  SUMMARY_FILE=""
  VERIFIED_LIST_FILE=""
  SKIP_LIST_FILE=""
else
  RESTORE_DIR="$1"
  TARGET_ROOT="$2"
  EXPECTED_RUN_ID="${3:-}"
  EXPECTED_ARTIFACT_NAME="${4:-}"
  SUMMARY_FILE="${5:-}"
  VERIFIED_LIST_FILE="${6:-}"
  SKIP_LIST_FILE="${7:-}"
fi
[ -d "$RESTORE_DIR" ] || { echo "::error::Snapshot directory is missing."; exit 1; }
if [ "$VERIFY_ONLY" != true ]; then mkdir -p "$TARGET_ROOT"; fi

CANDIDATES=()
HAVE_MANIFEST=false
SNAPSHOT_FORMAT="legacy-unmanifested"
if [ -s "$RESTORE_DIR/snapshot-manifest.json" ]; then
  HAVE_MANIFEST=true
  SNAPSHOT_FORMAT="$(python3 - "$RESTORE_DIR/snapshot-manifest.json" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle:
    manifest = json.load(handle)
print("current" if "successful_archives" in manifest else "legacy")
PY
)"
  [ -s "$RESTORE_DIR/checksums.sha256" ] || { echo "::error::Manifest snapshot is missing checksums.sha256."; exit 1; }
  if [ "$VERIFY_ONLY" != true ]; then
    CANDIDATE_OUTPUT="$(python3 - "$RESTORE_DIR/snapshot-manifest.json" "$EXPECTED_RUN_ID" "$EXPECTED_ARTIFACT_NAME" <<'PY'
import json, re, sys
path, expected_run, expected_artifact = sys.argv[1:4]
with open(path, encoding="utf-8") as f:
    manifest = json.load(f)
if expected_run and str(manifest.get("run_id", "")) != expected_run:
    raise SystemExit("Snapshot manifest run ID does not match selected run")
if expected_artifact and str(manifest.get("artifact_name", "")) != expected_artifact:
    raise SystemExit("Snapshot manifest artifact name does not match selected artifact")
names = manifest.get("successful_archives")
if names is None:
    required = {"artifact_name", "created_at", "ref", "run_attempt", "run_id", "run_number", "runner_id", "sha"}
    if set(manifest) != required:
        raise SystemExit("Malformed legacy snapshot manifest")
    checksums = {}
    with open(path.replace("snapshot-manifest.json", "checksums.sha256"), encoding="utf-8") as handle:
        for line in handle:
            match = re.fullmatch(r"([0-9a-fA-F]{64})  ([^\r\n]+)\n?", line)
            if match:
                filename = match.group(2)
                if filename in checksums:
                    raise SystemExit("Duplicate checksum entry")
                checksums[filename] = match.group(1).lower()
    names = []
    for filename, expected in checksums.items():
        if not filename.endswith(".tar.gz"):
            continue
        name = filename[:-7]
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            raise SystemExit("Invalid legacy archive name in checksums")
        archive = __import__("os").path.join(__import__("os").path.dirname(path), filename)
        if __import__("os").path.isfile(archive):
            names.append(name)
else:
    if not isinstance(names, list):
        raise SystemExit("Malformed current snapshot manifest: successful_archives must be a list")
    seen = set()
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            raise SystemExit("Invalid archive name in manifest")
        if name in seen:
            raise SystemExit("Duplicate archive name in manifest")
        seen.add(name)
for name in names:
    print(name)
print(f"Snapshot manifest verified; successful components={len(names)}.", file=sys.stderr)
PY
)"
    if [ -n "$CANDIDATE_OUTPUT" ]; then
      mapfile -t CANDIDATES <<< "$CANDIDATE_OUTPUT"
    fi
  else
    if ! [[ "$VERIFY_NAME" =~ ^[A-Za-z0-9._-]+$ ]]; then
      echo "Archive name is invalid." >&2
      exit 1
    fi
  fi
else
  if [ "$VERIFY_ONLY" = true ]; then
    echo "Snapshot manifest is missing; refusing carry-forward from a legacy snapshot." >&2
    exit 1
  fi
  echo "Legacy snapshot (no manifest): considering archives present."
  shopt -s nullglob
  for archive in "$RESTORE_DIR"/*.tar.gz; do
    CANDIDATES+=("$(basename "$archive" .tar.gz)")
  done
  shopt -u nullglob
fi

verify_checksum() {
  python3 - "$RESTORE_DIR/checksums.sha256" "$2" "$3" <<'PY'
import hashlib, re, sys
checksums, path, checksum_name = sys.argv[1:4]
expected = None
with open(checksums, encoding="utf-8") as f:
    for line in f:
        match = re.fullmatch(r"([0-9a-fA-F]{64})  ([^\r\n]+)\n?", line)
        if match and match.group(2) == checksum_name:
            if expected is not None:
                raise SystemExit("Duplicate checksum entry")
            expected = match.group(1).lower()
if expected is None:
    raise SystemExit("Checksum entry missing")
digest = hashlib.sha256()
with open(path, "rb") as f:
    for chunk in iter(lambda: f.read(1024 * 1024), b""):
        digest.update(chunk)
if digest.hexdigest() != expected:
    raise SystemExit("Checksum mismatch")
PY
}

# Shared validator also powers the completeness audit and carry-forward checks.
validate_archive() {
  python3 - "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" "$1" "${2:-}" "${3:-}" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from archive_safety import validate_archive
try:
    skipped = {name for name in sys.argv[4].split(",") if name}
    validate_archive(sys.argv[2], sys.argv[3] or None, skip_top_level=skipped)
except Exception as error:
    print(f"Unsafe or unreadable archive: {type(error).__name__}", file=sys.stderr)
    raise SystemExit(1)
PY
}


if [ "$HAVE_MANIFEST" = true ] && ! verify_checksum "manifest" "$RESTORE_DIR/snapshot-manifest.json" "snapshot-manifest.json"; then
  if [ "$VERIFY_ONLY" = true ]; then echo "Manifest checksum verification failed." >&2; else echo "::error::Snapshot manifest checksum is missing or invalid."; fi
  exit 1
fi

if [ "$VERIFY_ONLY" = true ]; then
  python3 - "$RESTORE_DIR/snapshot-manifest.json" "$EXPECTED_RUN_ID" "$EXPECTED_ARTIFACT_NAME" "$VERIFY_NAME" <<'PY'
import json, re, sys
path, expected_run, expected_artifact, wanted = sys.argv[1:]
with open(path, encoding="utf-8") as handle:
    manifest = json.load(handle)
if expected_run and str(manifest.get("run_id", "")) != expected_run:
    raise SystemExit("Source run ID mismatch")
if expected_artifact and str(manifest.get("artifact_name", "")) != expected_artifact:
    raise SystemExit("Source artifact name mismatch")
names = manifest.get("successful_archives")
if names is None:
    required = {"artifact_name", "created_at", "ref", "run_attempt", "run_id", "run_number", "runner_id", "sha"}
    if set(manifest) != required:
        raise SystemExit("Malformed legacy snapshot manifest")
    checksums = {}
    with open(path.replace("snapshot-manifest.json", "checksums.sha256"), encoding="utf-8") as handle:
        for line in handle:
            match = re.fullmatch(r"([0-9a-fA-F]{64})  ([^\r\n]+)\n?", line)
            if match:
                checksums[match.group(2)] = match.group(1).lower()
    if wanted + ".tar.gz" not in checksums:
        raise SystemExit("Legacy archive is absent from checksums")
else:
    if not isinstance(names, list) or wanted not in names:
        raise SystemExit("Archive is not a successful component in the source manifest")
    seen = set()
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            raise SystemExit("Source manifest contains an invalid archive name")
        if name in seen:
            raise SystemExit("Source manifest contains duplicate archive names")
        seen.add(name)
PY
  archive="$RESTORE_DIR/$VERIFY_NAME.tar.gz"
  [ -s "$archive" ] || { echo "Source archive is missing." >&2; exit 1; }
  verify_checksum "$VERIFY_NAME" "$archive" "$VERIFY_NAME.tar.gz"
  tar -tzf "$archive" >/dev/null
  validate_archive "$archive"
  exit 0
fi

safe_extract() { validate_archive "$1" "$2"; }

RESTORED=0
SKIPPED=0
CONSIDERED=0
RESTORED_ARCHIVES=()
SKIPPED_ARCHIVES=()
declare -A SKIP_NAMES=()
if [ -n "$SKIP_LIST_FILE" ] && [ -f "$SKIP_LIST_FILE" ]; then
  while IFS= read -r skip_name; do
    [ -n "$skip_name" ] && SKIP_NAMES["$skip_name"]=1
  done < "$SKIP_LIST_FILE"
fi
for name in "${CANDIDATES[@]}"; do
  case "$name" in
    workspace) target_name=remote-workspace ;;
    projects) target_name=remote-projects ;;
    omx-home-data) target_name=remote-omx-home-data ;;
    omx-runs-data) target_name=remote-omx-runs-data ;;
    omp-data) target_name=remote-omp-data ;;
    opencode-data) target_name=remote-opencode-data ;;
    opencode-config) target_name=remote-opencode-config ;;
    claude-data) target_name=remote-claude-data ;;
    claude-json) target_name=remote-claude-json ;;
    codex-data) target_name=remote-codex-data ;;
    shell-state) target_name=remote-shell-state ;;
    herdr-config) target_name=remote-herdr-config ;;
    herdr-worktrees) target_name=remote-herdr-worktrees ;;
    cargo-home) target_name=remote-cargo-home ;;
    hermes-data) target_name=remote-hermes-data ;;
    *) echo "::warning::SKIP unknown component: $name"; SKIPPED=$((SKIPPED+1)); SKIPPED_ARCHIVES+=("$name"); continue ;;
  esac

  if [ -n "${SKIP_NAMES[$name]:-}" ]; then
    echo "Already restored from preferred source; not replacing $name."
    continue
  fi
  CONSIDERED=$((CONSIDERED+1))
  archive="$RESTORE_DIR/$name.tar.gz"
  if [ ! -s "$archive" ]; then
    echo "::warning::SKIP $name: archive missing; existing state kept."
    SKIPPED=$((SKIPPED+1)); SKIPPED_ARCHIVES+=("$name"); continue
  fi
  if [ "$HAVE_MANIFEST" = true ] && ! verify_checksum "$name" "$archive" "$name.tar.gz"; then
    echo "::warning::SKIP $name: checksum missing or invalid; existing state kept."
    SKIPPED=$((SKIPPED+1)); SKIPPED_ARCHIVES+=("$name"); continue
  fi

  stage="$(mktemp -d "$TARGET_ROOT/.restore-$name.XXXXXX")"
  payload="$stage/payload"
  preserve_top_level=""
  if [ "$name" = "hermes-data" ] &&
     [ "${RUNNER_ENABLE_HERMES_EXCLUSION:-false}" = "true" ]; then
    # Only explicit opt-in skips the archived checkout and preserves the prepared one.
    preserve_top_level="hermes-agent"
  fi
  mkdir -p "$payload"
  if ! validate_archive "$archive" "$payload" "$preserve_top_level"; then
    rm -rf "$stage"
    echo "::warning::SKIP $name: unsafe/corrupt archive; existing state kept."
    SKIPPED=$((SKIPPED+1)); SKIPPED_ARCHIVES+=("$name"); continue
  fi

  target="$TARGET_ROOT/$target_name"
  promotion_status=0
  if python3 "$(dirname "${BASH_SOURCE[0]}")/replace_directory_contents.py" \
       --target "$target" \
       --payload "$payload" \
       --rollback-parent "$TARGET_ROOT" \
       --preserve-top-level "$preserve_top_level"; then
    rm -rf "$stage"
    RESTORED=$((RESTORED+1))
    RESTORED_ARCHIVES+=("$name")
    echo "Restored $name in place; mounted directory inode was preserved."
  else
    promotion_status=$?
    if [ "$promotion_status" -eq 2 ]; then
      echo "::error::CRITICAL: $name restore rollback failed. Previous contents remain in the external rollback directory; refusing to continue."
      exit 2
    fi
    rm -rf "$stage"
    echo "::warning::SKIP $name: in-place promotion failed; previous contents were rolled back."
    SKIPPED=$((SKIPPED+1)); SKIPPED_ARCHIVES+=("$name")
  fi
done

echo "Restore summary: restored=$RESTORED skipped=$SKIPPED"
if [ -n "$SUMMARY_FILE" ]; then
  RESTORED_NAMES="$(IFS=,; echo "${RESTORED_ARCHIVES[*]}")"
  SKIPPED_NAMES="$(IFS=,; echo "${SKIPPED_ARCHIVES[*]}")"
  printf 'run_id=%s\nformat=%s\nrestored=%s\nskipped=%s\nrestored_components=%s\nskipped_components=%s\n' \
    "$EXPECTED_RUN_ID" "$SNAPSHOT_FORMAT" "$RESTORED" "$SKIPPED" \
    "$RESTORED_NAMES" "$SKIPPED_NAMES" > "$SUMMARY_FILE"
fi
if [ -n "$VERIFIED_LIST_FILE" ]; then
  printf '%s\n' "${RESTORED_ARCHIVES[@]}" > "$VERIFIED_LIST_FILE"
fi
if [ "$RESTORED" -eq 0 ]; then
  if [ "$CONSIDERED" -eq 0 ] && [ "${#SKIP_NAMES[@]}" -gt 0 ]; then
    echo "No additional components required restore; all artifact components were already restored from the preferred source."
    exit 0
  fi
  echo "::error::No archive from the selected snapshot could be restored."
  exit 1
fi
