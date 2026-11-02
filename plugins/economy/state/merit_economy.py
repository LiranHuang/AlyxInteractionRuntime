from __future__ import annotations

import fcntl
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from plugins.economy.state.merit_ledger import STATE_DIR, append_audit
from plugins.economy.state import asset_service
from plugins.economy.state.merit_wallet import grant_merit
from alyx_interaction_runtime.app.time_service import beijing_iso, beijing_now

ECONOMY_PATH = STATE_DIR / 'economy_accounts.json'
LOCK_PATH = STATE_DIR / 'economy_accounts.lock'
INITIAL_LEGION_FUND = 500
TASK_REWARD_PER_PROGRESS = 5
TASK_WEEKLY_PRODUCTION_CAP_PER_SUBGROUP = 50
LEGION_TAX_RATE = 0.20
USER_ASSET_WEEKLY_TAX_RATE = 0.05
USER_ASSET_WEEKLY_TAX_THRESHOLD = 100
USER_ASSET_WEEKLY_TAX_OPERATOR = 'weekly_user_asset_tax'
LEADER_WEEKLY_SALARY = 5
DEPUTY_WEEKLY_SALARY = 3
CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE = 99
CONTRIBUTION_REWARD_AMOUNTS_BY_RANK = {1: 3, 2: 2, 3: 1}
WEEKLY_ECONOMY_VERSION = 'weekly_economy_v1'
WOTB_BINDINGS_PATH = STATE_DIR.parent / 'wotb' / 'bindings.json'


class EconomyError(ValueError):
    pass


