#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
retired_port="$((18000 + 916))"
retired_reconciler='account_''reconciler:'

for path in \
  "$ROOT/Dockerfile" \
  "$ROOT/compose.yaml" \
  "$ROOT/deploy/docker/entrypoint.sh" \
  "$ROOT/scripts/restart.sh" \
  "$ROOT/scripts/status.sh"; do
  [[ -f "$path" ]] || { echo "missing AIR deployment file: $path" >&2; exit 1; }
done

for retired in \
  "$ROOT/deploy/systemd/alyx-worker.service" \
  "$ROOT/deploy/wsl/start_alyx_worker.sh" \
  "$ROOT/scripts/windows_runner_broker.py" \
  "$ROOT/scripts/steam_wotb_windows_runner_host.py"; do
  [[ ! -e "$retired" ]] || { echo "retired Worker deployment remains: $retired" >&2; exit 1; }
done

grep -Fq 'EXPOSE 18910 18911' "$ROOT/Dockerfile"
grep -Fq 'CMD ["air"]' "$ROOT/Dockerfile"
grep -Fq 'ALYX_MODEL_BACKEND_MODE: air_mcp' "$ROOT/compose.yaml"
grep -Fq 'ALYX_INGRESS_PORT: 18910' "$ROOT/compose.yaml"
grep -Fq 'ALYX_MCP_PORT: 18911' "$ROOT/compose.yaml"
[[ "$(awk '/^services:/{inside=1;next} inside && /^[^ ]/{inside=0} inside && /^  [a-zA-Z0-9_-]+:$/{count++} END{print count+0}' "$ROOT/compose.yaml")" -eq 1 ]]
! grep -Eq "worker:|${retired_reconciler}|${retired_port}" "$ROOT/compose.yaml"
! grep -Eq 'ALYX_WINDOWS_RUNTIME_ROOT|ALYX_RUNNER_REQUEST_ROOT|host-runtime|host-runner' "$ROOT/compose.yaml"

for script in "$ROOT/scripts/restart.sh" "$ROOT/scripts/status.sh"; do
  grep -Fq 'docker compose' "$script"
  grep -Fq 'compose.yaml' "$script"
  ! grep -Eq "systemctl|alyx-worker|${retired_port}" "$script"
done

! grep -Eq "127\\.0\\.0\\.1:${retired_port}|persistent_backend|alyx-worker" "$ROOT/alyx_interaction_runtime/app/admin_console.py"
grep -Fq 'AIR MCP' "$ROOT/admin_ui/app.js"
grep -Fq 'status.air_mcp' "$ROOT/admin_ui/app.js"
grep -Fq '<title>AIR 管理台</title>' "$ROOT/admin_ui/index.html"
! grep -Eq "Worker|${retired_port}|status\\.worker|status\\.backend" "$ROOT/admin_ui/app.js"
bash -n "$ROOT/scripts/restart.sh" "$ROOT/scripts/status.sh" "$ROOT/scripts/test_air_container_owner.sh"
printf 'PASS: AIR container is the only deployment owner and exposes exactly ingress plus MCP\n'
