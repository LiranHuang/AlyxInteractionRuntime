from __future__ import annotations

from plugins.economy.state import user_warehouse


def test_fish_kings_and_rare_fish_are_special_warehouse_items():
    rare_names = ['铁血锦鲤', '装甲鲟鱼', '春潮鱼王', '炎夏鱼王', '秋汛鱼王', '寒渊鱼王']
    for name in rare_names:
        item_id = f'farm:fish:{name}'
        assert user_warehouse.item_label(item_id) == name
        assert user_warehouse.item_category(item_id) == '特殊仓库'


def test_normal_fish_stay_in_farm_category():
    for name in ['泥鳅', '鲫鱼', '鲤鱼', '青鱼', '鲈鱼', '黑鱼', '鳗鱼', '锦鲤', '虹鳟', '银鳞鱼', '军港鲶', '炮弹河豚', '夜光鳐', '蓝晶鲑']:
        assert user_warehouse.item_label(f'farm:fish:{name}') == name
        assert user_warehouse.item_category(f'farm:fish:{name}') == '农场仓库'
        assert user_warehouse.item_label(f'farm:fishq:优质:{name}') == f'优质{name}'
        assert user_warehouse.item_category(f'farm:fishq:优质:{name}') == '农场仓库'


def test_warehouse_catalog_covers_all_farm_fish_species():
    from plugins.farm import runtime as ironblood_farm

    farm_fish_names = {str(item['name']) for item in ironblood_farm.FISH} | set(ironblood_farm.FISH_KING_NAMES)
    assert farm_fish_names <= set(user_warehouse.FARM_FISH_NAMES)


def test_mutated_crops_are_special_warehouse_items():
    for name in ['金芒小麦', '爆裂玉米', '巨型南瓜', '水晶草莓', '月光稻', '装甲胡萝卜', '赤晶甜菜', '铁血军需豆']:
        assert user_warehouse.item_label(f'farm:cropm:{name}') == name
        assert user_warehouse.item_category(f'farm:cropm:{name}') == '特殊仓库'


def test_summary_orders_special_warehouse_after_farm_items():
    original_get = user_warehouse.get_warehouse
    try:
        user_warehouse.get_warehouse = lambda _user_id: {
            'items': {
                'farm:fish:春潮鱼王': {'count': 1},
                'farm:fish:鲫鱼': {'count': 2},
                'niuniu:guard': {'count': 1},
            }
        }
        text = user_warehouse.summary('test-user')
    finally:
        user_warehouse.get_warehouse = original_get
    assert '【牛牛决斗】护裆×1' in text
    assert '【农场仓库】鲫鱼×2' in text
    assert '【特殊仓库】春潮鱼王×1' in text
    assert text.index('【农场仓库】') < text.index('【特殊仓库】')


def test_farm_warehouse_items_includes_special_farm_items_only():
    from plugins.farm import runtime as ironblood_farm

    original_get = ironblood_farm.warehouse_get
    try:
        ironblood_farm.warehouse_get = lambda _user_id: {
            'items': {
                'farm:fish:春潮鱼王': {'name': '春潮鱼王', 'category': '特殊仓库', 'count': 1},
                'farm:cropm:爆裂玉米': {'name': '爆裂玉米', 'category': '特殊仓库', 'count': 1},
                'farm:fish:鲫鱼': {'name': '鲫鱼', 'category': '农场仓库', 'count': 2},
                'niuniu:guard': {'name': '护裆', 'category': '牛牛决斗', 'count': 3},
            }
        }
        regular_items = ironblood_farm._farm_warehouse_items('test-user')
        all_farm_items = ironblood_farm._farm_warehouse_items('test-user', include_special=True)
    finally:
        ironblood_farm.warehouse_get = original_get
    assert regular_items == {'鲫鱼': 2}
    assert all_farm_items == {'春潮鱼王': 1, '爆裂玉米': 1, '鲫鱼': 2}


