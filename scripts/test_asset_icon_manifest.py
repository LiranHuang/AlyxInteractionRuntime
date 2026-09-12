#!/usr/bin/env python3
from __future__ import annotations

from plugins.economy import runtime_merit as merit_system


def main() -> None:
    sample_names = ['军需豆', '极品军需豆', '鲫鱼', '极品鲫鱼', '偷牛卡', '伟哥']
    for name in sample_names:
        assert merit_system._asset_icon_path(name), name
    old_get_wallet = merit_system.get_wallet
    old_get_warehouse = merit_system.get_warehouse
    old_render = merit_system.render_farm_inventory_template
    try:
        merit_system.get_wallet = lambda uid: {'available': 7, 'frozen': 1, 'lifetime_earned': 12, 'lifetime_spent': 5}
        merit_system.get_warehouse = lambda uid: {'items': {
            'farm:crop:军需豆': {'name': '军需豆', 'count': 2, 'category': '农场仓库'},
            'farm:fishq:极品:鲫鱼': {'name': '极品鲫鱼', 'count': 1, 'category': '农场仓库'},
            'niuniu:viagra': {'name': '伟哥', 'count': 1, 'category': '牛牛决斗'},
        }}
        captured = {}
        def fake_render(title, rows, **kwargs):
            captured['rows'] = list(rows)
            return '/tmp/assets-icons.jpg'
        merit_system.render_farm_inventory_template = fake_render
        reply = merit_system._fmt_assets('u-icons')
    finally:
        merit_system.get_wallet = old_get_wallet
        merit_system.get_warehouse = old_get_warehouse
        merit_system.render_farm_inventory_template = old_render
    assert reply == 'MEDIA:/tmp/assets-icons.jpg'
    assert captured['rows'] and all(row.get('icon') for row in captured['rows'])
    print('OK: asset icon manifest verified')


if __name__ == '__main__':
    main()
