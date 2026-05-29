#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from qq_agent_service.skills import ironblood_farm

_ORIGINAL_FISHING_SCENE_HUD_REPLY = ironblood_farm._fishing_scene_hud_reply

def _text_fishing_scene_hud(_uid, _user, _spot, lines, *, equipment_lines=None, catch_panel=None):
    extra = []
    if isinstance(catch_panel, dict):
        extra.extend([catch_panel.get('title', ''), catch_panel.get('subtitle', '')])
        extra.extend(catch_panel.get('lines') or [])
    extra.extend(equipment_lines or [])
    extra.extend(lines or [])
    return '\n'.join(str(x) for x in extra if str(x).strip())

ironblood_farm._fishing_scene_hud_reply = _text_fishing_scene_hud


class FixedRandom:
    def random(self):
        return 0.5

    def choices(self, population, weights=None, k=1):
        return [population[0]]

    def choice(self, seq):
        return list(seq)[0]

    def uniform(self, lo, hi):
        return float(lo)

    def randint(self, lo, hi):
        return int(lo)


class SequenceRandom(FixedRandom):
    def __init__(self, values):
        self.values = list(values)

    def random(self):
        if self.values:
            return float(self.values.pop(0))
        return 0.5


class NoEmptyRandom(FixedRandom):
    def random(self):
        return 0.95


def test_fishing_v2_uses_spot_bait_and_records_size() -> None:
    original_apply = ironblood_farm.warehouse_apply_changes
    original_count = ironblood_farm._warehouse_count
    original_random = ironblood_farm.random.SystemRandom
    calls = {'removes': [], 'adds': []}
    try:
        def fake_apply(_uid, *, removes=None, adds=None, **_kwargs):
            if removes:
                calls['removes'].append(dict(removes))
            if adds:
                calls['adds'].append(dict(adds))
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply
        ironblood_farm._warehouse_count = lambda _uid, name: 1 if name == '夜光鱼饵' else 0
        ironblood_farm.random.SystemRandom = lambda: FixedRandom()
        user = {
            'energy': 10,
            'energy_date': ironblood_farm._today(),
            'energy_updated_at': ironblood_farm.beijing_iso(),
            'buildings': {'鱼塘': 3},
            'permanent': {'fishing_rod_level': 2},
            'skills': {'fishing': 999},
            'stats': {},
            'dex': {},
            'buffs': {},
        }
        reply = ironblood_farm._fish('u1', user, '钓鱼 深水区 夜光鱼饵', {})
    finally:
        ironblood_farm.warehouse_apply_changes = original_apply
        ironblood_farm._warehouse_count = original_count
        ironblood_farm.random.SystemRandom = original_random
    assert '鱼竿：铁制鱼竿' in reply
    assert '鱼饵：夜光鱼饵' in reply
    assert '尺寸：' in reply
    assert calls['removes'] == [{'farm:item:夜光鱼饵': 1}]
    assert '夜光鱼饵' in reply
    assert '剩余 9/10 次' in reply
    assert '鱼饵效果：' not in reply
    assert user['buffs']['bait_ready'] == '夜光鱼饵'
    assert user['buffs']['bait_uses_left'] == 9
    assert calls['adds'], 'fish/junk catch should be added to warehouse'
    assert user['fishing_records'], 'fish size record should be persisted in farm state'
    assert int(user['stats']['max_fish_size_cm']) > 0
    assert user['fishing_daily']['date'] == ironblood_farm._today()
    assert int(user['fishing_daily']['max_size_cm']) > 0