def test_bare_sell_only_removes_regular_farm_warehouse_items():
    from plugins.farm import runtime as ironblood_farm

    original_get = ironblood_farm.warehouse_get
    original_apply_changes = ironblood_farm.warehouse_apply_changes
    removed = {}
    try:
        ironblood_farm.warehouse_get = lambda _user_id: {
            'items': {
                'farm:fish:春潮鱼王': {'name': '春潮鱼王', 'category': '特殊仓库', 'count': 1},
                'farm:fish:鲫鱼': {'name': '鲫鱼', 'category': '农场仓库', 'count': 2},
            }
        }
        def fake_apply_changes(_user_id, *, removes=None, **_kwargs):
            removed.update(removes or {})
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply_changes
        user = {'farm_coins': 0, 'stats': {}, 'dex': {}}
        reply = ironblood_farm._sell('test-user', user, '出售收成')
    finally:
        ironblood_farm.warehouse_get = original_get
        ironblood_farm.warehouse_apply_changes = original_apply_changes
    assert '出售成功' in reply
    assert '鲫鱼×2' in reply
    assert '春潮鱼王' not in reply
    assert removed == {'farm:fish:鲫鱼': 2}


def test_named_sell_can_remove_special_warehouse_farm_fish():
    from plugins.farm import runtime as ironblood_farm

    original_get = ironblood_farm.warehouse_get
    original_apply_changes = ironblood_farm.warehouse_apply_changes
    removed = {}
    try:
        ironblood_farm.warehouse_get = lambda _user_id: {
            'items': {
                'farm:fish:春潮鱼王': {'name': '春潮鱼王', 'category': '特殊仓库', 'count': 1},
            }
        }
        def fake_apply_changes(_user_id, *, removes=None, **_kwargs):
            removed.update(removes or {})
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply_changes
        user = {'farm_coins': 0, 'stats': {}, 'dex': {}}
        reply = ironblood_farm._sell('test-user', user, '出售 春潮鱼王 1')
    finally:
        ironblood_farm.warehouse_get = original_get
        ironblood_farm.warehouse_apply_changes = original_apply_changes
    assert '出售成功' in reply
    assert removed == {'farm:fish:春潮鱼王': 1}
    assert user['farm_coins'] > 0


def test_named_quality_sell_can_remove_special_warehouse_farm_fish():
    from plugins.farm import runtime as ironblood_farm

    original_get = ironblood_farm.warehouse_get
    original_apply_changes = ironblood_farm.warehouse_apply_changes
    removed = {}
    try:
        ironblood_farm.warehouse_get = lambda _user_id: {
            'items': {
                'farm:fishq:优质:装甲鲟鱼': {'name': '优质装甲鲟鱼', 'category': '特殊仓库', 'count': 1},
            }
        }
        def fake_apply_changes(_user_id, *, removes=None, **_kwargs):
            removed.update(removes or {})
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply_changes
        user = {'farm_coins': 0, 'stats': {}, 'dex': {}}
        reply = ironblood_farm._sell('test-user', user, '出售 优质装甲鲟鱼')
    finally:
        ironblood_farm.warehouse_get = original_get
        ironblood_farm.warehouse_apply_changes = original_apply_changes
    assert '出售成功' in reply
    assert '优质装甲鲟鱼×1' in reply
    assert removed == {'farm:fishq:优质:装甲鲟鱼': 1}
    assert user['farm_coins'] > 0


if __name__ == '__main__':
    test_fish_kings_and_rare_fish_are_special_warehouse_items()
    test_normal_fish_stay_in_farm_category()
    test_warehouse_catalog_covers_all_farm_fish_species()
    test_mutated_crops_are_special_warehouse_items()
    test_summary_orders_special_warehouse_after_farm_items()
    test_farm_warehouse_items_includes_special_farm_items_only()
    test_bare_sell_only_removes_regular_farm_warehouse_items()
    test_named_sell_can_remove_special_warehouse_farm_fish()
    test_named_quality_sell_can_remove_special_warehouse_farm_fish()
    print('OK: rare farm items classified into special warehouse and named selling works')
