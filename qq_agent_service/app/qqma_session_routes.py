from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
ROUTES_PATH = SERVICE_ROOT / 'state' / 'qqma_session_routes.json'
TURNS_PATH = SERVICE_ROOT / 'state' / 'qqma_turn_correlation.json'
_LOCK = threading.RLock()


def now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def _read_json(path: Path) -> dict[str, Any]:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}
    return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(path)


def route_key_for(scene: str, group_id: str | None = None, user_id: str | None = None, lane: str = '') -> str:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    clean_lane = str(lane or '').strip().replace(':', '_')
    # Group QQMA routing is deliberately one-to-one by group_id; @ and non-@
    # messages must not fork into observed/ad-hoc group sessions.
    if gid:
        return f'group:{gid}'
    suffix = f':{clean_lane}' if clean_lane else ''
    return f'private:{uid or "unknown"}{suffix}'


def session_key_for_route(route_key: str, reset_generation: str = '') -> str:
    seed = f'{route_key}:{reset_generation}' if reset_generation else route_key
    digest = hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]
    return f'agent:qqmanageragent:conv:{digest}'


def upsert_route(*, scene: str, group_id: str | None, user_id: str | None, session_id: str, lane: str = '') -> dict[str, Any]:
    route_key = route_key_for(scene, group_id, user_id, lane)
    now = now_iso()
    with _LOCK:
        data = _read_json(ROUTES_PATH)
        route = data.get(route_key) if isinstance(data.get(route_key), dict) else {}
        if not route:
            route = {
                'route_key': route_key,
                'scene': 'group' if str(group_id or '').strip() else 'private',
                'group_id': str(group_id or '').strip(),
                'user_id': '' if str(group_id or '').strip() else str(user_id or '').strip(),
                'session_id': str(session_id or '').strip(),
                'lane': str(lane or '').strip(),
                'last_seen_output_id': '',
                'last_seen_output_ids': [],
                'last_seen_timestamp_ms': int(time.time() * 1000),
                'created_at': now,
                'updated_at': now,
            }
        else:
            route.update({
                'scene': 'group' if str(group_id or '').strip() else 'private',
                'group_id': str(group_id or '').strip(),
                'user_id': '' if str(group_id or '').strip() else str(user_id or '').strip(),
                'session_id': str(session_id or route.get('session_id') or '').strip(),
                'lane': str(lane or route.get('lane') or '').strip(),
                'updated_at': now,
            })
            route.setdefault('last_seen_output_id', '')
            route.setdefault('last_seen_output_ids', [])
            route.setdefault('last_seen_timestamp_ms', int(time.time() * 1000))
            route.setdefault('created_at', now)
        data[route_key] = route
        _write_json(ROUTES_PATH, data)
        return route


def update_route_cursor(route_key: str, *, output_id: str = '', timestamp_ms: int = 0) -> None:
    with _LOCK:
        data = _read_json(ROUTES_PATH)
        route = data.get(route_key) if isinstance(data.get(route_key), dict) else None
        if not route:
            return
        oid = str(output_id or '').strip()
        if oid:
            route['last_seen_output_id'] = oid
            ids = route.get('last_seen_output_ids') if isinstance(route.get('last_seen_output_ids'), list) else []
            ids = [str(x) for x in ids if str(x).strip()]
            if oid not in ids:
                ids.append(oid)
            route['last_seen_output_ids'] = ids[-200:]
        if int(timestamp_ms or 0) > int(route.get('last_seen_timestamp_ms') or 0):
            route['last_seen_timestamp_ms'] = int(timestamp_ms or 0)
        route['updated_at'] = now_iso()
        data[route_key] = route
        _write_json(ROUTES_PATH, data)


def mark_route_pending(route_key: str, *, ttl_seconds: int = 180) -> None:
    """Mark a route as actively waiting for an async QQMA session reply.

    The session mirror should scan only these pending routes. Historical routes
    remain as routing/cursor state, but must not create idle gateway traffic.
    """
    key = str(route_key or '').strip()
    if not key:
        return
    with _LOCK:
        data = _read_json(ROUTES_PATH)
        route = data.get(key) if isinstance(data.get(key), dict) else None
        if not route:
            return
        route['pending_reply_until_ms'] = int(time.time() * 1000) + max(1, int(ttl_seconds or 180)) * 1000
        route['updated_at'] = now_iso()
        data[key] = route
        _write_json(ROUTES_PATH, data)


