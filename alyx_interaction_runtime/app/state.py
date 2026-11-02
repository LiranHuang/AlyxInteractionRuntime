from __future__ import annotations

import json
import time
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


def append_turn(user_id: str | None, group_id: str | None, role: str, content: str, *, keep: int = 20) -> None:
    key = conversation_key(user_id, group_id)
    data = _load()
    rows = data.get(key) if isinstance(data.get(key), list) else []
    rows.append({'role': str(role or 'user'), 'content': str(content or '')})
    data[key] = rows[-max(2, int(keep)) :]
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
