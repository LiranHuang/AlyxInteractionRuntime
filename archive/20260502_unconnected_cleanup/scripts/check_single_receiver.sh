#!/usr/bin/env bash
set -euo pipefail
WEBHOOK_TARGET=$(python3 - <<'PY'
import yaml
from pathlib import Path
cfg=yaml.safe_load(Path('/home/leon/OpenClawWorkspaces/QQAgent/config/bridge.yaml').read_text())
print(cfg.get('openclaw',{}).get('inbound_url',''))
PY
)
printf 'napcat_webhook_target=%s\n' "$WEBHOOK_TARGET"
systemctl --user --no-pager --plain --full status qqagent.service openclaw-message-bridge.service qqagent-unified-staging.service | sed -n '1,80p'
ss -ltnp | grep -E ':18910|:18913|:18915' || true
