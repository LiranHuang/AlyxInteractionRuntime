from __future__ import annotations

import json
import random
import hashlib
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from qq_agent_service.app.audit_logger import audit, safe_group_id, safe_user_id
from qq_agent_service.app.config_service import get_qqmanager_memory_root
from qq_agent_service.app.group_recent_context_service import get_group_recent_context
from qq_agent_service.app.model_backend import generate_reply as generate_model_reply
from qq_agent_service.app import qqma_recharge_watchdog
from qq_agent_service.app import merit_economy
from qq_agent_service.app import memory_offline_organizer
from qq_agent_service.app import arsenal_catalog_update_flow

SERVICE_ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = SERVICE_ROOT / 'state' / 'qqma_proactive_scheduler.json'
_LOCK = threading.RLock()
_STOP = threading.Event()
_WAKE = threading.Event()
_THREAD: threading.Thread | None = None

TOPIC_PROBE_MIN_SECONDS = 900
TOPIC_PROBE_MAX_SECONDS = 1800
TICK_SECONDS = 15
TOPIC_RECENT_WINDOW_SECONDS = 1800
ARSENAL_CATALOG_UPDATE_HOUR = 17
ARSENAL_CATALOG_UPDATE_WEEKDAYS = {0, 2, 4}
BEIJING_TZ = ZoneInfo('Asia/Shanghai')
PROACTIVE_TOPIC_ACTION_WEIGHTS = {
    'continue_topic': 1,
    'new_topic': 1,
    'poke': 1,
    'no_reply': 1,
}
_TOPIC_TASK = 'group_proactive_topic'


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


def _safe_id(value: str | int | None) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _group_ids_from_recent_context() -> list[str]:
    root = get_qqmanager_memory_root() / 'group_recent_context'
    if not root.exists():
        return []
    out: list[str] = []
    for path in sorted(root.glob('*.md')):
        gid = _safe_id(path.stem)
        if gid and gid not in out:
            out.append(gid)
    return out


def _next_topic_due(now: float | None = None) -> float:
    base = _now() if now is None else float(now)
    return base + random.randint(TOPIC_PROBE_MIN_SECONDS, TOPIC_PROBE_MAX_SECONDS)


def _compact_recent_lines(entries: list[dict[str, Any]], *, limit: int = 12) -> str:
    rows: list[str] = []
    for item in list(entries or [])[-limit:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get('role') or '').strip()
        uid = str(item.get('user_id') or '').strip()
        text = ' '.join(str(item.get('text') or '').split())
        if not text:
            continue
        rows.append(f'- {role} user_id={uid}: {text}')
    return '\n'.join(rows) if rows else '- none'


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


