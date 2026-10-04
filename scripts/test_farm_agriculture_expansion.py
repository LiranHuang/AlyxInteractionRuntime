#!/usr/bin/env python3
from __future__ import annotations

from plugins.farm import render as farm_render
from plugins.farm import runtime as ironblood_farm

_ORIGINAL_NPC_EVENT_HUD_REPLY = ironblood_farm._npc_event_hud_reply

def _text_npc_event_hud(_uid, _user, _npc, lines):
    return '\n'.join(str(x) for x in lines if str(x).strip())

ironblood_farm._npc_event_hud_reply = _text_npc_event_hud


def test_farm_house_level_five_uses_stage_five_assets() -> None:
    valley = farm_render._stage_bg_path(5, '', 'valley', 'noon')
    rainy = farm_render._stage_bg_path(5, '暴雨', 'valley', 'noon')
    river = farm_render._stage_bg_path(5, '', 'river', 'noon')
    plains = farm_render._stage_bg_path(5, '', 'plains', 'evening')
    assert valley.name == 'lv5山谷农场中午.png' and valley.exists()
    assert rainy.name == 'lv5山谷农场阴天.png' and rainy.exists()
    assert river.name == 'house_stage_5_noon.jpg' and river.exists()
    assert plains.name == 'house_stage_5_evening.jpg' and plains.exists()



def test_farm_scene_backgrounds_keep_crop_anchor_soil_alignment() -> None:
    from PIL import Image
    samples = [
        farm_render._stage_bg_path(3, '', 'river', 'noon'),
        farm_render._stage_bg_path(3, '小雨', 'plains', 'evening'),
    ]
    for path in samples:
        img = Image.open(path).convert('RGB').resize((farm_render._W, farm_render._H))
        for slot, (fx, fy) in farm_render._SLOT_FRAC.items():
            cx, cy = int(farm_render._W * fx), int(farm_render._H * fy)
            pixels = [img.getpixel((x, y)) for y in range(cy - 3, cy + 4) for x in range(cx - 3, cx + 4)]
            r = sum(p[0] for p in pixels) // len(pixels)
            g = sum(p[1] for p in pixels) // len(pixels)
            b = sum(p[2] for p in pixels) // len(pixels)
            assert r > g > b, (path.name, slot, (r, g, b))
            assert g < 95 and b < 65, (path.name, slot, (r, g, b))


def test_weather_panel_layout_keeps_long_description_inside_box() -> None:
    from PIL import Image, ImageDraw
    img = Image.new('RGB', (960, 540), (0, 0, 0))
    d = ImageDraw.Draw(img)
    desc = '鱼皇活跃，田里有点泥，调皮文本需要自动换行留在框内，不允许再次越过天气文本框边界。'
    layout = farm_render._weather_panel_layout(d, '暴雨', desc)
    inner = layout['inner']
    text_x = layout['text_x']
    text_max_w = layout['text_max_w']
    assert text_x + text_max_w <= inner[2] - 12
    for line in layout['desc_lines']:
        width, _ = farm_render._text_size(d, line, layout['desc_font'], stroke_width=1)
        punctuation_overhang = line[-1:] in farm_render.NON_STARTING_PUNCTUATION
        assert width <= text_max_w or punctuation_overhang
    desc_bottom = inner[1] + 40 + max(0, len(layout['desc_lines']) - 1) * layout['desc_line_h'] + 15
    assert desc_bottom <= inner[3]


def test_weather_panel_keeps_sentence_period_with_previous_text() -> None:
    from PIL import Image, ImageDraw
    img = Image.new('RGB', (960, 540), (0, 0, 0))
    d = ImageDraw.Draw(img)
    layout = farm_render._weather_panel_layout(d, '寒潮', '稀有鱼出没，作物无额外加成。')
    assert layout['desc_lines']
    assert layout['desc_lines'][-1] != '。'
    assert layout['desc_lines'][-1].endswith('。')

def test_new_crops_and_processing_chains_are_registered() -> None:
    for crop in ('水稻', '胡萝卜', '甜菜', '军需豆'):
        assert crop in ironblood_farm.CROP_BY_NAME
        assert f'{crop}种子' in ironblood_farm.SHOP
        assert f'{crop}种子' in ironblood_farm.SEED_NAMES
    for product in ('军需饭团', '胡萝卜浓汤', '甜菜糖浆', '铁血豆罐头', '突击口粮'):
        assert product in ironblood_farm.PROCESS_RECIPES
        assert product in ironblood_farm.PROCESSED_PRODUCTS


def test_crops_sell_above_seed_plus_energy_cost() -> None:
    energy_cost = int(ironblood_farm.SHOP['活力饮料']['price'])
    for crop in ironblood_farm.CROPS:
        name = str(crop['name'])
        seed = ironblood_farm.SHOP[f'{name}种子']
        seed_unit_cost = int(seed['price']) / int(seed['count'])
        assert int(crop['value']) > seed_unit_cost + energy_cost, name
    for crop_name, mutation in ironblood_farm.CROP_MUTATIONS.items():
        assert int(mutation['value']) > int(ironblood_farm.CROP_BY_NAME[crop_name]['value']), crop_name


def test_processed_products_sell_above_materials_plus_energy_cost() -> None:
    base_values = {str(item['name']): int(item['value']) for item in ironblood_farm.CROPS}
    base_values.update({str(item['name']): int(item['value']) for item in ironblood_farm.FISH})
    base_values.update({str(item['name']): int(item['value']) for item in ironblood_farm.JUNK})
    base_values.update(ironblood_farm.FISH_KING_VALUES)
    base_values.update(ironblood_farm.PROCESSED_PRODUCTS)
    energy_cost = int(ironblood_farm.SHOP['活力饮料']['price'])
    minimum_profit_by_level = {1: 2, 2: 6, 3: 12, 4: 18, 5: 24}
    for name, recipe in ironblood_farm.PROCESS_RECIPES.items():
        material_cost = sum(base_values[item] * int(count) for item, count in recipe.get('req', {}).items())
        output_value = sum(ironblood_farm.PROCESSED_PRODUCTS[item] * int(count) for item, count in recipe.get('out', {}).items())
        net_profit = output_value - material_cost - energy_cost
        assert output_value > material_cost + energy_cost, name
        assert net_profit >= minimum_profit_by_level[int(recipe.get('level', 1))], name


def test_processing_profit_floor_increases_by_recipe_level() -> None:
    minimum_profit_by_level = {1: 2, 2: 6, 3: 12, 4: 18, 5: 24}
    assert minimum_profit_by_level[1] < minimum_profit_by_level[2] < minimum_profit_by_level[3] < minimum_profit_by_level[4] < minimum_profit_by_level[5]


def test_rotation_and_continuous_crop_state() -> None:
    user = {'stats': {}}
    field = {'slot': 1}
    note1, streak1, risk1, bonus1, penalty1 = ironblood_farm._plant_rotation_effect(user, field, '小麦')
    note2, streak2, risk2, bonus2, penalty2 = ironblood_farm._plant_rotation_effect(user, field, '小麦')
    note3, streak3, risk3, bonus3, penalty3 = ironblood_farm._plant_rotation_effect(user, field, '小麦')
    note4, streak4, risk4, bonus4, penalty4 = ironblood_farm._plant_rotation_effect(user, field, '土豆')
    assert note1 == ''
    assert streak1 == 1 and risk1 == 0 and bonus1 is False and penalty1 == 0
    assert streak2 == 2 and risk2 == 0.15 and bonus2 is False and penalty2 == 1 and '固定减产最多 1 份' in note2
    assert streak3 == 3 and risk3 == 0.30 and penalty3 == 1 and '固定减产最多 1 份' in note3 and bonus3 is False
    assert streak4 == 1 and risk4 == 0 and '轮作加成' in note4 and bonus4 is True and penalty4 == 0


