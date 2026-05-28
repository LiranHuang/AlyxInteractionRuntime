from __future__ import annotations

import fcntl
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from qq_agent_service.app import asset_service
from qq_agent_service.app.group_level_quota import current_quota_day
from qq_agent_service.app.group_registry import is_feature_enabled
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


def get_daily_qqma_access_context(user_id: str, group_id: str | None = None, *, quota_info: dict[str, Any] | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    day = _day_key(str((quota_info or {}).get('date') or ''))
    wallet_available = None
    lifetime_spent = None
    has_checkin_today = False
    today_checkin_earned = 0
    last_checkin_date = ''
    last_checkin_balance_after = None
    last_chat_charge_date = ''
    last_chat_charge_balance_after = None
    try:
        with asset_service.AssetLock():
            data = asset_service.load_unlocked()
            if uid:
                row = asset_service._normalize_user(data, uid)
                wallet = row.get('wallet') if isinstance(row.get('wallet'), dict) else {}
                wallet_available = int(wallet.get('available', 0) or 0)
                lifetime_spent = int(wallet.get('lifetime_spent', 0) or 0)
            for tx in data.get('transactions', []) if isinstance(data.get('transactions'), list) else []:
                if not isinstance(tx, dict) or str(tx.get('user_id') or '') != uid:
                    continue
                created_day = str(tx.get('created_at') or '')[:10]
                tx_type = str(tx.get('type') or '')
                if tx_type == 'checkin' and str(tx.get('reason') or '').startswith('鹿管每日签到'):
                    if created_day == day:
                        has_checkin_today = True
                        today_checkin_earned += int(tx.get('amount') or 0)
                    if created_day > last_checkin_date:
                        last_checkin_date = created_day
                        try:
                            last_checkin_balance_after = int(tx.get('balance_after'))
                        except Exception:
                            last_checkin_balance_after = None
                if tx_type == 'qqma_daily_access':
                    if created_day > last_chat_charge_date:
                        last_chat_charge_date = created_day
                        try:
                            last_chat_charge_balance_after = int(tx.get('balance_after'))
                        except Exception:
                            last_chat_charge_balance_after = None
    except Exception as exc:
        append_audit('qqma_daily_access_context_failed', {'user_id': uid, 'group_id': gid, 'date': day, 'error_type': exc.__class__.__name__})
    return {
        'type': 'qqma_daily_access_context',
        'user_id': uid,
        'group_id': gid,
        'date': day,
        'required_merit': QQMA_DAILY_ACCESS_COST,
        'deer_checkin_enabled': is_feature_enabled(gid, 'deer_checkin') if gid else False,
        'wallet_available': wallet_available,
        'lifetime_spent': lifetime_spent,
        'has_checkin_today': has_checkin_today,
        'today_checkin_earned': today_checkin_earned,
        'last_checkin_date': last_checkin_date,
        'last_checkin_balance_after': last_checkin_balance_after,
        'last_chat_charge_date': last_chat_charge_date,
        'last_chat_charge_balance_after': last_chat_charge_balance_after,
    }


def qqma_access_reason_facts(access_context: dict[str, Any] | None) -> str:
    """Return a short fact-only reason string derived from access_context fields.

    Keep this derivation in the billing/quota layer so router + QQMA prompt do not
    re-derive (and potentially diverge).
    """
    ctx = access_context if isinstance(access_context, dict) else {}
    day = str(ctx.get('date') or '').strip()
    available = ctx.get('wallet_available')
    has_checkin_today = bool(ctx.get('has_checkin_today'))
    last_checkin_date = str(ctx.get('last_checkin_date') or '').strip()
    last_chat_charge_date = str(ctx.get('last_chat_charge_date') or '').strip()

    if isinstance(available, int) and available <= 0 and not has_checkin_today:
        parts: list[str] = []
        if last_checkin_date and day and last_checkin_date < day:
            parts.append(f'今天还没有签到获得功勋；上次签到是 {last_checkin_date}。')
        else:
            parts.append('今天还没有签到获得功勋。')
        if last_chat_charge_date and day and last_chat_charge_date < day:
            parts.append(f'最近一次 Alyx 对话扣费在 {last_chat_charge_date}，余额已用完。')
        return ' '.join(parts).strip()
    return ''


def qqma_access_rule_facts() -> str:
    return '普通成员当天第 1、6、11… 次 Alyx/QQMA 对话各自动扣除 1 功勋；鹿管签到每天基础获得 1 功勋。'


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
            context_before = get_daily_qqma_access_context(uid, gid, quota_info={**(quota_info or {}), 'date': day})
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
        return {'ok': False, 'error': str(exc), 'amount': amount, 'access_context': get_daily_qqma_access_context(uid, gid, quota_info=quota_info)}
    if charged_amount > 0:
        append_audit('qqma_daily_access_charged', {'user_id': uid, 'group_id': gid, 'date': day, 'access_index': access_index, 'amount': charged_amount, 'tx_id': tx.get('tx_id')})
        return {'ok': True, 'amount': charged_amount, 'wallet_available': int((wallet or {}).get('available', 0) or 0), 'tx_id': str(tx.get('tx_id') or ''), 'access_index': access_index, 'access_context': {**context_before, 'charged_amount': charged_amount, 'wallet_available_after': int((wallet or {}).get('available', 0) or 0)}}
    append_audit('qqma_daily_access_reused', {'user_id': uid, 'group_id': gid, 'date': day, 'access_index': access_index})
    return {'ok': True, 'amount': 0, 'wallet_available': None, 'tx_id': '', 'already_unlocked': True, 'access_index': access_index, 'access_context': {**context_before, 'charged_amount': 0}}


def daily_access_charge_text(amount: int, wallet_available: int | None = None, access_index: int | None = None, charged_user_id: str | None = None) -> str:
    conversation_count = QQMA_DAILY_ACCESS_CHARGE_INTERVAL
    balance_text = f'可用功勋 {wallet_available}。' if wallet_available is not None else ''
    return f'已自动扣除 {int(amount)} 功勋与Alyx对话。当前可用对话次数{conversation_count}，{balance_text}'.strip()


def daily_access_insufficient_text(access_context: dict[str, Any] | None = None) -> str:
    ctx = access_context if isinstance(access_context, dict) else {}
    balance = ctx.get('wallet_available')
    balance_text = f'当前可用功勋 {int(balance)}。' if isinstance(balance, int) else ''
    if bool(ctx.get('deer_checkin_enabled')):
        action_text = '发送“鹿/🦌/鹿管”可获得今日功勋。'
    else:
        action_text = '本群未开启鹿管签到，不能在这里用“鹿/签到”领取功勋。请去已开启鹿管的群签到。'
    return f'功勋余额不足喵，解锁今日对话需要1功勋。{balance_text}{action_text}'
