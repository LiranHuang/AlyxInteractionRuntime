#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from PIL import Image

from plugins.farm import runtime as ironblood_farm
from plugins.economy import runtime_merit as merit_system


def test_farm_coin_merges_into_farm_warehouse_block():
    text = merit_system._merge_farm_assets('【农场仓库】土豆×4\n【特殊仓库】炎夏鱼王×1', '农场币：5')
    assert '【铁血农场】' not in text
    assert text.startswith('【农场仓库】\n农场币：5\n土豆×4')
    assert '【特殊仓库】炎夏鱼王×1' in text


def test_farm_coin_uses_farm_warehouse_when_no_items():
    text = merit_system._merge_farm_assets('暂无道具', '农场币：5')
    assert text == '【农场仓库】\n农场币：5\n暂无道具'


def test_legacy_farm_label_is_normalized():
    text = merit_system._merge_farm_assets('【铁血农场】小麦×1', '农场币：2')
    assert text == '【农场仓库】\n农场币：2\n小麦×1'


def test_new_farm_crops_are_cataloged_in_farm_warehouse():
    from plugins.economy.state import user_warehouse

    expected = {
        'farm:seed:军需豆': '军需豆种子',
        'farm:crop:军需豆': '军需豆',
        'farm:cropq:优质:军需豆': '优质军需豆',
        'farm:cropq:精品:军需豆': '精品军需豆',
        'farm:item:铁血豆罐头': '铁血豆罐头',
        'farm:item:草莓果酱': '草莓果酱',
        'farm:item:南瓜派': '南瓜派',
        'farm:item:装甲鲟鱼排': '装甲鲟鱼排',
    }
    for item_id, label in expected.items():
        assert user_warehouse.item_category(item_id) == user_warehouse.FARM_CATEGORY
        assert user_warehouse.item_label(item_id) == label


def test_advanced_processed_recipes_scale_material_complexity_and_price():
    recipes = ironblood_farm.PROCESS_RECIPES
    names = list(recipes)
    assert names.index('丰收餐包') < names.index('辣椒炖鱼')
    assert names.index('丰收餐包') > names.index('铁血豆罐头')
    for name, recipe in recipes.items():
        level = int(recipe.get('level', 1) or 1)
        req = recipe.get('req') or {}
        if level == 4:
            assert len(req) >= 3, name
            assert ironblood_farm.PROCESSED_PRODUCTS[name] >= 120, name
        if level >= 5:
            assert len(req) >= 4, name
            assert ironblood_farm.PROCESSED_PRODUCTS[name] >= 230, name
    assert ironblood_farm.PROCESS_RECIPES['突击口粮']['req'] == {'军需饭团': 1, '铁血豆罐头': 1, '甜菜糖浆': 1, '辣椒炖鱼': 1}
    assert ironblood_farm.PROCESSED_PRODUCTS['突击口粮'] == 352


def test_processed_farm_item_icons_have_transparent_backgrounds():
    asset_dir = Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime' / 'assets' / 'farm' / 'asset_items'
    missing_alpha: list[str] = []
    opaque_corners: list[str] = []
    for path in sorted(asset_dir.glob('processed_*.png')):
        image = Image.open(path).convert('RGBA')
        width, height = image.size
        alpha = image.getchannel('A')
        corners = [image.getpixel((0, 0)), image.getpixel((width - 1, 0)), image.getpixel((0, height - 1)), image.getpixel((width - 1, height - 1))]
        if alpha.getextrema()[0] >= 10:
            missing_alpha.append(path.name)
        if any(pixel[3] > 10 for pixel in corners):
            opaque_corners.append(path.name)
    assert missing_alpha == []
    assert opaque_corners == []


if __name__ == '__main__':
    test_farm_coin_merges_into_farm_warehouse_block()
    test_farm_coin_uses_farm_warehouse_when_no_items()
    test_legacy_farm_label_is_normalized()
    test_new_farm_crops_are_cataloged_in_farm_warehouse()
    test_advanced_processed_recipes_scale_material_complexity_and_price()
    test_processed_farm_item_icons_have_transparent_backgrounds()
    print('ok')