def test_rotation_is_per_field_not_across_field_slots() -> None:
    user = {'stats': {}}
    field1 = {'slot': 1}
    field2 = {'slot': 2}
    note1, _streak1, _risk1, bonus1, _penalty1 = ironblood_farm._plant_rotation_effect(user, field1, '小麦')
    note2, _streak2, _risk2, bonus2, _penalty2 = ironblood_farm._plant_rotation_effect(user, field2, '土豆')
    assert note1 == '' and bonus1 is False
    assert note2 == '' and bonus2 is False
    note3, streak3, risk3, bonus3, penalty3 = ironblood_farm._plant_rotation_effect(user, field1, '土豆')
    assert streak3 == 1 and risk3 == 0 and '轮作加成' in note3 and bonus3 is True and penalty3 == 0


def test_crop_mutation_probability_is_rare() -> None:
    assert ironblood_farm._crop_mutation_chance(0, rotation_bonus=False) == 0.008
    assert ironblood_farm._crop_mutation_chance(5, rotation_bonus=True) == 0.03
    assert ironblood_farm._crop_mutation_chance(20, rotation_bonus=True) == 0.04


def test_crop_base_growth_times_are_tripled_for_slow_economy() -> None:
    assert ironblood_farm.CROP_GROW_MINUTES == {
        '小麦': 30, '土豆': 45, '番茄': 60, '玉米': 90, '南瓜': 135,
        '草莓': 180, '铁血辣椒': 270, '银叶白菜': 360, '黄金麦穗': 540,
        '水稻': 75, '胡萝卜': 105, '甜菜': 150, '军需豆': 225,
    }


def test_crop_bonus_weather_does_not_cap_long_crop_growth_to_energy_recovery() -> None:
    original_weather = ironblood_farm._weather
    try:
        ironblood_farm._weather = lambda _today: ('丰收日', '作物额外丰收。', 1, 0)
        assert ironblood_farm._growth_minutes_for_user('军需豆', 0, 'u-test', {'energy': 8, 'buildings': {}}) == 225
    finally:
        ironblood_farm._weather = original_weather


def test_military_bean_return_is_not_top_crop_outlier() -> None:
    def roi(crop: str) -> float:
        seed = ironblood_farm.SHOP[f'{crop}种子']
        seed_cost = int(seed['price']) / int(seed['count'])
        return (int(ironblood_farm.CROP_BY_NAME[crop]['value']) - seed_cost) / seed_cost

    assert int(ironblood_farm.CROP_BY_NAME['军需豆']['value']) == 20
    assert roi('军需豆') < roi('甜菜')
    assert ironblood_farm.MUTATION_VALUES['铁血军需豆'] == 35


def test_care_speedup_is_five_percent_per_action() -> None:
    assert ironblood_farm.CARE_SPEEDUP_RATE == 0.05


def test_uninitialized_farm_routes_to_terrain_selection(tmp_path) -> None:
    original_state_path = ironblood_farm.STATE_PATH
    original_lock_path = ironblood_farm.LOCK_PATH
    try:
        ironblood_farm.STATE_PATH = tmp_path / 'ironblood_farm.json'
        ironblood_farm.LOCK_PATH = tmp_path / 'ironblood_farm.lock'
        ctx = {'user_id': 'new-user', 'nickname': 'Newbie', 'scene': 'private'}
        first = ironblood_farm.try_handle('农场', ctx)
        assert first and first['reply'].startswith('MEDIA:')
        assert not ironblood_farm.STATE_PATH.exists() or 'new-user' not in ironblood_farm.STATE_PATH.read_text(encoding='utf-8')

        selected = ironblood_farm.try_handle('选择农场地 河畔', ctx)
        assert selected and selected['reply'].startswith('MEDIA:')
        data = ironblood_farm._load()
        user = data['users']['new-user']
        assert user['farm_initialized'] is True
        assert user['terrain'] == 'river'
    finally:
        ironblood_farm.STATE_PATH = original_state_path
        ironblood_farm.LOCK_PATH = original_lock_path


def test_farm_selection_image_cache_tracks_latest_background_assets(tmp_path) -> None:
    original_state_dir = ironblood_farm.STATE_DIR
    try:
        ironblood_farm.STATE_DIR = tmp_path
        rendered = ironblood_farm._render_farm_selection_image()
    finally:
        ironblood_farm.STATE_DIR = original_state_dir
    assert rendered.exists()
    assert rendered.parent == tmp_path / 'farm_selection_images'
    assert rendered.name.startswith('farm_terrain_selection_v4_')
    assert rendered.name.endswith('.jpg')
    assert 'v2_vertical' not in rendered.name


def test_new_farm_selection_passes_center_newbie_guide(tmp_path) -> None:
    original_state_path = ironblood_farm.STATE_PATH
    original_lock_path = ironblood_farm.LOCK_PATH
    original_render = ironblood_farm.render_farm_status_image
    captured: dict = {}
    try:
        ironblood_farm.STATE_PATH = tmp_path / 'ironblood_farm.json'
        ironblood_farm.LOCK_PATH = tmp_path / 'ironblood_farm.lock'

        def fake_render(**kwargs):
            captured.update(kwargs)
            return '/tmp/farm-newbie-guide.jpg'

        ironblood_farm.render_farm_status_image = fake_render
        ctx = {'user_id': 'new-guide-user', 'nickname': 'GuideNewbie', 'scene': 'private'}
        selected = ironblood_farm.try_handle('选择农场地 河畔', ctx)
    finally:
        ironblood_farm.STATE_PATH = original_state_path
        ironblood_farm.LOCK_PATH = original_lock_path
        ironblood_farm.render_farm_status_image = original_render

    assert selected and selected['reply'] == 'MEDIA:/tmp/farm-newbie-guide.jpg'
    assert captured['terrain'] == 'river'
    assert captured['game_info_lines'] == ['已选择：河畔']
    assert captured.get('center_text_lines') == []
    dialogue = captured['center_dialogue_panel']
    assert dialogue['title'] == '猫娘新手教学'
    assert dialogue['portrait_path'].endswith('newbie_catgirl_teacher.jpg')
    assert any('种田 小麦' in line for line in dialogue['lines'])


def test_existing_farm_without_init_flag_is_not_forced_to_reselect(tmp_path) -> None:
    original_state_path = ironblood_farm.STATE_PATH
    original_lock_path = ironblood_farm.LOCK_PATH
    try:
        ironblood_farm.STATE_PATH = tmp_path / 'ironblood_farm.json'
        ironblood_farm.LOCK_PATH = tmp_path / 'ironblood_farm.lock'
        tmp_path.mkdir(parents=True, exist_ok=True)
        ironblood_farm.STATE_PATH.write_text('{"version":1,"users":{"old-user":{"user_id":"old-user","name":"Old","farm_coins":0,"fields":[{"slot":1}],"terrain":"plains"}},"global":{}}', encoding='utf-8')
        reply = ironblood_farm.try_handle('农场', {'user_id': 'old-user', 'nickname': 'Old', 'scene': 'private'})
        assert reply and reply['reply'].startswith('MEDIA:')
        data = ironblood_farm._load()
        assert data['users']['old-user']['farm_initialized'] is True
        assert data['users']['old-user']['terrain'] == 'plains'
    finally:
        ironblood_farm.STATE_PATH = original_state_path
        ironblood_farm.LOCK_PATH = original_lock_path


