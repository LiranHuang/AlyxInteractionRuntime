#!/usr/bin/env bash
set -euo pipefail
cd /home/leon/OpenClawWorkspaces/message_bridge
journalctl --user -u openclaw-message-bridge.service -u qqagent.service -f &
JPID=$!
tail -F logs/audit.jsonl qq_agent_service/logs/qqagent.log 2>/dev/null &
TPID=$!
trap 'kill $JPID $TPID 2>/dev/null || true' EXIT INT TERM
wait