def _latest_user_context_marker(recent_ctx: dict[str, Any]) -> str:
    entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    for item in reversed(entries):
        if not isinstance(item, dict):
            continue
        if str(item.get('role') or '').strip() != 'user':
            continue
        message_id = str(item.get('message_id') or '').strip()
        if message_id:
            return f'message:{message_id}'
        raw = json.dumps(
            {
                'ts': str(item.get('ts') or ''),
                'user_id': str(item.get('user_id') or ''),
                'text': str(item.get('text') or ''),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return 'entry:' + hashlib.sha1(raw.encode('utf-8')).hexdigest()
    return ''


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


def _entry_timestamp_seconds(item: dict[str, Any]) -> float:
    raw = str((item or {}).get('ts') or '').strip()
    if not raw:
        return 0.0
    try:
        parsed = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except Exception:
        return 0.0


def _topic_recent_context_within_window(recent_ctx: dict[str, Any], *, now: float, window_seconds: int = TOPIC_RECENT_WINDOW_SECONDS) -> dict[str, Any]:
    ctx = dict(recent_ctx or {})
    entries = ctx.get('entries') if isinstance(ctx.get('entries'), list) else []
    cutoff = float(now) - max(1, int(window_seconds or TOPIC_RECENT_WINDOW_SECONDS))
    kept = [
        item for item in entries
        if isinstance(item, dict) and _entry_timestamp_seconds(item) >= cutoff
    ]
    ctx['entries'] = kept
    ctx['recent_window_seconds'] = int(window_seconds or TOPIC_RECENT_WINDOW_SECONDS)
    ctx['recent_window_filtered'] = True
    return ctx


def _submit_payload(payload: dict[str, Any], *, source: str) -> dict[str, Any]:
    try:
        result = generate_model_reply(payload, timeout_seconds=30)
        ret = result if isinstance(result, dict) else {}
        audit(
            'qqma_proactive_submitted',
            source=source,
            task_type=str(payload.get('task_type') or ''),
            group_id=safe_group_id(((payload.get('group') or {}) if isinstance(payload.get('group'), dict) else {}).get('group_id', '')),
            user_id=safe_user_id(((payload.get('user') or {}) if isinstance(payload.get('user'), dict) else {}).get('user_id', '')),
            reply_suppressed=bool(ret.get('reply_suppressed', False)),
            session_key=str(ret.get('session_key') or ''),
            run_id=str(ret.get('run_id') or ''),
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
    message = (
        'QQA 主动找话题 tick：仅基于 30 分钟内的群消息/上下文选择一个动作。'
        '一级三选一：话题动作 / POKE / NO_REPLY。'
        '若选话题动作，再二选一：接旧话题时 user_id 必须填对应 QQ user_id，message_id 必须填回复内容实际回答的那条源群消息 message_id，不要默认填最近一条附和/补充消息；开新话题 user_id 和 message_id 留空。'
        '若选 POKE，user_id 必须来自 poke_candidates，reply 必须精确写 POKE。'
        'preferred_poke_user_id 仅为已选 POKE 后的建议，不限制其他候选。'
        '每次只能选择一个动作；优先静默只观察群动态，非必要不回复，reply 必须是 NO_REPLY。'
        f'\npoke_candidates: {poke_candidate_text}'
        f'\npreferred_poke_user_id: {preferred_poke_user_id or "none"}'
    )
    return {
        'task_type': _TOPIC_TASK,
        'content': message,
        'raw_content': message,
        'current_user_message': message,
        'message_id': f'proactive-topic-{group_id}-{int(_now() * 1000)}',
        'user': {'user_id': '', 'role': 'system'},
        'group': {'group_id': group_id, 'allowed': True},
        'group_recent_context': recent_ctx,
        'group_proactive_topic': {
            'decision_mode': 'topic_poke_or_silent_then_topic_subtype',
            'allowed_actions': ['continue_topic', 'new_topic', 'poke', 'no_reply'],
            'action_weights': dict(PROACTIVE_TOPIC_ACTION_WEIGHTS),
            'poke_candidates': poke_candidates,
            'preferred_poke_user_id': preferred_poke_user_id,
            'latest_poke_user_id': latest_poke_user_id,
            'poke_rule': 'choose one top-level action from topic_action, POKE, and NO_REPLY; if choosing topic_action, then choose continue_topic or new_topic; if choosing POKE, prefer preferred_poke_user_id unless context suggests another candidate; set reply exactly to POKE and user_id to one user from poke_candidates; QQA sends only NapCat send_poke, no text',
            'quote_rule': 'when replying to a user-specific prior message, set JSON message_id to the exact source group message_id that the reply actually answers, not merely the newest follow-up/echo in the same topic; set user_id to that QQ user_id so QQA can quote that message without an at segment',
            'silence_token': 'NO_REPLY',
        },
        'reply_delivery': {
            'proactive_group_topic': True,
            'allow_poke': True,
            'poke_user_ids': poke_candidates,
            'mention_sender': False,
            'mention_user_ids': [],
            'mention_from_metadata_user_id': False,
            'quote_from_metadata_message_id': True,
        },
    }


def record_group_activity(*, group_id: str | None, user_id: str | None, message_id: str = '', text: str = '') -> None:
    gid = _safe_id(group_id)
    if not gid:
        return
    now = _now()
    with _LOCK:
        data = _read_state()
        groups = data.setdefault('groups', {})
        group = groups.setdefault(gid, {})
        group.setdefault('next_topic_probe_at', _next_topic_due(now))
        _write_state(data)
    _WAKE.set()


def _process_due_topic_probes(data: dict[str, Any], now: float) -> tuple[dict[str, Any], int]:
    groups = data.setdefault('groups', {})
    for gid in _group_ids_from_recent_context():
        groups.setdefault(gid, {}).setdefault('next_topic_probe_at', _next_topic_due(now))
    submitted = 0
    for gid, item in list(groups.items()):
        if not isinstance(item, dict):
            item = {}
            groups[gid] = item
        due_at = float(item.get('next_topic_probe_at') or 0)
        if due_at > now:
            continue
        recent_ctx = get_group_recent_context(gid, limit=16)
        recent_ctx = _topic_recent_context_within_window(recent_ctx, now=now)
        entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
        user_entries = [x for x in entries if isinstance(x, dict) and str(x.get('role') or '') == 'user']
        if len(user_entries) < 1:
            item['next_topic_probe_at'] = _next_topic_due(now)
            audit('qqma_group_topic_probe_skipped_no_recent_context', group_id=safe_group_id(gid), entries=len(entries), user_entries=len(user_entries), recent_window_seconds=TOPIC_RECENT_WINDOW_SECONDS)
            continue
        latest_marker = _latest_user_context_marker(recent_ctx)
        if latest_marker and str(item.get('last_topic_probe_activity_marker') or '') == latest_marker:
            item['next_topic_probe_at'] = _next_topic_due(now)
            audit('qqma_group_topic_probe_skipped_no_new_group_message', group_id=safe_group_id(gid), activity_marker=latest_marker, entries=len(entries), user_entries=len(user_entries))
            continue
        ret = _submit_payload(_topic_payload(gid, recent_ctx), source='qqma_group_topic_probe')
        submitted += 1 if ret.get('submitted') else 0
        item['last_topic_probe_at'] = now
        if ret.get('submitted') and latest_marker:
            item['last_topic_probe_activity_marker'] = latest_marker
        item['next_topic_probe_at'] = _next_topic_due(now)
    data['groups'] = groups
    return data, submitted


def _process_weekly_user_asset_tax(data: dict[str, Any]) -> dict[str, Any]:
    state = data.setdefault('weekly_user_asset_tax', {})
    if not isinstance(state, dict):
        state = {}
        data['weekly_user_asset_tax'] = state
    week_id = merit_economy.current_user_asset_tax_week_id()
    if str(state.get('last_completed_week_id') or '') == week_id:
        return data
    try:
        result = merit_economy.settle_weekly_user_asset_tax(week_id)
        if result.get('ok'):
            state['last_completed_week_id'] = week_id
            state['last_result'] = {
                'week_id': week_id,
                'already_settled': bool(result.get('already_settled')),
                'taxed_count': int(result.get('taxed_count') or 0),
                'skipped_count': int(result.get('skipped_count') or 0),
                'total_tax': int(result.get('total_tax') or 0),
            }
        else:
            state['last_error'] = str(result.get('reason') or 'unknown')[:200]
    except Exception as exc:
        state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        audit('weekly_user_asset_tax_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
    return data


def _process_arsenal_catalog_update(data: dict[str, Any], now: float) -> dict[str, Any]:
    state = data.setdefault('arsenal_catalog_update', {})
    if not isinstance(state, dict):
        state = {}
        data['arsenal_catalog_update'] = state
    dt = datetime.fromtimestamp(now, BEIJING_TZ)
    if dt.weekday() not in ARSENAL_CATALOG_UPDATE_WEEKDAYS or dt.hour != ARSENAL_CATALOG_UPDATE_HOUR:
        return data
    run_key = dt.strftime('%Y-%m-%dT17')
    if str(state.get('last_started_run_key') or '') == run_key:
        return data
    try:
        result = arsenal_catalog_update_flow.start_catalog_update()
    except Exception as exc:
        state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        audit('arsenal_catalog_update_schedule_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        return data
    state['last_started_run_key'] = run_key
    state['last_start_result'] = {
        'run_id': str(result.get('run_id') or ''),
        'task_id': str(result.get('task_id') or ''),
        'started': bool(result.get('started')),
        'submitted': bool(result.get('submitted')),
        'reason': str(result.get('reason') or ''),
    }
    audit('arsenal_catalog_update_schedule_started', **state['last_start_result'])
    return data


def run_once() -> dict[str, Any]:
    now = _now()
    with _LOCK:
        data = _read_state()
        data.pop('followups', None)
        data.pop('activity', None)
        data, topics = _process_due_topic_probes(data, now)
        recharge_watchdog = qqma_recharge_watchdog.run_once(now=now)
        memory_offline = memory_offline_organizer.run_once(now=now)
        data = _process_weekly_user_asset_tax(data)
        data = _process_arsenal_catalog_update(data, now)
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
        _write_state(data)
    return {'topic_probes_submitted': topics, 'memory_offline': memory_offline, **recharge_watchdog}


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
