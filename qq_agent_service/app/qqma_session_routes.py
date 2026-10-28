from __future__ import annotations

import calendar
import copy
import glob
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from qq_agent_service.app.config_service import get_active_agent_session_artifacts_dir, get_active_chat_agent_id, session_key_matches_active_agent

SERVICE_ROOT = Path(__file__).resolve().parents[1]
ROUTES_PATH = SERVICE_ROOT / 'state' / 'qqma_session_routes.json'
TURNS_PATH = SERVICE_ROOT / 'state' / 'qqma_turn_correlation.json'
SESSION_MAP_PATH = SERVICE_ROOT / 'state' / 'openclaw_sessions.json'
OPENCLAW_AGENT_SESSION_DIR = get_active_agent_session_artifacts_dir()
_LOCK = threading.RLock()
_ROUTE_LOCK_STATE = threading.local()
_JSON_CACHE: dict[Path, tuple[tuple[int, int], dict[str, Any]]] = {}

DEFAULT_PENDING_TIMEOUT_MS = 3_600_000
DEFAULT_OBSERVE_WINDOW_MS = 600_000
OBSERVED_ROUTE_TTL_MS = 180_000
PROACTIVE_TOPIC_REPLY_TTL_MS = 75_000
FINAL_DELIVERY_PENDING_STATUSES = {'pending', 'interim_delivered'}


@contextmanager
def route_lifecycle_lock():
    """Serialize route, mapping, and session-artifact lifecycle across processes."""
    _LOCK.acquire()
    depth = int(getattr(_ROUTE_LOCK_STATE, 'depth', 0) or 0)
    if depth:
        _ROUTE_LOCK_STATE.depth = depth + 1
        try:
            yield
        finally:
            _ROUTE_LOCK_STATE.depth = depth
            _LOCK.release()
        return
    lock_path = ROUTES_PATH.with_name(f'{ROUTES_PATH.name}.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open('a+b')
    locked = False
    try:
        if os.name == 'nt':
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b'\0')
                handle.flush()
            deadline = time.monotonic() + 60.0
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f'qqma_route_lifecycle_lock_timeout:{lock_path}')
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            locked = True
        _ROUTE_LOCK_STATE.depth = 1
        yield
    finally:
        _ROUTE_LOCK_STATE.depth = 0
        if locked:
            if os.name == 'nt':
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
        _LOCK.release()


def now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def _read_json(path: Path) -> dict[str, Any]:
    try:
        if path.exists():
            stat = path.stat()
            fingerprint = (int(stat.st_mtime_ns), int(stat.st_size))
            cached = _JSON_CACHE.get(path)
            if cached and cached[0] == fingerprint:
                return copy.deepcopy(cached[1])
            data = json.loads(path.read_text(encoding='utf-8'))
            normalized = data if isinstance(data, dict) else {}
            _JSON_CACHE[path] = (fingerprint, normalized)
            return copy.deepcopy(normalized)
    except Exception:
        return {}
    return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
    tmp_path = ''
    try:
        with tempfile.NamedTemporaryFile(
            'w',
            encoding='utf-8',
            dir=path.parent,
            prefix=f'.{path.name}.',
            suffix='.tmp',
            delete=False,
        ) as tmp:
            tmp.write(payload)
            tmp_path = tmp.name
        last_error: PermissionError | None = None
        for attempt in range(6):
            try:
                Path(tmp_path).replace(path)
                last_error = None
                break
            except PermissionError as exc:
                last_error = exc
                if attempt >= 5:
                    break
                time.sleep(0.05 * (attempt + 1))
        if last_error is not None:
            raise last_error
        stat = path.stat()
        _JSON_CACHE[path] = ((int(stat.st_mtime_ns), int(stat.st_size)), copy.deepcopy(data))
    finally:
        if tmp_path:
            try:
                Path(tmp_path).unlink(missing_ok=True)
            except Exception:
                pass


def _iso_to_ms(value: str | None) -> int:
    text = str(value or '').strip()
    if not text:
        return 0
    try:
        parsed = time.strptime(text, '%Y-%m-%dT%H:%M:%SZ')
        return int(calendar.timegm(parsed) * 1000)
    except Exception:
        return 0


def _is_observed_route_key_or_lane(route_key: str, lane: str) -> bool:
    clean_lane = str(lane or '').strip()
    return clean_lane.startswith('observed_') or ':observed_' in str(route_key or '')


def _response_window_binding_matches(route: dict[str, Any]) -> bool:
    bound_session_id = str(route.get('qqma_response_session_id') or '').strip()
    if not bound_session_id or bound_session_id != str(route.get('session_id') or '').strip():
        return False
    bound_group_id = str(route.get('qqma_response_group_id') or '').strip()
    current_group_id = str(route.get('group_id') or '').strip()
    if bound_group_id != current_group_id:
        return False
    if current_group_id:
        return True
    bound_user_id = str(route.get('qqma_response_user_id') or '').strip()
    return bool(bound_user_id) and bound_user_id == str(route.get('user_id') or '').strip()


