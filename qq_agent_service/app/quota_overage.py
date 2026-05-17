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


def _day_key(day: str | None = None) -> str:
    return str(day or current_quota_day()).strip()


def _confirm_key(user_id: str, day: str) -> str:
    return f'user:{str(user_id or "").strip()}:day:{day}'


def charge_overage_merit(user_id: str, group_id: str | None, cost: int = 1, *, quota_info: dict[str, Any] | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    amount = max(1, int(cost or 1)) * OVERAGE_COST_PER_CHAT
    if not uid:
        return {'ok': False, 'error': 'missing_user_id', 'amount': amount, 'first_confirmation': False}
    day = _day_key(str((quota_info or {}).get('date') or ''))
    try:
        with OverageLock():
            data = _load_json(STATE_PATH, {'version': 1, 'confirmations': {}, 'charges': []})
            confirmations = data.setdefault('confirmations', {})
            key = _confirm_key(uid, day)
            first_confirmation = not isinstance(confirmations.get(key), dict)
            wallet, tx = deduct_merit(uid, amount, f'{day} Alyx 超额对话自动扣除（{amount} 次）', 'quota_overage', tx_type='quota_overage')
            if first_confirmation:
                confirmations[key] = {'user_id': uid, 'date': day, 'first_confirmed_at': beijing_iso(), 'group_id': gid}
            charges = data.setdefault('charges', [])
            charges.append({
                'created_at': beijing_iso(),
                'user_id': uid,
                'group_id': gid,
                'date': day,
                'amount': amount,
                'first_confirmation': first_confirmation,
                'tx_id': str(tx.get('tx_id') or ''),
                'quota': (quota_info or {}).get('quota'),
                'used': (quota_info or {}).get('used'),
            })
            if len(charges) > 1000:
                del charges[:-1000]
            _save_json(STATE_PATH, data)
    except MeritError as exc:
        return {'ok': False, 'error': str(exc), 'amount': amount, 'first_confirmation': False}
    append_audit('quota_overage_merit_charged', {'user_id': uid, 'group_id': gid, 'date': day, 'amount': amount, 'first_confirmation': first_confirmation, 'tx_id': tx.get('tx_id')})
    return {'ok': True, 'amount': amount, 'first_confirmation': first_confirmation, 'wallet_available': int(wallet.get('available', 0) or 0), 'tx_id': str(tx.get('tx_id') or '')}


def overage_confirmation_text(amount: int, wallet_available: int | None = None) -> str:
    suffix = f'当前可用功勋 {wallet_available}。' if wallet_available is not None else ''
    return f'今日免费 Alyx 对话额度已用完喵。本次起超额对话将自动按 1 次 = 1 功勋扣除；今天只提醒这一次，之后不再确认。本次已扣除 {int(amount)} 功勋。{suffix}'.strip()
