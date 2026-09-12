#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.wotb import runtime as wotb_stats  # noqa: E402


def _mention_segments(target_user_id: str, target_display: str) -> list[dict]:
    if not target_user_id:
        return []
    return [{
        'type': 'at',
        'data': {
            'qq': str(target_user_id),
            'name': str(target_display or target_user_id),
            'display': str(target_display or target_user_id),
        },
    }]


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or '{}')
    except Exception as exc:
        print(json.dumps({'handled': False, 'reply': '', 'error': f'invalid_json: {exc}'}, ensure_ascii=False))
        return 1

    action = str(payload.get('action') or 'delegate_bind').strip()
    group_id = str(payload.get('group_id') or '').strip()
    actor_user_id = str(payload.get('actor_user_id') or payload.get('user_id') or '').strip()
    target_user_id = str(payload.get('target_user_id') or '').strip()
    target_display = str(payload.get('target_display') or payload.get('target_display_name') or target_user_id).strip()
    nickname = str(payload.get('nickname') or payload.get('game_id') or payload.get('query') or '').strip()
    server = str(payload.get('server') or '').strip()
    message_id = str(payload.get('message_id') or f'qqma-wotb-bind-{group_id}-{actor_user_id}-{target_user_id}-{nickname}').strip()

    if action not in {'delegate_bind', 'proxy_bind', 'bind_other'}:
        print(json.dumps({'handled': False, 'reply': '', 'error': 'unsupported_action'}, ensure_ascii=False))
        return 0
    if not group_id or not actor_user_id or not target_user_id or not nickname:
        print(json.dumps({'handled': False, 'reply': '', 'error': 'missing group_id/actor_user_id/target_user_id/nickname'}, ensure_ascii=False))
        return 0

    content = f'代绑账号 @{target_display or target_user_id} {nickname}'
    if server:
        content = f'{content} {server}'
    context = {
        'group_id': group_id,
        'user_id': actor_user_id,
        'message_id': message_id,
        'content': content,
        'display_name': str(payload.get('display_name') or payload.get('actor_display') or actor_user_id),
        'sender_card': str(payload.get('sender_card') or payload.get('actor_card') or ''),
        'nickname': str(payload.get('actor_nickname') or payload.get('nickname_qq') or ''),
        'self_id': str(payload.get('self_id') or '2267236706'),
        'message_segments': _mention_segments(target_user_id, target_display),
    }
    result = wotb_stats.try_handle(content, context)
    if isinstance(result, dict):
        out = result
    elif isinstance(result, str):
        out = {'handled': True, 'reply': result}
    else:
        out = {'handled': False, 'reply': ''}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
