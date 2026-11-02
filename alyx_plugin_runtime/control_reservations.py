"""Generic opaque control-input reservations for framework or plugin owners.

The transport knows only the normalized tokens an owner declares.  It never
interprets those tokens as command grammar, model choices, or owner state.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


_ROOT = Path(__file__).resolve().parents[1]
_STATE_PATH = _ROOT / 'alyx_interaction_runtime' / 'state' / 'plugin_control_reservations.json'
_MAX_TOKENS = 128
_MAX_TOKEN_CHARS = 64
_MAX_TTL_SECONDS = 5 * 60


def _normalized(value: object) -> str:
    return str(value or '').strip()


def canonical_transport(value: object) -> str:
    """Return the stable transport namespace used by cross-ingress reservations."""
    transport = _normalized(value).lower()
    return 'snowluma' if transport in {'snowluma', 'snowluma_history'} else transport


def _identity(*, namespace: object, transport: object, scene: object, user_id: object, group_id: object) -> str:
    """Build a stable opaque namespace; callers never inspect its contents."""
    return json.dumps([
        _normalized(namespace), canonical_transport(transport), _normalized(scene),
        _normalized(user_id), _normalized(group_id),
    ], ensure_ascii=True, separators=(',', ':'))


def _load() -> dict[str, Any]:
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        raw = {}
    entries = raw.get('entries') if isinstance(raw, dict) else None
    return {'version': 1, 'entries': dict(entries) if isinstance(entries, dict) else {}}


def _write(store: dict[str, Any]) -> None:
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = _STATE_PATH.with_suffix('.tmp')
    temporary.write_text(json.dumps(store, ensure_ascii=False, sort_keys=True, separators=(',', ':')), encoding='utf-8')
    os.replace(temporary, _STATE_PATH)


def _purge_expired(store: dict[str, Any], *, now: int) -> bool:
    entries = store['entries']
    expired = [key for key, value in entries.items() if not isinstance(value, dict) or int(value.get('expires_at') or 0) <= now]
    for key in expired:
        entries.pop(key, None)
    return bool(expired)


def _validated_descriptor(descriptor: object, *, now: int) -> dict[str, Any] | None:
    if not isinstance(descriptor, dict) or set(descriptor) != {'tokens', 'expires_at'}:
        return None
    try:
        expires_at = int(descriptor['expires_at'])
    except (TypeError, ValueError):
        return None
    if expires_at <= now or expires_at > now + _MAX_TTL_SECONDS:
        return None
    tokens_raw = descriptor['tokens']
    if not isinstance(tokens_raw, list) or not 1 <= len(tokens_raw) <= _MAX_TOKENS:
        return None
    tokens = [_normalized(value) for value in tokens_raw]
    if any(not token or len(token) > _MAX_TOKEN_CHARS for token in tokens) or len(set(tokens)) != len(tokens):
        return None
    return {'tokens': tokens, 'expires_at': expires_at}


def record(
    descriptor: object,
    *,
    namespace: object,
    transport: object,
    scene: object,
    user_id: object,
    group_id: object,
    now: int | None = None,
) -> bool:
    """Persist one validated owner-issued opaque reservation."""
    current = int(time.time()) if now is None else int(now)
    normalized = _validated_descriptor(descriptor, now=current)
    if normalized is None:
        return False
    store = _load()
    _purge_expired(store, now=current)
    store['entries'][_identity(namespace=namespace, transport=transport, scene=scene, user_id=user_id, group_id=group_id)] = normalized
    _write(store)
    return True


def matches(
    content: object,
    *,
    namespace: object,
    transport: object,
    scene: object,
    user_id: object,
    group_id: object,
    now: int | None = None,
) -> bool:
    """Return whether content equals a live owner-issued opaque token."""
    current = int(time.time()) if now is None else int(now)
    store = _load()
    changed = _purge_expired(store, now=current)
    if changed:
        _write(store)
    entry = store['entries'].get(_identity(namespace=namespace, transport=transport, scene=scene, user_id=user_id, group_id=group_id))
    return isinstance(entry, dict) and _normalized(content) in set(entry.get('tokens') or [])


def clear_matching(
    content: object,
    *,
    namespace: object,
    transport: object,
    scene: object,
    user_id: object,
    group_id: object,
    now: int | None = None,
) -> bool:
    """Consume only a matching live opaque token after a handled receipt."""
    current = int(time.time()) if now is None else int(now)
    store = _load()
    changed = _purge_expired(store, now=current)
    key = _identity(namespace=namespace, transport=transport, scene=scene, user_id=user_id, group_id=group_id)
    entry = store['entries'].get(key)
    matched = isinstance(entry, dict) and _normalized(content) in set(entry.get('tokens') or [])
    if matched:
        store['entries'].pop(key, None)
        changed = True
    if changed:
        _write(store)
    return matched
