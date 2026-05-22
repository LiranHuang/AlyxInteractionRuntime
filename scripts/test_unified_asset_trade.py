#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app import asset_service
from qq_agent_service.skills import merit_system, non_at_group_commands


def _patch_assets(root: Path):
    old = (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
    )
    asset_service.ASSETS_PATH = root / 'assets.json'
    asset_service.LOCK_PATH = root / 'assets.lock'
    asset_service.LEGACY_WALLETS_PATH = root / 'wallets.json'
    asset_service.LEGACY_WAREHOUSE_PATH = root / 'user_warehouse.json'
    asset_service.LEGACY_ORDERS_PATH = root / 'orders.json'
    return old


def _restore_assets(old) -> None:
    (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
    ) = old


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        old = _patch_assets(Path(td))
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

            assert merit_system.try_handle('牛牛购买 护裆', ctx) is None, 'old feature-specific buy path must not purchase or redirect'

            unsupported_sell = non_at_group_commands.route('出售 护裆', ctx)
            assert isinstance(unsupported_sell, dict) and unsupported_sell.get('handled')
            assert '暂不支持出售' in str(unsupported_sell.get('reply') or '')

            assert merit_system.try_handle('购买 玉米', ctx) is None, 'farm purchases must remain available to ironblood_farm'
        finally:
            _restore_assets(old)
    print('OK: unified non-farm asset trade verified')


if __name__ == '__main__':
    main()
