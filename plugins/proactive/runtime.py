from __future__ import annotations

import json
import copy
import random
import hashlib
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from qq_agent_service.app.audit_logger import audit, safe_group_id, safe_user_id
from qq_agent_service.app.message_ids import prompt_message_id
from qq_agent_service.app.model_backend import generate_reply as generate_model_reply
from qq_agent_service.app.qqma_session_routes import PROACTIVE_TOPIC_REPLY_TTL_MS

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'qq_agent_service'
STATE_PATH = SERVICE_ROOT / 'state' / 'qqma_proactive_scheduler.json'
_LOCK = threading.RLock()
_MAINTENANCE_LOCK = threading.Lock()
_STOP = threading.Event()
_WAKE = threading.Event()
_THREAD: threading.Thread | None = None
_PROMPT_FRAGMENT_COLLECTOR: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None
_MEMORY_SERVICE_PROVIDER: Callable[[], Any] | None = None
_ARSENAL_CATALOG_SERVICE: Any | None = None
_ARSENAL_RECHARGE_SERVICE: Any | None = None
_ECONOMY_SERVICE: Any | None = None
_FARM_SERVICE: Any | None = None
_POCKET_PALOU_SERVICE: Any | None = None
_DAILY_WELFARE_SERVICE: Any | None = None
_MODERATION_SERVICE: Any | None = None

PROACTIVE_TICK_WINDOW_SECONDS = 3 * 60
TICK_SECONDS = 15
POCKET_PALOU_WORK_TICK_SECONDS = 60
FARM_CROP_REMINDER_TICK_SECONDS = 60
POCKET_PALOU_LEGENDARY_TICK_SECONDS = 900
_POCKET_PALOU_LEGENDARY_ANNOUNCEMENTS_ENABLED = True
MEMORY_BUILD_ACTIVE_MENTION_THRESHOLD = 0.78
MEMORY_BUILD_TICK_THRESHOLD = 0.84
MEMORY_BUILD_DRAIN_STEP_SECONDS = 60
MEMORY_BUILD_WAKE_WINDOW_SECONDS = 300
MEMORY_BUILD_COOLDOWN_MIN_SECONDS = 900
MEMORY_BUILD_COOLDOWN_MAX_SECONDS = 1800
MEMORY_BUILD_BACKOFF_SECONDS = 1800
MEMORY_BUILD_MAX_PER_WAKE = 3
MEMORY_BUILD_HISTORY_LIMIT = 100
L1_RECENT_CANDIDATE_LIMIT = 24
L1_RECENT_MIN_USER_MESSAGES = 1
L1_RECENT_INGRESS_TRIGGER_MESSAGES = 5
L1_INGRESS_DEDUPE_HISTORY_LIMIT = 256
GROUP_TICK_BATCH_SIZE = 10
GROUP_TICK_PARTIAL_TIMEOUT_SECONDS = PROACTIVE_TICK_WINDOW_SECONDS
GROUP_TICK_TIMEOUT_SEAL_REASON = 'timeout_3m'
GROUP_TICK_BATCH_HISTORY_LIMIT = 100
GROUP_TICK_RETRY_BASE_SECONDS = 15
GROUP_TICK_RETRY_MAX_SECONDS = 900
GROUP_TICK_CLAIM_TTL_SECONDS = 900
GROUP_TICK_MAX_BATCHES_PER_DRAIN = 4
L3_BUILD_PENDING_MIN_L2_ITEMS = 5
L3_BUILD_PENDING_MAX_DELAY_SECONDS = 600
L3_BUILD_PENDING_MAX_USERS_PER_DRAIN = 3
L2_LIFECYCLE_MAINTENANCE_INTERVAL_SECONDS = 21600
MEMORY_RELIABILITY_DAILY_INTERVAL_SECONDS = 86400
MEMORY_RELIABILITY_WEEKLY_INTERVAL_SECONDS = 7 * MEMORY_RELIABILITY_DAILY_INTERVAL_SECONDS
MEMORY_RELIABILITY_MONTHLY_INTERVAL_SECONDS = 30 * MEMORY_RELIABILITY_DAILY_INTERVAL_SECONDS
MEMORY_BUILD_SOURCE_POLICIES = {
    'active_mention_reply': {
        'threshold': MEMORY_BUILD_ACTIVE_MENTION_THRESHOLD,
        'requires_reply': True,
        'requires_group': True,
        'max_candidates': 1,
        'build_user_scope': 'subject',
        'private_group_fallback': False,
        'include_group_recent': False,
    },
    'private_direct_reply': {
        'threshold': MEMORY_BUILD_ACTIVE_MENTION_THRESHOLD,
        'requires_reply': True,
        'requires_group': False,
        'max_candidates': 1,
        'build_user_scope': 'subject',
        'private_group_fallback': True,
        'include_group_recent': False,
    },
    'l1_recent_candidate': {
        'threshold': MEMORY_BUILD_ACTIVE_MENTION_THRESHOLD,
        'requires_reply': False,
        'requires_group': True,
        'max_candidates': 1,
        'build_user_scope': 'group',
        'private_group_fallback': False,
        'include_group_recent': True,
        'include_user_recent': False,
    },
    'l1_private_recent_candidate': {
        'threshold': MEMORY_BUILD_ACTIVE_MENTION_THRESHOLD,
        'requires_reply': False,
        'requires_group': False,
        'max_candidates': 1,
        'build_user_scope': 'subject',
        'private_group_fallback': True,
        'include_group_recent': False,
        'include_user_recent': True,
    },
}
ARSENAL_CATALOG_UPDATE_HOUR = 15
ARSENAL_CATALOG_UPDATE_MINUTE = 10
ARSENAL_CATALOG_UPDATE_WEEKDAYS = {0, 1, 2, 3, 4, 5, 6}
ARSENAL_CATALOG_UPDATE_RETRY_SECONDS = 300
BEIJING_TZ = ZoneInfo('Asia/Shanghai')
PROACTIVE_TOPIC_REPLY_THRESHOLD = 0.5
PROACTIVE_TOPIC_ROLL_SALT = 'qqma-topic-roll-v1'
_TOPIC_TASK = 'group_proactive_topic'
BOT_USER_IDS = {'2267236706'}


def _catalog_update_marker_still_blocks_today(
    state: dict[str, Any],
    *,
    run_key: str,
) -> bool:
    service = _arsenal_catalog_service()
    last_started_run_key = str(state.get('last_started_run_key') or '')
    last_start_result = state.get('last_start_result')
    marker_matches = last_started_run_key == run_key or last_started_run_key.startswith(f'{run_key}T')
    run_id = str(last_start_result.get('run_id') or '').strip() if isinstance(last_start_result, dict) else ''
    if marker_matches and isinstance(last_start_result, dict) and bool(last_start_result.get('started')) and run_id:
        try:
            if service.active_catalog_run_id() == run_id:
                return True
            marker_finalized = service.catalog_run_finalized(run_id)
        except Exception as exc:
            state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
            return True
        if marker_finalized and (
            run_key.startswith('force:')
            or last_start_result.get('schedule_window_qualified') is True
        ):
            return True
    else:
        marker_finalized = False
    try:
        adopted_run_id = (
            '' if run_key.startswith('force:') else
            service.successful_catalog_run_for_beijing_date(
                run_key,
                not_before_hour=ARSENAL_CATALOG_UPDATE_HOUR,
                not_before_minute=ARSENAL_CATALOG_UPDATE_MINUTE,
            )
        )
    except Exception as exc:
        state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        return True
    if adopted_run_id:
        state['last_start_result'] = {
            'run_id': adopted_run_id,
            'started': True,
            'submitted': True,
            'reason': 'adopted_same_day_post_schedule_successful_run',
            'schedule_window_qualified': True,
        }
        state['last_started_run_key'] = run_key
        state.pop('last_failure_result', None)
        state.pop('last_incomplete_result', None)
        state.pop('retry_needed', None)
        state.pop('last_error', None)
        return True
    if marker_matches and marker_finalized:
        state['last_ignored_pre_schedule_success'] = {
            'run_id': run_id,
            'reason': 'successful_run_began_before_schedule_window',
        }
        state.pop('last_started_run_key', None)
        return False
    if not marker_matches:
        return False
    if not isinstance(last_start_result, dict) or not bool(last_start_result.get('started')):
        state['last_failure_result'] = dict(last_start_result) if isinstance(last_start_result, dict) else {}
        state['retry_needed'] = True
        state.pop('last_started_run_key', None)
        return False
    if not run_id:
        return True
    state['last_incomplete_result'] = {
        **last_start_result,
        'reason': 'catalog_run_not_finalized_and_not_active_retry_due',
    }
    state['retry_needed'] = True
    state.pop('last_started_run_key', None)
    return False


def _now() -> float:
    return time.time()


def _read_state() -> dict[str, Any]:
    try:
        if STATE_PATH.exists():
            data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}
    return {}


