from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from alyx_interaction_runtime.app.config_service import get_state_root
from alyx_interaction_runtime.app.time_service import BEIJING_TZ


ARCHIVE_CONTRACT = 'air-conversation-archive.v1'
_WRITE_LOCK = threading.RLock()
_SAFE_COMPONENT = re.compile(r'[^0-9A-Za-z_.-]+')


def conversation_archive_root() -> Path:
    configured = str(os.getenv('ALYX_CONVERSATION_ARCHIVE_ROOT') or '').strip()
    return Path(configured).resolve() if configured else get_state_root() / 'conversation_archive'


def _component(value: Any, fallback: str = 'unknown') -> str:
    clean = _SAFE_COMPONENT.sub('_', str(value or '').strip()).strip('._')[:120]
    return clean or fallback


def _event_datetime(envelope: Mapping[str, Any]) -> datetime:
    metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), Mapping) else {}
    raw_event_time = metadata.get('snowluma_event_time')
    try:
        epoch = float(raw_event_time)
        if epoch > 10_000_000_000:
            epoch /= 1000
        if epoch > 0:
            return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone(BEIJING_TZ)
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    value = str(envelope.get('timestamp') or '').strip()
    if value:
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(BEIJING_TZ)
        except ValueError:
            pass
    return datetime.now(BEIJING_TZ)


def _archive_identity(envelope: Mapping[str, Any]) -> tuple[str, str, str, str, str]:
    source = envelope.get('source') if isinstance(envelope.get('source'), Mapping) else {}
    account = envelope.get('account_ref') if isinstance(envelope.get('account_ref'), Mapping) else {}
    channel = envelope.get('channel') if isinstance(envelope.get('channel'), Mapping) else {}
    conversation = envelope.get('conversation_ref') if isinstance(envelope.get('conversation_ref'), Mapping) else {}
    metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), Mapping) else {}
    transport = str(metadata.get('transport') or source.get('system') or 'snowluma')
    account_id = str(account.get('account_id') or account.get('self_id') or metadata.get('account_id') or 'default')
    scene = 'group' if str(channel.get('scene') or '') == 'group' else 'private'
    conversation_id = str(conversation.get('id') or metadata.get('group_id') or metadata.get('user_id') or 'unknown')
    raw_message_id = str(metadata.get('raw_message_id') or '').strip()
    return transport, account_id, scene, conversation_id, raw_message_id


def _dedupe_key(envelope: Mapping[str, Any]) -> str:
    transport, account_id, scene, conversation_id, raw_message_id = _archive_identity(envelope)
    if raw_message_id:
        identity = ['raw', transport, account_id, scene, conversation_id, raw_message_id]
    else:
        metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), Mapping) else {}
        user = envelope.get('user_ref') if isinstance(envelope.get('user_ref'), Mapping) else {}
        content = envelope.get('content') if isinstance(envelope.get('content'), Mapping) else {}
        identity = [
            'fallback', transport, account_id, scene, conversation_id,
            str(user.get('id') or ''), str(metadata.get('snowluma_event_time') or ''),
            str(content.get('text') or ''),
            json.dumps(metadata.get('raw_message'), ensure_ascii=False, sort_keys=True, default=str),
        ]
    return hashlib.sha256('\x1f'.join(identity).encode('utf-8')).hexdigest()


def archive_path_for_envelope(envelope: Mapping[str, Any], *, root: Path | None = None) -> Path:
    _transport, account_id, scene, conversation_id, _raw_message_id = _archive_identity(envelope)
    platform = str(((envelope.get('channel') or {}) if isinstance(envelope.get('channel'), Mapping) else {}).get('platform') or 'qq')
    day = _event_datetime(envelope).date().isoformat()
    base = Path(root) if root is not None else conversation_archive_root()
    return base / _component(account_id, 'default') / _component(platform, 'qq') / scene / _component(conversation_id) / f'{day}.jsonl'


