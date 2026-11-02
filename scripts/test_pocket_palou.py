#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from plugins.economy import asset_market
from plugins.economy import runtime_item_usage as item_usage
from plugins.niuniu import runtime as niuniu_duel
from plugins.pocket_palou.plugin import PocketPalouPlugin
from plugins.pocket_palou import runtime as p
from alyx_plugin_sdk import FrameworkBridge, PluginServices


class LowRng:
    def randint(self, _lo: int, _hi: int) -> int:
        return 1

    def uniform(self, _lo: float, _hi: float) -> float:
        return 0.0

    def choice(self, seq):
        return seq[0]


def _ctx(user_id: str, target_id: str = 'u2', target_name: str = '乙') -> dict:
    return {
        'scene': 'group',
        'group_id': '111840729',
        'user_id': user_id,
        'display_name': '甲',
        'message_segments': [
            {'type': 'text', 'data': {'text': '捕捉 '}},
            {'type': 'at', 'data': {'qq': target_id, 'name': target_name}},
        ],
    }


def _patch_state(root: Path):
    old = (p.STATE_PATH, p.LOCK_PATH)
    p.STATE_PATH = root / 'pocket_palou.json'
    p.LOCK_PATH = root / 'pocket_palou.lock'
    return old


def _restore_state(old) -> None:
    p.STATE_PATH, p.LOCK_PATH = old


def _patch_inventory(initial: dict[tuple[str, str], int] | None = None):
    stock = dict(initial or {})
    old = (
        p.warehouse_item_count,
        p.warehouse_apply_changes,
        p.fund_grant_user,
        p.fund_receive_user,
        p.niuniu_length,
        p._niuniu_lengths,
    )

    def item_count(user_id: str, item_id: str) -> int:
        return int(stock.get((str(user_id), str(item_id)), 0))

    def apply_changes(user_id: str, adds=None, removes=None, **_kwargs):
        for item_id, qty in (adds or {}).items():
            stock[(str(user_id), str(item_id))] = item_count(user_id, item_id) + int(qty)
        for item_id, qty in (removes or {}).items():
            key = (str(user_id), str(item_id))
            if item_count(user_id, item_id) < int(qty):
                raise p.WarehouseError('insufficient')
            stock[key] = item_count(user_id, item_id) - int(qty)
        return {'ok': True}

    grants: list[tuple[str, int, str]] = []

    def fund_receive_user(user_id: str, amount: int, reason: str, **_kwargs):
        grants.append((str(user_id), -int(amount), str(reason)))
        return {'available': 99, 'balance': 99}, {'tx_id': 'test'}

    def fund_grant_user(user_id: str, amount: int, reason: str, operator_user_id=None, **_kwargs):
        grants.append((str(user_id), int(amount), str(reason)))
        return {'available': 99, 'balance': 99}, {'tx_id': 'test'}

    def niuniu_length(_group_id: str, user_id: str) -> int:
        return {'u1': 100, 'u2': 200, 'u3': 50}.get(str(user_id), 60)

    def niuniu_lengths(group_id: str, user_ids) -> dict[str, int]:
        return {str(user_id): niuniu_length(group_id, str(user_id)) for user_id in user_ids}

    p.warehouse_item_count = item_count
    p.warehouse_apply_changes = apply_changes
    p.fund_grant_user = fund_grant_user
    p.fund_receive_user = fund_receive_user
    p.niuniu_length = niuniu_length
    p._niuniu_lengths = niuniu_lengths
    return old, stock, grants


def _restore_inventory(old) -> None:
    (
        p.warehouse_item_count,
        p.warehouse_apply_changes,
        p.fund_grant_user,
        p.fund_receive_user,
        p.niuniu_length,
        p._niuniu_lengths,
    ) = old


def test_master_ball_is_resistible() -> None:
    assert p.capture_rate('master', length=200, level=10) == 70
    assert p.capture_rate('normal', length=200, level=10) == 10


def test_exp_curve_and_skill_candidates() -> None:
    user = {'level': 0, 'exp': 0, 'base_type': 'niuma', 'skill_type': 'niuma', 'skill_power': 30, 'skill_name': '工位撞击'}
    assert p._grant_exp(user, 4, LowRng()) == {'gained': 4, 'levels': 0, 'skills': []}
    assert user['level'] == 0 and user['exp'] == 4
    result = p._grant_exp(user, 1, LowRng())
    assert result['levels'] == 1 and user['level'] == 1 and user['exp'] == 0
    result = p._grant_exp(user, 10, LowRng())
    assert result['levels'] == 1 and user['level'] == 2 and user['exp'] == 0
    assert set(p.ATTRIBUTE_SKILLS) == {'niuma', 'mowan', 'maodie'}
    assert all(len(names) == 3 for table in p.ATTRIBUTE_SKILLS.values() for names in table.values())
    assert p._type_multiplier('mowan', 'maodie') == 2
    assert p._type_multiplier('maodie', 'niuma') == 2
    assert p._type_multiplier('niuma', 'mowan') == 2
    assert p.AUTO_SKILL_LEVELS == {0: 30, 10: 50, 20: 80, 30: 100, 40: 150}


def test_auto_skill_unlocks_at_configured_level_thresholds() -> None:
    thresholds = [(9, 10, 50), (19, 20, 80), (29, 30, 100), (39, 40, 150)]
    for start_level, expected_level, expected_power in thresholds:
        user = {
            'user_id': f'u{expected_level}',
            'level': start_level,
            'exp': p._exp_required(start_level) - 1,
            'base_type': 'mowan',
            'skill_type': 'mowan',
            'skill_power': p._auto_skill_power_for_level(start_level),
            'skill_name': p._skill_choices(p._auto_skill_power_for_level(start_level), 'mowan')[0],
        }
        result = p._grant_exp(user, 1, LowRng())
        assert result['levels'] == 1
        assert user['level'] == expected_level
        assert user['skill_power'] == expected_power
        assert user['skill_type'] == 'mowan'
        assert user['skill_name'] in p._skill_choices(expected_power, 'mowan')
        assert result['skills'] == [user['skill_name']]
    max_level_user = {
        'user_id': 'u50',
        'level': 49,
        'exp': p._exp_required(49) - 1,
        'base_type': 'niuma',
        'skill_type': 'niuma',
        'skill_power': 150,
        'skill_name': p._skill_choices(150, 'niuma')[0],
    }
    result = p._grant_exp(max_level_user, 1, LowRng())
    assert result['levels'] == 1
    assert result['skills'] == []
    assert max_level_user['level'] == 50
    assert max_level_user['skill_power'] == 150


def test_tm_unlocks_follow_auto_skill_level_pace() -> None:
    assert p.TM_UNLOCKS == {40: 0, 60: 10, 90: 20, 120: 30, 200: 40}
    assert p._available_skill_unlock(0) == '40技能机'
    assert p._available_skill_unlock(9) == '40技能机'
    assert p._available_skill_unlock(10) == '40技能机、60技能机'
    assert p._available_skill_unlock(19) == '40技能机、60技能机'
    assert p._available_skill_unlock(20) == '40技能机、60技能机、90技能机'


def test_duel_win_rate_floor_is_five_percent() -> None:
    assert p.DUEL_WIN_RATE_MIN == 5
    assert p._duel_win_rate(-1000, 1000) == 5
    assert p._duel_win_rate(1000, -1000) == p.DUEL_WIN_RATE_MAX == 90


def test_load_does_not_override_existing_skill_power() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        try:
            p.STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            p.STATE_PATH.write_text(
                json.dumps({
                    'version': 1,
                    'users': {
                        'u1': {
                            'user_id': 'u1',
                            'name': '甲',
                            'level': 10,
                            'base_type': 'niuma',
                            'skill_type': 'niuma',
                            'skill_power': 30,
                            'skill_name': '工位撞击',
                        },
                        'u2': {
                            'user_id': 'u2',
                            'name': '乙',
                            'level': 20,
                            'base_type': 'maodie',
                            'skill_type': 'maodie',
                            'skill_power': 90,
                            'skill_name': p._skill_choices(90, 'maodie')[0],
                        },
                    },
                    'groups': {},
                }),
                encoding='utf-8',
            )
            with p._StateLock():
                data = p._load_unlocked()
            assert data['users']['u1']['skill_power'] == 30
            assert data['users']['u1']['skill_name'] == '工位撞击'
            assert data['users']['u2']['skill_power'] == 90
            assert data['users']['u2']['skill_name'] in p._skill_choices(90, 'maodie')
        finally:
            _restore_state(old_state)


