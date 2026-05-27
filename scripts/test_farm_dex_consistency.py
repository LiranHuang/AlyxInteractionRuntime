#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import ironblood_farm


def _sample_user() -> dict:
    return {
        'name': 'DexTester',
        'stats': {},
        'dex': {
            '作物': {'小麦': 1, '玉米': 1},
            '变异作物': {'爆裂玉米': 1, '金芒小麦': 1},
            '加工品': {'军需面包': 1},
            '鱼类': {'鲫鱼': 1},
            '杂物': {'螺丝': 1},
        },
        'buildings': {'农场小屋': 0},
        'house': {'furniture': {}},
        'energy': 10,
        'energy_date': ironblood_farm._today(),
        'energy_updated_at': ironblood_farm.beijing_iso(),
        'farm_coins': 0,
        'fields': [],
        'permanent': {},
        'skills': {},
    }


def test_dex_reply_includes_all_counted_categories() -> None:
    user = _sample_user()
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        ironblood_farm.render_farm_inventory_template = lambda *_args, **_kwargs: ''
        reply = ironblood_farm._dex_reply(user)
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert '作物｜2' in reply
    assert '变异作物｜2' in reply
    assert '加工品｜1' in reply
    assert '鱼类｜1' in reply
    assert '杂物｜1' in reply
    assert '合计：7' in reply
    assert ironblood_farm._dex_total(user) == 7


def test_dex_reply_uses_inventory_template_three_by_ten_pages() -> None:
    user = _sample_user()
    user['dex'] = {'作物': {f'作物{i:02d}': 1 for i in range(35)}}
    captured = {}
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        def fake_render(title, rows, **kwargs):
            captured['title'] = title
            captured['rows'] = list(rows)
            captured['kwargs'] = dict(kwargs)
            return '/tmp/dex.jpg'
        ironblood_farm.render_farm_inventory_template = fake_render
        reply = ironblood_farm._dex_reply(user, '农场图鉴 2页')
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert reply == 'MEDIA:/tmp/dex.jpg'
    assert captured['title'] == '农场图鉴'
    assert captured['kwargs']['columns'] == 3
    assert len(captured['rows']) == 5
    assert '第 2/2 页' in captured['kwargs']['subtitle']
    assert '换页：农场图鉴 1页' in captured['kwargs']['footer']


def test_house_uses_same_dex_total_as_dex_reply() -> None:
    user = _sample_user()
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        ironblood_farm.render_farm_inventory_template = lambda *_args, **_kwargs: ''
        house = ironblood_farm._house_reply(user)
        dex = ironblood_farm._dex_reply(user)
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert '图鉴：已解锁 7 项' in house
    assert '合计：7' in dex


if __name__ == '__main__':
    test_dex_reply_includes_all_counted_categories()
    test_dex_reply_uses_inventory_template_three_by_ten_pages()
    test_house_uses_same_dex_total_as_dex_reply()
    print('OK: farm dex display consistency verified')
