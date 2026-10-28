#!/usr/bin/env python3
from __future__ import annotations

from plugins.economy.state import user_warehouse
from plugins.farm import runtime as ironblood_farm
from plugins.economy import runtime_item_usage as item_usage
from plugins.non_at_business import runtime as non_at_group_commands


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
    ctx = {'user_id': 'u1', 'display_name': 'Tester', 'scene': 'group', 'group_id': 'g1'}
    with patches[0], patches[1]:
        result = item_usage.try_handle('使用道具 补给箱', ctx)
        alias_result = item_usage.try_handle('使用 补给箱', ctx)
        compact_alias_result = item_usage.try_handle('使用补给箱', ctx)
        colon_alias_result = item_usage.try_handle('使用：补给箱', ctx)
        unrelated_result = item_usage.try_handle('使用方法是什么', ctx)
    expected = {'handled': True, 'reply': 'used 补给箱 by u1 as Tester', 'mentions': ['u1'], 'action': 'use_item_farm'}
    assert result == expected
    assert alias_result == expected
    assert compact_alias_result == expected
    assert colon_alias_result == expected
    assert unrelated_result is None


def test_item_usage_routes_targeted_lock_card_to_niuniu_usage() -> None:
    calls: list[tuple[str, str, str, str, str, str]] = []

    def fake_use_item(group_id: str, user_id: str, name: str, item: str, *, target_id: str = '', target_name: str = '') -> str:
        calls.append((group_id, user_id, name, item, target_id, target_name))
        return f'niuniu {item} -> {target_id}'

    ctx = {
        'user_id': 'u1',
        'display_name': 'Tester',
        'scene': 'group',
        'group_id': 'g1',
        'message_segments': [
            {'type': 'text', 'data': {'text': '使用 锁牛卡'}},
            {'type': 'at', 'data': {'qq': '2105272244', 'name': '总部团副 ICECAY 最好的py冰冰人总部'}},
        ],
    }
    patches = [
        Patch(item_usage, 'is_feature_enabled', lambda _group_id, feature: feature == 'niuniu_duel'),
        Patch(item_usage.niuniu_duel, 'is_feature_enabled', lambda _group_id, feature: feature == 'niuniu_duel'),
        Patch(item_usage.niuniu_duel, '_use_item_reply', fake_use_item),
        Patch(item_usage.niuniu_duel, '_resolve_group_member_display_name', lambda _group_id, _target_id, fallback='': fallback),
    ]
    with patches[0], patches[1], patches[2], patches[3]:
        result = item_usage.try_handle('使用 锁牛卡@2105272244', ctx)
    assert result is not None
    assert result['handled'] is True
    assert result['action'] == 'use_item_niuniu'
    assert result['reply'] == 'niuniu 锁牛卡 -> 2105272244'
    assert calls == [('g1', 'u1', 'Tester', '锁牛卡', '2105272244', '总部团副 ICECAY 最好的py冰冰人总部')]


def test_item_usage_batches_repeatable_farm_items_with_count_suffix() -> None:
    calls: list[tuple[str, str, str]] = []

    def fake_use(user_id: str, item: str, display_name: str = '') -> str:
        calls.append((user_id, item, display_name))
        return f'opened {item} #{len(calls)}'

    patches = [
        Patch(item_usage, 'is_feature_enabled', lambda _group_id, feature: feature == 'ironblood_farm'),
        Patch(ironblood_farm, 'use_global_item', fake_use),
    ]
    ctx = {'user_id': 'u1', 'display_name': 'Tester', 'scene': 'group', 'group_id': 'g1'}
    with patches[0], patches[1]:
        result = item_usage.try_handle('使用 补给箱 5', ctx)
    assert calls == [('u1', '补给箱', 'Tester')] * 5
    assert result is not None
    assert result['handled'] is True
    assert result['action'] == 'use_item_farm'
    assert result['reply'].startswith('批量使用 补给箱：已处理 5/5')
    assert 'opened 补给箱 #1' in result['reply']
    assert 'opened 补给箱 #5' in result['reply']


def test_energy_drink_daily_use_limit_reuses_auto_care_style_date_counter() -> None:
    state = {
        'version': 1,
        'users': {
            'u1': {
                'user_id': 'u1',
                'name': 'Tester',
                'fields': [],
                'farm_coins': 0,
                'energy': 0,
                'energy_date': ironblood_farm._today(),
                'energy_updated_at': ironblood_farm.beijing_now().isoformat(timespec='seconds'),
                'buffs': {},
                'stats': {},
                'starter_seeds_granted': True,
                'starter_seeds_remediated': True,
                'inventory_migrated_to_warehouse': True,
            }
        },
        'global': {},
    }
    removals: list[dict[str, int]] = []

    def fake_apply(uid: str, *, adds=None, removes=None, source='', reason='', meta=None):
        removals.append(removes or {})
        return {}

    patches = [
        Patch(ironblood_farm, '_StateLock', DummyLock),
        Patch(ironblood_farm, '_load', lambda: state),
        Patch(ironblood_farm, '_save', lambda _data: None),
        Patch(ironblood_farm, 'warehouse_apply_changes', fake_apply),
    ]
    with patches[0], patches[1], patches[2], patches[3]:
        for _ in range(10):
            reply = ironblood_farm.use_global_item('u1', '活力饮料', 'Tester')
            assert '已使用活力饮料' in str(reply)
            state['users']['u1']['energy'] = 0
        blocked = ironblood_farm.use_global_item('u1', '活力饮料', 'Tester')
    assert len(removals) == 10
    assert state['users']['u1']['buffs']['energy_drink_date'] == ironblood_farm._today()
    assert state['users']['u1']['buffs']['energy_drink_uses'] == 10
    assert blocked == '活力饮料今天已经使用 10 次了喵，明天再喝。'


def test_non_at_route_accepts_short_use_alias() -> None:
    patches = [
        Patch(item_usage, 'is_feature_enabled', lambda _group_id, feature: feature == 'ironblood_farm'),
        Patch(ironblood_farm, 'use_global_item', lambda user_id, item, display_name='': f'used {item} by {user_id} as {display_name}'),
    ]
    ctx = {'user_id': 'u1', 'display_name': 'Tester', 'scene': 'group', 'group_id': 'g1'}
    with patches[0], patches[1]:
        routed = non_at_group_commands.route('使用 高级鱼饵', ctx)
    assert routed is not None
    assert routed['handled'] is True
    assert routed['non_at_handler'] == 'item_usage'
    assert routed['source'] == 'item_usage_non_at'
    assert routed['reply'] == 'used 高级鱼饵 by u1 as Tester'


if __name__ == '__main__':
    test_supply_crate_is_global_usable_item()
    test_supply_crate_loot_table_matches_requested_probabilities()
    test_use_supply_crate_consumes_crate_and_adds_reward()
    test_item_usage_routes_supply_crate_to_farm_usage()
    test_item_usage_routes_targeted_lock_card_to_niuniu_usage()
    test_item_usage_batches_repeatable_farm_items_with_count_suffix()
    test_energy_drink_daily_use_limit_reuses_auto_care_style_date_counter()
    test_non_at_route_accepts_short_use_alias()
    print('OK: farm supply crate usage')
