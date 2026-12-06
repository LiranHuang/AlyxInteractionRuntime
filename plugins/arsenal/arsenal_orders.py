from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from plugins.arsenal import arsenal_catalog, arsenal_steam_balance
from alyx_interaction_runtime.app.audit_logger import audit, preview_text
from plugins.economy.state.merit_economy import EconomyError, fund_refund_user
from alyx_interaction_runtime.app.config_service import get_state_root
from plugins.economy.state.merit_wallet import MeritError, deduct_merit, get_wallet, grant_merit
from alyx_interaction_runtime.app.time_service import beijing_iso

ARSENAL_DIR = get_state_root() / 'merit' / 'arsenal'
ORDERS_PATH = ARSENAL_DIR / 'orders.json'
SESSIONS_PATH = ARSENAL_DIR / 'user_sessions.json'
AUDIT_PATH = ARSENAL_DIR / 'audit.jsonl'
QQMA_DISPATCHES_PATH = ARSENAL_DIR / 'qqma_dispatches.jsonl'
LOCK_PATH = ARSENAL_DIR / 'orders.lock'
SECRET_PATH = ARSENAL_DIR / 'secret.key'

MERIT_PER_CNY = 10
MAX_DISCOUNT_CNY = 5.0
MAX_DISCOUNT_MERIT = int(MAX_DISCOUNT_CNY * MERIT_PER_CNY)
MIN_PAYABLE_CNY = 0.01
MERIT_RECHARGE_PER_CNY = 10
DEFAULT_RECHARGE_SERVER = 'asia'
RECHARGE_MINUTES_PER_ORDER = 10
FIRST_ORDER_DISCOUNT_STRATEGY = 'first_order_10_percent'
MERIT_DISCOUNT_STRATEGY = 'merit_discount'
FIRST_ORDER_DISCOUNT_RATE = 0.9
FIRST_ORDER_DISCOUNT_MAX_USD = 20.0
FIRST_ORDER_DISCOUNT_CAMPAIGN_START = '2026-06-28T00:00:00+08:00'
FIRST_ORDER_DISCOUNT_CAMPAIGN_END = '2026-07-06T00:00:00+08:00'
USER_SCOPED_PURCHASE_LIMITS_ENABLED = False
MENU_SESSION_TTL_HOURS = 12
MENU_SESSION_EXPIRING_STEPS = {
    'arsenal_menu',
    'product',
    'shop_front',
    'shop_front_series',
    'discount',
    'custom_discount',
    'merit_recharge',
    'custom_merit_recharge',
    'payment',
    'collect_server',
    'collect_credentials',
    'legion_gift_code',
    'creed_menu',
    'merit_qa_menu',
}

OPEN_STATUSES = {
    'pending_pay',
    'paid_declared',
    'collecting_server',
    'collecting_login_account',
    'collecting_password',
    'credentials_submitted',
    'paid_confirmed',
    'processing',
    'recharge_manual_review',
}
QQMA_RECHARGE_ACTIVE_STATUS = 'processing'
QQMA_RECHARGE_QUEUE_STATUS = 'paid_confirmed'
QQMA_RECHARGE_WAITING_STATUSES = {
    QQMA_RECHARGE_QUEUE_STATUS,
    QQMA_RECHARGE_ACTIVE_STATUS,
}

INGAME_SHOP_RAIL_CATEGORIES = {
    'hot',
    'discount',
    'push',
    'resource',
    'tank',
    'gold',
    'esports',
    'premium',
    'container',
}


class ArsenalOrderError(ValueError):
    pass


class ArsenalLock:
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


def _empty_orders() -> dict[str, Any]:
    return {'version': 1, 'orders': {}}


def _empty_sessions() -> dict[str, Any]:
    return {'version': 1, 'sessions': {}}


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        if not path.exists():
            return dict(default)
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else dict(default)
    except Exception:
        return dict(default)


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


def _append_audit(event_type: str, payload: dict[str, Any]) -> None:
    ARSENAL_DIR.mkdir(parents=True, exist_ok=True)
    redacted = dict(payload)
    if 'password' in redacted:
        redacted['password'] = '[REDACTED]'
    if 'password_ciphertext' in redacted:
        redacted['password_ciphertext'] = '[REDACTED]'
    with AUDIT_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': redacted, 'created_at': beijing_iso()}, ensure_ascii=False) + '\n')
    audit('arsenal_' + event_type, **redacted)


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + '\n')


def _existing_qqma_recharge_dispatch(order_id: str) -> dict[str, Any] | None:
    oid = str(order_id or '').strip()
    if not oid or not QQMA_DISPATCHES_PATH.exists():
        return None
    try:
        rows = QQMA_DISPATCHES_PATH.read_text(encoding='utf-8').splitlines()
    except OSError:
        return None
    for line in reversed(rows):
        try:
            envelope = json.loads(line)
        except json.JSONDecodeError:
            continue
        if str(envelope.get('event_type') or '') != 'qqma_recharge_dispatch_ready':
            continue
        if str(envelope.get('order_id') or '') != oid:
            continue
        dispatch = envelope.get('dispatch_json')
        return dict(dispatch) if isinstance(dispatch, dict) else None
    return None


def _secret() -> bytes:
    env = str(os.getenv('ALYX_ARSENAL_SECRET') or '').strip()
    if env:
        return hashlib.sha256(env.encode('utf-8')).digest()
    ARSENAL_DIR.mkdir(parents=True, exist_ok=True)
    if not SECRET_PATH.exists():
        SECRET_PATH.write_text(secrets.token_hex(32) + '\n', encoding='utf-8')
        try:
            SECRET_PATH.chmod(0o600)
        except Exception:
            pass
    return hashlib.sha256(SECRET_PATH.read_bytes()).digest()


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    chunks: list[bytes] = []
    counter = 0
    while sum(len(c) for c in chunks) < length:
        chunks.append(hashlib.sha256(key + nonce + counter.to_bytes(4, 'big')).digest())
        counter += 1
    return b''.join(chunks)[:length]


