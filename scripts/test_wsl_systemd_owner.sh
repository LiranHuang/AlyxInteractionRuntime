#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
main_unit="$ROOT/deploy/systemd/qqagent.service"
worker_unit="$ROOT/deploy/systemd/qqagent-worker.service"
tick_unit="$ROOT/deploy/systemd/qqagent-team-match-tick.service"
worker_launcher="$ROOT/deploy/wsl/start_qqagent_worker.sh"

for path in "$main_unit" "$worker_unit" "$tick_unit" "$worker_launcher"; do
  [[ -f "$path" ]] || { echo "missing deployment file: $path" >&2; exit 1; }
done

for unit in "$main_unit" "$worker_unit"; do
  grep -Fq 'WorkingDirectory=/mnt/d/OpenClawWorkspaces/QQAgent' "$unit"
  grep -Fq 'Environment=PYTHONPATH=/mnt/d/OpenClawWorkspaces/QQAgent' "$unit"
  grep -Fq 'Environment=QQAGENT_GATEWAY_URL=ws://127.0.0.1:18789' "$unit"
  grep -Fq 'ExecStart=%h/.venvs/qqagent-wsl/bin/python' "$unit" || grep -Fq 'ExecStart=/usr/bin/bash /mnt/d/OpenClawWorkspaces/QQAgent/deploy/wsl/start_qqagent_worker.sh' "$unit"
done

grep -Fq 'After=network-online.target qqagent.service' "$tick_unit"
grep -Fq 'WorkingDirectory=/mnt/d/OpenClawWorkspaces/QQAgent' "$tick_unit"
grep -Fq 'ExecStart=%h/.venvs/qqagent-wsl/bin/python /mnt/d/OpenClawWorkspaces/QQAgent/scripts/team_match_tick.py' "$tick_unit"
grep -Fq 'repo_root="${QQAGENT_REPO_ROOT:-/mnt/d/OpenClawWorkspaces/QQAgent}"' "$worker_launcher"
grep -Fq 'node_bin="${QQAGENT_NODE_BIN:-/home/leon/.nvm/versions/node/v24.22.1/bin/node}"' "$worker_launcher"
! grep -Fq '/home/leon/.nvm/versions/node/v24.18.0/' "$worker_launcher"

if [[ -e "$ROOT/deploy/windows" || -e "$ROOT/scripts/qqagent_restart_broker.py" || -e "$ROOT/scripts/restart_qqagent_windows.py" ]]; then
  echo 'Windows owner entrypoint remains active in the repository' >&2
  exit 1
fi

bash -n "$ROOT/scripts/restart.sh" "$ROOT/scripts/status.sh" "$worker_launcher"
printf 'WSL systemd owner deployment checks passed\n'
