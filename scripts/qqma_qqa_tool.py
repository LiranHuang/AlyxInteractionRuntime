#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / 'alyx_interaction_runtime'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from plugins.arsenal import arsenal_catalog, arsenal_orders  # noqa: E402
from alyx_interaction_runtime.app import router as router  # noqa: E402
from plugins.arsenal import runtime as ironblood_arsenal  # noqa: E402


def _read_payload() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    return json.loads(raw)


def _context(payload: dict[str, Any], content: str) -> dict[str, Any]:
    group_id = str(payload.get('group_id') or '').strip()
    scene = str(payload.get('scene') or ('group' if group_id else 'private')).strip() or 'private'
    return {
        'scene': scene,
        'group_id': group_id,
        'user_id': str(payload.get('user_id') or payload.get('actor_user_id') or '').strip(),
        'message_id': str(payload.get('message_id') or '').strip(),
        'content': content,
        'raw_text': str(payload.get('raw_text') or content),
        'display_name': str(payload.get('display_name') or '').strip(),
        'sender_card': str(payload.get('sender_card') or '').strip(),
        'nickname': str(payload.get('nickname') or '').strip(),
        'self_id': str(payload.get('self_id') or '2267236706').strip(),
        'dry_run': bool(payload.get('dry_run', False)),
        'source': 'qqma_alyx_tool',
        'message_segments': payload.get('message_segments') if isinstance(payload.get('message_segments'), list) else [],
    }


def _normalize_result(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        return {
            'ok': True,
            'handled': bool(result.get('handled')),
            'reply': str(result.get('reply') or ''),
            'action': str(result.get('action') or result.get('reason') or ''),
            'file_path': str(result.get('file_path') or ''),
            'file_sent': result.get('file_sent') if isinstance(result.get('file_sent'), dict) else {},
        }
    if isinstance(result, str) and result.strip():
        return {'ok': True, 'handled': True, 'reply': result.strip(), 'action': 'string_reply'}
    return {'ok': True, 'handled': False, 'reply': '', 'action': ''}


def _norm(value: Any) -> str:
    return ''.join(ch.lower() for ch in str(value or '').strip() if not ch.isspace())


def _resolve_product(product_query: str) -> dict[str, Any]:
    query = _norm(product_query)
    if not query:
        raise ValueError('missing_product_query')
    direct = arsenal_catalog.get_product(str(product_query or '').strip())
    if direct and arsenal_catalog.product_is_available(direct):
        return direct
    rows = arsenal_catalog.list_products(include_unavailable=False)
    exact = [p for p in rows if _norm(p.get('name')) == query]
    if len(exact) == 1:
        return exact[0]
    contains = [p for p in rows if query in _norm(p.get('name'))]
    if len(contains) == 1:
        return contains[0]
    if not exact and not contains:
        raise ValueError('product_not_found')
    names = '；'.join(str(p.get('name') or p.get('sku') or '') for p in (exact or contains)[:8])
    raise ValueError(f'ambiguous_product_query:{names}')


def _manual_create_paid_order(payload: dict[str, Any]) -> dict[str, Any]:
    user_id = str(payload.get('target_user_id') or payload.get('user_id') or '').strip()
    display = str(payload.get('target_display_name') or payload.get('display_name') or user_id).strip()
    login_account = str(payload.get('login_account') or payload.get('account') or '').strip()
    password = str(payload.get('password') or '').strip()
    product = _resolve_product(str(payload.get('product_query') or payload.get('product') or payload.get('sku') or ''))
    if not user_id:
        raise ValueError('missing_target_user_id')
    if not login_account:
        raise ValueError('missing_login_account')
    if not password:
        raise ValueError('missing_password')
    if bool(payload.get('dry_run', False)):
        return {
            'ok': True,
            'handled': True,
            'action': 'arsenal_manual_paid_order_dry_run',
            'reply': f"可创建订单：{product.get('name')} / ¥{product.get('base_price_cny')} / user={user_id}",
            'product': {'sku': str(product.get('sku') or ''), 'name': str(product.get('name') or '')},
        }
    order = arsenal_orders.create_order(user_id, display, str(product.get('sku') or ''), 0)
    order = arsenal_orders.declare_paid(str(order.get('order_id') or ''), user_id)
    order = arsenal_orders.set_login_credentials(str(order.get('order_id') or ''), user_id, login_account, password)
    auto = ironblood_arsenal._auto_confirm_and_dispatch_if_allowed(order, dry_run=False)
    if auto:
        order = arsenal_orders.get_order(str(order.get('order_id') or '')) or dict(auto.get('order') or order)
    return {
        'ok': True,
        'handled': True,
        'action': 'arsenal_manual_paid_order_created',
        'reply': (
            f"订单已生成并拉起：{order.get('order_id')}\n"
            f"用户：{user_id}\n"
            f"商品：{order.get('item_name')}\n"
            f"应付：¥{order.get('payable_cny')}\n"
            f"状态：{order.get('status')}"
        ),
        'order_id': str(order.get('order_id') or ''),
        'status': str(order.get('status') or ''),
        'auto_dispatch': auto or {},
    }


def main() -> int:
    try:
        payload = _read_payload()
        action = str(payload.get('action') or '').strip()
        if action == 'manual_create_paid_order':
            out = _manual_create_paid_order(payload)
            print(json.dumps(out, ensure_ascii=False, separators=(',', ':')))
            return 0
        content = str(payload.get('content') or payload.get('command') or '').strip()
        if not content:
            out = {'ok': False, 'handled': False, 'reply': '', 'error': 'missing_content'}
        else:
            out = _normalize_result(router.route(content, _context(payload, content)))
    except Exception as exc:
        out = {
            'ok': False,
            'handled': False,
            'reply': '',
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:500],
        }
    print(json.dumps(out, ensure_ascii=False, separators=(',', ':')))
    return 0 if out.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
