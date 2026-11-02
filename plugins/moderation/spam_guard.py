from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from alyx_interaction_runtime.app.acl import is_deputy_or_above
from alyx_interaction_runtime.app.audit_logger import audit as audit_event, preview_text, safe_group_id, safe_user_id
from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
from alyx_interaction_runtime.app.outbound_service import send_group_text
from alyx_interaction_runtime.app.qqbot_transport import message_transport
from alyx_interaction_runtime.app.config_service import get_state_root

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_PATH = get_state_root() / 'spam_guard.json'

HIGH_FREQUENCY_WINDOW_SECONDS = 10
HIGH_FREQUENCY_MESSAGE_COUNT = 6
REPEAT_WINDOW_SECONDS = 30
REPEAT_MESSAGE_COUNT = 5
WARN_GRACE_SECONDS = 120
MUTE_SECONDS = 5 * 60
STATE_RETENTION_SECONDS = 10 * 60

_LOCK = threading.Lock()
WarningSender = Callable[[str, str, str, dict[str, Any]], dict[str, Any]]
MuteExecutor = Callable[[str, str, int, dict[str, Any]], dict[str, Any]]
AuditFunc = Callable[..., None]


def _empty_state() -> dict[str, Any]:
    return {'version': 1, 'buckets': {}}


def _load_state() -> dict[str, Any]:
    try:
        if not STATE_PATH.exists():
            return _empty_state()
        data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return _empty_state()
        data.setdefault('version', 1)
        data.setdefault('buckets', {})
        if not isinstance(data.get('buckets'), dict):
            data['buckets'] = {}
        return data
    except Exception:
        return _empty_state()


def _save_state(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(STATE_PATH)


def _bucket_key(group_id: str, user_id: str) -> str:
    return f'g:{str(group_id or "").strip()}:u:{str(user_id or "").strip()}'


def _normalize_content(text: str, message_segments: list[dict[str, Any]] | None = None) -> str:
    cleaned = re.sub(r'\s+', ' ', str(text or '')).strip().lower()
    if cleaned:
        return cleaned[:500]
    tokens: list[str] = []
    for seg in message_segments or []:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get('type') or '').strip().lower()
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        if seg_type == 'image':
            tokens.append('[image]' + str(data.get('file') or data.get('url') or '')[:80])
        elif seg_type == 'face':
            tokens.append('[face]' + str(data.get('id') or ''))
        elif seg_type == 'text':
            t = re.sub(r'\s+', ' ', str(data.get('text') or '')).strip().lower()
            if t:
                tokens.append(t[:120])
        elif seg_type:
            tokens.append(f'[{seg_type}]')
    return ' '.join(tokens).strip()[:500]


def _content_hash(normalized: str) -> str:
    return hashlib.sha256(str(normalized or '').encode('utf-8')).hexdigest()[:24]


def _is_exempt(user_id: str, sender_role: str, self_id: str) -> tuple[bool, str]:
    uid = str(user_id or '').strip()
    if not uid:
        return True, 'missing_user_id'
    if str(self_id or '').strip() and uid == str(self_id or '').strip():
        return True, 'self_message'
    role = str(sender_role or '').strip().lower()
    if role in {'owner', 'admin', 'administrator'}:
        return True, f'group_role:{role}'
    try:
        if is_deputy_or_above(uid):
            return True, 'acl_deputy_or_above'
    except Exception:
        pass
    return False, ''


def _prune_bucket(bucket: dict[str, Any], now: float) -> None:
    cutoff = float(now) - STATE_RETENTION_SECONDS
    events = bucket.get('events') if isinstance(bucket.get('events'), list) else []
    bucket['events'] = [e for e in events if isinstance(e, dict) and float(e.get('ts') or 0) >= cutoff]
    if float(bucket.get('warned_until') or 0) < now:
        bucket['warned_until'] = 0
    if float(bucket.get('muted_until') or 0) < now:
        bucket['muted_until'] = 0


def _prune_state(data: dict[str, Any], now: float) -> None:
    buckets = data.get('buckets') if isinstance(data.get('buckets'), dict) else {}
    stale: list[str] = []
    for key, bucket in buckets.items():
        if not isinstance(bucket, dict):
            stale.append(str(key))
            continue
        _prune_bucket(bucket, now)
        events = bucket.get('events') if isinstance(bucket.get('events'), list) else []
        if not events and not bucket.get('warned_until') and not bucket.get('muted_until'):
            stale.append(str(key))
    for key in stale:
        buckets.pop(key, None)
    data['buckets'] = buckets


def _detect_violation(events: list[dict[str, Any]], now: float, content_hash: str) -> tuple[str, dict[str, Any]]:
    high_events = [e for e in events if float(e.get('ts') or 0) >= now - HIGH_FREQUENCY_WINDOW_SECONDS]
    if len(high_events) >= HIGH_FREQUENCY_MESSAGE_COUNT:
        return 'high_frequency', {'window_seconds': HIGH_FREQUENCY_WINDOW_SECONDS, 'count': len(high_events), 'threshold': HIGH_FREQUENCY_MESSAGE_COUNT}
    if content_hash:
        repeat_events = [e for e in events if float(e.get('ts') or 0) >= now - REPEAT_WINDOW_SECONDS and str(e.get('hash') or '') == content_hash]
        if len(repeat_events) >= REPEAT_MESSAGE_COUNT:
            return 'repeat_message', {'window_seconds': REPEAT_WINDOW_SECONDS, 'count': len(repeat_events), 'threshold': REPEAT_MESSAGE_COUNT}
    return '', {}