def _route_last_activity_ms(route: dict[str, Any]) -> int:
    candidates = [
        int(route.get('qqma_last_output_ms') or 0),
        int(route.get('qqma_last_submit_ms') or 0),
        int(route.get('last_seen_timestamp_ms') or 0),
        _iso_to_ms(route.get('created_at')),
        _iso_to_ms(route.get('updated_at')),
    ]
    return max(candidates)


def _final_delivery_by_run(route: dict[str, Any]) -> dict[str, Any]:
    return route.get('qqma_final_delivery_by_run') if isinstance(route.get('qqma_final_delivery_by_run'), dict) else {}


def _pending_final_run_ids(route: dict[str, Any], run_ids: list[str] | None = None) -> list[str]:
    active_ids = [
        str(x).strip()
        for x in (run_ids if run_ids is not None else (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []))
        if str(x).strip()
    ]
    if not active_ids:
        return []
    by_run = _final_delivery_by_run(route)
    if not by_run:
        return active_ids
    pending: list[str] = []
    for rid in active_ids:
        entry = by_run.get(rid)
        if not isinstance(entry, dict):
            pending.append(rid)
            continue
        if not bool(entry.get('required', True)):
            continue
        status = str(entry.get('status') or '').strip()
        if not status or status in FINAL_DELIVERY_PENDING_STATUSES:
            pending.append(rid)
    return pending


def _prune_session_map_for_routes(route_keys: set[str], session_ids: set[str]) -> None:
    if not route_keys and not session_ids:
        return
    data = _read_json(SESSION_MAP_PATH)
    if not data:
        return
    changed = False
    for key, value in list(data.items()):
        session_key = str(value.get('session_key') or '').strip() if isinstance(value, dict) else ''
        if key in route_keys or (session_key and session_key in session_ids):
            data.pop(key, None)
            changed = True
    if changed:
        _write_json(SESSION_MAP_PATH, data)


def _safe_unlink_session_artifact(path: Path, sessions_dir: Path) -> bool:
    try:
        target = path.resolve()
        root = sessions_dir.resolve()
        if root not in target.parents or target == root:
            return False
        if not target.is_file():
            return False
        target.unlink()
        return True
    except Exception:
        return False


def _delete_openclaw_session_artifacts(session_keys: set[str]) -> None:
    # Caller supplies only short-lived session keys. Keep durable group sessions untouched.
    keys = {str(x).strip() for x in (session_keys or set()) if str(x).strip()}
    if not keys:
        return
    sessions_dir = OPENCLAW_AGENT_SESSION_DIR
    store_path = sessions_dir / 'sessions.json'
    data = _read_json(store_path)
    if not data:
        return
    changed = False
    for key in keys:
        value = data.get(key)
        if not isinstance(value, dict):
            continue
        session_uuid = str(value.get('sessionId') or '').strip()
        candidates: set[Path] = set()
        session_file = str(value.get('sessionFile') or '').strip()
        if session_file:
            candidates.add(Path(session_file))
        if session_uuid:
            patterns = [
                f'{session_uuid}.jsonl',
                f'{session_uuid}.jsonl.lock',
                f'{session_uuid}.trajectory.jsonl',
                f'{session_uuid}.trajectory-path.json',
                f'{session_uuid}.checkpoint.*.jsonl',
            ]
            for pattern in patterns:
                for match in glob.glob(str(sessions_dir / pattern)):
                    candidates.add(Path(match))
        for path in candidates:
            _safe_unlink_session_artifact(path, sessions_dir)
        data.pop(key, None)
        changed = True
    if changed:
        _write_json(store_path, data)


def route_key_for(scene: str, group_id: str | None = None, user_id: str | None = None, lane: str = '') -> str:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    clean_lane = str(lane or '').strip().replace(':', '_')
    # Every group has exactly one route/session owner, regardless of task lane.
    if gid:
        return f'group:{gid}'
    suffix = f':{clean_lane}' if clean_lane else ''
    return f'private:{uid or "unknown"}{suffix}'


def session_key_for_route(route_key: str, reset_generation: str = '') -> str:
    """Return an OpenClaw-native session key for a canonical QQA route.

    OpenClaw derives chat type and peer scope from ``:direct:``/``:group:``
    segments.  The previous opaque ``:conv:<hash>`` keys preserved isolation
    inside QQA but made channel plugins (including Active Memory) unable to
    recover the upstream identity.
    """

    kind, separator, remainder = str(route_key or '').strip().partition(':')
    if not separator or kind not in {'private', 'group'}:
        raise ValueError(f'unsupported QQMA route key: {route_key!r}')

    peer_id, lane_separator, lane = remainder.partition(':') if kind == 'private' else (remainder, '', '')

    def component(value: str, fallback: str) -> str:
        raw = str(value or '').strip()
        if not raw:
            return fallback
        cleaned = re.sub(r'[^A-Za-z0-9._-]+', '-', raw).strip('-')
        if not cleaned:
            cleaned = fallback
        if cleaned != raw or len(cleaned) > 80:
            digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()[:10]
            cleaned = f'{cleaned[:68]}-{digest}'.strip('-')
        return cleaned

    chat_type = 'group' if kind == 'group' else 'direct'
    key = f'agent:{get_active_chat_agent_id()}:qqbot:{chat_type}:{component(peer_id, "unknown")}'
    if lane_separator and lane:
        key += f':thread:{component(lane, "lane")}'
    if reset_generation:
        reset_digest = hashlib.sha256(str(reset_generation).encode('utf-8')).hexdigest()[:12]
        key += f':reset:{reset_digest}'
    return key


