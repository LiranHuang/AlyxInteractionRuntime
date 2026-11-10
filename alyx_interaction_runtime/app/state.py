from __future__ import annotations

import json
import hashlib
import time
import uuid
import threading
import os
import errno
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_state_root
from alyx_interaction_runtime.app.process_locks import StateLock, try_file_lock, unlock_file

STATE_PATH = get_state_root() / 'conversation_state.json'
RATE_LIMIT_PATH = get_state_root() / 'rate_limit_state.json'
_STATE_LOCK = StateLock()
_PROCESS_ID = uuid.uuid4().hex
_ACTIVE_ADMISSIONS: set[str] = set()
_ADMISSION_LOCKS: dict[str, Any] = {}


def _state_transaction(fn):
    @wraps(fn)
    def guarded(*args, **kwargs):
        with _STATE_LOCK.hold(STATE_PATH.with_suffix(STATE_PATH.suffix + '.lock')):
            return fn(*args, **kwargs)
    return guarded


def _private_identity(value: str | None, name: str) -> str:
    result = str(value or '').strip()
    if not result or len(result) > 256 or any(ord(ch) < 32 for ch in result):
        raise ValueError(f'invalid {name}')
    return result


def conversation_key(user_id: str | None, group_id: str | None) -> str:
    """Legacy per-speaker state key for recent context and rate limits."""
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    if gid:
        return f'g:{gid}:u:{uid}'
    return f'p:{uid}'


def model_conversation_key(user_id: str | None, group_id: str | None) -> str:
    """Canonical AIR conversation: one shared session per group, one per private peer."""
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    if gid:
        return f'group:{gid}'
    return f'private:{uid}'


def _load() -> dict[str, Any]:
    try:
        if not STATE_PATH.exists():
            return {}
        data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('invalid conversation state')
        return data
    except Exception as exc:
        raise RuntimeError('conversation state unreadable') from exc