def _write_state(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(STATE_PATH)


_MISSING = object()


def _merge_maintenance_state(base: Any, worked: Any, live: Any) -> Any:
    """Three-way merge a maintenance snapshot without overwriting newer ingress.

    Long-running memory maintenance works from a snapshot.  A concurrent ingress
    update wins if it touched the same leaf; otherwise the scheduler's completed
    update is retained.  This keeps the state-file lock an I/O-only boundary.
    """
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
                if current is _MISSING or current == before:
                    continue
                merged[key] = copy.deepcopy(current)
                continue
            if current is _MISSING:
                if before is _MISSING:
                    merged[key] = copy.deepcopy(after)
                elif after == before:
                    continue
                continue
            if before is _MISSING:
                merged[key] = copy.deepcopy(after if current is _MISSING else current)
                continue
            merged[key] = _merge_maintenance_state(before, after, current)
        return merged
    return copy.deepcopy(live)


def _safe_id(value: str | int | None) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _numeric_id(value: Any) -> str:
    text = str(value or '').strip()
    return text if text.isdigit() and len(text) <= 20 else ''


def _memory_build_key(user_id: str, group_id: str) -> str:
    return f'{_safe_id(group_id)}:{_safe_id(user_id)}'


def _memory_build_state(data: dict[str, Any]) -> dict[str, Any]:
    state = data.setdefault('memory_build', {})
    if not isinstance(state, dict):
        state = {}
        data['memory_build'] = state
    queue = state.setdefault('queue', {})
    if not isinstance(queue, dict):
        queue = {}
        state['queue'] = queue
    cooldowns = state.setdefault('cooldowns', {})
    if not isinstance(cooldowns, dict):
        cooldowns = {}
        state['cooldowns'] = cooldowns
    counters = state.setdefault('ingress_counters', {})
    if not isinstance(counters, dict):
        counters = {}
        state['ingress_counters'] = counters
    return state


def _memory_build_history_summary(item: dict[str, Any], result: dict[str, Any] | None, *, now: float, error: Exception | None = None) -> dict[str, Any]:
    l2_result = result.get('l2') if isinstance(result, dict) and isinstance(result.get('l2'), dict) else {}
    reject_reasons = l2_result.get('quality_gate_reject_reasons') if isinstance(l2_result.get('quality_gate_reject_reasons'), dict) else {}
    result_ok = error is None and (not isinstance(result, dict) or bool(result.get('ok', True)))
    summary = {
        'processed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)),
        'source_kind': str(item.get('source_kind') or '')[:64],
        'subtype': str(item.get('subtype') or item.get('source') or '')[:64],
        'route_scene': str(item.get('route_scene') or '')[:64],
        'source_scope': str(item.get('source_scope') or '')[:64],
        'group_id': _safe_id(item.get('group_id')),
        'subject_user_id': _numeric_id(item.get('subject_user_id')),
        'evidence_message_ids': [prompt_message_id(mid) for mid in (item.get('evidence_message_ids') or []) if prompt_message_id(mid)][:12],
        'attempts': int(item.get('attempts') or 0),
        'processed': result_ok,
        'l2_inserted': int((result or {}).get('l2_inserted') or 0),
        'items_written': int(l2_result.get('items_written') or 0),
        'quality_gate_seen': int(l2_result.get('quality_gate_seen') or 0),
        'quality_gate_accepted': int(l2_result.get('quality_gate_accepted') or 0),
        'quality_gate_rejected': int(l2_result.get('quality_gate_rejected') or 0),
        'quality_gate_reject_reasons': {str(k)[:80]: int(v or 0) for k, v in reject_reasons.items()},
        'attempted': int(l2_result.get('llm_calls_attempted') or 0),
        'succeeded': int(l2_result.get('llm_calls_succeeded') or 0),
        'parse_failures': int(l2_result.get('llm_parse_failures') or 0),
        'llm_calls_attempted': int(l2_result.get('llm_calls_attempted') or 0),
        'llm_calls_succeeded': int(l2_result.get('llm_calls_succeeded') or 0),
        'llm_parse_failures': int(l2_result.get('llm_parse_failures') or 0),
        'llm_memories_seen': int(l2_result.get('llm_memories_seen') or l2_result.get('llm_memories_returned') or 0),
        'llm_memories_accepted': int(l2_result.get('llm_memories_accepted') or 0),
        'llm_memories_rejected': int(l2_result.get('llm_memories_rejected') or 0),
        'llm_last_error_type': str(l2_result.get('llm_last_error_type') or '')[:80],
        'llm_last_error_message': str(l2_result.get('llm_last_error_message') or '')[:180],
    }
    if error is not None:
        summary['error_type'] = error.__class__.__name__
        summary['error_message'] = str(error)[:180]
    elif not result_ok:
        summary['error_type'] = summary['llm_last_error_type'] or 'L2BuildFailed'
        summary['error_message'] = summary['llm_last_error_message'] or str((result or {}).get('reason') or l2_result.get('reason') or 'l2_build_failed')[:180]
    return summary


def _append_memory_build_history(state: dict[str, Any], entry: dict[str, Any]) -> None:
    history = state.get('history') if isinstance(state.get('history'), list) else []
    history.append(entry)
    state['history'] = history[-MEMORY_BUILD_HISTORY_LIMIT:]
    state['last_history_at'] = entry.get('processed_at')


def _normalize_memory_build_evidence(raw: Any) -> list[dict[str, Any]]:
    items = raw if isinstance(raw, list) else [raw]
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        uid = _numeric_id(item.get('subject_user_id') or item.get('candidate_user_id') or item.get('user_id'))
        gid = _numeric_id(item.get('group_id'))
        raw_ids = item.get('evidence_message_ids') or item.get('message_ids') or item.get('evidence_ids') or []
        if isinstance(raw_ids, (str, int)):
            raw_ids = [raw_ids]
        evidence_ids: list[str] = []
        seen: set[str] = set()
        if isinstance(raw_ids, list):
            for raw_id in raw_ids:
                mid = prompt_message_id(raw_id)
                if not mid or mid in seen:
                    continue
                seen.add(mid)
                evidence_ids.append(mid)
                if len(evidence_ids) >= 8:
                    break
        try:
            confidence = float(item.get('confidence', 0.0) or 0.0)
        except Exception:
            confidence = 0.0
        reason = str(item.get('reason') or '').strip()[:180]
        if uid and evidence_ids:
            out.append({
                'subject_user_id': uid,
                'group_id': gid,
                'evidence_message_ids': evidence_ids,
                'confidence': max(0.0, min(1.0, confidence)),
                'reason': reason,
            })
    return out


def _normalize_memory_build_signal(signal: dict[str, Any]) -> dict[str, Any]:
    source_kind = str(signal.get('source_kind') or '').strip()
    subtype = str(signal.get('subtype') or signal.get('source') or '').strip()
    return {
        'source_kind': source_kind,
        'subtype': subtype,
        'route_scene': str(signal.get('route_scene') or '').strip(),
        'source_scope': str(signal.get('source_scope') or '').strip(),
        'task_type': str(signal.get('task_type') or '').strip()[:64],
        'reply_text': str(signal.get('reply_text') or '').strip(),
        'user_id': _numeric_id(signal.get('user_id')),
        'group_id': _numeric_id(signal.get('group_id')),
        'message_id': prompt_message_id(signal.get('message_id')),
        'text': str(signal.get('text') or ''),
        'evidence': signal.get('evidence'),
    }


def evaluate_memory_build_trigger(signal: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
    normalized = _normalize_memory_build_signal(signal if isinstance(signal, dict) else {})
    source_kind = normalized['source_kind']
    subtype = normalized['subtype']
    if normalized.get('route_scene') == 'group' and subtype in {'ingress_recent', 'active_mention_reply', 'l1_recent_candidate'}:
        return {'enqueued': 0, 'skipped': True, 'reason': 'group_legacy_activation_retired'}
    if source_kind == 'recent_observation':
        candidates = _recent_observation_memory_build_candidates(normalized)
    elif source_kind == 'model_final':
        candidates = _model_final_memory_build_candidates(normalized)
    else:
        return {'enqueued': 0, 'skipped': True, 'reason': 'invalid_source_kind'}
    return _enqueue_memory_build_candidates(candidates, signal=normalized, now=now)


def _model_final_memory_build_candidates(signal: dict[str, Any]) -> list[dict[str, Any]]:
    subtype = str(signal.get('subtype') or '').strip()
    if subtype not in MEMORY_BUILD_SOURCE_POLICIES:
        return []
    return _normalize_memory_build_evidence(signal.get('evidence'))


def _recent_observation_memory_build_candidates(signal: dict[str, Any]) -> list[dict[str, Any]]:
    if str(signal.get('subtype') or '').strip() != 'ingress_recent':
        return []
    scene = str(signal.get('route_scene') or '').strip()
    if scene == 'private' or str(signal.get('source_scope') or '').strip() == 'user_recent_context':
        return _l1_private_recent_memory_build_candidate(
            user_id=str(signal.get('user_id') or ''),
            message_id=str(signal.get('message_id') or ''),
            text=str(signal.get('text') or ''),
        )
    return _l1_recent_memory_build_candidate(
        group_id=str(signal.get('group_id') or ''),
        user_id=str(signal.get('user_id') or ''),
        message_id=str(signal.get('message_id') or ''),
        text=str(signal.get('text') or ''),
    )


def _enqueue_memory_build_candidates(candidates: list[dict[str, Any]], *, signal: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    source_kind = str(signal.get('source_kind') or '').strip()
    signal_subtype = str(signal.get('subtype') or '').strip()
    candidate_subtype = str(candidates[0].get('subtype') or signal_subtype) if candidates else signal_subtype
    policy = MEMORY_BUILD_SOURCE_POLICIES.get(candidate_subtype)
    if not policy:
        return {'enqueued': 0, 'skipped': True, 'reason': 'invalid_subtype'}
    text = str(signal.get('reply_text') or '').strip()
    if bool(policy.get('requires_reply')) and (not text or text in {'NO_REPLY', '__NO_REPLY__'}):
        return {'enqueued': 0, 'skipped': True, 'reason': 'empty_or_no_reply'}
    threshold = float(policy.get('threshold') or MEMORY_BUILD_ACTIVE_MENTION_THRESHOLD)
    accepted: list[dict[str, Any]] = []
    skipped = 0
    for item in candidates:
        uid = str(item.get('subject_user_id') or '')
        gid = str(item.get('group_id') or '')
        if uid in BOT_USER_IDS:
            skipped += 1
            continue
        if bool(policy.get('requires_group')) and not gid:
            skipped += 1
            continue
        if float(item.get('confidence') or 0.0) < threshold:
            skipped += 1
            continue
        accepted.append(item)
        max_candidates = int(policy.get('max_candidates') or 1)
        if len(accepted) >= max_candidates:
            break
    if not accepted:
        return {'enqueued': 0, 'skipped': True, 'reason': 'no_accepted_evidence', 'rejected': skipped}
    ts = _now() if now is None else float(now)
    with _LOCK:
        data = _read_state()
        state = _memory_build_state(data)
        queue = state.setdefault('queue', {})
        for item in accepted:
            subtype = str(item.get('subtype') or candidate_subtype)
            key = _memory_build_key(str(item.get('subject_user_id') or ''), str(item.get('group_id') or ''))
            existing = queue.get(key) if isinstance(queue.get(key), dict) else {}
            evidence_ids = list(existing.get('evidence_message_ids') if isinstance(existing.get('evidence_message_ids'), list) else [])
            for mid in item.get('evidence_message_ids') or []:
                if mid not in evidence_ids:
                    evidence_ids.append(mid)
            queue[key] = {
                'subject_user_id': str(item.get('subject_user_id') or ''),
                'group_id': str(item.get('group_id') or ''),
                'evidence_message_ids': evidence_ids[:12],
                'confidence': max(float(existing.get('confidence') or 0.0), float(item.get('confidence') or 0.0)),
                'reason': str(item.get('reason') or existing.get('reason') or '')[:180],
                'source_kind': source_kind,
                'subtype': subtype,
                'source': subtype,
                'source_scope': str(signal.get('source_scope') or existing.get('source_scope') or '')[:64],
                'route_scene': str(signal.get('route_scene') or existing.get('route_scene') or '')[:64],
                'task_type': str(signal.get('task_type') or existing.get('task_type') or '')[:64],
                'first_enqueued_at': float(existing.get('first_enqueued_at') or ts),
                'last_enqueued_at': ts,
                'attempts': int(existing.get('attempts') or 0),
            }
        state['queue'] = queue
        prior_wake_until_at = float(state.get('wake_until_at') or 0.0)
        prior_wake_processed_count = int(state.get('wake_processed_count') or 0)
        if prior_wake_until_at <= ts or prior_wake_processed_count >= MEMORY_BUILD_MAX_PER_WAKE:
            state['wake_processed_count'] = 0
        state['wake_until_at'] = max(float(state.get('wake_until_at') or 0.0), ts + MEMORY_BUILD_WAKE_WINDOW_SECONDS)
        state['next_drain_at'] = min(float(state.get('next_drain_at') or ts), ts)
        state['last_wake_at'] = ts
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(ts))
        _write_state(data)
    _WAKE.set()
    audit(
        'qqma_memory_build_signal_enqueued',
        source_kind=source_kind,
        subtype=candidate_subtype,
        route_scene=str(signal.get('route_scene') or ''),
        group_id=safe_group_id(accepted[0].get('group_id', '') if accepted else ''),
        user_id=safe_user_id(accepted[0].get('subject_user_id', '') if accepted else ''),
        evidence_count=len(accepted[0].get('evidence_message_ids') or []) if accepted else 0,
        task_type=str(signal.get('task_type') or ''),
        accepted=len(accepted),
        rejected=skipped,
    )
    return {'enqueued': len(accepted), 'skipped': False, 'rejected': skipped, 'subtype': candidate_subtype}


def _active_user_ids_from_recent_context(recent_ctx: dict[str, Any], *, limit: int = 8) -> list[str]:
    entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    out: list[str] = []
    for item in reversed(entries):
        if not isinstance(item, dict):
            continue
        if str(item.get('role') or '').strip() != 'user':
            continue
        uid = _safe_id(item.get('user_id'))
        if uid and uid not in out:
            out.append(uid)
        if len(out) >= max(1, int(limit or 8)):
            break
    random.shuffle(out)
    return out


def _latest_active_user_id_from_recent_context(recent_ctx: dict[str, Any]) -> str:
    entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    for item in reversed(entries):
        if not isinstance(item, dict):
            continue
        if str(item.get('role') or '').strip() != 'user':
            continue
        uid = _safe_id(item.get('user_id'))
        if uid:
            return uid
    return ''


def _single_recent_text_is_disposable(text: str) -> bool:
    clean = ' '.join(str(text or '').strip().split())
    if not clean:
        return True
    lower = clean.lower()
    if clean.startswith(('/', '／', '!', '！')):
        return True
    command_prefixes = ('查询', '查一下', '查战绩', '好感度查询', '签到', '鹿', '菜单', '帮助', 'help')
    if any(lower.startswith(prefix.lower()) for prefix in command_prefixes):
        return True
    joke_only = {
        '哈哈', '哈哈哈', '笑死', '草', '绷', '6', '666', '？', '?', '。', '。。。', '...', '啊？', '不是哥们',
        'g', 'gg', '寄', '牛逼', 'nb', '乐', '乐死', '你说得对', '确实', '对对对',
    }
    if clean in joke_only:
        return True
    if 2 <= len(clean) <= 12 and set(clean) == {'哈'}:
        return True
    if clean.startswith('笑死') and len(clean) <= 5:
        return True
    return clean in {'哈哈草', '我草'}


def _preferred_poke_user_id(poke_candidates: list[str], latest_user_id: str) -> str:
    candidates = [str(uid or '').strip() for uid in list(poke_candidates or []) if str(uid or '').strip()]
    if not candidates:
        return ''
    latest = str(latest_user_id or '').strip()
    weights = [4 if latest and uid == latest else 1 for uid in candidates]
    try:
        return str(random.choices(candidates, weights=weights, k=1)[0])
    except Exception:
        return latest if latest in candidates else candidates[0]


def _submit_payload(payload: dict[str, Any], *, source: str) -> dict[str, Any]:
    try:
        result = generate_model_reply(payload, timeout_seconds=30)
        ret = result if isinstance(result, dict) else {}
        metadata = ret.get('metadata') if isinstance(ret.get('metadata'), dict) else {}
        group = payload.get('group') if isinstance(payload.get('group'), dict) else {}
        group_id = str(group.get('group_id') or '').strip()
        # Tick decisions use the same QQMA-owned moderation executor as ordinary
        # mentions.  Missing/empty actions remain an ordinary silent/chat turn and
        # must never reach the executor.
        moderation_actions = metadata.get('moderation_actions')
        moderation_results = []
        if group_id and isinstance(moderation_actions, list) and moderation_actions:
            moderation_results = _moderation_service().apply_actions(
                moderation_actions,
                group_id=group_id,
                source_user_id=str((payload.get('user') or {}).get('user_id') or '') if isinstance(payload.get('user'), dict) else '',
                source_message_id=str(payload.get('message_id') or ''),
            )
        if moderation_results:
            audit('qqma_moderation_actions_applied', group_id=safe_group_id(group_id), source='proactive_tick', results=moderation_results[:3])
        session_key = str(ret.get('session_key') or '')
        run_id = str(ret.get('run_id') or '')
        if not session_key or not run_id:
            audit(
                'qqma_proactive_submit_failed',
                source=source,
                task_type=str(payload.get('task_type') or ''),
                group_id=safe_group_id(((payload.get('group') or {}) if isinstance(payload.get('group'), dict) else {}).get('group_id', '')),
                user_id=safe_user_id(((payload.get('user') or {}) if isinstance(payload.get('user'), dict) else {}).get('user_id', '')),
                reply_suppressed=bool(ret.get('reply_suppressed', False)),
                session_key=session_key,
                run_id=run_id,
                error_type='missing_submit_identity',
                error_message='generate_model_reply returned without session_key/run_id',
            )
            return {'submitted': False, 'reason': 'missing_submit_identity', 'result': ret}
        audit(
            'qqma_proactive_submitted',
            source=source,
            task_type=str(payload.get('task_type') or ''),
            group_id=safe_group_id(((payload.get('group') or {}) if isinstance(payload.get('group'), dict) else {}).get('group_id', '')),
            user_id=safe_user_id(((payload.get('user') or {}) if isinstance(payload.get('user'), dict) else {}).get('user_id', '')),
            reply_suppressed=bool(ret.get('reply_suppressed', False)),
            session_key=session_key,
            run_id=run_id,
        )
        return {'submitted': True, 'result': ret}
    except Exception as exc:
        audit(
            'qqma_proactive_submit_failed',
            source=source,
            task_type=str(payload.get('task_type') or ''),
            group_id=safe_group_id(((payload.get('group') or {}) if isinstance(payload.get('group'), dict) else {}).get('group_id', '')),
            error_type=exc.__class__.__name__,
            error_message=str(exc)[:240],
        )
        return {'submitted': False, 'reason': exc.__class__.__name__}


def _topic_payload(group_id: str, recent_ctx: dict[str, Any]) -> dict[str, Any]:
    poke_candidates = _active_user_ids_from_recent_context(recent_ctx)
    latest_poke_user_id = _latest_active_user_id_from_recent_context(recent_ctx)
    preferred_poke_user_id = _preferred_poke_user_id(poke_candidates, latest_poke_user_id)
    poke_candidate_text = ', '.join(poke_candidates) if poke_candidates else 'none'
    batch_id = str(recent_ctx.get('batch_id') or '').strip()
    batch_message_ids = [prompt_message_id(value) for value in (recent_ctx.get('batch_message_ids') or []) if prompt_message_id(value)]
    roll_key = batch_id or f'{group_id}|{"|".join(batch_message_ids)}'
    roll_hex = hashlib.sha256(f'{PROACTIVE_TOPIC_ROLL_SALT}|{roll_key}'.encode()).hexdigest()[:13]
    topic_reply_roll = int(roll_hex, 16) / float((16 ** 13) - 1)
    active_topic_reply = topic_reply_roll > PROACTIVE_TOPIC_REPLY_THRESHOLD
    topic_reply_mode = 'active_topic_reply' if active_topic_reply else 'observe'
    topic_reply_rule = (
        '本轮随机数大于 0.5：必须选择话题动作并实际回复；有可接续的有效旧话题时优先接旧话题，否则开新话题。'
        '实际回复采用文本还是语音，遵循独立的【本轮回复策略】通用回复方式随机数。'
        if active_topic_reply else
        '本轮随机数小于或等于 0.5：观察群动态，不因随机机制主动发起或接续话题；'
        '只有确有必要时才回复或 POKE，否则 reply 必须精确写 NO_REPLY。'
    )
    message = (
        'QQA 主动找话题 tick：仅基于本次已封存 durable batch 的完整有序消息选择一个动作；不要等待或补充其他上下文。'
        '一级三选一：话题动作 / POKE / NO_REPLY。'
        '若选话题动作，再二选一：接旧话题时 user_id 必须填对应 QQ user_id，message_id 必须填回复内容实际回答的那条源群消息 message_id，不要默认填最近一条附和/补充消息；开新话题 user_id 和 message_id 留空。'
        '若选 POKE，user_id 必须来自 poke_candidates，reply 必须精确写 POKE。'
        'preferred_poke_user_id 仅为已选 POKE 后的建议，不限制其他候选。'
        '每次只能选择一个动作。topic_reply_roll 已由系统按本次封存 batch 计算，不得自行重抽。'
        f'本轮 topic_reply_roll={topic_reply_roll:.6f}，阈值={PROACTIVE_TOPIC_REPLY_THRESHOLD:.1f}。{topic_reply_rule}'
        f'\npoke_candidates: {poke_candidate_text}'
        f'\npreferred_poke_user_id: {preferred_poke_user_id or "none"}'
    )
    payload = {
        'task_type': _TOPIC_TASK,
        'content': message,
        'raw_content': message,
        'current_user_message': message,
        'message_id': f'proactive-topic-{batch_id}' if batch_id else f'proactive-topic-{group_id}-{int(_now() * 1000)}',
        'user': {'user_id': '', 'role': 'system'},
        'group': {'group_id': group_id, 'allowed': True},
        'group_recent_context': recent_ctx,
        'batch_id': batch_id,
        'batch_message_ids': batch_message_ids,
        'batch_seal': dict(recent_ctx.get('batch_seal') or {}),
        **({'idempotency_key': f'qqma-group-tick:{batch_id}'} if batch_id else {}),
        'current_speaker': {},
        'quoted_context': {'present': False, 'text': '', 'user_id': '', 'quoted_message_id': ''},
        'group_proactive_topic': {
            'decision_mode': 'sealed_batch_pseudorandom_topic_gate',
            'allowed_actions': ['continue_topic', 'new_topic', 'poke', 'no_reply'],
            'topic_reply_roll': round(topic_reply_roll, 6),
            'topic_reply_threshold': PROACTIVE_TOPIC_REPLY_THRESHOLD,
            'topic_reply_mode': topic_reply_mode,
            'topic_reply_modality_owner': 'independent_reply_strategy',
            'poke_candidates': poke_candidates,
            'preferred_poke_user_id': preferred_poke_user_id,
            'latest_poke_user_id': latest_poke_user_id,
            'poke_rule': 'obey topic_reply_mode first: active_topic_reply requires one topic action; observe permits POKE only when context makes it necessary, otherwise NO_REPLY; if choosing POKE, prefer preferred_poke_user_id unless context suggests another candidate; set reply exactly to POKE and user_id to one user from poke_candidates; QQA sends only Snowluma send_poke, no text',
            'quote_rule': 'when replying to a user-specific prior message, set JSON message_id to the exact source group message_id that the reply actually answers, not merely the newest follow-up/echo in the same topic; set user_id to that QQ user_id so QQA can quote that message without an at segment',
            'silence_token': 'NO_REPLY',
        },
        'reply_delivery': {
            'proactive_group_topic': True,
            'freshness_ttl_seconds': max(1, int(PROACTIVE_TOPIC_REPLY_TTL_MS / 1000)),
            'allow_poke': True,
            'poke_user_ids': poke_candidates,
            'mention_sender': False,
            'mention_user_ids': [],
            'mention_from_metadata_user_id': False,
            'quote_from_metadata_message_id': True,
        },
    }
    collector = _PROMPT_FRAGMENT_COLLECTOR
    if callable(collector):
        try:
            fragments = collector({
                'task_type': _TOPIC_TASK,
                'scene': 'group',
                'group_id': group_id,
                'user_id': '',
                'message_id': str(payload['message_id']),
                'current_text': message,
                'current_user_message': message,
                'group': dict(payload['group']),
                'current_speaker': {},
                'quoted_context': dict(payload['quoted_context']),
                'group_recent_context': dict(recent_ctx),
                'batch_id': batch_id,
                'batch_message_ids': list(batch_message_ids),
                'batch_seal': dict(payload['batch_seal']),
            })
            payload['plugin_prompt_fragments'] = list(fragments) if isinstance(fragments, list) else []
        except Exception as exc:
            audit('qqma_proactive_prompt_fragments_unavailable', group_id=safe_group_id(group_id), error_type=exc.__class__.__name__)
            payload['plugin_prompt_fragments'] = []
    else:
        payload['plugin_prompt_fragments'] = []
    return payload



def _group_batch_state(data: dict[str, Any]) -> dict[str, Any]:
    state = data.setdefault('group_tick_batches', {})
    if not isinstance(state, dict):
        state = {}; data['group_tick_batches'] = state
    state.setdefault('groups', {}); state.setdefault('history', [])
    return state

def _batch_id(group_id: str, ids: list[str]) -> str:
    digest = hashlib.sha256('|'.join([group_id, *ids]).encode()).hexdigest()[:20]
    return f'qqma-g10-{_safe_id(group_id)}-{digest}'

def _recorded_at_seconds(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(str(value or '').replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except (TypeError, ValueError):
            return 0.0

def _pending_window_metadata(group: dict[str, Any]) -> tuple[float, float]:
    pending = group.get('pending') if isinstance(group.get('pending'), list) else []
    if not pending:
        group.pop('pending_started_at', None)
        group.pop('pending_deadline_at', None)
        return 0.0, 0.0
    first_recorded_at = _recorded_at_seconds((pending[0] if isinstance(pending[0], dict) else {}).get('recorded_at'))
    started_at = _recorded_at_seconds(group.get('pending_started_at')) or first_recorded_at
    if not started_at:
        # Compatibility for malformed pre-timeout rows: start their window now
        # rather than dropping or immediately flushing data with no usable age.
        started_at = _now()
    configured_deadline_at = started_at + GROUP_TICK_PARTIAL_TIMEOUT_SECONDS
    recorded_deadline_at = _recorded_at_seconds(group.get('pending_deadline_at'))
    # Persisted windows created under a former longer policy must adopt the
    # current deadline on restart instead of waiting out a stale value.
    # Preserve an already-earlier deadline if one exists.
    deadline_at = min(recorded_deadline_at, configured_deadline_at) if recorded_deadline_at else configured_deadline_at
    group['pending_started_at'] = started_at
    group['pending_deadline_at'] = deadline_at
    return started_at, deadline_at

def _normalize_pending_window_deadlines(data: dict[str, Any]) -> int:
    state = _group_batch_state(data)
    groups = state.get('groups') if isinstance(state.get('groups'), dict) else {}
    changed = 0
    for raw_group in groups.values():
        if not isinstance(raw_group, dict):
            continue
        before = (
            _recorded_at_seconds(raw_group.get('pending_started_at')),
            _recorded_at_seconds(raw_group.get('pending_deadline_at')),
        )
        _pending_window_metadata(raw_group)
        after = (
            _recorded_at_seconds(raw_group.get('pending_started_at')),
            _recorded_at_seconds(raw_group.get('pending_deadline_at')),
        )
        if before != after:
            changed += 1
    return changed

def _sealed_batch(group_id: str, rows: list[dict[str, Any]], *, seal_reason: str, sealed_at: float, window_started_at: float, window_deadline_at: float) -> dict[str, Any]:
    ids = [str(row.get('message_id') or '') for row in rows]
    return {
        'batch_id': _batch_id(group_id, ids),
        'group_id': group_id,
        'first_message_id': ids[0],
        'last_message_id': ids[-1],
        'message_ids': ids,
        'messages': rows,
        'seal_reason': seal_reason,
        'window_started_at': window_started_at,
        'window_deadline_at': window_deadline_at,
        'sealed_at': sealed_at,
        'tick_status': 'pending',
        'l2_status': 'pending',
        'tick_attempts': 0,
        'l2_attempts': 0,
        'created_at': sealed_at,
    }

def _trim_group_batch_history(state: dict[str, Any]) -> None:
    history = state['history'] if isinstance(state.get('history'), list) else []
    completed_indices = [
        index
        for index, item in enumerate(history)
        if isinstance(item, dict) and item.get('tick_status') == 'succeeded' and item.get('l2_status') in {'succeeded', 'skipped'}
    ]
    kept_completed = set(completed_indices[-GROUP_TICK_BATCH_HISTORY_LIMIT:])
    state['history'] = [
        item
        for index, item in enumerate(history)
        if isinstance(item, dict)
        and (
            index in kept_completed
            or not (
                item.get('tick_status') == 'succeeded'
                and item.get('l2_status') in {'succeeded', 'skipped'}
            )
        )
    ]

def _seal_due_partial_batches(data: dict[str, Any], now: float) -> list[dict[str, Any]]:
    state = _group_batch_state(data)
    sealed: list[dict[str, Any]] = []
    groups = state.get('groups') if isinstance(state.get('groups'), dict) else {}
    for gid, raw_group in groups.items():
        if not isinstance(raw_group, dict):
            continue
        pending = raw_group.get('pending') if isinstance(raw_group.get('pending'), list) else []
        if not pending:
            _pending_window_metadata(raw_group)
            continue
        started_at, deadline_at = _pending_window_metadata(raw_group)
        if now < deadline_at:
            continue
        rows = [row for row in pending if isinstance(row, dict)]
        if not rows:
            raw_group['pending'] = []
            _pending_window_metadata(raw_group)
            continue
        batch = _sealed_batch(str(gid), rows, seal_reason=GROUP_TICK_TIMEOUT_SEAL_REASON, sealed_at=now, window_started_at=started_at, window_deadline_at=deadline_at)
        state['history'].append(batch)
        sealed.append(batch)
        raw_group['pending'] = []
        _pending_window_metadata(raw_group)
    if sealed:
        _trim_group_batch_history(state)
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
    return sealed

def record_group_batch_message(*, group_id: str, user_id: str, message_id: str, text: str = '', source_facts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    gid, uid, mid = _safe_id(group_id), _numeric_id(user_id), prompt_message_id(message_id)
    if not gid or not uid or uid in BOT_USER_IDS or not mid: return {'recorded': False, 'reason': 'excluded_or_missing_id'}
    now = _now(); sealed: list[dict[str, Any]] = []; count_sealed: list[dict[str, Any]] = []
    with _LOCK:
        data = _read_state(); state = _group_batch_state(data); group = state['groups'].setdefault(gid, {})
        pending = group.setdefault('pending', []); seen = group.setdefault('seen_message_ids', [])
        if mid in seen or any(str(item.get('message_id') or '') == mid for item in pending if isinstance(item, dict)): return {'recorded': False, 'duplicate': True, 'group_id': gid, 'message_id': mid}
        # Ingress and the scheduler share the same lock-boundary seal operation:
        # a message arriving after an expired deadline starts the next window.
        sealed.extend(_seal_due_partial_batches(data, now))
        state = _group_batch_state(data); group = state['groups'].setdefault(gid, {})
        pending = group.setdefault('pending', []); seen = group.setdefault('seen_message_ids', [])
        pending.append({'message_id': mid, 'user_id': uid, 'text': str(text or '')[:300], 'source_facts': list(source_facts or [])[:4], 'recorded_at': now}); seen.append(mid)
        group['seen_message_ids'] = seen[-(GROUP_TICK_BATCH_SIZE * GROUP_TICK_BATCH_HISTORY_LIMIT):]
        started_at, deadline_at = _pending_window_metadata(group)
        while len(pending) >= GROUP_TICK_BATCH_SIZE:
            rows = pending[:GROUP_TICK_BATCH_SIZE]; pending = pending[GROUP_TICK_BATCH_SIZE:]
            batch = _sealed_batch(gid, rows, seal_reason='count_10', sealed_at=now, window_started_at=started_at, window_deadline_at=deadline_at)
            sealed.append(batch); count_sealed.append(batch)
            if pending:
                started_at = _recorded_at_seconds((pending[0] if isinstance(pending[0], dict) else {}).get('recorded_at')) or now
                deadline_at = started_at + GROUP_TICK_PARTIAL_TIMEOUT_SECONDS
        group['pending'] = pending
        if pending:
            group['pending_started_at'] = started_at
            group['pending_deadline_at'] = deadline_at
        else:
            _pending_window_metadata(group)
        history = state['history'] if isinstance(state.get('history'), list) else []
        history.extend(count_sealed)
        state['history'] = history
        _trim_group_batch_history(state)
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)); _write_state(data)
    if sealed: _WAKE.set()
    return {'recorded': True, 'group_id': gid, 'message_id': mid, 'sealed_batch_ids': [b['batch_id'] for b in sealed]}

def _batch_recent_context(batch: dict[str, Any]) -> dict[str, Any]:
    gid = str(batch.get('group_id') or '')
    ids = [prompt_message_id(x) for x in (batch.get('message_ids') or []) if prompt_message_id(x)]
    entries = []
    for row in batch.get('messages') or []:
        mid = prompt_message_id(row.get('message_id')) if isinstance(row, dict) else ''
        if not mid:
            continue
        entries.append({
            'message_id': mid,
            'user_id': str(row.get('user_id') or ''),
            'group_id': gid,
            'role': 'user',
            'text': str(row.get('text') or ''),
            'source_facts': list(row.get('source_facts') or [])[:4],
            'ts': str(row.get('recorded_at') or ''),
        })
    return {
        'enabled': True,
        'group_id': gid,
        'entries': entries,
        'batch_id': str(batch.get('batch_id') or ''),
        'batch_message_ids': ids,
        'batch_seal': {key: batch.get(key) for key in ('seal_reason', 'window_started_at', 'window_deadline_at', 'sealed_at')},
    }

def _run_group_batch_l2(batch: dict[str, Any]) -> dict[str, Any]:
    service = _MEMORY_SERVICE_PROVIDER() if _MEMORY_SERVICE_PROVIDER is not None else None
    if service is None:
        raise RuntimeError('memory_plugin_service_unavailable')
    return service.build_group_batch_l2(batch=batch)

def _claim_batch_side(batch: dict[str, Any], side: str, now: float) -> bool:
    batch_id = str(batch.get('batch_id') or '')
    if not batch_id:
        return True
    with _LOCK:
        data = _read_state(); state = _group_batch_state(data)
        for row in state.get('history', []):
            if not isinstance(row, dict) or str(row.get('batch_id') or '') != batch_id:
                continue
            status = str(row.get(f'{side}_status') or 'pending')
            if status == 'succeeded':
                return False
            if status == 'running' and float(row.get(f'{side}_claim_expires_at') or 0) > now:
                return False
            row[f'{side}_status'] = 'running'
            row[f'{side}_attempts'] = int(row.get(f'{side}_attempts') or 0) + 1
            row[f'{side}_claim_expires_at'] = now + GROUP_TICK_CLAIM_TTL_SECONDS
            _write_state(data)
            batch[f'{side}_status'] = 'running'
            batch[f'{side}_attempts'] = row[f'{side}_attempts']
            return True
    return True

def _persist_batch_side(batch: dict[str, Any], side: str) -> None:
    batch_id = str(batch.get('batch_id') or '')
    if not batch_id:
        return
    suffixes = ('status', 'result', 'error', 'attempts', 'next_attempt_at', 'claim_expires_at')
    with _LOCK:
        data = _read_state(); state = _group_batch_state(data)
        for row in state.get('history', []):
            if isinstance(row, dict) and str(row.get('batch_id') or '') == batch_id:
                for suffix in suffixes:
                    key = f'{side}_{suffix}' if suffix != 'next_attempt_at' else f'next_{side}_attempt_at'
                    if key in batch:
                        row[key] = batch[key]
                    elif suffix in {'result', 'error', 'next_attempt_at', 'claim_expires_at'}:
                        row.pop(key, None)
                _write_state(data)
                return


def _retry_due(batch: dict[str, Any], side: str, now: float) -> bool:
    return float(batch.get(f'next_{side}_attempt_at') or 0.0) <= now


def _schedule_batch_retry(batch: dict[str, Any], side: str, now: float) -> None:
    attempts = int(batch.get(f'{side}_attempts') or 0)
    delay = min(GROUP_TICK_RETRY_MAX_SECONDS, GROUP_TICK_RETRY_BASE_SECONDS * (2 ** max(0, attempts - 1)))
    batch[f'next_{side}_attempt_at'] = now + delay


def _merge_processed_group_batches(current: dict[str, Any], processed: dict[str, Any]) -> dict[str, Any]:
    current_state = _group_batch_state(current)
    processed_state = processed.get('group_tick_batches') if isinstance(processed.get('group_tick_batches'), dict) else {}
    processed_rows = {str(row.get('batch_id') or ''): row for row in processed_state.get('history', []) if isinstance(row, dict) and row.get('batch_id')}
    rows = current_state.get('history') if isinstance(current_state.get('history'), list) else []
    for row in rows:
        updated = processed_rows.get(str(row.get('batch_id') or ''))
        if updated:
            for side in ('tick', 'l2'):
                for suffix in ('status', 'result', 'error', 'attempts', 'next_attempt_at', 'claim_expires_at'):
                    key = f'{side}_{suffix}' if suffix != 'next_attempt_at' else f'next_{side}_attempt_at'
                    if key in updated:
                        row[key] = updated[key]
                    elif suffix in {'result', 'error', 'next_attempt_at', 'claim_expires_at'}:
                        row.pop(key, None)
    current_state['history'] = rows
    current['group_tick_batches'] = current_state
    return current

def _process_group_tick_batches(data: dict[str, Any], now: float, *, claim_sides: bool = False, memory_state: str = 'available') -> dict[str, Any]:
    state = _group_batch_state(data); processed = 0
    drained = 0
    for batch in state.get('history', []):
        if drained >= GROUP_TICK_MAX_BATCHES_PER_DRAIN:
            break
        if not isinstance(batch, dict):
            continue
        l2_claim_active = batch.get('l2_status') == 'running' and float(batch.get('l2_claim_expires_at') or 0) > now
        if memory_state == 'disabled' and batch.get('l2_status') not in {'succeeded', 'skipped'} and not l2_claim_active:
            batch['l2_status'] = 'skipped'
            batch['l2_result'] = {'skipped': True, 'reason': 'memory_plugin_disabled'}
            batch.pop('l2_claim_expires_at', None)
            batch.pop('next_l2_attempt_at', None)
            if claim_sides:
                _persist_batch_side(batch, 'l2')
        if batch.get('tick_status') == 'succeeded' and batch.get('l2_status') in {'succeeded', 'skipped'}:
            continue
        tick_due = batch.get('tick_status') != 'succeeded' and _retry_due(batch, 'tick', now)
        l2_due = memory_state == 'available' and batch.get('l2_status') not in {'succeeded', 'skipped'} and _retry_due(batch, 'l2', now)
        if not tick_due and not l2_due:
            continue
        gid = str(batch.get('group_id') or '')
        if tick_due and (not claim_sides or _claim_batch_side(batch, 'tick', now)):
            if not claim_sides:
                batch['tick_attempts'] = int(batch.get('tick_attempts') or 0) + 1
            try:
                ret = _submit_payload(_topic_payload(gid, _batch_recent_context(batch)), source='qqma_group_tick10_batch')
                if not ret.get('submitted'):
                    raise RuntimeError(str(ret.get('reason') or 'submit_failed'))
                batch['tick_status'], batch['tick_result'] = 'succeeded', ret
                batch.pop('next_tick_attempt_at', None); batch.pop('tick_claim_expires_at', None)
                audit('qqma_group_tick10_tick_succeeded', batch_id=batch.get('batch_id'), group_id=safe_group_id(gid), first_message_id=batch.get('first_message_id'), last_message_id=batch.get('last_message_id'), message_ids=batch.get('message_ids'), attempts=batch.get('tick_attempts'))
            except Exception as exc:
                batch['tick_status'], batch['tick_error'] = 'failed', f'{exc.__class__.__name__}: {str(exc)[:240]}'
                batch.pop('tick_claim_expires_at', None); _schedule_batch_retry(batch, 'tick', now)
                audit('qqma_group_tick10_tick_failed', batch_id=batch.get('batch_id'), group_id=safe_group_id(gid), attempts=batch.get('tick_attempts'), next_attempt_at=batch.get('next_tick_attempt_at'), error=batch.get('tick_error'))
            if claim_sides:
                _persist_batch_side(batch, 'tick')
        if l2_due and (not claim_sides or _claim_batch_side(batch, 'l2', now)):
            if not claim_sides:
                batch['l2_attempts'] = int(batch.get('l2_attempts') or 0) + 1
            try:
                result = _run_group_batch_l2(batch)
                if not result.get('ok'):
                    raise RuntimeError(str(result.get('reason') or 'l2_failed'))
                batch['l2_status'], batch['l2_result'] = 'succeeded', result
                batch.pop('next_l2_attempt_at', None); batch.pop('l2_claim_expires_at', None)
                audit('qqma_group_tick10_l2_succeeded', batch_id=batch.get('batch_id'), group_id=safe_group_id(gid), source_message_ids=batch.get('message_ids'), attempts=batch.get('l2_attempts'))
            except Exception as exc:
                batch['l2_status'], batch['l2_error'] = 'failed', f'{exc.__class__.__name__}: {str(exc)[:240]}'
                batch.pop('l2_claim_expires_at', None); _schedule_batch_retry(batch, 'l2', now)
                audit('qqma_group_tick10_l2_failed', batch_id=batch.get('batch_id'), group_id=safe_group_id(gid), attempts=batch.get('l2_attempts'), next_attempt_at=batch.get('next_l2_attempt_at'), error=batch.get('l2_error'))
            if claim_sides:
                _persist_batch_side(batch, 'l2')
        processed += 1
        drained += 1
    return {'processed': processed, 'capped': bool(drained >= GROUP_TICK_MAX_BATCHES_PER_DRAIN)}

def _ingress_counter_key(*, route_scene: str, group_id: str, user_id: str) -> str:
    scene = str(route_scene or '').strip()
    if scene == 'private':
        return f'private:{_safe_id(user_id)}'
    return f'group:{_safe_id(group_id)}'


def _mark_ingress_candidate_due(*, route_scene: str, group_id: str, user_id: str, message_id: str, now: float) -> bool:
    key = _ingress_counter_key(route_scene=route_scene, group_id=group_id, user_id=user_id)
    if not key or key.endswith(':'):
        return False
    with _LOCK:
        data = _read_state()
        state = _memory_build_state(data)
        counters = state.setdefault('ingress_counters', {})
        item = counters.get(key) if isinstance(counters.get(key), dict) else {}
        last_mid = str(item.get('last_message_id') or '')
        count = int(item.get('count_since_last_candidate') or 0)
        recent_message_ids = [
            str(value)
            for value in (item.get('recent_message_ids') if isinstance(item.get('recent_message_ids'), list) else [])
            if str(value or '').strip()
        ]
        if not recent_message_ids and last_mid:
            recent_message_ids.append(last_mid)
        is_new_message = bool(message_id and message_id not in recent_message_ids)
        if is_new_message:
            count += 1
            recent_message_ids.append(message_id)
            recent_message_ids = recent_message_ids[-L1_INGRESS_DEDUPE_HISTORY_LIMIT:]
        item = {
            'route_scene': route_scene,
            'group_id': group_id,
            'user_id': user_id,
            'last_message_id': str(message_id or last_mid),
            'last_seen_at': now,
            'count_since_last_candidate': count,
            'recent_message_ids': recent_message_ids,
        }
        due = count >= L1_RECENT_INGRESS_TRIGGER_MESSAGES
        if due:
            item['count_since_last_candidate'] = 0
            item['last_candidate_at'] = now
        counters[key] = item
        state['ingress_counters'] = counters
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
        _write_state(data)
    return due


def record_inbound_activity(*, route_scene: str, group_id: str | None, user_id: str | None, message_id: str = '', text: str = '') -> None:
    scene = str(route_scene or '').strip()
    gid = _safe_id(group_id)
    uid = _numeric_id(user_id)
    mid = prompt_message_id(message_id)
    if scene not in {'group', 'private'} or not uid or uid in BOT_USER_IDS:
        return
    if scene == 'group' and not gid:
        return
    if scene == 'group':
        # Sealed-batch capture owns group activation; never create the retired 5-message counter.
        return
    now = _now()
    if not _mark_ingress_candidate_due(route_scene=scene, group_id=gid, user_id=uid, message_id=mid, now=now):
        return
    ret = evaluate_memory_build_trigger(
        {
            'source_kind': 'recent_observation',
            'subtype': 'ingress_recent',
            'route_scene': scene,
            'source_scope': 'group_recent_context' if scene == 'group' else 'user_recent_context',
            'user_id': uid,
            'group_id': gid,
            'message_id': mid,
            'text': text,
        },
        now=now,
    )
    if int(ret.get('enqueued') or 0) <= 0:
        key = _ingress_counter_key(route_scene=scene, group_id=gid, user_id=uid)
        with _LOCK:
            data = _read_state()
            state = _memory_build_state(data)
            counters = state.setdefault('ingress_counters', {})
            item = counters.get(key) if isinstance(counters.get(key), dict) else {}
            item['count_since_last_candidate'] = L1_RECENT_INGRESS_TRIGGER_MESSAGES
            counters[key] = item
            state['ingress_counters'] = counters
            _write_state(data)
    _WAKE.set()


def record_group_activity(*, group_id: str | None, user_id: str | None, message_id: str = '', text: str = '') -> None:
    record_inbound_activity(route_scene='group', group_id=group_id, user_id=user_id, message_id=message_id, text=text)


def _l1_recent_memory_build_candidate(*, group_id: str, user_id: str, message_id: str, text: str) -> list[dict[str, Any]]:
    gid = _safe_id(group_id)
    uid = _numeric_id(user_id)
    current_text = str(text or '')
    current_mid = prompt_message_id(message_id)
    if not gid or not current_text or not uid or uid in BOT_USER_IDS:
        return []
    try:
        if _MEMORY_SERVICE_PROVIDER is None:
            return []
        service = _MEMORY_SERVICE_PROVIDER()
        if service is None:
            return []
        ctx = service.get_group_recent_context(group_id=gid, limit=L1_RECENT_CANDIDATE_LIMIT)
    except Exception as exc:
        audit('proactive_memory_context_unavailable', scope='group', error_type=exc.__class__.__name__)
        return []
    entries = ctx.get('entries') if isinstance(ctx, dict) else []
    rows = [item for item in entries if isinstance(item, dict)]
    if current_mid and not any(str(item.get('message_id') or '') == current_mid for item in rows):
        rows.append({'role': 'user', 'user_id': uid, 'group_id': gid, 'message_id': current_mid, 'text': current_text})
    user_rows = [
        row for row in rows
        if str(row.get('role') or '').strip().lower() == 'user'
        and _numeric_id(row.get('user_id')) not in BOT_USER_IDS
        and prompt_message_id(row.get('message_id'))
        and str(row.get('text') or '').strip()
    ]
    evidence_ids: list[str] = []
    for row in user_rows[-L1_RECENT_INGRESS_TRIGGER_MESSAGES:]:
        mid = prompt_message_id(row.get('message_id'))
        if mid and mid not in evidence_ids:
            evidence_ids.append(mid)
    if len(evidence_ids) < L1_RECENT_MIN_USER_MESSAGES:
        return []
    if len(evidence_ids) == 1 and _single_recent_text_is_disposable(current_text):
        return []
    confidence = min(0.95, 0.78 + 0.02 * (len(evidence_ids) - L1_RECENT_MIN_USER_MESSAGES))
    return [{
        'subject_user_id': uid,
        'group_id': gid,
        'evidence_message_ids': evidence_ids,
        'confidence': round(confidence, 2),
        'reason': 'generic L1 recent context is ready for L2 candidate extraction',
        'subtype': 'l1_recent_candidate',
    }]


def _l1_private_recent_memory_build_candidate(*, user_id: str, message_id: str, text: str) -> list[dict[str, Any]]:
    uid = _numeric_id(user_id)
    current_text = str(text or '')
    current_mid = prompt_message_id(message_id)
    if not current_text or not uid or uid in BOT_USER_IDS:
        return []
    try:
        if _MEMORY_SERVICE_PROVIDER is None:
            return []
        service = _MEMORY_SERVICE_PROVIDER()
        if service is None:
            return []
        ctx = service.get_user_recent_context(user_id=uid, limit=L1_RECENT_CANDIDATE_LIMIT)
    except Exception as exc:
        audit('proactive_memory_context_unavailable', scope='private', error_type=exc.__class__.__name__)
        return []
    entries = ctx.get('entries') if isinstance(ctx, dict) else []
    rows = [item for item in entries if isinstance(item, dict)]
    if current_mid and not any(str(item.get('message_id') or '') == current_mid for item in rows):
        rows.append({'role': 'user', 'user_id': uid, 'group_id': '', 'message_id': current_mid, 'text': current_text})
    user_rows = [
        row for row in rows
        if str(row.get('role') or '').strip().lower() == 'user'
        and _numeric_id(row.get('user_id')) == uid
        and prompt_message_id(row.get('message_id'))
        and str(row.get('text') or '').strip()
    ]
    evidence_ids: list[str] = []
    for row in user_rows[-L1_RECENT_INGRESS_TRIGGER_MESSAGES:]:
        mid = prompt_message_id(row.get('message_id'))
        if mid and mid not in evidence_ids:
            evidence_ids.append(mid)
    if len(evidence_ids) < L1_RECENT_MIN_USER_MESSAGES:
        return []
    confidence = min(0.95, 0.78 + 0.02 * (len(evidence_ids) - L1_RECENT_MIN_USER_MESSAGES))
    return [{
        'subject_user_id': uid,
        'group_id': '',
        'evidence_message_ids': evidence_ids,
        'confidence': round(confidence, 2),
        'reason': 'private L1 recent context is ready for L2 candidate extraction',
        'subtype': 'l1_private_recent_candidate',
    }]


def _process_arsenal_catalog_update(data: dict[str, Any], now: float) -> dict[str, Any]:
    state = data.setdefault('arsenal_catalog_update', {})
    if not isinstance(state, dict):
        state = {}
        data['arsenal_catalog_update'] = state
    dt = datetime.fromtimestamp(now, BEIJING_TZ)
    force_request_id = str(state.get('force_request_id') or '').strip()
    forced = bool(force_request_id)
    if not forced and (
        dt.weekday() not in ARSENAL_CATALOG_UPDATE_WEEKDAYS
        or (dt.hour, dt.minute) < (ARSENAL_CATALOG_UPDATE_HOUR, ARSENAL_CATALOG_UPDATE_MINUTE)
    ):
        return data
    run_key = f'force:{force_request_id}' if forced else dt.strftime('%Y-%m-%d')
    if _catalog_update_marker_still_blocks_today(state, run_key=run_key):
        return data
    last_attempt_run_key = str(state.get('last_attempt_run_key') or '')
    last_attempt_at = float(state.get('last_attempt_at') or 0)
    if last_attempt_run_key == run_key and now - last_attempt_at < ARSENAL_CATALOG_UPDATE_RETRY_SECONDS:
        return data
    state['last_attempt_run_key'] = run_key
    state['last_attempt_at'] = now
    try:
        result = _arsenal_catalog_service().start_scheduled_catalog_update()
    except Exception as exc:
        state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        state['last_failure_result'] = {'reason': state['last_error'], 'started': False, 'submitted': False}
        audit('arsenal_catalog_update_schedule_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        return data
    start_result = {
        'run_id': str(result.get('run_id') or ''),
        'task_id': str(result.get('task_id') or ''),
        'started': bool(result.get('started')),
        'submitted': bool(result.get('submitted')),
        'reason': str(result.get('reason') or ''),
        'schedule_window_qualified': not forced,
    }
    if not start_result['started']:
        state['last_failure_result'] = start_result
        state['last_error'] = start_result['reason'] or 'catalog_update_start_rejected'
        state['retry_needed'] = True
        if forced:
            state.pop('force_request_id', None)
            state.pop('force_requested_at', None)
        audit('arsenal_catalog_update_schedule_failed', **start_result)
        return data
    state['last_started_run_key'] = run_key
    state['last_start_result'] = start_result
    if forced:
        state.pop('force_request_id', None)
        state.pop('force_requested_at', None)
    state.pop('last_error', None)
    state.pop('retry_needed', None)
    # Launch acceptance is not final completion; later ticks still require a
    # finalized run or its active lock. It does clear stale launch failures.
    state.pop('last_failure_result', None)
    audit('arsenal_catalog_update_schedule_started', **start_result)
    return data


def _checked_recently(state: dict[str, Any], now: float, min_interval_seconds: int) -> bool:
    last = float(state.get('last_checked_epoch') or 0)
    return last > 0 and now - last < max(1, int(min_interval_seconds or 1))


def _mark_checked(state: dict[str, Any], now: float) -> str:
    checked_at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
    state['last_checked_epoch'] = now
    state['last_checked_at'] = checked_at
    return checked_at


def configure(
    config: dict[str, Any] | None = None,
    *,
    prompt_fragment_collector: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None,
    memory_service_provider: Callable[[], Any] | None = None,
    arsenal_catalog_service: Any | None = None,
    arsenal_recharge_service: Any | None = None,
    economy_service: Any | None = None,
    farm_service: Any | None = None,
    pocket_palou_service: Any | None = None,
    daily_welfare_service: Any | None = None,
    moderation_service: Any | None = None,
) -> None:
    """Apply the proactive scheduler's single runtime configuration."""
    global _POCKET_PALOU_LEGENDARY_ANNOUNCEMENTS_ENABLED, _PROMPT_FRAGMENT_COLLECTOR, _MEMORY_SERVICE_PROVIDER
    global _ARSENAL_CATALOG_SERVICE, _ARSENAL_RECHARGE_SERVICE, _ECONOMY_SERVICE
    global _FARM_SERVICE, _POCKET_PALOU_SERVICE, _DAILY_WELFARE_SERVICE, _MODERATION_SERVICE
    values = config if isinstance(config, dict) else {}
    _POCKET_PALOU_LEGENDARY_ANNOUNCEMENTS_ENABLED = bool(
        values.get('pocket_palou_legendary_announcements_enabled', True)
    )
    _PROMPT_FRAGMENT_COLLECTOR = prompt_fragment_collector
    _MEMORY_SERVICE_PROVIDER = memory_service_provider
    _ARSENAL_CATALOG_SERVICE = arsenal_catalog_service
    _ARSENAL_RECHARGE_SERVICE = arsenal_recharge_service
    _ECONOMY_SERVICE = economy_service
    _FARM_SERVICE = farm_service
    _POCKET_PALOU_SERVICE = pocket_palou_service
    _DAILY_WELFARE_SERVICE = daily_welfare_service
    _MODERATION_SERVICE = moderation_service


def _arsenal_catalog_service() -> Any:
    service = _ARSENAL_CATALOG_SERVICE
    if service is None:
        raise RuntimeError('arsenal_catalog_service_unavailable')
    return service


def _arsenal_recharge_service() -> Any:
    service = _ARSENAL_RECHARGE_SERVICE
    if service is None:
        raise RuntimeError('arsenal_recharge_service_unavailable')
    return service


def _economy_service() -> Any:
    service = _ECONOMY_SERVICE
    if service is None:
        raise RuntimeError('economy_service_unavailable')
    return service


def _farm_service() -> Any:
    service = _FARM_SERVICE
    if service is None:
        raise RuntimeError('farm_service_unavailable')
    return service


def _pocket_palou_service() -> Any:
    service = _POCKET_PALOU_SERVICE
    if service is None:
        raise RuntimeError('pocket_palou_service_unavailable')
    return service


def _daily_welfare_service() -> Any:
    service = _DAILY_WELFARE_SERVICE
    if service is None:
        raise RuntimeError('daily_welfare_service_unavailable')
    return service


def _moderation_service() -> Any:
    service = _MODERATION_SERVICE
    if service is None:
        raise RuntimeError('moderation_service_unavailable')
    return service


def _run_plugin_maintenance(name: str, operation: Callable[[], Any]) -> dict[str, Any]:
    """Run one plugin-owned maintenance operation without importing its domain."""
    try:
        result = operation()
    except Exception as exc:
        audit('plugin_maintenance_failed', plugin_operation=name, error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        return {'ok': False, 'plugin_operation': name, 'error': f'{exc.__class__.__name__}: {str(exc)[:180]}'}
    if not isinstance(result, dict):
        audit('plugin_maintenance_invalid_result', plugin_operation=name, result_type=type(result).__name__)
        return {'ok': False, 'plugin_operation': name, 'error': 'invalid_plugin_maintenance_result'}
    return dict(result)


def _process_pocket_palou_legendary(data: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    if not _POCKET_PALOU_LEGENDARY_ANNOUNCEMENTS_ENABLED:
        return data
    current = _now() if now is None else float(now)
    state = data.setdefault('pocket_palou_legendary', {})
    if not isinstance(state, dict):
        state = {}
        data['pocket_palou_legendary'] = state
    if _checked_recently(state, current, POCKET_PALOU_LEGENDARY_TICK_SECONDS):
        return data
    try:
        result = _pocket_palou_service().process_legendary_announcement()
    except Exception as exc:
        state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        _mark_checked(state, current)
        audit('pocket_palou_legendary_schedule_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        return data
    state['last_result'] = result
    checked_at = _mark_checked(state, current)
    if int(result.get('sent') or 0) > 0:
        state['last_sent_at'] = checked_at
    return data


def _process_pocket_palou_work(data: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    current = _now() if now is None else float(now)
    state = data.setdefault('pocket_palou_work', {})
    if not isinstance(state, dict):
        state = {}
        data['pocket_palou_work'] = state
    if _checked_recently(state, current, POCKET_PALOU_WORK_TICK_SECONDS):
        return data
    try:
        result = _pocket_palou_service().process_work_completion()
    except Exception as exc:
        state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        _mark_checked(state, current)
        audit('pocket_palou_work_schedule_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        return data
    state['last_result'] = result
    checked_at = _mark_checked(state, current)
    if int(result.get('sent') or 0) > 0:
        state['last_sent_at'] = checked_at
    return data


def _process_farm_crop_reminders(data: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    current = _now() if now is None else float(now)
    state = data.setdefault('farm_crop_reminders', {})
    if not isinstance(state, dict):
        state = {}
        data['farm_crop_reminders'] = state
    if _checked_recently(state, current, FARM_CROP_REMINDER_TICK_SECONDS):
        return data
    try:
        result = _farm_service().process_crop_completion()
    except Exception as exc:
        state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        _mark_checked(state, current)
        audit('farm_crop_reminder_schedule_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        return data
    state['last_result'] = result
    checked_at = _mark_checked(state, current)
    if int(result.get('sent') or 0) > 0:
        state['last_sent_at'] = checked_at
    return data


def _run_triggered_memory_build(item: dict[str, Any]) -> dict[str, Any]:
    subtype = str(item.get('subtype') or item.get('source') or '').strip()
    policy = MEMORY_BUILD_SOURCE_POLICIES.get(subtype, MEMORY_BUILD_SOURCE_POLICIES['active_mention_reply'])
    service = _MEMORY_SERVICE_PROVIDER() if _MEMORY_SERVICE_PROVIDER is not None else None
    if service is None:
        raise RuntimeError('memory_plugin_service_unavailable')
    return service.build_triggered_l2(item=item, policy=policy)


def _string_ids(values: Any) -> list[str]:
    raw_values = values if isinstance(values, list) else []
    out: list[str] = []
    for value in raw_values:
        sid = _numeric_id(value)
        if sid and sid not in out and sid not in BOT_USER_IDS:
            out.append(sid)
    return out


def _mark_l3_build_pending(state: dict[str, Any], *, item: dict[str, Any], result: dict[str, Any], now: float) -> None:
    l2_inserted = int(result.get('l2_inserted') or 0)
    if l2_inserted <= 0:
        return
    l2_result = result.get('l2') if isinstance(result.get('l2'), dict) else {}
    user_ids = _string_ids(l2_result.get('touched_subject_user_ids'))
    group_ids = _string_ids(l2_result.get('touched_group_ids'))
    fallback_uid = _numeric_id(item.get('subject_user_id'))
    fallback_gid = _numeric_id(item.get('group_id'))
    if not user_ids and fallback_uid and fallback_uid not in BOT_USER_IDS:
        user_ids.append(fallback_uid)
    if not group_ids and fallback_gid:
        group_ids.append(fallback_gid)
    pending = state.get('l3_pending') if isinstance(state.get('l3_pending'), dict) else {}
    pending_users = _string_ids(pending.get('user_ids'))
    pending_groups = _string_ids(pending.get('group_ids'))
    for uid in user_ids:
        if uid not in pending_users:
            pending_users.append(uid)
    for gid in group_ids:
        if gid not in pending_groups:
            pending_groups.append(gid)
    pending['user_ids'] = pending_users[:50]
    pending['group_ids'] = pending_groups[:50]
    pending['pending_l2_items'] = int(pending.get('pending_l2_items') or 0) + l2_inserted
    pending['first_pending_at'] = float(pending.get('first_pending_at') or now)
    pending['last_pending_at'] = now
    pending.setdefault('next_due_at', now + L3_BUILD_PENDING_MAX_DELAY_SECONDS)
    state['l3_pending'] = pending


def _process_l3_build_drain(data: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]:
    from qq_agent_service.app.qqma_memory_v2.build_l2_memory import (
        l3_consumer_backlog,
        pending_l3_group_profile_work,
    )

    state = data.get('memory_build') if isinstance(data.get('memory_build'), dict) else {}
    pending = state.get('l3_pending') if isinstance(state.get('l3_pending'), dict) else {}
    ledger = l3_consumer_backlog()
    ledger_pending = ledger.get('pending') if isinstance(ledger.get('pending'), list) else []
    profile_ledger_pending = [
        row for row in ledger_pending
        if isinstance(row, dict) and row.get('consumer') == 'profile_abstractor'
    ]
    saved_user_ids = pending.get('user_ids') if isinstance(pending.get('user_ids'), list) else []
    user_ids = _string_ids([*saved_user_ids, *[
        row.get('subject_user_id')
        for row in profile_ledger_pending
    ]])
    pending_l2_items = max(int(pending.get('pending_l2_items') or 0), sum(
        int(row.get('count') or 0)
        for row in profile_ledger_pending
        if isinstance(row, dict)
    ))
    if pending_l2_items <= 0:
        if pending:
            state.pop('l3_pending', None)
            if state:
                data['memory_build'] = state
            else:
                data.pop('memory_build', None)
        return data, {'skipped': True, 'reason': 'no_l3_pending'}
    next_due_at = float(pending.get('next_due_at') or 0.0)
    if pending_l2_items < L3_BUILD_PENDING_MIN_L2_ITEMS and next_due_at > now:
        return data, {
            'skipped': True,
            'reason': 'l3_pending_not_due',
            'pending_l2_items': pending_l2_items,
            'next_due_at': next_due_at,
        }

    # A bounded exact queue lookup is only needed for a drain that is already
    # due.  More importantly, retries must retain the same due window after a
    # group-only failure instead of being selected again on the next scheduler
    # tick.
    group_work = pending_l3_group_profile_work(
        max_groups=1,
        max_facts_per_group=24,
    )

    from qq_agent_service.app.qqma_memory_v2.build_l3_user_profile import (
        build_l3_group_profiles,
        build_l3_user_profiles_batch,
        refresh_l3_kg_from_l2,
    )

    built_users = 0
    built_groups = 0
    results: dict[str, Any] = {}
    processed_user_ids: list[str] = []
    for _ in range(max(1, L3_BUILD_PENDING_MAX_USERS_PER_DRAIN)):
        if not user_ids:
            break
        processed_user_ids.append(user_ids.pop(0))
    if processed_user_ids:
        user_result = build_l3_user_profiles_batch(
            user_ids=processed_user_ids,
            max_users=L3_BUILD_PENDING_MAX_USERS_PER_DRAIN,
            min_l2_items=1,
            max_l2_items_per_user=24,
            max_llm_calls=1,
            timeout_seconds=120,
            refresh_kg=False,
        )
        if not bool(user_result.get('ok')):
            user_ids = processed_user_ids + user_ids
        else:
            built_users += int(user_result.get('users_built') or 0)
            retry_user_ids = _string_ids(user_result.get('failed_user_ids'))
            if retry_user_ids:
                user_ids = retry_user_ids + user_ids
        results['users'] = user_result

    processed_group_id = ''
    # User and group profiles consume the same profile_abstractor ledger rows.
    # If group work waits for a user-free drain, the user builder clears the
    # ledger first and the saved group queue is never materialized.
    if group_work:
        next_group_work = group_work[0] if isinstance(group_work[0], dict) else {}
        # ``safe_group_id`` is an audit-log redactor.  Runtime queue keys must
        # retain the canonical ID or the constrained builder cannot find its
        # exact L2 facts.
        live_group_ids = _string_ids([next_group_work.get('group_id')])
        processed_group_id = live_group_ids[0] if live_group_ids else ''
        raw_fact_ids = next_group_work.get('fact_ids') if isinstance(next_group_work.get('fact_ids'), list) else []
        required_group_fact_ids = list(dict.fromkeys(str(value).strip() for value in raw_fact_ids if str(value).strip()))
    else:
        required_group_fact_ids = []
    if processed_group_id and required_group_fact_ids:
        try:
            group_result = build_l3_group_profiles(
                group_id=processed_group_id,
                max_groups=1,
                min_l2_items=1,
                max_l2_items_per_group=24,
                max_llm_calls=1,
                timeout_seconds=120,
                refresh_kg=False,
                required_group_fact_ids=required_group_fact_ids,
            )
        except Exception as exc:
            group_result = {
                'ok': False,
                'error_type': exc.__class__.__name__,
                'error_message': str(exc)[:240],
                'groups_built': 0,
            }
            audit(
                'qqma_l3_group_profile_drain_failed',
                group_id=safe_group_id(processed_group_id),
                error_type=exc.__class__.__name__,
                error_message=str(exc)[:240],
            )
        results['group'] = group_result
        built_groups = int(group_result.get('groups_built') or 0)
    l2_kg_result = refresh_l3_kg_from_l2(
        max_items=20,
        only_pending=True,
        mark_processed=True,
        timeout_seconds=300,
    )
    kg_result = {
        'profile_rebuild': {'skipped': True, 'reason': 'daily_full_rebuild_removed'},
        'direct_l2': l2_kg_result,
    }
    pending['user_ids'] = user_ids
    remaining_group_work = pending_l3_group_profile_work(
        max_groups=1,
        max_facts_per_group=24,
    )
    pending['group_ids'] = _string_ids([
        item.get('group_id')
        for item in remaining_group_work
        if isinstance(item, dict)
    ])
    remaining_group_items = sum(
        len(item.get('fact_ids') or [])
        for item in remaining_group_work
        if isinstance(item, dict)
    )
    pending['pending_l2_items'] = max(len(user_ids), remaining_group_items)
    if user_ids or remaining_group_items:
        pending['next_due_at'] = now + L3_BUILD_PENDING_MAX_DELAY_SECONDS
    else:
        pending.pop('next_due_at', None)
        pending.pop('first_pending_at', None)
    pending['last_drain_at'] = now
    state['l3_pending'] = pending
    state['last_l3_result'] = {
        'processed': True,
        'user_ids': processed_user_ids,
        'group_id': processed_group_id,
        'users_built': built_users,
        'groups_built': built_groups,
        'kg': kg_result,
        **results,
    }
    data['memory_build'] = state
    audit(
        'qqma_l3_build_pending_drained',
        user_id=safe_user_id(','.join(processed_user_ids)),
        group_id=safe_group_id(processed_group_id),
        users_built=built_users,
        groups_built=built_groups,
    )
    return data, state['last_l3_result']


def _process_memory_build_drain(data: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]:
    state = data.get('memory_build') if isinstance(data.get('memory_build'), dict) else {}
    queue = state.get('queue') if isinstance(state.get('queue'), dict) else {}
    if not queue:
        if isinstance(data.get('memory_build'), dict):
            state.pop('wake_until_at', None)
            state.pop('next_drain_at', None)
            state['last_result'] = {'skipped': True, 'reason': 'inactive_empty_queue'}
            data['memory_build'] = state
            return data, state['last_result']
        return data, {'skipped': True, 'reason': 'inactive_empty_queue'}
    wake_until_at = float(state.get('wake_until_at') or 0.0)
    if wake_until_at <= now:
        state['last_result'] = {'skipped': True, 'reason': 'inactive_waiting_for_event', 'queued': len(queue)}
        return data, state['last_result']
    next_drain_at = float(state.get('next_drain_at') or 0.0)
    if next_drain_at > now:
        state['last_result'] = {'skipped': True, 'reason': 'waiting_next_drain', 'queued': len(queue), 'next_drain_at': next_drain_at}
        return data, state['last_result']
    if int(state.get('wake_processed_count') or 0) >= MEMORY_BUILD_MAX_PER_WAKE:
        state['last_result'] = {'skipped': True, 'reason': 'wake_work_limit_reached', 'queued': len(queue)}
        state['wake_until_at'] = 0.0
        return data, state['last_result']

    cooldowns = state.get('cooldowns') if isinstance(state.get('cooldowns'), dict) else {}
    selected_key = ''
    selected_item: dict[str, Any] = {}
    blocked_until = 0.0
    for key, raw_item in sorted(queue.items(), key=lambda pair: float((pair[1] if isinstance(pair[1], dict) else {}).get('first_enqueued_at') or 0.0)):
        if not isinstance(raw_item, dict):
            continue
        cooldown_until = float(cooldowns.get(key) or 0.0)
        backoff_until = float(raw_item.get('backoff_until_at') or 0.0)
        until = max(cooldown_until, backoff_until)
        if until > now:
            blocked_until = min(blocked_until or until, until)
            continue
        selected_key = str(key)
        selected_item = dict(raw_item)
        break
    if not selected_key:
        state['wake_until_at'] = 0.0
        state['last_result'] = {'skipped': True, 'reason': 'all_items_blocked', 'queued': len(queue), 'blocked_until_at': blocked_until}
        return data, state['last_result']

    selected_item['attempts'] = int(selected_item.get('attempts') or 0) + 1
    try:
        result = _run_triggered_memory_build(selected_item)
    except Exception as exc:
        selected_item['backoff_until_at'] = now + MEMORY_BUILD_BACKOFF_SECONDS
        selected_item['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        queue[selected_key] = selected_item
        state['next_drain_at'] = now + MEMORY_BUILD_DRAIN_STEP_SECONDS
        history_entry = _memory_build_history_summary(selected_item, None, now=now, error=exc)
        _append_memory_build_history(state, history_entry)
        state['last_result'] = {'processed': False, 'reason': exc.__class__.__name__, 'queued': len(queue), 'history': history_entry}
        audit(
            'qqma_memory_build_triggered_failed',
            group_id=safe_group_id(selected_item.get('group_id', '')),
            user_id=safe_user_id(selected_item.get('subject_user_id', '')),
            error_type=exc.__class__.__name__,
            error_message=str(exc)[:240],
            attempted=history_entry['attempted'],
            succeeded=history_entry['succeeded'],
            parse_failures=history_entry['parse_failures'],
            llm_calls_attempted=history_entry['llm_calls_attempted'],
            llm_calls_succeeded=history_entry['llm_calls_succeeded'],
            llm_parse_failures=history_entry['llm_parse_failures'],
        )
        return data, state['last_result']

    if not bool(result.get('ok')):
        selected_item['backoff_until_at'] = now + MEMORY_BUILD_BACKOFF_SECONDS
        l2_result = result.get('l2') if isinstance(result.get('l2'), dict) else {}
        failure_type = str(l2_result.get('llm_last_error_type') or 'L2BuildFailed')[:80]
        failure_message = str(l2_result.get('llm_last_error_message') or result.get('reason') or 'l2_build_failed')[:180]
        selected_item['last_error'] = f'{failure_type}: {failure_message}'
        queue[selected_key] = selected_item
        state['next_drain_at'] = now + MEMORY_BUILD_DRAIN_STEP_SECONDS
        history_entry = _memory_build_history_summary(selected_item, result, now=now)
        _append_memory_build_history(state, history_entry)
        state['last_result'] = {
            'processed': False,
            'reason': selected_item['last_error'],
            'queued': len(queue),
            'history': history_entry,
        }
        audit(
            'qqma_memory_build_triggered_failed',
            group_id=safe_group_id(selected_item.get('group_id', '')),
            user_id=safe_user_id(selected_item.get('subject_user_id', '')),
            error_type=history_entry['error_type'],
            error_message=history_entry['error_message'],
            attempted=history_entry['attempted'],
            succeeded=history_entry['succeeded'],
            parse_failures=history_entry['parse_failures'],
            llm_calls_attempted=history_entry['llm_calls_attempted'],
            llm_calls_succeeded=history_entry['llm_calls_succeeded'],
            llm_parse_failures=history_entry['llm_parse_failures'],
        )
        return data, state['last_result']

    queue.pop(selected_key, None)
    _mark_l3_build_pending(state, item=selected_item, result=result, now=now)
    cooldowns[selected_key] = now + random.randint(MEMORY_BUILD_COOLDOWN_MIN_SECONDS, MEMORY_BUILD_COOLDOWN_MAX_SECONDS)
    state['cooldowns'] = cooldowns
    state['wake_processed_count'] = int(state.get('wake_processed_count') or 0) + 1
    if queue:
        state['next_drain_at'] = now + MEMORY_BUILD_DRAIN_STEP_SECONDS
    else:
        state.pop('next_drain_at', None)
        state.pop('wake_until_at', None)
        state['wake_processed_count'] = 0
    history_entry = _memory_build_history_summary(selected_item, result, now=now)
    _append_memory_build_history(state, history_entry)
    state['last_result'] = {
        'processed': True,
        'group_id': selected_item.get('group_id'),
        'subject_user_id': selected_item.get('subject_user_id'),
        'l2_inserted': int(result.get('l2_inserted') or 0),
        'l3_result': result.get('l3') if isinstance(result.get('l3'), dict) else {},
        'history': history_entry,
        'queued': len(queue),
    }
    audit(
        'qqma_memory_build_triggered_completed',
        group_id=safe_group_id(selected_item.get('group_id', '')),
        user_id=safe_user_id(selected_item.get('subject_user_id', '')),
        source_kind=history_entry['source_kind'],
        subtype=history_entry['subtype'],
        route_scene=history_entry['route_scene'],
        evidence_count=len(history_entry['evidence_message_ids']),
        l2_inserted=history_entry['l2_inserted'],
        quality_gate_seen=history_entry['quality_gate_seen'],
        quality_gate_accepted=history_entry['quality_gate_accepted'],
        quality_gate_rejected=history_entry['quality_gate_rejected'],
        quality_gate_reject_reasons=history_entry['quality_gate_reject_reasons'],
        attempted=history_entry['attempted'],
        succeeded=history_entry['succeeded'],
        parse_failures=history_entry['parse_failures'],
        llm_calls_attempted=history_entry['llm_calls_attempted'],
        llm_calls_succeeded=history_entry['llm_calls_succeeded'],
        llm_parse_failures=history_entry['llm_parse_failures'],
        llm_memories_seen=history_entry['llm_memories_seen'],
        llm_memories_accepted=history_entry['llm_memories_accepted'],
        llm_memories_rejected=history_entry['llm_memories_rejected'],
        queued=len(queue),
    )
    return data, state['last_result']


def _process_l2_lifecycle_maintenance(data: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]:
    state = data.get('memory_build') if isinstance(data.get('memory_build'), dict) else {}
    lifecycle = state.get('l2_lifecycle') if isinstance(state.get('l2_lifecycle'), dict) else {}
    last_run_at = float(lifecycle.get('last_run_at') or 0.0)
    if not last_run_at:
        return data, {'skipped': True, 'reason': 'l2_lifecycle_not_initialized'}
    if now - last_run_at < L2_LIFECYCLE_MAINTENANCE_INTERVAL_SECONDS:
        return data, {'skipped': True, 'reason': 'l2_lifecycle_not_due'}
    from qq_agent_service.app.qqma_memory_v2.build_l2_memory import run_l2_dream_maintenance
    from qq_agent_service.app.qqma_memory_v2.build_l3_user_profile import (
        refresh_l3_kg_from_l2,
        retire_l3_profile_items_without_active_evidence,
    )

    l2_result = run_l2_dream_maintenance()
    profile_result = retire_l3_profile_items_without_active_evidence()
    kg_result = refresh_l3_kg_from_l2(
        max_items=1,
        only_pending=True,
        mark_processed=True,
        mode='deterministic_debug',
    )
    lifecycle = {
        'last_run_at': now,
        'last_result': {
            'l2': l2_result,
            'profiles': profile_result,
            'kg': kg_result,
        },
    }
    state['l2_lifecycle'] = lifecycle
    data['memory_build'] = state
    return data, lifecycle['last_result']


def _process_memory_reliability_controls(data: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]:
    """Scheduler-owned observability and shadow checks; never mutate production memory."""
    from qq_agent_service.app.qqma_memory_v2 import reliability_controls

    state = data.get('memory_reliability') if isinstance(data.get('memory_reliability'), dict) else {}
    result: dict[str, Any] = {}
    controls = (
        ('daily', MEMORY_RELIABILITY_DAILY_INTERVAL_SECONDS, reliability_controls.collect_daily_audit),
        ('weekly_quality_dry_run', MEMORY_RELIABILITY_WEEKLY_INTERVAL_SECONDS, reliability_controls.run_weekly_quality_dry_run),
        ('monthly_shadow_recovery', MEMORY_RELIABILITY_MONTHLY_INTERVAL_SECONDS, reliability_controls.run_monthly_shadow_recovery),
    )
    for name, interval, runner in controls:
        item = state.get(name) if isinstance(state.get(name), dict) else {}
        last_run_at = float(item.get('last_run_at') or 0.0)
        if not last_run_at and name != 'daily':
            state[name] = {'last_run_at': now, 'last_result': {'skipped': True, 'reason': 'initialized_waiting_for_due'}}
            result[name] = state[name]['last_result']
            continue
        if last_run_at and now - last_run_at < interval:
            result[name] = {'skipped': True, 'reason': 'not_due'}
            continue
        try:
            report = runner(now=now)
            state[name] = {'last_run_at': now, 'last_result': report}
            result[name] = report
            audit('qqma_memory_reliability_control_completed', control=name, run_id=str(report.get('run_id') or ''), warning_count=len(report.get('warnings') or []), report_path=str(report.get('report_path') or ''))
        except Exception as exc:
            result[name] = {'ok': False, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:240]}
            audit('qqma_memory_reliability_control_failed', control=name, error_type=exc.__class__.__name__, error_message=str(exc)[:240])
    data['memory_reliability'] = state
    return data, result


def _process_l2_shadow_recall_drain() -> dict[str, Any]:
    return {'processed': 0, 'failed': 0, 'reason': 'retired_single_model_vector_recall'}

def run_once() -> dict[str, Any]:
    now = _now()
    try:
        memory_service = _MEMORY_SERVICE_PROVIDER() if _MEMORY_SERVICE_PROVIDER is not None else None
        memory_state = 'available' if memory_service is not None else 'disabled'
    except Exception as exc:
        memory_state = 'unavailable'
        audit('proactive_memory_service_unavailable', error_type=exc.__class__.__name__)
    # Batch submission/summarization can take minutes; do not hold the ingress
    # state lock while either external route is running. Merge status updates
    # back by batch_id after reacquiring the lock so new ingress is preserved.
    with _LOCK:
        batch_work = _read_state()
        migrated_pending_deadlines = _normalize_pending_window_deadlines(batch_work)
        newly_sealed = _seal_due_partial_batches(batch_work, now)
        if newly_sealed or migrated_pending_deadlines:
            _write_state(batch_work)
    group_batch_result = _process_group_tick_batches(batch_work, now, claim_sides=True, memory_state=memory_state)
    group_batch_result['sealed_timeout_batches'] = len(newly_sealed)
    group_batch_result['migrated_pending_deadlines'] = migrated_pending_deadlines
    alyx_welfare_result = _run_plugin_maintenance(
        'alyx_daily_welfare.process_due.v1',
        lambda: _daily_welfare_service().process_due(now=now),
    )
    # L2/L3 work can involve model calls and storage maintenance.  Serialize
    # maintenance runs separately, but never make ordinary ingress wait on it.
    with _MAINTENANCE_LOCK:
        with _LOCK:
            maintenance_base = _merge_processed_group_batches(_read_state(), batch_work)
        maintenance_work = copy.deepcopy(maintenance_base)
        if memory_state != 'available':
            memory_build_result = l3_build_result = lifecycle_result = reliability_result = {
                'skipped': True, 'reason': f'memory_service_{memory_state}',
            }
        else:
            maintenance_work, memory_build_result = _process_memory_build_drain(maintenance_work, now)
            if bool(memory_build_result.get('processed')):
                l3_build_result = {'skipped': True, 'reason': 'memory_build_processed_this_tick'}
            else:
                maintenance_work, l3_build_result = _process_l3_build_drain(maintenance_work, now)
            maintenance_work, lifecycle_result = _process_l2_lifecycle_maintenance(maintenance_work, now)
            maintenance_work, reliability_result = _process_memory_reliability_controls(maintenance_work, now)
        l2_shadow_result = _process_l2_shadow_recall_drain()
        recharge_watchdog = _run_plugin_maintenance(
            'arsenal.recharge_watchdog.v1',
            lambda: _arsenal_recharge_service().run_recharge_watchdog(now=now),
        )
        economy_maintenance = _run_plugin_maintenance(
            'economy.weekly_user_asset_tax.v1',
            lambda: _economy_service().run_weekly_user_asset_tax(),
        )
        with _LOCK:
            data = _merge_processed_group_batches(_read_state(), batch_work)
            data = _merge_maintenance_state(maintenance_base, maintenance_work, data)
            data.pop('followups', None)
            data.pop('activity', None)
            data.pop('groups', None)
            data = _process_arsenal_catalog_update(data, now)
            data = _process_farm_crop_reminders(data)
            data = _process_pocket_palou_work(data)
            data = _process_pocket_palou_legendary(data)
            data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
            _write_state(data)
    return {
        'group_tick_batches': group_batch_result,
        'alyx_daily_welfare': alyx_welfare_result,
        'memory_build': memory_build_result,
        'l3_build': l3_build_result,
        'l2_lifecycle': lifecycle_result,
        'memory_reliability': reliability_result,
        'l2_shadow_recall': l2_shadow_result,
        **recharge_watchdog,
        'plugin_maintenance': {
            'arsenal_recharge_watchdog': recharge_watchdog,
            'economy_weekly_user_asset_tax': economy_maintenance,
        },
    }


def _loop() -> None:
    audit('qqma_proactive_scheduler_started')
    while not _STOP.is_set():
        try:
            run_once()
        except Exception as exc:
            audit('qqma_proactive_scheduler_tick_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        _WAKE.wait(TICK_SECONDS)
        _WAKE.clear()
    audit('qqma_proactive_scheduler_stopped')


def start() -> None:
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, name='qqma-proactive-scheduler', daemon=True)
    _THREAD.start()


def stop(timeout_seconds: float = 3.0) -> None:
    _STOP.set()
    _WAKE.set()
    thread = _THREAD
    if thread and thread.is_alive():
        thread.join(timeout=max(0.1, float(timeout_seconds or 0.1)))