def _upsert_route_in_data(data: dict[str, Any], *, scene: str, group_id: str | None, user_id: str | None, session_id: str, lane: str = '') -> tuple[str, dict[str, Any]]:
    route_key = route_key_for(scene, group_id, user_id, lane)
    now = now_iso()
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
            'history_delta_cursor': '',
            'gateway_event_cursor': 0,
            'gateway_event_stream_id': '',
            'gateway_connection_generation': 0,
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
        route.setdefault('history_delta_cursor', '')
        route.setdefault('gateway_event_cursor', 0)
        route.setdefault('gateway_event_stream_id', '')
        route.setdefault('gateway_connection_generation', 0)
        route.setdefault('created_at', now)
    data[route_key] = route
    return route_key, route


def upsert_route(*, scene: str, group_id: str | None, user_id: str | None, session_id: str, lane: str = '') -> dict[str, Any]:
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        _route_key, route = _upsert_route_in_data(data, scene=scene, group_id=group_id, user_id=user_id, session_id=session_id, lane=lane)
        _write_json(ROUTES_PATH, data)
        return route


def replace_route_session(*, scene: str, group_id: str | None, user_id: str | None, session_id: str, lane: str = '', reset_reason: str = '') -> dict[str, Any]:
    """Bind a route to a replacement session without retaining old-session work.

    A route's response cursor, pending run IDs, and delivery receipts describe
    one specific Gateway session.  Carrying them across a session rotation can
    make the mirror either observe the old session or reject the new one.
    """
    sid = str(session_id or '').strip()
    if not sid:
        raise ValueError('session_id_required')
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route_key = route_key_for(scene, group_id, user_id, lane)
        previous = data.get(route_key) if isinstance(data.get(route_key), dict) else {}
        previous_session_id = str(previous.get('session_id') or '').strip()
        route_key, route = _upsert_route_in_data(
            data,
            scene=scene,
            group_id=group_id,
            user_id=user_id,
            session_id=sid,
            lane=lane,
        )
        now_ms = int(time.time() * 1000)
        route.update({
            'session_id': sid,
            'previous_session_id': previous_session_id if previous_session_id and previous_session_id != sid else '',
            'reset_reason': str(reset_reason or '').strip(),
            'last_seen_output_id': '',
            'last_seen_output_ids': [],
            'last_seen_timestamp_ms': now_ms,
            'history_delta_cursor': '',
            'gateway_event_cursor': 0,
            'gateway_event_stream_id': '',
            'gateway_connection_generation': 0,
            'qqma_poll_active': False,
            'qqma_poll_state': 'idle',
            'qqma_poll_until_ms': 0,
            'qqma_observe_until_ms': 0,
            'qqma_typing_until_ms': 0,
            'qqma_response_session_id': sid,
            'qqma_response_group_id': str(group_id or '').strip(),
            'qqma_response_user_id': '' if str(group_id or '').strip() else str(user_id or '').strip(),
            'active_run_ids': [],
            'qqma_final_delivery_by_run': {},
            'qqma_interim_delivery_by_run': {},
            'updated_at': now_iso(),
        })
        data[route_key] = route
        _write_json(ROUTES_PATH, data)
        return dict(route)


def route_session_binding_matches(*, scene: str, group_id: str | None, user_id: str | None, session_id: str, lane: str = '') -> bool:
    """Return whether the route's delivery window is bound to this session."""
    sid = str(session_id or '').strip()
    if not sid:
        return False
    route_key = route_key_for(scene, group_id, user_id, lane)
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(route_key) if isinstance(data.get(route_key), dict) else {}
    return str(route.get('session_id') or '').strip() == sid and _response_window_binding_matches(route)


def update_route_cursor(
    route_key: str,
    *,
    output_id: str = '',
    timestamp_ms: int = 0,
    history_delta_cursor: str | None = None,
    gateway_event_cursor: int | None = None,
    gateway_event_stream_id: str | None = None,
    gateway_connection_generation: int | None = None,
    expected_session_id: str = '',
) -> bool:
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(route_key) if isinstance(data.get(route_key), dict) else None
        if not route:
            return False
        expected_sid = str(expected_session_id or '').strip()
        if expected_sid and str(route.get('session_id') or '').strip() != expected_sid:
            return False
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
        if history_delta_cursor is not None:
            route['history_delta_cursor'] = str(history_delta_cursor or '').strip()
        if gateway_event_cursor is not None:
            route['gateway_event_cursor'] = max(0, int(gateway_event_cursor or 0))
        if gateway_event_stream_id is not None:
            route['gateway_event_stream_id'] = str(gateway_event_stream_id or '').strip()
        if gateway_connection_generation is not None:
            route['gateway_connection_generation'] = max(0, int(gateway_connection_generation or 0))
        route['updated_at'] = now_iso()
        data[route_key] = route
        _write_json(ROUTES_PATH, data)
        return True


