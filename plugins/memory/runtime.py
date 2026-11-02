from __future__ import annotations

import copy
import json
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable

from alyx_interaction_runtime.app.audit_logger import audit, safe_group_id, safe_user_id
from alyx_interaction_runtime.app.message_ids import normalize_decimal_identifier, prompt_message_id
from alyx_interaction_runtime.app.config_service import get_state_root


SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_PATH = get_state_root() / 'plugins' / 'memory' / 'maintenance.json'
LEGACY_STATE_PATH = get_state_root() / 'qqma_proactive_scheduler.json'

POLL_SECONDS = 15
BUILD_THRESHOLD = 0.78
BUILD_DRAIN_STEP_SECONDS = 60
BUILD_WAKE_WINDOW_SECONDS = 300
BUILD_COOLDOWN_MIN_SECONDS = 900
BUILD_COOLDOWN_MAX_SECONDS = 1800
BUILD_BACKOFF_SECONDS = 1800
BUILD_MAX_PER_WAKE = 3
BUILD_HISTORY_LIMIT = 100
RECENT_CANDIDATE_LIMIT = 24
RECENT_MIN_USER_MESSAGES = 1
INGRESS_TRIGGER_MESSAGES = 5
INGRESS_DEDUPE_HISTORY_LIMIT = 256
SOURCE_POLICIES = {
    'private_direct_reply': {
        'threshold': BUILD_THRESHOLD,
        'requires_reply': True,
        'requires_group': False,
        'max_candidates': 1,
        'build_user_scope': 'subject',
        'private_group_fallback': True,
        'include_group_recent': False,
    },
    'l1_private_recent_candidate': {
        'threshold': BUILD_THRESHOLD,
        'requires_reply': False,
        'requires_group': False,
        'max_candidates': 1,
        'build_user_scope': 'subject',
        'private_group_fallback': True,
        'include_group_recent': False,
        'include_user_recent': True,
    },
}

_LOCK = threading.RLock()
_MAINTENANCE_LOCK = threading.Lock()
_STOP = threading.Event()
_WAKE = threading.Event()
_THREAD: threading.Thread | None = None
_SERVICE_PROVIDER: Callable[[], Any] | None = None
_IDENTITY_PROVIDER: Callable[[], set[str]] | None = None
_POLL_SECONDS = POLL_SECONDS
_MISSING = object()


def configure(
    *,
    service_provider: Callable[[], Any],
    identity_provider: Callable[[], set[str]],
    poll_seconds: float = POLL_SECONDS,
) -> None:
    global _SERVICE_PROVIDER, _IDENTITY_PROVIDER, _POLL_SECONDS
    _SERVICE_PROVIDER = service_provider
    _IDENTITY_PROVIDER = identity_provider
    _POLL_SECONDS = max(1.0, float(poll_seconds or POLL_SECONDS))


def _service() -> Any:
    if _SERVICE_PROVIDER is None:
        raise RuntimeError('memory_plugin_service_unavailable')
    service = _SERVICE_PROVIDER()
    if service is None:
        raise RuntimeError('memory_plugin_service_unavailable')
    return service


def _self_user_ids() -> set[str]:
    if _IDENTITY_PROVIDER is None:
        return set()
    try:
        return {
            normalized
            for value in _IDENTITY_PROVIDER()
            if (normalized := normalize_decimal_identifier(value))
        }
    except Exception as exc:
        audit('memory_self_identity_unavailable', error_type=exc.__class__.__name__)
        return set()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return value if isinstance(value, dict) else {}


