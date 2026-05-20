from __future__ import annotations

import fcntl
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from qq_agent_service.app.group_level_quota import current_quota_day
from qq_agent_service.app.merit_economy import EconomyError, fund_receive_user
from qq_agent_service.app.merit_ledger import STATE_DIR as MERIT_STATE_DIR, append_audit
from qq_agent_service.app.time_service import beijing_iso

QQMA_DAILY_ACCESS_COST = 1
QQMA_DAILY_ACCESS_CHARGE_INTERVAL = 5
STATE_PATH = MERIT_STATE_DIR / 'qqma_daily_access.json'
LOCK_PATH = MERIT_STATE_DIR / 'qqma_daily_access.lock'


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
    return {'version': 2, 'charges': []}


def _day_key(day: str | None = None) -> str:
    return str(day or current_quota_day()).strip()


def _charges(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = data.setdefault('charges', [])
    if not isinstance(raw, list):
        data['charges'] = []
        return data['charges']
    return raw


def _daily_user_accesses(charges: list[dict[str, Any]], user_id: str, day: str) -> list[dict[str, Any]]:
    uid = str(user_id or '').strip()
    return [
        item for item in charges
        if isinstance(item, dict)
        and str(item.get('user_id') or '').strip() == uid
        and str(item.get('date') or '').strip() == day
    ]


def _charge_due_for_access(access_index: int) -> bool:
    try:
        idx = int(access_index)
    except Exception:
        return True
    return idx > 0 and (idx - 1) % QQMA_DAILY_ACCESS_CHARGE_INTERVAL == 0


def has_daily_qqma_access(user_id: str, *, day: str | None = None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    quota_day = _day_key(day)
    with OverageLock():
        data = _load_json(STATE_PATH, _empty_state())
        return bool(_daily_user_accesses(_charges(data), uid, quota_day))


def charge_daily_qqma_access(user_id: str, group_id: str | None, cost: int = 1, *, quota_info: dict[str, Any] | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    amount = QQMA_DAILY_ACCESS_COST
    if not uid:
        return {'ok': False, 'error': 'missing_user_id', 'amount': amount}
    day = _day_key(str((quota_info or {}).get('date') or ''))
    try:
        with OverageLock():
            data = _load_json(STATE_PATH, _empty_state())
            charges = _charges(data)
            access_index = len(_daily_user_accesses(charges, uid, day)) + 1
            charge_due = _charge_due_for_access(access_index)
            wallet: dict[str, Any] | None = None
            tx: dict[str, Any] = {}
            charged_amount = amount if charge_due else 0
            if charge_due:
                wallet, tx = fund_receive_user(uid, amount, f'{day} Alyx 当日第 {access_index} 次对话准入', 'qqma_daily_access', tx_type='qqma_daily_access')
            charges.append({
                'created_at': beijing_iso(),
                'user_id': uid,
                'group_id': gid,
                'date': day,
                'access_index': access_index,
                'charge_due': charge_due,
                'amount': charged_amount,
                'tx_id': str(tx.get('tx_id') or ''),
                'quota': (quota_info or {}).get('quota'),
                'used': (quota_info or {}).get('used'),
            })
            if len(charges) > 5000:
                del charges[:-5000]
            data['version'] = 2
            _save_json(STATE_PATH, data)
    except EconomyError as exc:
        return {'ok': False, 'error': str(exc), 'amount': amount}
    if charged_amount > 0:
        append_audit('qqma_daily_access_charged', {'user_id': uid, 'group_id': gid, 'date': day, 'access_index': access_index, 'amount': charged_amount, 'tx_id': tx.get('tx_id')})
        return {'ok': True, 'amount': charged_amount, 'wallet_available': int((wallet or {}).get('available', 0) or 0), 'tx_id': str(tx.get('tx_id') or ''), 'access_index': access_index}
    append_audit('qqma_daily_access_reused', {'user_id': uid, 'group_id': gid, 'date': day, 'access_index': access_index})
    return {'ok': True, 'amount': 0, 'wallet_available': None, 'tx_id': '', 'already_unlocked': True, 'access_index': access_index}


def daily_access_charge_text(amount: int, wallet_available: int | None = None, access_index: int | None = None) -> str:
    suffix = f'当前可用功勋 {wallet_available}。' if wallet_available is not None else ''
    index_text = f'今日第 {int(access_index)} 次 Alyx 对话，' if access_index else ''
    return f'{index_text}已自动扣除 {int(amount)} 功勋。{suffix}'.strip()


def daily_access_insufficient_text() -> str:
    return '今日 Alyx 对话本次需要 1 功勋，但你的可用功勋不足。普通群友第 1、6、11… 次对话各扣 1 功勋；团长每日 10 次、副团长每日 5 次、master 不限额度。鹿管签到或参与活动可获得功勋。'
