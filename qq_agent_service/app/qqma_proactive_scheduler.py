from __future__ import annotations

import json
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from qq_agent_service.app.config_service import get_qqmanager_memory_root
from qq_agent_service.app.group_recent_context_service import get_group_recent_context
from qq_agent_service.app.model_backend import generate_reply as generate_model_reply

SERVICE_ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = SERVICE_ROOT / 'state' / 'qqma_proactive_scheduler.json'
_LOCK = threading.RLock()
_STOP = threading.Event()
_WAKE = threading.Event()
_THREAD: threading.Thread | None = None

TOPIC_PROBE_MIN_SECONDS = 600
TOPIC_PROBE_MAX_SECONDS = 1800
USER_FOLLOWUP_SECONDS = 180
TICK_SECONDS = 15
TOPIC_RECENT_WINDOW_SECONDS = 1800
USER_FOLLOWUP_MAX_AGE_SECONDS = 1800
PROACTIVE_TOPIC_ACTION_WEIGHTS = {
    'continue_topic': 1,
    'new_topic': 1,
    'poke': 1,
    'no_reply': 1,
}

_TOPIC_TASK = 'group_proactive_topic'
_FOLLOWUP_TASK = 'group_user_followup'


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


def _followup_key(group_id: str, user_id: str) -> str:
    return f'{_safe_id(group_id)}:{_safe_id(user_id)}'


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


def _latest_user_text_from_recent_context(recent_ctx: dict[str, Any], user_id: str) -> str:
    target_uid = _safe_id(user_id)
    if not target_uid:
        return ''
    entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    for item in reversed(entries):
        if not isinstance(item, dict):
            continue
        if str(item.get('role') or '').strip() != 'user':
            continue
        if _safe_id(item.get('user_id')) != target_uid:
            continue
        text = str(item.get('text') or '').strip()
        if text:
            return preview_text(text, 500)
    return ''


def _latest_user_message_id_from_recent_context(recent_ctx: dict[str, Any], user_id: str) -> str:
    target_uid = _safe_id(user_id)
    if not target_uid:
        return ''
    entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    for item in reversed(entries):
        if not isinstance(item, dict):
            continue
        if str(item.get('role') or '').strip() != 'user':
            continue
        if _safe_id(item.get('user_id')) != target_uid:
            continue
        mid = str(item.get('message_id') or item.get('inbound_message_id') or '').strip()
        if mid.isdigit():
            return mid
    return ''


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
        'QQA 主动找话题 tick：请阅读近期群上下文，判断是否有一个还没有自然收口的话题值得 Alyx 继续追问、扩展或轻轻接话。'
        '本任务只允许使用 30 分钟内的群消息；超过 30 分钟的上下文不会由 QQA 发送给你。'
        '如果选择继续某个 user_id 的发言，回复 JSON 的 user_id 必须填该 QQ user_id，运行层会引用该用户最新群消息发送，不会 @ 用户；'
        '如果是自己新开一个不针对特定用户的话题，user_id 留空。'
        '按当前群聊上下文选择最自然的一个动作；接旧话题或开新话题自然合适时优先做话题动作，在没有合适的接旧话题、开新话题操作时，在 POKE 和 NO_REPLY 两者间随机选择。若选择 poke，只能从 poke_candidates 里选一个 user_id，固定 JSON 的 user_id 填该用户，reply 必须精确写 POKE；运行层只发送 NapCat 拍一拍，不发送文字。'
        'preferred_poke_user_id 只是在已经决定 POKE 后的候选人建议，最后发言用户权重更高；如果没有明显理由换人，可使用它，但其他 poke_candidates 仍可选。'
        f'action_weights: {json.dumps(PROACTIVE_TOPIC_ACTION_WEIGHTS, ensure_ascii=False, sort_keys=True)}。'
        '每次只能选择一个动作：接旧话题、开新话题、POKE、NO_REPLY，不能同时做多个。没有合适话题且随机选择 NO_REPLY、没有可拍一拍候选、或群里气氛不需要 Alyx 插话时，reply 必须是 NO_REPLY。'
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
            'decision_mode': 'reply_poke_or_silent',
            'allowed_actions': ['continue_topic', 'new_topic', 'poke', 'no_reply'],
            'action_weights': dict(PROACTIVE_TOPIC_ACTION_WEIGHTS),
            'poke_candidates': poke_candidates,
            'preferred_poke_user_id': preferred_poke_user_id,
            'latest_poke_user_id': latest_poke_user_id,
            'poke_rule': 'choose the most natural single action from context; when no continue_topic or new_topic action fits, randomly choose between POKE and NO_REPLY; if choosing POKE, prefer preferred_poke_user_id unless context suggests another candidate; set reply exactly to POKE and user_id to one user from poke_candidates; QQA sends only NapCat send_poke, no text',
            'quote_rule': 'when replying to a user-specific prior message, set JSON user_id to that QQ user_id so QQA can quote that user latest group message without an at segment',
            'silence_token': 'NO_REPLY',
        },
        'reply_delivery': {
            'proactive_group_topic': True,
            'allow_poke': True,
            'poke_user_ids': poke_candidates,
            'mention_sender': False,
            'mention_user_ids': [],
            'mention_from_metadata_user_id': False,
            'quote_from_metadata_user_id': True,
        },
    }


