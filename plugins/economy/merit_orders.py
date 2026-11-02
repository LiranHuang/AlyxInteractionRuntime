from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from plugins.economy.state import asset_service
from plugins.economy.state.merit_ledger import STATE_DIR, append_audit, append_jsonl
from plugins.economy.merit_products import get_product
from plugins.economy.state.merit_economy import EconomyError, fund_receive_frozen_user, fund_receive_user
from plugins.economy.state.merit_wallet import MeritError
from alyx_interaction_runtime.app.time_service import beijing_iso
from plugins.economy.state.user_warehouse import item_category, item_label

ORDERS_PATH = asset_service.LEGACY_ORDERS_PATH
ORDER_HISTORY_PATH = STATE_DIR / 'order_history.jsonl'
ORDER_LOCK_PATH = asset_service.LOCK_PATH


class MeritOrderError(ValueError):
    pass


OrderLock = asset_service.AssetLock


def _load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    data = asset_service._read_json(path)
    return data if data else dict(default)


def _save_json(path: Path, data: dict[str, Any]) -> None:
    if path == ORDERS_PATH:
        assets = asset_service.load_unlocked()
        assets['orders'] = dict(data.get('orders') or {})
        asset_service.save_unlocked(assets)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def new_order_id() -> str:
    return f'ord_{beijing_iso().replace(":", "").replace("-", "").replace("+", "p")}_{uuid.uuid4().hex[:6]}'


def _load_orders_unlocked() -> dict[str, Any]:
    return {'version': 1, 'orders': asset_service.get_orders()}


def _save_orders_unlocked(data: dict[str, Any]) -> None:
    assets = asset_service.load_unlocked()
    assets['orders'] = dict(data.get('orders') or {})
    asset_service.save_unlocked(assets)


def _history(order: dict[str, Any], event_type: str, operator_user_id: str | None = None, note: str = '') -> None:
    append_jsonl(ORDER_HISTORY_PATH, {'event_type': event_type, 'order': order, 'operator_user_id': operator_user_id, 'note': note, 'created_at': beijing_iso()})


def _item_adds_for_product(product: dict[str, Any]) -> dict[str, int]:
    if str(product.get('category') or '') != 'alyx_item':
        return {}
    item_key = str(product.get('item_key') or product.get('product_id') or '').strip()
    if not item_key:
        raise MeritOrderError('invalid item product')
    if ':' not in item_key:
        item_key = f'alyx:{item_key}'
    return {item_key: 1}


def _credit_item(user_id: str, item_key: str, amount: int, order_id: str) -> None:
    # Compatibility helper. Main order delivery is atomic through asset_service.save_order_transaction().
    try:
        asset_service.apply_item_changes(str(user_id), adds={str(item_key): int(amount)}, source='merit_order', meta={'order_id': order_id}, label_fn=item_label, category_fn=item_category)
    except asset_service.AssetError as exc:
        raise MeritOrderError(str(exc))


def deliver_auto_product(order: dict[str, Any], product: dict[str, Any]) -> str:
    category = str(product.get('category') or '')
    if category == 'llm_quota':
        raise MeritOrderError('Alyx 对话次数购买渠道已取消；普通群友当天第 1、6、11… 次 Alyx/QQMA 对话会自动扣除 1 功勋')
    if category == 'alyx_item':
        item_key = next(iter(_item_adds_for_product(product).keys()))
        return f'已发放道具：{product.get("name") or item_label(item_key)}'
    return '自动交付完成'


def create_order(user_id: str, product_id: str, message_id: str | None = None, notes: str = '') -> dict[str, Any]:
    uid = str(user_id or '').strip()
    product = get_product(product_id)
    if not uid: raise MeritOrderError('missing user_id')
    if not product or not product.get('enabled'): raise MeritOrderError('product not found or disabled')
    price = int(product.get('price_merit') or 0)
    if price <= 0: raise MeritOrderError('invalid product price')
    order_id = new_order_id()
    orders = asset_service.get_orders()
    if message_id:
        for o in orders.values():
            if str((o or {}).get('message_id') or '') == str(message_id):
                raise MeritOrderError('duplicate message_id order')
    now = beijing_iso()
    order = {
        'order_id': order_id,
        'user_id': uid,
        'product_id': str(product.get('product_id') or ''),
        'product_name': str(product.get('name') or ''),
        'status': 'processing',
        'price_merit': price,
        'frozen_tx_id': None,
        'delivery_mode': str(product.get('delivery_mode') or 'auto'),
        'requires_operator': bool(product.get('requires_operator', False)),
        'operator_user_id': None,
        'message_id': str(message_id or '') or None,
        'created_at': now,
        'updated_at': now,
        'completed_at': None,
        'notes': notes,
    }
    try:
        if order['delivery_mode'] == 'manual' or order['requires_operator']:
            saved, tx = asset_service.save_order_transaction(order, merit_available_delta=-price, merit_frozen_delta=price, reason=f'购买商品冻结：{product.get("name")}', label_fn=item_label, category_fn=item_category)
            if tx: saved['frozen_tx_id'] = tx.get('tx_id'); asset_service.save_order_transaction(saved, reason='order_tx_id_record')
            order = saved
        else:
            delivery_note = deliver_auto_product(order, product)
            order['status'] = 'completed'; order['completed_at'] = beijing_iso(); order['notes'] = (notes + '\n' + delivery_note).strip()
            fund_receive_user(uid, price, f'自动完成订单：{product.get("name")}', operator_user_id=uid, tx_type='order_auto_purchase')
            order, tx = asset_service.save_order_transaction(order, item_adds=_item_adds_for_product(product), reason=f'自动完成订单发货：{product.get("name")}', label_fn=item_label, category_fn=item_category)
    except (asset_service.AssetError, EconomyError) as exc:
        raise MeritError(str(exc))
    _history(order, 'order_created')
    append_audit('asset_order_created', {'order_id': order_id, 'user_id': uid, 'product_id': product_id, 'status': order['status'], 'price_merit': price})
    return order


