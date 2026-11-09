"""Run-scoped approval and auto-dispatch gate for Arsenal launch notices.

This module is the sole owner of preview, reply approval, and timed delivery.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.audit_logger import audit
from alyx_interaction_runtime.app.snowluma_account_runtime import read_snowluma_account_state
from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
from alyx_interaction_runtime.app.outbound_service import (
    _local_media_candidate_path,
    _split_media_directives,
    resolve_group_reply_delivery_absent,
    send_group_reply,
)
from alyx_interaction_runtime.app.config_service import get_state_root

PREVIEW_GROUP_ID = '1072756612'
APPROVER_USER_ID = '534612161'
REMAINING_GROUP_IDS = ('111840729', '1051881741', '572532390')
APPROVAL_TEXT = '确认上架'
CANCEL_TEXT = '取消上架'
AUTO_DISPATCH_SECONDS = 30 * 60
SWEEP_INTERVAL_SECONDS = 30
RECEIPT_HISTORY_COUNT = 40
RECEIPT_GRACE_SECONDS = 90
RECEIPT_FALLBACK_WINDOW_SECONDS = 150
MAX_AUTOMATIC_PREVIEW_ATTEMPTS = 2
PREVIEW_AUTOMATIC_RECOVERY_MAX_AGE_SECONDS = 24 * 60 * 60
GATE_ROOT = get_state_root() / 'merit' / 'arsenal_launch_notice_gate'
PENDING_PATH = GATE_ROOT / 'pending.json'
LOCK_PATH = GATE_ROOT / 'gate.lock'

_TIMER_STOP = threading.Event()
_TIMER_THREAD: threading.Thread | None = None
_PROCESS_LOCK = threading.RLock()


def _native_desktop_process() -> bool:
    return sys.platform == 'win32'


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    with temp.open('w', encoding='utf-8') as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(temp, path)


def _locked():
    class _Lock:
        def __enter__(self):
            _PROCESS_LOCK.acquire()
            try:
                LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
                self.fh = LOCK_PATH.open('a+', encoding='utf-8')
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
            except Exception:
                _PROCESS_LOCK.release()
                raise
            return self

        def __exit__(self, *_):
            try:
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
                self.fh.close()
            finally:
                _PROCESS_LOCK.release()
    return _Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _epoch() -> float:
    return time.time()


def _iso_from_epoch(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def _epoch_from_iso(value: Any) -> float:
    try:
        return datetime.fromisoformat(str(value or '')).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _preview_message(notice: str) -> str:
    return '[预览待确认]\n' + str(notice).rstrip() + '\n\n534612161 回复本消息“确认上架”立即发送，回复“取消上架”取消；30分钟内无回复将自动发送。'


def _load_store() -> dict[str, Any]:
    """Read v2 storage, migrating the old singleton to manual-only safely."""
    try:
        value = json.loads(PENDING_PATH.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'version': 2, 'gates': {}}
    except (OSError, ValueError, TypeError) as exc:
        return {'version': 2, 'gates': {}, '_storage_error': f'{type(exc).__name__}'}
    if isinstance(value, dict) and value.get('version') == 2 and isinstance(value.get('gates'), dict):
        recovered = False
        for state in value['gates'].values():
            if not isinstance(state, dict):
                continue
            deliveries = state.get('remaining_deliveries') if isinstance(state.get('remaining_deliveries'), dict) else {}
            for entry in deliveries.values():
                if isinstance(entry, dict) and entry.get('status') == 'sending':
                    entry['status'] = 'unknown'
                    entry['recovery_reason'] = 'process_interrupted_after_send_claim'
                    entry['updated_at'] = _now()
                    recovered = True
            if recovered:
                state['unknown_group_ids'] = [group for group, entry in deliveries.items() if isinstance(entry, dict) and entry.get('status') == 'unknown']
                if state.get('unknown_group_ids') and state.get('status') == 'dispatching':
                    state['status'] = 'failed'
        if recovered:
            value['_recovery_required'] = True
        return value
    # Legacy previews never promised automatic delivery. Keep them manual only.
    if isinstance(value, dict) and str(value.get('run_id') or '').strip():
        legacy = dict(value)
        legacy['legacy_manual_only'] = True
        legacy['auto_dispatch_enabled'] = False
        legacy.pop('auto_dispatch_at_epoch', None)
        return {'version': 2, '_migration_required': True, 'migrated_at': _now(), 'gates': {str(legacy['run_id']): legacy}}
    return {'version': 2, 'gates': {}, '_storage_error': 'unexpected_schema'}


def _save_store(store: dict[str, Any]) -> None:
    store.pop('_migration_required', None)
    store.pop('_recovery_required', None)
    store['version'] = 2
    store.setdefault('gates', {})
    _atomic_json(PENDING_PATH, store)


def _text_normalized(value: str) -> str:
    return re.sub(r'\s+', '', str(value or '').strip())


def _message_text_and_reply(body: dict[str, Any]) -> tuple[str, str, bool]:
    segments = body.get('message')
    if not isinstance(segments, list):
        segments = body.get('message_segments')
    if not isinstance(segments, list):
        return str(body.get('raw_message') or ''), '', True
    text: list[str] = []
    reply_id = ''
    valid = True
    for segment in segments:
        if not isinstance(segment, dict):
            valid = False
            continue
        kind = str(segment.get('type') or '').strip().lower()
        data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
        if kind == 'text':
            text.append(str(data.get('text') or ''))
        elif kind == 'reply':
            reply_id = str(data.get('id') or data.get('message_id') or '').strip()
        else:
            valid = False
    return ''.join(text), reply_id, valid


def _message_id(result: dict[str, Any]) -> str:
    for key in ('message_id', 'id'):
        if str(result.get(key) or '').strip():
            return str(result[key]).strip()
    body = result.get('body') if isinstance(result.get('body'), dict) else {}
    for key in ('message_id', 'id'):
        if str(body.get(key) or '').strip():
            return str(body[key]).strip()
    return ''


def _delivery_entry(group_id: str, result: dict[str, Any], *, status: str) -> dict[str, Any]:
    return {'group_id': group_id, 'status': status, 'message_id': _message_id(result), 'result': result, 'updated_at': _now()}


def _delivery_unknown(result: dict[str, Any]) -> bool:
    return bool(result.get('delivery_status_unknown')) or str(result.get('delivery_status') or '').strip().lower() == 'unknown'


def _sync_delivery(state: dict[str, Any]) -> None:
    path = str(state.get('delivery_path') or '').strip()
    if not path:
        return
    try:
        # The native scanner persists Windows host paths; AIR runs in a
        # container and must write the corresponding mounted artifact path.
        target = _local_media_candidate_path(path)
        existing = json.loads(target.read_text(encoding='utf-8')) if target.exists() else {}
    except (OSError, ValueError, TypeError):
        existing = {}
    if not isinstance(existing, dict):
        existing = {}
    existing.update({'run_id': state.get('run_id'), 'status': state.get('status'), 'sent': state.get('status') == 'sent',
                     'ok': state.get('status') in {'preview_queued', 'pending', 'paused', 'approved', 'cancelled', 'sent'},
                     'pending_approval': state.get('status') == 'pending', 'failed_group_ids': list(state.get('failed_group_ids') or []),
                     'unknown_group_ids': list(state.get('unknown_group_ids') or []),
                     'preview_delivery': dict(state.get('preview_delivery') or {}),
                     'preview_message_id': state.get('preview_message_id', ''),
                     'preview_sent_at_epoch': state.get('preview_sent_at_epoch', 0),
                     'auto_dispatch_at_epoch': state.get('auto_dispatch_at_epoch', 0),
                     'delivery_path': path, 'updated_at': _now()})
    _atomic_json(target, existing)
    # Approval, retry and timed delivery remain entirely notice-gate owned.
    # Scan lifecycle completion only requires this durable handoff and must not
    # be re-entered after delivery; otherwise one notification has two state
    # writers and holds the already-logged-out desktop lane for up to 30 min.


def _remaining_groups(state: dict[str, Any]) -> tuple[str, ...]:
    targets = state.get('target_group_ids')
    if isinstance(targets, list) and all(str(item).strip() for item in targets):
        return tuple(str(item).strip() for item in targets)
    return REMAINING_GROUP_IDS


def _save_gate(store: dict[str, Any], state: dict[str, Any]) -> None:
    store.setdefault('gates', {})[str(state['run_id'])] = state
    _save_store(store)


def _dispatch_locked(store: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Persist each target claim before sending; unknown delivery is manual-only."""
    deliveries = state.setdefault('remaining_deliveries', {})
    for gid in _remaining_groups(state):
        entry = deliveries.get(gid) if isinstance(deliveries.get(gid), dict) else {}
        if entry.get('status') in {'sent', 'unknown'}:
            continue
        deliveries[gid] = {'group_id': gid, 'status': 'sending', 'updated_at': _now()}
        _save_gate(store, state)
        result = send_group_reply(gid, str(state.get('notice_content') or ''), source='ironblood_arsenal_launch_notice', context={'run_id': state.get('run_id'), 'group_id': gid}, dedupe_ttl_seconds=86400)
        message_id = _message_id(result)
        if bool(result.get('success')) and message_id:
            status = 'sent'
        elif _delivery_unknown(result) or bool(result.get('success')) or str(result.get('reason') or '') == 'duplicate_suppressed':
            status = 'unknown'
        else:
            status = 'failed'
        deliveries[gid] = _delivery_entry(gid, result, status=status)
        state['failed_group_ids'] = [group for group, item in deliveries.items() if item.get('status') == 'failed']
        state['unknown_group_ids'] = [group for group, item in deliveries.items() if item.get('status') == 'unknown']
        _save_gate(store, state)
    state['status'] = 'sent' if not state.get('failed_group_ids') and not state.get('unknown_group_ids') else 'failed'
    state['completed_at'] = _now()
    _save_gate(store, state)
    _sync_delivery(state)
    return state


