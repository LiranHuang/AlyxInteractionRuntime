from __future__ import annotations

import fcntl
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from plugins.economy.state.merit_ledger import STATE_DIR, append_audit, append_ledger, new_tx_id
from alyx_interaction_runtime.app.time_service import beijing_iso

ASSETS_PATH = STATE_DIR / 'assets.json'
LOCK_PATH = STATE_DIR / 'assets.lock'
LEGACY_WALLETS_PATH = STATE_DIR / 'wallets.json'
LEGACY_WAREHOUSE_PATH = STATE_DIR / 'user_warehouse.json'
LEGACY_ORDERS_PATH = STATE_DIR / 'orders.json'

logger = logging.getLogger(__name__)


class AssetError(ValueError):
    pass


class AssetLock:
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
    return {'version': 1, 'users': {}, 'orders': {}, 'transactions': [], 'migrations': {}}


def _read_json(path: Path, *, missing_ok: bool = False) -> dict[str, Any]:
    if not path.exists():
        if missing_ok:
            return {}
        raise AssetError(f'asset file missing: {path}')
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        logger.error('asset_json_read_failed path=%s error=%s', path, exc)
        raise AssetError(f'asset file unreadable: {path}') from exc
    if not isinstance(data, dict):
        logger.error('asset_json_invalid_root path=%s type=%s', path, type(data).__name__)
        raise AssetError(f'asset file root must be an object: {path}')
    return data


def _validate_assets_document(data: dict[str, Any], *, require_complete: bool = False) -> None:
    expected = {
        'users': dict,
        'orders': dict,
        'transactions': list,
        'migrations': dict,
    }
    for key, expected_type in expected.items():
        if require_complete and key not in data:
            raise AssetError(f'missing required assets field: {key}')
        if key in data and not isinstance(data[key], expected_type):
            raise AssetError(f'invalid assets field {key}: expected {expected_type.__name__}')
    if 'version' in data and not isinstance(data['version'], int):
        raise AssetError('invalid assets field version: expected int')
    for uid, row in (data.get('users') or {}).items():
        if not isinstance(row, dict):
            raise AssetError(f'invalid assets user row: {uid}')
        wallet = row.get('wallet')
        if not isinstance(wallet, dict):
            raise AssetError(f'invalid assets wallet: {uid}')
        for key in ('available', 'frozen', 'lifetime_earned', 'lifetime_spent'):
            try:
                int(wallet.get(key, 0) or 0)
            except (TypeError, ValueError) as exc:
                raise AssetError(f'invalid assets wallet field {uid}.{key}') from exc
        items = row.get('items')
        if not isinstance(items, dict):
            raise AssetError(f'invalid assets items: {uid}')
        for item_id, rec in items.items():
            if not isinstance(rec, dict):
                raise AssetError(f'invalid asset item row {uid}.{item_id}')
            try:
                int(rec.get('count', 0) or 0)
            except (TypeError, ValueError) as exc:
                raise AssetError(f'invalid asset item count {uid}.{item_id}') from exc
    for order_id, order in (data.get('orders') or {}).items():
        if not isinstance(order, dict):
            raise AssetError(f'invalid asset order row: {order_id}')
    for index, tx in enumerate(data.get('transactions') or []):
        if not isinstance(tx, dict):
            raise AssetError(f'invalid asset transaction row: {index}')


def _normalize_wallet(uid: str, wallet: Any = None) -> dict[str, Any]:
    now = beijing_iso()
    w = dict(wallet) if isinstance(wallet, dict) else {}
    w['user_id'] = uid
    for key in ('available', 'frozen', 'lifetime_earned', 'lifetime_spent'):
        try:
            w[key] = max(0, int(w.get(key, 0) or 0))
        except Exception:
            w[key] = 0
    w.setdefault('created_at', now)
    w.setdefault('updated_at', now)
    return w


def _normalize_item(item_id: str, rec: Any, *, label_fn=None, category_fn=None) -> dict[str, Any]:
    now = beijing_iso()
    r = dict(rec) if isinstance(rec, dict) else {}
    try:
        count = max(0, int(r.get('count', 0) or 0))
    except Exception:
        count = 0
    r['count'] = count
    if label_fn:
        r['name'] = str(label_fn(item_id))
    else:
        r.setdefault('name', item_id)
    if category_fn:
        r['category'] = str(category_fn(item_id))
    else:
        r.setdefault('category', '其他')
    r.setdefault('updated_at', now)
    return r


