#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import ironblood_farm


def test_buy_seed_alias_with_quantity() -> None:
    original_apply = ironblood_farm.warehouse_apply_changes
    captured = {}
    try:
        def fake_apply(_uid, *, adds=None, **_kwargs):
            captured.update(adds or {})
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply
        user = {'farm_coins': 100, 'permanent': {}, 'stats': {}, 'dex': {}}
        reply = ironblood_farm._buy('u1', user, '购买 玉米 3')
    finally:
        ironblood_farm.warehouse_apply_changes = original_apply
    assert '购买成功：玉米种子×3' in reply
    assert '获得 玉米种子×9' in reply
    assert 'MEDIA:' in reply and reply.endswith('shop_items/seed_corn.png')
    assert user['farm_coins'] == 64
    assert captured == {'farm:seed:玉米': 9}


def test_farm_buy_trigger_is_unified_to_buy_command() -> None:
    user = {'farm_coins': 100, 'permanent': {}, 'stats': {}, 'dex': {}}
    assert ironblood_farm._looks_like_farm_shop_purchase('购买 玉米 3') is True
    assert ironblood_farm._looks_like_farm_shop_purchase('农场购买 玉米 3') is False
    assert '没找到这个农场道具' in ironblood_farm._buy('u1', user, '农场购买 玉米 3')


def test_farm_sell_trigger_is_unified_to_sell_command() -> None:
    assert ironblood_farm._sell_request('出售 小麦 1') == ('小麦', 1, '')
    assert ironblood_farm._sell_request('农场出售 小麦 1') == ('农场出售 小麦', 1, '')
    assert ironblood_farm._sell_request('出售 精品') == ('精品', None, 'quality')
    assert ironblood_farm._sell_request('出售收成 极品') == ('极品', None, 'quality')
    assert ironblood_farm._sell_request('出售 作物') == ('', None, 'crop')
    assert ironblood_farm._sell_request('出售 渔获') == ('', None, 'fish')
    assert ironblood_farm._sell_request('出售 鱼获') == ('', None, 'fish')
    assert ironblood_farm._sell_request('出售 杂物') == ('', None, 'junk')


def test_process_with_quantity_uses_total_materials_and_energy() -> None:
    original_get = ironblood_farm.warehouse_get
    original_apply = ironblood_farm.warehouse_apply_changes
    captured = {'removes': {}, 'adds': {}}
    try:
        ironblood_farm.warehouse_get = lambda _uid: {
            'items': {
                'farm:crop:小麦': {'name': '小麦', 'category': '农场仓库', 'count': 10},
            }
        }
        def fake_apply(_uid, *, removes=None, adds=None, **_kwargs):
            captured['removes'].update(removes or {})
            captured['adds'].update(adds or {})
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply
        user = {'energy': 10, 'buildings': {'加工坊': 1}, 'skills': {}, 'stats': {}, 'dex': {}}
        reply = ironblood_farm._process_reply('u1', user, '农场加工 军需面包 5')
    finally:
        ironblood_farm.warehouse_get = original_get
        ironblood_farm.warehouse_apply_changes = original_apply
    assert '批量加工' in reply
    assert '完成 军需面包×5' in reply
    assert captured['removes'] == {'farm:crop:小麦': 10}
    assert captured['adds'] == {'farm:item:军需面包': 5}
    assert user['energy'] == 5
    assert user['stats']['process_actions'] == 5


def test_scarecrow_uses_high_value_progressive_price() -> None:
    user = {'farm_coins': 1000, 'permanent': {}, 'stats': {}, 'dex': {}}
    reply = ironblood_farm._buy('u1', user, '购买 稻草人 2')
    assert '购买成功：稻草人×2' in reply
    assert '-220 农场币' in reply
    assert '下一个 140 农场币' in reply
    assert 'MEDIA:' in reply and reply.endswith('shop_items/scarecrow.png')
    assert user['farm_coins'] == 780
    assert user['permanent']['稻草人'] == 2


