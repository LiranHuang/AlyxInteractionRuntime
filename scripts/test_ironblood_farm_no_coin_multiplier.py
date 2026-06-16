#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import ironblood_farm as farm


def test_month_start_festival_text_does_not_advertise_double_coin_rewards() -> None:
    text = farm._festival_for_date(farm.datetime.fromisoformat('2026-06-01'))
    assert '双倍' not in text
    assert '×2' not in text
    assert '倍数结算' in text


def test_sell_path_has_no_month_start_double_multiplier() -> None:
    original_get = farm.warehouse_get
    original_apply = farm.warehouse_apply_changes
    original_today = farm._today
    try:
        farm._today = lambda: '2026-06-01'
        farm.warehouse_get = lambda _uid: {'items': {'farm:crop:小麦': {'name': '小麦', 'category': '农场仓库', 'count': 1}}}
        farm.warehouse_apply_changes = lambda *_args, **_kwargs: {}
        user = {'farm_coins': 0, 'stats': {}, 'dex': {}}
        reply = farm._sell('u-no-double', user, '出售 小麦 1')
        assert '获得农场币 12' in reply
        assert '出货日' not in reply
        assert '×2' not in reply
        assert int(user['farm_coins']) == 12
    finally:
        farm.warehouse_get = original_get
        farm.warehouse_apply_changes = original_apply
        farm._today = original_today


if __name__ == '__main__':
    test_month_start_festival_text_does_not_advertise_double_coin_rewards()
    test_sell_path_has_no_month_start_double_multiplier()
    print('OK: ironblood farm coin multiplier removal verified')
