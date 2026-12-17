#!/usr/bin/env bash
# Run as root inside linux-remote after graceful application shutdown and before cleanup.
# Never signal PID 1, this script/its ancestors, zombies, sshd, tailscaled or docker-init.
set -u

REMOTE_USER="${REMOTE_USER:-remote}"
GRACE="${QUIESCE_GRACE_SECONDS:-10}"
[[ "$GRACE" =~ ^[0-9]+$ ]] || { echo "::warning::Invalid QUIESCE_GRACE_SECONDS; using 10."; GRACE=10; }

PERSIST_PATHS=(
  /workspace /home/remote/Projects /home/remote/.omx /home/remote/.omx-runs
  /home/remote/.omp
  /home/remote/.herdr /home/remote/.herdr/worktrees
  /home/remote/.local/share/opencode /home/remote/.config/opencode
  /home/remote/.codex /home/remote/.hermes /claude-data /claude-json
  /herdr-config /cargo-home /shell-state
)
if [ -n "${QUIESCE_PATHS:-}" ]; then
  read -r -a PERSIST_PATHS <<< "$QUIESCE_PATHS"
fi

PROTECT_COMM='^(sshd|tailscaled|tailscale|docker-init|Runner\.Listener|Runner\.Worker)(:.*)?$'
WRITER_COMMS='^(cargo|rustc|rust-analyzer|zed-remote-ser|tmux(: server)?|bun|node|npm|gradle|java|emulator|qemu-system|adb|omx|omp|opencode|claude|codex|hermes|herdr|anthropic-prox|responses_prox)$'

REMOTE_UID="$(id -u "$REMOTE_USER" 2>/dev/null)" || {
  echo "User $REMOTE_USER not found; nothing to quiesce."
  exit 0
}

declare -A PROTECTED=([1]=1)
p=$$
while [[ "$p" =~ ^[0-9]+$ ]] && [ "$p" -gt 1 ]; do
  PROTECTED[$p]=1
  p="$(awk '/^PPid:/{print $2; exit}' "/proc/$p/status" 2>/dev/null)"
done

under_paths() {
  local target="$1" base
  for base in "${PERSIST_PATHS[@]}"; do
    case "$target" in "$base"|"$base"/*) return 0 ;; esac
  done
  return 1
}

is_writer() {
  local pid="$1" dir="/proc/$1" uid state comm link fd
  [ -d "$dir" ] || return 1
  [ -z "${PROTECTED[$pid]:-}" ] || return 1
  uid="$(awk '/^Uid:/{print $2; exit}' "$dir/status" 2>/dev/null)" || return 1
  [ "$uid" = "$REMOTE_UID" ] || return 1
  state="$(awk '/^State:/{print $2; exit}' "$dir/status" 2>/dev/null)"
  [ "$state" != "Z" ] || return 1
  comm="$(cat "$dir/comm" 2>/dev/null)" || return 1
  [[ "$comm" =~ $PROTECT_COMM ]] && return 1
  [[ "$comm" =~ $WRITER_COMMS ]] && return 0

  link="$(readlink "$dir/cwd" 2>/dev/null || true)"
  [ -n "$link" ] && under_paths "$link" && return 0
  for fd in "$dir"/fd/*; do
    link="$(readlink "$fd" 2>/dev/null || true)"
    [ -n "$link" ] && under_paths "$link" && return 0
  done
  return 1
}

find_writers() {
  local dir pid
  for dir in /proc/[0-9]*; do
    pid="${dir#/proc/}"
    is_writer "$pid" && printf '%s\n' "$pid"
  done
}

signal_writers() {
  local signal="$1" pid name count=0
  mapfile -t PIDS < <(find_writers)
  [ "${#PIDS[@]}" -gt 0 ] || return 1
  echo "Sending SIG${signal} to ${#PIDS[@]} remaining writer process(es):"
  for pid in "${PIDS[@]}"; do
    # Re-check process identity immediately before signaling to avoid PID reuse.
    if is_writer "$pid"; then
      name="$(cat "/proc/$pid/comm" 2>/dev/null || echo unknown)"
      echo "  pid=$pid name=$name"
      kill "-$signal" "$pid" 2>/dev/null || true
      count=$((count+1))
    fi
  done
  [ "$count" -gt 0 ]
}

if ! signal_writers TERM; then
  echo "No remaining writers found."
  exit 0
fi

for ((i=0; i<GRACE; i++)); do
  [ -z "$(find_writers)" ] && break
  sleep 1
done

if [ -n "$(find_writers)" ]; then
  signal_writers KILL || true
  sleep 2
fi

mapfile -t LEFT < <(find_writers)
if [ "${#LEFT[@]}" -gt 0 ]; then
  echo "::warning::${#LEFT[@]} writer process(es) remain after quiesce; staged snapshot validation is the fallback."
  for pid in "${LEFT[@]}"; do
    echo "  remaining pid=$pid name=$(cat "/proc/$pid/comm" 2>/dev/null || echo unknown)"
  done
else
  echo "All detected writers stopped. sshd/tailscaled/docker-init were protected."
fi
exit 0