def test_short_duel_uses_self_when_no_palou_and_does_not_hijack_niuniu() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_gate = p.is_feature_enabled
        try:
            p.is_feature_enabled = lambda _group_id, _feature: True
            ctx = _ctx('u1')
            ctx['message_segments'][0]['data']['text'] = '对决 '
            direct = p.try_handle('对决 @乙', ctx)
            assert isinstance(direct, dict) and '【帕佬对决】' in str(direct.get('reply'))
            assert niuniu_duel._parse('对决 @乙', ctx) is None
            assert niuniu_duel._parse('决斗 @乙', ctx)['kind'] == 'duel'
            assert p._parse_kind('帕佬决斗 @乙', ctx) is None
            explicit = p.try_handle('帕佬对决 @乙', ctx)
            assert isinstance(explicit, dict) and '【帕佬对决】' in str(explicit.get('reply'))
        finally:
            p.is_feature_enabled = old_gate
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_capture_consumes_ball_and_returns_avatar() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:ball:master'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                reply = p._capture_reply(data, '111840729', 'u1', '甲', 'u2', '乙', 'master', LowRng())
                p._save_unlocked(data)
            assert '捕捉成功' in reply and 'MEDIA:https://q1.qlogo.cn/g?b=qq&nk=u2&s=640' in reply
            assert stock[('u1', 'palou:ball:master')] == 0
            with p._StateLock():
                data = p._load_unlocked()
            assert data['users']['u1']['trainer_palou_user_id'] == 'u2'
            assert data['users']['u1']['trainer_palou_user_ids'] == ['u2']
            assert data['users']['u1']['active_palou_user_id'] == 'u2'
            assert data['users']['u2']['owner_user_id'] == 'u1'
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_trainer_user_can_be_captured_by_another_trainer() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:ball:master'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                target = p._user(data, 'u2', '乙')
                target_palou = p._user(data, 'u3', '丙')
                target['trainer_palou_user_ids'] = ['u3']
                target['trainer_palou_user_id'] = 'u3'
                target['active_palou_user_id'] = 'u3'
                target_palou['owner_user_id'] = 'u2'
                reply = p._capture_reply(data, '111840729', 'u1', '甲', 'u2', '乙', 'master', LowRng())
                p._save_unlocked(data)
            assert '捕捉成功' in reply
            assert '已经是训练师' not in reply
            assert stock[('u1', 'palou:ball:master')] == 0
            assert data['users']['u1']['trainer_palou_user_ids'] == ['u2']
            assert data['users']['u2']['owner_user_id'] == 'u1'
            assert data['users']['u2']['trainer_palou_user_ids'] == ['u3']
            assert data['users']['u3']['owner_user_id'] == 'u2'
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_capture_rejects_own_palou_without_consuming_ball() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:ball:master'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['trainer_palou_user_id'] = 'u2'
                trainer['active_palou_user_id'] = 'u2'
                palou['owner_user_id'] = 'u1'
                reply = p._capture_reply(data, '111840729', 'u1', '甲', 'u2', '乙', 'master', LowRng())
            assert '已经是你的帕佬' in reply
            assert stock[('u1', 'palou:ball:master')] == 1
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_capture_rejects_other_trainers_palou_without_consuming_ball() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:ball:master'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                previous_owner = p._user(data, 'u9', '旧主')
                target = p._user(data, 'u2', '乙')
                spare = p._user(data, 'u4', '丁')
                previous_owner['trainer_palou_user_ids'] = ['u2', 'u4']
                previous_owner['trainer_palou_user_id'] = 'u2'
                previous_owner['active_palou_user_id'] = 'u2'
                target['owner_user_id'] = 'u9'
                target['trainer_palou_user_ids'] = ['u3']
                spare['owner_user_id'] = 'u9'
                reply = p._capture_reply(data, '111840729', 'u1', '甲', 'u2', '乙', 'master', LowRng())
            assert '已经被收服' in reply
            assert stock[('u1', 'palou:ball:master')] == 1
            assert data['users']['u2']['owner_user_id'] == 'u9'
            assert data['users']['u1'].get('trainer_palou_user_ids') in (None, [])
            assert data['users']['u9']['trainer_palou_user_ids'] == ['u2', 'u4']
            assert data['users']['u9']['active_palou_user_id'] == 'u2'
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_capture_uses_specific_ball_alias_before_generic_ball() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:ball:advanced'): 1})
        old_gate = p.is_feature_enabled
        try:
            p.is_feature_enabled = lambda _group_id, _feature: True
            ctx = _ctx('u1')
            ctx['message_segments'][0]['data']['text'] = '捕捉 '
            reply = p.try_handle('捕捉 @乙 高级帕佬球', ctx)
            assert isinstance(reply, dict) and '高级帕佬球' in str(reply.get('reply'))
            assert stock[('u1', 'palou:ball:advanced')] == 0
            assert stock.get(('u1', 'palou:ball:normal'), 0) == 3
            assert p._normalize_ball('捕捉 @乙 高级帕鲁球') == 'advanced'
            assert asset_market.find_purchase_product('高级帕鲁球')['item_id'] == 'palou:ball:advanced'
        finally:
            p.is_feature_enabled = old_gate
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_capture_without_ball_uses_lowest_available_ball() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:ball:advanced'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                p._user(data, 'u1', '甲')['starter_granted'] = True
                reply = p._capture_reply(data, '111840729', 'u1', '甲', 'u2', '乙', None, LowRng())
                p._save_unlocked(data)
            assert '用 高级帕佬球 收服了' in reply
            assert stock[('u1', 'palou:ball:advanced')] == 0
            assert data['groups']['111840729']['captures'][-1]['ball'] == 'advanced'
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_explicit_capture_ball_does_not_fall_back_to_higher_ball() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:ball:advanced'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                p._user(data, 'u1', '甲')['starter_granted'] = True
                reply = p._capture_reply(data, '111840729', 'u1', '甲', 'u2', '乙', 'normal', LowRng())
            assert '你没有 帕佬球' in reply
            assert stock[('u1', 'palou:ball:advanced')] == 1
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_master_user_is_capturable_but_bot_is_protected() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:ball:master'): 2})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                reply = p._capture_reply(data, '111840729', 'u1', '甲', '534612161', 'master', 'master', LowRng())
                deny = p._capture_reply(data, '111840729', 'u1', '甲', next(iter(p.BOT_QQ_IDS)), 'Alyx', 'master', LowRng())
                p._save_unlocked(data)
            assert '捕捉成功' in reply
            assert '保护光环' in deny
            assert stock[('u1', 'palou:ball:master')] == 1
            assert data['users']['534612161']['owner_user_id'] == 'u1'
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_noop_items_do_not_consume_inventory() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({
            ('u1', 'palou:item:release_contract'): 1,
            ('u1', 'palou:item:level_elixir'): 1,
        })
        try:
            reply = p.use_global_item('u1', '赎身契', '甲')
            assert '先收着' in str(reply)
            assert stock[('u1', 'palou:item:release_contract')] == 1
            with p._StateLock():
                data = p._load_unlocked()
                user = p._user(data, 'u1', '甲')
                user['level'] = p.MAX_LEVEL
                p._save_unlocked(data)
            reply = p.use_global_item('u1', '初级经验秘药', '甲')
            assert '还没有出战帕佬' in str(reply)
            assert stock[('u1', 'palou:item:level_elixir')] == 1
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_exp_elixir_grants_twenty_exp_to_active_palou() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:item:level_elixir'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['active_palou_user_id'] = 'u2'
                palou['owner_user_id'] = 'u1'
                palou['level'] = 2
                palou['exp'] = 0
                p._save_unlocked(data)
            reply = p.use_global_item('u1', '初级经验秘药', '甲')
            with p._StateLock():
                data = p._load_unlocked()
                palou = data['users']['u2']
            assert '已使用初级经验秘药' in str(reply)
            assert '+20 exp' in str(reply)
            assert palou['level'] == 3
            assert palou['exp'] == 5
            assert stock[('u1', 'palou:item:level_elixir')] == 0
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_master_ball_blocks_escape_and_release_contract_without_consuming_item() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u2', 'palou:item:release_contract'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['trainer_palou_user_id'] = 'u2'
                trainer['active_palou_user_id'] = 'u2'
                palou['owner_user_id'] = 'u1'
                palou['ball_type'] = 'master'
                palou.pop('no_escape_until', None)
                p._save_unlocked(data)

            escape_reply = p._escape_reply(data, '111840729', 'u2', '乙', LowRng())
            contract_reply = p.use_global_item('u2', '赎身契', '乙')

            assert '永久封锁逃跑' in escape_reply and '赎身契也无法解除' in escape_reply
            assert contract_reply == escape_reply
            assert stock[('u2', 'palou:item:release_contract')] == 1
            with p._StateLock():
                saved = p._load_unlocked()
            assert saved['users']['u2']['owner_user_id'] == 'u1'
            assert saved['users']['u2']['ball_type'] == 'master'
            assert 'last_escape_attempt_at' not in saved['users']['u2']
            assert saved['users']['u1']['trainer_palou_user_ids'] == ['u2']

            saved['users']['u2']['ball_type'] = 'advanced'
            with p._StateLock():
                p._save_unlocked(saved)
            normal_contract_reply = p.use_global_item('u2', '赎身契', '乙')
            assert '逃跑成功' in str(normal_contract_reply)
            assert stock[('u2', 'palou:item:release_contract')] == 0
            with p._StateLock():
                released = p._load_unlocked()
            assert 'owner_user_id' not in released['users']['u2']
            assert released['users']['u1'].get('trainer_palou_user_ids') in (None, [])
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)