def _followup_payload(item: dict[str, Any], recent_ctx: dict[str, Any]) -> dict[str, Any]:
    group_id = _safe_id(item.get('group_id'))
    user_id = _safe_id(item.get('user_id'))
    scheduled_text = str(item.get('current_text') or '').strip()
    latest_user_text = _latest_user_text_from_recent_context(recent_ctx, user_id)
    latest_user_message_id = _latest_user_message_id_from_recent_context(recent_ctx, user_id)
    current_text = latest_user_text or scheduled_text
    message = (
        'QQA 180 秒跟进检查：该用户刚刚通过主路径和 Alyx 对话，之后 180 秒内没有继续说话。'
        '请结合该用户最后一条发言、近期群上下文和用户画像判断是否需要追问/补一句。'
        '如果需要，回复必须面向该用户，运行层会强制 @ 该用户；如果不需要，reply 必须是 NO_REPLY。'
        f'\n\n目标 user_id: {user_id}'
        f'\n该用户最后一条发言: {current_text}'
    )
    speaker = item.get('current_speaker') if isinstance(item.get('current_speaker'), dict) else {}
    return {
        'task_type': _FOLLOWUP_TASK,
        'content': message,
        'raw_content': message,
        'current_user_message': message,
        'message_id': f'proactive-followup-{group_id}-{user_id}-{int(_now() * 1000)}',
        'current_speaker': speaker,
        'user': {'user_id': user_id, 'role': 'user'},
        'group': {'group_id': group_id, 'allowed': True},
        'group_recent_context': recent_ctx,
        'group_user_followup': {
            'decision_mode': 'follow_up_or_silent',
            'target_user_id': user_id,
            'original_message_id': str(item.get('message_id') or ''),
            'latest_user_message_id': latest_user_message_id,
            'scheduled_main_path_text': scheduled_text,
            'latest_user_text': current_text,
            'silence_token': 'NO_REPLY',
        },
        'reply_delivery': {
            'proactive_user_followup': True,
            'mention_sender': True,
            'mention_user_ids': [user_id],
        },
    }


def record_group_activity(*, group_id: str | None, user_id: str | None, message_id: str = '', text: str = '') -> None:
    gid = _safe_id(group_id)
    uid = _safe_id(user_id)
    if not gid or not uid:
        return
    now = _now()
    with _LOCK:
        data = _read_state()
        groups = data.setdefault('groups', {})
        group = groups.setdefault(gid, {})
        group.setdefault('next_topic_probe_at', _next_topic_due(now))
        activity = data.setdefault('activity', {})
        activity[_followup_key(gid, uid)] = {
            'group_id': gid,
            'user_id': uid,
            'message_id': str(message_id or ''),
            'text_preview': preview_text(text, 160),
            'last_message_at': now,
        }
        _write_state(data)
    _WAKE.set()


