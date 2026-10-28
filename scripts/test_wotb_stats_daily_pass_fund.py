#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from plugins.wotb import runtime as wotb_stats
from plugins.economy.state import asset_service, merit_economy


def _patch_paths(td: str):
    root = Path(td)
    old_asset = asset_service.ASSETS_PATH
    old_asset_lock = asset_service.LOCK_PATH
    old_ledger = merit_economy.ECONOMY_PATH
    old_economy_lock = merit_economy.LOCK_PATH
    old_pass_day = wotb_stats._wotb_stats_pass_day
    old_economy_service = wotb_stats._ECONOMY_SERVICE  # noqa: SLF001
    asset_service.ASSETS_PATH = root / 'assets.json'
    asset_service.LEGACY_WALLETS_PATH = root / 'wallets.json'
    asset_service.LOCK_PATH = root / 'assets.lock'
    merit_economy.ECONOMY_PATH = root / 'economy_accounts.json'
    merit_economy.LOCK_PATH = root / 'economy_accounts.lock'
    wotb_stats._wotb_stats_pass_day = lambda context=None: '2099-01-01'

    class TestEconomyService:
        def has_user_transaction(self, user_id, *, tx_type, reason_prefix, limit):
            return False

        def deduct_merit(self, user_id, amount, reason, operator_user_id, *, tx_type):
            return merit_economy.fund_receive_user(user_id, amount, reason, operator_user_id, tx_type=tx_type)

    wotb_stats.configure_economy_service(TestEconomyService())
    return old_asset, old_asset_lock, old_ledger, old_economy_lock, old_pass_day, old_economy_service


def _restore_paths(old):
    old_asset, old_asset_lock, old_ledger, old_economy_lock, old_pass_day, old_economy_service = old
    asset_service.ASSETS_PATH = old_asset
    asset_service.LEGACY_WALLETS_PATH = old_asset.parent / 'wallets.json'
    asset_service.LOCK_PATH = old_asset_lock
    merit_economy.ECONOMY_PATH = old_ledger
    merit_economy.LOCK_PATH = old_economy_lock
    wotb_stats._wotb_stats_pass_day = old_pass_day
    wotb_stats.configure_economy_service(old_economy_service)


def test_wotb_daily_pass_charge_enters_legion_fund():
    with tempfile.TemporaryDirectory() as td:
        old = _patch_paths(td)
        try:
            asset_service.initialize_store()
            asset_service.change_merit('u1', available_delta=3, lifetime_earned_delta=3, reason='seed', tx_type='seed')
            err, notice = wotb_stats._ensure_wotb_stats_daily_pass({'user_id': 'u1', 'group_id': 'g1'}, feature='WOTB 战绩查询')
            assert err is None
            assert '已扣除 1 功勋' in notice
            wallet = asset_service.get_wallet('u1')
            assert wallet.get('available') == 2
            with merit_economy.EconomyLock():
                data = merit_economy.load_economy_unlocked()
            assert data.get('fund', {}).get('balance') == merit_economy.INITIAL_LEGION_FUND + 1
            txs = [row for row in data.get('transactions') or [] if row.get('type') == wotb_stats.WOTB_STATS_DAILY_PASS_TX_TYPE]
            assert len(txs) == 1
            assert txs[0].get('source') == 'user:u1'
            assert txs[0].get('target') == '军团基金'
        finally:
            _restore_paths(old)


if __name__ == '__main__':
    test_wotb_daily_pass_charge_enters_legion_fund()
    print('ok')
