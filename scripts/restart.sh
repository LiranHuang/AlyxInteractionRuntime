#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ "${1:-}" == "--check" ]]; then
  exec python3 scripts/restart_qqagent_windows.py --transport broker --dry-run
fi

exec python3 scripts/restart_qqagent_windows.py --transport broker "$@"