def _private_state_only(data: dict[str, Any]) -> dict[str, Any]:
    """Drop retired group-trigger queue state while preserving maintenance ledgers."""
    build = data.get('memory_build') if isinstance(data.get('memory_build'), dict) else None
    if build is None:
        return data
    queue = build.get('queue') if isinstance(build.get('queue'), dict) else {}
    build['queue'] = {
        str(key): item
        for key, item in queue.items()
        if isinstance(item, dict)
        and not str(item.get('group_id') or '').strip()
        and str(item.get('subtype') or item.get('source') or '') in SOURCE_POLICIES
    }
    cooldowns = build.get('cooldowns') if isinstance(build.get('cooldowns'), dict) else {}
    build['cooldowns'] = {
        str(key): value
        for key, value in cooldowns.items()
        if str(key).startswith(':')
    }
    counters = build.get('ingress_counters') if isinstance(build.get('ingress_counters'), dict) else {}
    build['ingress_counters'] = {
        str(key): value
        for key, value in counters.items()
        if str(key).startswith('private:')
    }
    return data


def _read_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        return _private_state_only(_read_json(STATE_PATH))
    legacy = _read_json(LEGACY_STATE_PATH)
    state: dict[str, Any] = {}
    for key in ('memory_build', 'memory_reliability'):
        if isinstance(legacy.get(key), dict):
            state[key] = copy.deepcopy(legacy[key])
    return _private_state_only(state)


def _write_state(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
        encoding='utf-8',
    )
    temporary.replace(STATE_PATH)


def _merge_state(base: Any, worked: Any, live: Any) -> Any:
    if worked == base:
        return copy.deepcopy(live)
    if live == base:
        return copy.deepcopy(worked)
    if isinstance(base, dict) and isinstance(worked, dict) and isinstance(live, dict):
        merged: dict[str, Any] = {}
        for key in set(base) | set(worked) | set(live):
            before = base.get(key, _MISSING)
            after = worked.get(key, _MISSING)
            current = live.get(key, _MISSING)
            if after is _MISSING:
                if current is not _MISSING and current != before:
                    merged[key] = copy.deepcopy(current)
                continue
            if current is _MISSING:
                if before is _MISSING:
                    merged[key] = copy.deepcopy(after)
                continue
            if before is _MISSING:
                merged[key] = copy.deepcopy(current)
                continue
            merged[key] = _merge_state(before, after, current)
        return merged
    return copy.deepcopy(live)


def _safe_id(value: str | int | None) -> str:
    return ''.join(
        character
        for character in str(value or '').strip()
        if character.isalnum() or character in {'_', '-'}
    )[:64]


def _build_state(data: dict[str, Any]) -> dict[str, Any]:
    state = data.setdefault('memory_build', {})
    if not isinstance(state, dict):
        state = {}
        data['memory_build'] = state
    for key in ('queue', 'cooldowns', 'ingress_counters'):
        if not isinstance(state.get(key), dict):
            state[key] = {}
    return state


