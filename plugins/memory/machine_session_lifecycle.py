"""Bounded lifecycle owner for QQMA L2/L3 machine-only sessions.

Chat and operator sessions intentionally do not pass through this module.  Each
extractor prompt family owns one daily key.  The current incarnation is also
retired when its token, message-history, or completed-event budget is reached.
All deletion goes through OpenClaw's conditional session API; no transcript or
session file is touched directly.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

from qq_agent_service.app.config_service import active_agent_session_key, get_active_chat_agent_id
from qq_agent_service.app import alyx_session_cli as session_cli


MACHINE_SESSION_TIMEZONE = ZoneInfo('Asia/Shanghai')
MACHINE_SESSION_MAX_TOTAL_TOKENS = 48_000
MACHINE_SESSION_MAX_HISTORY_MESSAGES = 48
MACHINE_SESSION_MAX_COMPLETED_EVENTS = 32

STATE_PATH = Path(__file__).resolve().parents[2] / 'qq_agent_service' / 'state' / 'qqma_memory_machine_sessions.json'
LOCK_PATH = Path(__file__).resolve().parents[2] / 'qq_agent_service' / 'state' / 'qqma_memory_machine_sessions.lock'
STATE_SCHEMA_VERSION = 1
ARCHIVE_LIMIT_ERROR = 'Archive exceeds 268435456 bytes during encoding'


@dataclass(frozen=True)
class MachineSessionLane:
    name: str
    suffix: str
    legacy_suffixes: tuple[str, ...] = ()


LANES: dict[str, MachineSessionLane] = {
    'l2_summarizer': MachineSessionLane(
        'l2_summarizer',
        'qqma-memory-v2-l2-summarizer',
        ('qqma-memory-v2-l2-summarizer-gpt-5-4-mini',),
    ),
    'l2_quality_review': MachineSessionLane(
        'l2_quality_review',
        'qqma-memory-v2-l2-quality-review',
        ('qqma-memory-v2-l2-quality-review-gpt-5-4-mini',),
    ),
    'l3_user_profile': MachineSessionLane(
        'l3_user_profile',
        'qqma-memory-v2-l3-user-profile',
        ('qqma-memory-v2-l3-user-profile-gpt-5-6-luna',),
    ),
    'l3_user_profile_batch': MachineSessionLane(
        'l3_user_profile_batch',
        'qqma-memory-v2-l3-user-profile-batch',
    ),
    'l3_group_profile': MachineSessionLane(
        'l3_group_profile',
        'qqma-memory-v2-l3-group-profile',
    ),
    'l3_graph': MachineSessionLane(
        'l3_graph',
        'qqma-memory-v2-l3-graph',
        ('qqma-memory-v2-l3-graph-extractor-gpt-5-6-luna',),
    ),
}

_THREAD_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(MACHINE_SESSION_TIMEZONE).isoformat()


def _date_stamp(now: datetime | None = None) -> str:
    value = now or datetime.now(MACHINE_SESSION_TIMEZONE)
    if value.tzinfo is None:
        value = value.replace(tzinfo=MACHINE_SESSION_TIMEZONE)
    return value.astimezone(MACHINE_SESSION_TIMEZONE).strftime('%Y%m%d')


def _lane(name: str) -> MachineSessionLane:
    try:
        return LANES[str(name or '').strip()]
    except KeyError as exc:
        raise ValueError(f'unknown_machine_session_lane:{name}') from exc


def session_key_for_lane(name: str, *, now: datetime | None = None) -> str:
    lane = _lane(name)
    return active_agent_session_key(f'{lane.suffix}-d{_date_stamp(now)}')


def _daily_prefix(lane: MachineSessionLane) -> str:
    return active_agent_session_key(f'{lane.suffix}-d')


def _legacy_keys(lane: MachineSessionLane) -> set[str]:
    return {active_agent_session_key(suffix) for suffix in lane.legacy_suffixes}


def owned_lane_for_key(session_key: str) -> str:
    """Return the exact owned lane, or an empty string for every foreign key."""
    key = str(session_key or '').strip()
    for lane in LANES.values():
        if key in _legacy_keys(lane):
            return lane.name
        prefix = _daily_prefix(lane)
        if key.startswith(prefix) and re.fullmatch(r'\d{8}', key[len(prefix):] or ''):
            return lane.name
    return ''


@contextlib.contextmanager
def _lock() -> Iterator[None]:
    """Serialize state and destructive RPC decisions across production workers."""
    with _THREAD_LOCK:
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOCK_PATH.open('a+', encoding='utf-8') as handle:
            try:
                import fcntl  # WSL/Linux production owner.
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            except ImportError:  # Windows unit tests retain process-local safety.
                fcntl = None  # type: ignore[assignment]
            try:
                yield
            finally:
                if 'fcntl' in locals() and fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _empty_state() -> dict[str, Any]:
    return {'schema_version': STATE_SCHEMA_VERSION, 'lanes': {}, 'cleanup': []}


def _read_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return _empty_state()
    try:
        value = json.loads(STATE_PATH.read_text(encoding='utf-8'))
    except Exception as exc:
        raise RuntimeError(f'machine_session_state_unreadable:{exc.__class__.__name__}') from exc
    if not isinstance(value, dict) or value.get('schema_version') != STATE_SCHEMA_VERSION:
        raise RuntimeError('machine_session_state_invalid')
    if not isinstance(value.get('lanes'), dict) or not isinstance(value.get('cleanup'), list):
        raise RuntimeError('machine_session_state_invalid_shape')
    return value


def _write_state(value: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(value)
    payload['schema_version'] = STATE_SCHEMA_VERSION
    payload['updated_at'] = _now_iso()
    temporary = STATE_PATH.with_suffix('.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(temporary, STATE_PATH)


def _metric(snapshot: dict[str, Any], name: str) -> int:
    value = snapshot.get(name)
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _over_gateway_limit(snapshot: dict[str, Any]) -> str:
    if _metric(snapshot, 'totalTokens') >= MACHINE_SESSION_MAX_TOTAL_TOKENS:
        return 'total_tokens'
    if _metric(snapshot, 'messageCount') >= MACHINE_SESSION_MAX_HISTORY_MESSAGES:
        return 'history_messages'
    return ''


def _append_cleanup(state: dict[str, Any], *, key: str, lane: str, reason: str, outcome: str, detail: str = '') -> None:
    rows = state.setdefault('cleanup', [])
    rows.append({
        'at': _now_iso(),
        'key': key,
        'lane': lane,
        'reason': reason,
        'outcome': outcome,
        'detail': str(detail or '')[:240],
    })
    del rows[:-100]


def _same_delete_identity(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return all(left.get(field) == right.get(field) for field in (
        'key', 'agentId', 'sessionId', 'lifecycleRevision', 'updatedAt',
    ))


def _is_archive_limit_rejection(error: Exception) -> bool:
    detail = ' '.join(str(error or '').split())
    return detail in {
        f'gateway_sessions_delete_failed:{ARCHIVE_LIMIT_ERROR}',
        f'gateway_sessions_delete_failed:Error: {ARCHIVE_LIMIT_ERROR}',
    }


def _delete_without_transcript_archive(
    state: dict[str, Any],
    original: dict[str, Any],
    fresh: dict[str, Any],
    *,
    lane: str,
    reason: str,
) -> None:
    key = str(original.get('key') or '')
    detail = ARCHIVE_LIMIT_ERROR
    if (
        not fresh.get('exists')
        or owned_lane_for_key(str(fresh.get('key') or '')) != lane
        or not _same_delete_identity(original, fresh)
    ):
        _append_cleanup(
            state, key=key, lane=lane, reason=reason,
            outcome='archive_limit_fallback_identity_changed', detail=detail,
        )
        _write_state(state)
        raise RuntimeError(f'machine_session_archive_limit_identity_changed:{key}')
    if fresh.get('hasActiveRun'):
        _append_cleanup(
            state, key=key, lane=lane, reason=reason,
            outcome='archive_limit_fallback_blocked_active_run', detail=detail,
        )
        _write_state(state)
        raise RuntimeError(f'machine_session_archive_limit_active_run:{key}')
    _append_cleanup(
        state, key=key, lane=lane, reason=reason,
        outcome='archive_limit_fallback_attempted', detail=detail,
    )
    try:
        session_cli.delete_session(
            key,
            agent_id=str(fresh.get('agentId') or ''),
            expected_session_id=str(fresh.get('sessionId') or ''),
            expected_lifecycle_revision=str(fresh.get('lifecycleRevision') or ''),
            expected_session_updated_at=int(fresh.get('updatedAt')),
            delete_transcript=False,
        )
    except Exception as exc:
        try:
            observed = session_cli.describe_session_identity(
                key, agent_id=str(fresh.get('agentId') or get_active_chat_agent_id()),
            )
        except Exception as read_exc:
            _append_cleanup(
                state, key=key, lane=lane, reason=reason,
                outcome='archive_limit_fallback_reconciliation_unavailable',
                detail=f'{detail};{exc.__class__.__name__}/{read_exc.__class__.__name__}',
            )
            _write_state(state)
            raise RuntimeError(f'machine_session_archive_limit_delete_unresolved:{key}') from exc
        if observed.get('exists'):
            _append_cleanup(
                state, key=key, lane=lane, reason=reason,
                outcome='archive_limit_fallback_failed',
                detail=f'{detail};{exc.__class__.__name__}',
            )
            _write_state(state)
            raise RuntimeError(f'machine_session_archive_limit_delete_unresolved:{key}') from exc
        _append_cleanup(
            state, key=key, lane=lane, reason=reason,
            outcome='deleted_without_transcript_archive_reconciled', detail=detail,
        )
        return
    observed = session_cli.describe_session_identity(
        key, agent_id=str(fresh.get('agentId') or get_active_chat_agent_id()),
    )
    if observed.get('exists'):
        _append_cleanup(
            state, key=key, lane=lane, reason=reason,
            outcome='archive_limit_fallback_delete_not_absent', detail=detail,
        )
        _write_state(state)
        raise RuntimeError(f'machine_session_archive_limit_delete_not_absent:{key}')
    _append_cleanup(
        state, key=key, lane=lane, reason=reason,
        outcome='deleted_without_transcript_archive', detail=detail,
    )


def _delete_snapshot(state: dict[str, Any], snapshot: dict[str, Any], *, lane: str, reason: str) -> None:
    key = str(snapshot.get('key') or '')
    if not snapshot.get('exists'):
        return
    if owned_lane_for_key(key) != lane:
        raise RuntimeError(f'machine_session_delete_not_owned:{key}')
    if snapshot.get('hasActiveRun'):
        _append_cleanup(state, key=key, lane=lane, reason=reason, outcome='blocked_active_run')
        _write_state(state)
        raise RuntimeError(f'machine_session_cleanup_blocked_active_run:{key}')
    try:
        session_cli.delete_session(
            key,
            agent_id=str(snapshot.get('agentId') or get_active_chat_agent_id()),
            expected_session_id=str(snapshot.get('sessionId') or ''),
            expected_lifecycle_revision=str(snapshot.get('lifecycleRevision') or ''),
            expected_session_updated_at=int(snapshot.get('updatedAt')),
            delete_transcript=True,
        )
    except Exception as exc:
        # A lost delete acknowledgement is reconciled once by identity read.
        # Never retry a mutation whose outcome is unknown.
        try:
            observed = session_cli.describe_session_identity(
                key,
                agent_id=str(snapshot.get('agentId') or get_active_chat_agent_id()),
            )
        except Exception as read_exc:
            _append_cleanup(
                state,
                key=key,
                lane=lane,
                reason=reason,
                outcome='reconciliation_unavailable',
                detail=f'{exc.__class__.__name__}/{read_exc.__class__.__name__}',
            )
            _write_state(state)
            raise RuntimeError(f'machine_session_delete_unresolved:{key}') from exc
        if observed.get('exists') and _is_archive_limit_rejection(exc):
            _delete_without_transcript_archive(
                state, snapshot, observed, lane=lane, reason=reason,
            )
            return
        if observed.get('exists'):
            _append_cleanup(
                state,
                key=key,
                lane=lane,
                reason=reason,
                outcome='delete_failed_or_conflicted',
                detail=exc.__class__.__name__,
            )
            _write_state(state)
            raise RuntimeError(f'machine_session_delete_unresolved:{key}') from exc
        _append_cleanup(state, key=key, lane=lane, reason=reason, outcome='deleted_reconciled')
        return
    observed = session_cli.describe_session_identity(
        key,
        agent_id=str(snapshot.get('agentId') or get_active_chat_agent_id()),
    )
    if observed.get('exists'):
        _append_cleanup(state, key=key, lane=lane, reason=reason, outcome='delete_not_absent')
        _write_state(state)
        raise RuntimeError(f'machine_session_delete_not_absent:{key}')
    _append_cleanup(state, key=key, lane=lane, reason=reason, outcome='deleted')


def _sweep_obsolete(state: dict[str, Any], *, current_keys: set[str]) -> None:
    agent_id = get_active_chat_agent_id()
    for identity in session_cli.list_session_identities(agent_id=agent_id, limit=5000):
        key = str(identity.get('key') or '')
        lane = owned_lane_for_key(key)
        if not lane or key in current_keys:
            continue
        snapshot = session_cli.describe_session_identity(key, agent_id=agent_id)
        _delete_snapshot(state, snapshot, lane=lane, reason='daily_or_legacy_rotation')


def prepare_machine_session(lane_name: str, model_id: str) -> str:
    """Return one bounded daily key after cleanup, limits, and model pinning."""
    lane = _lane(lane_name)
    key = session_key_for_lane(lane.name)
    agent_id = get_active_chat_agent_id()
    current_keys = {session_key_for_lane(name) for name in LANES}
    with _lock():
        state = _read_state()
        if state.get('last_sweep_date') != _date_stamp():
            _sweep_obsolete(state, current_keys=current_keys)
            state['last_sweep_date'] = _date_stamp()
            _write_state(state)
        snapshot = session_cli.describe_session_identity(key, agent_id=agent_id)
        lane_state = state.setdefault('lanes', {}).setdefault(lane.name, {})
        event_limit = (
            snapshot.get('exists')
            and lane_state.get('session_id') == snapshot.get('sessionId')
            and int(lane_state.get('completed_events') or 0) >= MACHINE_SESSION_MAX_COMPLETED_EVENTS
        )
        limit_reason = 'completed_events' if event_limit else _over_gateway_limit(snapshot)
        if snapshot.get('exists') and limit_reason:
            _delete_snapshot(state, snapshot, lane=lane.name, reason=f'hard_limit:{limit_reason}')
            snapshot = {'exists': False, 'key': key, 'agentId': agent_id}
            lane_state = {}
            state['lanes'][lane.name] = lane_state
        pinned_same_incarnation = (
            snapshot.get('exists')
            and lane_state.get('session_id') == snapshot.get('sessionId')
            and lane_state.get('pinned_model') == model_id
        )
        if not pinned_same_incarnation:
            session_cli.pin_session_model(
                key,
                model_id,
                agent_id=agent_id,
            )
            snapshot = session_cli.describe_session_identity(key, agent_id=agent_id)
            if not snapshot.get('exists'):
                raise RuntimeError(f'machine_session_pin_did_not_create:{key}')
            state['lanes'][lane.name] = {
                'key': key,
                'session_id': snapshot.get('sessionId'),
                'completed_events': 0,
                'pinned_model': model_id,
                'prepared_at': _now_iso(),
                'last_error': '',
            }
        _write_state(state)
    return key


def complete_machine_session_event(lane_name: str, session_key: str) -> dict[str, Any]:
    """Count one completed extractor turn and immediately retire hard-limit hits."""
    lane = _lane(lane_name)
    key = str(session_key or '').strip()
    if key != session_key_for_lane(lane.name) or owned_lane_for_key(key) != lane.name:
        raise RuntimeError(f'machine_session_completion_key_mismatch:{key}')
    agent_id = get_active_chat_agent_id()
    with _lock():
        state = _read_state()
        snapshot = session_cli.describe_session_identity(key, agent_id=agent_id)
        if not snapshot.get('exists'):
            raise RuntimeError(f'machine_session_completion_missing:{key}')
        lane_state = state.setdefault('lanes', {}).setdefault(lane.name, {})
        if lane_state.get('session_id') != snapshot.get('sessionId'):
            raise RuntimeError(f'machine_session_completion_incarnation_mismatch:{key}')
        lane_state['completed_events'] = int(lane_state.get('completed_events') or 0) + 1
        lane_state['last_completed_at'] = _now_iso()
        lane_state['last_total_tokens'] = _metric(snapshot, 'totalTokens')
        lane_state['last_message_count'] = _metric(snapshot, 'messageCount')
        limit_reason = ''
        if lane_state['completed_events'] >= MACHINE_SESSION_MAX_COMPLETED_EVENTS:
            limit_reason = 'completed_events'
        else:
            limit_reason = _over_gateway_limit(snapshot)
        if limit_reason and not snapshot.get('hasActiveRun'):
            _delete_snapshot(state, snapshot, lane=lane.name, reason=f'hard_limit_after_event:{limit_reason}')
            lane_state['retired_at'] = _now_iso()
            lane_state['retired_reason'] = limit_reason
        elif limit_reason:
            lane_state['last_error'] = f'hard_limit_waiting_for_active_run:{limit_reason}'
        _write_state(state)
        return {
            'key': key,
            'lane': lane.name,
            'completed_events': lane_state['completed_events'],
            'total_tokens': lane_state['last_total_tokens'],
            'message_count': lane_state['last_message_count'],
            'retired': bool(limit_reason and not snapshot.get('hasActiveRun')),
            'limit_reason': limit_reason,
        }


def machine_session_status() -> dict[str, Any]:
    """Expose durable counters without mutating or creating Gateway sessions."""
    with _lock():
        return json.loads(json.dumps(_read_state(), ensure_ascii=False))
