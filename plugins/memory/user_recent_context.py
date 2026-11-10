"""Memory plugin storage for recent user context."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_qqmanager_memory_root
from alyx_interaction_runtime.app.message_ids import prompt_message_id

MAX_TEXT_CHARS = 320
MAX_IDENTITY_CHARS = 80
MAX_ENTRIES = 80
RECENT_KEEP = 8
SENSITIVE_MARKERS = ('密码', 'token', 'auth-profile', 'cookie', '密钥', 'apikey', 'api key', '登录码', '登录凭据', '2fa', '私钥')
PROMPT_REF_TEXT_CHARS = 220
PROMPT_IMAGE_REF_RE = re.compile(r'图片:\[media_ref=([^\]]+)\]')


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
    readable = explicit_name or display or nick or card
    aliases: list[str] = []
    seen: set[str] = set()
    for value in (explicit_name, display, nick, card):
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
    instruction_interaction: bool = False,
    upgrade_only: bool = False,
) -> bool:
    """Record one L1 entry, or strictly upgrade an existing matching tail entry."""
    uid = _safe_user_id(user_id)
    if not uid:
        return False
    trimmed = _trim_text(text)
    if not trimmed:
        return False
    role_value = 'assistant' if str(role or '').strip().lower() == 'assistant' else 'user'
    path = _path(uid)
    if path is None:
        return False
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
    if instruction_interaction:
        item['instruction_interaction'] = True
    if entries and all(str(entries[-1].get(k, '')) == str(item.get(k, '')) for k in ('user_id', 'scope', 'group_id', 'role', 'text')) and (upgrade_only or (mid and _normalize_message_id(entries[-1].get('message_id')) == mid)):
        if upgrade_only and (not mid or _normalize_message_id(entries[-1].get('message_id')) != mid):
            return False
        changed = False
        if mid and not _normalize_message_id(entries[-1].get('message_id')):
            entries[-1]['message_id'] = mid
            changed = True
        if instruction_interaction and entries[-1].get('instruction_interaction') is not True:
            entries[-1]['instruction_interaction'] = True
            changed = True
        if changed:
            _write_entries(path, uid, entries)
        return changed
    if upgrade_only:
        return False
    entries.append(item)
    _write_entries(path, uid, entries)
    return True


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


def _prompt_injected_target_refs(targets: Any) -> tuple[set[str], set[tuple[str, str, str, str, str]]]:
    rows = targets if isinstance(targets, (list, tuple, set)) else []
    ids: set[str] = set()
    refs: set[tuple[str, str, str, str, str]] = set()
    for raw in rows:
        if isinstance(raw, dict):
            mid = _normalize_message_id(raw.get('message_id'))
            if mid:
                ids.add(mid)
            text = _prompt_ref_text(raw.get('text'))
            ref = (
                str(raw.get('ts') or '').strip(),
                str(raw.get('role') or '').strip().lower(),
                _safe_user_id(str(raw.get('user_id') or '')),
                str(raw.get('group_id') or '').strip(),
                text,
            )
            if text:
                refs.add(ref)
            continue
        mid = _normalize_message_id(raw)
        if mid:
            ids.add(mid)
    return ids, refs


def _prompt_injected_entry_ref(item: dict[str, Any]) -> tuple[str, str, str, str, str]:
    scope = str(item.get('scope') or '').strip().lower()
    group_id = str(item.get('group_id') or '').strip() if scope == 'group' else ''
    return (
        str(item.get('ts') or '').strip(),
        str(item.get('role') or '').strip().lower(),
        _safe_user_id(str(item.get('user_id') or '')),
        group_id,
        _prompt_ref_text(item.get('text')),
    )


def _prompt_ref_text(value: Any) -> str:
    text = PROMPT_IMAGE_REF_RE.sub(lambda match: f'[图片 media_ref={match.group(1)}]', str(value or ''))
    return ' '.join(text.split())[:PROMPT_REF_TEXT_CHARS]


def mark_user_recent_context_prompt_injected(user_id: str | None, message_ids: Any) -> dict[str, Any]:
    uid = _safe_user_id(user_id)
    path = _path(uid)
    target_ids, target_refs = _prompt_injected_target_refs(message_ids)
    if not uid or path is None or (not target_ids and not target_refs):
        return {'updated': False, 'marked': 0}
    entries = _read_entries(path)
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    marked = 0
    for item in entries:
        mid = _normalize_message_id(item.get('message_id'))
        matched = bool(mid and mid in target_ids) or (_prompt_injected_entry_ref(item) in target_refs)
        if not matched or item.get('qqma_prompt_injected_at'):
            continue
        item['qqma_prompt_injected_at'] = now
        marked += 1
    if marked:
        _write_entries(path, uid, entries)
    return {'updated': bool(marked), 'marked': marked}
