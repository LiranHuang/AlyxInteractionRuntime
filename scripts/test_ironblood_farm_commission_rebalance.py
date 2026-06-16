#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import ironblood_farm as farm


def test_daily_commissions_include_material_and_energy_cost() -> None:
    bread = farm._commission_economy_reward({'军需面包': 1})
    assert bread >= int((farm.PROCESSED_PRODUCTS['军需面包'] + 3 * farm.COMMISSION_ENERGY_COIN_VALUE) * 1.15)

    low_fish = farm._commission_economy_reward({'鲤鱼': 1, '螺丝': 1})
    assert low_fish >= 28


def test_saved_low_reward_commission_is_repriced_from_requirements() -> None:
    item = {'npc': '高级宴席筹备员', 'kind': 'daily', 'req': {'蓝晶鲑排': 1, '铁血锦鲤宴': 1}, 'farm_coins': 110}
    assert farm._commission_item_base_reward(item) >= 460


def test_weekly_commission_uses_higher_processed_multiplier() -> None:
    req = {'蓝晶鲑排': 2, '铁血锦鲤宴': 2}
    assert farm._commission_economy_reward(req, kind='weekly') > farm._commission_economy_reward(req, kind='daily')


def test_weekly_commission_balances_processed_levels() -> None:
    user = {'user_id': 'u-weekly-balance'}
    item = farm._weekly_commission_item(user, '2026-05-31')
    req = item.get('req') or {}
    levels = {int(farm.PROCESS_RECIPES[name]['level']) for name in req}
    assert levels == {1, 2, 3, 4, 5}, req
    assert len(req) == 5
    assert sum(int(v) for v in req.values()) >= 9
    assert user['npc_weekly_commission']['version'] == farm.WEEKLY_COMMISSION_VERSION


def test_logistics_reward_pool_tracks_selected_material_value() -> None:
    order = {'req': {'小麦': 180, '土豆': 150, '鲫鱼': 120, '螺丝': 70, '补给箱': 25}}
    material_value = farm._logistics_req_value(order)
    assert material_value > 5000
    assert farm._logistics_reward_pool(order) == max(farm.LOGISTICS_REWARD_POOL, int(round(material_value * farm.LOGISTICS_REWARD_VALUE_RATE)))


def test_raw_crop_commission_is_not_doubled_by_month_start() -> None:
    req = {'银叶白菜': 2, '黄金麦穗': 1}
    base_reward = farm._commission_economy_reward(req, kind='daily')
    user = {'skills': {'logistics': 20}}
    reward = farm._commission_reward(user, base_reward)
    assert base_reward == 166
    assert reward == 169

    original_today = farm._today
    try:
        farm._today = lambda: '2026-06-01'
        item = {'id': 'c1', 'npc': '高阶作物采购员', 'req': req, 'farm_coins': 82, 'done': False}
        line = farm._format_commission_line('u-commission-balance', user, item, 1, [])
        assert '农场币 169' in line
        assert '农场币 338' not in line
    finally:
        farm._today = original_today


if __name__ == '__main__':
    test_daily_commissions_include_material_and_energy_cost()
    test_saved_low_reward_commission_is_repriced_from_requirements()
    test_weekly_commission_uses_higher_processed_multiplier()
    test_weekly_commission_balances_processed_levels()
    test_logistics_reward_pool_tracks_selected_material_value()
    test_raw_crop_commission_is_not_doubled_by_month_start()
    print('OK: ironblood farm commission rebalance verified')