def _warning_text(reason: str, details: dict[str, Any]) -> str:
    reason_text = '短时间高频发言' if reason == 'high_frequency' else '重复发送相同内容'
    return f'检测到{reason_text}，请放慢发送频率；继续刷屏将被禁言 {MUTE_SECONDS // 60} 分钟。'


def _mute_text(reason: str) -> str:
    reason_text = '高频发言' if reason == 'high_frequency' else '重复刷屏'
    return f'已因持续{reason_text}禁言 {MUTE_SECONDS // 60} 分钟。'


def _send_warning_default(group_id: str, user_id: str, text: str, context: dict[str, Any]) -> dict[str, Any]:
    return send_group_text(
        group_id,
        text,
        source='spam_guard_warning',
        context=context,
        mention_user_ids=[user_id],
        dedupe_ttl_seconds=5,
    )


def _mute_user_default(group_id: str, user_id: str, duration_seconds: int, context: dict[str, Any]) -> dict[str, Any]:
    _transport_name, client = message_transport(
        group_id,
        is_group=True,
        snowluma_client=get_snowluma_client(),
    )
    return client.set_group_ban(group_id, user_id, duration_seconds)


def check_and_apply_group_spam_guard(
    *,
    group_id: str,
    user_id: str,
    text: str,
    message_id: str = '',
    message_segments: list[dict[str, Any]] | None = None,
    sender_role: str = '',
    self_id: str = '',
    now: float | None = None,
    dry_run: bool = False,
    send_warning: WarningSender | None = None,
    mute_user: MuteExecutor | None = None,
    audit_func: AuditFunc | None = None,
) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    ts = float(time.time() if now is None else now)
    audit_call = audit_func or audit_event
    warning_sender = send_warning or _send_warning_default
    mute_executor = mute_user or _mute_user_default

    if not gid or not uid:
        return {'handled': False, 'action': 'allow', 'exempt': True, 'reason': 'missing_group_or_user'}
    exempt, exempt_reason = _is_exempt(uid, sender_role, self_id)
    if exempt:
        return {'handled': False, 'action': 'allow', 'exempt': True, 'reason': exempt_reason}

    normalized = _normalize_content(text, message_segments)
    content_hash = _content_hash(normalized) if normalized else ''
    key = _bucket_key(gid, uid)
    decision: dict[str, Any]
    with _LOCK:
        data = _load_state()
        _prune_state(data, ts)
        buckets = data.setdefault('buckets', {})
        bucket = buckets.setdefault(key, {'events': [], 'warned_until': 0, 'muted_until': 0})
        if not isinstance(bucket, dict):
            bucket = {'events': [], 'warned_until': 0, 'muted_until': 0}
            buckets[key] = bucket
        _prune_bucket(bucket, ts)
        if float(bucket.get('muted_until') or 0) > ts:
            _save_state(data)
            return {'handled': True, 'action': 'muted_active', 'exempt': False, 'reason': 'muted_active'}
        events = bucket.get('events') if isinstance(bucket.get('events'), list) else []
        mid = str(message_id or '').strip()
        if mid and any(str(e.get('message_id') or '') == mid for e in events if isinstance(e, dict)):
            _save_state(data)
            return {'handled': False, 'action': 'allow', 'exempt': False, 'reason': 'duplicate_webhook'}
        events.append({'ts': ts, 'hash': content_hash, 'message_id': mid, 'preview': preview_text(normalized, 80)})
        bucket['events'] = events[-80:]
        reason, details = _detect_violation(bucket['events'], ts, content_hash)
        if not reason:
            decision = {'handled': False, 'action': 'allow', 'exempt': False, 'reason': ''}
        elif float(bucket.get('warned_until') or 0) > ts:
            bucket['muted_until'] = ts + MUTE_SECONDS
            bucket['warned_until'] = 0
            bucket['events'] = []
            decision = {'handled': True, 'action': 'mute', 'exempt': False, 'reason': reason, 'details': details, 'duration_seconds': MUTE_SECONDS}
        else:
            bucket['warned_until'] = ts + WARN_GRACE_SECONDS
            bucket['last_warning_at'] = ts
            decision = {'handled': True, 'action': 'warn', 'exempt': False, 'reason': reason, 'details': details, 'warned_until': bucket['warned_until']}
        _save_state(data)

    if decision['action'] == 'allow':
        return decision

    context = {
        'group_id': gid,
        'sender_user_id': uid,
        'message_id': str(message_id or ''),
        'spam_reason': decision.get('reason', ''),
        'spam_details': decision.get('details', {}),
    }
    if decision['action'] == 'warn':
        text_out = _warning_text(str(decision.get('reason') or ''), decision.get('details') if isinstance(decision.get('details'), dict) else {})
        send_result = {'dry_run': True} if dry_run else warning_sender(gid, uid, text_out, context)
        audit_call('spam_guard_warned', group_id=safe_group_id(gid), user_id=safe_user_id(uid), reason=decision.get('reason'), details=decision.get('details'), message_id=str(message_id or ''), send_result=send_result)
        decision['send_result'] = send_result
        return decision

    if decision['action'] == 'mute':
        mute_result = {'dry_run': True} if dry_run else mute_executor(gid, uid, MUTE_SECONDS, context)
        text_out = _mute_text(str(decision.get('reason') or ''))
        send_result = {'dry_run': True} if dry_run else warning_sender(gid, uid, text_out, context)
        audit_call('spam_guard_muted', group_id=safe_group_id(gid), user_id=safe_user_id(uid), reason=decision.get('reason'), details=decision.get('details'), duration_seconds=MUTE_SECONDS, message_id=str(message_id or ''), mute_result=mute_result, send_result=send_result)
        decision['mute_result'] = mute_result
        decision['send_result'] = send_result
        return decision

    return decision
