#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERIFY="$ROOT/deploy/windows/verify_qqagent_windows_runtime.ps1"

if ! command -v powershell.exe >/dev/null 2>&1; then
  POWERSHELL=/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe
else
  POWERSHELL="$(command -v powershell.exe)"
fi

if [[ ! -x "$POWERSHELL" ]]; then
  echo "Windows PowerShell is unavailable; cannot inspect the canonical Windows QQAgent runtime." >&2
  exit 2
fi

if command -v wslpath >/dev/null 2>&1; then
  VERIFY="$(wslpath -w "$VERIFY")"
fi

exec "$POWERSHELL" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$VERIFY"