class EconomyLock:
    def __enter__(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._fh = LOCK_PATH.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


def _empty() -> dict[str, Any]:
    now = beijing_iso()
    return {
        'version': 1,
        'fund': {
            'name': '军团基金',
            'balance': INITIAL_LEGION_FUND,
            'initial_balance': INITIAL_LEGION_FUND,
            'total_in': INITIAL_LEGION_FUND,
            'total_out': 0,
            'created_at': now,
            'updated_at': now,
        },
        'subgroups': {},
        'weeks': {},
        'transactions': [],
    }


def _normalize(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        data = _empty()
    data.setdefault('version', 1)
    if not isinstance(data.get('fund'), dict):
        data['fund'] = _empty()['fund']
    fund = data['fund']
    fund.setdefault('name', '军团基金')
    fund.setdefault('balance', INITIAL_LEGION_FUND)
    fund.setdefault('initial_balance', INITIAL_LEGION_FUND)
    fund.setdefault('total_in', INITIAL_LEGION_FUND)
    fund.setdefault('total_out', 0)
    fund.setdefault('created_at', beijing_iso())
    fund.setdefault('updated_at', beijing_iso())
    if not isinstance(data.get('subgroups'), dict):
        data['subgroups'] = {}
    if not isinstance(data.get('weeks'), dict):
        data['weeks'] = {}
    if not isinstance(data.get('weekly_user_asset_tax'), dict):
        data['weekly_user_asset_tax'] = {}
    if not isinstance(data.get('transactions'), list):
        data['transactions'] = []
    return data


def load_economy_unlocked() -> dict[str, Any]:
    if not ECONOMY_PATH.exists():
        return _empty()
    try:
        return _normalize(json.loads(ECONOMY_PATH.read_text(encoding='utf-8')))
    except Exception:
        return _empty()


def save_economy_unlocked(data: dict[str, Any]) -> None:
    ECONOMY_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='economy_accounts.', suffix='.tmp', dir=str(ECONOMY_PATH.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(_normalize(data), f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp, ECONOMY_PATH)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def _subgroup(data: dict[str, Any], name: str) -> dict[str, Any]:
    key = str(name or '').strip() or 'unknown'
    now = beijing_iso()
    subgroups = data.setdefault('subgroups', {})
    acct = subgroups.get(key)
    if not isinstance(acct, dict):
        acct = {
            'name': key,
            'balance': 0,
            'total_in': 0,
            'total_out': 0,
            'tax_paid': 0,
            'salary_paid': 0,
            'created_at': now,
            'updated_at': now,
        }
        subgroups[key] = acct
    acct.setdefault('name', key)
    acct.setdefault('balance', 0)
    acct.setdefault('total_in', 0)
    acct.setdefault('total_out', 0)
    acct.setdefault('tax_paid', 0)
    acct.setdefault('salary_paid', 0)
    acct.setdefault('created_at', now)
    acct.setdefault('updated_at', now)
    return acct


def _next_economy_tx_id(txs: list[Any]) -> str:
    max_id = 0
    for row in txs:
        if not isinstance(row, dict):
            continue
        match = re.match(r'^econ_(\d+)$', str(row.get('tx_id') or ''))
        if match:
            max_id = max(max_id, int(match.group(1)))
    return f'econ_{max_id + 1:08d}'


def _tx(data: dict[str, Any], tx_type: str, amount: int, *, source: str = '', target: str = '', reason: str = '', week_id: str = '', meta: dict[str, Any] | None = None) -> dict[str, Any]:
    txs = data.setdefault('transactions', [])
    if not isinstance(txs, list):
        txs = []
        data['transactions'] = txs
    row = {
        'tx_id': _next_economy_tx_id(txs),
        'created_at': beijing_iso(),
        'type': tx_type,
        'amount': int(amount),
        'source': source,
        'target': target,
        'reason': reason,
        'week_id': week_id,
        'meta': meta or {},
    }
    txs.append(row)
    return row


def _fmt_amount(value: Any) -> int:
    try:
        return int(value or 0)
    except Exception:
        return 0


def _tx_month(row: dict[str, Any]) -> str:
    stamp = str(row.get('created_at') or '').strip()
    if re_match := re.match(r'^(\d{4}-\d{2})', stamp):
        return re_match.group(1)
    return 'unknown'


def _fund_month_rows(data: dict[str, Any], limit: int = 6) -> list[tuple[str, int, int, int]]:
    months: dict[str, dict[str, int]] = {}
    for row in data.get('transactions', []) if isinstance(data.get('transactions'), list) else []:
        if not isinstance(row, dict):
            continue
        source = str(row.get('source') or '')
        target = str(row.get('target') or '')
        if source != '军团基金' and target != '军团基金':
            continue
        month = _tx_month(row)
        bucket = months.setdefault(month, {'in': 0, 'out': 0})
        amount = _fmt_amount(row.get('amount'))
        if target == '军团基金':
            bucket['in'] += amount
        if source == '军团基金':
            bucket['out'] += amount
    rows = []
    for month in sorted(months.keys(), reverse=True):
        inc = months[month]['in']
        out = months[month]['out']
        rows.append((month, inc, out, inc - out))
    return rows[:max(1, int(limit or 6))]


def _fund_tx_direction(row: dict[str, Any]) -> str:
    source = str(row.get('source') or '')
    target = str(row.get('target') or '')
    if target == '军团基金':
        return '收入'
    if source == '军团基金':
        return '支出'
    return ''


def _compact_party(value: str) -> str:
    text = str(value or '').strip()
    if text.startswith('user:'):
        return '用户' + text.split(':', 1)[1]
    return text or '未知账户'


def _fund_tx_detail_text(row: dict[str, Any]) -> str:
    direction = _fund_tx_direction(row)
    amount = _fmt_amount(row.get('amount'))
    source = _compact_party(str(row.get('source') or ''))
    target = _compact_party(str(row.get('target') or ''))
    reason = str(row.get('reason') or '').strip() or str(row.get('type') or '').strip() or '未记录原因'
    stamp = str(row.get('created_at') or '').replace('T', ' ')[:16]
    if direction == '收入':
        flow = f'{source} → 军团基金'
    elif direction == '支出':
        flow = f'军团基金 → {target}'
    else:
        flow = f'{source} → {target}'
    return f'  · {stamp} {direction} {amount}｜{flow}｜{reason}'


def _fund_month_detail_rows(data: dict[str, Any], month: str, limit: int = 8) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in data.get('transactions', []) if isinstance(data.get('transactions'), list) else []:
        if not isinstance(row, dict):
            continue
        if _tx_month(row) != month:
            continue
        if not _fund_tx_direction(row):
            continue
        rows.append(row)
    rows.sort(key=lambda item: str(item.get('created_at') or ''), reverse=True)
    return rows[:max(1, int(limit or 8))]


def _fund_recent_rows(data: dict[str, Any], direction: str, limit: int = 12) -> list[dict[str, Any]]:
    want = '收入' if str(direction or '').strip() == 'income' else '支出'
    rows = [
        row for row in data.get('transactions', []) if isinstance(row, dict)
        and _fund_tx_direction(row) == want
    ]
    rows.sort(key=lambda item: str(item.get('created_at') or ''), reverse=True)
    return rows[:max(1, int(limit or 12))]


def get_fund_recent_flow(direction: str, limit: int = 12) -> str:
    want = '收入' if str(direction or '').strip() == 'income' else '支出'
    with EconomyLock():
        data = load_economy_unlocked()
        fund = data['fund']
        rows = _fund_recent_rows(data, direction, limit=limit)
    total = sum(_fmt_amount(row.get('amount')) for row in rows)
    lines = [f'【军团基金近期{want}】', f'当前余额：{_fmt_amount(fund.get("balance"))} 功勋']
    if not rows:
        lines.append(f'暂无军团基金{want}流水。')
    else:
        lines.append(f'最近 {len(rows)} 条合计：{total} 功勋')
        lines.extend(_fund_tx_detail_text(row) for row in rows)
    return '\n'.join(lines)[:1800]


def get_fund_monthly_flow(limit: int = 12, detail_limit_per_month: int = 8) -> str:
    with EconomyLock():
        data = load_economy_unlocked()
        fund = data['fund']
        rows = _fund_month_rows(data, limit=limit)
        details_by_month = {month: _fund_month_detail_rows(data, month, limit=detail_limit_per_month) for month, *_ in rows}
    lines = ['【军团基金每月流水】', f'当前余额：{_fmt_amount(fund.get("balance"))} 功勋']
    if not rows:
        lines.append('暂无军团基金月度流水。')
    else:
        for month, inc, out, net in rows:
            sign = '+' if net >= 0 else ''
            lines.append(f'- {month}：收入 {inc}｜支出 {out}｜净变化 {sign}{net}')
            detail_rows = details_by_month.get(month, [])
            if detail_rows:
                lines.append('  收支明细：')
                lines.extend(_fund_tx_detail_text(row) for row in detail_rows)
    return '\n'.join(lines)[:1800]


def get_economy_summary() -> str:
    current_month = beijing_iso()[:7]
    with EconomyLock():
        data = load_economy_unlocked()
        fund = data['fund']
        subgroups = data.get('subgroups', {}) if isinstance(data.get('subgroups'), dict) else {}
        month_rows = {month: (inc, out, net) for month, inc, out, net in _fund_month_rows(data, limit=24)}
        inc, out, net = month_rows.get(current_month, (0, 0, 0))
        lines = [
            '【军团经济账户】',
            f'军团基金：{_fmt_amount(fund.get("balance"))} 功勋',
            f'基金累计收入：{_fmt_amount(fund.get("total_in"))}｜累计支出：{_fmt_amount(fund.get("total_out"))}',
            f'{current_month} 基金流水：收入 {inc}｜支出 {out}｜净变化 {"+" if net >= 0 else ""}{net}',
            '分团账户：',
        ]
        if not subgroups:
            lines.append('- 暂无分团账户流水')
        else:
            for name in sorted(subgroups):
                acct = subgroups[name]
                lines.append(f'- {name}：余额 {_fmt_amount(acct.get("balance"))}｜累计收入 {_fmt_amount(acct.get("total_in"))}｜税务 {_fmt_amount(acct.get("tax_paid"))}｜工资 {_fmt_amount(acct.get("salary_paid"))}')
        lines.append('查看完整收支：发送“军团基金收支”或“军团基金流水”。')
        return '\n'.join(lines)[:1200]


def credit_subgroup_income(subgroup: str, amount: int, reason: str, *, tx_type: str = 'subgroup_income', week_id: str = '', meta: dict[str, Any] | None = None) -> dict[str, Any]:
    name = str(subgroup or '').strip()
    amt = int(amount)
    if not name:
        raise EconomyError('missing subgroup')
    if amt <= 0:
        raise EconomyError('amount must be positive')
    if not str(reason or '').strip():
        raise EconomyError('reason required')
    with EconomyLock():
        data = load_economy_unlocked()
        acct = _subgroup(data, name)
        acct['balance'] = _fmt_amount(acct.get('balance')) + amt
        acct['total_in'] = _fmt_amount(acct.get('total_in')) + amt
        acct['updated_at'] = beijing_iso()
        tx = _tx(data, tx_type, amt, source='铁血农场后勤订单', target=f'分团账户:{name}', reason=str(reason).strip(), week_id=str(week_id or ''), meta=meta or {})
        save_economy_unlocked(data)
    append_audit('merit_subgroup_income', {'subgroup': name, 'amount': amt, 'reason': reason, 'economy_tx_id': tx.get('tx_id'), 'week_id': str(week_id or '')})
    return tx


def fund_receive_user(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'fund_receive') -> tuple[dict[str, Any], dict[str, Any]]:
    uid = str(user_id or '').strip()
    amt = int(amount)
    if not uid:
        raise EconomyError('missing user_id')
    if amt <= 0:
        raise EconomyError('amount must be positive')
    if not str(reason or '').strip():
        raise EconomyError('reason required')
    try:
        wallet, merit_tx = asset_service.change_merit(uid, available_delta=-amt, lifetime_spent_delta=amt, reason=str(reason).strip(), tx_type=tx_type, operator_user_id=operator_user_id)
    except asset_service.AssetError as exc:
        raise EconomyError(str(exc))
    try:
        with EconomyLock():
            data = load_economy_unlocked()
            fund = data['fund']
            fund['balance'] = _fmt_amount(fund.get('balance')) + amt
            fund['total_in'] = _fmt_amount(fund.get('total_in')) + amt
            fund['updated_at'] = beijing_iso()
            econ_tx = _tx(data, tx_type, amt, source=f'user:{uid}', target='军团基金', reason=str(reason).strip(), meta={'operator_user_id': str(operator_user_id or ''), 'merit_tx_id': merit_tx.get('tx_id')})
            save_economy_unlocked(data)
    except Exception:
        try:
            asset_service.change_merit(uid, available_delta=amt, lifetime_spent_delta=-amt, reason=f'{reason}（军团基金入账失败回滚）', tx_type=f'{tx_type}_rollback', operator_user_id=operator_user_id)
        finally:
            raise
    append_audit('merit_fund_receive', {'user_id': uid, 'amount': amt, 'reason': reason, 'operator_user_id': operator_user_id, 'economy_tx_id': econ_tx.get('tx_id'), 'merit_tx_id': merit_tx.get('tx_id')})
    return wallet, merit_tx


def fund_receive_frozen_user(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'fund_receive_frozen', order_id: str = '') -> tuple[dict[str, Any], dict[str, Any]]:
    uid = str(user_id or '').strip()
    amt = int(amount)
    if not uid:
        raise EconomyError('missing user_id')
    if amt <= 0:
        raise EconomyError('amount must be positive')
    if not str(reason or '').strip():
        raise EconomyError('reason required')
    try:
        wallet, merit_tx = asset_service.change_merit(uid, frozen_delta=-amt, lifetime_spent_delta=amt, reason=str(reason).strip(), tx_type=tx_type, operator_user_id=operator_user_id, order_id=order_id)
    except asset_service.AssetError as exc:
        raise EconomyError(str(exc))
    try:
        with EconomyLock():
            data = load_economy_unlocked()
            fund = data['fund']
            fund['balance'] = _fmt_amount(fund.get('balance')) + amt
            fund['total_in'] = _fmt_amount(fund.get('total_in')) + amt
            fund['updated_at'] = beijing_iso()
            econ_tx = _tx(data, tx_type, amt, source=f'user:{uid}:frozen', target='军团基金', reason=str(reason).strip(), meta={'operator_user_id': str(operator_user_id or ''), 'merit_tx_id': merit_tx.get('tx_id'), 'order_id': str(order_id or '')})
            save_economy_unlocked(data)
    except Exception:
        try:
            asset_service.change_merit(uid, frozen_delta=amt, lifetime_spent_delta=-amt, reason=f'{reason}（军团基金入账失败回滚）', tx_type=f'{tx_type}_rollback', operator_user_id=operator_user_id, order_id=order_id)
        finally:
            raise
    append_audit('merit_fund_receive_frozen', {'user_id': uid, 'amount': amt, 'reason': reason, 'operator_user_id': operator_user_id, 'economy_tx_id': econ_tx.get('tx_id'), 'merit_tx_id': merit_tx.get('tx_id'), 'order_id': str(order_id or '')})
    return wallet, merit_tx


def fund_grant_user(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'fund_grant') -> tuple[dict[str, Any], dict[str, Any]]:
    uid = str(user_id or '').strip()
    amt = int(amount)
    if not uid:
        raise EconomyError('missing user_id')
    if amt <= 0:
        raise EconomyError('amount must be positive')
    if not str(reason or '').strip():
        raise EconomyError('reason required')
    econ_tx: dict[str, Any]
    with EconomyLock():
        data = load_economy_unlocked()
        fund = data['fund']
        if _fmt_amount(fund.get('balance')) < amt:
            raise EconomyError('军团基金余额不足')
        fund['balance'] = _fmt_amount(fund.get('balance')) - amt
        fund['total_out'] = _fmt_amount(fund.get('total_out')) + amt
        fund['updated_at'] = beijing_iso()
        econ_tx = _tx(data, tx_type, amt, source='军团基金', target=f'user:{uid}', reason=str(reason).strip(), meta={'operator_user_id': str(operator_user_id or '')})
        save_economy_unlocked(data)
    try:
        wallet, merit_tx = grant_merit(uid, amt, str(reason).strip(), operator_user_id, tx_type=tx_type)
    except Exception:
        with EconomyLock():
            data = load_economy_unlocked()
            fund = data['fund']
            fund['balance'] = _fmt_amount(fund.get('balance')) + amt
            fund['total_out'] = max(0, _fmt_amount(fund.get('total_out')) - amt)
            fund['updated_at'] = beijing_iso()
            _tx(data, 'fund_grant_rollback', amt, source=f'user:{uid}', target='军团基金', reason=str(reason).strip(), meta={'rolled_back_tx_id': econ_tx.get('tx_id')})
            save_economy_unlocked(data)
        raise
    append_audit('merit_fund_grant', {'user_id': uid, 'amount': amt, 'reason': reason, 'operator_user_id': operator_user_id, 'economy_tx_id': econ_tx.get('tx_id'), 'merit_tx_id': merit_tx.get('tx_id')})
    return wallet, merit_tx


def fund_refund_user(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'fund_refund', order_id: str = '') -> tuple[dict[str, Any], dict[str, Any]]:
    """Reverse a prior user-to-fund merit payment without counting it as new earnings."""
    uid = str(user_id or '').strip()
    amt = int(amount)
    oid = str(order_id or '').strip()
    if not uid:
        raise EconomyError('missing user_id')
    if amt <= 0:
        raise EconomyError('amount must be positive')
    if not str(reason or '').strip():
        raise EconomyError('reason required')
    with EconomyLock():
        data = load_economy_unlocked()
        fund = data['fund']
        if _fmt_amount(fund.get('balance')) < amt:
            raise EconomyError('军团基金余额不足')
        fund['balance'] = _fmt_amount(fund.get('balance')) - amt
        fund['total_out'] = _fmt_amount(fund.get('total_out')) + amt
        fund['updated_at'] = beijing_iso()
        econ_tx = _tx(data, tx_type, amt, source='军团基金', target=f'user:{uid}', reason=str(reason).strip(), meta={'operator_user_id': str(operator_user_id or ''), 'order_id': oid})
        save_economy_unlocked(data)
    try:
        wallet, merit_tx = asset_service.change_merit(uid, available_delta=amt, lifetime_spent_delta=-amt, reason=str(reason).strip(), tx_type=tx_type, operator_user_id=operator_user_id, order_id=oid or None)
    except Exception:
        with EconomyLock():
            data = load_economy_unlocked()
            fund = data['fund']
            fund['balance'] = _fmt_amount(fund.get('balance')) + amt
            fund['total_out'] = max(0, _fmt_amount(fund.get('total_out')) - amt)
            fund['updated_at'] = beijing_iso()
            _tx(data, 'fund_refund_rollback', amt, source=f'user:{uid}', target='军团基金', reason=str(reason).strip(), meta={'rolled_back_tx_id': econ_tx.get('tx_id'), 'order_id': oid})
            save_economy_unlocked(data)
        raise
    append_audit('merit_fund_refund', {'user_id': uid, 'amount': amt, 'reason': reason, 'operator_user_id': operator_user_id, 'order_id': oid, 'economy_tx_id': econ_tx.get('tx_id'), 'merit_tx_id': merit_tx.get('tx_id')})
    return wallet, merit_tx


def current_user_asset_tax_week_id(now: Any | None = None) -> str:
    dt = now or beijing_now()
    if hasattr(dt, 'astimezone'):
        dt = dt.astimezone(beijing_now().tzinfo)
    iso = dt.isocalendar()
    return f'{int(iso.year):04d}-W{int(iso.week):02d}'


def _weekly_asset_tax_amount(available: int) -> int:
    balance = max(0, int(available or 0))
    if balance < USER_ASSET_WEEKLY_TAX_THRESHOLD:
        return 0
    return int(math.floor(balance * USER_ASSET_WEEKLY_TAX_RATE))


def _weekly_asset_tax_record_unlocked(data: dict[str, Any], week_id: str) -> dict[str, Any]:
    records = data.setdefault('weekly_user_asset_tax', {})
    if not isinstance(records, dict):
        records = {}
        data['weekly_user_asset_tax'] = records
    record = records.get(week_id)
    if not isinstance(record, dict):
        record = {
            'week_id': week_id,
            'status': 'running',
            'started_at': beijing_iso(),
            'completed_at': '',
            'rate': USER_ASSET_WEEKLY_TAX_RATE,
            'threshold': USER_ASSET_WEEKLY_TAX_THRESHOLD,
            'processed_user_ids': [],
            'rows': [],
            'skipped_rows': [],
            'total_tax': 0,
        }
        records[week_id] = record
    record.setdefault('week_id', week_id)
    record.setdefault('status', 'running')
    record.setdefault('started_at', beijing_iso())
    record.setdefault('completed_at', '')
    record.setdefault('rate', USER_ASSET_WEEKLY_TAX_RATE)
    record.setdefault('threshold', USER_ASSET_WEEKLY_TAX_THRESHOLD)
    if not isinstance(record.get('processed_user_ids'), list):
        record['processed_user_ids'] = []
    if not isinstance(record.get('rows'), list):
        record['rows'] = []
    if not isinstance(record.get('skipped_rows'), list):
        record['skipped_rows'] = []
    record.setdefault('total_tax', 0)
    return record


def settle_weekly_user_asset_tax(week_id: str | None = None, *, now: Any | None = None) -> dict[str, Any]:
    wid = str(week_id or current_user_asset_tax_week_id(now)).strip()
    if not wid:
        raise EconomyError('missing week_id')
    with EconomyLock():
        data = load_economy_unlocked()
        record = _weekly_asset_tax_record_unlocked(data, wid)
        if str(record.get('status') or '') == 'complete':
            save_economy_unlocked(data)
            return {'ok': True, 'week_id': wid, 'already_settled': True, 'taxed_count': len(record.get('rows') or []), 'total_tax': int(record.get('total_tax') or 0)}
        save_economy_unlocked(data)

    wallets = asset_service.list_wallets()
    candidates = []
    for wallet in wallets:
        if not isinstance(wallet, dict):
            continue
        uid = str(wallet.get('user_id') or '').strip()
        available = _fmt_amount(wallet.get('available'))
        tax = _weekly_asset_tax_amount(available)
        if uid and tax > 0:
            candidates.append({'user_id': uid, 'available_before': available, 'tax': tax})

    for candidate in candidates:
        uid = candidate['user_id']
        with EconomyLock():
            data = load_economy_unlocked()
            record = _weekly_asset_tax_record_unlocked(data, wid)
            processed = {str(x) for x in record.get('processed_user_ids', [])}
            if uid in processed:
                save_economy_unlocked(data)
                continue
            save_economy_unlocked(data)

        tax = int(candidate.get('tax') or 0)
        reason = f'{wid} 功勋资产5%周税'
        row: dict[str, Any]
        try:
            wallet_after, merit_tx = fund_receive_user(uid, tax, reason, USER_ASSET_WEEKLY_TAX_OPERATOR, tx_type='weekly_user_asset_tax')
            row = {
                'user_id': uid,
                'available_before': int(candidate.get('available_before') or 0),
                'tax': tax,
                'available_after': int(wallet_after.get('available') or 0),
                'merit_tx_id': str(merit_tx.get('tx_id') or ''),
            }
            row_key = 'rows'
        except Exception as exc:
            row = {
                'user_id': uid,
                'available_before': int(candidate.get('available_before') or 0),
                'tax': tax,
                'reason': str(exc)[:160],
            }
            row_key = 'skipped_rows'

        with EconomyLock():
            data = load_economy_unlocked()
            record = _weekly_asset_tax_record_unlocked(data, wid)
            processed = [str(x) for x in record.get('processed_user_ids', [])]
            if uid not in processed:
                processed.append(uid)
            record['processed_user_ids'] = processed
            rows = record.setdefault(row_key, [])
            if isinstance(rows, list):
                rows.append(row)
            if row_key == 'rows':
                record['total_tax'] = int(record.get('total_tax') or 0) + tax
            save_economy_unlocked(data)

    with EconomyLock():
        data = load_economy_unlocked()
        record = _weekly_asset_tax_record_unlocked(data, wid)
        record['status'] = 'complete'
        record['completed_at'] = beijing_iso()
        record['candidate_count'] = len(candidates)
        save_economy_unlocked(data)
        final_total = int(record.get('total_tax') or 0)
        final_taxed = len(record.get('rows') or [])
        final_skipped = len(record.get('skipped_rows') or [])
    append_audit('weekly_user_asset_tax_settled', {'week_id': wid, 'taxed_count': final_taxed, 'skipped_count': final_skipped, 'total_tax': final_total})
    return {'ok': True, 'week_id': wid, 'already_settled': False, 'taxed_count': final_taxed, 'skipped_count': final_skipped, 'total_tax': final_total}


def _load_wotb_global_bindings() -> dict[str, Any]:
    try:
        data = json.loads(WOTB_BINDINGS_PATH.read_text(encoding='utf-8'))
    except Exception:
        return {}
    global_rows = data.get('global') if isinstance(data, dict) else {}
    return global_rows if isinstance(global_rows, dict) else {}


def _normalize_salary_subgroup(value: str) -> str:
    text = str(value or '').strip().upper().replace(' ', '').replace('_', '-')
    if not text:
        return ''
    if text in {'HHC', '总部', 'HHC总部'}:
        return 'HHC'
    m = re.search(r'HHC-?([A-Z])', text)
    if m:
        return f'HHC-{m.group(1)}'
    m = re.search(r'([A-Z])团', str(value or '').strip(), re.IGNORECASE)
    if m:
        return f'HHC-{m.group(1).upper()}'
    return ''


def _salary_subgroup_for_user(user_id: str, bindings: dict[str, Any]) -> str:
    row = bindings.get(str(user_id or '').strip())
    if not isinstance(row, dict):
        return ''
    clan = row.get('clan') if isinstance(row.get('clan'), dict) else {}
    candidates = [
        clan.get('clan_tag') if isinstance(clan, dict) else '',
        row.get('division'),
        row.get('qq_display_name'),
        row.get('card'),
        row.get('nickname'),
    ]
    for candidate in candidates:
        subgroup = _normalize_salary_subgroup(str(candidate or ''))
        if subgroup:
            return subgroup
    return ''


def _build_salary_plan(leader_user_ids: list[str], deputy_user_ids: list[str]) -> list[dict[str, Any]]:
    bindings = _load_wotb_global_bindings()
    rows: list[dict[str, Any]] = []
    for uid in leader_user_ids:
        uid = str(uid or '').strip()
        if uid:
            rows.append({'user_id': uid, 'role': 'leader', 'amount': LEADER_WEEKLY_SALARY, 'subgroup': _salary_subgroup_for_user(uid, bindings)})
    leader_set = {str(row.get('user_id') or '') for row in rows}
    for uid in deputy_user_ids:
        uid = str(uid or '').strip()
        if uid and uid not in leader_set:
            rows.append({'user_id': uid, 'role': 'deputy', 'amount': DEPUTY_WEEKLY_SALARY, 'subgroup': _salary_subgroup_for_user(uid, bindings)})
    return rows


def _normalize_contribution_player_name(value: Any) -> str:
    return re.sub(r'[^a-z0-9_.-]+', '', str(value or '').strip().lower())


def _contribution_score(value: Any) -> int | None:
    if isinstance(value, (int, float)):
        return int(value)
    match = re.search(r'-?\d+', str(value or ''))
    return int(match.group(0)) if match else None


def _contribution_binding_index(bindings: dict[str, Any]) -> dict[str, str]:
    index: dict[str, str] = {}
    duplicates: set[str] = set()
    for uid, row in bindings.items():
        if not isinstance(row, dict):
            continue
        names = [
            row.get('nickname'),
            row.get('bound_nickname'),
            row.get('account_name'),
            row.get('player_name'),
        ]
        for name in names:
            key = _normalize_contribution_player_name(name)
            if not key:
                continue
            if key in index and index[key] != str(uid):
                duplicates.add(key)
                index.pop(key, None)
                continue
            if key not in duplicates:
                index[key] = str(uid)
    return index


def _build_contribution_reward_plan(latest_by_subgroup: dict[str, dict[str, Any]], bindings: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    binding_index = _contribution_binding_index(bindings)
    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen_user_ids: set[str] = set()
    for subgroup, item in sorted(latest_by_subgroup.items()):
        validation = item.get('image_validation') if isinstance(item.get('image_validation'), dict) else {}
        members = validation.get('ranking_members') if isinstance(validation.get('ranking_members'), list) else []
        for idx, member in enumerate(members[:3], start=1):
            if not isinstance(member, dict):
                continue
            rank = int(member.get('rank') or idx)
            amount = int(CONTRIBUTION_REWARD_AMOUNTS_BY_RANK.get(rank, 0))
            name = str(member.get('name') or '').strip()
            score = _contribution_score(member.get('score'))
            base = {'subgroup': subgroup, 'rank': rank, 'name': name, 'score': score, 'amount': amount}
            if amount <= 0:
                skipped.append(dict(base, reason='rank_not_rewarded'))
                continue
            if score is None:
                skipped.append(dict(base, reason='missing_score'))
                continue
            if score <= CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE:
                skipped.append(dict(base, reason='score_below_or_equal_threshold'))
                continue
            key = _normalize_contribution_player_name(name)
            uid = binding_index.get(key, '')
            if not uid:
                skipped.append(dict(base, reason='binding_not_found'))
                continue
            if uid in seen_user_ids:
                skipped.append(dict(base, user_id=uid, reason='duplicate_user'))
                continue
            seen_user_ids.add(uid)
            rows.append(dict(base, user_id=uid))
    return rows, skipped


def _deduct_subgroup_contribution_rewards_unlocked(data: dict[str, Any], reward_plan: list[dict[str, Any]], skipped: list[dict[str, Any]], reason: str, week_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    skipped_rows: list[dict[str, Any]] = list(skipped)
    subgroups = data.get('subgroups') if isinstance(data.get('subgroups'), dict) else {}
    for item in reward_plan:
        subgroup = str(item.get('subgroup') or '').strip()
        uid = str(item.get('user_id') or '').strip()
        amount = _fmt_amount(item.get('amount'))
        if not subgroup or not uid or amount <= 0:
            skipped_rows.append(dict(item, reason='invalid_reward_row'))
            continue
        acct = subgroups.get(subgroup)
        if not isinstance(acct, dict):
            skipped_rows.append(dict(item, reason='missing_subgroup_account'))
            continue
        if _fmt_amount(acct.get('balance')) < amount:
            skipped_rows.append(dict(item, reason='insufficient_subgroup_balance'))
            continue
        acct['balance'] = _fmt_amount(acct.get('balance')) - amount
        acct['total_out'] = _fmt_amount(acct.get('total_out')) + amount
        acct['updated_at'] = beijing_iso()
        tx = _tx(
            data,
            'subgroup_contribution_reward_deduct',
            amount,
            source=f'分团账户:{subgroup}',
            target=f'user:{uid}',
            reason=reason,
            week_id=week_id,
            meta={
                'rank': int(item.get('rank') or 0),
                'name': str(item.get('name') or ''),
                'score': item.get('score'),
                'threshold': CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE,
            },
        )
        rows.append(dict(item, amount=amount, economy_tx_id=str(tx.get('tx_id') or '')))
    return rows, skipped_rows


def _contribution_items_from_deduct_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows if isinstance(row, dict) and str(row.get('user_id') or '').strip() and _fmt_amount(row.get('amount')) > 0]


def _deduct_subgroup_salary_unlocked(data: dict[str, Any], salary_plan: list[dict[str, Any]], reason: str, week_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    skipped: list[dict[str, Any]] = []
    for row in salary_plan:
        subgroup = str(row.get('subgroup') or '').strip()
        if not subgroup:
            skipped.append({'user_id': str(row.get('user_id') or ''), 'role': str(row.get('role') or ''), 'amount': _fmt_amount(row.get('amount')), 'subgroup': '', 'reason': 'missing_subgroup_binding'})
            continue
        grouped.setdefault(subgroup, []).append(dict(row))

    rows: list[dict[str, Any]] = []
    subgroups = data.get('subgroups') if isinstance(data.get('subgroups'), dict) else {}
    for subgroup in sorted(grouped):
        officials = grouped[subgroup]
        required = sum(_fmt_amount(item.get('amount')) for item in officials)
        acct = subgroups.get(subgroup)
        if not isinstance(acct, dict):
            skipped.append({'subgroup': subgroup, 'amount': required, 'officials': officials, 'reason': 'missing_subgroup_account'})
            continue
        available = _fmt_amount(acct.get('balance'))
        if available < required:
            skipped.append({'subgroup': subgroup, 'amount': required, 'available': available, 'officials': officials, 'reason': 'insufficient_subgroup_balance'})
            continue
        acct['balance'] = available - required
        acct['total_out'] = _fmt_amount(acct.get('total_out')) + required
        acct['salary_paid'] = _fmt_amount(acct.get('salary_paid')) + required
        acct['updated_at'] = beijing_iso()
        _tx(data, 'subgroup_salary_pool_deduct', required, source=f'分团账户:{subgroup}', target='干部工资池', reason=reason, week_id=week_id, meta={'officials': officials, 'salary_rule': 'same_subgroup_all_or_nothing'})
        rows.append({'subgroup': subgroup, 'amount': required, 'officials': officials})
    return rows, skipped


def _salary_items_from_deduct_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for row in rows:
        subgroup = str(row.get('subgroup') or '')
        for item in row.get('officials') if isinstance(row.get('officials'), list) else []:
            if isinstance(item, dict):
                out = dict(item)
                out['subgroup'] = subgroup
                items.append(out)
    return items



def _legacy_weekly_settlement_record_unlocked(data: dict[str, Any], week_id: str) -> dict[str, Any] | None:
    rows = [
        row for row in data.get('transactions', []) if isinstance(row, dict)
        and str(row.get('week_id') or '') == week_id
        and str(row.get('type') or '') == 'weekly_merit_settlement'
        and not bool((row.get('meta') or {}).get('legacy_flow_repaired'))
    ]
    if not rows:
        return None
    production_rows: list[dict[str, Any]] = []
    tax_rows: list[dict[str, Any]] = []
    for row in rows:
        amount = _fmt_amount(row.get('amount'))
        source = str(row.get('source') or '').strip()
        target = str(row.get('target') or '').strip()
        if target == '军团基金':
            tax_rows.append({'subgroup': source, 'amount': amount, 'tx_id': str(row.get('tx_id') or '')})
            continue
        production_rows.append({
            'subgroup': target,
            'completed_rewards': None,
            'production': amount,
            'tax': 0,
            'net': amount,
            'tx_id': str(row.get('tx_id') or ''),
        })
    return {
        'version': WEEKLY_ECONOMY_VERSION,
        'settled': True,
        'settled_at': beijing_iso(),
        'legacy_reconciled': True,
        'production_rows': production_rows,
        'tax_rows': tax_rows,
        'salary_deduct_rows': [],
        'salary_rows': [],
        'leader_salary': LEADER_WEEKLY_SALARY,
        'deputy_salary': DEPUTY_WEEKLY_SALARY,
    }


def repair_legacy_weekly_settlement_flows(week_id: str) -> dict[str, Any]:
    wid = str(week_id or '').strip()
    if not wid:
        raise EconomyError('missing week_id')
    with EconomyLock():
        data = load_economy_unlocked()
        txs = data.get('transactions') if isinstance(data.get('transactions'), list) else []
        production_rows = [
            row for row in txs if isinstance(row, dict)
            and str(row.get('week_id') or '') == wid
            and str(row.get('type') or '') == 'weekly_merit_settlement'
            and str(row.get('source') or '') == '军团基金'
            and str(row.get('target') or '').strip()
            and not bool((row.get('meta') or {}).get('legacy_flow_repaired'))
        ]
        if not production_rows:
            return {'changed': False, 'week_id': wid, 'repaired_rows': []}
        repaired: list[dict[str, Any]] = []
        for row in production_rows:
            target = str(row.get('target') or '').strip()
            net = _fmt_amount(row.get('amount'))
            if net <= 0:
                continue
            tax = int(round(net * LEGION_TAX_RATE / max(0.01, 1.0 - LEGION_TAX_RATE)))
            gross = net + tax
            acct = _subgroup(data, target)
            acct['total_in'] = _fmt_amount(acct.get('total_in')) + tax
            acct['total_out'] = _fmt_amount(acct.get('total_out')) + tax
            acct['tax_paid'] = _fmt_amount(acct.get('tax_paid')) + tax
            acct['updated_at'] = beijing_iso()
            meta = row.get('meta') if isinstance(row.get('meta'), dict) else {}
            meta.update({'legacy_flow_repaired': True, 'legacy_source': '军团基金', 'legacy_net_amount': net, 'tax': tax})
            row['type'] = 'subgroup_weekly_production'
            row['amount'] = gross
            row['source'] = f'{wid}任务进度'
            row['target'] = f'分团账户:{target}'
            row['reason'] = f'{wid} 分团任务进度自动换算入账'
            row['meta'] = meta
            repaired.append({'subgroup': target, 'production': gross, 'tax': tax, 'net': net, 'tx_id': str(row.get('tx_id') or '')})
        if not repaired:
            return {'changed': False, 'week_id': wid, 'repaired_rows': []}
        weeks = data.setdefault('weeks', {})
        weeks[wid] = {
            'version': WEEKLY_ECONOMY_VERSION,
            'settled': True,
            'settled_at': beijing_iso(),
            'legacy_flow_repaired': True,
            'production_rows': repaired,
            'tax_rows': [{'subgroup': row['subgroup'], 'amount': row['tax']} for row in repaired if row.get('tax')],
            'salary_deduct_rows': [],
            'salary_rows': [],
            'leader_salary': LEADER_WEEKLY_SALARY,
            'deputy_salary': DEPUTY_WEEKLY_SALARY,
        }
        save_economy_unlocked(data)
    append_audit('weekly_economy_legacy_flow_repaired', {'week_id': wid, 'repaired_rows': repaired})
    return {'changed': True, 'week_id': wid, 'repaired_rows': repaired}


def settle_weekly_economy(week_id: str, valid_submissions: list[dict[str, Any]], leader_user_ids: list[str], deputy_user_ids: list[str]) -> dict[str, Any]:
    wid = str(week_id or '').strip()
    if not wid:
        raise EconomyError('missing week_id')
    latest_by_subgroup: dict[str, dict[str, Any]] = {}
    for item in valid_submissions:
        if not isinstance(item, dict):
            continue
        subgroup = str(item.get('subgroup') or '').strip()
        if not subgroup or subgroup == 'unknown':
            continue
        current = latest_by_subgroup.get(subgroup)
        if current is None or str(item.get('received_at') or '') >= str(current.get('received_at') or ''):
            latest_by_subgroup[subgroup] = item
    leaders: list[str] = []
    for uid in leader_user_ids:
        uid = str(uid or '').strip()
        if uid and uid not in leaders:
            leaders.append(uid)
    deputies: list[str] = []
    for uid in deputy_user_ids:
        uid = str(uid or '').strip()
        if uid and uid not in deputies and uid not in leaders:
            deputies.append(uid)
    salary_plan = _build_salary_plan(leaders, deputies)
    contribution_plan, contribution_pre_skipped = _build_contribution_reward_plan(latest_by_subgroup, _load_wotb_global_bindings())

    with EconomyLock():
        data = load_economy_unlocked()
        weeks = data.setdefault('weeks', {})
        existing = weeks.get(wid)
        if isinstance(existing, dict) and existing.get('settled'):
            salary_rows = existing.get('salary_rows') if isinstance(existing.get('salary_rows'), list) else []
            contribution_done = isinstance(existing.get('contribution_reward_rows'), list) or isinstance(existing.get('contribution_reward_skipped_rows'), list)
            if (not salary_plan or salary_rows) and (not contribution_plan or contribution_done):
                return dict(existing, already_settled=True)
            if not isinstance(existing.get('salary_deduct_rows'), list) or not existing.get('salary_deduct_rows'):
                salary_deduct_rows, salary_skipped_rows = _deduct_subgroup_salary_unlocked(data, salary_plan, f'{wid} 干部工资', wid)
                existing['salary_deduct_rows'] = salary_deduct_rows
                existing['salary_skipped_rows'] = salary_skipped_rows
            if contribution_plan and not contribution_done:
                reward_deduct_rows, reward_skipped_rows = _deduct_subgroup_contribution_rewards_unlocked(data, contribution_plan, contribution_pre_skipped, f'{wid} 周贡献前三奖励', wid)
                existing['contribution_reward_deduct_rows'] = reward_deduct_rows
                existing['contribution_reward_skipped_rows'] = reward_skipped_rows
                existing['contribution_reward_rows'] = []
                existing['contribution_reward_rule'] = {'min_score_exclusive': CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE, 'amounts_by_rank': dict(CONTRIBUTION_REWARD_AMOUNTS_BY_RANK)}
            existing.setdefault('leader_salary', LEADER_WEEKLY_SALARY)
            existing.setdefault('deputy_salary', DEPUTY_WEEKLY_SALARY)
            existing['salary_completion_repaired'] = True
            existing['salary_rule'] = 'same_subgroup_all_or_nothing'
            weeks[wid] = existing
            save_economy_unlocked(data)
        else:
            existing = None

        legacy = None if existing is not None else _legacy_weekly_settlement_record_unlocked(data, wid)
        if legacy is not None:
            salary_deduct_rows, salary_skipped_rows = _deduct_subgroup_salary_unlocked(data, salary_plan, f'{wid} 干部工资', wid) if salary_plan else ([], [])
            legacy['salary_deduct_rows'] = salary_deduct_rows
            legacy['salary_skipped_rows'] = salary_skipped_rows
            legacy['salary_rule'] = 'same_subgroup_all_or_nothing'
            weeks[wid] = legacy
            save_economy_unlocked(data)
        elif existing is None:
            production_rows: list[dict[str, Any]] = []
            tax_rows: list[dict[str, Any]] = []
            for subgroup, item in sorted(latest_by_subgroup.items()):
                validation = item.get('image_validation') if isinstance(item.get('image_validation'), dict) else {}
                try:
                    completed = int(validation.get('completed_rewards') or 0)
                except Exception:
                    completed = 0
                completed = max(0, min(10, completed))
                production = min(completed * TASK_REWARD_PER_PROGRESS, TASK_WEEKLY_PRODUCTION_CAP_PER_SUBGROUP)
                tax = int(math.floor(production * LEGION_TAX_RATE))
                acct = _subgroup(data, subgroup)
                if production > 0:
                    acct['balance'] = _fmt_amount(acct.get('balance')) + production
                    acct['total_in'] = _fmt_amount(acct.get('total_in')) + production
                    acct['updated_at'] = beijing_iso()
                    _tx(data, 'subgroup_weekly_production', production, source=f'{completed}任务进度', target=f'分团账户:{subgroup}', reason=f'{wid} 分团任务生产资料入账', week_id=wid, meta={'completed_rewards': completed, 'amount_per_progress': TASK_REWARD_PER_PROGRESS, 'weekly_cap': TASK_WEEKLY_PRODUCTION_CAP_PER_SUBGROUP})
                if tax > 0:
                    acct['balance'] = _fmt_amount(acct.get('balance')) - tax
                    acct['total_out'] = _fmt_amount(acct.get('total_out')) + tax
                    acct['tax_paid'] = _fmt_amount(acct.get('tax_paid')) + tax
                    acct['updated_at'] = beijing_iso()
                    fund = data['fund']
                    fund['balance'] = _fmt_amount(fund.get('balance')) + tax
                    fund['total_in'] = _fmt_amount(fund.get('total_in')) + tax
                    fund['updated_at'] = beijing_iso()
                    _tx(data, 'weekly_tax', tax, source=f'分团账户:{subgroup}', target='军团基金', reason=f'{wid} 本周收益20%税务', week_id=wid)
                production_rows.append({'subgroup': subgroup, 'completed_rewards': completed, 'production': production, 'tax': tax, 'net': production - tax})
                if tax > 0:
                    tax_rows.append({'subgroup': subgroup, 'amount': tax})
            reward_deduct_rows, reward_skipped_rows = _deduct_subgroup_contribution_rewards_unlocked(data, contribution_plan, contribution_pre_skipped, f'{wid} 周贡献前三奖励', wid) if (contribution_plan or contribution_pre_skipped) else ([], [])
            salary_deduct_rows, salary_skipped_rows = _deduct_subgroup_salary_unlocked(data, salary_plan, f'{wid} 干部工资', wid) if salary_plan else ([], [])
            weeks[wid] = {
                'version': WEEKLY_ECONOMY_VERSION,
                'settled': True,
                'settled_at': beijing_iso(),
                'production_rows': production_rows,
                'tax_rows': tax_rows,
                'contribution_reward_deduct_rows': reward_deduct_rows,
                'contribution_reward_skipped_rows': reward_skipped_rows,
                'contribution_reward_rows': [],
                'contribution_reward_rule': {'min_score_exclusive': CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE, 'amounts_by_rank': dict(CONTRIBUTION_REWARD_AMOUNTS_BY_RANK)},
                'salary_deduct_rows': salary_deduct_rows,
                'salary_skipped_rows': salary_skipped_rows,
                'salary_rows': [],
                'salary_rule': 'same_subgroup_all_or_nothing',
                'leader_salary': LEADER_WEEKLY_SALARY,
                'deputy_salary': DEPUTY_WEEKLY_SALARY,
            }
            save_economy_unlocked(data)

    with EconomyLock():
        data = load_economy_unlocked()
        week_record = data.get('weeks', {}).get(wid) if isinstance(data.get('weeks'), dict) else None
        payable_salary_items = _salary_items_from_deduct_rows(week_record.get('salary_deduct_rows') if isinstance(week_record, dict) and isinstance(week_record.get('salary_deduct_rows'), list) else [])
        recorded_salary_rows = week_record.get('salary_rows') if isinstance(week_record, dict) and isinstance(week_record.get('salary_rows'), list) else []
        recorded_user_ids = {str(row.get('user_id') or '') for row in recorded_salary_rows if isinstance(row, dict)}
        payable_contribution_items = _contribution_items_from_deduct_rows(week_record.get('contribution_reward_deduct_rows') if isinstance(week_record, dict) and isinstance(week_record.get('contribution_reward_deduct_rows'), list) else [])
        recorded_contribution_rows = week_record.get('contribution_reward_rows') if isinstance(week_record, dict) and isinstance(week_record.get('contribution_reward_rows'), list) else []
        recorded_contribution_tx_ids = {str(row.get('economy_tx_id') or '') for row in recorded_contribution_rows if isinstance(row, dict)}
    granted_salary_rows: list[dict[str, Any]] = list(recorded_salary_rows)
    for item in payable_salary_items:
        uid = str(item.get('user_id') or '').strip()
        if not uid or uid in recorded_user_ids:
            continue
        amount = _fmt_amount(item.get('amount'))
        role = str(item.get('role') or '')
        label = '团长' if role == 'leader' else '副团长'
        wallet, tx = grant_merit(uid, amount, f'{wid} {label}工资（分团账户结算）', 'weekly_economy', tx_type='salary')
        granted_salary_rows.append({'user_id': uid, 'role': role, 'subgroup': str(item.get('subgroup') or ''), 'amount': amount, 'tx_id': str(tx.get('tx_id') or ''), 'balance': int(wallet.get('available') or 0)})
        recorded_user_ids.add(uid)
    granted_contribution_rows: list[dict[str, Any]] = list(recorded_contribution_rows)
    for item in payable_contribution_items:
        economy_tx_id = str(item.get('economy_tx_id') or '')
        if economy_tx_id and economy_tx_id in recorded_contribution_tx_ids:
            continue
        uid = str(item.get('user_id') or '').strip()
        if not uid:
            continue
        amount = _fmt_amount(item.get('amount'))
        wallet, tx = grant_merit(uid, amount, f'{wid} 周贡献第{int(item.get("rank") or 0)}名奖励（{item.get("score")}贡献）', 'weekly_economy', tx_type='weekly_contribution_reward')
        granted_contribution_rows.append({
            'user_id': uid,
            'subgroup': str(item.get('subgroup') or ''),
            'rank': int(item.get('rank') or 0),
            'name': str(item.get('name') or ''),
            'score': item.get('score'),
            'amount': amount,
            'tx_id': str(tx.get('tx_id') or ''),
            'balance': int(wallet.get('available') or 0),
            'economy_tx_id': economy_tx_id,
        })
        if economy_tx_id:
            recorded_contribution_tx_ids.add(economy_tx_id)

    with EconomyLock():
        data = load_economy_unlocked()
        if isinstance(data.get('weeks', {}).get(wid), dict):
            week_record = data['weeks'][wid]
            recorded_salary_tx_ids = {str(row.get('economy_tx_id') or '') for row in week_record.get('salary_rows', []) if isinstance(row, dict)}
            for row in granted_salary_rows:
                if not isinstance(row, dict):
                    continue
                if str(row.get('economy_tx_id') or '') in recorded_salary_tx_ids and str(row.get('economy_tx_id') or ''):
                    continue
                tx = _tx(data, 'salary_grant', _fmt_amount(row.get('amount')), source=f'分团账户:{row.get("subgroup")}', target=f'user:{row.get("user_id")}', reason=f'{wid} 干部工资发放', week_id=wid, meta={'role': str(row.get('role') or ''), 'subgroup': str(row.get('subgroup') or ''), 'merit_tx_id': str(row.get('tx_id') or ''), 'salary_rule': 'same_subgroup_all_or_nothing'})
                row['economy_tx_id'] = str(tx.get('tx_id') or '')
                recorded_salary_tx_ids.add(str(row.get('economy_tx_id') or ''))
            week_record['salary_rows'] = granted_salary_rows
            week_record['salary_rule'] = 'same_subgroup_all_or_nothing'
            week_record['contribution_reward_rows'] = granted_contribution_rows
            week_record['contribution_reward_rule'] = {'min_score_exclusive': CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE, 'amounts_by_rank': dict(CONTRIBUTION_REWARD_AMOUNTS_BY_RANK)}
            save_economy_unlocked(data)
            result = dict(week_record)
        else:
            result = {'settled': True, 'salary_rows': granted_salary_rows, 'contribution_reward_rows': granted_contribution_rows}
    append_audit('weekly_economy_settled', {'week_id': wid, 'production_rows': result.get('production_rows'), 'salary_rows': result.get('salary_rows'), 'salary_skipped_rows': result.get('salary_skipped_rows'), 'contribution_reward_rows': result.get('contribution_reward_rows'), 'contribution_reward_skipped_rows': result.get('contribution_reward_skipped_rows')})
    return result