def normalize_evidence(raw: Any) -> list[dict[str, Any]]:
    items = raw if isinstance(raw, list) else [raw]
    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        user_id = normalize_decimal_identifier(
            item.get('subject_user_id') or item.get('candidate_user_id') or item.get('user_id')
        )
        group_id = normalize_decimal_identifier(item.get('group_id'))
        raw_ids = item.get('evidence_message_ids') or item.get('message_ids') or item.get('evidence_ids') or []
        if isinstance(raw_ids, (str, int)):
            raw_ids = [raw_ids]
        message_ids: list[str] = []
        for raw_id in raw_ids if isinstance(raw_ids, list) else []:
            message_id = prompt_message_id(raw_id)
            if message_id and message_id not in message_ids:
                message_ids.append(message_id)
            if len(message_ids) >= 8:
                break
        try:
            confidence = float(item.get('confidence', 0.0) or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        if user_id and message_ids:
            normalized.append({
                'subject_user_id': user_id,
                'group_id': group_id,
                'evidence_message_ids': message_ids,
                'confidence': max(0.0, min(1.0, confidence)),
                'reason': str(item.get('reason') or '').strip()[:180],
            })
    return normalized


def _private_recent_candidate(*, user_id: str, message_id: str, text: str) -> list[dict[str, Any]]:
    normalized_user_id = normalize_decimal_identifier(user_id)
    current_message_id = prompt_message_id(message_id)
    current_text = str(text or '').strip()
    if (
        not normalized_user_id
        or normalized_user_id in _self_user_ids()
        or not current_message_id
        or not current_text
    ):
        return []
    try:
        context = _service().get_user_recent_context(
            user_id=normalized_user_id,
            limit=RECENT_CANDIDATE_LIMIT,
        )
    except Exception as exc:
        audit('memory_recent_context_unavailable', scope='private', error_type=exc.__class__.__name__)
        return []
    rows = [row for row in context.get('entries', []) if isinstance(row, dict)] if isinstance(context, dict) else []
    if not any(str(row.get('message_id') or '') == current_message_id for row in rows):
        rows.append({
            'role': 'user',
            'user_id': normalized_user_id,
            'message_id': current_message_id,
            'text': current_text,
        })
    evidence_ids: list[str] = []
    for row in rows:
        row_message_id = prompt_message_id(row.get('message_id'))
        if (
            str(row.get('role') or '').strip().lower() == 'user'
            and normalize_decimal_identifier(row.get('user_id')) == normalized_user_id
            and row_message_id
            and str(row.get('text') or '').strip()
            and row_message_id not in evidence_ids
        ):
            evidence_ids.append(row_message_id)
    evidence_ids = evidence_ids[-INGRESS_TRIGGER_MESSAGES:]
    if len(evidence_ids) < RECENT_MIN_USER_MESSAGES:
        return []
    confidence = min(0.95, 0.78 + 0.02 * (len(evidence_ids) - RECENT_MIN_USER_MESSAGES))
    return [{
        'subject_user_id': normalized_user_id,
        'group_id': '',
        'evidence_message_ids': evidence_ids,
        'confidence': round(confidence, 2),
        'reason': 'private L1 recent context is ready for L2 candidate extraction',
        'subtype': 'l1_private_recent_candidate',
    }]


def evaluate_build_trigger(signal: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
    source_kind = str(signal.get('source_kind') or '').strip()
    subtype = str(signal.get('subtype') or signal.get('source') or '').strip()
    route_scene = str(signal.get('route_scene') or '').strip()
    group_id = normalize_decimal_identifier(signal.get('group_id'))
    if route_scene == 'group' and subtype in {'ingress_recent', 'active_mention_reply', 'l1_recent_candidate'}:
        return {'enqueued': 0, 'skipped': True, 'reason': 'group_legacy_activation_retired'}
    if source_kind == 'model_final':
        candidates = normalize_evidence(signal.get('evidence')) if subtype in SOURCE_POLICIES else []
    elif source_kind == 'recent_observation' and subtype == 'ingress_recent' and route_scene == 'private':
        candidates = _private_recent_candidate(
            user_id=str(signal.get('user_id') or ''),
            message_id=str(signal.get('message_id') or ''),
            text=str(signal.get('text') or ''),
        )
        subtype = 'l1_private_recent_candidate'
    else:
        return {'enqueued': 0, 'skipped': True, 'reason': 'invalid_source_kind'}
    policy = SOURCE_POLICIES.get(subtype)
    if policy is None:
        return {'enqueued': 0, 'skipped': True, 'reason': 'invalid_subtype'}
    reply_text = str(signal.get('reply_text') or '').strip()
    if policy.get('requires_reply') and (not reply_text or reply_text in {'NO_REPLY', '__NO_REPLY__'}):
        return {'enqueued': 0, 'skipped': True, 'reason': 'empty_or_no_reply'}
    self_ids = _self_user_ids()
    if not self_ids:
        return {'enqueued': 0, 'skipped': True, 'reason': 'self_identity_unavailable'}
    accepted = [
        candidate
        for candidate in candidates
        if str(candidate.get('subject_user_id') or '') not in self_ids
        and float(candidate.get('confidence') or 0.0) >= float(policy.get('threshold') or BUILD_THRESHOLD)
        and (not policy.get('requires_group') or str(candidate.get('group_id') or ''))
    ][:int(policy.get('max_candidates') or 1)]
    if not accepted:
        return {'enqueued': 0, 'skipped': True, 'reason': 'no_accepted_evidence', 'rejected': len(candidates)}
    timestamp = time.time() if now is None else float(now)
    with _LOCK:
        data = _read_state()
        state = _build_state(data)
        queue = state['queue']
        for candidate in accepted:
            key = f"{_safe_id(candidate.get('group_id'))}:{_safe_id(candidate.get('subject_user_id'))}"
            existing = queue.get(key) if isinstance(queue.get(key), dict) else {}
            evidence_ids = list(existing.get('evidence_message_ids') or [])
            for evidence_id in candidate.get('evidence_message_ids') or []:
                if evidence_id not in evidence_ids:
                    evidence_ids.append(evidence_id)
            queue[key] = {
                'subject_user_id': str(candidate.get('subject_user_id') or ''),
                'group_id': str(candidate.get('group_id') or ''),
                'evidence_message_ids': evidence_ids[:12],
                'confidence': max(float(existing.get('confidence') or 0.0), float(candidate.get('confidence') or 0.0)),
                'reason': str(candidate.get('reason') or existing.get('reason') or '')[:180],
                'source_kind': source_kind,
                'subtype': subtype,
                'source': subtype,
                'source_scope': str(signal.get('source_scope') or existing.get('source_scope') or '')[:64],
                'route_scene': route_scene,
                'task_type': str(signal.get('task_type') or existing.get('task_type') or '')[:64],
                'first_enqueued_at': float(existing.get('first_enqueued_at') or timestamp),
                'last_enqueued_at': timestamp,
                'attempts': int(existing.get('attempts') or 0),
            }
        if float(state.get('wake_until_at') or 0.0) <= timestamp or int(state.get('wake_processed_count') or 0) >= BUILD_MAX_PER_WAKE:
            state['wake_processed_count'] = 0
        state['wake_until_at'] = max(float(state.get('wake_until_at') or 0.0), timestamp + BUILD_WAKE_WINDOW_SECONDS)
        state['next_drain_at'] = min(float(state.get('next_drain_at') or timestamp), timestamp)
        state['last_wake_at'] = timestamp
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(timestamp))
        _write_state(data)
    _WAKE.set()
    audit(
        'qqma_memory_build_signal_enqueued',
        source_kind=source_kind,
        subtype=subtype,
        route_scene=route_scene,
        group_id=safe_group_id(group_id),
        user_id=safe_user_id(accepted[0].get('subject_user_id', '')),
        evidence_count=len(accepted[0].get('evidence_message_ids') or []),
        accepted=len(accepted),
        rejected=max(0, len(candidates) - len(accepted)),
    )
    return {'enqueued': len(accepted), 'skipped': False, 'rejected': max(0, len(candidates) - len(accepted)), 'subtype': subtype}


def _ingress_counter_key(*, route_scene: str, group_id: str, user_id: str) -> str:
    return f"private:{_safe_id(user_id)}" if route_scene == 'private' else f"group:{_safe_id(group_id)}"


def record_inbound_activity(
    *,
    route_scene: str,
    group_id: str | None,
    user_id: str | None,
    message_id: str = '',
    text: str = '',
) -> None:
    scene = str(route_scene or '').strip()
    normalized_user_id = normalize_decimal_identifier(user_id)
    normalized_group_id = normalize_decimal_identifier(group_id)
    normalized_message_id = prompt_message_id(message_id)
    self_ids = _self_user_ids()
    if (
        scene != 'private'
        or not normalized_user_id
        or normalized_user_id in self_ids
        or not normalized_message_id
    ):
        return
    timestamp = time.time()
    key = _ingress_counter_key(
        route_scene=scene,
        group_id=normalized_group_id,
        user_id=normalized_user_id,
    )
    with _LOCK:
        data = _read_state()
        state = _build_state(data)
        counters = state['ingress_counters']
        item = counters.get(key) if isinstance(counters.get(key), dict) else {}
        recent_ids = [str(value) for value in item.get('recent_message_ids', []) if str(value or '').strip()]
        count = int(item.get('count_since_last_candidate') or 0)
        if normalized_message_id not in recent_ids:
            count += 1
            recent_ids.append(normalized_message_id)
            recent_ids = recent_ids[-INGRESS_DEDUPE_HISTORY_LIMIT:]
        due = count >= INGRESS_TRIGGER_MESSAGES
        counters[key] = {
            'route_scene': scene,
            'group_id': normalized_group_id,
            'user_id': normalized_user_id,
            'last_message_id': normalized_message_id,
            'last_seen_at': timestamp,
            'count_since_last_candidate': 0 if due else count,
            'recent_message_ids': recent_ids,
            **({'last_candidate_at': timestamp} if due else {}),
        }
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(timestamp))
        _write_state(data)
    if not due:
        return
    result = evaluate_build_trigger({
        'source_kind': 'recent_observation',
        'subtype': 'ingress_recent',
        'route_scene': scene,
        'source_scope': 'user_recent_context',
        'user_id': normalized_user_id,
        'group_id': normalized_group_id,
        'message_id': normalized_message_id,
        'text': text,
    }, now=timestamp)
    if int(result.get('enqueued') or 0) <= 0:
        with _LOCK:
            data = _read_state()
            state = _build_state(data)
            item = state['ingress_counters'].get(key, {})
            item['count_since_last_candidate'] = INGRESS_TRIGGER_MESSAGES
            state['ingress_counters'][key] = item
            _write_state(data)