def test_shop_catalog_includes_palou_items() -> None:
    product = asset_market.find_purchase_product('牛马60技能机')
    assert product and product['item_id'] == 'palou:tm:60' and product['price'] == 40
    product = asset_market.find_purchase_product('魔丸60技能机')
    assert product and product['item_id'] == 'palou:tm:mowan:60' and product['price'] == 40
    assert asset_market.find_purchase_product('60技能机') is None
    product = asset_market.find_purchase_product('大师球')
    assert product and product['item_id'] == 'palou:ball:master' and product['price'] == 999
    master_row = next(row for row in p._shop_rows() if row['name'] == '大师帕佬球')
    assert master_row['price'] == '999 帕佬币'
    product = asset_market.find_purchase_product('赎身契')
    assert product and product['item_id'] == 'palou:item:release_contract' and product['price'] == 300
    product = asset_market.find_purchase_product('初级经验秘药')
    assert product and product['item_id'] == 'palou:item:level_elixir' and product['price'] == 50
    legacy_product = asset_market.find_purchase_product('初级经验提升秘药')
    assert legacy_product and legacy_product['item_id'] == 'palou:item:level_elixir'
    assert asset_market.parse_trade_request('购买帕佬球3', action_words=('购买',)) == ('帕佬球', 3)
    assert asset_market.parse_trade_request('购买牛马60技能机', action_words=('购买',)) == ('牛马60技能机', 1)
    generic_name, _generic_count = asset_market.parse_trade_request('购买60技能机', action_words=('购买',))
    assert asset_market.find_purchase_product(generic_name) is None
    name, count = asset_market.parse_trade_request('帕佬商店 购买 超级帕佬球 2', action_words=('购买',))
    assert (name, count) == ('超级帕佬球', 2)
    assert item_usage._item_request('使用赎身契') == ('赎身契', 1)
    assert item_usage._item_request('使用方法是什么') is None


def test_legendary_announcement_tick_uses_beijing_daily_and_signature_gate() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_groups = p.get_groups_for_feature
        try:
            p.get_groups_for_feature = lambda _feature: ['111840729']
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                rival = p._user(data, 'u3', '丙')
                rival_palou = p._user(data, 'u4', '丁')
                trainer['level'] = 5
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['palou_coins'] = 130
                palou['owner_user_id'] = 'u1'
                palou['level'] = 12
                palou['stats'] = {'duel_wins': 3}
                rival['level'] = 2
                rival['trainer_palou_user_ids'] = ['u4']
                rival['palou_coins'] = 90
                rival_palou['owner_user_id'] = 'u3'
                rival_palou['level'] = 4
                p._save_unlocked(data)
            dry = p.legendary_announcement_tick(dry_run=True)
            assert dry['due'] == 1 and dry['sent'] == 0 and dry['groups'] == ['111840729']
            sent: list[tuple[str, str]] = []
            result = p.legendary_announcement_tick(send_func=lambda gid, text, **_kwargs: sent.append((gid, text)) or {'success': True})
            assert result['sent'] == 1 and sent and '今日帕佬公告' in sent[0][1]
            assert '训练师排行 TOP3' in sent[0][1]
            assert '1. 甲｜持有1只｜总Lv12｜胜场3｜130帕佬币' in sent[0][1]
            assert '大师帕佬球捕捉率' in sent[0][1]
            assert '普通球捕捉率' not in sent[0][1]
            second = p.legendary_announcement_tick(send_func=lambda gid, text, **_kwargs: {'success': True})
            assert second['due'] == 0 and second['sent'] == 0
            with p._StateLock():
                data = p._load_unlocked()
                assert data['groups']['111840729']['legendary_signature']
                data['users']['u5'] = {'user_id': 'u5', 'name': '戊', 'level': 80}
                p._save_unlocked(data)
            changed: list[tuple[str, str]] = []
            third = p.legendary_announcement_tick(send_func=lambda gid, text, **_kwargs: changed.append((gid, text)) or {'success': True})
            assert third['sent'] == 1 and changed and '戊' in changed[0][1]
            assert '【神兽榜更新】' in changed[0][1]
            assert '戊上升到第1位' in changed[0][1]
            assert '目前排名：\n1. 戊' in changed[0][1]
            assert '大师帕佬球捕捉率' in changed[0][1]
            assert '普通球捕捉率' not in changed[0][1]
            assert '今日帕佬公告' not in changed[0][1]
            assert '训练师排行 TOP3' not in changed[0][1]
            group = {'legendary_announced_at': '2026-07-28T23:59:00+08:00', 'legendary_signature': 'u1|u2|u3'}
            assert p._legendary_announcement_due(group, 'u1|u2|u3', now=p.datetime.fromisoformat('2026-07-28T23:59:30+08:00')) is False
            assert p._legendary_announcement_due(group, 'u1|u2|u3', now=p.datetime.fromisoformat('2026-07-29T00:00:01+08:00')) is True
        finally:
            p.get_groups_for_feature = old_groups
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_legendary_announcement_uses_single_feature_group_targets() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            target_group_id = '1138387946'
            control_group_id = '111840729'
            expected_groups = p.get_groups_for_feature(p.FEATURE_NAME)
            assert target_group_id not in expected_groups
            assert control_group_id in expected_groups
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['level'] = 5
                palou['owner_user_id'] = 'u1'
                palou['level'] = 12
                p._save_unlocked(data)
            sent: list[str] = []
            result = p.legendary_announcement_tick(send_func=lambda gid, _text, **_kwargs: sent.append(gid) or {'success': True})
            assert result['sent'] == len(expected_groups)
            assert sent == expected_groups
            assert target_group_id not in result['groups']
            assert control_group_id in result['groups']
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_visible_replies_prefer_group_nicknames_over_user_ids() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_profile = p.load_user_profile
        old_render = p.render_farm_inventory_template
        old_avatar = p._palou_avatar_icon_path
        rendered: dict[str, object] = {}
        try:
            profiles = {
                'u1': {'groups_seen': {'111840729': {'last_card': '甲群名片'}}},
                'u2': {'groups_seen': {'111840729': {'last_card': '乙群名片'}}},
            }
            p.load_user_profile = lambda uid: profiles.get(str(uid), {})
            p._palou_avatar_icon_path = lambda uid, name='': f'/tmp/avatar-{uid}.jpg'
            def fake_render(title, items, **kwargs):
                rendered['title'] = title
                rendered['items'] = items
                rendered['kwargs'] = kwargs
                return '/tmp/palou-status.jpg'
            p.render_farm_inventory_template = fake_render
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1')
                palou = p._user(data, 'u2')
                trainer['trainer_palou_user_id'] = 'u2'
                palou['owner_user_id'] = 'u1'
                p._save_unlocked(data)
            with p._StateLock():
                data = p._load_unlocked()
                reply = p._status_reply(data, '111840729', 'u1', 'u1')
            assert reply == 'MEDIA:/tmp/palou-status.jpg'
            assert rendered['title'] == '甲群名片的帕佬'
            names = ' '.join(str(row.get('name') or '') for row in rendered['items'])
            assert '1. 乙群名片' in names
            assert 'u1' not in names and 'u2' not in names
        finally:
            p._palou_avatar_icon_path = old_avatar
            p.render_farm_inventory_template = old_render
            p.load_user_profile = old_profile
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_status_and_learning_target_owned_palou() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:tm:mowan:60'): 1})
        old_render = p.render_farm_inventory_template
        old_avatar = p._palou_avatar_icon_path
        rendered: dict[str, object] = {}
        try:
            p._palou_avatar_icon_path = lambda uid, name='': f'/tmp/avatar-{uid}.jpg'
            def fake_render(title, items, **kwargs):
                rendered['title'] = title
                rendered['items'] = items
                rendered['kwargs'] = kwargs
                return '/tmp/palou-status.jpg'
            p.render_farm_inventory_template = fake_render
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                trainer['trainer_palou_user_id'] = 'u2'
                trainer['level'] = 0
                trainer['skill_power'] = 30
                palou['owner_user_id'] = 'u1'
                palou['level'] = 20
                palou['skill_power'] = 50
                palou['stats'] = {'duel_wins': 3, 'duel_losses': 1}
                palou['work_until'] = p._iso(p._now() + p.timedelta(minutes=45))
                palou['work_reward_palou_coins'] = 30
                p._save_unlocked(data)
            with p._StateLock():
                data = p._load_unlocked()
                status = p._status_reply(data, '111840729', 'u1', '甲')
                reply = p._learn_reply(data, '111840729', 'u1', '甲', '学习魔丸60技能机 @乙', [{'user_id': 'u2', 'name': '乙'}], LowRng())
                p._save_unlocked(data)
            assert status == 'MEDIA:/tmp/palou-status.jpg'
            assert rendered['title'] == '甲的帕佬'
            assert rendered['kwargs']['subtitle'] == '帕佬币 100｜持有 1/3｜胜率 75.0%（3胜1负）'
            items = rendered['items']
            assert items[0]['name'] == '1. 乙'
            assert items[0]['icon'] == '/tmp/avatar-u2.jpg'
            assert 'Lv20/50' in items[0]['meta']
            assert '牛牛200' in items[0]['meta']
            assert items[0]['tag'] == '出战'
            assert '打工中至' in items[0]['desc']
            assert '预计+30帕佬币' in items[0]['desc']
            assert '可学 40技能机、60技能机、90技能机' in items[0]['desc']
            assert '学习成功：乙 学会了 魔丸系技能「饭勺重拳」（威力60）。底层属性仍为' in reply
            assert stock[('u1', 'palou:tm:mowan:60')] == 0
            with p._StateLock():
                data = p._load_unlocked()
            assert data['users']['u2']['skill_power'] == 60
            assert data['users']['u2']['skill_type'] == 'mowan'
            assert data['users']['u2']['skill_name'] == '饭勺重拳'
            assert data['users']['u1']['skill_power'] == 30
        finally:
            p._palou_avatar_icon_path = old_avatar
            p.render_farm_inventory_template = old_render
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_learning_requires_owned_palou_and_keeps_tm() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:tm:40'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                reply = p._learn_reply(data, '111840729', 'u1', '甲', '学习40技能机', [], LowRng())
            assert '格式：学习' in reply
            assert stock[('u1', 'palou:tm:40')] == 1
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_learning_requires_mentioned_owned_palou_and_repairs_self_tm() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:tm:40'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                outsider = p._user(data, 'u3', '丙')
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['trainer_palou_user_id'] = 'u2'
                trainer['active_palou_user_id'] = 'u2'
                trainer['skill_power'] = 40
                trainer['skill_name'] = '地铁冲锋'
                palou['owner_user_id'] = 'u1'
                outsider['level'] = 50
                p._save_unlocked(data)
            with p._StateLock():
                data = p._load_unlocked()
            assert data['users']['u2']['skill_power'] == 40
            assert data['users']['u1']['skill_power'] == 30
            with p._StateLock():
                data = p._load_unlocked()
                reply = p._learn_reply(data, '111840729', 'u1', '甲', '学习40技能机 @丙', [{'user_id': 'u3', 'name': '丙'}], LowRng())
            assert '只能让自己持有的帕佬学习' in reply
            assert stock[('u1', 'palou:tm:40')] == 1
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_three_palou_list_and_active_selection() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_render = p.render_farm_inventory_template
        old_avatar = p._palou_avatar_icon_path
        rendered: dict[str, object] = {}
        try:
            p._palou_avatar_icon_path = lambda uid, name='': f'/tmp/avatar-{uid}.jpg'
            def fake_render(title, items, **kwargs):
                rendered['title'] = title
                rendered['items'] = items
                rendered['kwargs'] = kwargs
                return '/tmp/palou-status.jpg'
            p.render_farm_inventory_template = fake_render
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                ids = ['u2', 'u3', 'u4']
                trainer['trainer_palou_user_ids'] = ids
                trainer['active_palou_user_id'] = 'u3'
                for uid, name in zip(ids, ['乙', '丙', '丁']):
                    palou = p._user(data, uid, name)
                    palou['owner_user_id'] = 'u1'
                status = p._status_reply(data, '111840729', 'u1', '甲')
                battle = p._battle_reply(data, '111840729', 'u1', '甲', 'u2', '乙')
                p._save_unlocked(data)
            assert status == 'MEDIA:/tmp/palou-status.jpg'
            assert rendered['kwargs']['subtitle'] == '帕佬币 100｜持有 3/3｜胜率 暂无'
            items = rendered['items']
            assert [row['name'] for row in items] == ['1. 乙', '2. 丙', '3. 丁']
            assert [row['icon'] for row in items] == ['/tmp/avatar-u2.jpg', '/tmp/avatar-u3.jpg', '/tmp/avatar-u4.jpg']
            assert [row['tag'] for row in items] == ['帕佬', '出战', '帕佬']
            assert '底层' in items[0]['desc']
            assert items[0]['desc'].count('技能') == 2
            assert '牛马40技能机' not in items[0]['desc']
            assert '魔丸40技能机' not in items[0]['desc']
            assert '耄耋40技能机' not in items[0]['desc']
            assert '可学 40技能机' in items[0]['desc']
            assert '出战设置完成：乙' in battle
            with p._StateLock():
                data = p._load_unlocked()
            assert data['users']['u1']['active_palou_user_id'] == 'u2'
        finally:
            p._palou_avatar_icon_path = old_avatar
            p.render_farm_inventory_template = old_render
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_status_text_fallback_includes_trainer_win_rate() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_render = p.render_farm_inventory_template
        try:
            p.render_farm_inventory_template = lambda *_args, **_kwargs: ''
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                trainer['trainer_palou_user_ids'] = ['u2']
                palou['owner_user_id'] = 'u1'
                palou['stats'] = {'duel_wins': 2, 'duel_losses': 2}
                reply = p._status_reply(data, '111840729', 'u1', '甲')
            assert '帕佬币：100｜持有 1/3｜胜率 50.0%（2胜2负）' in reply
        finally:
            p.render_farm_inventory_template = old_render
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_type_tm_icons_are_attribute_specific() -> None:
    expected = {
        '牛马60技能机': 'palou_tm_niuma_60.png',
        '魔丸60技能机': 'palou_tm_mowan_60.png',
        '耄耋60技能机': 'palou_tm_maodie_60.png',
    }
    icons = {}
    for name, filename in expected.items():
        path = Path(p._asset_icon_path(name))
        assert path.name == filename
        assert path.exists()
        icons[name] = path.name
    assert len(set(icons.values())) == 3


