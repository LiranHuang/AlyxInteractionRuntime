from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from alyx_interaction_runtime.app.config_service import get_state_root

STATE_PATH = get_state_root() / 'inbound_dedupe.json'
DEFAULT_TTL_SECONDS = 7200
MAX_ENTRIES = 10000
_LOCK = threading.RLock()


def _load() -> dict[str, Any]:
    try:
        if not STATE_PATH.exists():
            return {}
        data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp_path.replace(STATE_PATH)


def _hash_text(text: str) -> str:
    return hashlib.sha256(' '.join(str(text or '').split()).encode('utf-8')).hexdigest()[:16]


def _key(*, scene: str, user_id: str, group_id: str, message_id: str, content: str) -> str:
    sc = 'group' if str(scene or '').strip() == 'group' else 'private'
    target = str(group_id or '').strip() if sc == 'group' else str(user_id or '').strip()
    mid = str(message_id or '').strip()
    return f'{sc}:{target}:{mid}'


def should_suppress_duplicate_inbound(*, scene: str, user_id: str, group_id: str, message_id: str, content: str, ttl_seconds: int = DEFAULT_TTL_SECONDS, reservation_id: str = '', recover_reservation: bool = False) -> bool:
    mid = str(message_id or '').strip()
    if not mid:
        return False
    now = time.time()
    ttl = max(5, int(ttl_seconds or DEFAULT_TTL_SECONDS))
    with _LOCK:
        data = _load()
        changed = False
        for key in list(data.keys()):
            if isinstance(data[key], dict) and data[key].get('status') == 'processing':
                continue
            try:
                ts = float((data.get(key) or {}).get('ts', 0) if isinstance(data.get(key), dict) else data.get(key, 0))
            except Exception:
                ts = 0
            if now - ts > ttl:
                data.pop(key, None)
                changed = True
        key = _key(scene=scene, user_id=user_id, group_id=group_id, message_id=mid, content=content)
        existing = data.get(key) if isinstance(data.get(key), dict) else None
        if existing:
            if recover_reservation and existing.get('status') == 'processing' and existing.get('reservation_id') == reservation_id:
                return False
            audit(
                'inbound_duplicate_suppressed',
                scene=str(scene or ''),
                group_id=safe_group_id(group_id),
                user_id=safe_user_id(user_id),
                message_id=mid,
                first_seen_ts=existing.get('ts'),
                content_preview=preview_text(content, 120),
            )
            if changed:
                _save(data)
            return True
        data[key] = {
            'ts': now,
            'scene': 'group' if str(scene or '').strip() == 'group' else 'private',
            'user_id': str(user_id or '').strip(),
            'group_id': str(group_id or '').strip(),
            'message_id': mid,
            'content_hash': _hash_text(content),
        }
        if reservation_id:
            data[key]['reservation_id'] = str(reservation_id)
        if recover_reservation:
            data[key]['status'] = 'processing'
        if len(data) > MAX_ENTRIES:
            processing = {k: v for k, v in data.items() if isinstance(v, dict) and v.get('status') == 'processing'}
            completed = [(k, v) for k, v in data.items() if k not in processing]
            completed.sort(key=lambda kv: float(kv[1].get('ts', 0) if isinstance(kv[1], dict) else kv[1]))
            keep = max(0, MAX_ENTRIES - len(processing))
            data = {**dict(completed[-keep:] if keep else []), **processing}
        _save(data)
        return False


def complete_inbound_reservation(*, scene: str, user_id: str, group_id: str, message_id: str, reservation_id: str) -> None:
    key = _key(scene=scene, user_id=user_id, group_id=group_id, message_id=message_id, content='')
    with _LOCK:
        data = _load()
        entry = data.get(key)
        if isinstance(entry, dict) and entry.get('reservation_id') == reservation_id:
            entry.update(status='completed', ts=time.time())
            _save(data)


def release_unprocessed_inbound(*, scene: str, user_id: str, group_id: str, message_id: str, reservation_id: str) -> bool:
    """Release only the exact admission whose turn was never started."""
    if not str(message_id or '').strip() or not str(reservation_id or '').strip():
        return False
    key = _key(scene=scene, user_id=user_id, group_id=group_id, message_id=message_id, content='')
    with _LOCK:
        data = _load()
        existing = data.get(key)
        if not isinstance(existing, dict) or existing.get('reservation_id') != reservation_id:
            return False
        del data[key]
        _save(data)
        return True