def complete_route_runs(route_key: str, run_ids: list[str] | tuple[str, ...] | set[str]) -> None:
    key = str(route_key or '').strip()
    done = {str(x).strip() for x in (run_ids or []) if str(x).strip()}
    if not key or not done:
        return
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(key) if isinstance(data.get(key), dict) else None
        if not route:
            return
        active_ids = [str(x).strip() for x in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []) if str(x).strip()]
        remaining = [x for x in active_ids if x not in done]
        if remaining == active_ids:
            return
        route['active_run_ids'] = remaining
        interim_by_run = route.get('qqma_interim_delivery_by_run') if isinstance(route.get('qqma_interim_delivery_by_run'), dict) else {}
        if interim_by_run:
            for rid in done:
                interim_by_run.pop(rid, None)
            route['qqma_interim_delivery_by_run'] = interim_by_run
        final_by_run = _final_delivery_by_run(route)
        if final_by_run:
            now = now_iso()
            now_ms = int(time.time() * 1000)
            for rid in done:
                entry = final_by_run.get(rid) if isinstance(final_by_run.get(rid), dict) else {}
                status = str(entry.get('status') or '').strip()
                if not status or status in FINAL_DELIVERY_PENDING_STATUSES:
                    entry.update({
                        'required': bool(entry.get('required', True)),
                        'status': 'final_delivered',
                        'terminal_at': now,
                        'terminal_at_ms': now_ms,
                    })
                    final_by_run[rid] = entry
            route['qqma_final_delivery_by_run'] = final_by_run
        if not remaining:
            route['qqma_typing_until_ms'] = 0
            route['qqma_poll_state'] = 'idle'
            route['qqma_poll_active'] = False
            route['qqma_poll_until_ms'] = 0
            route['qqma_observe_until_ms'] = 0
        route['updated_at'] = now_iso()
        data[key] = route
        _write_json(ROUTES_PATH, data)


def mark_route_run_interim(route_key: str, run_id: str, output_id: str = '') -> None:
    key = str(route_key or '').strip()
    rid = str(run_id or '').strip()
    if not key or not rid:
        return
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(key) if isinstance(data.get(key), dict) else None
        if not route:
            return
        by_run = _final_delivery_by_run(route)
        entry = by_run.get(rid) if isinstance(by_run.get(rid), dict) else {}
        if str(entry.get('status') or '').strip() not in {'', 'pending', 'interim_delivered'}:
            return
        entry.update({
            'required': bool(entry.get('required', True)),
            'status': 'interim_delivered',
            'last_interim_output_id': str(output_id or '').strip(),
            'updated_at': now_iso(),
            'updated_at_ms': int(time.time() * 1000),
        })
        by_run[rid] = entry
        route['qqma_final_delivery_by_run'] = by_run
        route['updated_at'] = now_iso()
        data[key] = route
        _write_json(ROUTES_PATH, data)


def mark_route_run_terminal(route_key: str, run_ids: list[str] | tuple[str, ...] | set[str], *, status: str, output_id: str = '') -> None:
    key = str(route_key or '').strip()
    done = {str(x).strip() for x in (run_ids or []) if str(x).strip()}
    terminal_status = str(status or '').strip() or 'final_delivered'
    if not key or not done:
        return
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(key) if isinstance(data.get(key), dict) else None
        if not route:
            return
        by_run = _final_delivery_by_run(route)
        now = now_iso()
        now_ms = int(time.time() * 1000)
        for rid in done:
            entry = by_run.get(rid) if isinstance(by_run.get(rid), dict) else {}
            entry.update({
                'required': bool(entry.get('required', True)),
                'status': terminal_status,
                'terminal_output_id': str(output_id or '').strip(),
                'terminal_at': now,
                'terminal_at_ms': now_ms,
            })
            by_run[rid] = entry
        route['qqma_final_delivery_by_run'] = by_run
        route['updated_at'] = now
        data[key] = route
        _write_json(ROUTES_PATH, data)


def claim_route_interim_delivery(route_key: str, run_id: str, output_id: str, *, max_count: int = 2) -> bool:
    key = str(route_key or '').strip()
    rid = str(run_id or '').strip()
    oid = str(output_id or '').strip()
    if not key or not rid or not oid:
        return False
    limit = max(0, int(max_count or 0))
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(key) if isinstance(data.get(key), dict) else None
        if not route:
            return False
        by_run = route.get('qqma_interim_delivery_by_run') if isinstance(route.get('qqma_interim_delivery_by_run'), dict) else {}
        entry = by_run.get(rid) if isinstance(by_run.get(rid), dict) else {}
        output_ids = [str(x).strip() for x in (entry.get('output_ids') if isinstance(entry.get('output_ids'), list) else []) if str(x).strip()]
        if oid in output_ids:
            return True
        if len(output_ids) >= limit:
            return False
        output_ids.append(oid)
        by_run[rid] = {
            'count': len(output_ids),
            'output_ids': output_ids[-limit:] if limit else [],
            'updated_at': now_iso(),
        }
        route['qqma_interim_delivery_by_run'] = by_run
        final_by_run = _final_delivery_by_run(route)
        final_entry = final_by_run.get(rid) if isinstance(final_by_run.get(rid), dict) else {}
        if str(final_entry.get('status') or '').strip() in {'', 'pending', 'interim_delivered'}:
            final_entry.update({
                'required': bool(final_entry.get('required', True)),
                'status': 'interim_delivered',
                'last_interim_output_id': oid,
                'updated_at': now_iso(),
                'updated_at_ms': int(time.time() * 1000),
            })
            final_by_run[rid] = final_entry
            route['qqma_final_delivery_by_run'] = final_by_run
        route['updated_at'] = now_iso()
        data[key] = route
        _write_json(ROUTES_PATH, data)
        return True


