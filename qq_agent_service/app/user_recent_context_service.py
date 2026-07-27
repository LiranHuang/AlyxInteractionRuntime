from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app.config_service import get_qqmanager_memory_root

MAX_TEXT_CHARS = 320
MAX_ENTRIES = 80
RECENT_KEEP = 8
SENSITIVE_MARKERS = ('密码', 'token', 'auth-profile', 'cookie', '密钥', 'apikey', 'api key', '登录码', '登录凭据', '2fa', '私钥')


def _safe_user_id(user_id: str | None) -> str:
    uid = ''.join(ch for ch in str(user_id or '').strip() if ch.isalnum() or ch in {'_', '-'})
    return uid[:64]


def _path(user_id: str | None) -> Path | None:
    uid = _safe_user_id(user_id)
    if not uid:
        return None
    return get_qqmanager_memory_root() / 'user_recent_context' / f'{uid}.md'


def _trim_text(text: str | None) -> str:
    value = ' '.join(str(text or '').split())
    lowered = value.lower()
    if str(value).strip() in {'NO_REPLY', '__NO_REPLY__'}:
        return ''
    if any(marker.lower() in lowered for marker in SENSITIVE_MARKERS):
        return ''
    if len(value) > MAX_TEXT_CHARS:
        return value[: MAX_TEXT_CHARS - 1].rstrip() + '…'
    return value


def _parse_entry(line: str) -> dict[str, Any] | None:
    raw = str(line or '').strip()
    if not raw.startswith('- {'):
        return None
    try:
        value = json.loads(raw[2:].strip())
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def _read_entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            item = _parse_entry(line)
            if item is not None:
                rows.append(item)
    except Exception:
        return []
    return rows[-MAX_ENTRIES:]


def _write_entries(path: Path, user_id: str, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f'# user_recent_context {user_id}',
        '',
        'Same-user cross-session recent context for QQMA. Use only when current_speaker.user_id matches this file name. Do not use as evidence for other users.',
        '',
    ]
    lines.extend('- ' + json.dumps(item, ensure_ascii=False, sort_keys=True) for item in entries[-MAX_ENTRIES:])
    path.write_text('\n'.join(lines).rstrip() + '\n', encoding='utf-8')


def record_user_recent_context(user_id: str | None, *, group_id: str | None, scene: str | None, role: str, text: str | None, message_id: str | None = '') -> None:
    uid = _safe_user_id(user_id)
    if not uid:
        return
    trimmed = _trim_text(text)
    if not trimmed:
        return
    role_value = 'assistant' if str(role or '').strip().lower() == 'assistant' else 'user'
    path = _path(uid)
    if path is None:
        return
    entries = _read_entries(path)
    item = {
        'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'user_id': uid,
        'scope': 'group' if str(scene or '').strip().lower() == 'group' else 'private',
        'group_id': str(group_id or '').strip(),
        'role': role_value,
        'text': trimmed,
    }
    mid = str(message_id or '').strip()
    if mid:
        item['message_id'] = mid
    if entries and all(str(entries[-1].get(k, '')) == str(item.get(k, '')) for k in ('user_id', 'scope', 'group_id', 'role', 'text')):
        return
    entries.append(item)
    _write_entries(path, uid, entries)


def get_user_recent_context(user_id: str | None, *, limit: int = RECENT_KEEP) -> dict[str, Any]:
    uid = _safe_user_id(user_id)
    path = _path(uid)
    if not uid or path is None:
        return {'enabled': False, 'user_id': '', 'path': '', 'entries': []}
    entries = _read_entries(path)[-max(1, int(limit or RECENT_KEEP)):]
    return {
        'enabled': bool(entries),
        'user_id': uid,
        'path': str(path),
        'entries': entries,
    }