def test_fishing_events_are_spot_specific() -> None:
    original_apply = ironblood_farm.warehouse_apply_changes
    original_random = ironblood_farm.random.SystemRandom
    try:
        ironblood_farm.warehouse_apply_changes = lambda *_args, **_kwargs: {}
        ironblood_farm.random.SystemRandom = lambda: NoEmptyRandom()
        expected = {
            '池塘': '池塘边的浮萍轻轻分开',
            '河湾': '河湾回流轻轻打转',
            '废弃码头': '废弃码头的木桩晃了一下',
            '深水区': '深水区的浮漂猛地一顿',
        }
        for spot, phrase in expected.items():
            user = {
                'energy': 10,
                'energy_date': ironblood_farm._today(),
                'energy_updated_at': ironblood_farm.beijing_iso(),
                'buildings': {'鱼塘': 3},
                'permanent': {'fishing_rod_level': 2},
                'skills': {'fishing': 999},
                'stats': {},
                'dex': {},
                'buffs': {},
            }
            reply = ironblood_farm._fish('u1', user, f'钓鱼 {spot}', {})
            assert phrase in reply
            assert phrase in reply
    finally:
        ironblood_farm.warehouse_apply_changes = original_apply
        ironblood_farm.random.SystemRandom = original_random


def test_fish_reply_uses_scene_hud_media_path() -> None:
    original_apply = ironblood_farm.warehouse_apply_changes
    original_count = ironblood_farm._warehouse_count
    original_random = ironblood_farm.random.SystemRandom
    original_hud = ironblood_farm._fishing_scene_hud_reply
    try:
        ironblood_farm.warehouse_apply_changes = lambda *_args, **_kwargs: {}
        ironblood_farm._warehouse_count = lambda *_uid, _name: 0
        ironblood_farm.random.SystemRandom = lambda: NoEmptyRandom()
        ironblood_farm._fishing_scene_hud_reply = _ORIGINAL_FISHING_SCENE_HUD_REPLY
        user = {'energy': 10, 'energy_date': ironblood_farm._today(), 'energy_updated_at': ironblood_farm.beijing_iso(), 'buildings': {'鱼塘': 3}, 'permanent': {'fishing_rod_level': 1}, 'skills': {'fishing': 999}, 'stats': {}, 'dex': {}, 'buffs': {}}
        reply = ironblood_farm._fish('u1', user, '钓鱼 河湾', {})
    finally:
        ironblood_farm.warehouse_apply_changes = original_apply
        ironblood_farm._warehouse_count = original_count
        ironblood_farm.random.SystemRandom = original_random
        ironblood_farm._fishing_scene_hud_reply = original_hud
    assert reply.startswith('MEDIA:')
    assert '河湾' not in reply.replace('MEDIA:', '')

def test_farm_tv_renders_weather_broadcast_media() -> None:
    reply = ironblood_farm._farm_tv()
    assert reply.startswith('MEDIA:')
    assert Path(reply.replace('MEDIA:', '')).exists()


def test_farm_commands_accept_trailing_sentence_punctuation() -> None:
    ctx = {'user_id': 'period-command-user', 'scene': 'group', 'group_id': '321734968', 'nickname': '句号测试'}
    original_render_selection = ironblood_farm._farm_selection_reply
    try:
        ironblood_farm._farm_selection_reply = lambda: 'SELECT_TERRAIN'
        for command in ('我的农场。', '钓鱼。', '农场天气。'):
            result = ironblood_farm.try_handle(command, ctx)
            assert result is not None, command
            assert result['handled'] is True
            assert result['action'] == 'ironblood_farm'
    finally:
        ironblood_farm._farm_selection_reply = original_render_selection

