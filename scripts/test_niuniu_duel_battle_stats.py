#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from qq_agent_service.app import asset_market
from qq_agent_service.skills import niuniu_duel as n


def run() -> dict:
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, fn):
        try:
            fn()
            out['tests_passed'] += 1
        except Exception as exc:
            out['tests_failed'] += 1
            out['failed_tests'].append({'name': name, 'error': str(exc)})

    def t_stats_text_helper_contains_core_numbers():
        text = n._duel_stats_text(
            actor_label='甲', target_label='乙',
            actor_power=100, target_power=90,
            actor_final_power=97, target_final_power=95,
            actor_judgement=52, target_judgement=73,
            result='target_win',
        )
        assert '甲(本轮判定52)' in text
        assert '⚔️' in text
        assert '乙(本轮判定73)' in text
        assert '(胜方)🎉乙反杀成功！' in text
        assert '长度 95 (+5)' in text
        assert '(败方)🐷甲' in text
        assert '长度 97 (-3)' in text
        no_fatigue_text = n._duel_stats_text(
            actor_label='甲', target_label='乙',
            actor_power=100, target_power=90,
            actor_final_power=105, target_final_power=88,
            actor_judgement=55, target_judgement=27,
            result='actor_win',
            merit_deltas={'winner': 1, 'winner_net': 4, 'loser': -1, 'loser_net': -3},
        )
        assert '(胜方)🎉甲胜出！' in no_fatigue_text
        assert '长度 105 (+5)\n功勋 +1(今日净值+4)' in no_fatigue_text
        assert '(败方)🐷乙' in no_fatigue_text
        assert '长度 88 (-2)\n功勋 -1(今日净值-3)' in no_fatigue_text
        assert no_fatigue_text.count('————————————') == 1
        assert text.count('🎉') == 1 and text.count('🐷') == 1
        assert '🎲' not in text and '🏆' not in text and '📏' not in text
        assert '最终战力' not in text and '胜率 ' not in text and '掷点 ' not in text and '/20' not in text

    def t_judgement_values_vary_with_probability_roll():
        first = n._duel_judgement_values(55.0, 92.0, 'target_win')
        second = n._duel_judgement_values(55.0, 27.0, 'actor_win')
        third = n._duel_judgement_values(55.0, 61.0, 'target_win')
        assert first != second != third
        assert first[0] < first[1]
        assert second[0] > second[1]
        assert third[0] < third[1]
        assert len({first[0], second[0], third[0]}) == 3

    def t_duel_probability_scales_fairly_by_length_gap():
        assert n._koishi_duel_win_probability(100, 100) == 50.0
        assert n._koishi_duel_win_probability(109, 100) == 50.0
        assert n._koishi_duel_win_probability(110, 100) == 52.0
        assert n._koishi_duel_win_probability(200, 100) == 70.0
        assert n._koishi_duel_win_probability(201, 100) == 70.0
        assert n._koishi_duel_win_probability(100, 200) == 30.0

    def t_duel_percent_length_rewards_and_penalties():
        assert n._duel_scaled_delta(60, n.DUEL_ACTOR_WIN_GAIN_RATE) == 3
        assert n._duel_scaled_delta(60, n.DUEL_ACTOR_LOSS_RATE) == 3
        assert n._duel_scaled_delta(60, n.DUEL_TARGET_WIN_GAIN_RATE) == 1
        assert n._duel_scaled_delta(60, n.DUEL_TARGET_LOSS_RATE) == 1
        assert n._duel_scaled_delta(101, n.DUEL_ACTOR_WIN_GAIN_RATE) == 5

    def t_niuniu_item_prices_match_current_policy():
        assert asset_market.NIUNIU_ITEM_PRICES == {
            'viagra': 3,
            'guard': 2,
            'steal': 3,
            'lock': 3,
            'reflect': 5,
        }
        shop = '\n'.join(n._shop_lines())
        assert '- 反转卡：5 功勋' in shop, shop
        assert '- 反转卡：4 功勋' not in shop, shop

    def t_exercise_delta_scales_by_current_length():
        calls = []

        class DeltaRng:
            def randint(self, lo: int, hi: int) -> int:
                calls.append((lo, hi))
                return hi

        assert n._exercise_delta(50, DeltaRng()) == 20
        assert n._exercise_delta(100, DeltaRng()) == 10
        assert n._exercise_delta(1000, DeltaRng()) == 1
        assert calls == [(-1, 20), (-1, 10), (-1, 1)]

    def t_short_duel_and_bond_aliases_parse_with_mention():
        ctx = {
            'message_segments': [
                {'type': 'text', 'data': {'text': '决斗 '}},
                {'type': 'at', 'data': {'qq': '10002', 'name': '乙'}},
            ],
        }
        duel = n._parse('决斗 @乙', ctx)
        assert duel and duel.get('kind') == 'duel'
        assert duel.get('mentions') == [{'user_id': '10002', 'name': '乙'}]

        bond_ctx = {
            'message_segments': [
                {'type': 'text', 'data': {'text': '贴贴 '}},
                {'type': 'at', 'data': {'qq': '10002', 'name': '乙'}},
            ],
        }
        bond = n._parse('贴贴 @乙', bond_ctx)
        assert bond and bond.get('kind') == 'bond'
        assert bond.get('mentions') == [{'user_id': '10002', 'name': '乙'}]

        full_bond = n._parse('牛牛贴贴 @乙', bond_ctx)
        assert full_bond and full_bond.get('kind') == 'bond'
        assert full_bond.get('mentions') == bond.get('mentions')

        card_bond_ctx = {
            'message_segments': [
                {'type': 'text', 'data': {'text': '贴贴 '}},
                {'type': 'at', 'data': {'qq': '10002', 'name': '乙'}},
            ],
        }
        card_bond = n._parse('贴贴 @总部分团 ICECAY 最好的py 冰冰人总部', card_bond_ctx)
        assert card_bond and card_bond.get('kind') == 'bond'
        assert card_bond.get('mentions') == [{'user_id': '10002', 'name': '乙'}]

        short_duel = n._parse('对决 @乙', ctx)
        assert short_duel is None
        niuniu_duel = n._parse('牛牛决斗 @乙', ctx)
        assert niuniu_duel and niuniu_duel.get('kind') == 'duel'
        niuniu_opposite_word = n._parse('牛牛对决 @乙', ctx)
        assert niuniu_opposite_word is None

        cut = n._parse('剪牛牛 @乙', ctx)
        assert cut and cut.get('kind') == 'cut'
        assert cut.get('mentions') == [{'user_id': '10002', 'name': '乙'}]

        bounty = n._parse('悬赏 @乙 5功勋', ctx)
        assert bounty and bounty.get('kind') == 'bounty'
        assert bounty.get('amount') == 5
        assert bounty.get('mentions') == [{'user_id': '10002', 'name': '乙'}]

        cancel_bounty = n._parse('撤回悬赏 @乙', ctx)
        assert cancel_bounty and cancel_bounty.get('kind') == 'cancel_bounty'
        assert cancel_bounty.get('mentions') == [{'user_id': '10002', 'name': '乙'}]

        recovery = n._parse('牛牛补缸', {'message_segments': []})
        assert recovery and recovery.get('kind') == 'blowout_recovery'

        fallback_mention_recovery = n._parse('牛牛补缸 @10002', {'message_segments': []})
        assert fallback_mention_recovery and fallback_mention_recovery.get('kind') == 'blowout_recovery'
        assert fallback_mention_recovery.get('mentions') == [{'user_id': '10002', 'name': '10002'}]

        target_profile = n._parse('他的牛牛 @乙', bond_ctx)
        assert target_profile and target_profile.get('kind') == 'profile'
        assert target_profile.get('mentions') == [{'user_id': '10002', 'name': '乙'}]

        target_profile_without_mention = n._parse('他的牛牛', {'message_segments': []})
        assert target_profile_without_mention is None

        use_lock = n._parse('使用 锁牛卡', {'message_segments': []})
        assert use_lock and use_lock.get('kind') == 'use_item'
        assert use_lock.get('item_text') == '锁牛卡'
        use_length_lock = n._parse('使用 锁长卡', {'message_segments': []})
        assert use_length_lock and use_length_lock.get('kind') == 'use_item'
        assert n._shop_item_id(str(use_lock.get('item_text') or '')) == n._shop_item_id(str(use_length_lock.get('item_text') or '')) == 'lock'
        use_target_lock = n._parse('使用 锁牛卡 @乙', bond_ctx)
        assert use_target_lock and use_target_lock.get('kind') == 'use_item'
        assert use_target_lock.get('item_text') == '锁牛卡'
        assert use_target_lock.get('mentions') == [{'user_id': '10002', 'name': '乙'}]
        use_target_length_lock = n._parse('使用 锁长卡 @乙', bond_ctx)
        assert use_target_length_lock and use_target_length_lock.get('kind') == 'use_item'
        assert n._shop_item_id(str(use_target_length_lock.get('item_text') or '')) == 'lock'
        assert use_target_length_lock.get('mentions') == [{'user_id': '10002', 'name': '乙'}]

        qq_id_lock = n._parse('使用 锁牛卡@10002', bond_ctx)
        assert qq_id_lock and qq_id_lock.get('kind') == 'use_item'
        assert qq_id_lock.get('item_text') == '锁牛卡'
        assert qq_id_lock.get('mentions') == [{'user_id': '10002', 'name': '乙'}]

    def t_duel_reply_and_records_show_stats():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                reply = n._duel('111840729', 'u1', '挑战者', 'u2', '被挑战者')
                assert '【牛牛决斗】' in reply
                assert '本轮判定' in reply
                assert '————————————' in reply
                assert '(胜方)🎉' in reply and '(败方)🐷' in reply and '长度 ' in reply
                assert '🎲' not in reply and '🏆' not in reply and '📏' not in reply
                assert '最终战力' not in reply and '胜率 ' not in reply and '掷点 ' not in reply
                assert '疲劳值：' not in reply and '/20' not in reply
                assert '牛牛补缸' not in reply, reply
                records = n._records_reply('111840729', 'u1', '挑战者')
                assert '本轮判定 ' in records
                assert '长度 ' in records
                assert '🎲' not in records and '📏' not in records
                assert '最终战力 ' not in records and '掷点 ' not in records
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock

    def t_reset_with_mention_is_rejected_without_mutating_actor_or_target():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_enabled = n.STATE_PATH, n.LOCK_PATH, n.is_feature_enabled
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda _gid, _feature: True
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', 'u1', '甲')
                    actor['power'] = 122
                    target = n._user(group, 'g1', 'u2', '乙')
                    target['power'] = 235
                    n._save_unlocked(data)

                ret = n.try_handle('重开牛牛 @乙', {
                    'scene': 'group',
                    'group_id': 'g1',
                    'user_id': 'u1',
                    'display_name': '甲',
                    'message_segments': [
                        {'type': 'text', 'data': {'text': '重开牛牛 '}},
                        {'type': 'at', 'data': {'qq': 'u2', 'name': '乙'}},
                    ],
                })
                assert ret and ret.get('handled') is True
                assert '只能重开自己的牛牛' in (ret.get('reply') or '')
                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['u1']['power'] == 122
                    assert users['u2']['power'] == 235
                    assert 'reset_at' not in users['u1']
                    assert 'reset_at' not in users['u2']
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = orig_enabled

    def t_reflect_duel_keeps_original_judgement_display():
        class ReflectRng:
            def __init__(self):
                self.random_values = iter([0.10, 0.99, 0.99])

            def random(self) -> float:
                return next(self.random_values)

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', 'u1', '甲')
                    target = n._user(group, 'g1', 'u2', '乙')
                    actor['power'] = 100
                    target['power'] = 100
                    target['pending_items'] = {'reflect': 3}
                    n._save_unlocked(data)

                n.random.SystemRandom = ReflectRng
                reply = n._duel('g1', 'u1', '甲', 'u2', '乙')

                assert '甲(本轮判定90)' in reply, reply
                assert '乙(本轮判定10)' in reply, reply
                assert '(胜方)🎉乙反杀成功！' in reply, reply
                assert '乙 的反转卡触发，双方决斗结果反转。' in reply, reply
                assert '————————————\n乙 的反转卡触发，双方决斗结果反转。\n(胜方)🎉乙反杀成功！' in reply, reply
                assert '(胜方)🎉乙反杀成功！\n长度' in reply, reply
                assert '乙(本轮判定91)' not in reply, reply
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', 'u1', '甲')
                    target = n._user(group, 'g1', 'u2', '乙')
                    actor['power'] = 100
                    target['power'] = 100
                    actor['pending_items'] = {'reflect': 3}
                    n._save_unlocked(data)

                n.random.SystemRandom = ReflectRng
                reply = n._duel('g1', 'u1', '甲', 'u2', '乙')

                assert '甲(本轮判定90)' in reply, reply
                assert '乙(本轮判定10)' in reply, reply
                assert '(胜方)🎉乙反杀成功！' in reply, reply
                assert '甲 的反转卡触发，双方决斗结果反转。' in reply, reply
                assert '————————————\n甲 的反转卡触发，双方决斗结果反转。\n(胜方)🎉乙反杀成功！' in reply, reply
                assert '(胜方)🎉乙反杀成功！\n长度' in reply, reply
                assert '(胜方)🎉甲胜出！' not in reply, reply
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

    def t_dual_reflect_cards_cancel_each_other():
        class ReflectCancelRng:
            def __init__(self):
                self.random_values = iter([0.10, 0.99, 0.99])

            def random(self) -> float:
                return next(self.random_values)

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', 'u1', '甲')
                    target = n._user(group, 'g1', 'u2', '乙')
                    actor['power'] = 100
                    target['power'] = 100
                    actor['pending_items'] = {'reflect': 3}
                    target['pending_items'] = {'reflect': 3}
                    n._save_unlocked(data)

                n.random.SystemRandom = ReflectCancelRng
                reply = n._duel('g1', 'u1', '甲', 'u2', '乙')

                assert '甲 和 乙 的反转卡同时触发，效果互相抵消。' in reply, reply
                assert '(胜方)🎉甲胜出！' in reply, reply
                assert '双方决斗结果反转' not in reply, reply
                assert '(胜方)🎉乙反杀成功！' not in reply, reply
                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['u1']['pending_items']['reflect'] == 2
                    assert users['u2']['pending_items']['reflect'] == 2
                    assert data['groups'][n.GLOBAL_GROUP_ID]['duels'][-1]['event'] == '反转抵消'
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

    def t_cut_niuniu_is_alyx_only_and_halves_target_power():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            old_enabled = n.is_feature_enabled
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda group_id, feature: True
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    target = n._user(group, 'g1', 'u2', '乙')
                    target['power'] = 251
                    n._save_unlocked(data)

                denied = n.try_handle('剪牛牛 @乙', {
                    'scene': 'group',
                    'group_id': 'g1',
                    'user_id': 'u1',
                    'display_name': '甲',
                    'sender_role': 'member',
                    'message_segments': [{'type': 'at', 'data': {'qq': 'u2', 'name': '乙'}}],
                })
                assert denied and denied.get('handled') is True
                assert '剪刀现在归 Alyx 保管' in (denied.get('reply') or '')
                with n._StateLock():
                    data = n._load_unlocked()
                    assert data['groups'][n.GLOBAL_GROUP_ID]['users']['u2']['power'] == 251

                allowed = n.try_handle('剪牛牛 @乙', {
                    'scene': 'group',
                    'group_id': 'g1',
                    'user_id': '2267236706',
                    'display_name': 'Alyx',
                    'sender_role': 'member',
                    'message_segments': [{'type': 'at', 'data': {'qq': 'u2', 'name': '乙'}}],
                })
                reply = (allowed or {}).get('reply') or ''
                assert '【剪牛牛】' in reply
                assert '长度 251->125' in reply
                with n._StateLock():
                    data = n._load_unlocked()
                    group = data['groups'][n.GLOBAL_GROUP_ID]
                    assert group['users']['u2']['power'] == 125
                    assert group['cuts'][-1]['before_power'] == 251
                    assert group['cuts'][-1]['after_power'] == 125
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled

    def t_duel_reply_keeps_all_special_status_notes():
        class MultiNoteDuelRng:
            def __init__(self):
                self.random_values = iter([0.10, 0.99, 0.99])

            def random(self) -> float:
                return next(self.random_values)

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', 'u1', '甲')
                    target = n._user(group, 'g1', 'u2', '乙')
                    actor['power'] = 60
                    target['power'] = 60
                    actor['pending_items'] = {'viagra': 3, 'guard': 3}
                    target['pending_items'] = {'viagra': 3, 'reflect': 3, 'steal': 3}
                    n._save_unlocked(data)

                n.random.SystemRandom = MultiNoteDuelRng
                reply = n._duel('g1', 'u1', '甲', 'u2', '乙')

                assert '甲 使用伟哥，临场长度 +15。' in reply, reply
                assert '乙 使用伟哥，临场长度 +15。' in reply, reply
                assert '乙 的反转卡触发，双方决斗结果反转。' in reply, reply
                assert '乙 的偷牛卡触发，额外偷取 3 点。' in reply, reply
                assert '甲 的护裆触发，损失减少到 1。' in reply, reply
                assert '疲劳值：' not in reply and '/20' not in reply
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng


    def t_injection_amount_scales_with_niuniu_length():
        small = n._injection_amount_ml(20, roll=0.5)
        large = n._injection_amount_ml(180, roll=0.5)
        assert small > 0
        assert large > small

    def t_blowout_chance_scales_with_niuniu_length():
        small = n._niuniu_blowout_chance(20)
        medium = n._niuniu_blowout_chance(100)
        large = n._niuniu_blowout_chance(300)
        capped = n._niuniu_blowout_chance(999999)
        assert abs(small - (20 * 0.0001)) < 0.000001
        assert abs(medium - (100 * 0.0001)) < 0.000001
        assert abs(large - (300 * 0.0001)) < 0.000001
        assert large > medium > small
        assert capped == n.NIUNIU_BLOWOUT_MAX_CHANCE
        assert n._fatigue_blowout_multiplier(0) == 1.0
        assert n._fatigue_blowout_multiplier(1) == 2.0
        assert n._fatigue_blowout_multiplier(2) == 5.0

    def t_deer_exercise_can_blowout_by_length():
        class BlowoutRng:
            def random(self) -> float:
                return 0.0

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    user = n._user(group, 'g1', 'u1', '甲')
                    user['power'] = 200
                    n._save_unlocked(data)
                n.random.SystemRandom = BlowoutRng
                reply = n.build_deer_checkin_niuniu_text('g1', 'u1', '甲')
                assert '爆缸' in reply, reply
                assert '发送“牛牛补缸”可花费 10 功勋补回本次损失' in reply, reply
                assert '当前长度 100（200->100）' in reply, reply
                with n._StateLock():
                    data = n._load_unlocked()
                    assert data['groups'][n.GLOBAL_GROUP_ID]['users']['u1']['power'] == 100
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

    def t_short_length_can_blowout_on_zero_roll():
        class ZeroRng:
            def random(self) -> float:
                return 0.0

        user = {'power': 99}
        assert n._apply_length_blowout(user, 99, ZeroRng()) is True
        assert user['power'] == 49
        assert user['pending_blowout_recovery']['loss'] == 50
        user = {'power': 50}
        assert n._apply_length_blowout(user, 50, ZeroRng()) is True
        assert user['power'] == 25
        assert user['pending_blowout_recovery']['loss'] == 25

    def t_duel_can_blowout_by_length():
        class DuelBlowoutRng:
            def __init__(self):
                self.random_values = iter([0.0, 0.0, 0.99])

            def random(self) -> float:
                return next(self.random_values)

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', 'u1', '甲')
                    target = n._user(group, 'g1', 'u2', '乙')
                    actor['power'] = 200
                    target['power'] = 60
                    n._save_unlocked(data)
                n.random.SystemRandom = DuelBlowoutRng
                reply = n._duel('g1', 'u1', '甲', 'u2', '乙')
                assert '爆缸！赛后长度直接变成一半' in reply, reply
                assert '发送“牛牛补缸”可花费 10 功勋补回本次损失' in reply, reply
                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['u1']['power'] == 101
                    assert users['u2']['power'] == 59
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

    def t_blowout_recovery_spends_merit_and_restores_last_loss_once():
        calls = []

        def fake_fund_receive(user_id, amount, reason, operator_user_id, tx_type='deduct'):
            calls.append((user_id, amount, reason, operator_user_id, tx_type))
            return {'available': 7}, {'id': 'tx1'}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_fund_receive = n.STATE_PATH, n.LOCK_PATH, n.fund_receive_user
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.fund_receive_user = fake_fund_receive
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    user = n._user(group, 'g1', 'u1', '甲')
                    user['power'] = 50
                    user['pending_blowout_recovery'] = {
                        'loss': 50,
                        'before_power': 100,
                        'after_power': 50,
                        'at': '2026-07-09T12:00:00',
                    }
                    n._save_unlocked(data)

                reply = n._blowout_recovery_reply('g1', 'u1', '甲')
                assert '花费 10 功勋' in reply, reply
                assert '长度 50->100' in reply, reply
                assert calls == [('u1', 10, '牛牛爆缸补回', 'u1', 'niuniu_blowout_recovery')]
                with n._StateLock():
                    data = n._load_unlocked()
                    user = data['groups'][n.GLOBAL_GROUP_ID]['users']['u1']
                    assert user['power'] == 100
                    assert 'pending_blowout_recovery' not in user

                second = n._blowout_recovery_reply('g1', 'u1', '甲')
                assert '没有可补回的爆缸损失' in second, second
                assert len(calls) == 1
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.fund_receive_user = orig_fund_receive

    def t_blowout_recovery_with_mention_charges_actor_and_restores_target():
        calls = []

        def fake_fund_receive(user_id, amount, reason, operator_user_id, tx_type='deduct'):
            calls.append((user_id, amount, reason, operator_user_id, tx_type))
            return {'available': 12}, {'id': 'tx1'}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_fund_receive, orig_enabled = n.STATE_PATH, n.LOCK_PATH, n.fund_receive_user, n.is_feature_enabled
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.fund_receive_user = fake_fund_receive
                n.is_feature_enabled = lambda _gid, _feature: True
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', 'u1', '甲')
                    actor['power'] = 140
                    target = n._user(group, 'g1', 'u2', '乙')
                    target['power'] = 60
                    target['pending_blowout_recovery'] = {
                        'loss': 60,
                        'before_power': 120,
                        'after_power': 60,
                        'at': '2026-07-29T12:00:00',
                    }
                    n._save_unlocked(data)

                ret = n.try_handle('牛牛补缸 @乙', {
                    'scene': 'group',
                    'group_id': 'g1',
                    'user_id': 'u1',
                    'display_name': '甲',
                    'message_segments': [
                        {'type': 'text', 'data': {'text': '牛牛补缸 '}},
                        {'type': 'at', 'data': {'qq': 'u2', 'name': '乙'}},
                    ],
                })
                assert ret and ret.get('handled') is True
                reply = ret.get('reply') or ''
                assert '帮 乙 补回本次爆缸损失 60 点' in reply, reply
                assert '长度 60->120' in reply, reply
                assert calls == [('u1', 10, '牛牛爆缸补回：乙', 'u1', 'niuniu_blowout_recovery')]
                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['u1']['power'] == 140
                    assert users['u2']['power'] == 120
                    assert 'pending_blowout_recovery' not in users['u2']
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.fund_receive_user = orig_fund_receive
                n.is_feature_enabled = orig_enabled

    def t_bond_reply_changes_power_by_plus_or_minus_five():
        class FixedRoll:
            def __init__(self, value: int):
                self.value = value

            def randint(self, _lo: int, _hi: int) -> int:
                return self.value

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    n._user(group, 'g1', 'u1', '甲')['power'] = 60
                    n._user(group, 'g1', 'u2', '乙')['power'] = 60
                    n._save_unlocked(data)
                n.random.SystemRandom = lambda: FixedRoll(1)
                success = n._bond_reply('g1', 'u1', '甲', 'u2', '乙')
                assert '长度都 +5' in success, success
                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['u1']['power'] == 65
                    assert users['u2']['power'] == 65
                n.random.SystemRandom = lambda: FixedRoll(100)
                crash = n._bond_reply('g1', 'u1', '甲', 'u2', '乙')
                assert '长度都 -5' in crash, crash
                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['u1']['power'] == 60
                    assert users['u2']['power'] == 60
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

    def t_all_item_effects_count_down_as_five_duel_rounds():
        user = {
            'pending_items': {
                'viagra': n.ITEM_EFFECT_DUEL_ROUNDS,
                'guard': n.ITEM_EFFECT_DUEL_ROUNDS,
                'steal': n.ITEM_EFFECT_DUEL_ROUNDS,
                'lock': n.ITEM_EFFECT_DUEL_ROUNDS,
                'reflect': n.ITEM_EFFECT_DUEL_ROUNDS,
            }
        }
        for item in ('viagra', 'guard', 'steal', 'lock', 'reflect'):
            assert n._has_item_effect(user, item)
        for remaining in (4, 3, 2, 1):
            n._advance_duel_item_effects(user)
            assert set(user['pending_items'].values()) == {remaining}
        n._advance_duel_item_effects(user)
        assert user['pending_items'] == {}
        for item in ('viagra', 'guard', 'steal', 'lock', 'reflect'):
            assert not n._has_item_effect(user, item)

        legacy_user = {'pending_items': {'lock_gain_block': n.ITEM_EFFECT_DUEL_ROUNDS}}
        assert n._has_item_effect(legacy_user, 'lock')
        assert legacy_user['pending_items'] == {'lock': n.ITEM_EFFECT_DUEL_ROUNDS}

    def t_guard_only_counts_down_when_it_triggers():
        class ActorWinRng:
            def __init__(self):
                self.random_values = iter([0.10, 0.99, 0.99, 0.99, 0.99])

            def random(self) -> float:
                return next(self.random_values)

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', 'u1', '甲')
                    target = n._user(group, 'g1', 'u2', '乙')
                    actor['power'] = 100
                    target['power'] = 100
                    actor['pending_items'] = {'guard': 3, 'viagra': 3}
                    target['pending_items'] = {'guard': 3, 'viagra': 3}
                    n._save_unlocked(data)

                n.random.SystemRandom = ActorWinRng
                reply = n._duel('g1', 'u1', '甲', 'u2', '乙')
                assert '(胜方)🎉甲胜出！' in reply, reply
                assert '乙 的护裆触发' in reply, reply
                assert '甲 的护裆触发' not in reply, reply
                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['u1']['pending_items']['guard'] == 3
                    assert users['u1']['pending_items']['viagra'] == 2
                    assert users['u2']['pending_items']['guard'] == 2
                    assert users['u2']['pending_items']['viagra'] == 2
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

    def t_lock_card_blocks_self_loss_or_target_gain_for_five_duels():
        class TargetWinRng:
            def random(self) -> float:
                return 0.99

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        class ActorWinRng:
            def random(self) -> float:
                return 0.0

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        def run_case(*, target_lock: bool, rng_cls=TargetWinRng) -> tuple[str, dict]:
            with tempfile.TemporaryDirectory() as td:
                base = Path(td)
                orig_state, orig_lock, orig_rng, orig_remove, orig_cooldown, orig_blowout = (
                    n.STATE_PATH,
                    n.LOCK_PATH,
                    n.random.SystemRandom,
                    n.warehouse_remove_item,
                    n.NIUNIU_USER_COOLDOWN_SECONDS,
                    n.NIUNIU_BLOWOUT_CHANCE_PER_POWER,
                )
                try:
                    n.STATE_PATH = base / 'niuniu_duel.json'
                    n.LOCK_PATH = base / 'niuniu_duel.lock'
                    n.NIUNIU_USER_COOLDOWN_SECONDS = 0
                    n.NIUNIU_BLOWOUT_CHANCE_PER_POWER = 0
                    n.warehouse_remove_item = lambda *_args, **_kwargs: {}
                    with n._StateLock():
                        data = n._load_unlocked()
                        group = n._group(data, 'g1')
                        n._user(group, 'g1', 'u1', '甲')['power'] = 60
                        n._user(group, 'g1', 'u2', '乙')['power'] = 60
                        n._save_unlocked(data)
                    if target_lock:
                        armed = n._use_item_reply('g1', 'u1', '甲', '锁牛卡', target_id='u2', target_name='乙')
                        assert 'TA 5 局内长度不增不减' in armed, armed
                        assert '锁长卡5局' in armed, armed
                        assert '牛牛决斗里的长度增长无效' not in armed, armed
                    else:
                        armed = n._use_item_reply('g1', 'u1', '甲', '锁牛卡')
                        assert '效果持续之后 5 局牛牛决斗' in armed, armed
                    n.random.SystemRandom = rng_cls
                    replies = [n._duel('g1', 'u1', '甲', 'u2', '乙') for _ in range(6)]
                    with n._StateLock():
                        data = n._load_unlocked()
                    return replies, data['groups'][n.GLOBAL_GROUP_ID]['users']
                finally:
                    n.STATE_PATH = orig_state
                    n.LOCK_PATH = orig_lock
                    n.random.SystemRandom = orig_rng
                    n.warehouse_remove_item = orig_remove
                    n.NIUNIU_USER_COOLDOWN_SECONDS = orig_cooldown
                    n.NIUNIU_BLOWOUT_CHANCE_PER_POWER = orig_blowout

        self_replies, self_users = run_case(target_lock=False)
        assert all('甲 的锁长卡触发，本次长度不变' in reply for reply in self_replies[:5]), self_replies
        assert '甲 的锁长卡触发，本次长度不变' not in self_replies[5], self_replies
        assert self_users['u1']['power'] == 57
        assert self_users['u2']['power'] == 66
        assert 'lock' not in self_users['u1'].get('pending_items', {})

        target_replies, target_users = run_case(target_lock=True)
        assert all('乙 的锁长卡触发，本次长度不变' in reply for reply in target_replies[:5]), target_replies
        assert '乙 的锁长卡触发，本次长度不变' not in target_replies[5], target_replies
        assert target_users['u1']['power'] == 44
        assert target_users['u2']['power'] == 61
        assert 'lock' not in target_users['u2'].get('pending_items', {})

        target_loss_replies, target_loss_users = run_case(target_lock=True, rng_cls=ActorWinRng)
        assert all('乙 的锁长卡触发，本次长度不变' in reply for reply in target_loss_replies[:5]), target_loss_replies
        assert target_loss_users['u2']['power'] == 59
        assert 'lock' not in target_loss_users['u2'].get('pending_items', {})

    def t_same_niuniu_item_cannot_be_used_twice_while_active():
        removed: list[str] = []

        def fake_remove(_user_id, item_id, *_args, **_kwargs):
            removed.append(item_id)

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_remove, orig_cooldown = n.STATE_PATH, n.LOCK_PATH, n.warehouse_remove_item, n.NIUNIU_USER_COOLDOWN_SECONDS
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.warehouse_remove_item = fake_remove
                n.NIUNIU_USER_COOLDOWN_SECONDS = 0

                first = n._use_item_reply('g1', 'u1', '甲', '护裆')
                assert '已使用 护裆' in first, first
                assert '护裆5局' in first, first

                second = n._use_item_reply('g1', 'u1', '甲', '护裆')
                assert '护裆 已在生效中' in second, second
                assert '剩余 5 局' in second, second
                assert '同一个道具当前只能生效一个' in second, second

                different = n._use_item_reply('g1', 'u1', '甲', '伟哥')
                assert '已使用 伟哥' in different, different
                assert '护裆5局' in different and '伟哥5局' in different, different
                assert removed == ['niuniu:guard', 'niuniu:viagra'], removed

                with n._StateLock():
                    data = n._load_unlocked()
                    pending = data['groups'][n.GLOBAL_GROUP_ID]['users']['u1']['pending_items']
                assert pending['guard'] == n.ITEM_EFFECT_DUEL_ROUNDS
                assert pending['viagra'] == n.ITEM_EFFECT_DUEL_ROUNDS
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.warehouse_remove_item = orig_remove
                n.NIUNIU_USER_COOLDOWN_SECONDS = orig_cooldown

    def t_profile_reply_shows_active_niuniu_items():
        removed: list[str] = []

        def fake_remove(_user_id, item_id, *_args, **_kwargs):
            removed.append(item_id)

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_remove = n.STATE_PATH, n.LOCK_PATH, n.warehouse_remove_item
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.warehouse_remove_item = fake_remove

                empty = n._profile_reply('g1', 'u1', '甲')
                assert '正在使用道具：暂无' in empty, empty
                assert '你的牛牛道具：' not in empty, empty

                armed = n._use_item_reply('g1', 'u1', '甲', '护裆')
                assert '已使用 护裆' in armed, armed
                profile = n._profile_reply('g1', 'u1', '甲')
                assert '正在使用道具：护裆5局' in profile, profile
                assert '发送“牛牛帮助”查看完整玩法和道具说明。' in profile, profile
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.warehouse_remove_item = orig_remove

    def t_daily_length_modifier_is_disabled_in_profile_and_effective_power():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state = n.STATE_PATH
            orig_lock = n.LOCK_PATH
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    user = n._user(group, 'g1', 'u1', '甲')
                    user['power'] = 144
                    n._save_unlocked(data)

                modifier, fortune = n._daily_modifier('g1', 'u1', '2099-01-01')
                assert (modifier, fortune) == (0, '稳定发挥')
                with n._StateLock():
                    data = n._load_unlocked()
                    user = data['groups'][n.GLOBAL_GROUP_ID]['users']['u1']
                    assert n._effective_power('g1', 'u1', user, today='2099-01-01') == 144

                profile = n._profile_reply('g1', 'u1', '甲')
                assert '（今日 +0，实战 144，稳定发挥）' in profile, profile
                assert '离谱缩水' not in profile and '暴涨' not in profile, profile
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock

    def t_target_profile_command_uses_existing_profile_reply():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state = n.STATE_PATH
            orig_lock = n.LOCK_PATH
            orig_enabled = n.is_feature_enabled
            orig_resolve = n._resolve_group_member_display_name
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda _group_id, feature: feature == n.FEATURE_NAME
                n._resolve_group_member_display_name = lambda _group_id, _target_id, fallback='': fallback
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    target = n._user(group, 'g1', '10002', '乙')
                    target['power'] = 88
                    n._save_unlocked(data)

                result = n.try_handle('他的牛牛 @乙', {
                    'scene': 'group',
                    'group_id': 'g1',
                    'user_id': '10001',
                    'sender_card': '甲',
                    'message_segments': [
                        {'type': 'text', 'data': {'text': '他的牛牛 '}},
                        {'type': 'at', 'data': {'qq': '10002', 'name': '乙'}},
                    ],
                })
                assert result and result.get('handled') is True
                assert result.get('mentions') == ['10001']
                reply = str(result.get('reply') or '')
                assert '@甲 乙 的牛牛长度：88' in reply, reply
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = orig_enabled
                n._resolve_group_member_display_name = orig_resolve

    def t_target_lock_cannot_be_reused_while_target_lock_is_active():
        removed: list[str] = []

        def fake_remove(_user_id, item_id, *_args, **_kwargs):
            removed.append(item_id)

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_remove = n.STATE_PATH, n.LOCK_PATH, n.warehouse_remove_item
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.warehouse_remove_item = fake_remove

                first = n._use_item_reply('g1', 'u1', '甲', '锁牛卡', target_id='u2', target_name='乙')
                assert '已对 乙 使用 锁长卡' in first, first
                assert '锁长卡5局' in first, first

                second = n._use_item_reply('g1', 'u1', '甲', '锁牛卡', target_id='u2', target_name='乙')
                assert '乙 已有 锁长卡 效果生效中' in second, second
                assert '剩余 5 局' in second, second
                assert '同一个道具当前只能生效一个' in second, second
                assert removed == ['niuniu:lock'], removed
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.warehouse_remove_item = orig_remove

    def t_duel_only_actor_consumes_fatigue():
        class ActorWinRng:
            def random(self) -> float:
                return 0.0

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', 'u1', '甲')
                    target = n._user(group, 'g1', 'u2', '乙')
                    actor['fatigue'] = {'day': n._date_key(), 'value': 20, 'updated_at': n._iso()}
                    target['fatigue'] = {'day': n._date_key(), 'value': 20, 'updated_at': n._iso()}
                    n._save_unlocked(data)

                n.random.SystemRandom = ActorWinRng
                n._duel('g1', 'u1', '甲', 'u2', '乙')

                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['u1']['fatigue']['value'] == 19
                    assert users['u2']['fatigue']['value'] == 20
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

    def t_lock_card_blocks_deer_exercise_gain_for_five_uses():
        class ExerciseRng:
            def random(self) -> float:
                return 0.99

            def randint(self, lo: int, hi: int) -> int:
                assert lo == n.EXERCISE_DELTA_MIN
                assert hi == 16
                return 4

            def choice(self, seq):
                return seq[0]

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng, orig_cooldown = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom, n.NIUNIU_USER_COOLDOWN_SECONDS
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.NIUNIU_USER_COOLDOWN_SECONDS = 0
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    target = n._user(group, 'g1', 'u2', '乙')
                    target['power'] = 60
                    target['pending_items'] = {'lock': n.ITEM_EFFECT_DUEL_ROUNDS}
                    n._save_unlocked(data)

                n.random.SystemRandom = ExerciseRng
                replies = [n.build_deer_checkin_niuniu_text('g1', 'u2', '乙') for _ in range(6)]

                assert all('被锁长卡锁定，本次长度不变' in reply for reply in replies[:5]), replies
                assert '被锁长卡锁定，本次长度不变' not in replies[5], replies
                assert '长度变化 +4' in replies[5], replies
                with n._StateLock():
                    data = n._load_unlocked()
                    user = data['groups'][n.GLOBAL_GROUP_ID]['users']['u2']
                    assert user['power'] == 64
                    assert 'lock' not in user.get('pending_items', {})
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng
                n.NIUNIU_USER_COOLDOWN_SECONDS = orig_cooldown

    def t_duel_merit_uses_shared_net_counter_between_minus_ten_and_plus_ten():
        class SequencedRng:
            outcomes = [0.0] * 10 + [0.99, 0.0, 0.0]

            def __init__(self):
                self.first = self.outcomes.pop(0) if self.outcomes else 0.0
                self.used_first = False

            def random(self) -> float:
                if not self.used_first:
                    self.used_first = True
                    return self.first
                return 0.99

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        grants: list[tuple] = []
        deducts: list[tuple] = []

        def fake_grant(*args, **kwargs):
            grants.append((args, kwargs))
            return {'available': 10}, {'tx_id': f'g{len(grants)}'}

        def fake_deduct(*args, **kwargs):
            deducts.append((args, kwargs))
            return {'available': 10}, {'tx_id': f'd{len(deducts)}'}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            orig_grant, orig_deduct = n.fund_grant_user, n.deduct_merit
            orig_cooldown = n.NIUNIU_USER_COOLDOWN_SECONDS
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                SequencedRng.outcomes = [0.0] * 10 + [0.99, 0.0, 0.0]
                n.random.SystemRandom = SequencedRng
                n.fund_grant_user = fake_grant
                n.deduct_merit = fake_deduct
                n.NIUNIU_USER_COOLDOWN_SECONDS = 0

                replies = [n._duel('g1', '10001', '甲', '10002', '乙') for _ in range(13)]

                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                today = n._date_key()
                assert len(grants) == 12
                assert len(deducts) == 12
                assert users['10001']['daily_duel_merit_net'][today] == 10
                assert users['10002']['daily_duel_merit_net'][today] == -10
                assert '(胜方)🎉甲胜出！\n长度' in replies[0], replies[0]
                assert '功勋 +1(今日净值+1)\n(败方)🐷乙\n长度' in replies[0], replies[0]
                assert '\n功勋 -1(今日净值-1)' in replies[0], replies[0]
                assert '功勋 +1(今日净值+10)\n(败方)🐷乙\n长度' in replies[9], replies[9]
                assert '\n功勋 -1(今日净值-10)' in replies[9], replies[9]
                assert '功勋结算：' not in replies[0], replies[0]
                assert '范围 -10~+10' not in replies[0], replies[0]
                assert all('今天已经挑战 TA 太多次了' not in reply for reply in replies), replies
                assert '乙 今日牛牛决斗功勋净值已达 -10 下限' in replies[-1], replies[-1]
                assert '因乙本次未扣功勋，甲本次不获得功勋。' in replies[-1], replies[-1]
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng
                n.fund_grant_user = orig_grant
                n.deduct_merit = orig_deduct
                n.NIUNIU_USER_COOLDOWN_SECONDS = orig_cooldown

    def t_duel_winner_gets_no_merit_when_loser_cannot_pay():
        class ActorWinRng:
            def __init__(self):
                self.used_first = False

            def random(self) -> float:
                if not self.used_first:
                    self.used_first = True
                    return 0.0
                return 0.99

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        grants: list[tuple] = []
        deducts: list[tuple] = []

        def fake_grant(*args, **kwargs):
            grants.append((args, kwargs))
            return {'available': 10}, {'tx_id': f'g{len(grants)}'}

        def fake_deduct(*args, **kwargs):
            deducts.append((args, kwargs))
            raise n.MeritError('insufficient available merit')

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            orig_grant, orig_deduct = n.fund_grant_user, n.deduct_merit
            orig_cooldown = n.NIUNIU_USER_COOLDOWN_SECONDS
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.random.SystemRandom = ActorWinRng
                n.fund_grant_user = fake_grant
                n.deduct_merit = fake_deduct
                n.NIUNIU_USER_COOLDOWN_SECONDS = 0

                reply = n._duel('g1', '10001', '甲', '10002', '乙')

                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                today = n._date_key()
                assert len(deducts) == 1, deducts
                assert grants == [], grants
                assert users['10001'].get('daily_duel_merit_net', {}).get(today) is None
                assert users['10002'].get('daily_duel_merit_net', {}).get(today) is None
                assert '乙 功勋不足，本次失败不扣功勋。' in reply, reply
                assert '因乙本次未扣功勋，甲本次不获得功勋。' in reply, reply
                assert '功勋结算：' not in reply, reply
                assert '\n功勋 +1' not in reply, reply
                assert '\n功勋 -1' not in reply, reply
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng
                n.fund_grant_user = orig_grant
                n.deduct_merit = orig_deduct
                n.NIUNIU_USER_COOLDOWN_SECONDS = orig_cooldown

    def t_bounty_uses_custom_merit_and_recovers_one_merit_on_defeat():
        class ActorWinRng:
            def __init__(self):
                self.values = iter([0.0] + [0.99] * 20)

            def random(self) -> float:
                return next(self.values)

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        receives: list[tuple] = []
        grants: list[tuple] = []
        duel_deducts: list[tuple] = []

        def fake_receive(*args, **kwargs):
            receives.append((args, kwargs))
            return {'available': 12}, {'tx_id': f'r{len(receives)}'}

        def fake_grant(*args, **kwargs):
            grants.append((args, kwargs))
            return {'available': 20}, {'tx_id': f'g{len(grants)}'}

        def fake_deduct(*args, **kwargs):
            duel_deducts.append((args, kwargs))
            return {'available': 9}, {'tx_id': f'd{len(duel_deducts)}'}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            orig_receive, orig_grant, orig_deduct = n.fund_receive_user, n.fund_grant_user, n.deduct_merit
            orig_cooldown = n.NIUNIU_USER_COOLDOWN_SECONDS
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.fund_receive_user = fake_receive
                n.fund_grant_user = fake_grant
                n.deduct_merit = fake_deduct
                n.NIUNIU_USER_COOLDOWN_SECONDS = 0

                created = n._bounty_reply('g1', '10003', '丙', '10002', '乙', 5)
                assert '赏金 5 功勋已进入军团基金' in created, created
                assert '下一位在牛牛决斗中击败 TA 的人将获得赏金' in created, created
                assert '固定回收' not in created and '目标额外扣自身长度' not in created, created
                assert n._bounty_payout_amount(2) == 1
                assert n._bounty_payout_amount(10) == 9
                assert receives == [(('10003', 5, '牛牛悬赏：乙', '10003'), {'tx_type': 'niuniu_bounty_create'})]

                n.random.SystemRandom = ActorWinRng
                reply = n._duel('g1', '10001', '甲', '10002', '乙')
                assert '乙 身上有悬赏，被击败额外减长 6。' in reply, reply
                assert '悬赏达成：乙 被击败，甲 获得 4 功勋赏金；1 功勋回收至军团基金' in reply, reply
                assert any(call[0][:3] == ('10001', 4, '牛牛悬赏达成：击败 乙') for call in grants), grants
                with n._StateLock():
                    data = n._load_unlocked()
                    assert '10002' not in data['groups'][n.GLOBAL_GROUP_ID]['bounties']
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['10002']['power'] == 53
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng
                n.fund_receive_user = orig_receive
                n.fund_grant_user = orig_grant
                n.deduct_merit = orig_deduct
                n.NIUNIU_USER_COOLDOWN_SECONDS = orig_cooldown

    def t_bounty_cancel_refunds_only_to_issuer():
        receives: list[tuple] = []
        grants: list[tuple] = []

        def fake_receive(*args, **kwargs):
            receives.append((args, kwargs))
            return {'available': 12}, {'tx_id': f'r{len(receives)}'}

        def fake_grant(*args, **kwargs):
            grants.append((args, kwargs))
            return {'available': 17}, {'tx_id': f'g{len(grants)}'}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            orig_receive, orig_grant = n.fund_receive_user, n.fund_grant_user
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.fund_receive_user = fake_receive
                n.fund_grant_user = fake_grant

                created = n._bounty_reply('g1', '10003', '丙', '10002', '乙', 5)
                assert '已悬赏 乙' in created, created

                denied = n._cancel_bounty_reply('g1', '10001', '甲', '10002', '乙')
                assert '只能由发布者撤回' in denied, denied
                assert grants == []

                cancelled = n._cancel_bounty_reply('g1', '10003', '丙', '10002', '乙')
                assert '已撤回对 乙 的悬赏' in cancelled, cancelled
                assert '退回 5 功勋' in cancelled, cancelled
                assert grants == [(('10003', 5, '牛牛撤回悬赏：乙', 'niuniu_bounty'), {'tx_type': 'niuniu_bounty_cancel'})]

                with n._StateLock():
                    data = n._load_unlocked()
                    assert '10002' not in data['groups'][n.GLOBAL_GROUP_ID]['bounties']

                missing = n._cancel_bounty_reply('g1', '10003', '丙', '10002', '乙')
                assert '没有可撤回的悬赏' in missing, missing
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.fund_receive_user = orig_receive
                n.fund_grant_user = orig_grant

    def t_rank_reply_marks_active_bounties():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', '10001', '甲')
                    actor['power'] = 120
                    actor['wins'] = 3
                    target = n._user(group, 'g1', '10002', '乙')
                    target['power'] = 100
                    group['bounties'] = {'10001': {'amount_merit': 5, 'by': '10003', 'by_name': '丙'}}
                    n._save_unlocked(data)

                rank = n._rank_reply('g1')
                assert '甲（悬赏5功勋）：长度 120' in rank, rank
                assert '乙（悬赏' not in rank, rank
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock

    def t_niuniu_item_cap_reclaims_overstock_and_limits_purchase():
        applied: list[tuple] = []

        def fake_get_warehouse(_user_id):
            return {'items': {
                'niuniu:guard': {'count': 5},
                'niuniu:lock': {'count': 3},
                'farm:item:普通鱼饵': {'count': 9},
            }}

        def fake_apply_changes(user_id, *, removes=None, reason='', **_kwargs):
            applied.append((user_id, removes, reason))
            return {'items': {}}

        old_get_warehouse, old_apply_changes = n.warehouse_get_warehouse, n.warehouse_apply_changes
        try:
            n.warehouse_get_warehouse = fake_get_warehouse
            n.warehouse_apply_changes = fake_apply_changes
            reclaimed = n._clamp_niuniu_item_cap('10001')
            assert reclaimed == {'niuniu:guard': 2}, reclaimed
            assert applied == [('10001', {'niuniu:guard': 2}, 'niuniu_item_cap_reclaim')]
            assert n._format_reclaimed_niuniu_items(reclaimed) == '护裆×2'
        finally:
            n.warehouse_get_warehouse = old_get_warehouse
            n.warehouse_apply_changes = old_apply_changes

        purchases: list[tuple] = []
        charges: list[tuple] = []

        def fake_get_items(_user_id, **_kwargs):
            return {'items': {'niuniu:guard': {'count': 2}}}

        def fake_apply_item_changes(user_id, *, adds=None, **_kwargs):
            purchases.append((user_id, adds))
            return {'items': adds or {}}

        def fake_fund_receive(*args, **kwargs):
            charges.append((args, kwargs))
            return {'available': 8}, {'tx_id': 'tx1'}

        old_get_items = asset_market.asset_service.get_items
        old_apply_item_changes = asset_market.asset_service.apply_item_changes
        old_fund_receive = asset_market.fund_receive_user
        try:
            asset_market.asset_service.get_items = fake_get_items
            asset_market.asset_service.apply_item_changes = fake_apply_item_changes
            asset_market.fund_receive_user = fake_fund_receive
            _wallet, _tx, product = asset_market.purchase('10001', '护裆', count=5)
            assert int(product.get('purchased_count') or 0) == 1
            assert int(product.get('requested_count') or 0) == 5
            assert charges == [(('10001', 2, '商店购买：牛牛商店 护裆×1'), {'operator_user_id': 'asset_market', 'tx_type': 'store_purchase'})]
            assert purchases == [('10001', {'niuniu:guard': 1})]

            asset_market.asset_service.get_items = lambda *_args, **_kwargs: {'items': {'niuniu:guard': {'count': 3}}}
            try:
                asset_market.purchase('10001', '护裆', count=1)
            except asset_market.asset_service.AssetError as exc:
                assert 'niuniu item cap reached' in str(exc)
            else:
                raise AssertionError('expected niuniu item cap error')
        finally:
            asset_market.asset_service.get_items = old_get_items
            asset_market.asset_service.apply_item_changes = old_apply_item_changes
            asset_market.fund_receive_user = old_fund_receive

    def t_deer_exercise_consumes_fatigue_state():
        class ExerciseRng:
            def __init__(self):
                self.random_values = iter([0.99, 0.99])

            def random(self) -> float:
                return next(self.random_values)

            def randint(self, lo: int, hi: int) -> int:
                assert lo == n.EXERCISE_DELTA_MIN
                assert hi == 16
                return 4

            def choice(self, seq):
                return seq[0]

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_rng = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    user = n._user(group, 'g1', 'u1', '甲')
                    user['power'] = 60
                    user['fatigue'] = {'day': n._date_key(), 'value': 5, 'updated_at': n._iso()}
                    n._save_unlocked(data)
                n.random.SystemRandom = ExerciseRng
                reply = n.build_deer_checkin_niuniu_text('g1', 'u1', '甲')
                assert '锻炼完成，长度变化 +4' in reply, reply
                assert '牛牛补缸' not in reply, reply
                assert '当前长度 64（60->64）' in reply, reply
                assert '疲劳：重度疲劳（疲劳值 4/20' in reply, reply
                with n._StateLock():
                    data = n._load_unlocked()
                    user = data['groups'][n.GLOBAL_GROUP_ID]['users']['u1']
                    assert user['power'] == 64
                    assert user['fatigue']['value'] == 4
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

    def t_new_month_rolls_over_power_by_length_bracket_once():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock, orig_month_key = n.STATE_PATH, n.LOCK_PATH, n._month_key
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n._month_key = lambda dt=None: '2026-06'
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    users = group.setdefault('users', {})
                    for uid, power in {
                        'below_start': 40,
                        'normal': 104,
                        'giant': 105,
                        'king': 130,
                        'cosmic': 484,
                    }.items():
                        users[uid] = {
                            'user_id': uid,
                            'name': uid,
                            'power': power,
                            'wins': 0,
                            'losses': 0,
                            'draws': 0,
                            'streak': 0,
                            'best_streak': 0,
                            'season_started_at': '2026-05',
                            'season_stats': {'2026-05': {'wins': 3, 'losses': 1, 'draws': 0, 'points': 9}},
                        }
                    n._save_unlocked(data)

                expected = {
                    'below_start': 60,
                    'normal': 60,
                    'giant': 105,
                    'king': 130,
                    'cosmic': 160,
                }
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    for uid, expected_power in expected.items():
                        user = n._user(group, 'g1', uid, uid)
                        assert user['power'] == expected_power
                        assert user['season_started_at'] == '2026-06'
                        assert user['season_stats']['2026-05']['points'] == 9
                    n._save_unlocked(data)

                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    group['users']['cosmic']['power'] = 222
                    user = n._user(group, 'g1', 'cosmic', 'cosmic')
                    assert user['power'] == 222
                    assert user['season_started_at'] == '2026-06'
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n._month_key = orig_month_key

    def t_inject_reply_records_total_and_avatar_media():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            old_enabled = n.is_feature_enabled
            old_client = n.get_napcat_client

            class FakeMemberListNapcat:
                def get_group_member_list(self, group_id):
                    assert group_id == '123456789'
                    return {'ok': True, 'body': {'retcode': 0, 'data': [
                        {'user_id': 10001, 'card': '甲'},
                        {'user_id': 10002, 'card': '乙'},
                    ]}}

            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda group_id, feature: True
                n.get_napcat_client = lambda: FakeMemberListNapcat()
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, '123456789')
                    actor = n._user(group, '123456789', '10001', '甲')
                    actor['power'] = 100
                    n._user(group, '123456789', '10002', '乙')
                    n._save_unlocked(data)
                ret = n.try_handle('注入', {
                    'scene': 'group',
                    'group_id': '123456789',
                    'user_id': '10001',
                    'display_name': '甲',
                    'message_segments': [],
                })
                assert ret and ret.get('handled') is True
                reply = ret.get('reply') or ''
                assert '【注入】💉' in reply
                assert '发起方：甲' in reply
                assert '目标：乙' in reply
                assert '本次注入：' in reply and '✨' in reply
                assert 'mL 脱氧核糖核酸' in reply
                assert '今日累计：' in reply
                assert '牛牛长度：100' in reply
                assert '疲劳消耗：-1（剩余 19/20）' in reply
                assert reply.count('💉') == 1
                assert 'MEDIA:https://q1.qlogo.cn/g?b=qq&nk=10002&s=640' in reply
                with n._StateLock():
                    data = n._load_unlocked()
                    assert data['groups'][n.GLOBAL_GROUP_ID]['users']['10001']['fatigue']['value'] == 19
                rank = n._inject_rank_reply('123456789')
                assert '今日注入排行榜' in rank
                assert '【输出榜】' in rank and '【吃货榜】' in rank
                assert '甲' in rank and '乙' in rank and 'mL' in rank
                assert '（今日火力王）' in rank and '（今日榨汁机）' in rank
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled
                n.get_napcat_client = old_client

    test_case('stats_text_helper_contains_core_numbers', t_stats_text_helper_contains_core_numbers)
    test_case('judgement_values_vary_with_probability_roll', t_judgement_values_vary_with_probability_roll)
    test_case('duel_probability_scales_fairly_by_length_gap', t_duel_probability_scales_fairly_by_length_gap)
    test_case('duel_percent_length_rewards_and_penalties', t_duel_percent_length_rewards_and_penalties)
    test_case('niuniu_item_prices_match_current_policy', t_niuniu_item_prices_match_current_policy)
    test_case('exercise_delta_scales_by_current_length', t_exercise_delta_scales_by_current_length)
    test_case('short_duel_and_bond_aliases_parse_with_mention', t_short_duel_and_bond_aliases_parse_with_mention)
    test_case('duel_reply_and_records_show_stats', t_duel_reply_and_records_show_stats)
    test_case('reset_with_mention_is_rejected_without_mutating_actor_or_target', t_reset_with_mention_is_rejected_without_mutating_actor_or_target)
    test_case('reflect_duel_keeps_original_judgement_display', t_reflect_duel_keeps_original_judgement_display)
    test_case('dual_reflect_cards_cancel_each_other', t_dual_reflect_cards_cancel_each_other)
    test_case('cut_niuniu_is_alyx_only_and_halves_target_power', t_cut_niuniu_is_alyx_only_and_halves_target_power)
    test_case('duel_reply_keeps_all_special_status_notes', t_duel_reply_keeps_all_special_status_notes)
    test_case('injection_amount_scales_with_niuniu_length', t_injection_amount_scales_with_niuniu_length)
    test_case('blowout_chance_scales_with_niuniu_length', t_blowout_chance_scales_with_niuniu_length)
    test_case('deer_exercise_can_blowout_by_length', t_deer_exercise_can_blowout_by_length)
    test_case('short_length_can_blowout_on_zero_roll', t_short_length_can_blowout_on_zero_roll)
    test_case('duel_can_blowout_by_length', t_duel_can_blowout_by_length)
    test_case('blowout_recovery_spends_merit_and_restores_last_loss_once', t_blowout_recovery_spends_merit_and_restores_last_loss_once)
    test_case('blowout_recovery_with_mention_charges_actor_and_restores_target', t_blowout_recovery_with_mention_charges_actor_and_restores_target)
    test_case('bond_reply_changes_power_by_plus_or_minus_five', t_bond_reply_changes_power_by_plus_or_minus_five)
    test_case('all_item_effects_count_down_as_five_duel_rounds', t_all_item_effects_count_down_as_five_duel_rounds)
    test_case('guard_only_counts_down_when_it_triggers', t_guard_only_counts_down_when_it_triggers)
    test_case('lock_card_blocks_self_loss_or_target_gain_for_five_duels', t_lock_card_blocks_self_loss_or_target_gain_for_five_duels)
    test_case('same_niuniu_item_cannot_be_used_twice_while_active', t_same_niuniu_item_cannot_be_used_twice_while_active)
    test_case('profile_reply_shows_active_niuniu_items', t_profile_reply_shows_active_niuniu_items)
    test_case('daily_length_modifier_is_disabled_in_profile_and_effective_power', t_daily_length_modifier_is_disabled_in_profile_and_effective_power)
    test_case('target_profile_command_uses_existing_profile_reply', t_target_profile_command_uses_existing_profile_reply)
    test_case('target_lock_cannot_be_reused_while_target_lock_is_active', t_target_lock_cannot_be_reused_while_target_lock_is_active)
    test_case('duel_only_actor_consumes_fatigue', t_duel_only_actor_consumes_fatigue)
    test_case('lock_card_blocks_deer_exercise_gain_for_five_uses', t_lock_card_blocks_deer_exercise_gain_for_five_uses)
    test_case('duel_merit_uses_shared_net_counter_between_minus_ten_and_plus_ten', t_duel_merit_uses_shared_net_counter_between_minus_ten_and_plus_ten)
    test_case('duel_winner_gets_no_merit_when_loser_cannot_pay', t_duel_winner_gets_no_merit_when_loser_cannot_pay)
    test_case('bounty_uses_custom_merit_and_recovers_one_merit_on_defeat', t_bounty_uses_custom_merit_and_recovers_one_merit_on_defeat)
    test_case('bounty_cancel_refunds_only_to_issuer', t_bounty_cancel_refunds_only_to_issuer)
    test_case('rank_reply_marks_active_bounties', t_rank_reply_marks_active_bounties)
    test_case('niuniu_item_cap_reclaims_overstock_and_limits_purchase', t_niuniu_item_cap_reclaims_overstock_and_limits_purchase)
    test_case('deer_exercise_consumes_fatigue_state', t_deer_exercise_consumes_fatigue_state)
    test_case('new_month_rolls_over_power_by_length_bracket_once', t_new_month_rolls_over_power_by_length_bracket_once)
    test_case('inject_reply_records_total_and_avatar_media', t_inject_reply_records_total_and_avatar_media)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