def test_high_value_crop_seed_products_are_registered_and_visible() -> None:
    user = {'specialization': '', 'skills': {'planting': 0}}
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        ironblood_farm.render_farm_inventory_template = lambda *_args, **_kwargs: ''
        crop_shop_text = ironblood_farm._crop_shop(user)
        main_shop_text = ironblood_farm._shop(user)
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert '农场作物' in main_shop_text and '农场渔具' in main_shop_text
    assert '小麦种子' not in main_shop_text
    for seed_name in ('南瓜种子', '草莓种子', '铁血辣椒种子', '银叶白菜种子', '黄金麦穗种子'):
        assert seed_name in ironblood_farm.SHOP
        assert seed_name in ironblood_farm.SEED_NAMES
        assert seed_name in crop_shop_text
    assert ironblood_farm.SHOP_ALIASES['辣椒'] == '铁血辣椒种子'
    assert ironblood_farm.SHOP_ALIASES['白菜'] == '银叶白菜种子'
    assert ironblood_farm.SHOP_ALIASES['麦穗'] == '黄金麦穗种子'


def test_level_unlocked_crops_do_not_require_planting_specialization() -> None:
    novice = {'specialization': '', 'skills': {'planting': 0}, 'farm_coins': 999}
    assert '需要种植Lv5解锁' in ironblood_farm._crop_unlock_block_reason(novice, '军需豆')
    assert '高收益作物' not in ironblood_farm._crop_unlock_block_reason(novice, '军需豆')
    assert '需要种植Lv5解锁' in ironblood_farm._buy('u-test', novice, '购买 军需豆种子')
    assert '未解锁' in ironblood_farm._shop_item_line('军需豆种子', ironblood_farm.SHOP['军需豆种子'], novice)

    non_specialized = {'specialization': '渔夫', 'skills': {'planting': 150}, 'farm_coins': 999}
    assert ironblood_farm._skill_level(non_specialized, 'planting') == 5
    assert ironblood_farm._crop_unlock_block_reason(non_specialized, '军需豆') == ''
    assert '未解锁' not in ironblood_farm._shop_item_line('军需豆种子', ironblood_farm.SHOP['军需豆种子'], non_specialized)

    captured_adds: dict[str, int] = {}
    original_warehouse_apply_changes = ironblood_farm.warehouse_apply_changes
    try:
        ironblood_farm.warehouse_apply_changes = lambda _uid, adds=None, **_kw: captured_adds.update(adds or {})
        reply = ironblood_farm._buy('u-test', non_specialized, '购买 军需豆种子')
    finally:
        ironblood_farm.warehouse_apply_changes = original_warehouse_apply_changes
    assert '购买成功：军需豆种子' in reply
    assert '高收益作物' not in reply
    assert captured_adds == {'farm:seed:军需豆': 3}

    original_available_seeds = ironblood_farm._available_seeds
    original_warehouse_count = ironblood_farm._warehouse_count
    original_warehouse_apply_changes = ironblood_farm.warehouse_apply_changes
    try:
        ironblood_farm._available_seeds = lambda _uid: [('军需豆种子', 3)]
        ironblood_farm._warehouse_count = lambda _uid, name: 3 if name == '军需豆种子' else 0
        ironblood_farm.warehouse_apply_changes = lambda *_args, **_kwargs: None
        reply = ironblood_farm._farm('u-test', {'fields': [{'slot': 1}], 'specialization': '渔夫', 'skills': {'planting': 150}, 'energy': 10}, '种田 军需豆')
    finally:
        ironblood_farm._available_seeds = original_available_seeds
        ironblood_farm._warehouse_count = original_warehouse_count
        ironblood_farm.warehouse_apply_changes = original_warehouse_apply_changes
    assert reply.startswith('MEDIA:')

    assert '需要种植Lv10解锁' in ironblood_farm._crop_unlock_block_reason(non_specialized, '黄金麦穗')

    capped_non_specialized = {'specialization': '渔夫', 'skills': {'planting': ironblood_farm.SKILL_LEVEL_THRESHOLDS[10]}, 'farm_coins': 999}
    assert ironblood_farm._skill_level(capped_non_specialized, 'planting') == 10
    assert ironblood_farm._crop_unlock_block_reason(capped_non_specialized, '黄金麦穗') == ''


def test_fertilizer_no_longer_increases_crop_quantity() -> None:
    adds, counts, disease_hit, mutations, continuous_penalty, disaster_penalty = ironblood_farm._crop_harvest_items('小麦', 0, 1, rare_bonus=4, disease_chance=0.0)
    assert continuous_penalty == 0
    assert disaster_penalty == 0
    assert disease_hit is False
    assert not mutations
    assert sum(counts.values()) == 1
    assert sum(adds.values()) == 1


def test_continuous_crop_penalty_can_reduce_single_yield_crop_to_zero() -> None:
    adds, counts, disease_hit, mutations, continuous_penalty, disaster_penalty = ironblood_farm._crop_harvest_items('黄金麦穗', 20, 0, disease_chance=0.0, continuous_yield_penalty=1)
    assert continuous_penalty == 1
    assert disaster_penalty == 0
    assert disease_hit is False
    assert not mutations
    assert counts == {}
    assert adds == {}


def test_disease_penalty_can_reduce_single_yield_crop_to_zero() -> None:
    original_random = ironblood_farm.random.SystemRandom

    class FixedRandom:
        def random(self):
            return 0.0
        def choices(self, population, weights=None, k=1):
            return [population[-1]]
        def choice(self, seq):
            return list(seq)[0]
        def uniform(self, lo, hi):
            return float(lo)
        def randint(self, lo, hi):
            return int(lo)

    try:
        ironblood_farm.random.SystemRandom = lambda: FixedRandom()
        adds, counts, disease_hit, mutations, continuous_penalty, disaster_penalty = ironblood_farm._crop_harvest_items('小麦', 5, 1, rare_bonus=4, disease_chance=1.0, rotation_bonus=True)
    finally:
        ironblood_farm.random.SystemRandom = original_random
    assert disease_hit is True
    assert continuous_penalty == 0
    assert disaster_penalty == 0
    assert not mutations
    assert counts == {}
    assert adds == {}


def test_harvest_can_emit_mutation_without_disease_or_continuous_penalty() -> None:
    original_random = ironblood_farm.random.SystemRandom

    class FixedRandom:
        def random(self):
            return 0.0
        def choices(self, population, weights=None, k=1):
            return [population[-1]]

    try:
        ironblood_farm.random.SystemRandom = lambda: FixedRandom()
        adds, counts, disease_hit, mutations, continuous_penalty, disaster_penalty = ironblood_farm._crop_harvest_items('小麦', 5, 1, rare_bonus=4, disease_chance=0.0, rotation_bonus=True)
    finally:
        ironblood_farm.random.SystemRandom = original_random
    assert disease_hit is False
    assert continuous_penalty == 0
    assert disaster_penalty == 0
    assert mutations == ['金芒小麦']
    assert counts == {'金芒小麦': 1}
    assert adds == {ironblood_farm._farm_item_id('金芒小麦'): 1}