def _normalize_user(data: dict[str, Any], user_id: str, *, label_fn=None, category_fn=None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if not uid:
        raise AssetError('missing user_id')
    users = data.setdefault('users', {})
    row = users.get(uid) if isinstance(users.get(uid), dict) else None
    if row is None:
        row = {'wallet': _normalize_wallet(uid), 'items': {}, 'created_at': beijing_iso(), 'updated_at': beijing_iso()}
        users[uid] = row
    row['wallet'] = _normalize_wallet(uid, row.get('wallet'))
    items = row.get('items') if isinstance(row.get('items'), dict) else {}
    normalized_items: dict[str, dict[str, Any]] = {}
    for iid, rec in list(items.items()):
        item_id = str(iid or '').strip()
        if not item_id:
            continue
        normalized = _normalize_item(item_id, rec, label_fn=label_fn, category_fn=category_fn)
        if int(normalized.get('count', 0) or 0) > 0:
            normalized_items[item_id] = normalized
    row['items'] = normalized_items
    row.setdefault('created_at', beijing_iso())
    row['updated_at'] = beijing_iso()
    return row


def _migrate_legacy_unlocked(data: dict[str, Any]) -> dict[str, Any]:
    migrations = data.setdefault('migrations', {})
    if not migrations.get('wallets_v1'):
        legacy = _read_json(LEGACY_WALLETS_PATH, missing_ok=True)
        for uid, wallet in (legacy.get('wallets') or {}).items() if isinstance(legacy.get('wallets'), dict) else []:
            row = _normalize_user(data, str(uid))
            row['wallet'] = _normalize_wallet(str(uid), wallet)
        migrations['wallets_v1'] = beijing_iso()
    if not migrations.get('warehouse_v1'):
        legacy = _read_json(LEGACY_WAREHOUSE_PATH, missing_ok=True)
        for uid, wh in (legacy.get('users') or {}).items() if isinstance(legacy.get('users'), dict) else []:
            row = _normalize_user(data, str(uid))
            items = wh.get('items') if isinstance(wh, dict) and isinstance(wh.get('items'), dict) else {}
            for iid, rec in items.items():
                item_id = str(iid or '').strip()
                if not item_id:
                    continue
                normalized = _normalize_item(item_id, rec)
                if int(normalized.get('count', 0) or 0) > 0:
                    row.setdefault('items', {})[item_id] = normalized
        migrations['warehouse_v1'] = beijing_iso()
    if not migrations.get('orders_v1'):
        legacy = _read_json(LEGACY_ORDERS_PATH, missing_ok=True)
        orders = legacy.get('orders') if isinstance(legacy.get('orders'), dict) else {}
        for oid, order in orders.items():
            if isinstance(order, dict):
                data.setdefault('orders', {})[str(oid)] = dict(order)
        migrations['orders_v1'] = beijing_iso()
    return data


def load_unlocked() -> dict[str, Any]:
    data = _read_json(ASSETS_PATH)
    _validate_assets_document(data, require_complete=True)
    data.setdefault('version', 1)
    data.setdefault('users', {})
    data.setdefault('orders', {})
    data.setdefault('transactions', [])
    data.setdefault('migrations', {})
    data = _migrate_legacy_unlocked(data)
    _validate_assets_document(data, require_complete=True)
    return data


def initialize_store_unlocked(*, migrate_legacy: bool = False) -> dict[str, Any]:
    if ASSETS_PATH.exists():
        return load_unlocked()
    data = _empty()
    if migrate_legacy:
        data = _migrate_legacy_unlocked(data)
    else:
        initialized_at = beijing_iso()
        data['migrations'] = {
            'wallets_v1': initialized_at,
            'warehouse_v1': initialized_at,
            'orders_v1': initialized_at,
        }
    _validate_assets_document(data, require_complete=True)
    save_unlocked(data)
    logger.info('asset_store_initialized path=%s migrate_legacy=%s', ASSETS_PATH, migrate_legacy)
    return data


def initialize_store(*, migrate_legacy: bool = False) -> dict[str, Any]:
    with AssetLock():
        return initialize_store_unlocked(migrate_legacy=migrate_legacy)


def _fsync_parent_directory(path: Path) -> None:
    """Persist a rename's directory entry where directory handles support fsync."""
    if os.name == 'nt':
        return
    dir_fd = os.open(str(path), os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def save_unlocked(data: dict[str, Any]) -> None:
    _validate_assets_document(data, require_complete=True)
    ASSETS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='assets.', suffix='.tmp', dir=str(ASSETS_PATH.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, ASSETS_PATH)
        _fsync_parent_directory(ASSETS_PATH.parent)
    finally:
        try:
            if os.path.exists(tmp): os.unlink(tmp)
        except Exception:
            pass


def _record_tx(data: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    tx = dict(row)
    tx.setdefault('tx_id', new_tx_id('tx'))
    tx.setdefault('created_at', beijing_iso())
    compact = dict(tx)
    data.setdefault('transactions', []).append(compact)
    if len(data['transactions']) > 1000:
        data['transactions'] = data['transactions'][-1000:]
    return tx


def _snapshot_user(data: dict[str, Any], user_id: str, *, label_fn=None, category_fn=None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if not uid:
        raise AssetError('missing user_id')
    existing = (data.get('users') or {}).get(uid)
    scratch = {'users': {uid: json.loads(json.dumps(existing, ensure_ascii=False))}} if isinstance(existing, dict) else {'users': {}}
    return _normalize_user(scratch, uid, label_fn=label_fn, category_fn=category_fn)


def get_wallet(user_id: str) -> dict[str, Any]:
    with AssetLock():
        data = load_unlocked()
        row = _snapshot_user(data, user_id)
        return json.loads(json.dumps(row['wallet'], ensure_ascii=False))


def list_wallets() -> list[dict[str, Any]]:
    with AssetLock():
        data = load_unlocked()
        rows = [_snapshot_user(data, uid)['wallet'] for uid in list(data.get('users', {}).keys())]
    return sorted((json.loads(json.dumps(w, ensure_ascii=False)) for w in rows), key=lambda w: int(w.get('available', 0)) + int(w.get('frozen', 0)), reverse=True)


def change_merit(user_id: str, *, available_delta: int = 0, frozen_delta: int = 0, lifetime_earned_delta: int = 0, lifetime_spent_delta: int = 0, reason: str, tx_type: str, operator_user_id: str | None = None, order_id: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    uid = str(user_id or '').strip()
    if not uid:
        raise AssetError('missing user_id')
    if not str(reason or '').strip():
        raise AssetError('reason required')
    with AssetLock():
        data = load_unlocked()
        row = _normalize_user(data, uid)
        before = dict(row['wallet'])
        after = dict(before)
        after['available'] = int(after['available']) + int(available_delta)
        after['frozen'] = int(after['frozen']) + int(frozen_delta)
        after['lifetime_earned'] = int(after['lifetime_earned']) + int(lifetime_earned_delta)
        after['lifetime_spent'] = int(after['lifetime_spent']) + int(lifetime_spent_delta)
        if after['available'] < 0:
            raise AssetError('insufficient available merit')
        if after['frozen'] < 0:
            raise AssetError('insufficient frozen merit')
        for key in ('lifetime_earned', 'lifetime_spent'):
            after[key] = max(0, int(after.get(key, 0) or 0))
        after['updated_at'] = beijing_iso()
        row['wallet'] = after
        row['updated_at'] = beijing_iso()
        tx = _record_tx(data, {
            'user_id': uid,
            'type': tx_type,
            'amount': abs(int(available_delta) or int(frozen_delta) or int(lifetime_spent_delta) or int(lifetime_earned_delta)),
            'balance_before': int(before.get('available', 0)),
            'balance_after': int(after.get('available', 0)),
            'frozen_before': int(before.get('frozen', 0)),
            'frozen_after': int(after.get('frozen', 0)),
            'reason': str(reason).strip(),
            'order_id': order_id,
            'operator_user_id': str(operator_user_id or '') or None,
        })
        save_unlocked(data)
    append_ledger(tx)
    append_audit(f'asset_merit_{tx_type}', {'user_id': uid, 'reason': reason, 'operator_user_id': operator_user_id, 'order_id': order_id, 'tx_id': tx.get('tx_id')})
    return after, tx


def get_items(user_id: str, *, label_fn=None, category_fn=None) -> dict[str, Any]:
    with AssetLock():
        data = load_unlocked()
        row = _snapshot_user(data, user_id, label_fn=label_fn, category_fn=category_fn)
        return json.loads(json.dumps({'items': row['items'], 'created_at': row.get('created_at'), 'updated_at': row.get('updated_at')}, ensure_ascii=False))


def apply_item_changes(user_id: str, *, adds: dict[str, int] | None = None, removes: dict[str, int] | None = None, source: str = '', reason: str = '', meta: dict[str, Any] | None = None, label_fn=None, category_fn=None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    add_rows = {str(k or '').strip(): int(v or 0) for k, v in (adds or {}).items() if str(k or '').strip() and int(v or 0) > 0}
    remove_rows = {str(k or '').strip(): int(v or 0) for k, v in (removes or {}).items() if str(k or '').strip() and int(v or 0) > 0}
    if not uid:
        raise AssetError('missing user_id')
    if not add_rows and not remove_rows:
        return get_items(uid, label_fn=label_fn, category_fn=category_fn)
    with AssetLock():
        data = load_unlocked()
        row = _normalize_user(data, uid, label_fn=label_fn, category_fn=category_fn)
        items = row.setdefault('items', {})
        for iid, amt in remove_rows.items():
            if int((items.get(iid) or {}).get('count', 0) or 0) < amt:
                raise AssetError(f'insufficient item: {iid}')
        for iid, amt in remove_rows.items():
            rec = _normalize_item(iid, items.get(iid), label_fn=label_fn, category_fn=category_fn)
            new_count = int(rec.get('count', 0) or 0) - amt
            if new_count > 0:
                rec['count'] = new_count; rec['updated_at'] = beijing_iso(); items[iid] = rec
            else:
                items.pop(iid, None)
        for iid, amt in add_rows.items():
            rec = _normalize_item(iid, items.get(iid), label_fn=label_fn, category_fn=category_fn)
            rec['count'] = int(rec.get('count', 0) or 0) + amt
            rec['updated_at'] = beijing_iso()
            if meta: rec['last_meta'] = dict(meta)
            items[iid] = rec
        row['updated_at'] = beijing_iso()
        tx = _record_tx(data, {'user_id': uid, 'type': 'item_change', 'amount': 0, 'balance_before': int(row['wallet']['available']), 'balance_after': int(row['wallet']['available']), 'frozen_before': int(row['wallet']['frozen']), 'frozen_after': int(row['wallet']['frozen']), 'reason': reason or source or 'item_change', 'item_adds': add_rows, 'item_removes': remove_rows})
        save_unlocked(data)
        out = json.loads(json.dumps({'items': row['items'], 'created_at': row.get('created_at'), 'updated_at': row.get('updated_at')}, ensure_ascii=False))
    append_ledger(tx)
    append_audit('asset_item_change', {'user_id': uid, 'adds': add_rows, 'removes': remove_rows, 'source': source, 'reason': reason, 'tx_id': tx.get('tx_id')})
    return out


def merit_item_transaction(user_id: str, *, merit_delta: int = 0, lifetime_earned_delta: int = 0, lifetime_spent_delta: int = 0, item_adds: dict[str, int] | None = None, item_removes: dict[str, int] | None = None, reason: str, tx_type: str = 'asset_transaction', order_id: str | None = None, operator_user_id: str | None = None, label_fn=None, category_fn=None) -> tuple[dict[str, Any], dict[str, Any]]:
    uid = str(user_id or '').strip()
    if not uid:
        raise AssetError('missing user_id')
    adds = {str(k): int(v) for k, v in (item_adds or {}).items() if str(k) and int(v) > 0}
    removes = {str(k): int(v) for k, v in (item_removes or {}).items() if str(k) and int(v) > 0}
    if not merit_delta and not lifetime_earned_delta and not lifetime_spent_delta and not adds and not removes:
        return get_wallet(uid), {}
    with AssetLock():
        data = load_unlocked()
        row = _normalize_user(data, uid, label_fn=label_fn, category_fn=category_fn)
        before = dict(row['wallet'])
        after = dict(before)
        after['available'] = int(after['available']) + int(merit_delta)
        after['lifetime_earned'] = int(after['lifetime_earned']) + int(lifetime_earned_delta)
        after['lifetime_spent'] = int(after['lifetime_spent']) + int(lifetime_spent_delta)
        if after['available'] < 0:
            raise AssetError('insufficient available merit')
        items = row.setdefault('items', {})
        for iid, qty in removes.items():
            if int((items.get(iid) or {}).get('count', 0) or 0) < qty:
                raise AssetError(f'insufficient item: {iid}')
        for iid, qty in removes.items():
            rec = _normalize_item(iid, items.get(iid), label_fn=label_fn, category_fn=category_fn)
            new_count = int(rec.get('count', 0) or 0) - qty
            if new_count > 0:
                rec['count'] = new_count; rec['updated_at'] = beijing_iso(); items[iid] = rec
            else:
                items.pop(iid, None)
        for iid, qty in adds.items():
            rec = _normalize_item(iid, items.get(iid), label_fn=label_fn, category_fn=category_fn)
            rec['count'] = int(rec.get('count', 0) or 0) + qty
            rec['updated_at'] = beijing_iso()
            items[iid] = rec
        after['updated_at'] = beijing_iso()
        row['wallet'] = after
        row['updated_at'] = beijing_iso()
        tx = _record_tx(data, {'user_id': uid, 'type': tx_type, 'amount': abs(int(merit_delta) or int(lifetime_earned_delta) or int(lifetime_spent_delta)), 'balance_before': int(before['available']), 'balance_after': int(after['available']), 'frozen_before': int(before['frozen']), 'frozen_after': int(after['frozen']), 'reason': reason, 'order_id': order_id, 'operator_user_id': str(operator_user_id or '') or None, 'item_adds': adds, 'item_removes': removes})
        save_unlocked(data)
    append_ledger(tx)
    append_audit('asset_merit_item_transaction', {'user_id': uid, 'merit_delta': merit_delta, 'adds': adds, 'removes': removes, 'reason': reason, 'tx_id': tx.get('tx_id')})
    return after, tx


def get_orders() -> dict[str, Any]:
    with AssetLock():
        data = load_unlocked()
        return json.loads(json.dumps(data.get('orders', {}), ensure_ascii=False))


def save_order_transaction(order: dict[str, Any], *, merit_available_delta: int = 0, merit_frozen_delta: int = 0, lifetime_spent_delta: int = 0, item_adds: dict[str, int] | None = None, reason: str = '', operator_user_id: str | None = None, label_fn=None, category_fn=None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    uid = str(order.get('user_id') or '').strip()
    order_id = str(order.get('order_id') or '').strip()
    if not uid or not order_id:
        raise AssetError('invalid order')
    tx = None
    with AssetLock():
        data = load_unlocked()
        row = _normalize_user(data, uid, label_fn=label_fn, category_fn=category_fn)
        before = dict(row['wallet'])
        after = dict(before)
        after['available'] = int(after['available']) + int(merit_available_delta)
        after['frozen'] = int(after['frozen']) + int(merit_frozen_delta)
        after['lifetime_spent'] = int(after['lifetime_spent']) + int(lifetime_spent_delta)
        if after['available'] < 0:
            raise AssetError('insufficient available merit')
        if after['frozen'] < 0:
            raise AssetError('insufficient frozen merit')
        after['updated_at'] = beijing_iso()
        row['wallet'] = after
        for iid, qty in {str(k): int(v) for k, v in (item_adds or {}).items() if int(v) > 0}.items():
            rec = _normalize_item(iid, row.setdefault('items', {}).get(iid), label_fn=label_fn, category_fn=category_fn)
            rec['count'] = int(rec.get('count', 0) or 0) + qty
            rec['updated_at'] = beijing_iso()
            row['items'][iid] = rec
        data.setdefault('orders', {})[order_id] = dict(order)
        if merit_available_delta or merit_frozen_delta or lifetime_spent_delta or item_adds:
            tx = _record_tx(data, {'user_id': uid, 'type': 'order', 'amount': abs(int(merit_available_delta) or int(merit_frozen_delta) or int(lifetime_spent_delta)), 'balance_before': int(before['available']), 'balance_after': int(after['available']), 'frozen_before': int(before['frozen']), 'frozen_after': int(after['frozen']), 'reason': reason, 'order_id': order_id, 'operator_user_id': str(operator_user_id or '') or None, 'item_adds': item_adds or {}})
        save_unlocked(data)
    if tx:
        append_ledger(tx)
    return json.loads(json.dumps(order, ensure_ascii=False)), tx