def test_release_owned_palou_without_escape_penalty() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_gate = p.is_feature_enabled
        try:
            p.is_feature_enabled = lambda _group_id, _feature: True
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                trainer['trainer_palou_user_ids'] = ['u2', 'u3']
                trainer['active_palou_user_id'] = 'u2'
                palou = p._user(data, 'u2', '乙')
                palou['owner_user_id'] = 'u1'
                palou['captured_at'] = p._iso()
                palou['no_escape_until'] = p._iso()
                palou['ball_type'] = 'advanced'
                palou['level'] = 20
                palou['skill_power'] = 60
                palou['skill_name'] = '加班重拳'
                other = p._user(data, 'u3', '丙')
                other['owner_user_id'] = 'u1'
                outsider = p._user(data, 'u4', '丁')
                outsider['owner_user_id'] = 'u9'
                p._save_unlocked(data)
            ctx = _ctx('u1', 'u2', '乙')
            reply = p.try_handle('放生 @乙', ctx)
            assert isinstance(reply, dict) and '放生成功' in str(reply.get('reply'))
            with p._StateLock():
                data = p._load_unlocked()
            assert data['users']['u1']['trainer_palou_user_ids'] == ['u3']
            assert data['users']['u1']['active_palou_user_id'] == 'u3'
            assert 'owner_user_id' not in data['users']['u2']
            assert 'captured_at' not in data['users']['u2']
            assert data['users']['u2']['level'] == 20
            assert data['users']['u2']['skill_power'] == 60
            assert data['users']['u2']['skill_name'] == '加班重拳'
            deny = p._release_reply(data, '111840729', 'u1', '甲', 'u4', '丁')
            assert '只能放生自己持有' in deny
        finally:
            p.is_feature_enabled = old_gate
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_work_completion_tick_settles_and_sends_group_reminder() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['palou_coins'] = 100
                palou = p._user(data, 'u2', '乙')
                palou['owner_user_id'] = 'u1'
                work = p._work_reply(data, '111840729', 'u1', '甲', 'u2', '乙')
                assert '预计收益' in work
                assert palou['work_group_id'] == '111840729'
                palou['work_until'] = p._iso(p._now() - p.timedelta(seconds=1))
                p._save_unlocked(data)
            sent: list[tuple[str, str, list[str]]] = []
            result = p.work_completion_tick(
                send_func=lambda gid, text, **kwargs: sent.append((gid, text, kwargs.get('mention_user_ids') or [])) or {'success': True}
            )
            assert result['settled'] == 1 and result['sent'] == 1
            assert grants == []
            assert sent == [('111840729', '乙 打工完成，给主人带回 30 帕佬币。', ['u1'])]
            with p._StateLock():
                data = p._load_unlocked()
            assert data['users']['u1']['palou_coins'] == 130
            assert 'work_until' not in data['users']['u2']
            assert 'work_owner_user_id' not in data['users']['u2']
            assert 'work_group_id' not in data['users']['u2']
            assert 'work_reward_palou_coins' not in data['users']['u2']
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_work_completion_suppresses_disabled_group_but_settles() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            assert p.is_feature_enabled('1138387946', p.FEATURE_NAME) is False
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                trainer['trainer_palou_user_ids'] = ['u2']
                palou = p._user(data, 'u2', '乙')
                palou['owner_user_id'] = 'u1'
                p._work_reply(data, '1138387946', 'u1', '甲', 'u2', '乙')
                palou['work_until'] = p._iso(p._now() - p.timedelta(seconds=1))
                p._save_unlocked(data)
            sent: list[tuple[str, str]] = []
            result = p.work_completion_tick(send_func=lambda gid, text, **_kwargs: sent.append((gid, text)) or {'success': True})
            assert result['settled'] == 1 and result['sent'] == 0
            assert sent == []
            with p._StateLock():
                data = p._load_unlocked()
            assert data['users']['u1']['palou_coins'] == 130
            assert 'work_until' not in data['users']['u2']
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_palou_coin_recharge_and_purchase() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                user = p._user(data, 'u1', '甲')
                assert p._palou_coin_balance(user) == 100
                recharge = p._recharge_reply(data, 'u1', '甲', '帕佬币充值2')
                p._save_unlocked(data)
            assert '获得 20 帕佬币' in recharge
            assert grants == [('u1', -2, '口袋帕佬币充值 2')]
            wallet, _tx = p.spend_palou_coins_for_purchase('u1', 20, 'test purchase')
            assert int(wallet['palou_coins']) == 100
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_palou_coin_withdraw_uses_100_to_1_and_daily_cap_is_five_merit() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                user = p._user(data, 'u1', '甲')
                user['palou_coins'] = 1200
                withdraw = p._withdraw_reply(data, 'u1', '甲', '帕佬币提现11')
                second = p._withdraw_reply(data, 'u1', '甲', '帕佬币提现1')
                p._save_unlocked(data)
            assert '提现成功：消耗 500 帕佬币，获得 5 功勋' in withdraw
            assert '今日剩余可提现 0 功勋' in withdraw
            assert '今日提现额度已用完' in second
            assert data['users']['u1']['palou_coins'] == 700
            assert data['users']['u1']['palou_withdraw_daily']['withdrawn_merit'] == 5
            assert grants == [('u1', 5, '口袋帕佬币提现 5')]
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_transfers_palou_coins_from_losing_trainer() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                actor_palou = p._user(data, 'u2', '乙')
                target = p._user(data, 'u3', '丙')
                target_palou = p._user(data, 'u4', '丁')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['trainer_palou_user_id'] = 'u2'
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                actor_palou['owner_user_id'] = 'u1'
                actor_palou['level'] = 5
                target['trainer_palou_user_ids'] = ['u4']
                target['trainer_palou_user_id'] = 'u4'
                target['active_palou_user_id'] = 'u4'
                target['palou_coins'] = 100
                target_palou['owner_user_id'] = 'u3'
                target_palou['level'] = 0
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', LowRng())
                p._save_unlocked(data)
            assert '赢取 10 帕佬币' in str(reply)
            assert '胜方今日净值 +10/50' in str(reply)
            assert '败方今日净值 -10/50' in str(reply)
            assert '发起方胜率' in str(reply) and '判定 0.0' in str(reply)
            assert '⚔️ 乙 Lv' in str(reply)
            assert '⚔️ 出战：' not in str(reply)
            assert '📊 发起方胜率' in str(reply)
            assert str(reply).count('————————————') == 2
            assert '🎉 乙击败 丁' in str(reply)
            assert '🎉 胜者：' not in str(reply)
            assert '🎁 乙 获得 1 exp' in str(reply)
            assert '🎁 奖励：' not in str(reply)
            assert '使用牛马系技能「' in str(reply)
            assert '牛马系使用技能「' not in str(reply)
            assert data['users']['u1']['palou_coins'] == 110
            assert data['users']['u3']['palou_coins'] == 90
            duel = data['groups']['111840729']['duels'][-1]
            assert duel['palou_coin_reward'] == 10
            assert duel['palou_coin_result']['winner_daily_net'] == 10
            assert duel['palou_coin_result']['loser_daily_net'] == -10
            assert duel['actor_palou_id'] == 'u2'
            assert duel['target_palou_id'] == 'u4'
            assert duel['actor_win_rate'] >= 50
            assert duel['roll'] == 0.0
            assert duel['actor_win'] is True
            assert duel['actor_combat']['length'] == 200
            assert duel['target_combat']['length'] == 60
            assert 'score' in duel['actor_combat'] and 'jitter' in duel['target_combat']
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_no_palou_coins_when_actor_overlevels_target_by_more_than_five_and_wins() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                actor_palou = p._user(data, 'u2', '乙')
                target = p._user(data, 'u3', '丙')
                target_palou = p._user(data, 'u4', '丁')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                actor_palou['owner_user_id'] = 'u1'
                actor_palou['level'] = 6
                target['trainer_palou_user_ids'] = ['u4']
                target['active_palou_user_id'] = 'u4'
                target['palou_coins'] = 100
                target_palou['owner_user_id'] = 'u3'
                target_palou['level'] = 0
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', LowRng())
                p._save_unlocked(data)
            assert '主动挑战方帕佬等级高出对手超过5级' in str(reply)
            assert data['users']['u1']['palou_coins'] == 100
            assert data['users']['u3']['palou_coins'] == 100
            duel = data['groups']['111840729']['duels'][-1]
            assert duel['palou_coin_reward'] == 0
            assert duel['palou_coin_result']['reason'] == '主动挑战方帕佬等级高出对手超过5级，本次不获得帕佬币。'
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_transfers_palou_coins_when_overleveled_target_defends_and_wins() -> None:
    class HighRng(LowRng):
        def uniform(self, _lo: float, _hi: float) -> float:
            return float(_hi)

    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                actor_palou = p._user(data, 'u2', '乙')
                target = p._user(data, 'u3', '丙')
                target_palou = p._user(data, 'u4', '丁')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                actor_palou['owner_user_id'] = 'u1'
                actor_palou['level'] = 0
                target['trainer_palou_user_ids'] = ['u4']
                target['active_palou_user_id'] = 'u4'
                target['palou_coins'] = 100
                target_palou['owner_user_id'] = 'u3'
                target_palou['level'] = 6
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', HighRng())
                p._save_unlocked(data)
            assert '赢取 10 帕佬币' in str(reply)
            assert data['users']['u1']['palou_coins'] == 90
            assert data['users']['u3']['palou_coins'] == 110
            duel = data['groups']['111840729']['duels'][-1]
            assert duel['actor_win'] is False
            assert duel['palou_coin_reward'] == 10
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_reads_niuniu_lengths_once() -> None:
    class DummyLock:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    calls = 0
    old_load = p.niuniu_duel._load_unlocked
    old_lock = p.niuniu_duel._StateLock
    try:
        def fake_load():
            nonlocal calls
            calls += 1
            return {
                'groups': {
                    p.niuniu_duel.GLOBAL_GROUP_ID: {
                        'users': {
                            'u2': {'power': 200},
                            'u4': {'power': 60},
                        }
                    }
                }
            }

        p.niuniu_duel._load_unlocked = fake_load
        p.niuniu_duel._StateLock = DummyLock
        data = p._empty_state()
        actor = p._user(data, 'u1', '甲')
        actor_palou = p._user(data, 'u2', '乙')
        target = p._user(data, 'u3', '丙')
        target_palou = p._user(data, 'u4', '丁')
        actor['trainer_palou_user_ids'] = ['u2']
        actor['trainer_palou_user_id'] = 'u2'
        actor['active_palou_user_id'] = 'u2'
        actor_palou['owner_user_id'] = 'u1'
        target['trainer_palou_user_ids'] = ['u4']
        target['trainer_palou_user_id'] = 'u4'
        target['active_palou_user_id'] = 'u4'
        target_palou['owner_user_id'] = 'u3'
        reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', LowRng())
        assert '【帕佬对决】' in str(reply)
        assert calls == 1
        duel = data['groups']['111840729']['duels'][-1]
        assert duel['actor_combat']['length'] == 200
        assert duel['target_combat']['length'] == 60
    finally:
        p.niuniu_duel._load_unlocked = old_load
        p.niuniu_duel._StateLock = old_lock