def activate_route_polling(*, scene: str, group_id: str | None, user_id: str | None, session_id: str, lane: str = '', run_id: str = '', timeout_ms: int = DEFAULT_PENDING_TIMEOUT_MS, final_delivery_required: bool = True, gateway_event_stream_id: str = '', gateway_connection_generation: int = 0) -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route_key, current = _upsert_route_in_data(data, scene=scene, group_id=group_id, user_id=user_id, session_id=session_id, lane=lane)
        run_ids = current.get('active_run_ids') if isinstance(current.get('active_run_ids'), list) else []
        run_ids = [str(x) for x in run_ids if str(x).strip()]
        rid = str(run_id or '').strip()
        if rid and rid not in run_ids:
            run_ids.append(rid)
        final_by_run = _final_delivery_by_run(current)
        prior_event_stream_id = str(current.get('gateway_event_stream_id') or '').strip()
        next_event_stream_id = str(gateway_event_stream_id or prior_event_stream_id).strip()
        requested_deadline_ms = now_ms + max(1_000, int(timeout_ms or DEFAULT_PENDING_TIMEOUT_MS))
        if rid and bool(final_delivery_required):
            final_by_run[rid] = {
                'required': True,
                'status': 'pending',
                'submitted_at': now_iso(),
                'submitted_at_ms': now_ms,
                'deadline_ms': requested_deadline_ms,
            }
        pending_deadlines = [
            int(entry.get('deadline_ms') or 0)
            for active_rid in run_ids
            for entry in [final_by_run.get(active_rid)]
            if isinstance(entry, dict)
            and str(entry.get('status') or '').strip() in FINAL_DELIVERY_PENDING_STATUSES
            and int(entry.get('deadline_ms') or 0) > now_ms
        ]
        route_deadline_ms = max([requested_deadline_ms, *pending_deadlines])
        current.update({
            'qqma_poll_active': True,
            'qqma_poll_state': 'pending',
            'qqma_poll_until_ms': route_deadline_ms,
            'qqma_observe_until_ms': max(int(current.get('qqma_observe_until_ms') or 0), 0),
            'qqma_last_submit_ms': now_ms,
            'qqma_typing_until_ms': now_ms + 30_000,
            'qqma_response_session_id': str(session_id or '').strip(),
            'qqma_response_group_id': str(group_id or '').strip(),
            'qqma_response_user_id': '' if str(group_id or '').strip() else str(user_id or '').strip(),
            'active_run_ids': run_ids[-20:],
            'qqma_final_delivery_by_run': final_by_run,
            'gateway_event_cursor': 0 if next_event_stream_id and next_event_stream_id != prior_event_stream_id else max(0, int(current.get('gateway_event_cursor') or 0)),
            'gateway_event_stream_id': next_event_stream_id,
            'gateway_connection_generation': max(0, int(gateway_connection_generation or current.get('gateway_connection_generation') or 0)),
            'updated_at': now_iso(),
        })
        data[route_key] = current
        _write_json(ROUTES_PATH, data)
        return dict(current)


def ensure_bound_group_session_observed(*, group_id: str, session_id: str, lane: str = '') -> dict[str, Any]:
    """Persist the exact route/session binding without creating an idle observer.

    The historical function name is retained for callers during the state-schema
    migration.  A live listener exists only after an exact run id is activated.
    """
    gid = str(group_id or '').strip()
    sid = str(session_id or '').strip()
    if not gid or not sid:
        raise ValueError('group_id_and_session_id_required')
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route_key, current = _upsert_route_in_data(
            data,
            scene='group',
            group_id=gid,
            user_id='',
            session_id=sid,
            lane=lane,
        )
        active_run_ids = [
            str(value).strip()
            for value in (current.get('active_run_ids') if isinstance(current.get('active_run_ids'), list) else [])
            if str(value).strip()
        ]
        has_pending_runs = bool(active_run_ids) and str(current.get('qqma_poll_state') or '').strip() == 'pending'
        current.update({
            'qqma_poll_active': bool(has_pending_runs),
            'qqma_poll_state': 'pending' if has_pending_runs else 'idle',
            'qqma_poll_until_ms': int(current.get('qqma_poll_until_ms') or 0) if has_pending_runs else 0,
            'qqma_observe_until_ms': 0,
            'qqma_typing_until_ms': int(current.get('qqma_typing_until_ms') or 0) if has_pending_runs else 0,
            'qqma_response_session_id': sid,
            'qqma_response_group_id': gid,
            'qqma_response_user_id': '',
            'active_run_ids': active_run_ids[-20:],
            'updated_at': now_iso(),
        })
        data[route_key] = current
        _write_json(ROUTES_PATH, data)
        return dict(current)