def clear_route_pending(route_key: str) -> None:
    key = str(route_key or '').strip()
    if not key:
        return
    with _LOCK:
        data = _read_json(ROUTES_PATH)
        route = data.get(key) if isinstance(data.get(key), dict) else None
        if not route:
            return
        route.pop('pending_reply_until_ms', None)
        route['updated_at'] = now_iso()
        data[key] = route
        _write_json(ROUTES_PATH, data)


def all_routes() -> list[dict[str, Any]]:
    with _LOCK:
        data = _read_json(ROUTES_PATH)
    by_key: dict[str, dict[str, Any]] = {}
    for raw_key, raw in data.items():
        if not isinstance(raw, dict) or not str(raw.get('session_id') or '').strip():
            continue
        canonical_key = route_key_for(str(raw.get('scene') or ''), raw.get('group_id'), raw.get('user_id'), '')
        route = dict(raw)
        route['route_key'] = canonical_key
        if str(route.get('group_id') or '').strip():
            route['lane'] = ''
            if str(raw_key) != canonical_key:
                route['session_id'] = session_key_for_route(canonical_key)
        previous = by_key.get(canonical_key)
        prefer_route = previous is None or str(route.get('updated_at') or '') >= str(previous.get('updated_at') or '')
        if str(raw_key) == canonical_key:
            prefer_route = True
        if previous is not None and str(previous.get('route_key') or '') == canonical_key and str(raw_key) != canonical_key:
            prefer_route = False
        if prefer_route:
            by_key[canonical_key] = route
    return sorted(by_key.values(), key=lambda r: str(r.get('route_key') or ''))


def record_turn(*, run_id: str, session_id: str, scene: str, group_id: str | None, user_id: str | None, inbound_message_id: str | None = '') -> None:
    rid = str(run_id or '').strip()
    if not rid:
        return
    with _LOCK:
        data = _read_json(TURNS_PATH)
        data[rid] = {
            'session_id': str(session_id or '').strip(),
            'scene': 'group' if str(group_id or '').strip() else 'private',
            'group_id': str(group_id or '').strip(),
            'speaker_user_id': str(user_id or '').strip(),
            'inbound_message_id': str(inbound_message_id or '').strip(),
            'submitted_at': now_iso(),
        }
        # Keep this bounded; exact old turn correlation is not needed forever.
        if len(data) > 2000:
            items = sorted(data.items(), key=lambda kv: str((kv[1] or {}).get('submitted_at') or ''))[-1500:]
            data = dict(items)
        _write_json(TURNS_PATH, data)


def turn_for_run(run_id: str) -> dict[str, Any]:
    with _LOCK:
        data = _read_json(TURNS_PATH)
    item = data.get(str(run_id or '').strip())
    return item if isinstance(item, dict) else {}


def latest_turn_for_session(session_id: str) -> dict[str, Any]:
    sid = str(session_id or '').strip()
    if not sid:
        return {}
    with _LOCK:
        data = _read_json(TURNS_PATH)
    matches = [item for item in data.values() if isinstance(item, dict) and str(item.get('session_id') or '').strip() == sid]
    if not matches:
        return {}
    matches.sort(key=lambda item: str(item.get('submitted_at') or ''))
    return dict(matches[-1])


def latest_turn_for_session_before(session_id: str, timestamp_ms: int) -> dict[str, Any]:
    sid = str(session_id or '').strip()
    if not sid:
        return {}
    cutoff = int(timestamp_ms or 0)
    cutoff_seconds = cutoff / 1000 if cutoff > 10_000_000_000 else cutoff
    if cutoff_seconds <= 0:
        return latest_turn_for_session(sid)
    cutoff_key = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(cutoff_seconds))
    with _LOCK:
        data = _read_json(TURNS_PATH)
    matches = [
        item for item in data.values()
        if isinstance(item, dict)
        and str(item.get('session_id') or '').strip() == sid
        and str(item.get('submitted_at') or '') <= cutoff_key
    ]
    if not matches:
        return {}
    matches.sort(key=lambda item: str(item.get('submitted_at') or ''))
    return dict(matches[-1])
