from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app.config_service import get_qqmanager_memory_root
from qq_agent_service.app.qqma_memory_v2.message_ids import prompt_message_id

MAX_TEXT_CHARS = 320
MAX_IDENTITY_CHARS = 80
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


def _trim_identity(value: Any) -> str:
    text = ' '.join(str(value or '').split())
    if not text:
        return ''
    lowered = text.lower()
    if any(marker.lower() in lowered for marker in SENSITIVE_MARKERS):
        return ''
    return text[:MAX_IDENTITY_CHARS]


def _identity_fields(*, user_name: Any = '', nickname: Any = '', display_name: Any = '', sender_card: Any = '') -> dict[str, Any]:
    card = _trim_identity(sender_card)
    display = _trim_identity(display_name)
    nick = _trim_identity(nickname)
    explicit_name = _trim_identity(user_name)
    readable = card or display or nick or explicit_name
    aliases: list[str] = []
    seen: set[str] = set()
    for value in (card, display, nick, explicit_name):
        key = value.lower()
        if not key or key in seen:
            continue
        seen.add(key)
        aliases.append(value)
    out: dict[str, Any] = {}
    if readable:
        out['user_name'] = readable
    if nick:
        out['nickname'] = nick
    if display:
        out['display_name'] = display
    if card:
        out['sender_card'] = card
    if aliases:
        out['aliases'] = aliases[:8]
    return out


def _parse_entry(line: str) -> dict[str, Any] | None:
    raw = str(line or '').strip()
    if not raw.startswith('- {'):
        return None
    try:
        value = json.loads(raw[2:].strip())
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def _normalize_message_id(message_id: Any) -> str:
    return prompt_message_id(message_id)


def _read_entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            item = _parse_entry(line)
            if item is not None:
                mid = _normalize_message_id(item.get('message_id'))
                if mid:
                    item['message_id'] = mid
                else:
                    item.pop('message_id', None)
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


def record_user_recent_context(
    user_id: str | None,
    *,
    group_id: str | None,
    scene: str | None,
    role: str,
    text: str | None,
    message_id: str | None = '',
    user_name: str | None = '',
    nickname: str | None = '',
    display_name: str | None = '',
    sender_card: str | None = '',
) -> None:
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
    scope = 'group' if str(scene or '').strip().lower() == 'group' and str(group_id or '').strip() else 'private'
    item = {
        'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'user_id': uid,
        'scope': scope,
        'group_id': str(group_id or '').strip() if scope == 'group' else '',
        'role': role_value,
        'text': trimmed,
    }
    mid = _normalize_message_id(message_id)
    if mid:
        item['message_id'] = mid
    if role_value == 'user':
        item.update(_identity_fields(user_name=user_name, nickname=nickname, display_name=display_name, sender_card=sender_card))
    if entries and all(str(entries[-1].get(k, '')) == str(item.get(k, '')) for k in ('user_id', 'scope', 'group_id', 'role', 'text')):
        return
    entries.append(item)
    _write_entries(path, uid, entries)


def normalize_all_user_recent_message_ids() -> dict[str, Any]:
    root = get_qqmanager_memory_root() / 'user_recent_context'
    scanned = 0
    changed = 0
    kept_numeric = 0
    stripped_internal = 0
    converted_prefixed_numeric = 0
    if not root.exists():
        return {'scanned': 0, 'changed': 0, 'kept_numeric': 0, 'stripped_internal': 0, 'converted_prefixed_numeric': 0}
    for path in sorted(root.glob('*.md')):
        uid = _safe_user_id(path.stem)
        if not uid:
            continue
        scanned += 1
        raw_entries: list[dict[str, Any]] = []
        try:
            for line in path.read_text(encoding='utf-8').splitlines():
                item = _parse_entry(line)
                if item is not None:
                    raw_entries.append(item)
        except Exception:
            continue
        dirty = False
        for item in raw_entries:
            raw_mid = str(item.get('message_id') or '').strip()
            normalized_mid = _normalize_message_id(raw_mid)
            if normalized_mid and normalized_mid == raw_mid and raw_mid.isdigit():
                kept_numeric += 1
            if raw_mid and normalized_mid and raw_mid != normalized_mid:
                converted_prefixed_numeric += 1
            if raw_mid and not normalized_mid:
                stripped_internal += 1
            if normalized_mid:
                if item.get('message_id') != normalized_mid:
                    item['message_id'] = normalized_mid
                    dirty = True
            elif 'message_id' in item:
                item.pop('message_id', None)
                dirty = True
        if dirty:
            _write_entries(path, uid, raw_entries)
            changed += 1
    return {
        'scanned': scanned,
        'changed': changed,
        'kept_numeric': kept_numeric,
        'stripped_internal': stripped_internal,
        'converted_prefixed_numeric': converted_prefixed_numeric,
    }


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
