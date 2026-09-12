#!/usr/bin/env python3
from __future__ import annotations

from plugins.economy import runtime_merit as merit_system


def main() -> None:
    old_get_wallet = merit_system.get_wallet
    old_get_warehouse = merit_system.get_warehouse
    old_render = merit_system.render_farm_inventory_template
    try:
        merit_system.get_wallet = lambda uid: {'available': 7, 'frozen': 1, 'lifetime_earned': 12, 'lifetime_spent': 5}
        merit_system.get_warehouse = lambda uid: {
            'items': {
                'farm:seed:玉米': {'name': '玉米种子', 'count': 3, 'category': '农场仓库'},
                'farm:crop:玉米': {'name': '玉米', 'count': 2, 'category': '农场仓库'},
                'farm:fishq:优质:鲫鱼': {'name': '优质鲫鱼', 'count': 1, 'category': '农场仓库'},
                'farm:item:战地炖菜': {'name': '战地炖菜', 'count': 1, 'category': '农场仓库'},
                'farm:item:自动照料卡': {'name': '自动照料卡', 'count': 1, 'category': '农场仓库'},
                'cat_feed:dried_fish': {'name': '小鱼干', 'count': 2, 'category': '猫娘道具'},
            }
        }
        captured = {}

        def fake_render(title, rows, **kwargs):
            captured['title'] = title
            captured['rows'] = list(rows)
            captured['kwargs'] = dict(kwargs)
            return '/tmp/assets.jpg'

        merit_system.render_farm_inventory_template = fake_render
        ret = merit_system.try_handle('我的资产', {'user_id': 'u1', 'group_id': 'g1', 'display_name': 'Alyx'})
    finally:
        merit_system.get_wallet = old_get_wallet
        merit_system.get_warehouse = old_get_warehouse
        merit_system.render_farm_inventory_template = old_render
    assert isinstance(ret, dict) and ret.get('handled')
    assert ret.get('reply') == 'MEDIA:/tmp/assets.jpg'
    assert captured['title'] == 'Alyx的资产'
    assert captured['kwargs']['columns'] == 3
    assert any(row['name'] == '玉米种子' and row['owned'] == '×3' and row.get('icon') for row in captured['rows'])
    assert any(row['name'] == '玉米' and row['desc'] == '铁血农场收成，可出售、加工或提交委托' for row in captured['rows'])
    assert any(row['name'] == '优质鲫鱼' and row['desc'] == '优质品质渔获，出售价值更高' for row in captured['rows'])
    assert any(row['name'] == '战地炖菜' and row['desc'] == '土豆与玉米炖成的热乎补给' for row in captured['rows'])
    assert any(row['name'] == '自动照料卡' and row['desc'] == '今日前 3 次种田不消耗行动力' for row in captured['rows'])
    assert all(not str(row.get('desc') or '').startswith('farm:') for row in captured['rows'])
    assert any(row['name'] == '小鱼干' and row['section'] == '猫娘道具' for row in captured['rows'])
    print('OK: asset inventory template verified')


if __name__ == '__main__':
    main()