def test_type_tm_changes_skill_type_and_type_advantage_doubles_skill_power() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, stock, _grants = _patch_inventory({('u1', 'palou:tm:mowan:40'): 1})
        try:
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['active_palou_user_id'] = 'u2'
                palou['owner_user_id'] = 'u1'
                palou['base_type'] = 'niuma'
                reply = p._learn_reply(data, '111840729', 'u1', '甲', '学习魔丸40技能机 @乙', [{'user_id': 'u2', 'name': '乙'}], LowRng())
                enemy = {'base_type': 'maodie', 'skill_type': 'maodie', 'level': 0, 'skill_power': 30}
                combat = p._combat_components(100, int(palou['level']), int(palou['skill_power']), LowRng(), skill_type=palou['skill_type'], target_type=enemy['base_type'])
            assert '魔丸系技能' in reply
            assert palou['base_type'] == 'niuma'
            assert palou['skill_type'] == 'mowan'
            assert stock[('u1', 'palou:tm:mowan:40')] == 0
            assert combat['type_multiplier'] == 2
            assert combat['effective_skill_power'] == 80
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_uses_pre_battle_tm_skill_type_even_when_leveling_resets_skill() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                actor_palou = p._user(data, 'u2', '乙')
                target = p._user(data, 'u3', '丙')
                target_palou = p._user(data, 'u4', '丁')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                actor_palou['owner_user_id'] = 'u1'
                actor_palou['base_type'] = 'niuma'
                actor_palou['skill_type'] = 'mowan'
                actor_palou['skill_power'] = 40
                actor_palou['skill_name'] = p._skill_choices(40, 'mowan')[0]
                actor_palou['level'] = 19
                actor_palou['exp'] = 99
                target['trainer_palou_user_ids'] = ['u4']
                target['active_palou_user_id'] = 'u4'
                target['palou_coins'] = 100
                target_palou['owner_user_id'] = 'u3'
                target_palou['base_type'] = 'maodie'
                target_palou['skill_type'] = 'maodie'
                target_palou['skill_power'] = 40
                target_palou['skill_name'] = p._skill_choices(40, 'maodie')[0]
                target_palou['level'] = 19
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', LowRng())
                p._save_unlocked(data)
            assert f'使用魔丸系技能「{p._skill_choices(40, "mowan")[0]}」｜克制×2' in str(reply)
            duel = data['groups']['111840729']['duels'][-1]
            assert duel['actor_snapshot']['skill_type'] == 'mowan'
            assert duel['actor_combat']['skill_type'] == 'mowan'
            assert duel['actor_combat']['type_multiplier'] == 2
            assert actor_palou['skill_type'] == 'niuma'
            assert actor_palou['skill_power'] == 80
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_type_advantage_uses_current_skill_type_for_defense() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                actor_palou = p._user(data, 'u2', '乙')
                target = p._user(data, 'u3', '丙')
                target_palou = p._user(data, 'u4', '丁')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                actor_palou['owner_user_id'] = 'u1'
                actor_palou['base_type'] = 'niuma'
                actor_palou['skill_type'] = 'niuma'
                actor_palou['skill_power'] = 40
                actor_palou['skill_name'] = p._skill_choices(40, 'niuma')[0]
                actor_palou['level'] = 3
                target['trainer_palou_user_ids'] = ['u4']
                target['active_palou_user_id'] = 'u4'
                target['palou_coins'] = 100
                target_palou['owner_user_id'] = 'u3'
                target_palou['base_type'] = 'maodie'
                target_palou['skill_type'] = 'mowan'
                target_palou['skill_power'] = 40
                target_palou['skill_name'] = p._skill_choices(40, 'mowan')[0]
                target_palou['level'] = 4
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', LowRng())
            assert '使用牛马系技能' in str(reply)
            assert '｜克制×2 vs' in str(reply)
            duel = data['groups']['111840729']['duels'][-1]
            assert duel['actor_combat']['target_type'] == 'mowan'
            assert duel['actor_combat']['type_multiplier'] == 2
            assert duel['target_combat']['target_type'] == 'niuma'
            assert duel['target_combat']['type_multiplier'] == 1
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_old_skill_name_is_repaired_to_current_skill_type() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            p.STATE_PATH.write_text(
                json.dumps({
                    'version': 1,
                    'users': {
                        'u1': {
                            'user_id': 'u1',
                            'name': '甲',
                            'base_type': 'mowan',
                            'skill_type': 'mowan',
                            'skill_power': 40,
                            'skill_name': '卡点闪避',
                        }
                    },
                    'groups': {},
                }, ensure_ascii=False),
                encoding='utf-8',
            )
            with p._StateLock():
                data = p._load_unlocked()
                user = p._user(data, 'u1', '甲')
                p._save_unlocked(data)
            assert user['skill_name'] in p._skill_choices(40, 'mowan')
            assert user['skill_name'] not in p._skill_choices(40, 'niuma')
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_gym_challenge_requires_confirm_and_awards_badge() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_art = p._gym_leader_art_path
        try:
            p._gym_leader_art_path = lambda _gym: '/tmp/gym-leader.png'
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['active_palou_user_id'] = 'u2'
                trainer['palou_coins'] = 100
                palou['owner_user_id'] = 'u1'
                palou['level'] = 50
                palou['base_type'] = 'niuma'
                palou['skill_type'] = 'niuma'
                palou['skill_power'] = 200
                start = p._gym_start_reply(data, '111840729', 'u1', '甲', '挑战魔丸道馆', LowRng())
                assert p._gym_confirm_reply(data, '111840729', 'u3', '丙', LowRng()) is None
                confirm = p._gym_confirm_reply(data, '111840729', 'u1', '甲', LowRng())
                p._save_unlocked(data)
            assert str(start).startswith('MEDIA:/tmp/gym-leader.png')
            assert '回复“确认”进入馆长战' in start
            assert '挑战成功' in str(confirm)
            assert '⚔️ ' in str(confirm)
            assert '⚔️ 出战：' not in str(confirm)
            assert '📊 胜率' in str(confirm)
            assert '  ————————————' in str(confirm)
            assert '🎉 结果：' in str(confirm)
            assert '奶嘴魔丸徽章' in data['users']['u1']['gym_badges']
            assert data['users']['u1']['palou_coins'] == 190
        finally:
            p._gym_leader_art_path = old_art
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_gym_name_match_prefers_full_name_over_short_alias() -> None:
    exact = p._gym_by_text('挑战道馆 魔丸牛马托管道馆', {})
    legacy_alias = p._gym_by_text('挑战魔丸道馆', {})
    assert exact is not None
    assert exact['id'] == 'mowan_niuma_4'
    assert exact['name'] == '魔丸牛马托管道馆'
    assert legacy_alias is not None
    assert legacy_alias['id'] == 'mowan_1'