def test_rain_weather_auto_waters_planted_fields_once() -> None:
    original_weather = ironblood_farm._weather
    try:
        ironblood_farm._weather = lambda _today: ('小雨', '作物产量略升。', 1, 0)
        planted = ironblood_farm.beijing_now()
        ready = planted + ironblood_farm.timedelta(minutes=100)
        user = {
            'fields': [{
                'slot': 1,
                'crop': '小麦',
                'seed': '小麦种子',
                'planted_at': planted.isoformat(timespec='seconds'),
                'ready_at': ready.isoformat(timespec='seconds'),
                'base_ready_at': ready.isoformat(timespec='seconds'),
                'care_speedups': [],
            }],
            'stats': {},
        }
        changed = ironblood_farm._apply_weather_auto_watering(user, planted)
        field = user['fields'][0]
        watered_ready = ironblood_farm._parse_beijing_iso(field['ready_at'])
        changed_again = ironblood_farm._apply_weather_auto_watering(user, planted)
    finally:
        ironblood_farm._weather = original_weather
    assert changed == 1
    assert changed_again == 0
    assert field['care_speedups'] == ['浇水']
    assert abs((watered_ready - (planted + ironblood_farm.timedelta(minutes=95))).total_seconds()) < 2


def test_manual_watering_after_rain_auto_watering_is_not_needed() -> None:
    original_weather = ironblood_farm._weather
    try:
        ironblood_farm._weather = lambda _today: ('暴雨', '鱼更活跃，田里有点泥。', 0, 1)
        planted = ironblood_farm.beijing_now()
        ready = planted + ironblood_farm.timedelta(minutes=100)
        user = {
            'fields': [{
                'slot': 1,
                'crop': '小麦',
                'seed': '小麦种子',
                'planted_at': planted.isoformat(timespec='seconds'),
                'ready_at': ready.isoformat(timespec='seconds'),
                'base_ready_at': ready.isoformat(timespec='seconds'),
                'care_speedups': [],
            }],
            'stats': {},
        }
        reply = ironblood_farm._care_crop('u1', user, {'users': {'u1': user}}, {'user_id': 'u1', 'display_name': 'A'}, '浇水')
    finally:
        ironblood_farm._weather = original_weather
    assert '可加速的作物都已经用过这次操作了' in reply
    assert user['fields'][0]['care_speedups'] == ['浇水']


def test_farm_scene_hud_info_includes_operation_and_event() -> None:
    original_event = ironblood_farm._maybe_farm_event
    original_available_seeds = ironblood_farm._available_seeds
    original_warehouse_count = ironblood_farm._warehouse_count
    original_warehouse_apply_changes = ironblood_farm.warehouse_apply_changes
    original_hud = ironblood_farm._farm_scene_hud_reply
    captured: dict[str, list[str]] = {}
    try:
        ironblood_farm._maybe_farm_event = lambda: '测试事件发生了'
        ironblood_farm._available_seeds = lambda _uid: [('小麦种子', 2)]
        ironblood_farm._warehouse_count = lambda _uid, name: 2 if name == '小麦种子' else 0
        ironblood_farm.warehouse_apply_changes = lambda *_args, **_kwargs: None
        def fake_hud(_uid, _u, info_lines):
            captured['lines'] = list(info_lines)
            return 'MEDIA:test'
        ironblood_farm._farm_scene_hud_reply = fake_hud
        reply = ironblood_farm._farm('u-test', {'fields': [{'slot': 1}, {'slot': 2}], 'energy': 10, 'stats': {}, 'skills': {}}, '种植 小麦 2')
    finally:
        ironblood_farm._maybe_farm_event = original_event
        ironblood_farm._available_seeds = original_available_seeds
        ironblood_farm._warehouse_count = original_warehouse_count
        ironblood_farm.warehouse_apply_changes = original_warehouse_apply_changes
        ironblood_farm._farm_scene_hud_reply = original_hud
    assert reply.startswith('MEDIA:')
    assert captured['lines'] == ['种植：小麦×2', '事件：测试事件发生了', '事件：测试事件发生了']
    assert all('播种' not in line and '熟练度' not in line for line in captured['lines'])


def test_farm_scene_hud_still_shows_operation_when_event_does_not_trigger() -> None:
    original_event = ironblood_farm._maybe_farm_event
    original_available_seeds = ironblood_farm._available_seeds
    original_warehouse_count = ironblood_farm._warehouse_count
    original_warehouse_apply_changes = ironblood_farm.warehouse_apply_changes
    original_hud = ironblood_farm._farm_scene_hud_reply
    captured: dict[str, list[str]] = {}
    try:
        ironblood_farm._maybe_farm_event = lambda: ''
        ironblood_farm._available_seeds = lambda _uid: [('小麦种子', 1)]
        ironblood_farm._warehouse_count = lambda _uid, name: 1 if name == '小麦种子' else 0
        ironblood_farm.warehouse_apply_changes = lambda *_args, **_kwargs: None
        def fake_hud(_uid, _u, info_lines):
            captured['lines'] = list(info_lines)
            return 'MEDIA:test'
        ironblood_farm._farm_scene_hud_reply = fake_hud
        reply = ironblood_farm._farm('u-test', {'fields': [{'slot': 1}], 'energy': 10, 'stats': {}, 'skills': {}}, '种植 小麦')
    finally:
        ironblood_farm._maybe_farm_event = original_event
        ironblood_farm._available_seeds = original_available_seeds
        ironblood_farm._warehouse_count = original_warehouse_count
        ironblood_farm.warehouse_apply_changes = original_warehouse_apply_changes
        ironblood_farm._farm_scene_hud_reply = original_hud
    assert reply.startswith('MEDIA:')
    assert captured['lines'] == ['种植：小麦']


def test_care_hud_lists_success_lines() -> None:
    original_event = ironblood_farm._maybe_farm_event
    original_hud = ironblood_farm._farm_scene_hud_reply
    captured: dict[str, list[str]] = {}
    now = ironblood_farm.beijing_now()
    user = {
        'fields': [{
            'slot': 1, 'crop': '小麦', 'seed': '小麦种子',
            'planted_at': now.isoformat(timespec='seconds'),
            'ready_at': (now + ironblood_farm.timedelta(minutes=100)).isoformat(timespec='seconds'),
            'base_ready_at': (now + ironblood_farm.timedelta(minutes=100)).isoformat(timespec='seconds'),
            'care_speedups': [],
        }],
        'stats': {},
    }
    try:
        ironblood_farm._maybe_farm_event = lambda: ''
        def fake_hud(_uid, _u, info_lines):
            captured['lines'] = list(info_lines)
            return 'MEDIA:test'
        ironblood_farm._farm_scene_hud_reply = fake_hud
        reply = ironblood_farm._care_crop('u1', user, {'users': {'u1': user}}, {'user_id': 'u1', 'display_name': 'A'}, '施肥浇水')
    finally:
        ironblood_farm._maybe_farm_event = original_event
        ironblood_farm._farm_scene_hud_reply = original_hud
    assert reply.startswith('MEDIA:')
    assert captured['lines'] == ['施肥成功', '浇水成功']


