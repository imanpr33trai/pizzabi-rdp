#!/usr/bin/env bash
set -Eeuo pipefail

failures=0
required_commands=(
  bash git sshd sudo
  node npm omx python3
  java gh
  rustup rustc cargo
  sdkmanager adb avdmanager emulator
  docker
  claude opencode herdr codex
  tmux zsh fish nvim rg fzf
)

for command_name in "${required_commands[@]}"; do
  if command -v "$command_name" >/dev/null 2>&1; then
    printf 'OK   %-12s %s\n' "$command_name" "$(command -v "$command_name")"
  else
    printf 'FAIL %-12s missing\n' "$command_name"
    failures=$((failures + 1))
  fi
done

if [ "$failures" -gt 0 ]; then
  echo "Pizzabi image validation failed: $failures required commands are missing." >&2
  exit 1
fi

node --version
npm --version
java -version
gh --version
rustc --version
cargo --version
sdkmanager --version
adb version
docker --version
docker compose version
claude --version
opencode --version
herdr --version
codex --version
omx --help >/dev/null
emulator -version >/dev/null

if ! infocmp xterm-kitty >/dev/null 2>&1; then
  echo "xterm-kitty terminfo is missing." >&2
  exit 1
fi

if [ ! -d "$ANDROID_HOME/system-images/android-36/google_apis/x86_64" ]; then
  echo "Android API 36 Google APIs x86_64 system image is missing." >&2
  exit 1
fi

echo
echo "Pizzabi Ubuntu 24.04 image validation passed."
