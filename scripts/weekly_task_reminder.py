#!/usr/bin/env python3
"""
Weekly Task Upload Reminder
Runs every Monday 14:00 Beijing time via systemd timer.
Sends @全体 reminder to cadres group (469117293).
"""
import sys
sys.path.insert(0, '/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime')

from alyx_interaction_runtime.app.outbound_service import send_group_segments

GROUP_ID = '469117293'  # 干部群

MESSAGE = (
    '【每周任务上传提醒】'
    '各位团长/副团好，'
    '请各非休闲分团（A团、总部、R团、K团、L团、B团、M团、V团）'
    '在本周内将每周任务完成情况截图发送至干部群，'
    '以便生成本周军团周报。'
    '请各位团长督促本团成员及时上传。'
    '谢谢配合！'
)

def main():
    segments = [
        {'type': 'at', 'data': {'qq': 'all'}},
        {'type': 'text', 'data': {'text': ' ' + MESSAGE}},
    ]
    result = send_group_segments(GROUP_ID, segments, source='weekly_task_reminder_timer')
    status = 'ok' if result.get('success') else 'failed'
    print(f'weekly_task_reminder: {status}, source=systemd_timer, group={GROUP_ID}')
    if not result.get('success'):
        print(f'error: {result}', file=sys.stderr)
    return int(not result.get('success'))

if __name__ == '__main__':
    sys.exit(main())
