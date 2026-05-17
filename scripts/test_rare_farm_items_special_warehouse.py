from __future__ import annotations

from qq_agent_service.app import user_warehouse


def test_fish_kings_and_rare_fish_are_special_warehouse_items():
    rare_names = ['铁血锦鲤', '装甲鲟鱼', '春潮鱼王', '炎夏鱼王', '秋汛鱼王', '寒渊鱼王']
    for name in rare_names:
        item_id = f'farm:fish:{name}'
        assert user_warehouse.item_label(item_id) == name
        assert user_warehouse.item_category(item_id) == '特殊仓库'


def test_normal_fish_stay_in_farm_category():
    for name in ['鲫鱼', '鲤鱼', '鲈鱼', '鳗鱼', '锦鲤', '银鳞鱼']:
        assert user_warehouse.item_category(f'farm:fish:{name}') == '铁血农场'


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
    assert '【铁血农场】鲫鱼×2' in text
    assert '【特殊仓库】春潮鱼王×1' in text
    assert text.index('【铁血农场】') < text.index('【特殊仓库】')


if __name__ == '__main__':
    test_fish_kings_and_rare_fish_are_special_warehouse_items()
    test_normal_fish_stay_in_farm_category()
    test_summary_orders_special_warehouse_after_farm_items()
    print('OK: rare farm items classified into special warehouse')
