#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from plugins.economy.state import asset_service, merit_economy
from plugins.economy.state.merit_wallet import deduct_merit, freeze_merit, grant_merit


def test_recent_fund_flow_filters_direction(tmp_path: Path) -> None:
    original_path = merit_economy.ECONOMY_PATH
    original_lock = merit_economy.LOCK_PATH
    try:
        merit_economy.ECONOMY_PATH = tmp_path / 'economy_accounts.json'
        merit_economy.LOCK_PATH = tmp_path / 'economy_accounts.lock'
        with merit_economy.EconomyLock():
            data = merit_economy._empty()
            data['fund']['balance'] = 500
            data['transactions'] = [
                {'created_at': '2026-05-20T10:00:00+08:00', 'type': 'in', 'amount': 3, 'source': 'user:u1', 'target': '军团基金', 'reason': '收入测试'},
                {'created_at': '2026-05-20T11:00:00+08:00', 'type': 'out', 'amount': 2, 'source': '军团基金', 'target': 'user:u2', 'reason': '支出测试'},
                {'created_at': '2026-05-20T12:00:00+08:00', 'type': 'other', 'amount': 9, 'source': 'user:u3', 'target': 'user:u4', 'reason': '无关'},
            ]
            merit_economy.save_economy_unlocked(data)
        income = merit_economy.get_fund_recent_flow('income')
        expense = merit_economy.get_fund_recent_flow('expense')
    finally:
        merit_economy.ECONOMY_PATH = original_path
        merit_economy.LOCK_PATH = original_lock
    assert '【军团基金近期收入】' in income
    assert '收入测试' in income
    assert '支出测试' not in income
    assert '【军团基金近期支出】' in expense
    assert '支出测试' in expense
    assert '收入测试' not in expense


def test_deduct_merit_routes_user_spend_to_legion_fund(tmp_path: Path) -> None:
    original_asset_path = asset_service.ASSETS_PATH
    original_asset_lock = asset_service.LOCK_PATH
    original_economy_path = merit_economy.ECONOMY_PATH
    original_economy_lock = merit_economy.LOCK_PATH
    try:
        asset_service.ASSETS_PATH = tmp_path / 'assets.json'
        asset_service.LOCK_PATH = tmp_path / 'assets.lock'
        merit_economy.ECONOMY_PATH = tmp_path / 'economy_accounts.json'
        merit_economy.LOCK_PATH = tmp_path / 'economy_accounts.lock'
        asset_service.initialize_store()
        grant_merit('u1', 10, 'seed', 'test')
        wallet, tx = deduct_merit('u1', 3, '消费测试', 'u1', tx_type='test_spend')
        economy = merit_economy.load_economy_unlocked()
    finally:
        asset_service.ASSETS_PATH = original_asset_path
        asset_service.LOCK_PATH = original_asset_lock
        merit_economy.ECONOMY_PATH = original_economy_path
        merit_economy.LOCK_PATH = original_economy_lock
    assert wallet['available'] == 7
    assert tx['type'] == 'test_spend'
    assert economy['fund']['balance'] == merit_economy.INITIAL_LEGION_FUND + 3
    assert economy['fund']['total_in'] == merit_economy.INITIAL_LEGION_FUND + 3
    assert economy['transactions'][-1]['source'] == 'user:u1'
    assert economy['transactions'][-1]['target'] == '军团基金'


def test_frozen_order_spend_routes_to_legion_fund(tmp_path: Path) -> None:
    original_asset_path = asset_service.ASSETS_PATH
    original_asset_lock = asset_service.LOCK_PATH
    original_economy_path = merit_economy.ECONOMY_PATH
    original_economy_lock = merit_economy.LOCK_PATH
    try:
        asset_service.ASSETS_PATH = tmp_path / 'assets.json'
        asset_service.LOCK_PATH = tmp_path / 'assets.lock'
        merit_economy.ECONOMY_PATH = tmp_path / 'economy_accounts.json'
        merit_economy.LOCK_PATH = tmp_path / 'economy_accounts.lock'
        asset_service.initialize_store()
        grant_merit('u1', 10, 'seed', 'test')
        freeze_merit('u1', 4, '冻结测试', 'order1')
        wallet, tx = merit_economy.fund_receive_frozen_user('u1', 4, '完成订单测试', 'op', tx_type='order_completed', order_id='order1')
        economy = merit_economy.load_economy_unlocked()
    finally:
        asset_service.ASSETS_PATH = original_asset_path
        asset_service.LOCK_PATH = original_asset_lock
        merit_economy.ECONOMY_PATH = original_economy_path
        merit_economy.LOCK_PATH = original_economy_lock
    assert wallet['available'] == 6
    assert wallet['frozen'] == 0
    assert tx['type'] == 'order_completed'
    assert economy['fund']['balance'] == merit_economy.INITIAL_LEGION_FUND + 4
    assert economy['transactions'][-1]['source'] == 'user:u1:frozen'
    assert economy['transactions'][-1]['target'] == '军团基金'


def test_weekly_user_asset_tax_silently_routes_to_legion_fund(tmp_path: Path) -> None:
    original_asset_path = asset_service.ASSETS_PATH
    original_asset_lock = asset_service.LOCK_PATH
    original_economy_path = merit_economy.ECONOMY_PATH
    original_economy_lock = merit_economy.LOCK_PATH
    try:
        asset_service.ASSETS_PATH = tmp_path / 'assets.json'
        asset_service.LOCK_PATH = tmp_path / 'assets.lock'
        merit_economy.ECONOMY_PATH = tmp_path / 'economy_accounts.json'
        merit_economy.LOCK_PATH = tmp_path / 'economy_accounts.lock'
        asset_service.initialize_store()
        grant_merit('u-rich', 100, 'seed', 'test')
        grant_merit('u-below', 99, 'seed', 'test')
        result = merit_economy.settle_weekly_user_asset_tax('2026-W28')
        again = merit_economy.settle_weekly_user_asset_tax('2026-W28')
        rich = asset_service.get_wallet('u-rich')
        below = asset_service.get_wallet('u-below')
        economy = merit_economy.load_economy_unlocked()
    finally:
        asset_service.ASSETS_PATH = original_asset_path
        asset_service.LOCK_PATH = original_asset_lock
        merit_economy.ECONOMY_PATH = original_economy_path
        merit_economy.LOCK_PATH = original_economy_lock
    assert result['taxed_count'] == 1
    assert result['total_tax'] == 5
    assert again['already_settled'] is True
    assert again['total_tax'] == 5
    assert rich['available'] == 95
    assert below['available'] == 99
    record = economy['weekly_user_asset_tax']['2026-W28']
    assert record['status'] == 'complete'
    assert record['rows'][0]['user_id'] == 'u-rich'
    assert record['rows'][0]['tax'] == 5
    assert economy['fund']['balance'] == merit_economy.INITIAL_LEGION_FUND + 5
    assert any(row.get('type') == 'weekly_user_asset_tax' and row.get('source') == 'user:u-rich' and row.get('target') == '军团基金' for row in economy['transactions'])


if __name__ == '__main__':
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        test_recent_fund_flow_filters_direction(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_deduct_merit_routes_user_spend_to_legion_fund(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_frozen_order_spend_routes_to_legion_fund(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_weekly_user_asset_tax_silently_routes_to_legion_fund(Path(d))
    print('OK: fund recent flow verified')
