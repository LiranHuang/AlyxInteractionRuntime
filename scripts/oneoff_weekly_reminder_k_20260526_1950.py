#!/usr/bin/env python3
"""One-off reminder requested by LeonYellow on 2026-05-26.
Runs at 2026-05-26 19:50 Beijing / 13:50 Europe-Berlin and reminds K团 only if HHC-K is still missing.
Self-removes its crontab entry after execution.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, '/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime')

from alyx_interaction_runtime.app.outbound_service import send_group_segments
from plugins.weekly_legion_report import runtime as weekly

GROUP_ID = '469117293'
TARGET_QQ = '2445152448'
SOURCE = 'oneoff_weekly_reminder_k_20260526_1950'
LOG_PATH = Path('/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime/scripts/oneoff_weekly_reminder_k_20260526_1950.log')
CRON_MARKER = '# oneoff_weekly_reminder_k_20260526_1950'


def log(event: dict) -> None:
    event.setdefault('at', datetime.now(ZoneInfo('Asia/Shanghai')).isoformat())
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(event, ensure_ascii=False) + '\n')


def remove_cron_entry() -> None:
    try:
        current = subprocess.run(['crontab', '-l'], check=False, text=True, capture_output=True).stdout.splitlines()
        kept = []
        skip_next = False
        for line in current:
            if CRON_MARKER in line:
                continue
            if SOURCE in line:
                continue
            kept.append(line)
        subprocess.run(['crontab', '-'], input='\n'.join(kept).rstrip() + ('\n' if kept else ''), text=True, check=True)
        log({'event': 'cron_removed'})
    except Exception as exc:
        log({'event': 'cron_remove_failed', 'error': repr(exc)})


def hhc_k_missing() -> bool:
    status = weekly._status_text(group_id=GROUP_ID)
    missing_block = status.split('未收到：', 1)[1].split('\n\n', 1)[0] if '未收到：' in status else ''
    return '- HHC-K' in missing_block


def main() -> int:
    try:
        missing = hhc_k_missing()
        log({'event': 'checked', 'hhc_k_missing': missing})
        if missing:
            segments = [
                {'type': 'at', 'data': {'qq': TARGET_QQ}},
                {'type': 'text', 'data': {'text': ' 提醒：K团还没发本周任务截图，请在北京时间20:00前发到干部群喵。'}},
            ]
            result = send_group_segments(GROUP_ID, segments, source=SOURCE)
            log({'event': 'sent', 'result': result})
            return 0 if result.get('success') else 1
        log({'event': 'skipped', 'reason': 'HHC-K already submitted'})
        return 0
    finally:
        remove_cron_entry()


if __name__ == '__main__':
    raise SystemExit(main())
