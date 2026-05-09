#!/usr/bin/env bash
set -euo pipefail
cd /home/leon/OpenClawWorkspaces/message_bridge/qq_agent_service
export TZ=Asia/Shanghai
/home/leon/OpenClawWorkspaces/message_bridge/.venv/bin/python - <<'PY'
from app.output_filter import prepare_reply
from skills.weekly_legion_report import run_weekly_report_job
result = run_weekly_report_job()
print(result['summary'])
if result.get('collage_generated'):
    print(result.get('collage_path',''))
PY