def route_has_pending_run(*, scene: str, group_id: str | None = None, user_id: str | None = None, lane: str = '') -> bool:
    route_key = route_key_for(scene, group_id, user_id, lane)
    now_ms = int(time.time() * 1000)
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(route_key) if isinstance(data.get(route_key), dict) else None
        if not route:
            return False
        active_run_ids = [str(x).strip() for x in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []) if str(x).strip()]
        if not active_run_ids:
            return False
        if str(route.get('qqma_poll_state') or '').strip() != 'pending':
            return False
        if not bool(route.get('qqma_poll_active', False)):
            return False
        if int(route.get('qqma_poll_until_ms') or 0) <= now_ms:
            return False
        return _response_window_binding_matches(route)


def mark_route_typing_activity(route_key: str, *, typing_ms: int = 8_000) -> None:
    key = str(route_key or '').strip()
    if not key:
        return
    now_ms = int(time.time() * 1000)
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(key) if isinstance(data.get(key), dict) else None
        if not route:
            return
        route['qqma_typing_until_ms'] = max(int(route.get('qqma_typing_until_ms') or 0), now_ms + max(1_000, int(typing_ms or 8_000)))
        route['updated_at'] = now_iso()
        data[key] = route
        _write_json(ROUTES_PATH, data)


def extend_route_observe_window(route_key: str, *, observe_ms: int = DEFAULT_OBSERVE_WINDOW_MS) -> None:
    key = str(route_key or '').strip()
    if not key:
        return
    now_ms = int(time.time() * 1000)
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(key) if isinstance(data.get(key), dict) else None
        if not route:
            return
        active_run_ids = [str(value).strip() for value in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []) if str(value).strip()]
        route.update({
            'qqma_poll_active': bool(active_run_ids),
            'qqma_poll_state': 'pending' if active_run_ids else 'idle',
            'qqma_last_output_ms': now_ms,
            'qqma_poll_until_ms': max(int(route.get('qqma_poll_until_ms') or 0), now_ms + max(1_000, int(observe_ms or DEFAULT_OBSERVE_WINDOW_MS))) if active_run_ids else 0,
            'qqma_observe_until_ms': 0,
            'updated_at': now_iso(),
        })
        data[key] = route
        _write_json(ROUTES_PATH, data)