def test_rainstorm_deep_spot_fishing_costs_one_energy() -> None:
    original_apply = ironblood_farm.warehouse_apply_changes
    original_random = ironblood_farm.random.SystemRandom
    original_weather = ironblood_farm._weather
    try:
        ironblood_farm.warehouse_apply_changes = lambda *_args, **_kwargs: {}
        ironblood_farm.random.SystemRandom = lambda: NoEmptyRandom()
        ironblood_farm._weather = lambda _date: ('暴雨', '鱼更活跃，田里有点泥。', 0, 1)
        user = {
            'energy': 1,
            'energy_date': ironblood_farm._today(),
            'energy_updated_at': ironblood_farm.beijing_iso(),
            'buildings': {'鱼塘': 3},
            'permanent': {'fishing_rod_level': 2},
            'skills': {'fishing': 999},
            'stats': {},
            'dex': {},
            'buffs': {},
        }
        reply = ironblood_farm._fish('u1', user, '钓鱼 深水区', {})
    finally:
        ironblood_farm.warehouse_apply_changes = original_apply
        ironblood_farm.random.SystemRandom = original_random
        ironblood_farm._weather = original_weather
    assert '行动力不足' not in reply
    assert '消耗 1' not in reply
    assert '行动力：' not in reply
    assert int(user['energy']) == 0


def test_fishing_spot_unlock_and_rod_upgrade_only() -> None:
    user = {'buildings': {}, 'skills': {'fishing': 0}, 'permanent': {}, 'stats': {}, 'dex': {}}
    reply = ironblood_farm._fish('u1', {**user, 'energy': 10, 'energy_date': ironblood_farm._today(), 'energy_updated_at': ironblood_farm.beijing_iso(), 'buffs': {}}, '钓鱼 深水区')
    assert '需要钓鱼Lv10后解锁' in reply
    assert '钓点' in ironblood_farm._fishing_spots_reply(user)
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        ironblood_farm.render_farm_inventory_template = lambda *_args, **_kwargs: ''
        shop = ironblood_farm._fishing_shop(user)
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert '竹制鱼竿' in shop
    assert '鱼竿路线' not in shop


def test_fishing_reply_shows_other_unlocked_spots() -> None:
    original_apply = ironblood_farm.warehouse_apply_changes
    original_random = ironblood_farm.random.SystemRandom
    try:
        ironblood_farm.warehouse_apply_changes = lambda *_args, **_kwargs: {}
        ironblood_farm.random.SystemRandom = lambda: FixedRandom()
        user = {
            'energy': 10,
            'energy_date': ironblood_farm._today(),
            'energy_updated_at': ironblood_farm.beijing_iso(),
            'buildings': {'鱼塘': 1},
            'permanent': {'fishing_rod_level': 1},
            'skills': {'fishing': 100},
            'stats': {},
            'dex': {},
            'buffs': {},
        }
        reply = ironblood_farm._fish('u1', user, '钓鱼 池塘', {})
    finally:
        ironblood_farm.warehouse_apply_changes = original_apply
        ironblood_farm.random.SystemRandom = original_random
    assert '其他钓点：河湾。发送“钓鱼 钓点名”切换。' not in reply

    beginner = {'skills': {'fishing': 0}, 'buildings': {}, 'stats': {}, 'dex': {}}
    assert ironblood_farm._other_fishing_spots_hint(beginner, '池塘', 0) == '其他钓点：暂无，发送“钓点”查看解锁条件。'