def test_harvest_without_ready_crops_uses_hud() -> None:
    original_hud = ironblood_farm._farm_scene_hud_reply
    captured: dict[str, list[str]] = {}
    now = ironblood_farm.beijing_now()
    user = {
        'fields': [{
            'slot': 1, 'crop': '小麦', 'seed': '小麦种子',
            'planted_at': now.isoformat(timespec='seconds'),
            'ready_at': (now + ironblood_farm.timedelta(minutes=30)).isoformat(timespec='seconds'),
            'base_ready_at': (now + ironblood_farm.timedelta(minutes=30)).isoformat(timespec='seconds'),
            'care_speedups': [],
        }],
        'stats': {}, 'skills': {}, 'dex': {},
    }
    try:
        def fake_hud(_uid, _u, info_lines):
            captured['lines'] = list(info_lines)
            return 'MEDIA:test'
        ironblood_farm._farm_scene_hud_reply = fake_hud
        reply = ironblood_farm._harvest('u1', user)
    finally:
        ironblood_farm._farm_scene_hud_reply = original_hud
    assert reply.startswith('MEDIA:')
    assert captured['lines'][0] == '还没有成熟作物'
    assert any('小麦' in line for line in captured['lines'])


def test_harvest_hud_lists_harvested_items() -> None:
    original_event = ironblood_farm._maybe_farm_event
    original_hud = ironblood_farm._farm_scene_hud_reply
    original_apply = ironblood_farm.warehouse_apply_changes
    original_disaster = ironblood_farm._daily_disaster
    captured: dict[str, list[str]] = {}
    now = ironblood_farm.beijing_now()
    user = {
        'fields': [{
            'slot': 1, 'crop': '小麦', 'seed': '小麦种子',
            'planted_at': (now - ironblood_farm.timedelta(minutes=100)).isoformat(timespec='seconds'),
            'ready_at': (now - ironblood_farm.timedelta(minutes=1)).isoformat(timespec='seconds'),
            'base_ready_at': (now - ironblood_farm.timedelta(minutes=1)).isoformat(timespec='seconds'),
            'care_speedups': [],
        }],
        'stats': {}, 'skills': {}, 'dex': {},
    }
    try:
        ironblood_farm._maybe_farm_event = lambda: ''
        ironblood_farm._daily_disaster = lambda _uid, today=None: {'kind': 'none', 'name': '平稳日', 'weather': '晴天'}
        ironblood_farm.warehouse_apply_changes = lambda *_args, **_kwargs: None
        def fake_hud(_uid, _u, info_lines):
            captured['lines'] = list(info_lines)
            return 'MEDIA:test'
        ironblood_farm._farm_scene_hud_reply = fake_hud
        reply = ironblood_farm._harvest('u1', user)
    finally:
        ironblood_farm._maybe_farm_event = original_event
        ironblood_farm._farm_scene_hud_reply = original_hud
        ironblood_farm.warehouse_apply_changes = original_apply
        ironblood_farm._daily_disaster = original_disaster
    assert reply.startswith('MEDIA:')
    assert captured['lines']
    assert captured['lines'][0].startswith('收获：')
    assert '小麦' in captured['lines'][0]

def test_today_order_and_commission_event_pools_are_expanded() -> None:
    assert len(ironblood_farm.ORDER_EVENTS) >= 10
    assert len(ironblood_farm.NPCS) >= 10
    order = ironblood_farm._order_for('u-event', '2026-05-22')
    assert order.get('event')
    assert order.get('line')
    assert len(order.get('req', {})) == 2
    assert min(order.get('req', {}).values()) >= ironblood_farm.ORDER_REQUEST_COUNT_RANGE[0]
    assert max(order.get('req', {}).values()) <= ironblood_farm.ORDER_REQUEST_COUNT_RANGE[1]
    commission = ironblood_farm._daily_commission('u-event', '2026-05-22')
    assert commission.get('npc')
    assert commission.get('line')
    assert commission.get('req')


def test_farm_task_header_avoids_duplicate_default_title() -> None:
    assert ironblood_farm._farm_task_header('今日订单', '今日订单') == '【今日订单】'
    assert ironblood_farm._farm_task_header('今日订单', '夜训加餐') == '【今日订单｜夜训加餐】'


def test_today_order_event_text_is_displayed() -> None:
    original_count = ironblood_farm._warehouse_count_base
    try:
        ironblood_farm._warehouse_count_base = lambda _uid, _name: 0
        user = {'order': {'date': ironblood_farm._today(), 'event': '测试订单事件', 'line': '这是一条测试订单剧情。', 'req': {'小麦': 1}, 'farm_coins': 30, 'done': False}, 'stats': {}, 'farm_coins': 0, 'skills': {}, 'dex': {}}
        reply = ironblood_farm._order('u1', user)
    finally:
        ironblood_farm._warehouse_count_base = original_count
    assert '【今日订单｜测试订单事件】' in reply
    assert '这是一条测试订单剧情。' in reply
    assert '\n需求：小麦×1' in reply
    assert '\n奖励：农场币 ' in reply
    assert '\n还缺：小麦×1' in reply


def test_today_commission_board_displays_three_selectable_items() -> None:
    original_count = ironblood_farm._warehouse_count_base
    try:
        ironblood_farm._warehouse_count_base = lambda _uid, _name: 0
        user = {'stats': {}, 'farm_coins': 0, 'skills': {}, 'dex': {}}
        reply = ironblood_farm._npc_commission_board_text('u1', user, source_command='农场委托')
    finally:
        ironblood_farm._warehouse_count_base = original_count
    assert '【今日委托板】' in reply
    assert '1.' in reply and '2.' in reply and '3.' in reply
    assert '接委托 <编号>' in reply


def test_order_alias_is_merged_into_commission_with_note() -> None:
    original_count = ironblood_farm._warehouse_count_base
    try:
        ironblood_farm._warehouse_count_base = lambda _uid, _name: 0
        user = {'stats': {}, 'farm_coins': 0, 'skills': {}, 'dex': {}}
        reply = ironblood_farm._npc_commission_board_text('u1', user, source_command='农场订单')
    finally:
        ironblood_farm._warehouse_count_base = original_count
    assert '【今日委托板】' in reply
    assert '（订单已并入委托板）' in reply


def test_commission_accept_submit_and_drop_flow() -> None:
    original_count = ironblood_farm._warehouse_count_base
    original_remove = ironblood_farm._warehouse_remove_bases
    try:
        have = {'土豆': 99, '小麦': 99, '番茄': 99, '玉米': 99, '水稻': 99, '胡萝卜': 99, '甜菜': 99, '鲤鱼': 99, '鲫鱼': 99, '鲈鱼': 99, '螺丝': 99}
        ironblood_farm._warehouse_count_base = lambda _uid, name: int(have.get(name, 0))
        ironblood_farm._warehouse_remove_bases = lambda *_args, **_kwargs: None
        user = {'stats': {}, 'farm_coins': 0, 'skills': {}, 'dex': {}, 'npc_commission_board': {
            'date': ironblood_farm._today(),
            'accepted_id': '',
            'completed_ids': [],
            'list': [
                {'id': 'c1', 'npc': '测试A', 'line': 'A线', 'req': {'土豆': 1}, 'farm_coins': 20, 'done': False},
                {'id': 'c2', 'npc': '测试B', 'line': 'B线', 'req': {'小麦': 1}, 'farm_coins': 22, 'done': False},
                {'id': 'c3', 'npc': '测试C', 'line': 'C线', 'req': {'番茄': 1}, 'farm_coins': 24, 'done': False},
            ],
        }}
        board = ironblood_farm._npc_commission_board_text('u1', user, source_command='农场委托')
        assert '【今日委托板】' in board
        pick = ironblood_farm._npc_commission('u1', user, source_command='接委托 2')
        assert '已接取 2 号委托' in pick
        assert '自动交付' in pick and '完成！' in pick
        pick2 = ironblood_farm._npc_commission('u1', user, source_command='接委托 1')
        assert '自动交付' in pick2 and '完成！' in pick2
        drop = ironblood_farm._npc_commission('u1', user, source_command='放弃委托')
        assert '当前没有已接取委托' in drop
    finally:
        ironblood_farm._warehouse_count_base = original_count
        ironblood_farm._warehouse_remove_bases = original_remove