def _preview_success(result: dict[str, Any]) -> bool:
    return bool(result.get('success')) and bool(_message_id(result))


def _persisted_preview_confirmed(state: dict[str, Any]) -> bool:
    delivery = state.get('preview_delivery') if isinstance(state.get('preview_delivery'), dict) else {}
    return delivery.get('status') == 'sent' and bool(str(state.get('preview_message_id') or '').strip())


def _receipt_text(message: dict[str, Any]) -> str:
    segments = message.get('message') if isinstance(message.get('message'), list) else message.get('message_segments')
    if isinstance(segments, list):
        return ''.join(str((item.get('data') or {}).get('text') or '') for item in segments
                       if isinstance(item, dict) and str(item.get('type') or '').strip().lower() == 'text').strip()
    for key in ('raw_message', 'message'):
        value = message.get(key)
        if isinstance(value, str):
            return value.strip()
    return ''


def _receipt_image_count(message: dict[str, Any]) -> int | None:
    if isinstance(message.get('image_count'), int):
        return int(message['image_count'])
    segments = message.get('message') if isinstance(message.get('message'), list) else message.get('message_segments')
    if not isinstance(segments, list):
        return None
    return sum(1 for item in segments if isinstance(item, dict) and str(item.get('type') or '').strip().lower() == 'image')


