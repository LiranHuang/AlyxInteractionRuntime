#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SERVICE_ROOT = ROOT / 'alyx_interaction_runtime'
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from plugins.team_match import runtime as team_match  # noqa: E402


def _read_payload() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    return json.loads(raw)


def main() -> int:
    try:
        payload = _read_payload()
        content = str(payload.get('content') or '').strip()
        context = {
            'scene': 'group',
            'group_id': str(payload.get('group_id') or '').strip(),
            'user_id': str(payload.get('user_id') or '').strip(),
            'display_name': str(payload.get('display_name') or '').strip(),
            'sender_card': str(payload.get('sender_card') or '').strip(),
            'nickname': str(payload.get('nickname') or '').strip(),
            'message_id': str(payload.get('message_id') or '').strip(),
            'content': content,
            'raw_text': str(payload.get('raw_text') or content),
            'dry_run': bool(payload.get('dry_run', False)),
            'source': 'qqma_team_match_tool',
        }
        action = str(payload.get('action') or '').strip().lower()
        if action in {'start_matching', 'direct_start', 'start_team_match'}:
            result = team_match.start_matching_direct(content, context)
        else:
            result = team_match.try_handle(content, context)
        if isinstance(result, dict):
            out = {
                'ok': True,
                'handled': bool(result.get('handled')),
                'reply': str(result.get('reply') or ''),
                'action': str(result.get('action') or result.get('reason') or ''),
            }
        elif isinstance(result, str) and result.strip():
            out = {'ok': True, 'handled': True, 'reply': result.strip(), 'action': 'team_match'}
        else:
            out = {'ok': True, 'handled': False, 'reply': '', 'action': ''}
    except Exception as exc:
        out = {'ok': False, 'handled': False, 'reply': '', 'error_type': exc.__class__.__name__, 'error': str(exc)[:500]}
    print(json.dumps(out, ensure_ascii=False, separators=(',', ':')))
    return 0 if out.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