def encrypt_secret(plain: str) -> str:
    raw = str(plain or '').encode('utf-8')
    nonce = secrets.token_bytes(16)
    key = _secret()
    cipher = bytes(a ^ b for a, b in zip(raw, _keystream(key, nonce, len(raw))))
    mac = hmac.new(key, nonce + cipher, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(nonce + mac + cipher).decode('ascii')


def decrypt_secret(token: str) -> str:
    try:
        blob = base64.urlsafe_b64decode(str(token or '').encode('ascii'))
        nonce, mac, cipher = blob[:16], blob[16:32], blob[32:]
        key = _secret()
        expected = hmac.new(key, nonce + cipher, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            raise ArsenalOrderError('credential integrity check failed')
        raw = bytes(a ^ b for a, b in zip(cipher, _keystream(key, nonce, len(cipher))))
        return raw.decode('utf-8')
    except ArsenalOrderError:
        raise
    except Exception as exc:
        raise ArsenalOrderError(f'credential decrypt failed: {exc.__class__.__name__}')


def password_hint(password: str) -> str:
    text = str(password or '')
    tail = text[-2:] if len(text) >= 2 else '**'
    return f'长度{len(text)}，末尾2位：{tail}'


def calculate_discount(price_cny: float, available_merit: int, requested_merit: int | None = None) -> dict[str, Any]:
    price = round(float(price_cny or 0), 2)
    available = max(0, int(available_merit or 0))
    cap_merit = min(available, MAX_DISCOUNT_MERIT)
    if requested_merit is not None:
        cap_merit = min(cap_merit, max(0, int(requested_merit or 0)))
    max_by_price = max(0, int(((price - MIN_PAYABLE_CNY) * MERIT_PER_CNY) // 1))
    merit_used = min(cap_merit, max_by_price)
    discount = round(merit_used / MERIT_PER_CNY, 2)
    return {
        'merit_used': merit_used,
        'discount_cny': discount,
        'payable_cny': round(max(MIN_PAYABLE_CNY, price - discount), 2),
    }


def calculate_first_order_discount(price_cny: float) -> dict[str, Any]:
    price = round(float(price_cny or 0), 2)
    payable = round(max(MIN_PAYABLE_CNY, price * FIRST_ORDER_DISCOUNT_RATE), 2)
    return {
        'discount_cny': round(max(0.0, price - payable), 2),
        'payable_cny': payable,
    }


def product_first_order_discount_eligible(product: dict[str, Any] | None) -> bool:
    if not isinstance(product, dict):
        return False
    usd_price = product.get('usd_price')
    if usd_price in (None, ''):
        usd_price = arsenal_catalog.usd_price_from_standard_cny(
            product.get('standard_price_cny') or product.get('base_price_cny')
        )
    try:
        usd = float(usd_price or 0)
    except (TypeError, ValueError):
        return False
    return 0 < usd < FIRST_ORDER_DISCOUNT_MAX_USD


def _first_order_campaign_bounds() -> tuple[datetime, datetime]:
    start = _parse_order_time(FIRST_ORDER_DISCOUNT_CAMPAIGN_START)
    end = _parse_order_time(FIRST_ORDER_DISCOUNT_CAMPAIGN_END)
    if start is None or end is None:
        raise ArsenalOrderError('invalid first order discount campaign window')
    return start, end


def _time_in_first_order_campaign(value: Any) -> bool:
    timestamp = _parse_order_time(value)
    if timestamp is None:
        return False
    start, end = _first_order_campaign_bounds()
    return start <= timestamp < end


def _order_is_completed_product_in_first_order_campaign(order: dict[str, Any]) -> bool:
    if str(order.get('order_type') or '') == 'merit_recharge':
        return False
    if str(order.get('status') or '') != 'completed':
        return False
    return _time_in_first_order_campaign(order.get('completed_at'))


def _user_has_completed_product_order_in_first_order_campaign_unlocked(data: dict[str, Any], user_id: str) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    for order in (data.get('orders') or {}).values():
        if not isinstance(order, dict):
            continue
        if str(order.get('user_id') or '') != uid:
            continue
        if _order_is_completed_product_in_first_order_campaign(order):
            return True
    return False


def first_order_discount_available(user_id: str) -> bool:
    return False


def _product_purchase_limit(product: dict[str, Any]) -> int | None:
    try:
        limit = int(product.get('purchase_limit_remaining'))
    except (TypeError, ValueError):
        return None
    return max(0, limit)


def _order_reserves_purchase_limit(order: dict[str, Any]) -> bool:
    status = str(order.get('status') or '').strip()
    return status not in {'cancelled'}


def _user_product_order_count_unlocked(data: dict[str, Any], user_id: str, sku: str) -> int:
    uid = str(user_id or '').strip()
    target_sku = str(sku or '').strip()
    if not uid or not target_sku:
        return 0
    total = 0
    for order in (data.get('orders') or {}).values():
        if not isinstance(order, dict):
            continue
        if str(order.get('order_type') or '') == 'merit_recharge':
            continue
        if str(order.get('user_id') or '') != uid:
            continue
        if str(order.get('sku') or '') != target_sku:
            continue
        if _order_reserves_purchase_limit(order):
            total += 1
    return total


def user_product_purchase_remaining(user_id: str, product: dict[str, Any]) -> int | None:
    limit = _product_purchase_limit(product)
    if limit is None:
        return None
    if not USER_SCOPED_PURCHASE_LIMITS_ENABLED:
        return limit
    uid = str(user_id or '').strip()
    if not uid:
        return limit
    sku = str(product.get('sku') or '').strip()
    with ArsenalLock():
        data = _read_json(ORDERS_PATH, _empty_orders())
        used = _user_product_order_count_unlocked(data, uid, sku)
    return max(0, limit - used)


def new_order_id() -> str:
    stamp = re.sub(r'[^0-9]', '', beijing_iso())[:14]
    return f'ARM{stamp}{secrets.token_hex(2).upper()}'


def load_orders() -> dict[str, Any]:
    with ArsenalLock():
        data = _read_json(ORDERS_PATH, _empty_orders())
        data.setdefault('orders', {})
        _write_json(ORDERS_PATH, data)
        return json.loads(json.dumps(data, ensure_ascii=False))


def load_sessions() -> dict[str, Any]:
    with ArsenalLock():
        data = _read_json(SESSIONS_PATH, _empty_sessions())
        sessions = data.setdefault('sessions', {})
        now = datetime.now(timezone.utc)
        expired = [
            str(uid)
            for uid, row in sessions.items()
            if isinstance(row, dict) and session_is_expired(row, now=now)
        ]
        for uid in expired:
            sessions.pop(uid, None)
        if expired:
            data['last_expired_cleanup_at'] = beijing_iso()
            data['last_expired_cleanup_count'] = len(expired)
        _write_json(SESSIONS_PATH, data)
        return json.loads(json.dumps(data, ensure_ascii=False))


def _save_order_unlocked(order: dict[str, Any]) -> dict[str, Any]:
    data = _read_json(ORDERS_PATH, _empty_orders())
    data.setdefault('orders', {})[str(order.get('order_id') or '')] = dict(order)
    _write_json(ORDERS_PATH, data)
    return dict(order)


def get_order(order_id: str) -> dict[str, Any] | None:
    oid = str(order_id or '').strip()
    if not oid:
        return None
    data = load_orders()
    row = (data.get('orders') or {}).get(oid)
    return dict(row) if isinstance(row, dict) else None


def list_orders(user_id: str | None = None, *, limit: int = 10, open_only: bool = False) -> list[dict[str, Any]]:
    rows = [dict(o) for o in (load_orders().get('orders') or {}).values() if isinstance(o, dict)]
    if user_id:
        rows = [o for o in rows if str(o.get('user_id') or '') == str(user_id)]
    if open_only:
        rows = [o for o in rows if str(o.get('status') or '') in OPEN_STATUSES]
    rows.sort(key=lambda o: str(o.get('created_at') or ''), reverse=True)
    return rows[:max(1, int(limit or 10))]


def _parse_order_time(value: Any) -> datetime | None:
    text = str(value or '').strip()
    if not text:
        return None
    try:
        normalized = text.replace('Z', '+00:00')
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def _is_recharge_order(order: dict[str, Any]) -> bool:
    return str(order.get('order_type') or '') != 'merit_recharge'


def _recharge_order_sort_key(order: dict[str, Any]) -> tuple[str, str]:
    return (
        str(order.get('paid_confirmed_at') or order.get('created_at') or ''),
        str(order.get('order_id') or ''),
    )


def active_qqma_recharge_order(*, exclude_order_id: str = '') -> dict[str, Any] | None:
    exclude = str(exclude_order_id or '').strip()
    data = load_orders()
    rows = [
        dict(order)
        for order in (data.get('orders') or {}).values()
        if isinstance(order, dict)
        and _is_recharge_order(order)
        and str(order.get('status') or '') == QQMA_RECHARGE_ACTIVE_STATUS
        and str(order.get('order_id') or '') != exclude
    ]
    rows.sort(key=_recharge_order_sort_key)
    return rows[0] if rows else None


def queued_qqma_recharge_orders(*, exclude_order_id: str = '') -> list[dict[str, Any]]:
    exclude = str(exclude_order_id or '').strip()
    data = load_orders()
    rows = [
        dict(order)
        for order in (data.get('orders') or {}).values()
        if isinstance(order, dict)
        and _is_recharge_order(order)
        and str(order.get('status') or '') == QQMA_RECHARGE_QUEUE_STATUS
        and str(order.get('order_id') or '') != exclude
    ]
    rows.sort(key=_recharge_order_sort_key)
    return rows


def claim_qqma_recharge_order(order_id: str, operator_user_id: str, note: str = '') -> dict[str, Any]:
    oid = str(order_id or '').strip()
    if not oid:
        raise ArsenalOrderError('order not found')
    event_payload: dict[str, Any] | None = None
    with ArsenalLock():
        data = _read_json(ORDERS_PATH, _empty_orders())
        orders = data.setdefault('orders', {})
        order = orders.get(oid)
        if not isinstance(order, dict):
            raise ArsenalOrderError('order not found')
        if not _is_recharge_order(order):
            raise ArsenalOrderError('merit recharge orders do not dispatch to QQMA recharge')
        active_rows = [
            dict(row)
            for row in orders.values()
            if isinstance(row, dict)
            and _is_recharge_order(row)
            and str(row.get('status') or '') == QQMA_RECHARGE_ACTIVE_STATUS
            and str(row.get('order_id') or '') != oid
        ]
        active_rows.sort(key=_recharge_order_sort_key)
        if active_rows:
            return {
                'claimed': False,
                'reason': 'active_qqma_recharge_session_exists',
                'active_order': active_rows[0],
                'order': dict(order),
            }
        status = str(order.get('status') or '')
        if status not in {QQMA_RECHARGE_QUEUE_STATUS, QQMA_RECHARGE_ACTIVE_STATUS}:
            raise ArsenalOrderError(f'order status cannot dispatch to QQMA: {order.get("status")}')
        if status == QQMA_RECHARGE_QUEUE_STATUS:
            order['status'] = QQMA_RECHARGE_ACTIVE_STATUS
            order['processing_started_at'] = beijing_iso()
            if note:
                order['master_note'] = (str(order.get('master_note') or '') + '\n' + str(note).strip()).strip()
            orders[oid] = dict(order)
            _write_json(ORDERS_PATH, data)
            event_payload = {
                'order_id': oid,
                'operator_user_id': str(operator_user_id or ''),
                'note': preview_text(note, 120),
            }
    if event_payload:
        _append_audit('qqma_recharge_order_claimed', event_payload)
    claimed = get_order(oid) or {}
    return {'claimed': True, 'reason': '', 'order': claimed}


def recharge_queue_estimate(order: dict[str, Any] | str | None = None) -> dict[str, Any]:
    data = load_orders()
    rows = [dict(o) for o in (data.get('orders') or {}).values() if isinstance(o, dict) and _is_recharge_order(o)]
    if isinstance(order, str):
        current = (data.get('orders') or {}).get(str(order or '').strip())
        current_order = dict(current) if isinstance(current, dict) else {}
    else:
        current_order = dict(order or {})
    current_id = str(current_order.get('order_id') or '').strip()
    current_created = _parse_order_time(current_order.get('created_at'))

    ahead_order_count = 0
    for row in rows:
        if str(row.get('order_id') or '') == current_id:
            continue
        if str(row.get('status') or '') not in QQMA_RECHARGE_WAITING_STATUSES:
            continue
        row_created = _parse_order_time(row.get('created_at'))
        if current_created and row_created and row_created > current_created:
            continue
        ahead_order_count += 1

    estimated_order_count = ahead_order_count + 1
    return {
        'queue_user_count': ahead_order_count,
        'queue_order_count': ahead_order_count,
        'minutes_per_order': RECHARGE_MINUTES_PER_ORDER,
        'estimated_order_count': estimated_order_count,
        'estimated_minutes': estimated_order_count * RECHARGE_MINUTES_PER_ORDER,
    }


def set_session(
    user_id: str,
    session: dict[str, Any] | None,
    *,
    first_private_menu_only: bool = False,
) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    with ArsenalLock():
        data = _read_json(SESSIONS_PATH, _empty_sessions())
        sessions = data.setdefault('sessions', {})
        introductions = data.setdefault('private_menu_introductions', {})
        previous = sessions.get(uid) or {}
        # Preserve evidence from legacy auto-entered chats before replacement
        # or deletion. Introductions outlive the transient menu session.
        if previous.get('step') == 'qqma_chat' and previous.get('auto_entered') is True:
            introductions.setdefault(uid, previous.get('updated_at') or beijing_iso())
        if first_private_menu_only and uid in introductions:
            _write_json(SESSIONS_PATH, data)
            return False
        if session:
            sessions[uid] = _prepare_session_for_write(session)
            if session.get('step') == 'qqma_chat' and session.get('auto_entered') is True:
                introductions.setdefault(uid, sessions[uid]['updated_at'])
        else:
            sessions.pop(uid, None)
        _write_json(SESSIONS_PATH, data)
        return True


def get_session(user_id: str) -> dict[str, Any] | None:
    uid = str(user_id or '').strip()
    data = load_sessions()
    row = (data.get('sessions') or {}).get(uid)
    return dict(row) if isinstance(row, dict) else None


def _parse_session_time(value: Any) -> datetime | None:
    text = str(value or '').strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def session_is_expired(session: dict[str, Any] | None, *, now: datetime | None = None) -> bool:
    if not isinstance(session, dict):
        return False
    step = str(session.get('step') or '').strip()
    if step not in MENU_SESSION_EXPIRING_STEPS:
        return False
    expires_at = _parse_session_time(session.get('expires_at'))
    if not expires_at:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return expires_at <= current.astimezone(timezone.utc)


def _prepare_session_for_write(session: dict[str, Any]) -> dict[str, Any]:
    payload = dict(session)
    step = str(payload.get('step') or '').strip()
    now = datetime.now(timezone.utc)
    payload['updated_at'] = beijing_iso()
    if step in MENU_SESSION_EXPIRING_STEPS:
        payload['expires_at'] = (now + timedelta(hours=MENU_SESSION_TTL_HOURS)).isoformat(timespec='seconds')
    else:
        payload.pop('expires_at', None)
    return payload


def create_order(
    user_id: str,
    user_display: str,
    sku: str,
    merit_used: int,
    *,
    pricing_strategy: str = MERIT_DISCOUNT_STRATEGY,
) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    product = arsenal_catalog.get_product(sku)
    if not uid:
        raise ArsenalOrderError('missing user_id')
    if not product or not arsenal_catalog.product_is_available(product):
        raise ArsenalOrderError('product unavailable')
    wallet = get_wallet(uid)
    strategy = str(pricing_strategy or MERIT_DISCOUNT_STRATEGY).strip()
    if strategy == FIRST_ORDER_DISCOUNT_STRATEGY:
        raise ArsenalOrderError('first order discount campaign cancelled')
    elif strategy == MERIT_DISCOUNT_STRATEGY:
        pricing = calculate_discount(float(product.get('base_price_cny') or 0), int(wallet.get('available') or 0), int(merit_used or 0))
        priced_merit = int(pricing['merit_used'])
    else:
        raise ArsenalOrderError('unsupported pricing strategy')
    qr = arsenal_catalog.payment_qr()
    now = beijing_iso()
    order = {
        'order_id': new_order_id(),
        'user_id': uid,
        'user_display': str(user_display or uid)[:80],
        'chat_type': 'private',
        'sku': str(product.get('sku') or ''),
        'item_name': str(product.get('name') or ''),
        'price_cny': round(float(product.get('base_price_cny') or 0), 2),
        'merit_available_snapshot': int(wallet.get('available') or 0),
        'pricing_strategy': strategy,
        'first_order_discount': strategy == FIRST_ORDER_DISCOUNT_STRATEGY,
        'merit_used': priced_merit,
        'discount_cny': float(pricing['discount_cny']),
        'payable_cny': float(pricing['payable_cny']),
        'payment_method': str(qr.get('payment_method') or 'qr_alipay'),
        'payment_qr_id': str(qr.get('payment_qr_id') or 'master_alipay_v1'),
        'status': 'pending_pay',
        'wotb_account': {'server': DEFAULT_RECHARGE_SERVER, 'login_account': '', 'account_passwords': {}},
        'created_at': now,
        'updated_at': now,
        'paid_declared_at': None,
        'paid_confirmed_at': None,
        'completed_at': None,
        'cancelled_at': None,
        'credentials_cleared_at': None,
        'master_note': '',
        'merit_deducted': False,
        'merit_refunded': False,
    }
    with ArsenalLock():
        data = _read_json(ORDERS_PATH, _empty_orders())
        if strategy == FIRST_ORDER_DISCOUNT_STRATEGY and _user_has_completed_product_order_in_first_order_campaign_unlocked(data, uid):
            raise ArsenalOrderError('first order discount already used')
        limit = _product_purchase_limit(product)
        if USER_SCOPED_PURCHASE_LIMITS_ENABLED and limit is not None and _user_product_order_count_unlocked(data, uid, str(product.get('sku') or '')) >= limit:
            raise ArsenalOrderError('product purchase limit reached')
        if uid != arsenal_steam_balance.MASTER_USER_ID:
            account = arsenal_steam_balance.load_account()
            try:
                balance_usd = Decimal(str(account.get('balance_usd') or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                order_usd = Decimal(str(arsenal_steam_balance.order_usd_amount(order))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            except (InvalidOperation, TypeError, ValueError):
                raise ArsenalOrderError('steam balance insufficient')
            if order_usd > balance_usd:
                raise ArsenalOrderError('steam balance insufficient')
        saved = _save_order_unlocked(order)
    _append_audit('order_created', {'order_id': saved['order_id'], 'user_id': uid, 'sku': saved['sku'], 'payable_cny': saved['payable_cny'], 'merit_used': saved['merit_used']})
    return saved


def create_merit_recharge_order(user_id: str, user_display: str, amount_cny: int) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    price = int(amount_cny or 0)
    if not uid:
        raise ArsenalOrderError('missing user_id')
    if price <= 0:
        raise ArsenalOrderError('recharge amount must be positive')
    merit_credit = price * MERIT_RECHARGE_PER_CNY
    qr = arsenal_catalog.payment_qr()
    now = beijing_iso()
    order = {
        'order_id': new_order_id(),
        'order_type': 'merit_recharge',
        'user_id': uid,
        'user_display': str(user_display or uid)[:80],
        'chat_type': 'private',
        'sku': f'merit_recharge_{price}_cny',
        'item_name': f'功勋充值 {price}元',
        'price_cny': price,
        'merit_available_snapshot': int(get_wallet(uid).get('available') or 0),
        'merit_used': 0,
        'discount_cny': 0.0,
        'payable_cny': float(price),
        'merit_credit': merit_credit,
        'merit_credit_granted': False,
        'payment_method': str(qr.get('payment_method') or 'qr_alipay'),
        'payment_qr_id': str(qr.get('payment_qr_id') or 'master_alipay_v1'),
        'status': 'pending_pay',
        'wotb_account': {},
        'created_at': now,
        'updated_at': now,
        'paid_declared_at': None,
        'paid_confirmed_at': None,
        'completed_at': None,
        'cancelled_at': None,
        'credentials_cleared_at': None,
        'master_note': '',
        'merit_deducted': False,
        'merit_refunded': False,
    }
    with ArsenalLock():
        saved = _save_order_unlocked(order)
    _append_audit('merit_recharge_order_created', {'order_id': saved['order_id'], 'user_id': uid, 'payable_cny': saved['payable_cny'], 'merit_credit': merit_credit})
    return saved


def update_order(order: dict[str, Any], event_type: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    order = dict(order)
    order['updated_at'] = beijing_iso()
    with ArsenalLock():
        existing = (_read_json(ORDERS_PATH, _empty_orders()).get('orders') or {}).get(str(order.get('order_id') or ''))
        if (isinstance(existing, dict) and existing.get('status') == 'completed'
                and order.get('status') != 'completed'):
            raise ArsenalOrderError('completed order cannot be reopened')
        saved = _save_order_unlocked(order)
    audit_payload = {'order_id': str(saved.get('order_id') or ''), 'status': str(saved.get('status') or '')}
    if payload:
        audit_payload.update(payload)
    _append_audit(event_type, audit_payload)
    return saved


def declare_paid(order_id: str, user_id: str) -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    if str(order.get('user_id') or '') != str(user_id or ''):
        raise ArsenalOrderError('cannot update other user order')
    if str(order.get('status') or '') not in {'pending_pay', 'paid_declared'}:
        raise ArsenalOrderError(f'order status cannot declare paid: {order.get("status")}')
    if str(order.get('order_type') or '') == 'merit_recharge':
        order['status'] = 'paid_declared'
    else:
        acct = dict(order.get('wotb_account') or {})
        acct['server'] = str(acct.get('server') or DEFAULT_RECHARGE_SERVER).strip().lower() or DEFAULT_RECHARGE_SERVER
        order['wotb_account'] = acct
        order['status'] = 'collecting_login_account'
    order['paid_declared_at'] = beijing_iso()
    return update_order(order, 'paid_declared')


def set_account_field(order_id: str, user_id: str, field: str, value: str) -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    if str(order.get('user_id') or '') != str(user_id or ''):
        raise ArsenalOrderError('cannot update other user order')
    acct = dict(order.get('wotb_account') or {})
    text = str(value or '').strip()
    if field == 'server':
        server = text.lower()
        if server not in {'asia', 'eu', 'na'}:
            raise ArsenalOrderError('invalid server')
        acct['server'] = server
        order['status'] = 'collecting_login_account'
    elif field == 'nickname':
        if not text:
            raise ArsenalOrderError('missing nickname')
        acct['nickname'] = text[:80]
        order['status'] = 'collecting_login_account'
    elif field == 'login_account':
        if not text:
            raise ArsenalOrderError('missing login account')
        acct['login_account'] = text[:160]
        order['status'] = 'collecting_password'
    elif field == 'password':
        if not text:
            raise ArsenalOrderError('missing password')
        acct['account_passwords'] = {
            'login_account': str(acct.get('login_account') or ''),
            'password_ciphertext': encrypt_secret(text),
            'password_hint': password_hint(text),
            'received_at': beijing_iso(),
            'cleared_at': None,
        }
        order['status'] = 'credentials_submitted'
    else:
        raise ArsenalOrderError('unknown account field')
    order['wotb_account'] = acct
    return update_order(order, 'account_field_updated', {'field': field})


def set_login_credentials(order_id: str, user_id: str, login_account: str, password: str) -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    if str(order.get('user_id') or '') != str(user_id or ''):
        raise ArsenalOrderError('cannot update other user order')
    account_text = str(login_account or '').strip()
    password_text = str(password or '').strip()
    if not account_text:
        raise ArsenalOrderError('missing login account')
    if not password_text:
        raise ArsenalOrderError('missing password')
    acct = dict(order.get('wotb_account') or {})
    acct['server'] = str(acct.get('server') or DEFAULT_RECHARGE_SERVER).strip().lower() or DEFAULT_RECHARGE_SERVER
    acct['login_account'] = account_text[:160]
    acct['account_passwords'] = {
        'login_account': acct['login_account'],
        'password_ciphertext': encrypt_secret(password_text),
        'password_hint': password_hint(password_text),
        'received_at': beijing_iso(),
        'cleared_at': None,
    }
    order['wotb_account'] = acct
    order['status'] = 'credentials_submitted'
    return update_order(order, 'account_credentials_submitted', {'fields': ['login_account', 'password']})


def decrypted_password(order: dict[str, Any]) -> str:
    acct = order.get('wotb_account') if isinstance(order.get('wotb_account'), dict) else {}
    pw = acct.get('account_passwords') if isinstance(acct.get('account_passwords'), dict) else {}
    token = str(pw.get('password_ciphertext') or '').strip()
    if not token:
        return ''
    return decrypt_secret(token)


def confirm_payment(order_id: str, operator_user_id: str, note: str = '') -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    if str(order.get('status') or '') not in {'credentials_submitted', 'paid_declared', 'pending_pay', 'collecting_server', 'collecting_login_account', 'collecting_password'}:
        raise ArsenalOrderError(f'order status cannot confirm payment: {order.get("status")}')
    if int(order.get('merit_used') or 0) > 0 and not bool(order.get('merit_deducted')):
        try:
            deduct_merit(str(order.get('user_id') or ''), int(order.get('merit_used') or 0), f"铁血军火库抵扣：{order.get('item_name')} {order.get('order_id')}", operator_user_id, tx_type='arsenal_discount')
        except MeritError as exc:
            raise ArsenalOrderError(f'merit deduct failed: {exc}')
        order['merit_deducted'] = True
    order['status'] = 'paid_confirmed'
    order['paid_confirmed_at'] = beijing_iso()
    if note:
        order['master_note'] = (str(order.get('master_note') or '') + '\n' + str(note).strip()).strip()
    return update_order(order, 'payment_confirmed', {'operator_user_id': str(operator_user_id or ''), 'note': preview_text(note, 120)})


def _iso_utc_after(hours: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def _fmt_usd(value: Any) -> str:
    try:
        amount = float(value or 0)
    except (TypeError, ValueError):
        amount = 0.0
    if amount <= 0:
        raise ArsenalOrderError('product missing usd_price for QQMA dispatch')
    return f'{amount:.2f}'


def _ingame_shop_category_hint(product: dict[str, Any]) -> str:
    explicit = str(product.get('ingame_shop_category_hint') or '').strip()
    if explicit in INGAME_SHOP_RAIL_CATEGORIES:
        return explicit
    category = str(product.get('category') or '').strip()
    if category in INGAME_SHOP_RAIL_CATEGORIES:
        return category
    return ''


def _recorded_ingame_category(product: dict[str, Any]) -> str:
    explicit = _ingame_shop_category_hint(product)
    if explicit:
        return explicit
    return str(product.get('category') or '').strip()


def _shop_category_candidates(product: dict[str, Any], ingame_shop_category_hint: str, product_category: str) -> list[str]:
    candidates: list[str] = []
    raw_candidates = product.get('shop_category_candidates')
    if isinstance(raw_candidates, list):
        for raw in raw_candidates:
            value = str(raw or '').strip()
            if value in INGAME_SHOP_RAIL_CATEGORIES and value not in candidates:
                candidates.append(value)
    for raw in (ingame_shop_category_hint, product_category):
        value = str(raw or '').strip()
        if value in INGAME_SHOP_RAIL_CATEGORIES and value not in candidates:
            candidates.append(value)
    return candidates


def qqma_recharge_product_dispatch_blocker(order: dict[str, Any]) -> str:
    if str(order.get('order_type') or '') == 'merit_recharge':
        return 'merit recharge orders do not dispatch to QQMA recharge'
    product = arsenal_catalog.get_product(str(order.get('sku') or '')) or {}
    if not product or not arsenal_catalog.product_is_available(product):
        return 'product unavailable'
    try:
        _fmt_usd(product.get('usd_price'))
    except ArsenalOrderError as exc:
        return str(exc)
    return ''


def build_qqma_recharge_dispatch(
    order: dict[str, Any],
    operator_user_id: str,
    *,
    skip_final_authorization_click: bool = False,
    flow_mode: str = 'autonomous_full_recharge_flow',
) -> dict[str, Any]:
    if str(order.get('order_type') or '') == 'merit_recharge':
        raise ArsenalOrderError('merit recharge orders do not dispatch to QQMA recharge')
    if str(order.get('status') or '') not in {QQMA_RECHARGE_QUEUE_STATUS, QQMA_RECHARGE_ACTIVE_STATUS}:
        raise ArsenalOrderError(f'order status cannot dispatch to QQMA: {order.get("status")}')
    acct = order.get('wotb_account') if isinstance(order.get('wotb_account'), dict) else {}
    passwords = acct.get('account_passwords') if isinstance(acct.get('account_passwords'), dict) else {}
    if not str(acct.get('server') or '').strip():
        raise ArsenalOrderError('missing WOTB server for QQMA dispatch')
    if not str(acct.get('login_account') or passwords.get('login_account') or '').strip():
        raise ArsenalOrderError('missing login account for QQMA dispatch')
    if not str(passwords.get('password_ciphertext') or '').strip():
        raise ArsenalOrderError('missing encrypted password for QQMA dispatch')

    source_order_id = str(order.get('order_id') or '').strip()
    product = arsenal_catalog.get_product(str(order.get('sku') or '')) or {}
    if not product or not arsenal_catalog.product_is_available(product):
        raise ArsenalOrderError('product unavailable')
    usd_price = _fmt_usd(product.get('usd_price'))
    ingame_shop_category_hint = _ingame_shop_category_hint(product)
    product_category = _recorded_ingame_category(product)
    shop_category_candidates = _shop_category_candidates(product, ingame_shop_category_hint, product_category)
    product_family = arsenal_catalog.product_family_info(product)
    store_entry_hint = 'gold_balance_plus' if product_category == 'gold' else 'top_right_shop_cart'
    if ingame_shop_category_hint == 'push':
        store_entry_hint = 'garage_right_promo_panel'
    task_id = f'qqma-recharge-{source_order_id}'
    from plugins.arsenal import qqma_recharge_runner

    final_purchase_execution = {
        'authorized': True,
        'mode': 'live',
        'authorized_by': 'qqma_verified_final_authorize',
    }
    if skip_final_authorization_click:
        final_purchase_execution['skip_click_execution'] = True

    return {
        'schema_version': 'steam_wotb_qqma_task_v1',
        'task_id': task_id,
        'source_order_id': source_order_id,
        'user_id': str(order.get('user_id') or ''),
        'account_label': f"{str(acct.get('server') or '').upper()} / {str(acct.get('login_account') or passwords.get('login_account') or '').strip()}",
        'username_secret_ref': f'arsenal_order:{source_order_id}:login_account',
        'password_secret_ref': f'arsenal_order:{source_order_id}:password_ciphertext',
        'target_product_name': str(order.get('item_name') or ''),
        'product_category': product_category,
        'ingame_shop_category_hint': ingame_shop_category_hint,
        'shop_category_candidates': shop_category_candidates,
        'product_family': product_family,
        'store_entry_hint': store_entry_hint,
        'expected_usd_price': usd_price,
        'max_usd_price': usd_price,
        'region': str(acct.get('server') or '').lower(),
        'operator_user_id': str(operator_user_id or ''),
        'payment_confirmation': {
            'confirmed': True,
            'confirmed_order_id': source_order_id,
            'confirmed_at': str(order.get('paid_confirmed_at') or ''),
            'required_master_reply': f'确认收款 {source_order_id}',
            'operator_user_id': str(operator_user_id or ''),
        },
        'order_authorization': {
            'authorized': True,
            'expires_at': _iso_utc_after(2),
            'whitelist_product_id': str(order.get('sku') or ''),
        },
        'final_purchase_execution': final_purchase_execution,
        'credential_resolution': {
            'owner': 'AlyxInteractionRuntime arsenal_orders',
            'order_id': source_order_id,
            'password_ciphertext_present': True,
        },
        'recharge_controller': {
            'owner': 'QQMA recharge skill',
            'runner_role': 'tool_host',
            'default_flow_line': '完整自主代充流程',
            'parallel_flow_lines': ['完整自主代充流程', 'QQMA介入代充流程'],
            'flow': 'AIR confirms order and creates one dispatch contract that can launch either the default autonomous full recharge flow or the parallel QQMA intervention recharge flow.',
        },
        'recharge_flow_mode': str(flow_mode or 'autonomous_full_recharge_flow'),
        'qqma_runner_control': qqma_recharge_runner.build_runner_control_contract(task_id, source_order_id),
    }


def _dispatch_skip_click_enabled(dispatch: dict[str, Any]) -> bool:
    final_execution = dispatch.get('final_purchase_execution') if isinstance(dispatch.get('final_purchase_execution'), dict) else {}
    return bool(final_execution.get('skip_click_execution') or dispatch.get('skip_click_execution'))


def _is_validation_recharge_order(order: dict[str, Any]) -> bool:
    order_id = str(order.get('order_id') or '').strip().upper()
    if order_id.startswith('ARMVAL'):
        return True
    credential_resolution = order.get('credential_resolution') if isinstance(order.get('credential_resolution'), dict) else {}
    if str(credential_resolution.get('owner') or '').strip() == 'validation_runtime_encrypted':
        return True
    wotb_account = order.get('wotb_account') if isinstance(order.get('wotb_account'), dict) else {}
    if str(wotb_account.get('credential_owner') or '').strip() == 'validation_runtime_encrypted':
        return True
    return False


def create_qqma_recharge_dispatch(
    order_id: str,
    operator_user_id: str,
    *,
    skip_final_authorization_click: bool = False,
    flow_mode: str = 'autonomous_full_recharge_flow',
) -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    effective_skip_final_authorization_click = _is_validation_recharge_order(order)
    existing = _existing_qqma_recharge_dispatch(str(order_id or ''))
    if (
        existing
        and isinstance(existing.get('shop_category_candidates'), list)
        and _dispatch_skip_click_enabled(existing) == bool(effective_skip_final_authorization_click)
        and str(existing.get('recharge_flow_mode') or 'autonomous_full_recharge_flow') == str(flow_mode or 'autonomous_full_recharge_flow')
    ):
        return existing
    dispatch = build_qqma_recharge_dispatch(
        order,
        operator_user_id,
        skip_final_authorization_click=effective_skip_final_authorization_click,
        flow_mode=flow_mode,
    )
    envelope = {
        'event_type': 'qqma_recharge_dispatch_ready',
        'order_id': str(order_id or ''),
        'operator_user_id': str(operator_user_id or ''),
        'dispatch_json': dispatch,
        'created_at': beijing_iso(),
    }
    _append_jsonl(QQMA_DISPATCHES_PATH, envelope)
    _append_audit('qqma_recharge_dispatch_ready', {'order_id': str(order_id or ''), 'operator_user_id': str(operator_user_id or ''), 'task_id': dispatch.get('task_id')})
    return dispatch


def start_processing(order_id: str, operator_user_id: str, note: str = '') -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    if str(order.get('status') or '') not in {'paid_confirmed', 'credentials_submitted'}:
        raise ArsenalOrderError(f'order status cannot start processing: {order.get("status")}')
    order['status'] = 'processing'
    if note:
        order['master_note'] = (str(order.get('master_note') or '') + '\n' + str(note).strip()).strip()
    return update_order(order, 'processing_started', {'operator_user_id': str(operator_user_id or '')})


def clear_credentials(order_id: str, operator_user_id: str | None = None) -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    acct = dict(order.get('wotb_account') or {})
    pw = dict(acct.get('account_passwords') or {})
    if pw:
        pw['login_account'] = ''
        pw['password_ciphertext'] = ''
        pw['cleared_at'] = beijing_iso()
        acct['account_passwords'] = pw
    acct['login_account'] = ''
    order['wotb_account'] = acct
    order['credentials_cleared_at'] = beijing_iso()
    return update_order(order, 'credentials_cleared', {'operator_user_id': str(operator_user_id or '')})


def return_order_to_credential_collection(
    order_id: str,
    operator_user_id: str | None = None,
    *,
    note: str = '',
) -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    acct = dict(order.get('wotb_account') or {})
    pw = dict(acct.get('account_passwords') or {})
    if pw:
        pw['login_account'] = ''
        pw['password_ciphertext'] = ''
        pw['cleared_at'] = beijing_iso()
        acct['account_passwords'] = pw
    acct['login_account'] = ''
    order['wotb_account'] = acct
    order['status'] = 'collecting_login_account'
    order['processing_started_at'] = None
    order['credentials_cleared_at'] = beijing_iso()
    if note:
        order['master_note'] = (str(order.get('master_note') or '') + '\n' + str(note).strip()).strip()
    return update_order(
        order,
        'qqma_recharge_returned_to_credential_collection',
        {'operator_user_id': str(operator_user_id or ''), 'note': preview_text(note, 120)},
    )


def mark_recharge_for_manual_review(order_id: str, reason: str) -> None:
    with ArsenalLock():
        data = _read_json(ORDERS_PATH, _empty_orders())
        order = (data.get('orders') or {}).get(order_id)
        if not isinstance(order, dict) or not _is_recharge_order(order) or order.get('status') != QQMA_RECHARGE_ACTIVE_STATUS:
            return
        order.update(status='recharge_manual_review', updated_at=beijing_iso())
        _write_json(ORDERS_PATH, data)
    _append_audit('qqma_recharge_manual_review', {'order_id': order_id, 'reason': reason})


def complete_order(order_id: str, operator_user_id: str, note: str = '') -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    status = str(order.get('status') or '')
    if status == 'completed':
        return (order if order.get('order_type') == 'merit_recharge' or order.get('credentials_cleared_at')
                else clear_credentials(order_id, operator_user_id))
    returned_after_payment = (status == 'collecting_login_account' and _is_recharge_order(order)
                              and order.get('paid_confirmed_at') and order.get('credentials_cleared_at'))
    if status not in {'paid_declared', 'paid_confirmed', 'processing', 'credentials_submitted', 'recharge_manual_review'} and not returned_after_payment:
        raise ArsenalOrderError(f'order status cannot complete: {status}')
    if str(order.get('order_type') or '') == 'merit_recharge':
        if str(order.get('status') or '') == 'paid_declared':
            order = confirm_payment(order_id, operator_user_id)
        if not bool(order.get('merit_credit_granted')):
            merit_credit = int(order.get('merit_credit') or 0)
            try:
                grant_merit(str(order.get('user_id') or ''), merit_credit, f"铁血军火库功勋充值：{order.get('order_id')}", operator_user_id, tx_type='arsenal_merit_recharge')
            except MeritError as exc:
                raise ArsenalOrderError(f'merit grant failed: {exc}')
            order['merit_credit_granted'] = True
        order['status'] = 'completed'
        order['completed_at'] = beijing_iso()
        if note:
            order['master_note'] = (str(order.get('master_note') or '') + '\n' + str(note).strip()).strip()
        return update_order(order, 'merit_recharge_completed', {'operator_user_id': str(operator_user_id or ''), 'merit_credit': int(order.get('merit_credit') or 0), 'note': preview_text(note, 120)})
    if int(order.get('merit_used') or 0) > 0 and not bool(order.get('merit_deducted')):
        order = confirm_payment(order_id, operator_user_id)
    order['status'] = 'completed'
    order['completed_at'] = beijing_iso()
    if note:
        order['master_note'] = (str(order.get('master_note') or '') + '\n' + str(note).strip()).strip()
    saved = update_order(order, 'order_completed', {'operator_user_id': str(operator_user_id or ''), 'note': preview_text(note, 120)})
    try:
        from plugins.arsenal import arsenal_steam_balance

        balance_result = arsenal_steam_balance.record_completed_order_debit(saved, operator_user_id)
    except Exception as exc:
        balance_result = {'deducted': False, 'reason': f'{exc.__class__.__name__}: {exc}'}
    if isinstance(balance_result, dict):
        saved['steam_balance'] = balance_result
        if balance_result.get('deducted'):
            saved['steam_balance_debited_usd'] = float(balance_result.get('amount_usd') or 0)
            saved['steam_balance_after_usd'] = float(balance_result.get('balance_after_usd') or 0)
            saved = update_order(saved, 'steam_balance_debited', {'operator_user_id': str(operator_user_id or ''), 'amount_usd': saved['steam_balance_debited_usd'], 'balance_after_usd': saved['steam_balance_after_usd']})
    return clear_credentials(str(saved.get('order_id') or ''), operator_user_id)


def cancel_order(order_id: str, operator_user_id: str, note: str = '') -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    if str(order.get('status') or '') == 'completed':
        raise ArsenalOrderError('completed order cannot cancel')
    refunded_merit = 0
    if int(order.get('merit_used') or 0) > 0 and bool(order.get('merit_deducted')) and not bool(order.get('merit_refunded')):
        refunded_merit = int(order.get('merit_used') or 0)
        try:
            fund_refund_user(
                str(order.get('user_id') or ''),
                refunded_merit,
                f"铁血军火库取消订单退款：{order.get('item_name')} {order.get('order_id')}",
                operator_user_id,
                tx_type='arsenal_discount_refund',
                order_id=str(order.get('order_id') or ''),
            )
        except EconomyError as exc:
            raise ArsenalOrderError(f'merit refund failed: {exc}')
        order['merit_refunded'] = True
        order['merit_refunded_at'] = beijing_iso()
    order['status'] = 'cancelled'
    order['cancelled_at'] = beijing_iso()
    if note:
        order['master_note'] = (str(order.get('master_note') or '') + '\n' + str(note).strip()).strip()
    saved = update_order(order, 'order_cancelled', {'operator_user_id': str(operator_user_id or ''), 'note': preview_text(note, 120), 'merit_refunded': refunded_merit})
    return clear_credentials(str(saved.get('order_id') or ''), operator_user_id)


def reject_payment(order_id: str, operator_user_id: str, note: str = '') -> dict[str, Any]:
    order = get_order(order_id)
    if not order:
        raise ArsenalOrderError('order not found')
    order['status'] = 'pending_pay'
    if note:
        order['master_note'] = (str(order.get('master_note') or '') + '\n驳回付款：' + str(note).strip()).strip()
    return update_order(order, 'payment_rejected', {'operator_user_id': str(operator_user_id or ''), 'note': preview_text(note, 120)})
