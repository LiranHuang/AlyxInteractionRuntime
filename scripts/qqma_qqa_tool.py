#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / 'qq_agent_service'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from skills import router  # noqa: E402


def _read_payload() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    return json.loads(raw)


def _context(payload: dict[str, Any], content: str) -> dict[str, Any]:
    group_id = str(payload.get('group_id') or '').strip()
    scene = str(payload.get('scene') or ('group' if group_id else 'private')).strip() or 'private'
    return {
        'scene': scene,
        'group_id': group_id,
        'user_id': str(payload.get('user_id') or payload.get('actor_user_id') or '').strip(),
        'message_id': str(payload.get('message_id') or '').strip(),
        'content': content,
        'raw_text': str(payload.get('raw_text') or content),
        'display_name': str(payload.get('display_name') or '').strip(),
        'sender_card': str(payload.get('sender_card') or '').strip(),
        'nickname': str(payload.get('nickname') or '').strip(),
        'self_id': str(payload.get('self_id') or '2267236706').strip(),
        'dry_run': bool(payload.get('dry_run', False)),
        'source': 'qqma_qqa_tool',
        'message_segments': payload.get('message_segments') if isinstance(payload.get('message_segments'), list) else [],
    }


def _normalize_result(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        return {
            'ok': True,
            'handled': bool(result.get('handled')),
            'reply': str(result.get('reply') or ''),
            'action': str(result.get('action') or result.get('reason') or ''),
            'file_path': str(result.get('file_path') or ''),
            'file_sent': result.get('file_sent') if isinstance(result.get('file_sent'), dict) else {},
        }
    if isinstance(result, str) and result.strip():
        return {'ok': True, 'handled': True, 'reply': result.strip(), 'action': 'string_reply'}
    return {'ok': True, 'handled': False, 'reply': '', 'action': ''}


def main() -> int:
    try:
        payload = _read_payload()
        content = str(payload.get('content') or payload.get('command') or '').strip()
        if not content:
            out = {'ok': False, 'handled': False, 'reply': '', 'error': 'missing_content'}
        else:
            out = _normalize_result(router.route(content, _context(payload, content)))
    except Exception as exc:
        out = {
            'ok': False,
            'handled': False,
            'reply': '',
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:500],
        }
    print(json.dumps(out, ensure_ascii=False, separators=(',', ':')))
    return 0 if out.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
