#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ "${1:-}" == "--check" ]]; then
  exit 0
fi

env_file="${1:-${ALYX_COMPOSE_ENV_FILE:-}}"
[[ -n "$env_file" ]] || { echo 'usage: scripts/restart.sh <instance-env-file>' >&2; exit 64; }
[[ -f "$env_file" ]] || { echo "AIR instance env file not found: $env_file" >&2; exit 66; }
secret_file="$(dirname "$env_file")/secrets.env"
[[ -f "$secret_file" ]] || { echo "AIR instance secret file not found" >&2; exit 66; }
python3 "$repo_root/scripts/air_instance_secrets.py" preflight \
  --instance-root "$(dirname "$env_file")" --instance-env "$env_file" >/dev/null

compose=(docker compose --env-file "$env_file" --env-file "$secret_file" -f "$repo_root/compose.yaml")
"${compose[@]}" restart air
"${compose[@]}" ps air
for ((attempt = 1; attempt <= 30; attempt++)); do
  if "${compose[@]}" exec -T air python3 -c \
    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18910/health', timeout=3)"; then
    exit 0
  fi
  (( attempt < 30 )) && sleep 1
done
echo 'AIR health check failed after restart' >&2
exit 1
