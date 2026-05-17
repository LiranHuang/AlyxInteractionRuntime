from __future__ import annotations

import contextlib
import hashlib
import json
import time
from pathlib import Path
from typing import Any

try:
    import fcntl  # type: ignore
except Exception:  # pragma: no cover
    fcntl = None  # type: ignore

from qq_agent_service.app.audit_logger import audit

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LEDGER_PATH = SERVICE_ROOT / 'state' / 'qqma_delivery_ledger.json'
LOCK_PATH = SERVICE_ROOT / 'state' / 'qqma_delivery_ledger.lock'
ACTIVE_STATUSES = {'waiting', 'candidate', 'sending', 'failed'}
TERMINAL_STATUSES = {'sent', 'suppressed_duplicate', 'expired'}
DEFAULT_EXPIRE_SECONDS = 3600


def _now_ms() -> int:
    return int(time.time() * 1000)


@contextlib.contextmanager
def _locked_state() -> Any:
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_PATH.open('a+', encoding='utf-8') as lock_f:
        if fcntl is not None:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
        try:
            state = _read_state_unlocked()
            yield state
            _write_state_unlocked(state)
        finally:
            if fcntl is not None:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


def _read_state_unlocked() -> dict[str, Any]:
    if not LEDGER_PATH.exists():
        return {'version': 1, 'items': []}
    try:
        data = json.loads(LEDGER_PATH.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return {'version': 1, 'items': []}
        items = data.get('items') if isinstance(data.get('items'), list) else []
        return {'version': int(data.get('version') or 1), 'items': [x for x in items if isinstance(x, dict)]}
    except Exception:
        return {'version': 1, 'items': []}


def _write_state_unlocked(state: dict[str, Any]) -> None:
    items = state.get('items') if isinstance(state.get('items'), list) else []
    # Keep the durable ledger bounded; terminal entries older than 24h are audit-only noise.
    cutoff_ms = _now_ms() - 24 * 3600 * 1000
    kept: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        status = str(item.get('status') or '')
        updated = int(item.get('updated_ms') or item.get('created_ms') or 0)
        if status in TERMINAL_STATUSES and updated and updated < cutoff_ms:
            continue
        kept.append(item)
    tmp = LEDGER_PATH.with_suffix(LEDGER_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps({'version': 1, 'items': kept}, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(LEDGER_PATH)


def reply_hash(text: str, media_paths: list[str] | None = None) -> str:
    payload = json.dumps({'text': ' '.join(str(text or '').split()), 'media': [str(x or '').strip() for x in (media_paths or []) if str(x or '').strip()]}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _item_id(inbound_message_id: str, source_message_id: str, rh: str) -> str:
    raw = json.dumps({'inbound_message_id': inbound_message_id, 'source_message_id': source_message_id, 'reply_hash': rh}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def _find_waiting(items: list[dict[str, Any]], inbound_message_id: str) -> dict[str, Any] | None:
    for item in reversed(items):
        if str(item.get('inbound_message_id') or '') == str(inbound_message_id or '') and str(item.get('status') or '') == 'waiting':
            return item
    return None


def create_waiting(*, request_id: str = '', inbound_message_id: str, session_key: str = '', conversation_id: str = '', scene: str, target_id: str, user_id: str = '', group_id: str = '', display_name: str = '', sender_card: str = '', nickname: str = '', current_user_message: str = '', sent_after_ms: int = 0, expire_seconds: int = DEFAULT_EXPIRE_SECONDS) -> dict[str, Any]:
    inbound = str(inbound_message_id or '').strip()
    if not inbound:
        return {'ok': False, 'reason': 'missing_inbound_message_id'}
    now = _now_ms()
    with _locked_state() as state:
        items = state.setdefault('items', [])
        existing = _find_waiting(items, inbound)
        if existing:
            existing.update({
                'request_id': str(request_id or existing.get('request_id') or ''),
                'session_key': str(session_key or existing.get('session_key') or ''),
                'conversation_id': str(conversation_id or existing.get('conversation_id') or ''),
                'scene': str(scene or existing.get('scene') or ''),
                'target_id': str(target_id or existing.get('target_id') or ''),
                'updated_ms': now,
            })
            audit('qqma_reply_ledger_waiting_updated', inbound_message_id=inbound, session_key=str(existing.get('session_key') or ''), target_id=str(existing.get('target_id') or ''))
            return {'ok': True, 'item': dict(existing), 'created': False}
        item = {
            'id': f'wait-{inbound}',
            'status': 'waiting',
            'request_id': str(request_id or ''),
            'inbound_message_id': inbound,
            'session_key': str(session_key or ''),
            'conversation_id': str(conversation_id or ''),
            'scene': 'group' if str(scene or '') == 'group' else 'private',
            'target_id': str(target_id or ''),
            'user_id': str(user_id or ''),
            'group_id': str(group_id or ''),
            'display_name': str(display_name or ''),
            'sender_card': str(sender_card or ''),
            'nickname': str(nickname or ''),
            'current_user_message': str(current_user_message or '')[:500],
            'sent_after_ms': int(sent_after_ms or now - 1000),
            'expire_at_ms': now + max(60, int(expire_seconds or DEFAULT_EXPIRE_SECONDS)) * 1000,
            'created_ms': now,
            'updated_ms': now,
        }
        items.append(item)
    audit('qqma_reply_ledger_waiting', inbound_message_id=inbound, session_key=str(session_key or ''), scene=str(scene or ''), target_id=str(target_id or ''))
    return {'ok': True, 'item': item, 'created': True}


def record_candidate(*, inbound_message_id: str, session_key: str = '', scene: str, target_id: str, text: str = '', media_paths: list[str] | None = None, source: str = '', source_message_id: str = '', assistant_ts: int = 0, user_id: str = '', group_id: str = '', display_name: str = '', sender_card: str = '', nickname: str = '') -> dict[str, Any]:
    inbound = str(inbound_message_id or '').strip()
    msg = str(text or '').strip()
    medias = [str(x or '').strip() for x in (media_paths or []) if str(x or '').strip()]
    if not inbound:
        return {'ok': False, 'status': 'failed', 'reason': 'missing_inbound_message_id'}
    if not msg and not medias:
        return {'ok': False, 'status': 'failed', 'reason': 'empty_candidate'}
    rh = reply_hash(msg, medias)
    source_id = str(source_message_id or assistant_ts or source or '').strip()
    cid = _item_id(inbound, source_id, rh)
    now = _now_ms()
    with _locked_state() as state:
        items = state.setdefault('items', [])
        waiting = _find_waiting(items, inbound)
        base = dict(waiting or {})
        for item in items:
            if str(item.get('inbound_message_id') or '') != inbound:
                continue
            if str(item.get('reply_hash') or '') != rh:
                continue
            status = str(item.get('status') or '')
            if status == 'sent':
                item['updated_ms'] = now
                audit('qqma_reply_ledger_duplicate_suppressed', inbound_message_id=inbound, reply_hash=rh[:12], existing_status=status, source=str(source or ''))
                return {'ok': True, 'status': 'suppressed_duplicate', 'item': dict(item), 'duplicate': True}
            if status in {'candidate', 'sending'}:
                audit('qqma_reply_ledger_duplicate_suppressed', inbound_message_id=inbound, reply_hash=rh[:12], existing_status=status, source=str(source or ''))
                return {'ok': True, 'status': status, 'item': dict(item), 'duplicate': True}
        item = {
            'id': cid,
            'status': 'candidate',
            'request_id': str(base.get('request_id') or ''),
            'inbound_message_id': inbound,
            'session_key': str(session_key or base.get('session_key') or ''),
            'conversation_id': str(base.get('conversation_id') or ''),
            'scene': 'group' if str(scene or base.get('scene') or '') == 'group' else 'private',
            'target_id': str(target_id or base.get('target_id') or ''),
            'user_id': str(user_id or base.get('user_id') or ''),
            'group_id': str(group_id or base.get('group_id') or ''),
            'display_name': str(display_name or base.get('display_name') or ''),
            'sender_card': str(sender_card or base.get('sender_card') or ''),
            'nickname': str(nickname or base.get('nickname') or ''),
            'text': msg,
            'media_paths': medias,
            'reply_hash': rh,
            'source': str(source or ''),
            'source_message_id': source_id,
            'assistant_ts': int(assistant_ts or 0),
            'sent_after_ms': int(base.get('sent_after_ms') or now - 1000),
            'expire_at_ms': int(base.get('expire_at_ms') or now + DEFAULT_EXPIRE_SECONDS * 1000),
            'created_ms': now,
            'updated_ms': now,
            'attempts': 0,
        }
        items.append(item)
    audit('qqma_reply_ledger_candidate', inbound_message_id=inbound, reply_hash=rh[:12], source=str(source or ''), scene=str(item.get('scene') or ''), target_id=str(item.get('target_id') or ''), has_text=bool(msg), media_count=len(medias))
    return {'ok': True, 'status': 'candidate', 'item': item, 'duplicate': False}


def claim_sending(item_id: str, *, source: str = '', stale_after_ms: int = 30000) -> dict[str, Any]:
    now = _now_ms()
    with _locked_state() as state:
        for item in state.setdefault('items', []):
            if str(item.get('id') or '') != str(item_id or ''):
                continue
            status = str(item.get('status') or '')
            sending_started = int(item.get('sending_started_ms') or 0)
            if status == 'sending' and sending_started and now - sending_started < max(1000, int(stale_after_ms or 30000)):
                audit('qqma_reply_ledger_send_claim_busy', inbound_message_id=str(item.get('inbound_message_id') or ''), reply_hash=str(item.get('reply_hash') or '')[:12], source=str(source or ''), age_ms=now - sending_started)
                return {'ok': False, 'reason': 'send_in_progress', 'item': dict(item)}
            if status not in {'candidate', 'failed', 'sending'}:
                return {'ok': False, 'reason': f'not_sendable:{status}', 'item': dict(item)}
            item['status'] = 'sending'
            item['updated_ms'] = now
            item['sending_started_ms'] = now
            item['sending_source'] = str(source or '')
            item['attempts'] = int(item.get('attempts') or 0) + 1
            audit('qqma_reply_ledger_send_claimed', inbound_message_id=str(item.get('inbound_message_id') or ''), reply_hash=str(item.get('reply_hash') or '')[:12], source=str(source or ''), previous_status=status)
            return {'ok': True, 'item': dict(item), 'previous_status': status}
    return {'ok': False, 'reason': 'item_not_found'}


def mark_sent(item_id: str, result: dict[str, Any] | None = None) -> dict[str, Any]:
    now = _now_ms()
    result = result if isinstance(result, dict) else {}
    with _locked_state() as state:
        items = state.setdefault('items', [])
        sent_item: dict[str, Any] | None = None
        for item in items:
            if str(item.get('id') or '') == str(item_id or ''):
                item['status'] = 'sent'
                item['updated_ms'] = now
                item['sent_ms'] = now
                item['outbound_result'] = {k: result.get(k) for k in ['success', 'skipped', 'reason', 'status_code', 'message_id'] if k in result}
                sent_item = item
                break
        if sent_item is None:
            return {'ok': False, 'reason': 'item_not_found'}
        inbound = str(sent_item.get('inbound_message_id') or '')
        closed_waiting = 0
        for sibling in items:
            if sibling is sent_item:
                continue
            if str(sibling.get('inbound_message_id') or '') != inbound:
                continue
            if str(sibling.get('status') or '') == 'waiting':
                sibling['status'] = 'suppressed_duplicate'
                sibling['updated_ms'] = now
                sibling['closed_by_item_id'] = str(sent_item.get('id') or '')
                sibling['close_reason'] = 'candidate_sent_for_inbound'
                closed_waiting += 1
        audit('qqma_reply_ledger_sent', inbound_message_id=inbound, reply_hash=str(sent_item.get('reply_hash') or '')[:12], message_id=str(result.get('message_id') or ''), closed_waiting=closed_waiting)
        return {'ok': True, 'item': dict(sent_item), 'closed_waiting': closed_waiting}


def mark_failed(item_id: str, reason: str, result: dict[str, Any] | None = None) -> dict[str, Any]:
    now = _now_ms()
    result = result if isinstance(result, dict) else {}
    with _locked_state() as state:
        for item in state.setdefault('items', []):
            if str(item.get('id') or '') == str(item_id or ''):
                item['status'] = 'failed'
                item['updated_ms'] = now
                item['attempts'] = int(item.get('attempts') or 0) + 1
                item['last_error'] = str(reason or '')[:300]
                item['outbound_result'] = {k: result.get(k) for k in ['success', 'skipped', 'reason', 'status_code', 'message_id'] if k in result}
                audit('qqma_reply_ledger_failed', inbound_message_id=str(item.get('inbound_message_id') or ''), reply_hash=str(item.get('reply_hash') or '')[:12], reason=str(reason or '')[:120])
                return {'ok': True, 'item': dict(item)}
    return {'ok': False, 'reason': 'item_not_found'}

def mark_suppressed_duplicate(item_id: str, reason: str = 'outbound_duplicate_suppressed', result: dict[str, Any] | None = None) -> dict[str, Any]:
    now = _now_ms()
    result = result if isinstance(result, dict) else {}
    with _locked_state() as state:
        for item in state.setdefault('items', []):
            if str(item.get('id') or '') == str(item_id or ''):
                item['status'] = 'suppressed_duplicate'
                item['updated_ms'] = now
                item['suppressed_ms'] = now
                item['last_error'] = str(reason or '')[:300]
                item['outbound_result'] = {k: result.get(k) for k in ['success', 'skipped', 'reason', 'status_code', 'message_id'] if k in result}
                audit('qqma_reply_ledger_duplicate_suppressed', inbound_message_id=str(item.get('inbound_message_id') or ''), reply_hash=str(item.get('reply_hash') or '')[:12], reason=str(reason or '')[:120])
                return {'ok': True, 'item': dict(item)}
    return {'ok': False, 'reason': 'item_not_found'}


def mark_inbound_suppressed(inbound_message_id: str, reason: str = 'silent_no_reply') -> dict[str, Any]:
    inbound = str(inbound_message_id or '').strip()
    if not inbound:
        return {'ok': False, 'reason': 'missing_inbound_message_id'}
    now = _now_ms()
    changed = 0
    with _locked_state() as state:
        for item in state.setdefault('items', []):
            if str(item.get('inbound_message_id') or '') != inbound:
                continue
            if str(item.get('status') or '') in TERMINAL_STATUSES:
                continue
            item['status'] = 'suppressed_duplicate'
            item['updated_ms'] = now
            item['suppressed_ms'] = now
            item['close_reason'] = str(reason or 'silent_no_reply')[:300]
            changed += 1
    audit('qqma_reply_ledger_silent_suppressed', inbound_message_id=inbound, reason=str(reason or '')[:120], changed=changed)
    return {'ok': True, 'changed': changed}



def active_items(limit: int = 200) -> list[dict[str, Any]]:
    now = _now_ms()
    expired: list[str] = []
    with _locked_state() as state:
        items = state.setdefault('items', [])
        out: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            status = str(item.get('status') or '')
            if status not in ACTIVE_STATUSES:
                continue
            expire_at = int(item.get('expire_at_ms') or 0)
            if expire_at and expire_at < now:
                item['status'] = 'expired'
                item['updated_ms'] = now
                expired.append(str(item.get('inbound_message_id') or ''))
                continue
            if status == 'sending':
                sending_started = int(item.get('sending_started_ms') or item.get('updated_ms') or 0)
                if sending_started and now - sending_started > 30000:
                    item['status'] = 'failed'
                    item['updated_ms'] = now
                    item['last_error'] = 'stale_sending_recovered'
            out.append(dict(item))
            if len(out) >= limit:
                break
    for inbound in expired:
        audit('qqma_reply_ledger_expired', inbound_message_id=inbound)
    return out
