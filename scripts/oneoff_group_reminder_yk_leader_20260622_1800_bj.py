#!/usr/bin/env python3
"""One-off group reminder requested by YK on 2026-06-22.

Runs at 2026-06-22 18:00 Beijing / 12:00 Europe-Berlin and reminds R团长.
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

GROUP_ID = '111840729'
TARGET_QQ = '1149413828'
SOURCE = 'oneoff_group_reminder_yk_leader_20260622_1800_bj'
LOG_PATH = Path('/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime/scripts/oneoff_group_reminder_yk_leader_20260622_1800_bj.log')
CRON_MARKER = '# oneoff_group_reminder_yk_leader_20260622_1800_bj'


def log(event: dict) -> None:
    event.setdefault('at', datetime.now(ZoneInfo('Asia/Shanghai')).isoformat())
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(event, ensure_ascii=False) + '\n')


def remove_cron_entry() -> None:
    try:
        current = subprocess.run(['crontab', '-l'], check=False, text=True, capture_output=True).stdout.splitlines()
        kept = [line for line in current if CRON_MARKER not in line and SOURCE not in line]
        subprocess.run(['crontab', '-'], input='\n'.join(kept).rstrip() + ('\n' if kept else ''), text=True, check=True)
        log({'event': 'cron_removed'})
    except Exception as exc:
        log({'event': 'cron_remove_failed', 'error': repr(exc)})


def main() -> int:
    try:
        segments = [
            {'type': 'at', 'data': {'qq': TARGET_QQ}},
            {'type': 'text', 'data': {'text': ' 团长，北京时间18:00到了，YK让我提醒你一下喵。'}},
        ]
        result = send_group_segments(GROUP_ID, segments, source=SOURCE)
        log({'event': 'sent', 'result': result})
        return 0 if result.get('success') else 1
    finally:
        remove_cron_entry()


if __name__ == '__main__':
    raise SystemExit(main())
