from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_state_root

STATE_PATH = get_state_root() / 'conversation_state.json'
RATE_LIMIT_PATH = get_state_root() / 'rate_limit_state.json'


def conversation_key(user_id: str | None, group_id: str | None) -> str:
    """Legacy per-speaker state key for recent context and rate limits."""
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    if gid:
        return f'g:{gid}:u:{uid}'
    return f'p:{uid}'


def model_conversation_key(user_id: str | None, group_id: str | None) -> str:
    """Canonical AIR conversation: one shared session per group, one per private peer."""
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    if gid:
        return f'group:{gid}'
    return f'private:{uid}'


def _load() -> dict[str, Any]:
    try:
        if not STATE_PATH.exists():
            return {}
        return json.loads(STATE_PATH.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _save(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def append_turn(user_id: str | None, group_id: str | None, role: str, content: str, *, keep: int = 20, instruction_interaction: bool = False) -> None:
    key = conversation_key(user_id, group_id)
    data = _load()
    rows = data.get(key) if isinstance(data.get(key), list) else []
    row = {'role': str(role or 'user'), 'content': str(content or '')}
    if instruction_interaction and not str(group_id or '').strip():
        row.update(instruction_interaction=True, instruction_id=uuid.uuid4().hex)
    rows.append(row)
    data[key] = rows[-max(2, int(keep)) :]
    _save(data)


def mark_private_instruction_turn(user_id: str | None, text: str) -> bool:
    """Tag the matching inbound command after its plugin has classified it."""
    key = conversation_key(user_id, '')
    data = _load()
    rows = data.get(key) if isinstance(data.get(key), list) else []
    for row in reversed(rows):
        if isinstance(row, dict) and row.get('role') == 'user' and row.get('content') == text:
            if not row.get('instruction_id'):
                row.update(instruction_interaction=True, instruction_id=uuid.uuid4().hex)
                _save(data)
            return True
    return False


def private_unread_instruction_turns(user_id: str | None) -> list[dict[str, str]]:
    """Return only tagged private command turns; never expose credential prompts."""
    sensitive = ('密码', '验证码', '登录码', '登录凭据', 'token', 'cookie', '密钥', 'apikey', 'api key', '2fa', '私钥')
    rows = get_recent(user_id, '', limit=20)
    result = []
    for row in rows:
        text = str(row.get('content') or '').strip()
        if (row.get('instruction_interaction') is not True or row.get('instruction_consumed')
                or not row.get('instruction_id') or not text
                or any(marker in text.lower() for marker in sensitive)):
            continue
        result.append({'id': str(row['instruction_id']), 'role': str(row.get('role') or ''), 'text': text[:1200]})
    return result[-12:]


def consume_private_instruction_turns(user_id: str | None, ids: list[str]) -> None:
    data = _load()
    rows = data.get(conversation_key(user_id, ''))
    if not isinstance(rows, list):
        return
    selected = set(ids)
    for row in rows:
        if isinstance(row, dict) and row.get('instruction_id') in selected:
            row['instruction_consumed'] = True
    _save(data)


def get_recent(user_id: str | None, group_id: str | None, limit: int = 3) -> list[dict[str, Any]]:
    key = conversation_key(user_id, group_id)
    data = _load()
    rows = data.get(key) if isinstance(data.get(key), list) else []
    return [x for x in rows[-max(1, int(limit)) :] if isinstance(x, dict)]


def check_rate_limit(user_id: str | None, group_id: str | None, *, skip: bool = False, min_interval_seconds: float = 0.9) -> bool:
    if skip:
        return True
    key = conversation_key(user_id, group_id)
    now = float(time.time())
    try:
        data = json.loads(RATE_LIMIT_PATH.read_text(encoding='utf-8')) if RATE_LIMIT_PATH.exists() else {}
    except Exception:
        data = {}
    last = float((data or {}).get(key, 0) or 0)
    if last and now - last < max(0.1, float(min_interval_seconds)):
        return False
    data = data if isinstance(data, dict) else {}
    data[key] = now
    RATE_LIMIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RATE_LIMIT_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    return True
