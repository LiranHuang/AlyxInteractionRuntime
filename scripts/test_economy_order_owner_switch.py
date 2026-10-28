#!/usr/bin/env python3
"""Regression coverage for economy-plugin-owned merit order persistence.

The test deliberately redirects every mutable merit path to a temporary
directory.  It proves that the moved plugin modules, rather than the retired
core module paths, resolve a local catalog entry and preserve the established
asset-store order and wallet semantics.
"""
from __future__ import annotations

import json
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _manual_product() -> dict[str, object]:
    return {
        'product_id': 'manual-owner-switch-check',
        'name': 'Manual owner-switch check',
        'enabled': True,
        'price_merit': 10,
        'delivery_mode': 'manual',
        'requires_operator': True,
        'category': 'manual',
    }


def test_plugin_owned_manual_order_persists_and_cancel_is_balance_idempotent() -> None:
    from plugins.economy import merit_orders, merit_products
    from plugins.economy.state import asset_service, merit_ledger

    with tempfile.TemporaryDirectory(prefix='alyx-economy-order-') as temporary:
        state_dir = Path(temporary)
        assets_path = state_dir / 'assets.json'
        orders_path = state_dir / 'orders.json'
        history_path = state_dir / 'order_history.jsonl'
        with ExitStack() as patches:
            # The store owner imports these paths by value, so redirect each
            # mutable singleton while retaining the production transaction code.
            patches.enter_context(patch.object(merit_ledger, 'STATE_DIR', state_dir))
            patches.enter_context(patch.object(merit_ledger, 'LEDGER_PATH', state_dir / 'ledger.jsonl'))
            patches.enter_context(patch.object(merit_ledger, 'AUDIT_PATH', state_dir / 'audit.jsonl'))
            patches.enter_context(patch.object(asset_service, 'STATE_DIR', state_dir))
            patches.enter_context(patch.object(asset_service, 'ASSETS_PATH', assets_path))
            patches.enter_context(patch.object(asset_service, 'LOCK_PATH', state_dir / 'assets.lock'))
            patches.enter_context(patch.object(asset_service, 'LEGACY_WALLETS_PATH', state_dir / 'wallets.json'))
            patches.enter_context(patch.object(asset_service, 'LEGACY_WAREHOUSE_PATH', state_dir / 'user_warehouse.json'))
            patches.enter_context(patch.object(asset_service, 'LEGACY_ORDERS_PATH', orders_path))
            patches.enter_context(patch.object(merit_products, 'STATE_DIR', state_dir))
            patches.enter_context(patch.object(merit_products, 'PRODUCTS_PATH', state_dir / 'products.json'))
            patches.enter_context(patch.object(merit_products, '_default_products', lambda: [_manual_product()]))
            patches.enter_context(patch.object(merit_orders, 'ORDERS_PATH', orders_path))
            patches.enter_context(patch.object(merit_orders, 'ORDER_HISTORY_PATH', history_path))
            patches.enter_context(patch.object(merit_orders, 'ORDER_LOCK_PATH', state_dir / 'assets.lock'))

            asset_service.initialize_store()
            asset_service.change_merit(
                'user-1',
                available_delta=30,
                lifetime_earned_delta=30,
                reason='isolated owner-switch seed',
                tx_type='test_seed',
            )

            # get_product is imported from plugins.economy.merit_products by
            # merit_orders; this exercises the real local catalog resolution.
            order = merit_orders.create_order('user-1', 'manual-owner-switch-check', message_id='message-1')
            assert order['status'] == 'processing'
            assert order['product_id'] == 'manual-owner-switch-check'
            assert merit_orders.ORDERS_PATH == asset_service.LEGACY_ORDERS_PATH
            assert asset_service.get_orders()[order['order_id']]['status'] == 'processing'
            assert asset_service.get_wallet('user-1')['available'] == 20
            assert asset_service.get_wallet('user-1')['frozen'] == 10

            cancelled = merit_orders.cancel_order(order['order_id'], 'user-1')
            assert cancelled['status'] == 'cancelled'
            assert asset_service.get_orders()[order['order_id']]['status'] == 'cancelled'
            assert asset_service.get_wallet('user-1')['available'] == 30
            assert asset_service.get_wallet('user-1')['frozen'] == 0

            # A duplicate terminal action may record an idempotent cancel event,
            # but must not perform a second wallet transition.
            wallet_after_cancel = asset_service.get_wallet('user-1')
            repeated = merit_orders.cancel_order(order['order_id'], 'user-1')
            assert repeated['status'] == 'cancelled'
            assert asset_service.get_wallet('user-1') == wallet_after_cancel

            events = [json.loads(line)['event_type'] for line in history_path.read_text(encoding='utf-8').splitlines()]
            assert events[:3] == ['order_created', 'order_refunded', 'order_cancelled']
            assert assets_path.exists()


if __name__ == '__main__':
    test_plugin_owned_manual_order_persists_and_cancel_is_balance_idempotent()
    print('economy order owner-switch regression passed')