def _history_summary(
    item: dict[str, Any],
    result: dict[str, Any] | None,
    *,
    now: float,
    error: Exception | None = None,
) -> dict[str, Any]:
    l2 = result.get('l2') if isinstance(result, dict) and isinstance(result.get('l2'), dict) else {}
    reject_reasons = l2.get('quality_gate_reject_reasons') if isinstance(l2.get('quality_gate_reject_reasons'), dict) else {}
    result_ok = error is None and (not isinstance(result, dict) or bool(result.get('ok', True)))
    summary = {
        'processed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)),
        'source_kind': str(item.get('source_kind') or '')[:64],
        'subtype': str(item.get('subtype') or '')[:64],
        'route_scene': str(item.get('route_scene') or '')[:64],
        'source_scope': str(item.get('source_scope') or '')[:64],
        'group_id': _safe_id(item.get('group_id')),
        'subject_user_id': normalize_decimal_identifier(item.get('subject_user_id')),
        'evidence_message_ids': [prompt_message_id(mid) for mid in item.get('evidence_message_ids', []) if prompt_message_id(mid)][:12],
        'attempts': int(item.get('attempts') or 0),
        'processed': result_ok,
        'l2_inserted': int((result or {}).get('l2_inserted') or 0),
        'items_written': int(l2.get('items_written') or 0),
        'quality_gate_seen': int(l2.get('quality_gate_seen') or 0),
        'quality_gate_accepted': int(l2.get('quality_gate_accepted') or 0),
        'quality_gate_rejected': int(l2.get('quality_gate_rejected') or 0),
        'quality_gate_reject_reasons': {
            str(key)[:80]: int(value or 0)
            for key, value in reject_reasons.items()
        },
        'attempted': int(l2.get('llm_calls_attempted') or 0),
        'succeeded': int(l2.get('llm_calls_succeeded') or 0),
        'parse_failures': int(l2.get('llm_parse_failures') or 0),
        'llm_calls_attempted': int(l2.get('llm_calls_attempted') or 0),
        'llm_calls_succeeded': int(l2.get('llm_calls_succeeded') or 0),
        'llm_parse_failures': int(l2.get('llm_parse_failures') or 0),
        'llm_memories_seen': int(l2.get('llm_memories_seen') or l2.get('llm_memories_returned') or 0),
        'llm_memories_accepted': int(l2.get('llm_memories_accepted') or 0),
        'llm_memories_rejected': int(l2.get('llm_memories_rejected') or 0),
        'llm_last_error_type': str(l2.get('llm_last_error_type') or '')[:80],
        'llm_last_error_message': str(l2.get('llm_last_error_message') or '')[:180],
    }
    if error is not None:
        summary['error_type'] = error.__class__.__name__
        summary['error_message'] = str(error)[:180]
    elif not result_ok:
        summary['error_type'] = summary['llm_last_error_type'] or 'L2BuildFailed'
        summary['error_message'] = summary['llm_last_error_message'] or str(
            (result or {}).get('reason') or l2.get('reason') or 'l2_build_failed'
        )[:180]
    return summary


