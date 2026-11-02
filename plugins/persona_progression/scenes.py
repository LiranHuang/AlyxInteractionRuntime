from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_persona_state_root


SCHEMA_VERSION = 'alyx_persona_scenes_v1'
SCENE_LIMIT = 3
SCENE_MIN_CONFIDENCE = 0.75
SCENE_TTL_SECONDS = 12 * 60 * 60
MAX_SCENE_TEXT_CHARS = 160
_LOCK = threading.RLock()


def scene_store_path() -> Path:
    return get_persona_state_root() / 'possible_scenes.json'


def get_possible_scenes(*, user_id: Any = '', group_id: Any = '', now: datetime | None = None) -> list[dict[str, Any]]:
    scope = _scope(user_id, group_id)
    if not scope:
        return []
    current = _utc(now)
    with _LOCK:
        data = _read_store()
        rows = _active_rows(data, scope, current)
        if rows != list((data.get('scopes') or {}).get(scope) or []):
            _write_scope(data, scope, rows)
        return [_public_row(row) for row in rows]


def update_possible_scene(
    *,
    user_id: Any = '',
    group_id: Any = '',
    scene: dict[str, Any] | None = None,
    source_message_id: Any = '',
    now: datetime | None = None,
) -> dict[str, Any]:
    scope = _scope(user_id, group_id)
    normalized = _normalize_scene(scene)
    if not scope:
        return {'updated': False, 'reason': 'missing_user_id'}
    if normalized is None:
        return {'updated': False, 'reason': 'invalid_scene'}
    if normalized['confidence'] < SCENE_MIN_CONFIDENCE:
        return {'updated': False, 'reason': 'low_confidence', 'threshold': SCENE_MIN_CONFIDENCE}
    current = _utc(now)
    with _LOCK:
        data = _read_store()
        rows = _active_rows(data, scope, current)
        number = normalized['number']
        existing = next((row for row in rows if int(row.get('number') or 0) == number), None)
        if existing is None and number != len(rows) + 1:
            return {'updated': False, 'reason': 'non_contiguous_number', 'expected_number': len(rows) + 1}
        if not normalized['text']:
            rows = [row for row in rows if int(row.get('number') or 0) != number]
            for index, row in enumerate(rows, 1):
                row['number'] = index
            _write_scope(data, scope, rows)
            return {'updated': True, 'action': 'cleared', 'number': number, 'items': [_public_row(row) for row in rows]}
        created_at = str(existing.get('created_at') or current.isoformat()) if existing else current.isoformat()
        expires_at = str(existing.get('expires_at') or (current + timedelta(seconds=SCENE_TTL_SECONDS)).isoformat()) if existing else (current + timedelta(seconds=SCENE_TTL_SECONDS)).isoformat()
        row = {
            'number': number,
            'text': normalized['text'],
            'confidence': normalized['confidence'],
            'created_at': created_at,
            'updated_at': current.isoformat(),
            'expires_at': expires_at,
            'source_message_id': str(source_message_id or '').strip()[:80],
        }
        rows = [item for item in rows if int(item.get('number') or 0) != number]
        rows.append(row)
        rows.sort(key=lambda item: int(item.get('number') or 0))
        _write_scope(data, scope, rows)
        return {'updated': True, 'action': 'upserted', 'number': number, 'items': [_public_row(item) for item in rows]}


def _scope(user_id: Any, group_id: Any) -> str:
    gid = _safe_id(group_id)
    uid = _safe_id(user_id)
    return f'group:{gid}' if gid else (f'private:{uid}' if uid else '')


def _safe_id(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:80]


def _normalize_scene(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    try:
        number = int(value.get('number'))
        confidence = max(0.0, min(1.0, float(value.get('confidence'))))
    except (TypeError, ValueError):
        return None
    if number < 1 or number > SCENE_LIMIT:
        return None
    text = ' '.join(str(value.get('text') if 'text' in value else value.get('scene') or '').split())[:MAX_SCENE_TEXT_CHARS]
    return {'number': number, 'text': text, 'confidence': confidence}


def _utc(value: datetime | None) -> datetime:
    return (value or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _read_store() -> dict[str, Any]:
    path = scene_store_path()
    try:
        data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get('scopes'), dict):
        data['scopes'] = {}
    data['schema_version'] = SCHEMA_VERSION
    return data


def _active_rows(data: dict[str, Any], scope: str, now: datetime) -> list[dict[str, Any]]:
    rows = (data.get('scopes') or {}).get(scope)
    active: list[dict[str, Any]] = []
    for raw in rows if isinstance(rows, list) else []:
        if not isinstance(raw, dict):
            continue
        try:
            expires_at = datetime.fromisoformat(str(raw.get('expires_at') or '')).astimezone(timezone.utc)
        except (TypeError, ValueError):
            continue
        if expires_at > now:
            active.append(dict(raw))
    active.sort(key=lambda item: int(item.get('number') or 0))
    for index, row in enumerate(active[:SCENE_LIMIT], 1):
        row['number'] = index
    return active[:SCENE_LIMIT]


def _write_scope(data: dict[str, Any], scope: str, rows: list[dict[str, Any]]) -> None:
    scopes = data.setdefault('scopes', {})
    if rows:
        scopes[scope] = rows
    else:
        scopes.pop(scope, None)
    path = scene_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(path)


def _public_row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in ('number', 'text', 'confidence', 'created_at', 'updated_at', 'expires_at')}
