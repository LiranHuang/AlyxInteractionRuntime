#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app import asset_service, merit_economy
from qq_agent_service.skills import merit_system, non_at_group_commands


def _patch_state(root: Path):
    old = (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
        merit_economy.ECONOMY_PATH,
        merit_economy.LOCK_PATH,
    )
    asset_service.ASSETS_PATH = root / 'assets.json'
    asset_service.LOCK_PATH = root / 'assets.lock'
    asset_service.LEGACY_WALLETS_PATH = root / 'wallets.json'
    asset_service.LEGACY_WAREHOUSE_PATH = root / 'user_warehouse.json'
    asset_service.LEGACY_ORDERS_PATH = root / 'orders.json'
    merit_economy.ECONOMY_PATH = root / 'economy_accounts.json'
    merit_economy.LOCK_PATH = root / 'economy_accounts.lock'
    return old


def _restore_state(old) -> None:
    (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
        merit_economy.ECONOMY_PATH,
        merit_economy.LOCK_PATH,
    ) = old


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        old = _patch_state(Path(td))
        try:
            asset_service.change_merit('u-trade', available_delta=20, lifetime_earned_delta=20, reason='seed', tx_type='seed')
            ctx = {'user_id': 'u-trade', 'group_id': 'g1', 'scene': 'group'}

            cat = non_at_group_commands.route('购买 小鱼干 2', ctx)
            assert isinstance(cat, dict) and cat.get('handled')
            assert '购买成功：小鱼干×2' in str(cat.get('reply') or '')

            niuniu = non_at_group_commands.route('购买 护裆', ctx)
            assert isinstance(niuniu, dict) and niuniu.get('handled')
            assert '购买成功：护裆×1' in str(niuniu.get('reply') or '')
            assert '【牛牛决斗】' in str(niuniu.get('reply') or '')
            econ = merit_economy.load_economy_unlocked()
            assert econ['fund']['balance'] == merit_economy.INITIAL_LEGION_FUND + 4, econ['fund']
            assert any(row.get('target') == '军团基金' and row.get('type') == 'store_purchase' and row.get('amount') == 2 for row in econ.get('transactions', [])), econ.get('transactions')

            assert merit_system.try_handle('牛牛购买 护裆', ctx) is None, 'old feature-specific buy path must not purchase or redirect'

            unsupported_sell = non_at_group_commands.route('出售 护裆', ctx)
            assert isinstance(unsupported_sell, dict) and unsupported_sell.get('handled')
            assert '暂不支持出售' in str(unsupported_sell.get('reply') or '')

            assert merit_system.try_handle('购买 玉米', ctx) is None, 'farm purchases must remain available to ironblood_farm'
        finally:
            _restore_state(old)
    print('OK: unified non-farm asset trade verified')


if __name__ == '__main__':
    main()
