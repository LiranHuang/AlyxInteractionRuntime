from __future__ import annotations

import fcntl
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from qq_agent_service.app.group_level_quota import current_quota_day
from qq_agent_service.app.merit_ledger import STATE_DIR as MERIT_STATE_DIR, append_audit
from qq_agent_service.app.merit_wallet import MeritError, deduct_merit
from qq_agent_service.app.time_service import beijing_iso

OVERAGE_COST_PER_CHAT = 1
STATE_PATH = MERIT_STATE_DIR / 'quota_overage.json'
LOCK_PATH = MERIT_STATE_DIR / 'quota_overage.lock'
CONFIRM_TEXTS = {'继续', '继续对话', '确认继续', '确认扣除', '扣功勋继续', '同意继续', '继续聊天'}
CANCEL_TEXTS = {'取消', '不继续', '算了', '停止', '取消继续'}


class OverageLock:
    def __enter__(self):
        MERIT_STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._fh = LOCK_PATH.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


def _load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else dict(default)
    except Exception:
        return dict(default)


def _save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.stem + '.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def _empty_state() -> dict[str, Any]:
    return {'version': 2, 'confirmations': {}, 'pending': {}, 'charges': []}


def _day_key(day: str | None = None) -> str:
    return str(day or current_quota_day()).strip()


def _confirm_key(user_id: str, day: str) -> str:
    return f'user:{str(user_id or "").strip()}:day:{day}'


def _pending_key(user_id: str, group_id: str | None, day: str) -> str:
    return f'user:{str(user_id or "").strip()}:group:{str(group_id or "").strip()}:day:{day}'


def _norm_text(text: str) -> str:
    return str(text or '').strip().lower().replace(' ', '')


def is_overage_confirm_text(text: str) -> bool:
    normalized = _norm_text(text)
    return normalized in {x.lower().replace(' ', '') for x in CONFIRM_TEXTS}


def is_overage_cancel_text(text: str) -> bool:
    normalized = _norm_text(text)
    return normalized in {x.lower().replace(' ', '') for x in CANCEL_TEXTS}


def has_overage_confirmation(user_id: str, *, day: str | None = None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    quota_day = _day_key(day)
    with OverageLock():
        data = _load_json(STATE_PATH, _empty_state())
        return isinstance((data.get('confirmations') or {}).get(_confirm_key(uid, quota_day)), dict)


def request_overage_confirmation(user_id: str, group_id: str | None, content: str, message_id: str | None = None, *, quota_info: dict[str, Any] | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    day = _day_key(str((quota_info or {}).get('date') or ''))
    if not uid:
        return {'ok': False, 'error': 'missing_user_id'}
    with OverageLock():
        data = _load_json(STATE_PATH, _empty_state())
        pending = data.setdefault('pending', {})
        pending[_pending_key(uid, gid, day)] = {
            'user_id': uid,
            'group_id': gid,
            'date': day,
            'content': str(content or ''),
            'message_id': str(message_id or ''),
            'quota': (quota_info or {}).get('quota'),
            'used': (quota_info or {}).get('used'),
            'created_at': beijing_iso(),
        }
        _save_json(STATE_PATH, data)
    append_audit('quota_overage_confirmation_requested', {'user_id': uid, 'group_id': gid, 'date': day, 'message_id': str(message_id or '')})
    return {'ok': True, 'date': day}


def pop_pending_overage(user_id: str, group_id: str | None, *, day: str | None = None, confirm: bool = False) -> dict[str, Any] | None:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    quota_day = _day_key(day)
    if not uid:
        return None
    with OverageLock():
        data = _load_json(STATE_PATH, _empty_state())
        pending = data.setdefault('pending', {})
        key = _pending_key(uid, gid, quota_day)
        item = pending.pop(key, None)
        if confirm:
            data.setdefault('confirmations', {})[_confirm_key(uid, quota_day)] = {
                'user_id': uid,
                'date': quota_day,
                'confirmed_at': beijing_iso(),
                'group_id': gid,
            }
        _save_json(STATE_PATH, data)
    if confirm:
        append_audit('quota_overage_confirmed', {'user_id': uid, 'group_id': gid, 'date': quota_day, 'has_pending': isinstance(item, dict)})
    return item if isinstance(item, dict) else None


def charge_overage_merit(user_id: str, group_id: str | None, cost: int = 1, *, quota_info: dict[str, Any] | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    amount = max(1, int(cost or 1)) * OVERAGE_COST_PER_CHAT
    if not uid:
        return {'ok': False, 'error': 'missing_user_id', 'amount': amount}
    day = _day_key(str((quota_info or {}).get('date') or ''))
    try:
        with OverageLock():
            data = _load_json(STATE_PATH, _empty_state())
            if not isinstance(data.setdefault('confirmations', {}).get(_confirm_key(uid, day)), dict):
                return {'ok': False, 'error': 'confirmation_required', 'amount': amount}
            wallet, tx = deduct_merit(uid, amount, f'{day} Alyx 超额对话自动扣除（{amount} 次）', 'quota_overage', tx_type='quota_overage')
            charges = data.setdefault('charges', [])
            charges.append({
                'created_at': beijing_iso(),
                'user_id': uid,
                'group_id': gid,
                'date': day,
                'amount': amount,
                'tx_id': str(tx.get('tx_id') or ''),
                'quota': (quota_info or {}).get('quota'),
                'used': (quota_info or {}).get('used'),
            })
            if len(charges) > 1000:
                del charges[:-1000]
            _save_json(STATE_PATH, data)
    except MeritError as exc:
        return {'ok': False, 'error': str(exc), 'amount': amount}
    append_audit('quota_overage_merit_charged', {'user_id': uid, 'group_id': gid, 'date': day, 'amount': amount, 'tx_id': tx.get('tx_id')})
    return {'ok': True, 'amount': amount, 'wallet_available': int(wallet.get('available', 0) or 0), 'tx_id': str(tx.get('tx_id') or '')}


def overage_confirmation_prompt(quota_info: dict[str, Any] | None = None) -> str:
    quota = int((quota_info or {}).get('quota', 0) or 0)
    return f'今日免费 Alyx 对话额度已用完喵。你当前每日额度是 {quota} 次；继续对话将按 1 次 = 1 功勋自动扣除。回复“继续对话”确认并继续，回复“取消”停止。'


def overage_confirmation_text(amount: int, wallet_available: int | None = None) -> str:
    suffix = f'当前可用功勋 {wallet_available}。' if wallet_available is not None else ''
    return f'已扣除 {int(amount)} 功勋用于本次超额 Alyx 对话。{suffix}'.strip()


def overage_insufficient_text() -> str:
    return '今日免费 Alyx 对话额度已用完喵；继续对话需要每条 1 功勋，但你的可用功勋不足。鹿管签到或参与活动可获得功勋。'
