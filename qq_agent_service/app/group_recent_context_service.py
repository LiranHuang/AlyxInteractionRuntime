from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app.config_service import get_qqmanager_memory_root

MAX_TEXT_CHARS = 300
MAX_ENTRIES = 120
RECENT_KEEP = 12
SENSITIVE_MARKERS = ('密码', 'token', 'auth-profile', 'cookie', '密钥', 'apikey', 'api key', '登录码', '登录凭据', '2fa', '私钥')


def _safe_group_id(group_id: str | None) -> str:
    gid = ''.join(ch for ch in str(group_id or '').strip() if ch.isalnum() or ch in {'_', '-'})
    return gid[:64]


def _path(group_id: str | None) -> Path | None:
    gid = _safe_group_id(group_id)
    if not gid:
        return None
    return get_qqmanager_memory_root() / 'group_recent_context' / f'{gid}.md'


def _trim_text(text: str | None, *, role: str = 'user') -> str:
    value = ' '.join(str(text or '').split())
    lowered = value.lower()
    if str(value).strip() in {'NO_REPLY', '__NO_REPLY__'}:
        return ''
    if any(marker.lower() in lowered for marker in SENSITIVE_MARKERS):
        return ''
    if len(value) > MAX_TEXT_CHARS:
        if str(role or '').strip().lower() == 'assistant':
            return value[: MAX_TEXT_CHARS - 1].rstrip() + '…'
        return ''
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


def _write_entries(path: Path, group_id: str, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(entries[-MAX_ENTRIES:], key=lambda x: str(x.get('ts') or ''))
    lines = [
        f'# group_recent_context {group_id}',
        '',
        'Mixed recent group turns for QQMA context bridge. Use only for this group_id. Keep speaker identity distinct; do not treat other users as current_speaker.',
        '',
    ]
    lines.extend('- ' + json.dumps(item, ensure_ascii=False, sort_keys=True) for item in rows)
    path.write_text('\n'.join(lines).rstrip() + '\n', encoding='utf-8')


def record_group_recent_context(group_id: str | None, user_id: str | None, *, role: str, text: str | None, message_id: str | None = '') -> None:
    gid = _safe_group_id(group_id)
    if not gid:
        return
    role_value = 'assistant' if str(role or '').strip().lower() == 'assistant' else 'user'
    trimmed = _trim_text(text, role=role_value)
    if not trimmed:
        return
    path = _path(gid)
    if path is None:
        return
    uid = ''.join(ch for ch in str(user_id or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]
    item = {
        'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'group_id': gid,
        'user_id': uid,
        'role': role_value,
        'text': trimmed,
    }
    mid = str(message_id or '').strip()
    if mid:
        item['message_id'] = mid
    entries = _read_entries(path)
    if entries and all(str(entries[-1].get(k, '')) == str(item.get(k, '')) for k in ('group_id', 'user_id', 'role', 'text')):
        return
    entries.append(item)
    _write_entries(path, gid, entries)


def get_group_recent_context(group_id: str | None, *, limit: int = RECENT_KEEP) -> dict[str, Any]:
    gid = _safe_group_id(group_id)
    path = _path(gid)
    if not gid or path is None:
        return {'enabled': False, 'group_id': '', 'path': '', 'entries': []}
    entries = _read_entries(path)
    rows = sorted(entries, key=lambda x: str(x.get('ts') or ''))[-max(1, int(limit or RECENT_KEEP)):]
    return {
        'enabled': bool(rows),
        'group_id': gid,
        'path': str(path),
        'entries': rows,
    }
