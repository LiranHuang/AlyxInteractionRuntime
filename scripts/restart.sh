#!/usr/bin/env bash
set -euo pipefail

wait_health() {
  local name="$1"
  local url="$2"
  local attempts="${3:-30}"
  local delay="${4:-1}"

  printf '%s: ' "$name"
  for ((i = 1; i <= attempts; i++)); do
    if curl -fsS --max-time 2 "$url"; then
      printf '\n'
      return 0
    fi
    if (( i < attempts )); then
      sleep "$delay"
    fi
  done
  printf 'health check failed after %s attempts\n' "$attempts" >&2
  return 1
}

if [[ "${1:-}" == "--check" ]]; then
  exit 0
fi

systemctl --user restart qqagent-worker.service
systemctl --user restart qqagent.service

systemctl --user is-active --quiet qqagent-worker.service
systemctl --user is-active --quiet qqagent.service

printf '== qqagent-worker ==\n'
systemctl --user --no-pager --full status qqagent-worker.service --lines=0 || true
printf '\n== qqagent ==\n'
systemctl --user --no-pager --full status qqagent.service --lines=0 || true
printf '\n== health ==\n'
wait_health '18910' 'http://127.0.0.1:18910/health'
wait_health '18916' 'http://127.0.0.1:18916/health'