def get_order(order_id: str) -> dict[str, Any] | None:
    order = asset_service.get_orders().get(str(order_id or '').strip())
    return dict(order) if isinstance(order, dict) else None


def list_orders(user_id: str | None = None, limit: int = 10, open_only: bool = False) -> list[dict[str, Any]]:
    orders = [dict(o) for o in asset_service.get_orders().values() if isinstance(o, dict)]
    if user_id:
        orders = [o for o in orders if str(o.get('user_id') or '') == str(user_id)]
    if open_only:
        orders = [o for o in orders if str(o.get('status') or '') in {'frozen','processing','manual_review','pending_confirm'}]
    orders.sort(key=lambda o: str(o.get('created_at') or ''), reverse=True)
    return orders[:max(1, int(limit))]


def complete_order(order_id: str, operator_user_id: str, note: str = '') -> dict[str, Any]:
    order = get_order(order_id)
    if not isinstance(order, dict): raise MeritOrderError('order not found')
    if str(order.get('status')) == 'completed': return dict(order)
    if str(order.get('status')) not in {'frozen','processing','manual_review'}:
        raise MeritOrderError(f'order status cannot complete: {order.get("status")}')
    product = get_product(str(order.get('product_id') or '')) or {}
    item_adds = _item_adds_for_product(product) if str(order.get('delivery_mode')) == 'auto' else {}
    if item_adds:
        delivery_note = deliver_auto_product(order, product)
        note = (note + '\n' + delivery_note).strip() if note else delivery_note
    order['status'] = 'completed'; order['operator_user_id'] = str(operator_user_id or '') or None
    order['completed_at'] = beijing_iso(); order['updated_at'] = beijing_iso()
    if note: order['notes'] = (str(order.get('notes') or '') + '\n' + note).strip()
    try:
        price = int(order.get('price_merit') or 0)
        fund_receive_frozen_user(str(order.get('user_id') or ''), price, f'完成订单：{order.get("product_name")}', operator_user_id=operator_user_id, tx_type='order_completed', order_id=str(order.get('order_id') or ''))
        order, _ = asset_service.save_order_transaction(order, item_adds=item_adds, reason=f'完成订单发货：{order.get("product_name")}', operator_user_id=operator_user_id, label_fn=item_label, category_fn=item_category)
    except (asset_service.AssetError, EconomyError) as exc:
        raise MeritError(str(exc))
    _history(order, 'order_completed', operator_user_id, note)
    append_audit('asset_order_completed', {'order_id': order_id, 'operator_user_id': operator_user_id})
    return dict(order)


def refund_order(order_id: str, operator_user_id: str, note: str = '') -> dict[str, Any]:
    order = get_order(order_id)
    if not isinstance(order, dict): raise MeritOrderError('order not found')
    if str(order.get('status')) in {'refunded','cancelled'}: return dict(order)
    if str(order.get('status')) == 'completed': raise MeritOrderError('completed order cannot refund automatically in V1')
    order['status'] = 'refunded'; order['operator_user_id'] = str(operator_user_id or '') or None; order['updated_at'] = beijing_iso()
    if note: order['notes'] = (str(order.get('notes') or '') + '\n' + note).strip()
    try:
        order, _ = asset_service.save_order_transaction(order, merit_available_delta=int(order.get('price_merit') or 0), merit_frozen_delta=-int(order.get('price_merit') or 0), reason=f'订单退款：{order.get("product_name")}', operator_user_id=operator_user_id, label_fn=item_label, category_fn=item_category)
    except asset_service.AssetError as exc:
        raise MeritError(str(exc))
    _history(order, 'order_refunded', operator_user_id, note)
    append_audit('asset_order_refunded', {'order_id': order_id, 'operator_user_id': operator_user_id})
    return dict(order)


def cancel_order(order_id: str, user_id: str, operator_user_id: str | None = None) -> dict[str, Any]:
    order = get_order(order_id)
    if not order: raise MeritOrderError('order not found')
    actor = str(operator_user_id or user_id or '').strip()
    if str(order.get('user_id')) != str(user_id) and not operator_user_id:
        raise MeritOrderError('cannot cancel other user order')
    refunded = refund_order(order_id, actor, '用户取消订单' if not operator_user_id else '管理员取消订单')
    refunded['status'] = 'cancelled'; refunded['updated_at'] = beijing_iso()
    try:
        saved, _ = asset_service.save_order_transaction(refunded, reason='order_cancelled')
    except asset_service.AssetError as exc:
        raise MeritError(str(exc))
    _history(saved, 'order_cancelled', actor)
    return dict(saved)


def get_items(user_id: str) -> dict[str, Any]:
    from plugins.economy.state.user_warehouse import get_warehouse
    return get_warehouse(str(user_id))
