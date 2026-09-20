"""Two-phase approval gate for Arsenal launch notices.

This module is the sole owner of launch-notice preview/approval delivery.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .audit_logger import audit
from .outbound_service import send_group_reply

PREVIEW_GROUP_ID = '1072756612'
APPROVER_USER_ID = '534612161'
REMAINING_GROUP_IDS = ('111840729', '1051881741', '572532390')
APPROVAL_TEXT = '确认上架'
CANCEL_TEXT = '取消上架'
GATE_ROOT = Path(__file__).resolve().parents[1] / 'state' / 'merit' / 'arsenal_launch_notice_gate'
PENDING_PATH = GATE_ROOT / 'pending.json'
LOCK_PATH = GATE_ROOT / 'gate.lock'
EXPIRY_SECONDS = 24 * 60 * 60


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
            LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
            self.fh = LOCK_PATH.open('a+', encoding='utf-8')
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
            return self
        def __exit__(self, *_):
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            self.fh.close()
    return _Lock()


def _load() -> dict[str, Any] | None:
    try:
        value = json.loads(PENDING_PATH.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _save(value: dict[str, Any]) -> None:
    _atomic_json(PENDING_PATH, value)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text_normalized(value: str) -> str:
    return re.sub(r'\s+', '', str(value or '').strip())


def _message_text_and_reply(body: dict[str, Any]) -> tuple[str, str, bool]:
    segments = body.get('message')
    if not isinstance(segments, list):
        segments = body.get('message_segments')
    if not isinstance(segments, list):
        raw = body.get('raw_message')
        return str(raw or ''), '', True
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
        elif kind in {'at', 'face'}:
            valid = False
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


def _sync_delivery(state: dict[str, Any]) -> None:
    """Mirror terminal gate state into the run artifact, not only pending.json."""
    path = str(state.get('delivery_path') or '').strip()
    if not path:
        return
    try:
        target = Path(path)
        existing = json.loads(target.read_text(encoding='utf-8')) if target.exists() else {}
    except (OSError, ValueError, TypeError):
        existing = {}
    if not isinstance(existing, dict):
        existing = {}
    existing.update({
        'run_id': state.get('run_id'), 'status': state.get('status'),
        'sent': state.get('status') == 'sent',
        'pending_approval': state.get('status') == 'pending',
        'failed_group_ids': list(state.get('failed_group_ids') or []),
        'delivery_path': path, 'updated_at': _now(),
    })
    _atomic_json(target, existing)


def _dispatch_locked(state: dict[str, Any]) -> dict[str, Any]:
    # A dispatching state is never implicitly re-run. resume_dispatch is explicit.
    for gid in REMAINING_GROUP_IDS:
        entry = state['remaining_deliveries'].get(gid) if isinstance(state.get('remaining_deliveries'), dict) else None
        if isinstance(entry, dict) and entry.get('status') in {'sent', 'unknown'}:
            continue
        result = send_group_reply(gid, str(state.get('notice_content') or ''), source='ironblood_arsenal_launch_notice', context={'run_id': state.get('run_id'), 'group_id': gid}, dedupe_ttl_seconds=86400)
        ok = bool(result.get('success')) or str(result.get('reason') or '') == 'duplicate_suppressed'
        state['remaining_deliveries'][gid] = _delivery_entry(gid, result, status='sent' if ok else 'failed')
        state['failed_group_ids'] = [g for g, item in state['remaining_deliveries'].items() if item.get('status') == 'failed']
        _save(state)
    state['status'] = 'sent' if not state.get('failed_group_ids') else 'failed'
    state['completed_at'] = _now()
    _save(state)
    _sync_delivery(state)
    return state


def prepare_preview(*, paths: dict[str, Path], run_id: str, notice: str, added_skus: list[str], notice_groups: int = 0) -> dict[str, Any]:
    """Persist one pending gate and send exactly one preview to the preview group."""
    clean_skus = [str(x).strip() for x in added_skus if str(x).strip()]
    if not clean_skus:
        return {'ok': True, 'sent': False, 'pending_approval': False, 'reason': 'no_added_skus'}
    notice_path = Path(paths['launch_notice'])
    notice_path.parent.mkdir(parents=True, exist_ok=True)
    notice_path.write_text(str(notice), encoding='utf-8')
    digest = hashlib.sha256(str(notice).encode('utf-8')).hexdigest()
    preview = '[预览待确认]\n' + str(notice).rstrip() + '\n\n534612161 回复本消息发送 确认上架 / 取消上架'
    with _locked():
        old = _load()
        if old and old.get('status') == 'pending' and str(old.get('run_id') or '') != str(run_id):
            return {'ok': False, 'sent': False, 'pending_approval': False, 'run_id': run_id, 'reason': 'another_pending_gate'}
        if old and str(old.get('run_id') or '') == str(run_id) and old.get('status') in {'pending', 'dispatching', 'sent'}:
            return {'ok': True, 'sent': False, 'pending_approval': old.get('status') == 'pending', 'run_id': run_id, 'reason': 'already_prepared'}
        delivery = send_group_reply(PREVIEW_GROUP_ID, preview, source='ironblood_arsenal_launch_notice_preview', context={'run_id': run_id, 'group_id': PREVIEW_GROUP_ID}, dedupe_ttl_seconds=86400)
        state: dict[str, Any] = {
            'run_id': str(run_id), 'notice_path': str(notice_path), 'notice_sha256': digest,
            'notice_content': str(notice), 'added_skus': clean_skus, 'notice_group_count': notice_groups,
            'preview_message_id': _message_id(delivery), 'preview_delivery': _delivery_entry(PREVIEW_GROUP_ID, delivery, status='sent' if delivery.get('success') else 'failed'),
            'status': 'pending' if delivery.get('success') else 'failed', 'approver': '', 'inbound_message_id': '',
            'remaining_deliveries': {gid: {'group_id': gid, 'status': 'pending'} for gid in REMAINING_GROUP_IDS},
            'delivery_path': str(paths.get('launch_notice_delivery') or ''),
            'failed_group_ids': [] if delivery.get('success') else [PREVIEW_GROUP_ID], 'created_at': _now(), 'expires_at': time.time() + EXPIRY_SECONDS,
        }
        _save(state)
    return {'ok': bool(delivery.get('success')), 'sent': False, 'pending_approval': bool(delivery.get('success')), 'run_id': run_id, 'added_skus': clean_skus, 'preview_message_id': state['preview_message_id'], 'preview_delivery': state['preview_delivery'], 'status': state['status']}


def handle_message(body: dict[str, Any]) -> dict[str, Any]:
    """Consume only a matching approval/cancellation reply; otherwise leave routing untouched."""
    if not isinstance(body, dict) or str(body.get('message_type') or '') != 'group':
        return {'handled': False, 'reason': 'not_group'}
    gid, uid = str(body.get('group_id') or '').strip(), str(body.get('user_id') or '').strip()
    text, reply_id, valid = _message_text_and_reply(body)
    command = _text_normalized(text)
    with _locked():
        state = _load()
        if not state or state.get('status') != 'pending':
            return {'handled': False, 'reason': 'no_pending'}
        if float(state.get('expires_at') or 0) < time.time():
            state['status'] = 'cancelled'; state['cancelled_at'] = _now(); _save(state)
            return {'handled': False, 'reason': 'expired'}
        if gid != PREVIEW_GROUP_ID or uid != APPROVER_USER_ID or not valid or reply_id != str(state.get('preview_message_id') or '') or command not in {APPROVAL_TEXT, CANCEL_TEXT}:
            return {'handled': False, 'reason': 'gate_mismatch'}
        state['approver'] = uid; state['inbound_message_id'] = str(body.get('message_id') or '')
        if command == CANCEL_TEXT:
            state['status'] = 'cancelled'; state['cancelled_at'] = _now(); _save(state); _sync_delivery(state)
            return {'handled': True, 'status': 'cancelled', 'delivery_path': state.get('delivery_path', '')}
        state['status'] = 'dispatching'; state['approved_at'] = _now(); _save(state)
        result = _dispatch_locked(state)
        return {'handled': True, 'status': result['status'], 'failed_group_ids': result.get('failed_group_ids', [])}


def resume_dispatch(run_id: str) -> dict[str, Any]:
    """Explicit recovery for a process that died after entering dispatching."""
    with _locked():
        state = _load()
        if not state or str(state.get('run_id') or '') != str(run_id) or state.get('status') not in {'dispatching', 'failed'}:
            return {'ok': False, 'reason': 'not_resumable'}
        state['status'] = 'dispatching'
        _save(state)
        return _dispatch_locked(state)


def active_pending() -> dict[str, Any] | None:
    with _locked():
        state = _load()
        return state if state and state.get('status') == 'pending' else None


# Descriptive aliases kept on the canonical owner for callers/tests.
prepare_launch_notice_preview = prepare_preview
handle_inbound_message = handle_message