def _record_from_envelope(envelope: Mapping[str, Any]) -> dict[str, Any]:
    transport, account_id, scene, conversation_id, raw_message_id = _archive_identity(envelope)
    metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), Mapping) else {}
    account = envelope.get('account_ref') if isinstance(envelope.get('account_ref'), Mapping) else {}
    user = envelope.get('user_ref') if isinstance(envelope.get('user_ref'), Mapping) else {}
    channel = envelope.get('channel') if isinstance(envelope.get('channel'), Mapping) else {}
    content = envelope.get('content') if isinstance(envelope.get('content'), Mapping) else {}
    event_at = _event_datetime(envelope)
    return {
        'contract': ARCHIVE_CONTRACT,
        'archive_key': _dedupe_key(envelope),
        'account_id': account_id,
        'self_id': str(account.get('self_id') or ''),
        'transport': transport,
        'ingress_transport': str(metadata.get('ingress_transport') or transport),
        'platform': str(channel.get('platform') or 'qq'),
        'scene': scene,
        'conversation_id': conversation_id,
        'group_id': conversation_id if scene == 'group' else '',
        'peer_user_id': conversation_id if scene == 'private' else '',
        'message_id': str(envelope.get('message_id') or ''),
        'raw_message_id': raw_message_id,
        'event_time': event_at.isoformat(),
        'event_date': event_at.date().isoformat(),
        'sender': {
            'user_id': str(user.get('id') or metadata.get('user_id') or ''),
            'display_name': str(user.get('display_name') or ''),
            'nickname': str(metadata.get('sender_nickname') or metadata.get('nickname') or ''),
            'card': str(metadata.get('sender_card') or ''),
            'role': str(metadata.get('sender_role') or ''),
            'title': str(metadata.get('sender_title') or ''),
        },
        'content': {
            'text': str(content.get('text') or ''),
            'raw': metadata.get('raw_message'),
        },
        'segments': list(envelope.get('message_segments') or []),
        'media': dict(envelope.get('media') or {}) if isinstance(envelope.get('media'), Mapping) else {},
        'reply_to_message_id': str(envelope.get('quoted_message_id') or ''),
        'explicitly_mentioned': bool(metadata.get('explicitly_mentioned', False)),
        'route_key': str(((envelope.get('source') or {}) if isinstance(envelope.get('source'), Mapping) else {}).get('route_key') or ''),
        'account_generation': int(metadata.get('snowluma_account_generation') or 0),
    }


def _existing_archive_keys(path: Path) -> set[str]:
    if not path.exists():
        return set()
    keys: set[str] = set()
    with path.open('r', encoding='utf-8', errors='ignore') as handle:
        for line in handle:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict) and value.get('archive_key'):
                keys.add(str(value['archive_key']))
    return keys


def archive_admitted_message(envelope: Mapping[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    """Persist one admitted normalized inbound message before any business routing."""

    record = _record_from_envelope(envelope)
    path = archive_path_for_envelope(envelope, root=root)
    with _WRITE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        if record['archive_key'] in _existing_archive_keys(path):
            return {'written': False, 'duplicate': True, 'path': str(path), 'archive_key': record['archive_key']}
        encoded = json.dumps(record, ensure_ascii=False, separators=(',', ':'), default=str)
        with path.open('a', encoding='utf-8', newline='\n') as handle:
            handle.write(encoded + '\n')
            handle.flush()
            os.fsync(handle.fileno())
    return {'written': True, 'duplicate': False, 'path': str(path), 'archive_key': record['archive_key']}


def read_archive_records(paths: Iterable[Path | str]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for candidate in paths:
        path = Path(candidate)
        try:
            lines = path.read_text(encoding='utf-8', errors='ignore').splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict) and value.get('contract') == ARCHIVE_CONTRACT:
                records.append(value)
    return records


def find_group_archive_files(
    group_ids: Iterable[str],
    start_date: date,
    end_date: date,
    *,
    account_id: str,
    root: Path | None = None,
) -> dict[str, dict[str, Path]]:
    base = Path(root) if root is not None else conversation_archive_root()
    wanted = {_component(group_id): str(group_id) for group_id in group_ids if str(group_id).strip()}
    found: dict[str, dict[str, Path]] = {group_id: {} for group_id in wanted.values()}
    account_dir = base / _component(account_id, 'default')
    if not account_dir.is_dir():
        return found
    for platform_dir in account_dir.iterdir():
        group_root = platform_dir / 'group'
        if not group_root.is_dir():
            continue
        for safe_group, original_group in wanted.items():
            conversation_dir = group_root / safe_group
            if not conversation_dir.is_dir():
                continue
            for path in conversation_dir.glob('*.jsonl'):
                try:
                    day = date.fromisoformat(path.stem)
                except ValueError:
                    continue
                if start_date <= day <= end_date:
                    found[original_group][day.isoformat()] = path
    return found