def test_gym_npc_palous_are_named_as_palous_and_use_fixed_tm_skill_power() -> None:
    mowan = next(gym for gym in p.GYMS if gym['id'] == 'mowan_1')
    hybrid = next(gym for gym in p.GYMS if gym['id'] == 'mowan_niuma_4')
    trainer = p._npc_palou(mowan, '训练师', 1, 'mowan', 10, 100)
    leader = p._npc_palou(mowan, '馆长', 1, 'mowan', 12, 200)
    high = p._npc_palou(hybrid, '训练师', 2, 'niuma', 40, 100)
    high_leader = p._npc_palou(hybrid, '馆长', 2, 'niuma', 42, 200)
    assert trainer['name'] == '奶嘴突击魔丸'
    assert leader['name'] == '糖丸园长的奶嘴霸王'
    assert trainer['name'] != leader['name']
    assert '训练师' not in trainer['name'] and '馆长' not in leader['name']
    assert trainer['skill_power'] == p.GYM_TRAINER_TM_POWER == 60
    assert leader['skill_power'] == p.GYM_LEADER_TM_POWER == 120
    assert trainer['skill_name'] in p._skill_choices(60, 'mowan')
    assert leader['skill_name'] in p._skill_choices(120, 'mowan')
    assert high['name'] == '地铁突击牛马'
    assert high_leader['name'] == '早教主管的加班牛马兽'
    assert high['skill_power'] == p.GYM_TRAINER_TM_POWER == 60
    assert high_leader['skill_power'] == p.GYM_LEADER_TM_POWER == 120
    assert high['skill_name'] in p._skill_choices(60, 'niuma')
    assert high_leader['skill_name'] in p._skill_choices(120, 'niuma')