def _receipt_message_id(message: dict[str, Any]) -> str:
    return str(message.get('message_id') or message.get('id') or '').strip()


def _receipt_window(state: dict[str, Any]) -> tuple[float, float]:
    delivery = state.get('preview_delivery') if isinstance(state.get('preview_delivery'), dict) else {}
    result = delivery.get('result') if isinstance(delivery.get('result'), dict) else {}
    finished = float(state.get('preview_request_finished_at_epoch') or 0) or _epoch_from_iso(state.get('created_at'))
    elapsed = max(float(result.get('outbound_elapsed_ms') or 0) / 1000.0, 0.0)
    started = float(state.get('preview_request_started_at_epoch') or 0)
    if started <= 0 and finished > 0:
        started = max(finished - elapsed, 0.0)
    if started <= 0:
        return 0.0, 0.0
    return started, max(finished + RECEIPT_GRACE_SECONDS, started + max(elapsed + RECEIPT_GRACE_SECONDS, RECEIPT_FALLBACK_WINDOW_SECONDS))


def _receipt_expectation(state: dict[str, Any]) -> tuple[str, int]:
    preview = str(state.get('preview_receipt_text') or '')
    image_count = state.get('preview_expected_image_count')
    if not preview or not isinstance(image_count, int):
        preview, images, _audio = _split_media_directives(_preview_message(str(state.get('notice_content') or '')))
        image_count = len(images)
    return preview.strip(), int(image_count)


def _history_covers_receipt_window(history: list[dict[str, Any]], state: dict[str, Any], *, now_epoch: float) -> bool:
    lower, upper = _receipt_window(state)
    if lower <= 0 or upper <= 0 or now_epoch <= upper:
        return False
    group_times = [float(item.get('time') or 0) for item in history
                   if str(item.get('message_type') or '').strip() == 'group'
                   and str(item.get('group_id') or '').strip() == PREVIEW_GROUP_ID
                   and float(item.get('time') or 0) > 0]
    if len(history) < RECEIPT_HISTORY_COUNT:
        return True
    return bool(group_times and min(group_times) <= lower)


def _receipt_matches(message: dict[str, Any], state: dict[str, Any], *, active_self_id: str, requested_reply_id: str = '') -> bool:
    message_id = _receipt_message_id(message)
    if not message_id or (requested_reply_id and message_id != requested_reply_id):
        return False
    if str(message.get('message_type') or '').strip() != 'group' or str(message.get('group_id') or '').strip() != PREVIEW_GROUP_ID:
        return False
    sender = message.get('sender') if isinstance(message.get('sender'), dict) else {}
    if not active_self_id or str(sender.get('user_id') or '').strip() != active_self_id:
        return False
    when = float(message.get('time') or 0)
    lower, upper = _receipt_window(state)
    expected_text, expected_images = _receipt_expectation(state)
    return bool(lower and lower <= when <= upper and _receipt_text(message) == expected_text
                and _receipt_image_count(message) == expected_images)