def test_fishing_bait_one_item_covers_ten_attempts() -> None:
    original_apply = ironblood_farm.warehouse_apply_changes
    original_count = ironblood_farm._warehouse_count
    original_random = ironblood_farm.random.SystemRandom
    calls = {'removes': [], 'adds': []}
    try:
        def fake_apply(_uid, *, removes=None, adds=None, **_kwargs):
            if removes:
                calls['removes'].append(dict(removes))
            if adds:
                calls['adds'].append(dict(adds))
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply
        ironblood_farm._warehouse_count = lambda _uid, name: 1 if name == '高级鱼饵' else 0
        ironblood_farm.random.SystemRandom = lambda: FixedRandom()
        user = {
            'energy': 20,
            'energy_date': ironblood_farm._today(),
            'energy_updated_at': ironblood_farm.beijing_iso(),
            'buildings': {'鱼塘': 3},
            'permanent': {'fishing_rod_level': 2},
            'skills': {'fishing': 999},
            'stats': {},
            'dex': {},
            'buffs': {},
        }
        first = ironblood_farm._fish('u1', user, '钓鱼 池塘 高级鱼饵', {})
        second = ironblood_farm._fish('u1', user, '钓鱼 池塘', {})
        for _ in range(8):
            last = ironblood_farm._fish('u1', user, '钓鱼 池塘', {})
    finally:
        ironblood_farm.warehouse_apply_changes = original_apply
        ironblood_farm._warehouse_count = original_count
        ironblood_farm.random.SystemRandom = original_random
    assert calls['removes'] == [{'farm:item:高级鱼饵': 1}]
    assert '高级鱼饵' in first and '剩余 9/10 次' in first and '鱼饵效果：' not in first
    assert '高级鱼饵' in second and '剩余 8/10 次' in second and '鱼饵效果：' not in second
    assert '高级鱼饵' in last and '剩余 0/10 次' in last and '鱼饵效果：' not in last
    assert 'bait_ready' not in user['buffs']
    assert 'bait_uses_left' not in user['buffs']


def test_use_global_fishing_bait_sets_ten_use_buff() -> None:
    original_apply = ironblood_farm.warehouse_apply_changes
    try:
        ironblood_farm.warehouse_apply_changes = lambda *_args, **_kwargs: {}
        user = {'buffs': {}}
        ironblood_farm._activate_fishing_bait(user, '普通鱼饵')
        assert user['buffs']['bait_ready'] == '普通鱼饵'
        assert user['buffs']['bait_uses_left'] == 10
    finally:
        ironblood_farm.warehouse_apply_changes = original_apply

def test_fishing_rod_upgrade_cap_extends_to_fish_king_rod() -> None:
    user = {'farm_coins': 2000, 'permanent': {'fishing_rod_level': 4}, 'stats': {}, 'dex': {}}
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        ironblood_farm.render_farm_inventory_template = lambda *_args, **_kwargs: ''
        shop = ironblood_farm._fishing_shop(user)
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert '金色鱼竿' in shop
    assert '钓竿Lv5/8' in shop
    reply = ironblood_farm._buy('u1', user, '购买 金色鱼竿')
    assert '钓竿升级成功：金色鱼竿 Lv5/8' in reply
    assert user['permanent']['fishing_rod_level'] == 5

    maxed = {'farm_coins': 2000, 'permanent': {'fishing_rod_level': 8}, 'stats': {}, 'dex': {}}
    assert ironblood_farm._next_fishing_rod(maxed) is None
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        ironblood_farm.render_farm_inventory_template = lambda *_args, **_kwargs: ''
        max_shop = ironblood_farm._fishing_shop(maxed)
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert '当前钓竿：Lv8/8｜铁血鱼王竿' in max_shop

def test_shop_splits_agriculture_and_fishing_goods() -> None:
    user = {'permanent': {}, 'stats': {}, 'dex': {}}
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        ironblood_farm.render_farm_inventory_template = lambda *_args, **_kwargs: ''
        farm_shop = ironblood_farm._shop(user)
        fishing_shop = ironblood_farm._fishing_shop(user)
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert '小麦种子' not in farm_shop
    assert '农场作物' in farm_shop
    assert '丰收肥料' in farm_shop
    assert '普通鱼饵' not in farm_shop
    assert '竹制鱼竿' not in farm_shop
    assert '普通鱼饵' in fishing_shop
    assert '普通鱼饵｜10 农场币' in fishing_shop
    assert '高级鱼饵｜40 农场币' in fishing_shop
    assert '夜光鱼饵｜100 农场币' in fishing_shop
    assert '军需鱼饵｜70 农场币' in fishing_shop
    assert '竹制鱼竿' in fishing_shop
    assert '小麦种子' not in fishing_shop



