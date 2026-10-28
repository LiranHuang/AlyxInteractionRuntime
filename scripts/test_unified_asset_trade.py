#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from plugins.economy.state import asset_service, merit_economy
from plugins.economy import runtime_merit as merit_system
from plugins.non_at_business import runtime as non_at_group_commands
from plugins.pocket_palou import runtime as pocket_palou


def _patch_state(root: Path):
    old = (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
        merit_economy.ECONOMY_PATH,
        merit_economy.LOCK_PATH,
        pocket_palou.STATE_PATH,
        pocket_palou.LOCK_PATH,
    )
    asset_service.ASSETS_PATH = root / 'assets.json'
    asset_service.LOCK_PATH = root / 'assets.lock'
    asset_service.LEGACY_WALLETS_PATH = root / 'wallets.json'
    asset_service.LEGACY_WAREHOUSE_PATH = root / 'user_warehouse.json'
    asset_service.LEGACY_ORDERS_PATH = root / 'orders.json'
    merit_economy.ECONOMY_PATH = root / 'economy_accounts.json'
    merit_economy.LOCK_PATH = root / 'economy_accounts.lock'
    pocket_palou.STATE_PATH = root / 'pocket_palou.json'
    pocket_palou.LOCK_PATH = root / 'pocket_palou.lock'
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
        pocket_palou.STATE_PATH,
        pocket_palou.LOCK_PATH,
    ) = old


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        old = _patch_state(Path(td))
        try:
            asset_service.initialize_store()
            asset_service.change_merit('u-trade', available_delta=20, lifetime_earned_delta=20, reason='seed', tx_type='seed')
            ctx = {'user_id': 'u-trade', 'group_id': 'g1', 'scene': 'group'}

            cat = non_at_group_commands.route('购买 小鱼干 2', ctx)
            assert isinstance(cat, dict) and cat.get('handled')
            cat_reply = str(cat.get('reply') or '')
            assert '购买成功：小鱼干×2' in cat_reply
            assert 'MEDIA:' in cat_reply and cat_reply.endswith('cat_store_items/dried_fish.png')

            niuniu = non_at_group_commands.route('购买 护裆', ctx)
            assert isinstance(niuniu, dict) and niuniu.get('handled')
            niuniu_reply = str(niuniu.get('reply') or '')
            assert '购买成功：护裆×1' in niuniu_reply
            assert '【牛牛决斗】' in niuniu_reply
            assert 'MEDIA:' in niuniu_reply and niuniu_reply.endswith('asset_items/niuniu_guard.png')
            lock_alias = non_at_group_commands.route('购买 锁牛卡', ctx)
            assert isinstance(lock_alias, dict) and lock_alias.get('handled')
            lock_alias_reply = str(lock_alias.get('reply') or '')
            assert '购买成功：锁长卡×1' in lock_alias_reply
            assert '【牛牛决斗】' in lock_alias_reply
            no_icon = non_at_group_commands.route('购买 反转卡', ctx)
            assert isinstance(no_icon, dict) and no_icon.get('handled')
            no_icon_reply = str(no_icon.get('reply') or '')
            assert '购买成功：反转卡×1' in no_icon_reply
            assert 'MEDIA:' not in no_icon_reply

            viagra = non_at_group_commands.route('购买 伟哥', ctx)
            assert isinstance(viagra, dict) and viagra.get('handled')
            viagra_reply = str(viagra.get('reply') or '')
            assert '购买成功：伟哥×1' in viagra_reply
            assert 'MEDIA:' in viagra_reply and viagra_reply.endswith('asset_items/niuniu_viagra.png')
            assert '放大镜' not in viagra_reply
            old_magnifier = non_at_group_commands.route('购买 放大镜', ctx)
            old_reply = str((old_magnifier or {}).get('reply') or '') if isinstance(old_magnifier, dict) else ''
            assert '购买成功' not in old_reply
            assert '伟哥' not in old_reply

            econ = merit_economy.load_economy_unlocked()
            assert econ['fund']['balance'] == merit_economy.INITIAL_LEGION_FUND + 15, econ['fund']
            assert any(row.get('target') == '军团基金' and row.get('type') == 'store_purchase' and row.get('amount') == 2 for row in econ.get('transactions', [])), econ.get('transactions')

            asset_service.change_merit('u-palou', available_delta=10, lifetime_earned_delta=10, reason='seed_palou', tx_type='seed')
            palou_ctx = {'user_id': 'u-palou', 'group_id': 'g1', 'scene': 'group'}
            compact_buy = non_at_group_commands.route('购买帕佬球3', palou_ctx)
            assert isinstance(compact_buy, dict) and compact_buy.get('handled')
            assert '购买成功：帕佬球×3' in str(compact_buy.get('reply') or '')
            assert '剩余帕佬币：70' in str(compact_buy.get('reply') or '')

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
