from __future__ import annotations

import fcntl
import json
import os
import tempfile
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from plugins.arsenal import arsenal_catalog
from alyx_interaction_runtime.app.audit_logger import audit
from alyx_interaction_runtime.app.config_service import get_state_root
from alyx_interaction_runtime.app.time_service import beijing_iso

ARSENAL_DIR = get_state_root() / 'merit' / 'arsenal'
ACCOUNT_PATH = ARSENAL_DIR / 'steam_balance_account.json'
LOCK_PATH = ARSENAL_DIR / 'steam_balance_account.lock'

MASTER_USER_ID = '534612161'
LOW_BALANCE_THRESHOLD_USD = 100.0


class SteamBalanceLock:
    def __enter__(self):
        ARSENAL_DIR.mkdir(parents=True, exist_ok=True)
        self._fh = LOCK_PATH.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


def _empty_account() -> dict[str, Any]:
    now = beijing_iso()
    return {
        'version': 1,
        'account_id': 'ironblood_arsenal_steam_balance_usd',
        'currency': 'USD',
        'balance_usd': 0.0,
        'low_balance_threshold_usd': LOW_BALANCE_THRESHOLD_USD,
        'created_at': now,
        'updated_at': now,
        'ledger': [],
    }


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        if not path.exists():
            return json.loads(json.dumps(default, ensure_ascii=False))
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else json.loads(json.dumps(default, ensure_ascii=False))
    except Exception:
        return json.loads(json.dumps(default, ensure_ascii=False))


def _write_json(path: Path, data: dict[str, Any]) -> None:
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


def ensure_account() -> dict[str, Any]:
    with SteamBalanceLock():
        account = _read_json(ACCOUNT_PATH, _empty_account())
        changed = False
        base = _empty_account()
        for key, value in base.items():
            if key not in account:
                account[key] = value
                changed = True
        if not isinstance(account.get('ledger'), list):
            account['ledger'] = []
            changed = True
        if changed or not ACCOUNT_PATH.exists():
            account['updated_at'] = beijing_iso()
            _write_json(ACCOUNT_PATH, account)
        return json.loads(json.dumps(account, ensure_ascii=False))


def load_account() -> dict[str, Any]:
    return ensure_account()


def order_usd_amount(order: dict[str, Any]) -> float:
    product = arsenal_catalog.get_product(str(order.get('sku') or '')) or {}
    candidates = (
        order.get('steam_balance_debit_usd'),
        order.get('usd_price'),
        product.get('usd_price'),
        arsenal_catalog.usd_price_from_standard_cny(order.get('price_cny')),
    )
    for value in candidates:
        try:
            amount = Decimal(str(value or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        except (InvalidOperation, TypeError, ValueError):
            continue
        if amount > 0:
            return float(amount)
    return 0.0


def record_completed_order_debit(order: dict[str, Any], operator_user_id: str) -> dict[str, Any]:
    if str(order.get('order_type') or '') == 'merit_recharge':
        return {'deducted': False, 'reason': 'merit_recharge_order'}
    if str(order.get('user_id') or '') == MASTER_USER_ID:
        return {'deducted': False, 'reason': 'master_order_exempt'}
    order_id = str(order.get('order_id') or '').strip()
    amount = order_usd_amount(order)
    if not order_id:
        return {'deducted': False, 'reason': 'missing_order_id'}
    if amount <= 0:
        return {'deducted': False, 'reason': 'missing_usd_amount'}

    with SteamBalanceLock():
        account = _read_json(ACCOUNT_PATH, _empty_account())
        ledger = account.setdefault('ledger', [])
        if not isinstance(ledger, list):
            ledger = []
            account['ledger'] = ledger
        for entry in ledger:
            if isinstance(entry, dict) and str(entry.get('order_id') or '') == order_id and str(entry.get('type') or '') == 'order_debit':
                return {'deducted': False, 'reason': 'already_recorded', 'account': json.loads(json.dumps(account, ensure_ascii=False))}

        before = round(float(account.get('balance_usd') or 0), 2)
        after = round(before - amount, 2)
        entry = {
            'type': 'order_debit',
            'order_id': order_id,
            'user_id': str(order.get('user_id') or ''),
            'item_name': str(order.get('item_name') or ''),
            'amount_usd': amount,
            'balance_before_usd': before,
            'balance_after_usd': after,
            'operator_user_id': str(operator_user_id or ''),
            'created_at': beijing_iso(),
        }
        ledger.append(entry)
        account['balance_usd'] = after
        account['updated_at'] = beijing_iso()
        _write_json(ACCOUNT_PATH, account)

    audit('arsenal_steam_balance_order_debited', order_id=order_id, amount_usd=amount, balance_after_usd=after)
    return {
        'deducted': True,
        'amount_usd': amount,
        'balance_before_usd': before,
        'balance_after_usd': after,
        'low_balance': after < float(account.get('low_balance_threshold_usd') or LOW_BALANCE_THRESHOLD_USD),
        'account': json.loads(json.dumps(account, ensure_ascii=False)),
    }


def low_balance(account: dict[str, Any] | None = None) -> bool:
    row = account or load_account()
    return float(row.get('balance_usd') or 0) < float(row.get('low_balance_threshold_usd') or LOW_BALANCE_THRESHOLD_USD)