def _history_messages(result: dict[str, Any]) -> list[dict[str, Any]]:
    body = result.get('body') if isinstance(result.get('body'), dict) else {}
    data = body.get('data') if isinstance(body.get('data'), dict) else body
    messages = data.get('messages') if isinstance(data, dict) else []
    return [item for item in messages if isinstance(item, dict)] if isinstance(messages, list) else []


def _historical_master_reply(history: list[dict[str, Any]], *, preview_message_id: str, receipt_time: float,
                             ignore_inbound_message_id: str = '') -> tuple[str, str]:
    """Return cancellation or pause for a master reply that predates recovery."""
    replies: list[tuple[float, str, bool]] = []
    for item in history:
        if ignore_inbound_message_id and _receipt_message_id(item) == ignore_inbound_message_id:
            continue
        if (str(item.get('message_type') or '').strip() != 'group'
                or str(item.get('group_id') or '').strip() != PREVIEW_GROUP_ID
                or float(item.get('time') or 0) < receipt_time):
            continue
        sender = item.get('sender') if isinstance(item.get('sender'), dict) else {}
        if str(sender.get('user_id') or '').strip() != APPROVER_USER_ID:
            continue
        text, reply_id, valid = _message_text_and_reply(item)
        if reply_id != preview_message_id:
            continue
        replies.append((float(item.get('time') or 0), _text_normalized(text), valid))
    if any(valid and text == CANCEL_TEXT for _when, text, valid in replies):
        return 'cancelled', 'historical_master_cancelled'
    if not replies:
        return '', ''
    _when, latest_text, latest_valid = max(replies, key=lambda item: item[0])
    if latest_valid and latest_text == APPROVAL_TEXT:
        return 'paused', 'historical_master_approved_requires_no_resend'
    return 'paused', 'historical_master_reply_paused_auto_dispatch'


def _send_preview_locked(store: dict[str, Any], state: dict[str, Any]) -> bool:
    preview = _preview_message(str(state.get('notice_content') or ''))
    preview_text, preview_images, _preview_audio = _split_media_directives(preview)
    attempt = int(state.get('preview_attempt_count') or 0) + 1
    request_started = _epoch()
    state.update({
        'preview_message_id': '',
        'preview_delivery': {'group_id': PREVIEW_GROUP_ID, 'status': 'sending', 'updated_at': _now()},
        'preview_receipt_text': preview_text,
        'preview_expected_image_count': len(preview_images),
        'preview_request_started_at_epoch': request_started,
        'preview_request_finished_at_epoch': 0.0,
        'preview_attempt_count': attempt,
        'status': 'preview_sending',
        'failed_group_ids': [],
        'unknown_group_ids': [],
        'auto_dispatch_enabled': False,
        'auto_dispatch_at_epoch': 0.0,
    })
    _save_gate(store, state)
    delivery = send_group_reply(
        PREVIEW_GROUP_ID,
        preview,
        source=('ironblood_arsenal_launch_notice_preview_resend' if state.get('explicit_preview_resend') else 'ironblood_arsenal_launch_notice_preview'),
        context={'run_id': state.get('run_id'), 'group_id': PREVIEW_GROUP_ID},
        dedupe_ttl_seconds=86400,
    )
    preview_ok = _preview_success(delivery)
    preview_status = 'sent' if preview_ok else ('unknown' if _delivery_unknown(delivery) or bool(delivery.get('success')) else 'failed')
    sent_at = _epoch() if preview_ok else 0.0
    state.update({
        'preview_message_id': _message_id(delivery),
        'preview_delivery': _delivery_entry(PREVIEW_GROUP_ID, delivery, status=preview_status),
        'preview_request_finished_at_epoch': _epoch(),
        'status': 'pending' if preview_ok else 'failed',
        'failed_group_ids': [] if preview_status != 'failed' else [PREVIEW_GROUP_ID],
        'unknown_group_ids': [] if preview_status != 'unknown' else [PREVIEW_GROUP_ID],
        'preview_sent_at': _now() if preview_ok else '',
        'preview_sent_at_epoch': sent_at,
        'auto_dispatch_enabled': preview_ok,
        'auto_dispatch_at_epoch': sent_at + AUTO_DISPATCH_SECONDS if preview_ok else 0.0,
    })
    _save_gate(store, state)
    _sync_delivery(state)
    return preview_ok