def test_process_quantity_checks_total_materials_before_changing() -> None:
    original_get = ironblood_farm.warehouse_get
    original_apply = ironblood_farm.warehouse_apply_changes
    called = False
    try:
        ironblood_farm.warehouse_get = lambda _uid: {
            'items': {
                'farm:crop:小麦': {'name': '小麦', 'category': '农场仓库', 'count': 4},
            }
        }
        def fake_apply(*_args, **_kwargs):
            nonlocal called
            called = True
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply
        user = {'energy': 10, 'buildings': {'加工坊': 1}, 'skills': {}, 'stats': {}, 'dex': {}}
        reply = ironblood_farm._process_reply('u1', user, '加工 军需面包 5')
    finally:
        ironblood_farm.warehouse_get = original_get
        ironblood_farm.warehouse_apply_changes = original_apply
    assert '材料不足' in reply
    assert '小麦×6' in reply
    assert not called
    assert user['energy'] == 10


def test_quality_sell_can_remove_all_items_of_requested_quality() -> None:
    original_get = ironblood_farm.warehouse_get
    original_apply = ironblood_farm.warehouse_apply_changes
    removed = {}
    try:
        ironblood_farm.warehouse_get = lambda _uid: {
            'items': {
                'farm:cropq:精品:小麦': {'name': '精品小麦', 'category': '农场仓库', 'count': 2},
                'farm:fishq:精品:鲤鱼': {'name': '精品鲤鱼', 'category': '农场仓库', 'count': 1},
                'farm:fishq:精品:装甲鲟鱼': {'name': '精品装甲鲟鱼', 'category': '特殊仓库', 'count': 1},
                'farm:cropq:优质:玉米': {'name': '优质玉米', 'category': '农场仓库', 'count': 3},
                'farm:crop:玉米': {'name': '玉米', 'category': '农场仓库', 'count': 5},
            }
        }
        def fake_apply_changes(_uid, *, removes=None, **_kwargs):
            removed.update(removes or {})
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply_changes
        user = {'farm_coins': 0, 'stats': {}, 'dex': {}}
        reply = ironblood_farm._sell('test-user', user, '出售 精品')
    finally:
        ironblood_farm.warehouse_get = original_get
        ironblood_farm.warehouse_apply_changes = original_apply
    assert '出售成功' in reply
    assert '精品小麦×2' in reply
    assert '精品鲤鱼×1' in reply
    assert '精品装甲鲟鱼×1' in reply
    assert '优质玉米' not in reply
    assert removed == {
        'farm:cropq:精品:小麦': 2,
        'farm:fishq:精品:鲤鱼': 1,
        'farm:fishq:精品:装甲鲟鱼': 1,
    }
    assert user['farm_coins'] > 0


def test_spaced_fish_category_sell_removes_fish_items() -> None:
    original_get = ironblood_farm.warehouse_get
    original_apply = ironblood_farm.warehouse_apply_changes
    removed = {}
    try:
        ironblood_farm.warehouse_get = lambda _uid: {
            'items': {
                'farm:fish:鲫鱼': {'name': '鲫鱼', 'category': '农场仓库', 'count': 2},
                'farm:junk:螺丝': {'name': '螺丝', 'category': '农场仓库', 'count': 5},
            }
        }
        def fake_apply_changes(_uid, *, removes=None, **_kwargs):
            removed.update(removes or {})
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply_changes
        user = {'farm_coins': 0, 'stats': {}, 'dex': {}}
        reply = ironblood_farm._sell('test-user', user, '出售 鱼获')
    finally:
        ironblood_farm.warehouse_get = original_get
        ironblood_farm.warehouse_apply_changes = original_apply
    assert '出售成功' in reply
    assert '鲫鱼×2' in reply
    assert '螺丝' not in reply
    assert removed == {'farm:fish:鲫鱼': 2}
    assert user['farm_coins'] == 14


if __name__ == '__main__':
    test_buy_seed_alias_with_quantity()
    test_farm_buy_trigger_is_unified_to_buy_command()
    test_farm_sell_trigger_is_unified_to_sell_command()
    test_process_with_quantity_uses_total_materials_and_energy()
    test_scarecrow_uses_high_value_progressive_price()
    test_process_quantity_checks_total_materials_before_changing()
    test_quality_sell_can_remove_all_items_of_requested_quality()
    test_spaced_fish_category_sell_removes_fish_items()
    print('OK: farm operation quantities verified')