def _append_history(state: dict[str, Any], entry: dict[str, Any]) -> None:
    history = state.get('history') if isinstance(state.get('history'), list) else []
    history.append(entry)
    state['history'] = history[-BUILD_HISTORY_LIMIT:]
    state['last_history_at'] = entry.get('processed_at')


def _run_triggered_build(item: dict[str, Any]) -> dict[str, Any]:
    subtype = str(item.get('subtype') or item.get('source') or '').strip()
    policy = SOURCE_POLICIES.get(subtype, SOURCE_POLICIES['private_direct_reply'])
    return _service().build_triggered_l2(item=item, policy=policy)


def _process_build_drain(data: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]:
    state = _build_state(data)
    queue = state['queue']
    if not queue:
        state.pop('wake_until_at', None)
        state.pop('next_drain_at', None)
        return data, {'skipped': True, 'reason': 'inactive_empty_queue'}
    if float(state.get('wake_until_at') or 0.0) <= now:
        return data, {'skipped': True, 'reason': 'inactive_waiting_for_event', 'queued': len(queue)}
    if float(state.get('next_drain_at') or 0.0) > now:
        return data, {'skipped': True, 'reason': 'waiting_next_drain', 'queued': len(queue)}
    if int(state.get('wake_processed_count') or 0) >= BUILD_MAX_PER_WAKE:
        state['wake_until_at'] = 0.0
        return data, {'skipped': True, 'reason': 'wake_work_limit_reached', 'queued': len(queue)}
    cooldowns = state['cooldowns']
    selected_key = ''
    selected_item: dict[str, Any] = {}
    for key, item in sorted(queue.items(), key=lambda pair: float((pair[1] if isinstance(pair[1], dict) else {}).get('first_enqueued_at') or 0.0)):
        if not isinstance(item, dict):
            continue
        if max(float(cooldowns.get(key) or 0.0), float(item.get('backoff_until_at') or 0.0)) <= now:
            selected_key = str(key)
            selected_item = dict(item)
            break
    if not selected_key:
        state['wake_until_at'] = 0.0
        return data, {'skipped': True, 'reason': 'all_items_blocked', 'queued': len(queue)}
    selected_item['attempts'] = int(selected_item.get('attempts') or 0) + 1
    try:
        result = _run_triggered_build(selected_item)
        if not bool(result.get('ok')):
            raise RuntimeError(str(result.get('reason') or 'l2_build_failed'))
        _service().mark_l3_pending(
            state,
            item=selected_item,
            result=result,
            now=now,
            excluded_user_ids=_self_user_ids(),
        )
    except Exception as exc:
        selected_item['backoff_until_at'] = now + BUILD_BACKOFF_SECONDS
        selected_item['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        queue[selected_key] = selected_item
        state['next_drain_at'] = now + BUILD_DRAIN_STEP_SECONDS
        history = _history_summary(selected_item, None, now=now, error=exc)
        _append_history(state, history)
        audit(
            'qqma_memory_build_triggered_failed',
            group_id=safe_group_id(selected_item.get('group_id', '')),
            user_id=safe_user_id(selected_item.get('subject_user_id', '')),
            error_type=exc.__class__.__name__,
            error_message=str(exc)[:240],
        )
        return data, {'processed': False, 'reason': selected_item['last_error'], 'queued': len(queue), 'history': history}
    queue.pop(selected_key, None)
    cooldowns[selected_key] = now + random.randint(BUILD_COOLDOWN_MIN_SECONDS, BUILD_COOLDOWN_MAX_SECONDS)
    state['wake_processed_count'] = int(state.get('wake_processed_count') or 0) + 1
    if queue:
        state['next_drain_at'] = now + BUILD_DRAIN_STEP_SECONDS
    else:
        state.pop('next_drain_at', None)
        state.pop('wake_until_at', None)
        state['wake_processed_count'] = 0
    history = _history_summary(selected_item, result, now=now)
    _append_history(state, history)
    audit(
        'qqma_memory_build_triggered_completed',
        group_id=safe_group_id(selected_item.get('group_id', '')),
        user_id=safe_user_id(selected_item.get('subject_user_id', '')),
        l2_inserted=int(result.get('l2_inserted') or 0),
        queued=len(queue),
    )
    return data, {
        'processed': True,
        'group_id': selected_item.get('group_id'),
        'subject_user_id': selected_item.get('subject_user_id'),
        'l2_inserted': int(result.get('l2_inserted') or 0),
        'queued': len(queue),
        'history': history,
    }


def run_once(*, now: float | None = None) -> dict[str, Any]:
    current = time.time() if now is None else float(now)
    with _MAINTENANCE_LOCK:
        with _LOCK:
            base = _read_state()
        worked = copy.deepcopy(base)
        self_ids = _self_user_ids()
        if not self_ids:
            build_result = l3_result = lifecycle_result = reliability_result = {
                'skipped': True,
                'reason': 'self_identity_unavailable',
            }
        else:
            worked, build_result = _process_build_drain(worked, current)
            if bool(build_result.get('processed')):
                l3_result = {'skipped': True, 'reason': 'memory_build_processed_this_tick'}
            else:
                worked, l3_result = _service().process_l3_drain(
                    worked,
                    current,
                    excluded_user_ids=self_ids,
                )
            worked, lifecycle_result = _service().process_l2_lifecycle(worked, current)
            worked, reliability_result = _service().process_reliability(worked, current)
        worked['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(current))
        with _LOCK:
            merged = _merge_state(base, worked, _read_state())
            _write_state(merged)
    return {
        'memory_build': build_result,
        'l3_build': l3_result,
        'l2_lifecycle': lifecycle_result,
        'memory_reliability': reliability_result,
    }


def _loop() -> None:
    audit('memory_maintenance_started')
    while not _STOP.is_set():
        try:
            run_once()
        except Exception as exc:
            audit(
                'memory_maintenance_tick_failed',
                error_type=exc.__class__.__name__,
                error_message=str(exc)[:240],
            )
        _WAKE.wait(_POLL_SECONDS)
        _WAKE.clear()
    audit('memory_maintenance_stopped')


def start() -> dict[str, Any]:
    global _THREAD
    if _THREAD is not None and _THREAD.is_alive():
        return status()
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, name='memory-maintenance', daemon=True)
    _THREAD.start()
    return status()


def stop(*, timeout_seconds: float = 3.0) -> dict[str, Any]:
    global _THREAD
    thread = _THREAD
    if thread is None:
        return status()
    _STOP.set()
    _WAKE.set()
    thread.join(timeout=max(0.1, float(timeout_seconds)))
    if not thread.is_alive():
        _THREAD = None
    return status()


def status() -> dict[str, Any]:
    thread = _THREAD
    return {
        'alive': bool(thread is not None and thread.is_alive()),
        'poll_seconds': _POLL_SECONDS,
        'state_path': str(STATE_PATH),
    }