def _reconcile_unknown_previews_locked(store: dict[str, Any], *, requested_reply_id: str = '',
                                       ignore_inbound_message_id: str = '',
                                       now_epoch: float | None = None) -> dict[str, list[str]]:
    """Reconcile a receipt, or prove absence before one bounded automatic retry."""
    outcome = {'reconciled': [], 'retried': [], 'failed_absent': []}
    active_self_id = str(read_snowluma_account_state().get('active_self_id') or '').strip()
    if not active_self_id:
        return outcome
    unknown = [state for state in store.get('gates', {}).values()
               if isinstance(state, dict)
               and state.get('status') in {'failed', 'preview_sending'}
               and isinstance(state.get('preview_delivery'), dict)
               and state['preview_delivery'].get('status') in {'unknown', 'sending'}]
    if not unknown:
        return outcome
    try:
        history_result = get_snowluma_client().call_api('get_group_msg_history', {'group_id': int(PREVIEW_GROUP_ID), 'count': RECEIPT_HISTORY_COUNT}, timeout=12)
    except Exception:
        return outcome
    if not bool(history_result.get('ok')):
        return outcome
    history = _history_messages(history_result)
    observed_at = _epoch() if now_epoch is None else float(now_epoch)
    for state in unknown:
        candidates = [item for item in history if _receipt_matches(item, state, active_self_id=active_self_id, requested_reply_id=requested_reply_id)]
        if len(candidates) == 0 and not requested_reply_id and _history_covers_receipt_window(history, state, now_epoch=observed_at):
            preview = _preview_message(str(state.get('notice_content') or ''))
            resolution = resolve_group_reply_delivery_absent(
                PREVIEW_GROUP_ID,
                preview,
                source=('ironblood_arsenal_launch_notice_preview_resend' if state.get('explicit_preview_resend') else 'ironblood_arsenal_launch_notice_preview'),
                context={'run_id': state.get('run_id'), 'group_id': PREVIEW_GROUP_ID},
                dedupe_ttl_seconds=86400,
                evidence='official_group_history_complete_after_receipt_window_no_exact_match',
            )
            if not bool(resolution.get('retry_allowed')):
                continue
            run_id = str(state.get('run_id') or '')
            state.update({
                'status': 'failed',
                'preview_delivery': _delivery_entry(PREVIEW_GROUP_ID, {
                    'success': False,
                    'reason': 'official_history_proved_delivery_absent',
                    'dedupe_resolution': resolution,
                }, status='failed'),
                'failed_group_ids': [PREVIEW_GROUP_ID],
                'unknown_group_ids': [],
                'preview_absence_proved_at': _now(),
                'preview_absence_proof': 'official_group_history_complete_after_receipt_window_no_exact_match',
            })
            _save_gate(store, state)
            _sync_delivery(state)
            prior_attempts = int(state.get('preview_attempt_count') or 0)
            if prior_attempts <= 0 and float(state.get('preview_request_started_at_epoch') or 0) > 0:
                prior_attempts = 1
                state['preview_attempt_count'] = prior_attempts
                _save_gate(store, state)
            started_at = float(state.get('preview_request_started_at_epoch') or 0)
            recovery_age = observed_at - started_at if started_at > 0 else PREVIEW_AUTOMATIC_RECOVERY_MAX_AGE_SECONDS + 1
            if prior_attempts < MAX_AUTOMATIC_PREVIEW_ATTEMPTS and 0 <= recovery_age <= PREVIEW_AUTOMATIC_RECOVERY_MAX_AGE_SECONDS:
                _send_preview_locked(store, state)
                outcome['retried'].append(run_id)
            else:
                outcome['failed_absent'].append(run_id)
            continue
        if len(candidates) != 1:
            continue
        message_id = _receipt_message_id(candidates[0])
        try:
            detail_result = get_snowluma_client().get_msg(message_id)
        except Exception:
            continue
        if not bool(detail_result.get('ok')):
            continue
        detail_body = detail_result.get('body') if isinstance(detail_result.get('body'), dict) else {}
        detail = detail_body.get('data') if isinstance(detail_body.get('data'), dict) else detail_body
        if not isinstance(detail, dict) or not _receipt_matches(detail, state, active_self_id=active_self_id, requested_reply_id=message_id):
            continue
        sent_epoch = float(detail.get('time') or 0)
        state['preview_message_id'] = message_id
        state['preview_delivery'] = _delivery_entry(PREVIEW_GROUP_ID, {'success': True, 'message_id': message_id, 'receipt_reconciled': True}, status='sent')
        state['preview_sent_at'] = _iso_from_epoch(sent_epoch)
        state['preview_sent_at_epoch'] = sent_epoch
        state['auto_dispatch_enabled'] = True
        state['auto_dispatch_at_epoch'] = sent_epoch + AUTO_DISPATCH_SECONDS
        state['status'] = 'pending'
        state['receipt_reconciled_at'] = _now()
        state['failed_group_ids'] = [group for group in state.get('failed_group_ids', []) if group != PREVIEW_GROUP_ID]
        state['unknown_group_ids'] = [group for group in state.get('unknown_group_ids', []) if group != PREVIEW_GROUP_ID]
        historical_status, historical_reason = _historical_master_reply(
            history, preview_message_id=message_id, receipt_time=sent_epoch,
            ignore_inbound_message_id=ignore_inbound_message_id)
        if historical_status:
            state['status'] = historical_status
            state['auto_dispatch_enabled'] = False
            state['historical_master_reply_reason'] = historical_reason
            state['historical_master_reply_at_recovery'] = _now()
            if historical_reason == 'historical_master_approved_requires_no_resend':
                state['approved_at'] = state.get('approved_at') or _now()
                state['status'] = 'approved'
        _save_gate(store, state)
        _sync_delivery(state)
        outcome['reconciled'].append(str(state.get('run_id') or ''))
    return outcome


