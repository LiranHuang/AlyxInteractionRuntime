#!/usr/bin/env python3
from __future__ import annotations

import json

from qq_agent_service.skills import ironblood_farm as farm


def run() -> dict:
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, fn):
        try:
            fn()
            out['tests_passed'] += 1
        except Exception as exc:
            out['tests_failed'] += 1
            out['failed_tests'].append({'name': name, 'error': str(exc)})

    def recipe_inputs() -> set[str]:
        items: set[str] = set()
        for recipe in farm.PROCESS_RECIPES.values():
            items.update(str(k) for k in dict(recipe.get('req') or {}))
        return items

    def commission_inputs() -> set[str]:
        items: set[str] = set()
        for npc in farm.NPCS:
            items.update(str(k) for k in dict(npc.get('req') or {}))
        return items

    def t_all_crops_and_fish_have_secondary_use():
        secondary = recipe_inputs() | commission_inputs()
        raw_items = {str(x['name']) for x in farm.CROPS + farm.FISH}
        missing = sorted(raw_items - secondary)
        assert not missing, f'raw farm items without recipe/commission use: {missing}'

    def t_new_processed_products_are_commission_eligible():
        commissioned = commission_inputs()
        expected = {
            '南瓜派', '辣椒炖鱼', '银叶菜卷', '黄金麦穗饼',
            '泥鳅豆腐汤', '青鱼饭盒', '黑鱼煲', '鳗鱼饭', '虹鳟沙拉',
            '银鳞鱼排', '军港鲶锅', '河豚刺身', '夜光鳐烧', '蓝晶鲑排',
            '铁血锦鲤宴', '装甲鲟鱼排',
        }
        missing = sorted(expected - set(farm.PROCESSED_PRODUCTS))
        assert not missing, f'processed products missing values: {missing}'
        missing_commissions = sorted((expected - {'泥鳅豆腐汤'}) - commissioned)
        assert not missing_commissions, f'processed products missing commission use: {missing_commissions}'

    def t_process_recipes_are_valid_known_items():
        known_inputs = {str(x['name']) for x in farm.CROPS + farm.FISH} | set(farm.PROCESSED_PRODUCTS) | set(farm.FISH_KING_NAMES)
        bad: list[str] = []
        for name, recipe in farm.PROCESS_RECIPES.items():
            if name not in farm.PROCESSED_PRODUCTS:
                bad.append(f'{name}: output product has no value')
            for item in dict(recipe.get('req') or {}):
                if str(item) not in known_inputs:
                    bad.append(f'{name}: unknown input {item}')
            for item in dict(recipe.get('out') or {}):
                if str(item) not in farm.PROCESSED_PRODUCTS:
                    bad.append(f'{name}: unknown output {item}')
        assert not bad, '; '.join(bad)

    test_case('all_crops_and_fish_have_secondary_use', t_all_crops_and_fish_have_secondary_use)
    test_case('new_processed_products_are_commission_eligible', t_new_processed_products_are_commission_eligible)
    test_case('process_recipes_are_valid_known_items', t_process_recipes_are_valid_known_items)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