def test_order_streak_unlocks_title() -> None:
    original_remove = ironblood_farm._warehouse_remove_bases
    original_count = ironblood_farm._warehouse_count_base
    try:
        ironblood_farm._warehouse_count_base = lambda _uid, _name: 99
        ironblood_farm._warehouse_remove_bases = lambda *_args, **_kwargs: None
        user = {'order': {'date': ironblood_farm._today(), 'req': {'小麦': 1}, 'farm_coins': 30, 'done': False}, 'stats': {'order_streak': 2, 'last_order_date': ironblood_farm._today()}, 'farm_coins': 0, 'skills': {}, 'dex': {}}
        reply = ironblood_farm._order('u1', user)
    finally:
        ironblood_farm._warehouse_remove_bases = original_remove
        ironblood_farm._warehouse_count_base = original_count
    assert '连续委托 3 天' in reply
    assert '连续履约人' in reply
    assert user['title'] == '连续履约人'


def test_npc_encounter_expires_after_timeout() -> None:
    now = ironblood_farm.beijing_now()
    old = (now - ironblood_farm.timedelta(seconds=ironblood_farm.NPC_ENCOUNTER_EXPIRE_SECONDS + 5)).isoformat(timespec='seconds')
    meta = {'encounter': {'date': ironblood_farm._today(), 'active': {'npc': '老周', 'created_at': old}, 'count': 1}}
    ironblood_farm._cleanup_expired_encounter(meta)
    assert meta['encounter']['active'] is None


def test_encounter_resolve_adds_next_day_commission_bias() -> None:
    original_random = ironblood_farm.random.SystemRandom
    class FixedRandom:
        def random(self):
            return 0.0
        def choice(self, seq):
            return list(seq)[0]
    try:
        ironblood_farm.random.SystemRandom = lambda: FixedRandom()
        user = {'farm_coins': 0, 'stats': {}, 'dex': {}, 'skills': {}, 'npc_meta': {'affinity': {'laotie': 50}}}
        ironblood_farm._maybe_trigger_npc_encounter(user, 'farm')
        reply = ironblood_farm._resolve_npc_encounter('u1', user, '偶遇 1')
    finally:
        ironblood_farm.random.SystemRandom = original_random
    assert '获得农场币' in reply
    bias = (user.get('npc_meta') or {}).get('commission_bias') or {}
    assert int(bias.get('laotie', 0) or 0) >= 1


def test_npc_encounter_trigger_and_resolve() -> None:
    original_random = ironblood_farm.random.SystemRandom
    class FixedRandom:
        def random(self):
            return 0.0
        def choice(self, seq):
            return list(seq)[0]
    try:
        ironblood_farm.random.SystemRandom = lambda: FixedRandom()
        user = {'farm_coins': 0, 'stats': {}, 'dex': {}, 'skills': {}, 'npc_meta': {'affinity': {'laotie': 50}}}
        note = ironblood_farm._maybe_trigger_npc_encounter(user, 'farm')
        assert '【NPC偶遇】' in note
        peek = ironblood_farm._resolve_npc_encounter('u1', user, '偶遇')
        assert '发送「偶遇 1」或「偶遇 2」' in peek
        reply = ironblood_farm._resolve_npc_encounter('u1', user, '偶遇 1')
        assert '获得农场币' in reply
        assert '关系：朋友' in reply
        assert user['farm_coins'] > 0
    finally:
        ironblood_farm.random.SystemRandom = original_random


def test_weekly_theme_commission_is_injected_into_board() -> None:
    original_weekly_key = ironblood_farm._weekly_theme_key_for_now
    try:
        ironblood_farm._weekly_theme_key_for_now = lambda: 'wed'
        user = {'stats': {}, 'farm_coins': 0, 'skills': {}, 'dex': {}}
        board_text = ironblood_farm._npc_commission_board_text('u1', user, source_command='农场委托')
    finally:
        ironblood_farm._weekly_theme_key_for_now = original_weekly_key
    assert '喵喵（周三突发）' in board_text
    assert '奖励：农场币 41' in board_text


def test_visit_hosting_sets_next_day_commission_bias() -> None:
    user = {'farm_coins': 0, 'stats': {}, 'dex': {}, 'npc_meta': {'visit': {'active': {'npc_id': 'laozhou', 'npc_name': '老周', 'coin': 12, 'aff': 2}, 'today': ironblood_farm._today(), 'today_count': 0}}}
    reply = ironblood_farm._npc_visit_reply('u1', user, '接待来访')
    assert '老周 好感 +2' in reply
    meta = user['npc_meta']
    assert int((meta.get('commission_bias') or {}).get('laozhou', 0)) >= 3
    assert meta.get('commission_bias_date')


def test_commission_npc_weight_uses_bias() -> None:
    assert ironblood_farm._commission_npc_weight('老周', {'laozhou': 3}) == 4
    assert ironblood_farm._commission_npc_weight('喵喵', {'laozhou': 3}) == 1
    assert ironblood_farm._commission_npc_weight('未知', {'laozhou': 3}) == 1


def test_commission_bias_rollover_decays_by_one() -> None:
    meta = {'commission_bias_date': '2026-05-25', 'commission_bias': {'laozhou': 3, 'miaomiao': 1}}
    out = ironblood_farm._rollover_commission_bias(meta, '2026-05-26')
    assert out == {'laozhou': 2}
    assert meta['commission_bias'] == {'laozhou': 2}
    assert meta['commission_bias_date'] == '2026-05-26'


def test_commission_bias_cap_and_name_mapping() -> None:
    assert ironblood_farm._npc_name_by_id('laozhou') == '老周'
    assert ironblood_farm._npc_name_by_id('miaomiao') == '喵喵'
    assert ironblood_farm._npc_name_by_id('laotie') == '老铁'
    assert ironblood_farm.NPC_COMMISSION_BIAS_CAP == 5


def test_npc_affinity_tier_bonus_applies_to_commission_reward() -> None:
    original_count = ironblood_farm._warehouse_count_base
    original_remove = ironblood_farm._warehouse_remove_bases
    try:
        ironblood_farm._warehouse_count_base = lambda _uid, _name: 99
        ironblood_farm._warehouse_remove_bases = lambda *_args, **_kwargs: None
        user = {
            'stats': {}, 'farm_coins': 0, 'skills': {}, 'dex': {},
            'npc_meta': {'affinity': {'laozhou': 50}},
            'npc_commission_board': {
                'date': ironblood_farm._today(),
                'accepted_id': 'c1',
                'completed_ids': [],
                'list': [
                    {'id': 'c1', 'npc': '老周', 'line': '测试', 'req': {'小麦': 1}, 'farm_coins': 20, 'done': False},
                ],
            },
        }
        reply = ironblood_farm._npc_commission('u1', user, source_command='交委托')
    finally:
        ironblood_farm._warehouse_count_base = original_count
        ironblood_farm._warehouse_remove_bases = original_remove
    assert 'NPC关系(朋友)×1.2' in reply
    assert '基础22' in reply
    assert '获得农场币 26' in reply