def test_gym_challenge_starts_with_active_palou_and_keeps_fainted_roster_for_leader() -> None:
    class FirstLoseThenWinRng:
        def __init__(self):
            self.rolls = [100.0, 0.0, 0.0]

        def randint(self, _lo: int, _hi: int) -> int:
            return 1

        def uniform(self, lo: float, hi: float) -> float:
            if lo == 0 and hi == 100:
                return self.rolls.pop(0) if self.rolls else 0.0
            return 0.0

        def choice(self, seq):
            return seq[0]

    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_art = p._gym_leader_art_path
        try:
            p._gym_leader_art_path = lambda _gym: '/tmp/gym-leader.png'
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                active = p._user(data, 'u2', '乙')
                backup = p._user(data, 'u3', '丙')
                trainer['trainer_palou_user_ids'] = ['u2', 'u3']
                trainer['active_palou_user_id'] = 'u2'
                trainer['palou_coins'] = 100
                for palou, level in ((active, 1), (backup, 50)):
                    palou['owner_user_id'] = 'u1'
                    palou['level'] = level
                    palou['base_type'] = 'niuma'
                    palou['skill_type'] = 'niuma'
                    palou['skill_power'] = 200
                rng = FirstLoseThenWinRng()
                start = p._gym_start_reply(data, '111840729', 'u1', '甲', '挑战魔丸道馆', rng)
                pending = dict(data['users']['u1']['pending_gym_challenge'])
                confirm = p._gym_confirm_reply(data, '111840729', 'u1', '甲', rng)
                p._save_unlocked(data)
            assert '乙 Lv1 使用牛马系技能' in str(start)
            assert '  ————————————' in str(start)
            assert '乙 行动力耗尽，本次道馆挑战不能继续出战。' in str(start)
            assert pending['roster_palou_ids'] == ['u2', 'u3']
            assert pending['defeated_palou_ids'] == ['u2']
            assert '乙 Lv1 使用牛马系技能' not in str(confirm)
            assert '丙 Lv50 使用牛马系技能' in str(confirm)
            assert '挑战成功' in str(confirm)
        finally:
            p._gym_leader_art_path = old_art
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_gym_challenge_daily_cap_counts_started_attempts() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_art = p._gym_leader_art_path
        try:
            p._gym_leader_art_path = lambda _gym: ''
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['active_palou_user_id'] = 'u2'
                palou['owner_user_id'] = 'u1'
                palou['level'] = 50
                palou['base_type'] = 'niuma'
                palou['skill_type'] = 'niuma'
                palou['skill_power'] = 200
                first = p._gym_start_reply(data, '111840729', 'u1', '甲', '挑战魔丸道馆', LowRng())
                second = p._gym_start_reply(data, '111840729', 'u1', '甲', '挑战魔丸道馆', LowRng())
                third = p._gym_start_reply(data, '111840729', 'u1', '甲', '挑战魔丸道馆', LowRng())
                fourth = p._gym_start_reply(data, '111840729', 'u1', '甲', '挑战魔丸道馆', LowRng())
                no_palou = p._gym_start_reply(data, '111840729', 'u9', '空', '挑战魔丸道馆', LowRng())
                p._save_unlocked(data)
            assert '今日道馆挑战 1/3' in first
            assert '今日道馆挑战 2/3' in second
            assert '今日道馆挑战 3/3' in third
            assert '今日道馆挑战次数已用完' in fourth
            assert '你还没有可挑战道馆的帕佬' in no_palou
            assert data['users']['u1']['gym_daily_challenges']['count'] == 3
            assert 'gym_daily_challenges' not in data['users']['u9']
        finally:
            p._gym_leader_art_path = old_art
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_gym_success_sends_global_announcement_after_state_save() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_gate = p.is_feature_enabled
        old_send = p.send_group_text
        old_art = p._gym_leader_art_path
        old_rng = p.random.SystemRandom
        sent: list[tuple[str, str, dict]] = []
        try:
            p.is_feature_enabled = lambda _group_id, _feature: True
            expected_groups = p.get_groups_for_feature(p.FEATURE_NAME)
            assert '1138387946' not in expected_groups
            assert '111840729' in expected_groups
            p.send_group_text = lambda gid, text, **kwargs: sent.append((gid, text, kwargs)) or {'success': True}
            p._gym_leader_art_path = lambda _gym: ''
            p.random.SystemRandom = lambda: LowRng()
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                trainer['trainer_palou_user_ids'] = ['u2']
                trainer['active_palou_user_id'] = 'u2'
                palou['owner_user_id'] = 'u1'
                palou['level'] = 50
                palou['base_type'] = 'niuma'
                palou['skill_type'] = 'niuma'
                palou['skill_power'] = 200
                start = p._gym_start_reply(data, 'g1', 'u1', '甲', '挑战魔丸道馆', LowRng())
                p._save_unlocked(data)
            assert '回复“确认”进入馆长战' in start
            result = p.try_handle('确认', {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'display_name': '甲', 'message_segments': []})
            assert isinstance(result, dict) and '挑战成功' in str(result.get('reply'))
            assert [row[0] for row in sent] == expected_groups
            assert '1138387946' not in [row[0] for row in sent]
            assert '111840729' in [row[0] for row in sent]
            assert all('帕佬道馆全局通告' in row[1] for row in sent)
            assert all('甲 通关 魔丸幼稚园道馆' in row[1] for row in sent)
            assert all(row[2]['source'] == 'pocket_palou_gym_success_announcement' for row in sent)
            with p._StateLock():
                data = p._load_unlocked()
            assert data['users']['u1']['gym_badges'] == ['奶嘴魔丸徽章']
        finally:
            p.random.SystemRandom = old_rng
            p._gym_leader_art_path = old_art
            p.send_group_text = old_send
            p.is_feature_enabled = old_gate
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_gym_list_command_uses_image2_badge_assets() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        old_gate = p.is_feature_enabled
        try:
            p.is_feature_enabled = lambda _group_id, _feature: True
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                rows = p._gym_list_rows(trainer)
                p._save_unlocked(data)
            assert len(rows) == len(p.GYMS)
            assert rows[0]['icon'] and Path(rows[0]['icon']).exists()
            assert '训练师 Lv10' in rows[0]['desc']
            result = p.try_handle('道馆列表', _ctx('u1'))
            assert isinstance(result, dict) and result.get('handled') is True
            assert 'MEDIA:' in str(result.get('reply')) or '帕佬道馆列表' in str(result.get('reply'))
        finally:
            p.is_feature_enabled = old_gate
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_does_not_take_palou_coins_from_non_trainer() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                actor_palou = p._user(data, 'u2', '乙')
                target = p._user(data, 'u3', '丙')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                actor_palou['owner_user_id'] = 'u1'
                actor_palou['level'] = 5
                target['palou_coins'] = 100
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', LowRng())
                p._save_unlocked(data)
            assert '败方不是训练师' in str(reply)
            assert data['users']['u1']['palou_coins'] == 100
            assert data['users']['u3']['palou_coins'] == 100
            duel = data['groups']['111840729']['duels'][-1]
            assert duel['palou_coin_reward'] == 0
            assert duel['palou_coin_result']['reason'].startswith('败方不是训练师')
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_palou_coin_daily_net_caps() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        today = p._now().date().isoformat()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                actor_palou = p._user(data, 'u2', '乙')
                target = p._user(data, 'u3', '丙')
                target_palou = p._user(data, 'u4', '丁')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                actor['daily_palou_coin_net'] = {today: 45}
                actor_palou['owner_user_id'] = 'u1'
                actor_palou['level'] = 5
                target['trainer_palou_user_ids'] = ['u4']
                target['active_palou_user_id'] = 'u4'
                target['palou_coins'] = 100
                target['daily_palou_coin_net'] = {today: -45}
                target_palou['owner_user_id'] = 'u3'
                target_palou['level'] = 0
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', LowRng())
                p._save_unlocked(data)
            assert '赢取 5 帕佬币' in str(reply)
            assert '胜方今日净值 +50/50' in str(reply)
            assert '败方今日净值 -50/50' in str(reply)
            assert data['users']['u1']['palou_coins'] == 105
            assert data['users']['u3']['palou_coins'] == 95
            duel = data['groups']['111840729']['duels'][-1]
            assert duel['palou_coin_reward'] == 5
            assert duel['palou_coin_result']['winner_daily_net'] == 50
            assert duel['palou_coin_result']['loser_daily_net'] == -50
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_palou_coin_loss_reduces_positive_daily_net() -> None:
    class HighRng(LowRng):
        def uniform(self, _lo: float, _hi: float) -> float:
            return float(_hi)

    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        today = p._now().date().isoformat()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                actor_palou = p._user(data, 'u2', '乙')
                target = p._user(data, 'u3', '丙')
                target_palou = p._user(data, 'u4', '丁')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                actor['daily_palou_coin_net'] = {today: 50}
                actor_palou['owner_user_id'] = 'u1'
                actor_palou['level'] = 0
                target['trainer_palou_user_ids'] = ['u4']
                target['active_palou_user_id'] = 'u4'
                target['palou_coins'] = 100
                target_palou['owner_user_id'] = 'u3'
                target_palou['level'] = 5
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', HighRng())
                p._save_unlocked(data)
            assert '赢取 10 帕佬币' in str(reply)
            assert '胜方今日净值 +10/50' in str(reply)
            assert '败方今日净值 +40/50' in str(reply)
            assert data['users']['u1']['daily_palou_coin_net'][today] == 40
            assert data['users']['u3']['daily_palou_coin_net'][today] == 10
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_reports_palou_coin_gain_cap_without_reward() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        today = p._now().date().isoformat()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                actor_palou = p._user(data, 'u2', '乙')
                target = p._user(data, 'u3', '丙')
                target_palou = p._user(data, 'u4', '丁')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                actor['daily_palou_coin_net'] = {today: p.DAILY_DUEL_PALOU_COIN_NET_MAX}
                actor_palou['owner_user_id'] = 'u1'
                actor_palou['level'] = 5
                target['trainer_palou_user_ids'] = ['u4']
                target['active_palou_user_id'] = 'u4'
                target['palou_coins'] = 100
                target_palou['owner_user_id'] = 'u3'
                target_palou['level'] = 0
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', LowRng())
                p._save_unlocked(data)
            assert '🎁 乙 获得 1 exp，胜方今日帕佬币净获取已达 +50 上限。' in str(reply)
            assert data['users']['u1']['palou_coins'] == 100
            assert data['users']['u3']['palou_coins'] == 100
            assert data['groups']['111840729']['duels'][-1]['palou_coin_reward'] == 0
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_duel_coin_reward_is_capped_by_loser_balance() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                actor_palou = p._user(data, 'u2', '乙')
                target = p._user(data, 'u3', '丙')
                target_palou = p._user(data, 'u4', '丁')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                actor_palou['owner_user_id'] = 'u1'
                actor_palou['level'] = 5
                target['trainer_palou_user_ids'] = ['u4']
                target['active_palou_user_id'] = 'u4'
                target['palou_coins'] = 6
                target_palou['owner_user_id'] = 'u3'
                target_palou['level'] = 0
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u3', '丙', LowRng())
                p._save_unlocked(data)
            assert '赢取 6 帕佬币' in str(reply)
            assert data['users']['u1']['palou_coins'] == 106
            assert data['users']['u3']['palou_coins'] == 0
            assert data['groups']['111840729']['duels'][-1]['palou_coin_reward'] == 6
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_all_work_dispatches_all_idle_owned_palous() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                trainer['trainer_palou_user_ids'] = ['u2', 'u3', 'u4']
                for uid, name in zip(['u2', 'u3', 'u4'], ['乙', '丙', '丁']):
                    palou = p._user(data, uid, name)
                    palou['owner_user_id'] = 'u1'
                data['users']['u3']['work_until'] = p._iso(p._now() + p.timedelta(minutes=30))
                data['users']['u3']['work_owner_user_id'] = 'u1'
                data['users']['u3']['work_group_id'] = '111840729'
                reply = p._all_work_reply(data, '111840729', 'u1', '甲')
                p._save_unlocked(data)
            assert '【全体出动】' in reply
            assert '乙(+30帕佬币，1/3)' in reply
            assert '丁(+10帕佬币，1/3)' in reply
            assert '已在打工：丙' in reply
            with p._StateLock():
                data = p._load_unlocked()
            assert data['users']['u2']['work_owner_user_id'] == 'u1'
            assert data['users']['u2']['palou_work_daily']['count'] == 1
            assert data['users']['u4']['work_owner_user_id'] == 'u1'
            assert data['users']['u4']['palou_work_daily']['count'] == 1
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_work_daily_cap_limits_each_palou_and_all_work_skips_capped() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            today = p._now().date().isoformat()
            with p._StateLock():
                data = p._load_unlocked()
                trainer = p._user(data, 'u1', '甲')
                trainer['trainer_palou_user_ids'] = ['u2', 'u3', 'u4']
                for uid, name in zip(['u2', 'u3', 'u4'], ['乙', '丙', '丁']):
                    palou = p._user(data, uid, name)
                    palou['owner_user_id'] = 'u1'
                data['users']['u2']['palou_work_daily'] = {'date': today, 'count': p.DAILY_WORK_CAP}
                capped_reply = p._work_reply(data, '111840729', 'u1', '甲', 'u2', '乙')
                all_reply = p._all_work_reply(data, '111840729', 'u1', '甲')
                p._save_unlocked(data)
            assert '乙 今日打工次数已用完' in capped_reply
            assert '3/3' in capped_reply
            assert 'work_until' not in data['users']['u2']
            assert '今日次数已满：乙(3/3)' in all_reply
            assert '丙(+10帕佬币，1/3)' in all_reply
            assert '丁(+10帕佬币，1/3)' in all_reply
            assert 'work_until' not in data['users']['u2']
            assert data['users']['u3']['palou_work_daily']['count'] == 1
            assert data['users']['u4']['palou_work_daily']['count'] == 1
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_trainer_cannot_duel_own_palou() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_state = _patch_state(Path(td))
        old_inv, _stock, _grants = _patch_inventory()
        try:
            with p._StateLock():
                data = p._load_unlocked()
                actor = p._user(data, 'u1', '甲')
                palou = p._user(data, 'u2', '乙')
                actor['trainer_palou_user_ids'] = ['u2']
                actor['active_palou_user_id'] = 'u2'
                actor['palou_coins'] = 100
                palou['owner_user_id'] = 'u1'
                palou['level'] = 10
                reply = p._duel_reply(data, '111840729', 'u1', '甲', 'u2', '乙', LowRng())
                p._save_unlocked(data)
            assert '不能和自己持有的帕佬对决' in str(reply)
            assert data['users']['u1']['palou_coins'] == 100
            assert data.get('groups', {}).get('111840729', {}).get('duels') is None
            assert int(data['users']['u2']['level']) == 10
        finally:
            _restore_inventory(old_inv)
            _restore_state(old_state)