def prepare_preview(*, paths: dict[str, Path], run_id: str, notice: str, added_skus: list[str], notice_groups: int = 0) -> dict[str, Any]:
    """Send a run-scoped preview; successful previews auto-dispatch in 30 minutes."""
    clean_skus = [str(x).strip() for x in added_skus if str(x).strip()]
    if not clean_skus:
        return {'ok': True, 'sent': False, 'pending_approval': False, 'reason': 'no_added_skus'}
    notice_path = Path(paths['launch_notice'])
    notice_path.parent.mkdir(parents=True, exist_ok=True)
    notice_path.write_text(str(notice), encoding='utf-8')
    digest = hashlib.sha256(str(notice).encode('utf-8')).hexdigest()
    preview = _preview_message(str(notice))
    preview_text, preview_images, _preview_audio = _split_media_directives(preview)
    with _locked():
        store = _load_store()
        if store.get('_storage_error'):
            return {'ok': False, 'sent': False, 'pending_approval': False, 'run_id': run_id, 'reason': 'gate_storage_invalid'}
        existing = store['gates'].get(str(run_id))
        if isinstance(existing, dict):
            preview_delivery = existing.get('preview_delivery') if isinstance(existing.get('preview_delivery'), dict) else {}
            preview_retryable = existing.get('status') == 'failed' and preview_delivery.get('status') == 'failed'
            if not preview_retryable:
                # Cancellation and target delivery history are terminal run
                # facts. Only a preview that definitely did not deliver can be
                # retried with the same run id.
                _sync_delivery(existing)
                return {'ok': existing.get('status') != 'failed', 'sent': False,
                        'pending_approval': existing.get('status') == 'pending', 'run_id': run_id,
                        'reason': 'already_prepared', 'status': existing.get('status'),
                        'preview_message_id': existing.get('preview_message_id', ''),
                        'preview_delivery': dict(existing.get('preview_delivery') or {}),
                        'auto_dispatch_at_epoch': existing.get('auto_dispatch_at_epoch', 0),
                        'delivery_path': existing.get('delivery_path', '')}
        state: dict[str, Any] = {
            'run_id': str(run_id), 'notice_path': str(notice_path), 'notice_sha256': digest, 'notice_content': str(notice),
            'added_skus': clean_skus, 'notice_group_count': notice_groups, 'target_group_ids': list(REMAINING_GROUP_IDS),
            'preview_message_id': '', 'preview_delivery': {'group_id': PREVIEW_GROUP_ID, 'status': 'sending', 'updated_at': _now()},
            'preview_receipt_text': preview_text, 'preview_expected_image_count': len(preview_images),
            'preview_request_started_at_epoch': 0.0, 'status': 'preview_sending', 'approver': '', 'inbound_message_id': '',
            'remaining_deliveries': {gid: {'group_id': gid, 'status': 'pending'} for gid in REMAINING_GROUP_IDS},
            'delivery_path': str(paths.get('launch_notice_delivery') or ''), 'failed_group_ids': [], 'unknown_group_ids': [],
            'preview_sent_at': '', 'preview_sent_at_epoch': 0.0, 'auto_dispatch_enabled': False, 'auto_dispatch_at_epoch': 0.0, 'created_at': _now(),
        }
        if _native_desktop_process():
            # The selected QQ adapter is registered in the AIR process only.
            # Hand the durable request to its existing timer instead of sending
            # from the native desktop child, which has no active adapter.
            state['status'] = 'preview_queued'
            state['preview_delivery']['status'] = 'queued'
            _save_gate(store, state)
            _sync_delivery(state)
            return {'ok': True, 'sent': False, 'pending_approval': False,
                    'run_id': run_id, 'status': 'preview_queued'}
        preview_ok = _send_preview_locked(store, state)
    return {'ok': preview_ok, 'sent': False, 'pending_approval': preview_ok, 'run_id': run_id, 'added_skus': clean_skus,
            'preview_message_id': state['preview_message_id'], 'preview_delivery': state['preview_delivery'], 'status': state['status']}


