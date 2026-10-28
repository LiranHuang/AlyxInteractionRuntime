#!/usr/bin/env sh
set -eu

mode="${1:-air}"

require_file() {
  test -f "$1" || { echo "required_file_missing:$1" >&2; exit 64; }
}

case "$mode" in
  air)
    require_file "${ALYX_RUNTIME_ROOT:-/run/alyx/runtime}/alyx-runtime.runtime-config.yaml"
    require_file "${ALYX_RUNTIME_ROOT:-/run/alyx/runtime}/alyx-runtime.bridge.yaml"
    case "${ALYX_INBOUND_ADAPTER:-}" in
      snowluma)
        require_file "${ALYX_RUNTIME_ROOT:-/run/alyx/runtime}/snowluma.yaml"
        ;;
      napcat)
        require_file "${ALYX_RUNTIME_ROOT:-/run/alyx/runtime}/napcat.yaml"
        ;;
      *)
        echo 'inbound_adapter_required_or_unsupported' >&2
        exit 64
        ;;
    esac
    require_file "${ALYX_RUNTIME_ROOT:-/run/alyx/runtime}/plugins.yaml"
    require_file "${OPENCLAW_CONFIG_PATH:-/run/alyx/openclaw/openclaw.json}"
    exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port 18910
    ;;
  worker)
    require_file "${OPENCLAW_CONFIG_PATH:-/run/alyx/openclaw/openclaw.json}"
    test -n "${ALYX_GATEWAY_URL:-}" || { echo 'gateway_url_required' >&2; exit 64; }
    test -n "${OPENCLAW_GATEWAY_TOKEN:-}" || { echo 'gateway_token_required' >&2; exit 64; }
    test -d "${ALYX_OPENCLAW_DIST:-}" || { echo 'openclaw_dist_required' >&2; exit 64; }
    exec node /opt/alyx/qq_agent_service/node_helpers/openclaw_gateway_worker_server.js
    ;;
  reconcile-account)
    case "${ALYX_INBOUND_ADAPTER:-}" in
      snowluma)
        require_file "${ALYX_RUNTIME_ROOT:-/run/alyx/runtime}/snowluma.yaml"
        require_file "${OPENCLAW_CONFIG_PATH:-/run/alyx/openclaw/openclaw.json}"
        exec python3 -m scripts.reconcile_snowluma_account --watch
        ;;
      napcat)
        exit 0
        ;;
      *)
        echo 'inbound_adapter_required_or_unsupported' >&2
        exit 64
        ;;
    esac
    ;;
  *)
    echo "unknown_air_container_mode:$mode" >&2
    exit 64
    ;;
esac