def test_npc_status_visit_and_weekly_story_commands() -> None:
    user = {'farm_coins': 0, 'stats': {}, 'dex': {}, 'npc_meta': {}}
    status = ironblood_farm._npc_status(user)
    assert '【铁血农场｜NPC关系】' in status
    assert '老周（渔夫）' in status
    assert '今日偶遇：0/2' in status

    user['npc_meta']['encounter'] = {'date': ironblood_farm._today(), 'active': {'npc': '老周'}, 'count': 1}
    status2 = ironblood_farm._npc_status(user)
    assert '今日偶遇：1/2' in status2
    assert '当前有待处理偶遇' in status2

    visit = ironblood_farm._npc_visit_reply('u1', user, '农场来访')
    assert '【农场来访】' in visit
    hosted = ironblood_farm._npc_visit_reply('u1', user, '接待来访')
    assert '获得农场币' in hosted
    assert user['farm_coins'] > 0

    weekly = ironblood_farm._npc_weekly_story_reply(user)
    assert '【铁血农场｜农场周闻】' in weekly
    assert '本周进度：' in weekly


def test_expired_npc_encounter_does_not_block_new_trigger() -> None:
    user = {'farm_coins': 0, 'stats': {}, 'dex': {}, 'npc_meta': {'encounter': {'date': ironblood_farm._today(), 'active': {'npc': '老周', 'created_at': '2000-01-01T00:00:00+08:00'}, 'count': 1}}}
    original_random = ironblood_farm.random.SystemRandom

    class AlwaysTriggerRandom:
        def random(self):
            return 0.0
        def choice(self, seq):
            return seq[0]

    try:
        ironblood_farm.random.SystemRandom = lambda: AlwaysTriggerRandom()
        reply = ironblood_farm._maybe_trigger_npc_encounter(user, 'farm')
    finally:
        ironblood_farm.random.SystemRandom = original_random
    assert '【NPC偶遇】' in reply
    enc = user['npc_meta']['encounter']
    assert isinstance(enc.get('active'), dict)
    assert enc['active'].get('created_at') != '2000-01-01T00:00:00+08:00'
    assert enc.get('count') == 2


def test_non_specialized_skill_gain_reports_effective_cap_and_keeps_raw_exp() -> None:
    user = {'specialization': '种植户', 'skills': {'fishing': 999}}
    exp, level = ironblood_farm._gain_skill(user, 'fishing')
    assert exp == 1000
    assert level == ironblood_farm.NON_SPECIALIZED_SKILL_LEVEL_CAP
    assert ironblood_farm._skill_level(user, 'fishing') == ironblood_farm.NON_SPECIALIZED_SKILL_LEVEL_CAP
    assert ironblood_farm._skill_level_from_exp(exp) < ironblood_farm.MAX_SKILL_LEVEL

    user['specialization'] = '渔夫'
    assert ironblood_farm._skill_level(user, 'fishing') == ironblood_farm._skill_level_from_exp(exp)

    user['skills']['fishing'] = ironblood_farm.SKILL_LEVEL_THRESHOLDS[-1]
    assert ironblood_farm._skill_level(user, 'fishing') == ironblood_farm.MAX_SKILL_LEVEL


def test_specialized_skill_gains_faster_than_non_specialized() -> None:
    specialized = {'specialization': '渔夫', 'skills': {'fishing': 0}}
    non_specialized = {'specialization': '种植户', 'skills': {'fishing': 0}}
    for _ in range(2):
        ironblood_farm._gain_skill(specialized, 'fishing')
        ironblood_farm._gain_skill(non_specialized, 'fishing')
    assert specialized['skills']['fishing'] > non_specialized['skills']['fishing']



def test_commission_board_uses_inventory_template_with_requirement_icons() -> None:
    captured = {}
    original_render = ironblood_farm.render_farm_inventory_template
    original_count = ironblood_farm._warehouse_count_base
    try:
        ironblood_farm._warehouse_count_base = lambda _uid, _name: 0
        def fake_render(title, rows, **kwargs):
            captured['title'] = title
            captured['rows'] = list(rows)
            captured['kwargs'] = dict(kwargs)
            return '/tmp/farm_commission.jpg'
        ironblood_farm.render_farm_inventory_template = fake_render
        user = {'stats': {}, 'farm_coins': 0, 'skills': {}, 'dex': {}, 'npc_commission_board': {
            'date': ironblood_farm._today(),
            'accepted_id': '',
            'completed_ids': [],
            'list': [{'id': 'c1', 'npc': '测试委托人', 'line': '测试剧情', 'req': {'小麦': 1}, 'farm_coins': 20, 'done': False}],
        }}
        reply = ironblood_farm._npc_commission('u1', user, source_command='农场委托')
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
        ironblood_farm._warehouse_count_base = original_count
    assert reply == 'MEDIA:/tmp/farm_commission.jpg'
    assert captured['title'] == '今日委托板｜NPC'
    assert captured['kwargs']['columns'] == 1
    assert captured['rows'][0]['name'] == '1. 测试委托人'
    assert captured['rows'][0]['icon']
    assert '需求：小麦×1' in captured['rows'][0]['desc']


def test_npc_profiles_and_encounter_scene_design_are_structured() -> None:
    assert set(ironblood_farm.NPC_PROFILES) == {'laozhou', 'miaomiao', 'laotie'}
    assert ironblood_farm.NPC_PROFILES['miaomiao']['visual']
    assert 'fish' in ironblood_farm.NPC_ENCOUNTER_SCENES
    assert ironblood_farm.NPC_ENCOUNTER_SCENES['farm']['beats']


def test_npc_commission_rows_use_portrait_icons() -> None:
    rows = ironblood_farm._commission_template_rows('u1', {}, [{'id': 'c1', 'npc': '老周', 'line': '测试', 'req': {'小麦': 1}, 'farm_coins': 20}], '')
    assert rows[0]['icon'].endswith('laozhou_head.png')
    themed = ironblood_farm._commission_template_rows('u1', {}, [{'id': 'weekly', 'npc': '老铁（周一调度）', 'line': '测试', 'req': {'小麦': 1}, 'farm_coins': 20}], '')
    assert themed[0]['icon'].endswith('laotie_head.png')


def test_process_and_buildings_use_inventory_templates() -> None:
    calls = []
    original_render = ironblood_farm.render_farm_inventory_template
    try:
        def fake_render(title, rows, **kwargs):
            calls.append({'title': title, 'rows': list(rows), 'kwargs': dict(kwargs)})
            return f'/tmp/{len(calls)}.jpg'
        ironblood_farm.render_farm_inventory_template = fake_render
        user = {'stats': {}, 'farm_coins': 300, 'skills': {}, 'dex': {}, 'buildings': {'加工坊': 1}, 'terrain_free_changes': 1}
        process_reply = ironblood_farm._process_reply('u1', user, '农场加工')
        building_reply = ironblood_farm._buildings_reply(user)
    finally:
        ironblood_farm.render_farm_inventory_template = original_render
    assert process_reply == 'MEDIA:/tmp/1.jpg'
    assert building_reply == 'MEDIA:/tmp/2.jpg'
    assert calls[0]['title'] == '铁血农场｜加工'
    assert calls[0]['kwargs']['columns'] == 2
    assert any(row['name'] == '军需面包' and row.get('icon') for row in calls[0]['rows'])
    assert calls[1]['title'] == '铁血农场｜建筑'
    assert calls[1]['kwargs']['columns'] == 2
    assert any(row['name'] == '加工坊' and row.get('icon') for row in calls[1]['rows'])


