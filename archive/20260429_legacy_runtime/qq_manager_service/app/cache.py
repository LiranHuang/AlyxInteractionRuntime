from __future__ import annotations

import json
import time
from pathlib import Path

BASE = Path('/home/leon/OpenClawWorkspaces/message_bridge/qq_manager_service')
CACHE_PATH = BASE / 'state/response_cache.json'
TTL_SECONDS = 300


def _load() -> dict:
    if not CACHE_PATH.exists():
        return {}
    try:
        return json.loads(CACHE_PATH.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _save(data: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _key(group_id: str, user_id: str, content: str) -> str:
    return f'{group_id}:{user_id}:{content.strip()}'


def get_cached_reply(group_id: str, user_id: str, content: str) -> dict | None:
    data = _load()
    entry = data.get(_key(group_id, user_id, content))
    if not isinstance(entry, dict):
        return None
    ts = float(entry.get('ts', 0))
    if time.time() - ts > TTL_SECONDS:
        return None
    reply = entry.get('reply')
    return reply if isinstance(reply, dict) else None


def set_cached_reply(group_id: str, user_id: str, content: str, reply: dict) -> None:
    data = _load()
    data[_key(group_id, user_id, content)] = {'ts': time.time(), 'reply': reply}
    _save(data)