def _find_reply_gate(store: dict[str, Any], reply_id: str) -> dict[str, Any] | None:
    for state in store.get('gates', {}).values():
        if isinstance(state, dict) and state.get('status') in {'pending', 'paused'} and str(state.get('preview_message_id') or '') == reply_id:
            return state
    return None


def handle_message(body: dict[str, Any]) -> dict[str, Any]:
    """Handle a master reply to one preview; any such reply pauses auto-send."""
    if not isinstance(body, dict) or str(body.get('message_type') or '') != 'group':
        return {'handled': False, 'reason': 'not_group'}
    gid, uid = str(body.get('group_id') or '').strip(), str(body.get('user_id') or '').strip()
    text, reply_id, valid = _message_text_and_reply(body)
    if gid != PREVIEW_GROUP_ID or uid != APPROVER_USER_ID or not reply_id:
        return {'handled': False, 'reason': 'gate_mismatch'}
    with _locked():
        store = _load_store()
        if store.get('_storage_error'):
            return {'handled': False, 'reason': 'gate_storage_invalid'}
        if store.get('_recovery_required') or store.get('_migration_required'):
            _save_store(store)
        _reconcile_unknown_previews_locked(
            store, requested_reply_id=reply_id,
            ignore_inbound_message_id=str(body.get('message_id') or ''))
        state = _find_reply_gate(store, reply_id)
        if state is None:
            return {'handled': False, 'reason': 'no_pending'}
        state['approver'] = uid; state['inbound_message_id'] = str(body.get('message_id') or ''); state['reply_received_at'] = _now(); state['auto_dispatch_enabled'] = False
        command = _text_normalized(text)
        if valid and command == CANCEL_TEXT:
            state['status'] = 'cancelled'; state['cancelled_at'] = _now(); _save_gate(store, state); _sync_delivery(state)
            return {'handled': True, 'status': 'cancelled', 'delivery_path': state.get('delivery_path', '')}
        if valid and command == APPROVAL_TEXT:
            state['status'] = 'dispatching'; state['approved_at'] = _now(); _save_gate(store, state)
            result = _dispatch_locked(store, state)
            return {'handled': True, 'status': result['status'], 'failed_group_ids': result.get('failed_group_ids', [])}
        state['status'] = 'paused'; state['paused_at'] = _now(); _save_gate(store, state); _sync_delivery(state)
        return {'handled': True, 'status': 'paused', 'reason': 'master_reply_paused_auto_dispatch'}


def sweep_due_gates(*, now_epoch: float | None = None) -> dict[str, Any]:
    """Claim and dispatch due previews; safe to call after restart or from timer."""
    now = _epoch() if now_epoch is None else float(now_epoch)
    dispatched: list[str] = []
    with _locked():
        store = _load_store()
        if store.get('_storage_error'):
            return {'ok': False, 'reason': 'gate_storage_invalid', 'dispatched_run_ids': []}
        if store.get('_recovery_required') or store.get('_migration_required'):
            _save_store(store)
        for state in list(store.get('gates', {}).values()):
            if isinstance(state, dict) and state.get('status') == 'preview_queued':
                _send_preview_locked(store, state)
        recovery = _reconcile_unknown_previews_locked(store, now_epoch=now)
        for state in list(store.get('gates', {}).values()):
            if not isinstance(state, dict) or state.get('status') not in {'pending', 'approved'}:
                continue
            if not _persisted_preview_confirmed(state):
                continue
            if state.get('status') == 'pending':
                if not bool(state.get('auto_dispatch_enabled')) or bool(state.get('legacy_manual_only')):
                    continue
                due = float(state.get('auto_dispatch_at_epoch') or 0)
                if due <= 0 or due > now:
                    continue
            elif not state.get('approved_at'):
                continue
            state['status'] = 'dispatching'; state['auto_dispatch_claimed_at'] = _now(); _save_gate(store, state)
            _dispatch_locked(store, state); dispatched.append(str(state.get('run_id') or ''))
    return {
        'ok': True,
        'reconciled_preview_run_ids': recovery['reconciled'],
        'retried_preview_run_ids': recovery['retried'],
        'failed_absent_preview_run_ids': recovery['failed_absent'],
        'dispatched_run_ids': dispatched,
    }


