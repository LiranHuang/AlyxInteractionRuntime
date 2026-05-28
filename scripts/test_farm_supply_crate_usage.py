#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import user_warehouse
from qq_agent_service.skills import ironblood_farm, item_usage


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


class DummyLock:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_supply_crate_is_global_usable_item() -> None:
    assert '补给箱' in ironblood_farm.usable_item_names()
    assert user_warehouse.item_label('farm:junk:补给箱') == '补给箱'
    desc = user_warehouse.item_description('farm:junk:补给箱')
    assert '可使用' in desc and '基础种子' in desc and '高级鱼饵' in desc


def test_supply_crate_loot_table_matches_requested_probabilities() -> None:
    weights = {str(row['kind']): int(row['weight']) for row in ironblood_farm.SUPPLY_CRATE_LOOT_TABLE}
    assert weights['basic_seed'] > weights['advanced_seed']
    assert weights['normal_bait'] > weights['advanced_bait']
    assert weights['basic_seed'] + weights['normal_bait'] > weights['advanced_seed'] + weights['processed_product'] + weights['advanced_bait']
    assert all(name.endswith('种子') for name in ironblood_farm.SUPPLY_CRATE_BASIC_SEEDS)
    assert all(name.endswith('种子') for name in ironblood_farm.SUPPLY_CRATE_ADVANCED_SEEDS)
    assert '普通鱼饵' in ironblood_farm.FISHING_BAITS
    assert '高级鱼饵' in ironblood_farm.FISHING_BAITS


def test_use_supply_crate_consumes_crate_and_adds_reward() -> None:
    state = {
        'version': 1,
        'users': {
            'u1': {
                'user_id': 'u1',
                'name': 'Tester',
                'fields': [],
                'farm_coins': 0,
                'energy': 5,
                'buffs': {},
                'stats': {},
                'starter_seeds_granted': True,
                'starter_seeds_remediated': True,
                'inventory_migrated_to_warehouse': True,
            }
        },
        'global': {},
    }
    saved: list[dict] = []
    calls: list[dict] = []

    def fake_apply(uid: str, *, adds=None, removes=None, source='', reason='', meta=None):
        calls.append({'uid': uid, 'adds': adds or {}, 'removes': removes or {}, 'source': source, 'reason': reason})
        return {}

    patches = [
        Patch(ironblood_farm, '_StateLock', DummyLock),
        Patch(ironblood_farm, '_load', lambda: state),
        Patch(ironblood_farm, '_save', lambda data: saved.append(data)),
        Patch(ironblood_farm, '_farm_warehouse_items', lambda *_args, **_kwargs: {}),
        Patch(ironblood_farm, 'warehouse_apply_changes', fake_apply),
        Patch(ironblood_farm, '_supply_crate_reward', lambda: ('小麦种子', 3, '基础种子')),
    ]
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
        reply = ironblood_farm.use_global_item('u1', '补给箱', 'Tester')

    assert reply == '已开启补给箱：获得基础种子 小麦种子×3。'
    assert calls == [{
        'uid': 'u1',
        'adds': {'farm:seed:小麦': 3},
        'removes': {'farm:junk:补给箱': 1},
        'source': 'use_supply_crate',
        'reason': 'use_supply_crate',
    }]
    assert saved and state['users']['u1']['stats']['supply_crates_opened'] == 1


def test_item_usage_routes_supply_crate_to_farm_usage() -> None:
    patches = [
        Patch(item_usage, 'is_feature_enabled', lambda _group_id, feature: feature == 'ironblood_farm'),
        Patch(ironblood_farm, 'use_global_item', lambda user_id, item, display_name='': f'used {item} by {user_id} as {display_name}'),
    ]
    with patches[0], patches[1]:
        result = item_usage.try_handle('使用道具 补给箱', {'user_id': 'u1', 'display_name': 'Tester', 'scene': 'group', 'group_id': 'g1'})
    assert result == {'handled': True, 'reply': 'used 补给箱 by u1 as Tester', 'mentions': ['u1'], 'action': 'use_item_farm'}


if __name__ == '__main__':
    test_supply_crate_is_global_usable_item()
    test_supply_crate_loot_table_matches_requested_probabilities()
    test_use_supply_crate_consumes_crate_and_adds_reward()
    test_item_usage_routes_supply_crate_to_farm_usage()
    print('OK: farm supply crate usage')
