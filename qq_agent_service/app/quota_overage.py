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

OVERAGE_DAILY_UNLOCK_COST = 1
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


def _empty_state() -> dict[str, Any]:
    return {'version': 3, 'charges': []}


def _day_key(day: str | None = None) -> str:
    return str(day or current_quota_day()).strip()


def _charges(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = data.setdefault('charges', [])
    if not isinstance(raw, list):
        data['charges'] = []
        return data['charges']
    return raw


def has_overage_unlock(user_id: str, *, day: str | None = None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    quota_day = _day_key(day)
    with OverageLock():
        data = _load_json(STATE_PATH, _empty_state())
        return any(
            isinstance(item, dict)
            and str(item.get('user_id') or '').strip() == uid
            and str(item.get('date') or '').strip() == quota_day
            and int(item.get('amount') or 0) > 0
            for item in _charges(data)
        )


def charge_overage_merit(user_id: str, group_id: str | None, cost: int = 1, *, quota_info: dict[str, Any] | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    amount = OVERAGE_DAILY_UNLOCK_COST
    if not uid:
        return {'ok': False, 'error': 'missing_user_id', 'amount': amount}
    day = _day_key(str((quota_info or {}).get('date') or ''))
    try:
        with OverageLock():
            data = _load_json(STATE_PATH, _empty_state())
            charges = _charges(data)
            if any(
                isinstance(item, dict)
                and str(item.get('user_id') or '').strip() == uid
                and str(item.get('date') or '').strip() == day
                and int(item.get('amount') or 0) > 0
                for item in charges
            ):
                append_audit('quota_overage_daily_unlock_reused', {'user_id': uid, 'group_id': gid, 'date': day})
                return {'ok': True, 'amount': 0, 'wallet_available': None, 'tx_id': '', 'already_unlocked': True}
            wallet, tx = deduct_merit(uid, amount, f'{day} Alyx 超额对话每日解锁', 'quota_overage', tx_type='quota_overage')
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
            data['version'] = 3
            _save_json(STATE_PATH, data)
    except MeritError as exc:
        return {'ok': False, 'error': str(exc), 'amount': amount}
    append_audit('quota_overage_merit_charged', {'user_id': uid, 'group_id': gid, 'date': day, 'amount': amount, 'tx_id': tx.get('tx_id')})
    return {'ok': True, 'amount': amount, 'wallet_available': int(wallet.get('available', 0) or 0), 'tx_id': str(tx.get('tx_id') or '')}


def overage_confirmation_prompt(quota_info: dict[str, Any] | None = None) -> str:
    quota = int((quota_info or {}).get('quota', 0) or 0)
    return f'今日免费 Alyx 对话额度已用完喵。你当前每日额度是 {quota} 次；首次超额会自动扣除 1 功勋解锁今日后续 Alyx 对话。'


def overage_confirmation_text(amount: int, wallet_available: int | None = None) -> str:
    suffix = f'当前可用功勋 {wallet_available}。' if wallet_available is not None else ''
    return f'已扣除 {int(amount)} 功勋解锁今日后续 Alyx 对话。{suffix}'.strip()


def overage_insufficient_text() -> str:
    return '今日免费 Alyx 对话额度已用完喵；首次超额需要 1 功勋解锁今日后续 Alyx 对话，但你的可用功勋不足。鹿管签到或参与活动可获得功勋。'