def test_furniture_shop_uses_inventory_template_with_icons() -> None:
    captured = {}
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        def fake_render(title, rows, **kwargs):
            captured['title'] = title
            captured['rows'] = list(rows)
            captured['kwargs'] = dict(kwargs)
            return '/tmp/furniture_shop.jpg'
        ironblood_farm.render_farm_inventory_template = fake_render
        reply = ironblood_farm._furniture_shop()
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert reply == 'MEDIA:/tmp/furniture_shop.jpg'
    assert captured['title'] == '农场家具｜农场币'
    assert any(row['name'] == '简易木桌' and row.get('icon') for row in captured['rows'])
    assert any(row['section'] == '床铺' for row in captured['rows'])


def test_farm_shop_uses_inventory_template_with_icons() -> None:
    captured = {}
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        def fake_render(title, rows, **kwargs):
            captured['title'] = title
            captured['rows'] = list(rows)
            captured['kwargs'] = dict(kwargs)
            return '/tmp/farm_shop.jpg'
        ironblood_farm.render_farm_inventory_template = fake_render
        reply = ironblood_farm._shop({'permanent': {}, 'stats': {}, 'dex': {}})
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert reply == 'MEDIA:/tmp/farm_shop.jpg'
    assert captured['title'] == '农场商店｜农业/农场币'
    assert any(row['name'] == '丰收肥料' and row.get('icon') for row in captured['rows'])
    assert all(row['name'] not in ironblood_farm.FISHING_SHOP_ITEM_NAMES for row in captured['rows'])


def test_no_bait_fishing_has_lower_fish_probability() -> None:
    user = {'buildings': {}, 'permanent': {}, 'skills': {'fishing': 0}, 'stats': {}, 'dex': {}}
    spot = ironblood_farm.FISHING_SPOTS['池塘']
    no_bait_junk = max(0.03, min(0.35, 0.22 + float(spot.get('junk_delta') or 0.0)))
    no_bait_junk = min(0.55, no_bait_junk + ironblood_farm.NO_BAIT_JUNK_RATE_PENALTY)
    normal_bait = ironblood_farm.FISHING_BAITS['普通鱼饵']
    bait_bonus = int(normal_bait.get('bonus') or 0)
    bait_junk = max(0.03, min(0.35, 0.22 - bait_bonus * 0.025 + float(spot.get('junk_delta') or 0.0) + float(normal_bait.get('junk_delta') or 0.0)))
    assert round(no_bait_junk, 2) == 0.34
    assert round(1 - no_bait_junk, 2) == 0.66
    assert round(1 - bait_junk, 3) == 0.825


def _fishing_fixture_sell_value(name: str) -> int:
    base_values = {str(item['name']): int(item['value']) for item in ironblood_farm.FISH + ironblood_farm.JUNK}
    base_values.update(ironblood_farm.FISH_KING_VALUES)
    quality, base = ironblood_farm._split_quality_name(name)
    assert base in base_values, name
    return max(1, int(round(base_values[base] * ironblood_farm.QUALITY_MULTIPLIER.get(quality, 1.0))))


def test_recent_fishing_flow_matches_five_coin_energy_target() -> None:
    # Regression fixture from the 2026-05-27/29 balance audit: 129 effective
    # fishing actions, 80 coins of bait/chum cost, and the observed catch mix.
    # Keep the balanced main table near the requested 5-coin/action net target
    # instead of adding per-command bonus or penalty side paths.
    observed_catches = {
        '优质装甲鲟鱼': 1,
        '优质铁血锦鲤': 3,
        '优质银鳞鱼': 1,
        '优质锦鲤': 4,
        '优质鲈鱼': 3,
        '优质鲤鱼': 2,
        '优质鲫鱼': 1,
        '优质鳗鱼': 2,
        '旧战报': 1,
        '旧靴子': 10,
        '极品鲫鱼': 1,
        '炎夏鱼王': 2,
        '精品铁血锦鲤': 3,
        '精品锦鲤': 1,
        '精品鲫鱼': 1,
        '螺丝': 13,
        '补给箱': 8,
        '装甲鲟鱼': 6,
        '铁血锦鲤': 3,
        '银鳞鱼': 6,
        '锦鲤': 15,
        '鲈鱼': 9,
        '鲤鱼': 12,
        '鲫鱼': 15,
        '鳗鱼': 1,
    }
    action_count = 129
    consumable_cost = 80
    energy_cost = int(ironblood_farm.SHOP['活力饮料']['price'])
    gross = sum(_fishing_fixture_sell_value(name) * count for name, count in observed_catches.items())
    net_per_action = (gross - consumable_cost - action_count * energy_cost) / action_count
    assert 4.75 <= net_per_action <= 5.25


