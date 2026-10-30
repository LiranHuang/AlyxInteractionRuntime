#!/usr/bin/env sh
set -eu

mode="${1:-air}"

require_file() {
  test -f "$1" || { echo "required_file_missing:$1" >&2; exit 64; }
}

migrate_hot_state_once() {
  task_db="${ALYX_TASK_DB_PATH:-/var/lib/alyx/hot/air_tasks.sqlite3}"
  legacy_task_db="${ALYX_LEGACY_TASK_DB_PATH:-/opt/alyx/qq_agent_service/state/air_tasks.sqlite3}"
  if test ! -s "$task_db" && test -s "$legacy_task_db"; then
    mkdir -p "$(dirname "$task_db")"
    python3 - "$legacy_task_db" "$task_db" <<'PY'
import sqlite3
import sys
from pathlib import Path

source_path, target_path = map(Path, sys.argv[1:3])
source = sqlite3.connect(f'file:{source_path.as_posix()}?mode=ro', uri=True)
target = sqlite3.connect(target_path)
try:
    source.backup(target)
finally:
    target.close()
    source.close()
PY
  fi

  audit_path="${QQAGENT_AUDIT_PATH:-/var/log/alyx/audit/audit.jsonl}"
  legacy_audit_path="${ALYX_LEGACY_AUDIT_PATH:-/run/alyx/legacy-audit/audit.jsonl}"
  if test ! -e "$audit_path" && test -f "$legacy_audit_path"; then
    mkdir -p "$(dirname "$audit_path")"
    cp "$legacy_audit_path" "$audit_path"
  fi
}

case "$mode" in
  air)
    require_file "${ALYX_RUNTIME_ROOT:-/run/alyx/runtime}/alyx-runtime.runtime-config.yaml"
    require_file "${ALYX_RUNTIME_ROOT:-/run/alyx/runtime}/alyx-runtime.bridge.yaml"
    test "${ALYX_INBOUND_ADAPTER:-snowluma}" = 'snowluma' || { echo 'snowluma_is_the_only_supported_air_inbound_adapter' >&2; exit 64; }
    require_file "${ALYX_RUNTIME_ROOT:-/run/alyx/runtime}/snowluma.yaml"
    require_file "${ALYX_RUNTIME_ROOT:-/run/alyx/runtime}/plugins.yaml"
    require_file "${OPENCLAW_CONFIG_PATH:-/run/alyx/openclaw/openclaw.json}"
    test -n "${ALYX_MCP_TOKEN:-}" || { echo 'air_mcp_token_required' >&2; exit 64; }
    migrate_hot_state_once
    exec python3 -m qq_agent_service.app.container_runtime
    ;;
  *)
    echo "unknown_air_container_mode:$mode" >&2
    exit 64
    ;;
esac