def test_default_outbound_sender_is_framework_bridge_owned_and_fails_closed():
    original_bridge = p._FRAMEWORK_BRIDGE
    try:
        sent = []
        bridge = FrameworkBridge(
            feature_config=lambda _feature: {},
            project_root=Path(__file__).resolve().parents[1],
            service_root=Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime',
            session_key=lambda value: value,
            audit_event=lambda _event, _payload: None,
            preview_text=lambda value, _limit: value,
            safe_group_id=lambda value: value,
            worker_post_json=lambda *_args: {},
            send_group_text=lambda group_id, text, **kwargs: sent.append((group_id, text, kwargs)) or {'success': True},
            mark_group_essence=lambda _message_id: {},
        )
        PocketPalouPlugin().setup(PluginServices(framework=bridge))
        assert p._FRAMEWORK_BRIDGE is bridge
        assert p.send_group_text('111840729', '测试公告', source='pocket_palou_test') == {'success': True}
        assert sent == [('111840729', '测试公告', {'source': 'pocket_palou_test'})]
        p.configure_framework_bridge(None)
        try:
            p.send_group_text('111840729', '不可发送', source='pocket_palou_test')
            raise AssertionError('unconfigured bridge must fail closed')
        except RuntimeError as exc:
            assert str(exc) == 'pocket palou framework bridge is not configured'
    finally:
        p.configure_framework_bridge(original_bridge)


def run() -> None:
    tests = [
        test_master_ball_is_resistible,
        test_exp_curve_and_skill_candidates,
        test_short_duel_uses_self_when_no_palou_and_does_not_hijack_niuniu,
        test_capture_consumes_ball_and_returns_avatar,
        test_capture_uses_specific_ball_alias_before_generic_ball,
        test_capture_without_ball_uses_lowest_available_ball,
        test_explicit_capture_ball_does_not_fall_back_to_higher_ball,
        test_master_user_is_capturable_but_bot_is_protected,
        test_noop_items_do_not_consume_inventory,
        test_master_ball_blocks_escape_and_release_contract_without_consuming_item,
        test_shop_catalog_includes_palou_items,
        test_legendary_announcement_tick_uses_beijing_daily_and_signature_gate,
        test_visible_replies_prefer_group_nicknames_over_user_ids,
        test_status_and_learning_target_owned_palou,
        test_learning_requires_owned_palou_and_keeps_tm,
        test_learning_requires_mentioned_owned_palou_and_repairs_self_tm,
        test_three_palou_list_and_active_selection,
        test_type_tm_icons_are_attribute_specific,
        test_release_owned_palou_without_escape_penalty,
        test_work_completion_tick_settles_and_sends_group_reminder,
        test_palou_coin_recharge_and_purchase,
        test_palou_coin_withdraw_uses_100_to_1_and_daily_cap_is_five_merit,
        test_duel_transfers_palou_coins_from_losing_trainer,
        test_duel_no_palou_coins_when_actor_overlevels_target_by_more_than_five_and_wins,
        test_duel_transfers_palou_coins_when_overleveled_target_defends_and_wins,
        test_duel_reads_niuniu_lengths_once,
        test_type_tm_changes_skill_type_and_type_advantage_doubles_skill_power,
        test_duel_uses_pre_battle_tm_skill_type_even_when_leveling_resets_skill,
        test_old_skill_name_is_repaired_to_current_skill_type,
        test_gym_challenge_requires_confirm_and_awards_badge,
        test_gym_name_match_prefers_full_name_over_short_alias,
        test_gym_npc_palous_are_named_as_palous_and_use_fixed_tm_skill_power,
        test_gym_challenge_daily_cap_counts_started_attempts,
        test_gym_success_sends_global_announcement_after_state_save,
        test_gym_list_command_uses_image2_badge_assets,
        test_duel_does_not_take_palou_coins_from_non_trainer,
        test_duel_palou_coin_daily_net_caps,
        test_duel_palou_coin_loss_reduces_positive_daily_net,
        test_duel_reports_palou_coin_gain_cap_without_reward,
        test_duel_coin_reward_is_capped_by_loser_balance,
        test_all_work_dispatches_all_idle_owned_palous,
        test_work_daily_cap_limits_each_palou_and_all_work_skips_capped,
        test_trainer_cannot_duel_own_palou,
        test_default_outbound_sender_is_framework_bridge_owned_and_fails_closed,
    ]
    for test in tests:
        test()
    print('OK: pocket palou rules verified')


if __name__ == '__main__':
    run()