def test_npc_encounter_uses_portrait_hud_media_path() -> None:
    original_hud = ironblood_farm._npc_event_hud_reply
    try:
        ironblood_farm._npc_event_hud_reply = _ORIGINAL_NPC_EVENT_HUD_REPLY
        user = {'energy': 10, 'energy_date': ironblood_farm._today(), 'energy_updated_at': ironblood_farm.beijing_iso(), 'fields': [], 'stats': {}, 'dex': {}, 'npc_meta': {'encounter': {'date': ironblood_farm._today(), 'count': 1, 'active': {'npc_id': 'miaomiao', 'npc': '喵喵', 'line': '测试偶遇', 'opt1': {'text': '稳一点', 'coin': 1, 'aff': 1}, 'opt2': {'text': '赌一下', 'coin': 0, 'aff': 2}}}}}
        reply = ironblood_farm._resolve_npc_encounter('u1', user, '偶遇')
    finally:
        ironblood_farm._npc_event_hud_reply = original_hud
    assert reply.startswith('MEDIA:')


def test_all_dex_item_names_have_asset_icons() -> None:
    names = {str(item['name']) for item in ironblood_farm.CROPS + ironblood_farm.FISH + ironblood_farm.JUNK}
    names |= set(ironblood_farm.FISH_KING_NAMES)
    for recipe in ironblood_farm.PROCESS_RECIPES.values():
        names |= {str(k) for k in dict(recipe.get('out') or {})}
    for spec in ironblood_farm.CROP_MUTATIONS.values():
        names.add(str(spec.get('name') or ''))
    missing = sorted(name for name in names if name and not ironblood_farm._asset_icon_path(name))
    assert missing == []


def test_batch_planting_uses_one_growth_time_baseline() -> None:
    original_count = ironblood_farm._warehouse_count
    original_apply = ironblood_farm.warehouse_apply_changes
    original_growth = ironblood_farm._growth_minutes_for_user
    original_event = ironblood_farm._maybe_farm_event
    original_hud = ironblood_farm._farm_scene_hud_reply
    try:
        ironblood_farm._warehouse_count = lambda _uid, name: 3 if name == '小麦种子' else 0
        ironblood_farm.warehouse_apply_changes = lambda *_args, **_kwargs: {}
        calls = []
        def fake_growth(_crop, planting_level, _uid, user):
            calls.append((int(planting_level), int(user.get('energy', 0) or 0)))
            return 30 + int(planting_level) + int(user.get('energy', 0) or 0)
        ironblood_farm._growth_minutes_for_user = fake_growth
        ironblood_farm._maybe_farm_event = lambda: ''
        ironblood_farm._farm_scene_hud_reply = lambda *_args, **_kwargs: 'HUD'
        user = {
            'energy': 10,
            'energy_date': ironblood_farm._today(),
            'energy_updated_at': ironblood_farm.beijing_iso(),
            'fields': [{'slot': i, 'crop': ''} for i in range(1, 4)],
            'stats': {},
            'skills': {'planting': 19},
            'dex': {},
            'buffs': {},
        }
        reply = ironblood_farm._farm('u1', user, '种植 小麦 3')
    finally:
        ironblood_farm._warehouse_count = original_count
        ironblood_farm.warehouse_apply_changes = original_apply
        ironblood_farm._growth_minutes_for_user = original_growth
        ironblood_farm._maybe_farm_event = original_event
        ironblood_farm._farm_scene_hud_reply = original_hud
    assert reply == 'HUD'
    ready_times = {field['ready_at'] for field in user['fields'][:3]}
    assert len(ready_times) == 1
    assert calls == [(0, 10)]



if __name__ == '__main__':
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        test_uninitialized_farm_routes_to_terrain_selection(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_new_farm_selection_passes_center_newbie_guide(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_existing_farm_without_init_flag_is_not_forced_to_reselect(Path(d))
    test_farm_house_level_five_uses_stage_five_assets()
    test_farm_scene_backgrounds_keep_crop_anchor_soil_alignment()
    with tempfile.TemporaryDirectory() as d:
        test_farm_selection_image_cache_tracks_latest_background_assets(Path(d))
    test_weather_panel_layout_keeps_long_description_inside_box()
    test_weather_panel_keeps_sentence_period_with_previous_text()
    test_new_crops_and_processing_chains_are_registered()
    test_crops_sell_above_seed_plus_energy_cost()
    test_processed_products_sell_above_materials_plus_energy_cost()
    test_processing_profit_floor_increases_by_recipe_level()
    test_rotation_and_continuous_crop_state()
    test_rotation_is_per_field_not_across_field_slots()
    test_crop_mutation_probability_is_rare()
    test_crop_base_growth_times_are_tripled_for_slow_economy()
    test_crop_bonus_weather_does_not_cap_long_crop_growth_to_energy_recovery()
    test_military_bean_return_is_not_top_crop_outlier()
    test_care_speedup_is_five_percent_per_action()
    test_high_value_crop_seed_products_are_registered_and_visible()
    test_level_unlocked_crops_do_not_require_planting_specialization()
    test_fertilizer_no_longer_increases_crop_quantity()
    test_continuous_crop_penalty_can_reduce_single_yield_crop_to_zero()
    test_disease_penalty_can_reduce_single_yield_crop_to_zero()
    test_harvest_can_emit_mutation_without_disease_or_continuous_penalty()
    test_rain_weather_auto_waters_planted_fields_once()
    test_manual_watering_after_rain_auto_watering_is_not_needed()
    test_farm_scene_hud_info_includes_operation_and_event()
    test_farm_scene_hud_still_shows_operation_when_event_does_not_trigger()
    test_care_hud_lists_success_lines()
    test_harvest_hud_lists_harvested_items()
    test_today_order_and_commission_event_pools_are_expanded()
    test_farm_task_header_avoids_duplicate_default_title()
    test_today_order_event_text_is_displayed()
    test_today_commission_board_displays_three_selectable_items()
    test_order_alias_is_merged_into_commission_with_note()
    test_commission_accept_submit_and_drop_flow()
    test_order_streak_unlocks_title()
    test_npc_encounter_expires_after_timeout()
    test_encounter_resolve_adds_next_day_commission_bias()
    test_npc_encounter_trigger_and_resolve()
    test_weekly_theme_commission_is_injected_into_board()
    test_visit_hosting_sets_next_day_commission_bias()
    test_commission_npc_weight_uses_bias()
    test_commission_bias_rollover_decays_by_one()
    test_commission_bias_cap_and_name_mapping()
    test_npc_affinity_tier_bonus_applies_to_commission_reward()
    test_npc_status_visit_and_weekly_story_commands()
    test_expired_npc_encounter_does_not_block_new_trigger()
    test_non_specialized_skill_gain_reports_effective_cap_and_keeps_raw_exp()
    test_specialized_skill_gains_faster_than_non_specialized()
    test_commission_board_uses_inventory_template_with_requirement_icons()
    test_npc_profiles_and_encounter_scene_design_are_structured()
    test_npc_commission_rows_use_portrait_icons()
    test_process_and_buildings_use_inventory_templates()
    test_npc_encounter_uses_portrait_hud_media_path()
    test_all_dex_item_names_have_asset_icons()
    test_batch_planting_uses_one_growth_time_baseline()
    print('OK: farm agriculture expansion verified')