def _release_worker_session_listeners(session_ids: set[str], not_after_ms: int) -> dict[str, Any]:
    from qq_agent_service.app.config_service import get_persistent_backend_config

    cfg = get_persistent_backend_config()
    worker_url = str(cfg.get('worker_url') or 'http://127.0.0.1:18916').strip().rstrip('/')
    payload = json.dumps({
        'session_keys': sorted(session_ids),
        'not_after_ms': int(not_after_ms),
    }).encode('utf-8')
    request = urllib.request.Request(
        f'{worker_url}/session-events/release',
        data=payload,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.loads(response.read().decode('utf-8'))
    except Exception as exc:
        return {'ok': False, 'error': f'{type(exc).__name__}:{str(exc)[:240]}'}
    return result if isinstance(result, dict) else {'ok': False, 'error': 'invalid_worker_release_response'}


def _expired_observed_cleanup_candidate(raw_key: str, raw: Any, current_ms: int) -> tuple[str, str] | None:
    if not isinstance(raw, dict) or not str(raw.get('session_id') or '').strip():
        return None
    route_key = str(raw.get('route_key') or raw_key or '').strip()
    lane = str(raw.get('lane') or '').strip()
    if not _is_observed_route_key_or_lane(route_key, lane):
        return None
    poll_until = int(raw.get('qqma_poll_until_ms') or 0)
    observe_until = int(raw.get('qqma_observe_until_ms') or 0)
    has_live_run_window = bool(raw.get('active_run_ids')) and poll_until > current_ms
    inactive = (not has_live_run_window) and poll_until <= current_ms and observe_until <= current_ms
    if not inactive or _route_last_activity_ms(raw) + OBSERVED_ROUTE_TTL_MS > current_ms:
        return None
    return route_key, str(raw.get('session_id') or '').strip()


def cleanup_expired_observed_sessions(
    *,
    now_ms: int | None = None,
    release_session_listeners: Callable[[set[str], int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    current_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    candidates: dict[str, tuple[str, str]] = {}
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        for raw_key, raw in list(data.items()):
            candidate = _expired_observed_cleanup_candidate(str(raw_key), raw, current_ms)
            if candidate:
                candidates[str(raw_key)] = candidate
    candidate_session_ids = {session_id for _, session_id in candidates.values() if session_id}
    if not candidate_session_ids:
        return {
            'pruned_routes': 0,
            'pruned_sessions': 0,
            'release_blocked_sessions': 0,
            'listener_release_ok': True,
        }
    release = release_session_listeners or _release_worker_session_listeners
    release_result = release(candidate_session_ids, current_ms)
    confirmed = {
        str(value).strip()
        for field in ('released', 'not_subscribed')
        for value in (release_result.get(field) if isinstance(release_result.get(field), list) else [])
        if str(value).strip()
    } if isinstance(release_result, dict) else set()
    missing_confirmations = candidate_session_ids - confirmed
    if not isinstance(release_result, dict) or release_result.get('ok') is not True or missing_confirmations:
        return {
            'pruned_routes': 0,
            'pruned_sessions': 0,
            'release_blocked_sessions': len(candidate_session_ids),
            'listener_release_ok': False,
            'release_error': str((release_result or {}).get('error') or 'listener_release_unconfirmed')[:300] if isinstance(release_result, dict) else 'listener_release_invalid_response',
        }
    pruned_route_keys: set[str] = set()
    pruned_session_ids: set[str] = set()
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        for raw_key, expected in candidates.items():
            raw = data.get(raw_key)
            candidate = _expired_observed_cleanup_candidate(raw_key, raw, current_ms)
            if candidate != expected:
                continue
            data.pop(raw_key, None)
            pruned_route_keys.add(str(raw_key))
            route_key, session_id = candidate
            pruned_route_keys.add(route_key)
            if session_id:
                pruned_session_ids.add(session_id)
        if pruned_route_keys or pruned_session_ids:
            _write_json(ROUTES_PATH, data)
            _prune_session_map_for_routes(pruned_route_keys, pruned_session_ids)
            _delete_openclaw_session_artifacts(pruned_session_ids)
    return {
        'pruned_routes': len({x for x in pruned_route_keys if x}),
        'pruned_sessions': len(pruned_session_ids),
        'release_blocked_sessions': 0,
        'listener_release_ok': True,
    }


def active_routes() -> list[dict[str, Any]]:
    now_ms = int(time.time() * 1000)
    changed = False
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        out: list[dict[str, Any]] = []
        for raw_key, raw in list(data.items()):
            if not isinstance(raw, dict) or not str(raw.get('session_id') or '').strip():
                continue
            if not session_key_matches_active_agent(str(raw.get('session_id') or '')):
                inactive_state = {
                    'qqma_poll_active': False,
                    'qqma_poll_state': 'idle',
                    'qqma_poll_until_ms': 0,
                    'qqma_observe_until_ms': 0,
                    'active_run_ids': [],
                    'qqma_typing_until_ms': 0,
                    'qqma_response_session_id': '',
                }
                if any(raw.get(field) != value for field, value in inactive_state.items()):
                    raw.update(inactive_state)
                    raw['updated_at'] = now_iso()
                    data[raw_key] = raw
                    changed = True
                continue
            route = dict(raw)
            route_key = str(route.get('route_key') or raw_key or '').strip()
            state = str(route.get('qqma_poll_state') or '').strip()
            active = bool(route.get('qqma_poll_active', False))
            poll_until = int(route.get('qqma_poll_until_ms') or 0)
            active_run_ids = [str(value).strip() for value in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []) if str(value).strip()]
            keep = (
                active
                and state == 'pending'
                and bool(active_run_ids)
                and poll_until > now_ms
                and _response_window_binding_matches(route)
            )
            if keep:
                route['route_key'] = route_key
                out.append(route)
                continue
            idle_state = {
                'qqma_poll_active': False,
                'qqma_poll_state': 'idle',
                'qqma_poll_until_ms': 0,
                'qqma_observe_until_ms': 0,
                'active_run_ids': [],
                'qqma_typing_until_ms': 0,
            }
            if any(raw.get(field) != value for field, value in idle_state.items()):
                raw.update(idle_state)
                raw['updated_at'] = now_iso()
                data[raw_key] = raw
                changed = True
        if changed:
            _write_json(ROUTES_PATH, data)
    return sorted(out, key=lambda r: str(r.get('route_key') or ''))


def expire_pending_routes_without_final(*, now_ms: int | None = None) -> list[dict[str, Any]]:
    current_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    expired: list[dict[str, Any]] = []
    changed = False
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        for raw_key, raw in list(data.items()):
            if not isinstance(raw, dict) or not str(raw.get('session_id') or '').strip():
                continue
            route = dict(raw)
            route_key = str(route.get('route_key') or raw_key or '').strip()
            active_run_ids = [str(x).strip() for x in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []) if str(x).strip()]
            if not active_run_ids:
                continue
            pending_run_ids = _pending_final_run_ids(route, active_run_ids)
            if not pending_run_ids:
                continue
            if str(route.get('qqma_poll_state') or '').strip() != 'pending':
                continue
            if not _response_window_binding_matches(route):
                continue
            route_window_expired = int(route.get('qqma_poll_until_ms') or 0) <= current_ms
            final_by_run = _final_delivery_by_run(raw)
            expired_run_ids: list[str] = []
            live_run_ids: list[str] = []
            for rid in pending_run_ids:
                entry = final_by_run.get(rid) if isinstance(final_by_run.get(rid), dict) else {}
                deadline_ms = int(entry.get('deadline_ms') or 0)
                if route_window_expired or (deadline_ms > 0 and deadline_ms <= current_ms):
                    expired_run_ids.append(rid)
                else:
                    live_run_ids.append(rid)
            if not expired_run_ids:
                continue
            route['route_key'] = route_key
            route['active_run_ids'] = expired_run_ids
            now = now_iso()
            for rid in expired_run_ids:
                entry = final_by_run.get(rid) if isinstance(final_by_run.get(rid), dict) else {}
                entry.update({
                    'required': bool(entry.get('required', True)),
                    'status': 'expired_without_final',
                    'expired_at': now,
                    'expired_at_ms': current_ms,
                })
                final_by_run[rid] = entry
            raw['qqma_final_delivery_by_run'] = final_by_run
            expired_set = set(expired_run_ids)
            remaining_active = [rid for rid in active_run_ids if rid not in expired_set]
            raw['active_run_ids'] = remaining_active
            if remaining_active:
                raw['qqma_poll_active'] = True
                raw['qqma_poll_state'] = 'pending'
            else:
                expired.append(route)
                raw['qqma_poll_active'] = False
                raw['qqma_poll_state'] = 'idle'
                raw['qqma_poll_until_ms'] = 0
                raw['qqma_observe_until_ms'] = 0
                raw['qqma_typing_until_ms'] = 0
            raw['updated_at'] = now_iso()
            data[raw_key] = raw
            changed = True
        if changed:
            _write_json(ROUTES_PATH, data)
    return expired


def all_routes() -> list[dict[str, Any]]:
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
    by_key: dict[str, dict[str, Any]] = {}
    for raw_key, raw in data.items():
        if not isinstance(raw, dict) or not str(raw.get('session_id') or '').strip():
            continue
        lane = str(raw.get('lane') or '').strip()
        canonical_key = route_key_for(str(raw.get('scene') or ''), raw.get('group_id'), raw.get('user_id'), lane)
        route = dict(raw)
        route['route_key'] = canonical_key
        if str(route.get('group_id') or '').strip():
            route['lane'] = lane if lane.startswith('observed_') else ''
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



def claim_route_delivery_signature(route_key: str, signature: str, *, ttl_ms: int = 3_600_000) -> bool:
    key = str(route_key or '').strip()
    sig = str(signature or '').strip()
    if not key or not sig:
        return True
    now_ms = int(time.time() * 1000)
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(key) if isinstance(data.get(key), dict) else None
        if not route:
            return True
        last_sig = str(route.get('qqma_last_delivery_signature') or '').strip()
        last_ms = int(route.get('qqma_last_delivery_signature_ms') or 0)
        if last_sig == sig and now_ms - last_ms <= max(1_000, int(ttl_ms or 3_600_000)):
            return False
        route['qqma_last_delivery_signature'] = sig
        route['qqma_last_delivery_signature_ms'] = now_ms
        route['updated_at'] = now_iso()
        data[key] = route
        _write_json(ROUTES_PATH, data)
        return True


def release_route_delivery_signature(route_key: str, signature: str) -> None:
    key = str(route_key or '').strip()
    sig = str(signature or '').strip()
    if not key or not sig:
        return
    with route_lifecycle_lock():
        data = _read_json(ROUTES_PATH)
        route = data.get(key) if isinstance(data.get(key), dict) else None
        if not route or str(route.get('qqma_last_delivery_signature') or '').strip() != sig:
            return
        route['qqma_last_delivery_signature'] = ''
        route['qqma_last_delivery_signature_ms'] = 0
        route['updated_at'] = now_iso()
        data[key] = route
        _write_json(ROUTES_PATH, data)

def record_turn(*, run_id: str, session_id: str, scene: str, group_id: str | None, user_id: str | None, inbound_message_id: str | None = '', trace_id: str = '', ingress_started_at: float = 0.0, task_type: str = '', lane: str = '', delivery_effect: dict[str, Any] | None = None, prompt_context: dict[str, Any] | None = None, reply_delivery: dict[str, Any] | None = None) -> None:
    rid = str(run_id or '').strip()
    if not rid:
        return
    now_ms = int(time.time() * 1000)
    with _LOCK:
        data = _read_json(TURNS_PATH)
        data[rid] = {
            'run_id': rid,
            'session_id': str(session_id or '').strip(),
            'scene': 'group' if str(group_id or '').strip() else 'private',
            'group_id': str(group_id or '').strip(),
            'speaker_user_id': str(user_id or '').strip(),
            'inbound_message_id': str(inbound_message_id or '').strip(),
            'trace_id': str(trace_id or '').strip()[:120],
            'ingress_started_at': float(ingress_started_at or 0.0),
            'task_type': str(task_type or '').strip(),
            'lane': str(lane or '').strip().replace(':', '_'),
            'delivery_effect': delivery_effect if isinstance(delivery_effect, dict) else None,
            'prompt_context': prompt_context if isinstance(prompt_context, dict) else {},
            'reply_delivery': reply_delivery if isinstance(reply_delivery, dict) else {},
            'submitted_at': now_iso(),
            'submitted_at_ms': now_ms,
        }
        # Mirror attribution only needs recent correlations. Keeping 400 rows
        # bounds synchronous submit persistence without changing active runs.
        if len(data) > 500:
            items = sorted(data.items(), key=lambda kv: str((kv[1] or {}).get('submitted_at') or ''))[-400:]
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
