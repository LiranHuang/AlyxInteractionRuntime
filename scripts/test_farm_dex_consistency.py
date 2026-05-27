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


def test_dex_orders_crops_and_fish_by_base_then_quality() -> None:
    user = _sample_user()
    user['dex'] = {
        '作物': {'精品玉米': 1, '优质小麦': 1, '玉米': 1, '极品小麦': 1, '小麦': 1, '土豆': 1},
        '鱼类': {'精品鲤鱼': 1, '极品鲫鱼': 1, '鲤鱼': 1, '优质鲫鱼': 1, '鲫鱼': 1, '春潮鱼王': 1},
    }
    rows = ironblood_farm._dex_names_by_kind(user)
    assert rows['作物'] == ['小麦', '优质小麦', '极品小麦', '土豆', '玉米', '精品玉米']
    assert rows['鱼类'] == ['鲫鱼', '优质鲫鱼', '极品鲫鱼', '鲤鱼', '精品鲤鱼', '春潮鱼王']


def test_dex_reply_sends_all_three_by_ten_pages_by_default() -> None:
    user = _sample_user()
    user['dex'] = {'作物': {f'作物{i:02d}': 1 for i in range(35)}}
    captured = {'calls': []}
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        def fake_render(title, rows, **kwargs):
            captured['title'] = title
            captured['rows'] = list(rows)
            captured['kwargs'] = dict(kwargs)
            captured['calls'].append({'title': title, 'rows': list(rows), 'kwargs': dict(kwargs)})
            return '/tmp/dex.jpg'
        ironblood_farm.render_farm_inventory_template = fake_render
        reply = ironblood_farm._dex_reply(user, '农场图鉴')
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert reply == 'MEDIA:/tmp/dex.jpg\nMEDIA:/tmp/dex.jpg'
    assert [len(call['rows']) for call in captured['calls']] == [30, 5]
    assert all(call['title'] == '农场图鉴' for call in captured['calls'])
    assert all(call['kwargs']['columns'] == 3 for call in captured['calls'])
    assert all(call['kwargs']['min_canvas_height'] == ironblood_farm.DEX_IMAGE_CANVAS_HEIGHT for call in captured['calls'])
    assert '第 1/2 页' in captured['calls'][0]['kwargs']['subtitle']
    assert '第 2/2 页' in captured['calls'][1]['kwargs']['subtitle']
    assert captured['calls'][1]['kwargs']['footer'] == '一次性已发送全部图鉴页'


def test_dex_reply_explicit_page_still_sends_one_page() -> None:
    user = _sample_user()
    user['dex'] = {'作物': {f'作物{i:02d}': 1 for i in range(35)}}
    calls = []
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        def fake_render(title, rows, **kwargs):
            calls.append({'title': title, 'rows': list(rows), 'kwargs': dict(kwargs)})
            return '/tmp/dex_page.jpg'
        ironblood_farm.render_farm_inventory_template = fake_render
        reply = ironblood_farm._dex_reply(user, '农场图鉴 2页')
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert reply == 'MEDIA:/tmp/dex_page.jpg'
    assert len(calls) == 1
    assert len(calls[0]['rows']) == 5
    assert '第 2/2 页' in calls[0]['kwargs']['subtitle']
    assert calls[0]['kwargs']['min_canvas_height'] == ironblood_farm.DEX_IMAGE_CANVAS_HEIGHT


def test_dex_rendered_pages_share_same_resolution() -> None:
    from PIL import Image

    user = _sample_user()
    user['dex'] = {'作物': {f'作物{i:02d}': 1 for i in range(35)}}
    reply = ironblood_farm._dex_reply(user, '农场图鉴')
    paths = [line.replace('MEDIA:', '', 1) for line in reply.splitlines() if line.startswith('MEDIA:')]
    assert len(paths) == 2
    sizes = []
    for path in paths:
        with Image.open(path) as img:
            sizes.append(img.size)
    assert sizes == [(960, ironblood_farm.DEX_IMAGE_CANVAS_HEIGHT), (960, ironblood_farm.DEX_IMAGE_CANVAS_HEIGHT)]
    assert ironblood_farm.DEX_IMAGE_CANVAS_HEIGHT == 1400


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
    test_dex_orders_crops_and_fish_by_base_then_quality()
    test_dex_reply_sends_all_three_by_ten_pages_by_default()
    test_dex_reply_explicit_page_still_sends_one_page()
    test_dex_rendered_pages_share_same_resolution()
    test_house_uses_same_dex_total_as_dex_reply()
    print('OK: farm dex display consistency verified')