def resume_dispatch(run_id: str) -> dict[str, Any]:
    """Explicitly retry only failed, not unknown, target deliveries for this run."""
    with _locked():
        store = _load_store()
        if store.get('_storage_error'):
            return {'ok': False, 'reason': 'gate_storage_invalid'}
        if store.get('_recovery_required') or store.get('_migration_required'):
            _save_store(store)
        state = store.get('gates', {}).get(str(run_id))
        if not isinstance(state, dict) or state.get('status') not in {'dispatching', 'failed'}:
            return {'ok': False, 'reason': 'not_resumable'}
        if not _persisted_preview_confirmed(state):
            return {'ok': False, 'reason': 'preview_not_confirmed'}
        if not state.get('approved_at') and not state.get('auto_dispatch_claimed_at'):
            return {'ok': False, 'reason': 'dispatch_not_authorized'}
        if state.get('unknown_group_ids'):
            return {'ok': False, 'reason': 'manual_resolution_required'}
        state['status'] = 'dispatching'; _save_gate(store, state)
        result = _dispatch_locked(store, state)
        return {'ok': True, 'status': result['status'], 'failed_group_ids': result.get('failed_group_ids', [])}


def queue_preview_resend(run_id: str) -> dict[str, Any]:
    """Replace one unacted-on preview with an explicitly requested resend."""
    with _locked():
        store = _load_store()
        if store.get('_storage_error'):
            return {'ok': False, 'reason': 'gate_storage_invalid'}
        state = store.get('gates', {}).get(str(run_id))
        pending = isinstance(state, dict) and state.get('status') == 'pending' and _persisted_preview_confirmed(state)
        proved_absent = (isinstance(state, dict) and state.get('status') == 'failed'
                         and (state.get('preview_delivery') or {}).get('status') == 'failed'
                         and state.get('preview_absence_proof') == 'official_group_history_complete_after_receipt_window_no_exact_match')
        if not pending and not proved_absent:
            return {'ok': False, 'reason': 'confirmed_pending_preview_required'}
        deliveries = state.get('remaining_deliveries') or {}
        if any(isinstance(entry, dict) and entry.get('status') != 'pending' for entry in deliveries.values()):
            return {'ok': False, 'reason': 'target_delivery_already_started'}
        state['superseded_preview_message_id'] = str(state.get('preview_message_id') or state.get('superseded_preview_message_id') or '')
        state['explicit_preview_resend'] = True
        state['preview_attempt_count'] = 0
        state.pop('preview_absence_proof', None)
        state.pop('preview_absence_proved_at', None)
        state['status'] = 'preview_queued'
        state['preview_delivery'] = {'group_id': PREVIEW_GROUP_ID, 'status': 'queued', 'updated_at': _now()}
        state['auto_dispatch_enabled'] = False
        state['auto_dispatch_at_epoch'] = 0.0
        _save_gate(store, state)
        _sync_delivery(state)
        return {'ok': True, 'status': 'preview_queued', 'run_id': str(run_id)}


def active_pending() -> dict[str, Any] | None:
    with _locked():
        store = _load_store()
        pending = [state for state in store.get('gates', {}).values() if isinstance(state, dict) and state.get('status') == 'pending']
        return pending[0] if pending else None


def _timer_main() -> None:
    while not _TIMER_STOP.is_set():
        try:
            sweep_due_gates()
        except Exception as exc:
            audit('arsenal_launch_notice_timer_failed', error=f'{type(exc).__name__}: {str(exc)[:240]}')
        _TIMER_STOP.wait(SWEEP_INTERVAL_SECONDS)


def start_auto_dispatch_timer() -> None:
    global _TIMER_THREAD
    if _TIMER_THREAD is not None and _TIMER_THREAD.is_alive():
        return
    _TIMER_STOP.clear()
    _TIMER_THREAD = threading.Thread(target=_timer_main, name='arsenal-launch-notice-timer', daemon=True)
    _TIMER_THREAD.start()
    audit('arsenal_launch_notice_timer_started', interval_seconds=SWEEP_INTERVAL_SECONDS)


def stop_auto_dispatch_timer() -> None:
    global _TIMER_THREAD
    _TIMER_STOP.set()
    if _TIMER_THREAD is not None:
        _TIMER_THREAD.join(timeout=2)
    _TIMER_THREAD = None
    audit('arsenal_launch_notice_timer_stopped')


prepare_launch_notice_preview = prepare_preview
handle_inbound_message = handle_message
