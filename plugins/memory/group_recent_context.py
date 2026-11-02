"""Memory plugin storage for recent group context."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_qqmanager_memory_root
from alyx_interaction_runtime.app.message_ids import prompt_message_id

MAX_TEXT_CHARS = 300
MAX_IDENTITY_CHARS = 80
MAX_ENTRIES = 120
RECENT_KEEP = 12
SENSITIVE_MARKERS = ('密码', 'token', 'auth-profile', 'cookie', '密钥', 'apikey', 'api key', '登录码', '登录凭据', '2fa', '私钥')
MAX_SOURCE_FACTS = 4
PROMPT_REF_TEXT_CHARS = 220
PROMPT_IMAGE_REF_RE = re.compile(r'图片:\[media_ref=([^\]]+)\]')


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


def _read_entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            item = _parse_entry(line)
            if item is not None:
                mid = prompt_message_id(item.get('message_id'))
                if mid:
                    item['message_id'] = mid
                else:
                    item.pop('message_id', None)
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


def _safe_source_facts(source_facts: Any, *, message_id: str) -> list[dict[str, Any]]:
    rows = source_facts if isinstance(source_facts, list) else []
    out: list[dict[str, Any]] = []
    mid = prompt_message_id(message_id)
    for idx, raw in enumerate(rows):
        if not isinstance(raw, dict):
            continue
        if str(raw.get('type') or '').strip() != 'qq_chat_image_path':
            continue
        path = str(raw.get('path') or '').strip()
        if not path:
            continue
        image_index = int(raw.get('index') or idx or 0)
        fact: dict[str, Any] = {
            'type': 'qq_chat_image_path',
            'index': image_index,
            'path': path,
            'name': str(raw.get('name') or Path(path).name)[:160],
            'mimeType': str(raw.get('mimeType') or raw.get('mime_type') or '')[:80],
            'mime_type': str(raw.get('mime_type') or raw.get('mimeType') or '')[:80],
            'source': str(raw.get('source') or '')[:80],
            'image_context': str(raw.get('image_context') or 'group_context_memory')[:80],
            'is_quoted_image': bool(raw.get('is_quoted_image', False)),
            'is_forward_record_image': bool(raw.get('is_forward_record_image', False)),
            'recent_context_scope': 'group_recent_context',
        }
        if mid:
            fact['source_message_id'] = mid
            fact['media_ref'] = f'qq_image:{mid}:{image_index}'
        out.append(fact)
        if len(out) >= MAX_SOURCE_FACTS:
            break
    return out


# Shared canonical sanitizer for sealed-batch L2 image inputs.
safe_image_source_facts = _safe_source_facts


def record_group_recent_context(
    group_id: str | None,
    user_id: str | None,
    *,
    role: str,
    text: str | None,
    message_id: str | None = '',
    user_name: str | None = '',
    nickname: str | None = '',
    display_name: str | None = '',
    sender_card: str | None = '',
    source_facts: list[dict[str, Any]] | None = None,
) -> bool:
    gid = _safe_group_id(group_id)
    if not gid:
        return False
    role_value = 'assistant' if str(role or '').strip().lower() == 'assistant' else 'user'
    trimmed = _trim_text(text, role=role_value)
    if not trimmed:
        return False
    path = _path(gid)
    if path is None:
        return False
    uid = ''.join(ch for ch in str(user_id or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]
    item = {
        'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'group_id': gid,
        'user_id': uid,
        'role': role_value,
        'text': trimmed,
    }
    mid = prompt_message_id(message_id)
    if mid:
        item['message_id'] = mid
    if role_value == 'user':
        item.update(_identity_fields(user_name=user_name, nickname=nickname, display_name=display_name, sender_card=sender_card))
        facts = _safe_source_facts(source_facts, message_id=mid or message_id or '')
        if facts:
            item['source_facts'] = facts
    entries = _read_entries(path)
    if entries and all(str(entries[-1].get(k, '')) == str(item.get(k, '')) for k in ('group_id', 'user_id', 'role', 'text')):
        if mid and not prompt_message_id(entries[-1].get('message_id')):
            entries[-1]['message_id'] = mid
            facts = _safe_source_facts(source_facts, message_id=mid)
            if facts:
                entries[-1]['source_facts'] = facts
            _write_entries(path, gid, entries)
            return True
        return False
    entries.append(item)
    _write_entries(path, gid, entries)
    return True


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


def _prompt_injected_target_refs(targets: Any) -> tuple[set[str], set[tuple[str, str, str, str, str]]]:
    rows = targets if isinstance(targets, (list, tuple, set)) else []
    ids: set[str] = set()
    refs: set[tuple[str, str, str, str, str]] = set()
    for raw in rows:
        if isinstance(raw, dict):
            mid = prompt_message_id(raw.get('message_id'))
            if mid:
                ids.add(mid)
            text = _prompt_ref_text(raw.get('text'))
            ref = (
                str(raw.get('ts') or '').strip(),
                str(raw.get('role') or '').strip().lower(),
                ''.join(ch for ch in str(raw.get('user_id') or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64],
                _safe_group_id(str(raw.get('group_id') or '')),
                text,
            )
            if text:
                refs.add(ref)
            continue
        mid = prompt_message_id(raw)
        if mid:
            ids.add(mid)
    return ids, refs


def _prompt_injected_entry_ref(item: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return (
        str(item.get('ts') or '').strip(),
        str(item.get('role') or '').strip().lower(),
        ''.join(ch for ch in str(item.get('user_id') or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64],
        _safe_group_id(str(item.get('group_id') or '')),
        _prompt_ref_text(item.get('text')),
    )


def _prompt_ref_text(value: Any) -> str:
    text = PROMPT_IMAGE_REF_RE.sub(lambda match: f'[图片 media_ref={match.group(1)}]', str(value or ''))
    return ' '.join(text.split())[:PROMPT_REF_TEXT_CHARS]


def mark_group_recent_context_prompt_injected(group_id: str | None, message_ids: Any) -> dict[str, Any]:
    gid = _safe_group_id(group_id)
    path = _path(gid)
    target_ids, target_refs = _prompt_injected_target_refs(message_ids)
    if not gid or path is None or (not target_ids and not target_refs):
        return {'updated': False, 'marked': 0}
    entries = _read_entries(path)
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    marked = 0
    for item in entries:
        mid = prompt_message_id(item.get('message_id'))
        matched = bool(mid and mid in target_ids) or (_prompt_injected_entry_ref(item) in target_refs)
        if not matched or item.get('qqma_prompt_injected_at'):
            continue
        item['qqma_prompt_injected_at'] = now
        marked += 1
    if marked:
        _write_entries(path, gid, entries)
    return {'updated': bool(marked), 'marked': marked}


def normalize_all_group_recent_message_ids() -> dict[str, Any]:
    root = get_qqmanager_memory_root() / 'group_recent_context'
    scanned = 0
    changed = 0
    kept_numeric = 0
    stripped_internal = 0
    converted_prefixed_numeric = 0
    if not root.exists():
        return {'scanned': 0, 'changed': 0, 'kept_numeric': 0, 'stripped_internal': 0, 'converted_prefixed_numeric': 0}
    for path in sorted(root.glob('*.md')):
        gid = _safe_group_id(path.stem)
        if not gid:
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
            normalized_mid = prompt_message_id(raw_mid)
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
            _write_entries(path, gid, raw_entries)
            changed += 1
    return {
        'scanned': scanned,
        'changed': changed,
        'kept_numeric': kept_numeric,
        'stripped_internal': stripped_internal,
        'converted_prefixed_numeric': converted_prefixed_numeric,
    }
