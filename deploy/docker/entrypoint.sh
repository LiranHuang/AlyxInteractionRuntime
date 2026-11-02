#!/usr/bin/env sh
set -eu

mode="${1:-air}"

require_file() {
  test -f "$1" || { echo "required_file_missing:$1" >&2; exit 64; }
}

case "$mode" in
  air)
    require_file "${ALYX_RUNTIME_ROOT:-/opt/alyx/runtime}/alyx-runtime.runtime-config.yaml"
    require_file "${ALYX_RUNTIME_ROOT:-/opt/alyx/runtime}/alyx-runtime.bridge.yaml"
    test "${ALYX_INBOUND_ADAPTER:-snowluma}" = 'snowluma' || { echo 'snowluma_is_the_only_supported_air_inbound_adapter' >&2; exit 64; }
    require_file "${ALYX_RUNTIME_ROOT:-/opt/alyx/runtime}/snowluma.yaml"
    require_file "${ALYX_RUNTIME_ROOT:-/opt/alyx/runtime}/plugins.yaml"
    require_file "${OPENCLAW_CONFIG_PATH:-/opt/alyx/openclaw/openclaw.json}"
    test -n "${ALYX_MCP_TOKEN:-}" || { echo 'air_mcp_token_required' >&2; exit 64; }
    exec python3 -m alyx_interaction_runtime.app.container_runtime
    ;;
  *)
    echo "unknown_air_container_mode:$mode" >&2
    exit 64
    ;;
esac