def _save(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(STATE_PATH)


@_state_transaction
def append_turn(user_id: str | None, group_id: str | None, role: str, content: str, *, keep: int = 20, instruction_interaction: bool = False, account_id: str | None = None, message_id: str | None = None, entry_id: str | None = None) -> None:
    key = conversation_key(user_id, group_id)
    data = _load()
    rows = data.get(key) if isinstance(data.get(key), list) else []
    row = {'role': str(role or 'user'), 'content': str(content or '')}
    # Callers commonly forward an empty account string for unscoped turns.
    account_id = account_id if str(account_id or '').strip() else None
    message_id = message_id if str(message_id or '').strip() else None
    entry_id = entry_id if str(entry_id or '').strip() else None
    if account_id is not None:
        row['account_id'] = _private_identity(account_id, 'account')
    if message_id is not None:
        row['message_id'] = _private_identity(message_id, 'message')
    if entry_id is not None:
        entry = _private_identity(entry_id, 'entry')
        if account_id is None or str(group_id or '').strip():
            raise ValueError('private entry identity requires an account')
        if any(isinstance(existing, dict) and existing.get('account_id') == row['account_id']
               and existing.get('event_entry_id') == entry for existing in rows):
            raise RuntimeError('private entry identity collision')
        row['event_entry_id'] = entry
    if instruction_interaction and not str(group_id or '').strip():
        row.update(instruction_interaction=True, instruction_id=uuid.uuid4().hex)
    rows.append(row)
    # Never evict a tagged unread command merely because ordinary turns arrive.
    # Consumed/ordinary history remains bounded; unread commands retain order.
    tail_start = max(0, len(rows) - max(2, int(keep)))
    data[key] = [row for index, row in enumerate(rows)
                 if index >= tail_start or (isinstance(row, dict)
                    and row.get('instruction_interaction') is True
                    and not row.get('instruction_consumed'))]
    _save(data)


@_state_transaction
def append_private_outbound_once(account_id: str, user_id: str, delivery_id: str, text: str,
                                 message_id: str | None = None, instruction_interaction: bool = True) -> dict[str, bool]:
    """Atomically record one confirmed delivery and its durable deduplication receipt."""
    account = _private_identity(account_id, 'account')
    user = _private_identity(user_id, 'user')
    delivery = _private_identity(delivery_id, 'delivery')
    message = _private_identity(message_id, 'message') if message_id is not None else None
    if not isinstance(text, str) or not text.strip() or not isinstance(instruction_interaction, bool):
        raise ValueError('invalid private outbound content')
    data = _load()
    receipts = data.setdefault('__private_outbound_receipts__', {})
    if not isinstance(receipts, dict):
        raise RuntimeError('invalid private outbound receipts')
    key = json.dumps([account, user, delivery], ensure_ascii=False, separators=(',', ':'))
    encoded = json.dumps([text, message, instruction_interaction], ensure_ascii=False, separators=(',', ':'))
    digest = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
    if key in receipts:
        if receipts[key] != digest:
            raise RuntimeError('private outbound delivery identity collision')
        return {'recorded': False, 'duplicate': True}
    rows = data.setdefault(conversation_key(user, ''), [])
    if not isinstance(rows, list):
        raise RuntimeError('invalid private conversation')
    row = {'role': 'assistant', 'content': text, 'account_id': account}
    if message is not None:
        row['message_id'] = message
    if instruction_interaction:
        row.update(instruction_interaction=True, instruction_id=uuid.uuid4().hex)
    rows.append(row)
    tail_start = max(0, len(rows) - 20)
    data[conversation_key(user, '')] = [item for index, item in enumerate(rows)
        if index >= tail_start or (isinstance(item, dict) and item.get('instruction_interaction') is True
                                   and not item.get('instruction_consumed'))]
    receipts[key] = digest
    _save(data)
    return {'recorded': True, 'duplicate': False}


@_state_transaction
def append_private_instruction_pair(account_id: str, user_id: str, user_text: str, assistant_text: str,
                                    inbound_message_id: str | None = None, outbound_message_id: str | None = None) -> dict[str, Any]:
    account = _private_identity(account_id, 'account')
    user = _private_identity(user_id, 'user')
    inbound = _private_identity(inbound_message_id, 'message') if inbound_message_id else None
    outbound = _private_identity(outbound_message_id, 'message') if outbound_message_id else None
    if not isinstance(user_text, str) or not isinstance(assistant_text, str) or not user_text.strip() or not assistant_text.strip():
        raise ValueError('invalid instruction pair')
    data = _load()
    key = conversation_key(user, '')
    rows = data.setdefault(key, [])
    if not isinstance(rows, list):
        raise RuntimeError('invalid private conversation')
    if inbound:
        matches = [r for r in rows if isinstance(r, dict) and r.get('account_id') == account and r.get('pair_inbound_id') == inbound]
        if matches:
            if len(matches) != 2 or [(r.get('role'), r.get('content')) for r in matches] != [('user', user_text), ('assistant', assistant_text)] or matches[1].get('message_id') != outbound:
                raise RuntimeError('private instruction identity collision')
            return {'recorded': False, 'duplicate': True}
        if any(isinstance(r, dict) and r.get('account_id') == account and r.get('message_id') == inbound for r in rows):
            raise RuntimeError('private instruction identity collision')
    pair = []
    pair_id = uuid.uuid4().hex
    for role, text, mid in (('user', user_text, inbound), ('assistant', assistant_text, outbound)):
        row = {'role': role, 'content': text, 'account_id': account, 'instruction_interaction': True,
               'instruction_id': uuid.uuid4().hex, 'pair_id': pair_id}
        if mid:
            row['message_id'] = mid
        if inbound:
            row['pair_inbound_id'] = inbound
        pair.append(row)
    rows.extend(pair)
    _save(data)
    return {'recorded': True, 'duplicate': False}


@_state_transaction
def mark_private_instruction_turn(user_id: str | None, text: str, *, account_id: str | None = None, message_id: str | None = None, entry_id: str | None = None) -> bool:
    """Tag the matching inbound command after its plugin has classified it."""
    key = conversation_key(user_id, '')
    data = _load()
    rows = data.get(key) if isinstance(data.get(key), list) else []
    account = _private_identity(account_id, 'account') if account_id is not None else None
    mid = _private_identity(message_id, 'message') if message_id is not None else None
    entry = _private_identity(entry_id, 'entry') if entry_id is not None else None
    if entry is not None and account is None:
        raise ValueError('private entry identity requires an account')
    if account is not None and mid is None and entry is None:
        raise ValueError('message or entry id required for account-scoped marking')
    matches = [row for row in rows if isinstance(row, dict) and row.get('role') == 'user'
               and row.get('content') == text and row.get('account_id') == account
               and (mid is None or row.get('message_id') == mid)
               and (entry is None or row.get('event_entry_id') == entry)]
    if (mid is not None or entry is not None) and len(matches) > 1:
        raise RuntimeError('ambiguous private instruction message')
    for row in reversed(matches):
        if not row.get('instruction_id'):
            row.update(instruction_interaction=True, instruction_id=uuid.uuid4().hex)
            _save(data)
        return True
    return False


def _private_unread_rows(data: dict[str, Any], user_id: str | None, account_id: str | None) -> list[dict[str, str]]:
    sensitive = ('密码', '验证码', '登录码', '登录凭据', 'token', 'cookie', '密钥', 'apikey', 'api key', '2fa', '私钥')
    rows = data.get(conversation_key(user_id, ''))
    rows = rows if isinstance(rows, list) else []
    result = []
    pair_keys = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = str(row.get('content') or '').strip()
        if (row.get('account_id') != account_id or row.get('role') not in {'user', 'assistant'}
                or row.get('instruction_interaction') is not True or row.get('instruction_consumed')
                or not row.get('instruction_id') or not text
                or any(marker in text.lower() for marker in sensitive)):
            continue
        item = {'id': str(row['instruction_id']), 'role': str(row.get('role') or ''), 'text': text}
        if str(row.get('message_id') or '').strip():
            item['message_id'] = str(row['message_id']).strip()
        else:
            item['entry_id'] = str(row['instruction_id'])
        result.append(item)
        pair_id = str(row.get('pair_id') or '').strip()
        inbound = str(row.get('pair_inbound_id') or '').strip()
        pair_keys.append(('pair', pair_id) if pair_id else ('inbound', inbound) if inbound else None)
    # Preserve FIFO and never split a known pair, even if malformed legacy rows
    # are non-adjacent. Extend only through the pair crossing the boundary.
    end = min(12, len(result))
    while end < len(result):
        selected = {key for key in pair_keys[:end] if key is not None}
        later = [index for index in range(end, len(result)) if pair_keys[index] in selected]
        if not later:
            break
        end = later[-1] + 1
    return result[:end]


@_state_transaction
def private_unread_instruction_turns(user_id: str | None, *, account_id: str | None = None) -> list[dict[str, str]]:
    """Return eligible unread turns, isolated by explicit account when provided."""
    account = _private_identity(account_id, 'account') if account_id is not None else None
    return _private_unread_rows(_load(), user_id, account)


@_state_transaction
def consume_private_instruction_turns(user_id: str | None, ids: list[str]) -> None:
    data = _load()
    rows = data.get(conversation_key(user_id, ''))
    if not isinstance(rows, list):
        return
    selected = set(ids)
    for row in rows:
        if isinstance(row, dict) and row.get('account_id') is None and row.get('instruction_id') in selected:
            row['instruction_consumed'] = True
    _save(data)


def _private_admission_lock(admission: str) -> Path:
    return STATE_PATH.parent / 'private-admission-locks' / (hashlib.sha256(admission.encode('utf-8')).hexdigest() + '.lock')


@_state_transaction
def reserve_private_instruction_turns(account_id: str, user_id: str, admission_id: str) -> list[dict[str, str]]:
    """Persist a FIFO snapshot before opening its durable task admission."""
    account = _private_identity(account_id, 'account')
    user = _private_identity(user_id, 'user')
    admission = _private_identity(admission_id, 'admission')
    data = _load()
    reservations = data.setdefault('__private_instruction_reservations__', {})
    if not isinstance(reservations, dict):
        raise RuntimeError('invalid private instruction reservations')
    key = json.dumps([account, user], ensure_ascii=False, separators=(',', ':'))
    existing = reservations.get(key)
    if existing and existing.get('admission_id') not in _ACTIVE_ADMISSIONS:
        prior = existing.get('admission_id')
        if isinstance(prior, str) and prior:
            result = finish_private_instruction_reservation(account, user, prior)
            if result.get('state') in {'committed', 'cancelled'}:
                data = _load()
                reservations = data.setdefault('__private_instruction_reservations__', {})
                existing = reservations.get(key)
    if existing:
        raise RuntimeError('private instruction reservation already active')
    else:
        if any(isinstance(item, dict) and item.get('account_id') == account
               and item.get('admission_id') == admission for item in reservations.values()):
            raise RuntimeError('private admission identity collision')
        rows = _private_unread_rows(data, user, account)
        if len({row['id'] for row in rows}) != len(rows):
            raise RuntimeError('duplicate private instruction identity')
    handle = try_file_lock(_private_admission_lock(admission))
    if handle is None:
        raise RuntimeError('private admission is active')
    _ADMISSION_LOCKS[admission] = handle
    _ACTIVE_ADMISSIONS.add(admission)
    try:
        if not existing:
            reservations[key] = {'account_id': account, 'user_id': user, 'admission_id': admission,
                                 'process_id': _PROCESS_ID, 'rows': rows, 'lock_version': 1}
            _save(data)
        from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime
        receipt = get_air_task_runtime().open_admission(account, admission)
        if receipt.get('state') != 'open':
            raise RuntimeError('private instruction admission is not open')
    except BaseException:
        _ACTIVE_ADMISSIONS.discard(admission)
        unlock_file(_ADMISSION_LOCKS.pop(admission))
        raise
    return [dict(row) for row in rows]


@_state_transaction
def finish_private_instruction_reservation(account_id: str, user_id: str, admission_id: str) -> dict[str, Any]:
    """Settle only a durable receipt and a matching compiled task snapshot."""
    account = _private_identity(account_id, 'account')
    user = _private_identity(user_id, 'user')
    admission = _private_identity(admission_id, 'admission')
    data = _load()
    reservations = data.get('__private_instruction_reservations__')
    key = json.dumps([account, user], ensure_ascii=False, separators=(',', ':'))
    reservation = reservations.get(key) if isinstance(reservations, dict) else None
    if not isinstance(reservation, dict) or reservation.get('admission_id') != admission:
        return {'state': 'reservation_missing'}
    from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime
    runtime = get_air_task_runtime()
    local_handle = _ADMISSION_LOCKS.pop(admission, None)
    _ACTIVE_ADMISSIONS.discard(admission)
    if local_handle is not None:
        unlock_file(local_handle)
    handle = None
    if reservation.get('lock_version') == 1:
        handle = try_file_lock(_private_admission_lock(admission))
        if handle is None:
            return {'state': 'owner_active'}
    else:
        task = runtime.admission_task(account, admission)
        if task is None:
            return {'state': 'owner_unknown'}
    try:
        receipt = runtime.recover_admission(account, admission)
    finally:
        if handle is not None:
            unlock_file(handle)
    if receipt.get('state') == 'committed':
        task = runtime.admission_task(account, admission)
        if not isinstance(task, dict) or task.get('task_id') != receipt.get('task_id'):
            raise RuntimeError('private admission task missing')
        payload = task.get('payload')
        rows = reservation.get('rows')
        if not isinstance(payload, dict) or not isinstance(rows, list) or payload.get('private_instruction_context', []) != rows:
            raise RuntimeError('private instruction snapshot mismatch')
        speaker = payload.get('current_speaker')
        if not isinstance(speaker, dict) or str(speaker.get('user_id') or '').strip() != user or str(speaker.get('group_id') or '').strip().lower() not in ('', 'private'):
            raise RuntimeError('private instruction task identity mismatch')
        if rows:
            from alyx_interaction_runtime.app.air_model_request import _prompt_plan_for_payload
            _, plan = _prompt_plan_for_payload(dict(payload))
            block = next((block.content for block in plan.blocks if block.block_id == 'private_instruction_context'), '') if plan else ''
            request = payload.get('model_request')
            content = request.get('content') if isinstance(request, dict) else None
            actual = content[0].get('text') if isinstance(content, list) and content and isinstance(content[0], dict) else None
            if not block or not isinstance(actual, str) or block not in actual:
                raise RuntimeError('private instruction snapshot not rendered')
        ids = {row['id'] for row in rows}
        state_rows = data.get(conversation_key(user, ''))
        matched = [row for row in state_rows or [] if isinstance(row, dict) and row.get('account_id') == account and row.get('instruction_id') in ids]
        if len(matched) != len(ids) or any(row.get('instruction_consumed') for row in matched):
            raise RuntimeError('private instruction reserved rows changed')
        actual_rows = []
        for row in matched:
            item = {'id': str(row['instruction_id']), 'role': str(row.get('role') or ''),
                    'text': str(row.get('content') or '').strip()}
            if str(row.get('message_id') or '').strip():
                item['message_id'] = str(row['message_id']).strip()
            else:
                item['entry_id'] = str(row['instruction_id'])
            actual_rows.append(item)
        if actual_rows != rows:
            raise RuntimeError('private instruction reserved rows changed')
        for row in matched:
            row['instruction_consumed'] = True
    elif receipt.get('state') != 'cancelled':
        raise RuntimeError('unexpected private admission state')
    del reservations[key]
    _save(data)
    return receipt


@_state_transaction
def get_recent(user_id: str | None, group_id: str | None, limit: int = 3) -> list[dict[str, Any]]:
    key = conversation_key(user_id, group_id)
    data = _load()
    rows = data.get(key) if isinstance(data.get(key), list) else []
    return [x for x in rows[-max(1, int(limit)) :] if isinstance(x, dict)]


def check_rate_limit(user_id: str | None, group_id: str | None, *, skip: bool = False, min_interval_seconds: float = 0.9) -> bool:
    if skip:
        return True
    key = conversation_key(user_id, group_id)
    now = float(time.time())
    try:
        data = json.loads(RATE_LIMIT_PATH.read_text(encoding='utf-8')) if RATE_LIMIT_PATH.exists() else {}
    except Exception:
        data = {}
    last = float((data or {}).get(key, 0) or 0)
    if last and now - last < max(0.1, float(min_interval_seconds)):
        return False
    data = data if isinstance(data, dict) else {}
    data[key] = now
    RATE_LIMIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RATE_LIMIT_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    return True