def test_fishing_empty_catch_is_separate_no_reward_result() -> None:
    original_apply = ironblood_farm.warehouse_apply_changes
    original_random = ironblood_farm.random.SystemRandom
    calls = {'adds': []}
    try:
        def fake_apply(_uid, *, removes=None, adds=None, **_kwargs):
            if adds:
                calls['adds'].append(dict(adds))
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply
        rng = SequenceRandom([0.99, 0.0])
        ironblood_farm.random.SystemRandom = lambda: rng
        user = {
            'energy': 10,
            'energy_date': ironblood_farm._today(),
            'energy_updated_at': ironblood_farm.beijing_iso(),
            'buildings': {},
            'permanent': {},
            'skills': {'fishing': 0},
            'stats': {},
            'dex': {},
            'buffs': {},
        }
        reply = ironblood_farm._fish('u1', user, '钓鱼 池塘', {})
    finally:
        ironblood_farm.warehouse_apply_changes = original_apply
        ironblood_farm.random.SystemRandom = original_random
    assert '一无所获' in reply
    assert '空军收竿' in reply
    assert '奖励：无' in reply
    assert calls['adds'] == []
    assert user['stats']['fish_empty_catches'] == 1


def test_fishing_chum_consumes_one_bait_and_stacks_with_bait_buff() -> None:
    original_apply = ironblood_farm.warehouse_apply_changes
    original_random = ironblood_farm.random.SystemRandom
    calls = {'removes': [], 'adds': []}
    try:
        def fake_apply(_uid, *, removes=None, adds=None, **_kwargs):
            if removes:
                calls['removes'].append(dict(removes))
            if adds:
                calls['adds'].append(dict(adds))
            return {}
        ironblood_farm.warehouse_apply_changes = fake_apply
        ironblood_farm.random.SystemRandom = lambda: FixedRandom()
        user = {
            'energy': 10,
            'energy_date': ironblood_farm._today(),
            'energy_updated_at': ironblood_farm.beijing_iso(),
            'buildings': {},
            'permanent': {},
            'skills': {'fishing': 0},
            'stats': {},
            'dex': {},
            'buffs': {'bait_ready': '普通鱼饵', 'bait_uses_left': 10},
        }
        chum_reply = ironblood_farm._chum_fishing('u1', user, '打窝 高级鱼饵')
        fish_reply = ironblood_farm._fish('u1', user, '钓鱼 池塘', {})
    finally:
        ironblood_farm.warehouse_apply_changes = original_apply
        ironblood_farm.random.SystemRandom = original_random
    assert '消耗 高级鱼饵×1' in chum_reply
    assert '精窝：主要提升稀有鱼/品质鱼概率，附带小幅提高上钩率' in chum_reply
    assert calls['removes'] == [{'farm:item:高级鱼饵': 1}]
    assert '普通鱼饵' in fish_reply
    assert '剩余 9/10 次' in fish_reply
    assert '鱼饵效果：' not in fish_reply
    assert '高级鱼饵' in fish_reply
    assert '剩余 4/5 次' in fish_reply
    assert '精窝：' not in fish_reply
    assert '打窝效果：' not in fish_reply
    assert user['buffs']['bait_ready'] == '普通鱼饵'
    assert user['buffs']['bait_uses_left'] == 9
    assert user['buffs']['chum_bait'] == '高级鱼饵'
    assert user['buffs']['chum_uses_left'] == 4