def schedule_user_followup_after_main_path(
    *,
    group_id: str | None,
    user_id: str | None,
    message_id: str = '',
    current_text: str = '',
    current_speaker: dict[str, Any] | None = None,
) -> None:
    gid = _safe_id(group_id)
    uid = _safe_id(user_id)
    if not gid or not uid or not str(current_text or '').strip():
        return
    now = _now()
    key = _followup_key(gid, uid)
    with _LOCK:
        data = _read_state()
        data.setdefault('followups', {})[key] = {
            'group_id': gid,
            'user_id': uid,
            'message_id': str(message_id or ''),
            'current_text': preview_text(current_text, 500),
            'current_speaker': current_speaker if isinstance(current_speaker, dict) else {},
            'scheduled_at': now,
            'due_at': now + USER_FOLLOWUP_SECONDS,
            'expires_at': now + USER_FOLLOWUP_MAX_AGE_SECONDS,
        }
        data.setdefault('activity', {})[key] = {
            'group_id': gid,
            'user_id': uid,
            'message_id': str(message_id or ''),
            'text_preview': preview_text(current_text, 160),
            'last_message_at': now,
        }
        data.setdefault('groups', {}).setdefault(gid, {}).setdefault('next_topic_probe_at', _next_topic_due(now))
        _write_state(data)
    audit('qqma_user_followup_scheduled', group_id=safe_group_id(gid), user_id=safe_user_id(uid), message_id=str(message_id or ''), due_in_seconds=USER_FOLLOWUP_SECONDS)
    _WAKE.set()


def _process_due_followups(data: dict[str, Any], now: float) -> tuple[dict[str, Any], int]:
    followups = data.get('followups') if isinstance(data.get('followups'), dict) else {}
    activity = data.get('activity') if isinstance(data.get('activity'), dict) else {}
    due_items = [(key, item) for key, item in followups.items() if isinstance(item, dict) and float(item.get('due_at') or 0) <= now]
    submitted = 0
    for key, item in due_items:
        act = activity.get(key) if isinstance(activity.get(key), dict) else {}
        if float(act.get('last_message_at') or 0) > float(item.get('scheduled_at') or 0):
            followups.pop(key, None)
            audit('qqma_user_followup_cancelled_user_continued', group_id=safe_group_id(item.get('group_id', '')), user_id=safe_user_id(item.get('user_id', '')), message_id=str(item.get('message_id') or ''))
            continue
        scheduled_at = float(item.get('scheduled_at') or 0)
        expires_at = float(item.get('expires_at') or 0) or (scheduled_at + USER_FOLLOWUP_MAX_AGE_SECONDS)
        if not scheduled_at or now > expires_at or now - scheduled_at > USER_FOLLOWUP_MAX_AGE_SECONDS:
            followups.pop(key, None)
            audit('qqma_user_followup_expired_no_submit', group_id=safe_group_id(item.get('group_id', '')), user_id=safe_user_id(item.get('user_id', '')), message_id=str(item.get('message_id') or ''), age_seconds=int(now - scheduled_at) if scheduled_at else 0, max_age_seconds=USER_FOLLOWUP_MAX_AGE_SECONDS)
            continue
        gid = _safe_id(item.get('group_id'))
        recent_ctx = get_group_recent_context(gid, limit=16)
        ret = _submit_payload(_followup_payload(item, recent_ctx), source='qqma_user_followup_180s')
        submitted += 1 if ret.get('submitted') else 0
        followups.pop(key, None)
    data['followups'] = followups
    return data, submitted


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
        if len(user_entries) < 2:
            item['next_topic_probe_at'] = _next_topic_due(now)
            audit('qqma_group_topic_probe_skipped_no_recent_context', group_id=safe_group_id(gid), entries=len(entries), user_entries=len(user_entries), recent_window_seconds=TOPIC_RECENT_WINDOW_SECONDS)
            continue
        ret = _submit_payload(_topic_payload(gid, recent_ctx), source='qqma_group_topic_probe')
        submitted += 1 if ret.get('submitted') else 0
        item['last_topic_probe_at'] = now
        item['next_topic_probe_at'] = _next_topic_due(now)
    data['groups'] = groups
    return data, submitted


def run_once() -> dict[str, Any]:
    now = _now()
    with _LOCK:
        data = _read_state()
        data, followups = _process_due_followups(data, now)
        data, topics = _process_due_topic_probes(data, now)
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
        _write_state(data)
    return {'followups_submitted': followups, 'topic_probes_submitted': topics}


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
