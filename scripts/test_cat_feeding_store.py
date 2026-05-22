#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app import asset_service, cat_feeding
from qq_agent_service.skills import merit_system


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
            asset_service.change_merit('u-cat', available_delta=10, lifetime_earned_delta=10, reason='seed', tx_type='seed')
            shop = merit_system.try_handle('猫猫士多店', {'user_id': 'u-cat', 'group_id': 'g1'})
            assert isinstance(shop, dict) and shop.get('handled')
            shop_reply = str(shop.get('reply') or '')
            assert '小鱼干：1 功勋' in shop_reply
            assert '这里卖的是猫娘投喂道具' not in shop_reply
            assert '投喂就必涨' not in shop_reply

            bought = merit_system.try_handle('购买道具 小鱼干 2', {'user_id': 'u-cat', 'group_id': 'g1'})
            assert isinstance(bought, dict) and bought.get('handled')
            reply = str(bought.get('reply') or '')
            assert '购买成功' in reply and '小鱼干×2' in reply

            wallet = asset_service.get_wallet('u-cat')
            assert wallet.get('available') == 8
            inv = cat_feeding.injection_context('u-cat')
            assert inv.get('total_count') == 2
            assert inv.get('items') == [{'item_id': 'cat_feed:dried_fish', 'name': '小鱼干', 'count': 2, 'price': 1}]

            assets = merit_system.try_handle('我的资产', {'user_id': 'u-cat', 'group_id': 'g1'})
            assert isinstance(assets, dict) and assets.get('handled')
            assert '【猫娘投喂】小鱼干×2' in str(assets.get('reply') or '')

            missing = cat_feeding.injection_context('u-empty')
            assert missing.get('total_count') == 0
            lines = '\n'.join(cat_feeding.injection_lines(missing))
            assert '当前可用于投喂的库存：无' in lines
            assert '不代表好感度一定增加' in lines
        finally:
            _restore_assets(old)
    print('OK: cat feeding store and inventory injection verified')


if __name__ == '__main__':
    main()