def test_fishing_chum_specs_change_probabilities_without_new_drop_table() -> None:
    spot = ironblood_farm.FISHING_SPOTS['池塘']
    no_bait_junk = max(0.03, min(0.35, 0.22 + float(spot.get('junk_delta') or 0.0)))
    no_bait_junk = min(0.55, no_bait_junk + ironblood_farm.NO_BAIT_JUNK_RATE_PENALTY)
    normal_spec = ironblood_farm._fishing_chum_spec('普通鱼饵', '池塘')
    premium_spec = ironblood_farm._fishing_chum_spec('高级鱼饵', '池塘')
    normal_chummed_junk = max(0.03, no_bait_junk + float(normal_spec.get('junk_delta') or 0.0))
    premium_chummed_junk = max(0.03, no_bait_junk + float(premium_spec.get('junk_delta') or 0.0))
    assert round(no_bait_junk, 2) == 0.34
    assert round(normal_chummed_junk, 2) == 0.33
    assert round(premium_chummed_junk, 2) == 0.32
    assert int(premium_spec.get('rare_bonus') or 0) == 3
    assert int(premium_spec.get('quality_bonus') or 0) == 2
    assert round(ironblood_farm._fish_empty_rate(chum_spec={}), 2) == 0.80
    assert round(ironblood_farm._fish_empty_rate(bait_name='普通鱼饵', chum_spec={}), 2) == 0.20
    assert round(ironblood_farm._fish_empty_rate(chum_spec=normal_spec), 2) == 0.40
    assert round(ironblood_farm._fish_empty_rate(bait_name='高级鱼饵', chum_spec=premium_spec), 2) == 0.06


def test_farm_rank_includes_fishing_boards() -> None:
    data = {'users': {'u1': {'name': 'A', 'stats': {'max_fish_size_cm': 88, 'fish_kings': 2}, 'dex': {}, 'fishing_daily': {'date': ironblood_farm._today(), 'max_size_cm': 88, 'max_name': '鲤鱼', 'total_size_cm': 120, 'fish_kings': 1, 'junk_count': 2}}}}
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        ironblood_farm.render_farm_inventory_template = lambda *_args, **_kwargs: ''
        reply = ironblood_farm._rank(data)
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    contest = ironblood_farm._fishing_contest(data)
    assert '最大单鱼榜(cm)' in reply
    assert '鱼王数量榜' in reply
    assert '今日钓鱼大赛' in contest
    assert '垃圾王' in contest


def test_farm_rank_uses_template_with_top_five_per_board() -> None:
    data = {'users': {f'u{i}': {'name': f'P{i}', 'stats': {'farm_coins_earned': i, 'logistics_contribution_points': i, 'legendary_fish': i, 'max_fish_size_cm': i, 'fish_kings': i}, 'dex': {'作物': {str(n): 1 for n in range(i)}}} for i in range(8)}}
    captured = {}
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        def fake_render(title, rows, **kwargs):
            captured['title'] = title
            captured['rows'] = list(rows)
            captured['kwargs'] = dict(kwargs)
            return '/tmp/rank.jpg'
        ironblood_farm.render_farm_inventory_template = fake_render
        reply = ironblood_farm._rank(data)
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert reply == 'MEDIA:/tmp/rank.jpg'
    assert captured['title'] == '农场排行'
    assert captured['kwargs']['columns'] == 2
    assert captured['kwargs']['subtitle'] == '每个栏目显示前五玩家'
    sections = {}
    for row in captured['rows']:
        sections.setdefault(row['section'], 0)
        sections[row['section']] += 1
    assert sections
    assert all(count == 5 for count in sections.values())


