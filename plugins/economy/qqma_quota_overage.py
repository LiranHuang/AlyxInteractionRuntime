from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from plugins.economy.state import asset_service
from plugins.economy.state.merit_economy import EconomyError, fund_receive_user
from plugins.economy.state.merit_ledger import STATE_DIR as MERIT_STATE_DIR, append_audit
from plugins.economy.merit_messages import append_merit_balance_hint
from alyx_interaction_runtime.app.time_service import beijing_date_str, beijing_iso

QQMA_DAILY_ACCESS_COST = 1
QQMA_IMAGE_RECOGNITION_EXTRA_COST = 0
QQMA_IMAGE_GENERATION_EXTRA_COST = 1
QQMA_DAILY_ACCESS_CHARGE_INTERVAL = 5
QQMA_PRIVATE_DAILY_FREE_ACCESSES = 10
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
    return {'version': 4, 'charges': [], 'insufficient_notices': {}}


def _day_key(day: str | None = None) -> str:
    return str(day or beijing_date_str()).strip()


def _charges(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = data.setdefault('charges', [])
    if not isinstance(raw, list):
        data['charges'] = []
        return data['charges']
    return raw


def _extra_charges(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = data.setdefault('extra_charges', [])
    if not isinstance(raw, list):
        data['extra_charges'] = []
        return data['extra_charges']
    return raw


def _insufficient_notices(data: dict[str, Any]) -> dict[str, Any]:
    raw = data.setdefault('insufficient_notices', {})
    if not isinstance(raw, dict):
        data['insufficient_notices'] = {}
        return data['insufficient_notices']
    return raw


def _claim_insufficient_notice(user_id: str, *, group_id: str, charge_type: str) -> bool:
    """Return true only for the first insufficient notice since a paid charge."""
    uid = str(user_id or '').strip()
    if not uid:
        return False
    claimed = False
    with OverageLock():
        data = _load_json(STATE_PATH, _empty_state())
        notices = _insufficient_notices(data)
        if uid not in notices:
            notices[uid] = {
                'notified_at': beijing_iso(),
                'group_id': str(group_id or '').strip(),
                'charge_type': str(charge_type or '').strip(),
            }
            data['version'] = max(4, int(data.get('version', 0) or 0))
            _save_json(STATE_PATH, data)
            claimed = True
    append_audit(
        'qqma_insufficient_notice_claimed' if claimed else 'qqma_insufficient_notice_suppressed',
        {'user_id': uid, 'group_id': str(group_id or '').strip(), 'charge_type': str(charge_type or '').strip()},
    )
    return claimed


def _clear_insufficient_notice(data: dict[str, Any], user_id: str) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    return _insufficient_notices(data).pop(uid, None) is not None


def _extra_charge_key(charge_type: str, message_id: str) -> str:
    return f'{str(charge_type or "").strip()}:{str(message_id or "").strip()}'


def _extra_charge_label(charge_type: str) -> str:
    if str(charge_type or '').strip() == 'image_recognition':
        return '图片识别'
    if str(charge_type or '').strip() == 'image_generation':
        return '图片生成'
    return 'QQMA 额外功能'


def _daily_user_accesses(charges: list[dict[str, Any]], user_id: str, day: str) -> list[dict[str, Any]]:
    uid = str(user_id or '').strip()
    return [
        item for item in charges
        if isinstance(item, dict)
        and str(item.get('user_id') or '').strip() == uid
        and str(item.get('date') or '').strip() == day
    ]


def charge_qqma_extra_usage(user_id: str, group_id: str | None, charge_type: str, message_id: str, *, amount: int = 1, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    kind = str(charge_type or '').strip()
    mid = str(message_id or '').strip()
    cost = max(0, int(amount or 0))
    if not uid:
        return {'ok': False, 'error': 'missing_user_id', 'amount': cost}
    if not kind:
        return {'ok': False, 'error': 'missing_charge_type', 'amount': cost}
    if not mid:
        return {'ok': False, 'error': 'missing_message_id', 'amount': cost}
    if cost <= 0:
        return {'ok': True, 'amount': 0, 'wallet_available': None, 'tx_id': '', 'already_unlocked': True}
    day = _day_key()
    key = _extra_charge_key(kind, mid)
    label = _extra_charge_label(kind)
    insufficient_notice_reset = False
    try:
        with OverageLock():
            data = _load_json(STATE_PATH, _empty_state())
            extras = _extra_charges(data)
            for item in extras:
                if not isinstance(item, dict):
                    continue
                if str(item.get('event_key') or '') == key and str(item.get('user_id') or '').strip() == uid:
                    return {'ok': True, 'amount': 0, 'wallet_available': None, 'tx_id': str(item.get('tx_id') or ''), 'already_unlocked': True, 'event_key': key}
            context_before = get_daily_qqma_access_context(uid, gid, quota_info={'date': day})
            wallet, tx = fund_receive_user(uid, cost, f'{day} Alyx {label}额外消耗', 'qqma_daily_access', tx_type=f'qqma_{kind}_extra')
            row = {
                'created_at': beijing_iso(),
                'user_id': uid,
                'group_id': gid,
                'date': day,
                'charge_type': kind,
                'amount': cost,
                'message_id': mid,
                'event_key': key,
                'tx_id': str(tx.get('tx_id') or ''),
                'meta': meta or {},
            }
            extras.append(row)
            if len(extras) > 5000:
                del extras[:-5000]
            insufficient_notice_reset = _clear_insufficient_notice(data, uid)
            data['version'] = max(4, int(data.get('version', 2) or 2))
            _save_json(STATE_PATH, data)
    except EconomyError as exc:
        return {
            'ok': False, 'error': str(exc), 'amount': cost,
            'access_context': get_daily_qqma_access_context(uid, gid, quota_info={'date': day}),
            'event_key': key,
            'notify_insufficient': _claim_insufficient_notice(uid, group_id=gid, charge_type=kind),
        }
    wallet_available = int((wallet or {}).get('available', 0) or 0)
    append_audit('qqma_extra_usage_charged', {'user_id': uid, 'group_id': gid, 'date': day, 'charge_type': kind, 'amount': cost, 'message_id': mid, 'tx_id': tx.get('tx_id')})
    return {
        'ok': True, 'amount': cost, 'wallet_available': wallet_available,
        'tx_id': str(tx.get('tx_id') or ''), 'event_key': key,
        'insufficient_notice_reset': insufficient_notice_reset,
        'access_context': {**context_before, 'charged_amount': cost, 'wallet_available_after': wallet_available},
    }


def _charge_due_for_access(access_index: int, *, free_accesses: int = 0) -> bool:
    try:
        idx = int(access_index)
    except Exception:
        return True
    free = max(0, int(free_accesses or 0))
    paid_index = idx - free
    return paid_index > 0 and (paid_index - 1) % QQMA_DAILY_ACCESS_CHARGE_INTERVAL == 0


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
    return '私聊 Alyx/QQMA 每天前 10 次免费，之后第 11、16、21… 次各自动扣除 1 功勋；群聊额度外仍按第 1、6、11… 次扣除 1 功勋；鹿管签到每天基础获得 1 功勋。'


def charge_daily_qqma_access(user_id: str, group_id: str | None, cost: int = 1, *, quota_info: dict[str, Any] | None = None, free_accesses: int = 0) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    amount = QQMA_DAILY_ACCESS_COST
    if not uid:
        return {'ok': False, 'error': 'missing_user_id', 'amount': amount}
    day = _day_key(str((quota_info or {}).get('date') or ''))
    insufficient_notice_reset = False
    try:
        with OverageLock():
            data = _load_json(STATE_PATH, _empty_state())
            charges = _charges(data)
            access_index = len(_daily_user_accesses(charges, uid, day)) + 1
            free_count = max(0, int(free_accesses or 0))
            charge_due = _charge_due_for_access(access_index, free_accesses=free_count)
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
                'free_accesses': free_count,
                'tx_id': str(tx.get('tx_id') or ''),
                'quota': (quota_info or {}).get('quota'),
                'used': (quota_info or {}).get('used'),
            })
            if len(charges) > 5000:
                del charges[:-5000]
            if charged_amount > 0:
                insufficient_notice_reset = _clear_insufficient_notice(data, uid)
            data['version'] = max(4, int(data.get('version', 0) or 0))
            _save_json(STATE_PATH, data)
    except EconomyError as exc:
        return {
            'ok': False, 'error': str(exc), 'amount': amount,
            'access_context': get_daily_qqma_access_context(uid, gid, quota_info=quota_info),
            'notify_insufficient': _claim_insufficient_notice(uid, group_id=gid, charge_type='daily_access'),
        }
    if charged_amount > 0:
        append_audit('qqma_daily_access_charged', {'user_id': uid, 'group_id': gid, 'date': day, 'access_index': access_index, 'amount': charged_amount, 'tx_id': tx.get('tx_id')})
        return {
            'ok': True, 'amount': charged_amount,
            'wallet_available': int((wallet or {}).get('available', 0) or 0),
            'tx_id': str(tx.get('tx_id') or ''), 'access_index': access_index,
            'insufficient_notice_reset': insufficient_notice_reset,
            'access_context': {
                **context_before, 'charged_amount': charged_amount,
                'wallet_available_after': int((wallet or {}).get('available', 0) or 0),
            },
        }
    append_audit('qqma_daily_access_reused', {'user_id': uid, 'group_id': gid, 'date': day, 'access_index': access_index})
    return {'ok': True, 'amount': 0, 'wallet_available': None, 'tx_id': '', 'already_unlocked': True, 'access_index': access_index, 'access_context': {**context_before, 'charged_amount': 0}}


def daily_access_charge_text(amount: int, wallet_available: int | None = None, access_index: int | None = None, charged_user_id: str | None = None) -> str:
    conversation_count = QQMA_DAILY_ACCESS_CHARGE_INTERVAL
    balance_text = f'可用功勋 {wallet_available}。' if wallet_available is not None else ''
    return f'已自动扣除 {int(amount)} 功勋与Alyx对话。当前可用对话次数{conversation_count}，{balance_text}'.strip()


_DAILY_ACCESS_CHARGE_NOTE_RE = re.compile(
    r'^已自动扣除\s*\d+\s*功勋与Alyx对话。?(?:当前可用对话次数\d+，?(?:可用功勋\s*-?\d+。?)?)?$',
    re.IGNORECASE,
)
_IMAGE_RECOGNITION_EXTRA_NOTE_RE = re.compile(
    r'^图片识别额外扣除\s*\d+\s*功勋。?(?:当前可用功勋\s*-?\d+。?)?$',
    re.IGNORECASE,
)


def frontend_billing_note_text(note: str) -> str:
    """Hide backend-only success charges from user-facing replies."""
    parts = [part.strip() for part in re.split(r'[；;]', str(note or '')) if part.strip()]
    hidden_note_patterns = (_DAILY_ACCESS_CHARGE_NOTE_RE, _IMAGE_RECOGNITION_EXTRA_NOTE_RE)
    visible = [part for part in parts if not any(pattern.fullmatch(part) for pattern in hidden_note_patterns)]
    return '；'.join(visible)


def daily_access_insufficient_text(access_context: dict[str, Any] | None = None, *, include_private_menu_return: bool = False) -> str:
    ctx = access_context if isinstance(access_context, dict) else {}
    balance = ctx.get('wallet_available')
    balance_text = f'当前可用功勋 {int(balance)}。' if isinstance(balance, int) else ''
    return_text = '\n回复#返回主菜单' if include_private_menu_return else ''
    text = append_merit_balance_hint(f'功勋余额不足喵，解锁本轮 5 次对话需要1功勋，或私聊免费对话，{balance_text}发送“签到/鹿/🦌”可获得今日功勋。')
    return f'{text}{return_text}'


def qqma_extra_usage_insufficient_text(label: str, amount: int, access_context: dict[str, Any] | None = None, *, include_private_menu_return: bool = False) -> str:
    ctx = access_context if isinstance(access_context, dict) else {}
    balance = ctx.get('wallet_available')
    balance_text = f'当前可用功勋 {int(balance)}。' if isinstance(balance, int) else ''
    return_text = '\n回复#返回主菜单' if include_private_menu_return else ''
    text = append_merit_balance_hint(f'功勋余额不足喵，{str(label or "QQMA额外功能")}需要 {int(amount)} 功勋。{balance_text}发送“签到/鹿/🦌”可获得今日功勋。')
    return f'{text}{return_text}'