def test_fishing_scene_hud_forwards_cold_wave_to_global_render() -> None:
    original_weather = ironblood_farm._weather
    original_render = ironblood_farm.render_farm_status_image
    captured = {}
    try:
        ironblood_farm._weather = lambda _date: ('寒潮', '稀有鱼出没，作物无额外加成。', 0, 2)
        def fake_render(**kwargs):
            captured.update(kwargs)
            return '/tmp/fishing-cold-wave.jpg'
        ironblood_farm.render_farm_status_image = fake_render
        reply = _ORIGINAL_FISHING_SCENE_HUD_REPLY(
            'u1',
            {'name': 'Tester', 'energy': 5, 'buildings': {'农场小屋': 1}, 'farm_coins': 0, 'permanent': {}, 'skills': {}, 'stats': {}},
            '池塘',
            ['钓点：池塘'],
        )
    finally:
        ironblood_farm._weather = original_weather
        ironblood_farm.render_farm_status_image = original_render
    assert reply == 'MEDIA:/tmp/fishing-cold-wave.jpg'
    assert captured['weather'] == '寒潮'
    assert captured['weather_desc'] == '稀有鱼出没，作物无额外加成。'
    assert captured['draw_fields'] is False
    assert 'fishing_spots' in captured['background_path']


def test_fishing_spots_have_scene_design_and_reused_background_paths() -> None:
    from qq_agent_service.skills.farm_render import fishing_scene_background_path, fishing_scene_background_paths
    for name, spec in ironblood_farm.FISHING_SPOTS.items():
        scene = str(spec.get('scene') or '')
        assert scene in ironblood_farm.FISHING_SCENES, name
        paths = fishing_scene_background_paths(scene)
        assert set(paths) == {'morning', 'noon', 'evening', 'rainy'}
        assert paths['morning'].name == f'{scene}_morning.png'
        assert paths['noon'].name == f'{scene}_noon.png'
        assert paths['evening'].name == f'{scene}_evening.png'
        assert paths['rainy'].name == f'{scene}_noon.png'
        assert all(path.parent.name == 'fishing_spots' and path.exists() for path in paths.values())
        assert fishing_scene_background_path(scene, '暴雨', 'evening').name == f'{scene}_evening.png'


if __name__ == '__main__':
    test_fishing_v2_uses_spot_bait_and_records_size()
    test_fishing_events_are_spot_specific()
    test_fish_reply_uses_scene_hud_media_path()
    test_farm_tv_renders_weather_broadcast_media()
    test_farm_commands_accept_trailing_sentence_punctuation()
    test_rainstorm_deep_spot_fishing_costs_one_energy()
    test_fishing_spot_unlock_and_rod_upgrade_only()
    test_fishing_reply_shows_other_unlocked_spots()
    test_fishing_bait_one_item_covers_ten_attempts()
    test_use_global_fishing_bait_sets_ten_use_buff()
    test_fishing_rod_upgrade_cap_extends_to_fish_king_rod()
    test_shop_splits_agriculture_and_fishing_goods()
    test_farm_shop_uses_inventory_template_with_icons()
    test_furniture_shop_uses_inventory_template_with_icons()
    test_no_bait_fishing_has_lower_fish_probability()
    test_recent_fishing_flow_matches_five_coin_energy_target()
    test_fishing_empty_catch_is_separate_no_reward_result()
    test_fishing_chum_consumes_one_bait_and_stacks_with_bait_buff()
    test_fishing_chum_specs_change_probabilities_without_new_drop_table()
    test_farm_rank_includes_fishing_boards()
    test_farm_rank_uses_template_with_top_five_per_board()
    test_fishing_scene_hud_forwards_cold_wave_to_global_render()
    test_fishing_spots_have_scene_design_and_reused_background_paths()
    print('OK: farm fishing v2 verified')
