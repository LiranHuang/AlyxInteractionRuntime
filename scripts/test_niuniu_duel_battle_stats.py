#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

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
        )
        assert '(胜方)🎉甲胜出！' in no_fatigue_text
        assert '(败方)🐷乙' in no_fatigue_text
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
        assert short_duel and short_duel.get('kind') == 'duel'

        use_lock = n._parse('使用 锁牛卡', {'message_segments': []})
        assert use_lock and use_lock.get('kind') == 'use_item'
        assert use_lock.get('item_text') == '锁牛卡'
        use_target_lock = n._parse('使用 锁牛卡 @乙', bond_ctx)
        assert use_target_lock and use_target_lock.get('kind') == 'use_item'
        assert use_target_lock.get('item_text') == '锁牛卡'
        assert use_target_lock.get('mentions') == [{'user_id': '10002', 'name': '乙'}]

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
                assert '疲劳值：' in reply and '/20' in reply
                records = n._records_reply('111840729', 'u1', '挑战者')
                assert '本轮判定 ' in records
                assert '长度 ' in records
                assert '🎲' not in records and '📏' not in records
                assert '最终战力 ' not in records and '掷点 ' not in records
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock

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
                assert '乙 的反弹卡触发，硬是反杀了。' in reply, reply
                assert '乙 的偷牛卡触发，额外偷取 3 点。' in reply, reply
                assert '甲 的护裆触发，损失减少到 0。' in reply, reply
                assert '疲劳值：甲 19/20；乙 19/20。' in reply, reply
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
        base = n._niuniu_blowout_chance(n.NIUNIU_BLOWOUT_SAFE_POWER)
        above_base = n._niuniu_blowout_chance(n.NIUNIU_BLOWOUT_SAFE_POWER + 1)
        large = n._niuniu_blowout_chance(300)
        capped = n._niuniu_blowout_chance(999999)
        assert small == 0.0
        assert base == 0.0
        assert abs(above_base - ((n.NIUNIU_BLOWOUT_SAFE_POWER + 1) * 0.0002)) < 0.000001
        assert abs(large - (300 * 0.0002)) < 0.000001
        assert large > above_base
        assert capped == n.NIUNIU_BLOWOUT_MAX_CHANCE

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
                assert '当前长度 100（200->100）' in reply, reply
                with n._StateLock():
                    data = n._load_unlocked()
                    assert data['groups'][n.GLOBAL_GROUP_ID]['users']['u1']['power'] == 100
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

    def t_safe_length_never_blowouts_even_on_zero_roll():
        class ZeroRng:
            def random(self) -> float:
                return 0.0

        user = {'power': n.NIUNIU_BLOWOUT_SAFE_POWER}
        assert n._apply_length_blowout(user, n.NIUNIU_BLOWOUT_SAFE_POWER, ZeroRng()) is False
        assert user['power'] == n.NIUNIU_BLOWOUT_SAFE_POWER
        user = {'power': 99}
        assert n._apply_length_blowout(user, 99, ZeroRng()) is False
        assert user['power'] == 99
        user = {'power': 50}
        assert n._apply_length_blowout(user, 50, ZeroRng()) is False
        assert user['power'] == 50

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
                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['u1']['power'] == 100
                    assert users['u2']['power'] == 59
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng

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

    def t_all_item_effects_count_down_as_three_duel_rounds():
        user = {
            'pending_items': {
                'viagra': n.ITEM_EFFECT_DUEL_ROUNDS,
                'guard': n.ITEM_EFFECT_DUEL_ROUNDS,
                'steal': n.ITEM_EFFECT_DUEL_ROUNDS,
                'lock': n.ITEM_EFFECT_DUEL_ROUNDS,
                'reflect': n.ITEM_EFFECT_DUEL_ROUNDS,
                'lock_gain_block': n.ITEM_EFFECT_DUEL_ROUNDS,
            }
        }
        for item in ('viagra', 'guard', 'steal', 'lock', 'reflect', 'lock_gain_block'):
            assert n._has_item_effect(user, item)
        n._advance_duel_item_effects(user)
        assert set(user['pending_items'].values()) == {2}
        n._advance_duel_item_effects(user)
        assert set(user['pending_items'].values()) == {1}
        n._advance_duel_item_effects(user)
        assert user['pending_items'] == {}
        for item in ('viagra', 'guard', 'steal', 'lock', 'reflect', 'lock_gain_block'):
            assert not n._has_item_effect(user, item)

    def t_lock_card_blocks_self_loss_or_target_gain_for_three_duels():
        class TargetWinRng:
            def random(self) -> float:
                return 0.99

            def randint(self, lo: int, _hi: int) -> int:
                return lo

            def choice(self, seq):
                return seq[0]

        def run_case(*, target_lock: bool) -> tuple[str, dict]:
            with tempfile.TemporaryDirectory() as td:
                base = Path(td)
                orig_state, orig_lock, orig_rng, orig_remove, orig_cooldown = n.STATE_PATH, n.LOCK_PATH, n.random.SystemRandom, n.warehouse_remove_item, n.NIUNIU_USER_COOLDOWN_SECONDS
                try:
                    n.STATE_PATH = base / 'niuniu_duel.json'
                    n.LOCK_PATH = base / 'niuniu_duel.lock'
                    n.NIUNIU_USER_COOLDOWN_SECONDS = 0
                    n.warehouse_remove_item = lambda *_args, **_kwargs: {}
                    with n._StateLock():
                        data = n._load_unlocked()
                        group = n._group(data, 'g1')
                        n._user(group, 'g1', 'u1', '甲')['power'] = 60
                        n._user(group, 'g1', 'u2', '乙')['power'] = 60
                        n._save_unlocked(data)
                    if target_lock:
                        armed = n._use_item_reply('g1', 'u1', '甲', '锁牛卡', target_id='u2', target_name='乙')
                        assert 'TA 3 轮内长度增长无效' in armed, armed
                        assert '锁牛封增3轮' in armed, armed
                        assert '牛牛决斗里的长度增长无效' not in armed, armed
                    else:
                        armed = n._use_item_reply('g1', 'u1', '甲', '锁牛卡')
                        assert '效果持续之后 3 局牛牛决斗' in armed, armed
                    n.random.SystemRandom = TargetWinRng
                    replies = [n._duel('g1', 'u1', '甲', 'u2', '乙') for _ in range(4)]
                    with n._StateLock():
                        data = n._load_unlocked()
                    return replies, data['groups'][n.GLOBAL_GROUP_ID]['users']
                finally:
                    n.STATE_PATH = orig_state
                    n.LOCK_PATH = orig_lock
                    n.random.SystemRandom = orig_rng
                    n.warehouse_remove_item = orig_remove
                    n.NIUNIU_USER_COOLDOWN_SECONDS = orig_cooldown

        self_replies, self_users = run_case(target_lock=False)
        assert all('甲 的锁牛卡触发，本次减长无效' in reply for reply in self_replies[:3]), self_replies
        assert '甲 的锁牛卡触发，本次减长无效' not in self_replies[3], self_replies
        assert self_users['u1']['power'] == 59
        assert self_users['u2']['power'] == 64
        assert 'lock' not in self_users['u1'].get('pending_items', {})

        target_replies, target_users = run_case(target_lock=True)
        assert all('乙 被锁牛卡压制，本次增长无效' in reply for reply in target_replies[:3]), target_replies
        assert '乙 被锁牛卡压制，本次增长无效' not in target_replies[3], target_replies
        assert target_users['u1']['power'] == 56
        assert target_users['u2']['power'] == 61
        assert 'lock_gain_block' not in target_users['u2'].get('pending_items', {})

    def t_lock_card_blocks_deer_exercise_gain_for_three_uses():
        class ExerciseRng:
            def random(self) -> float:
                return 0.99

            def randint(self, lo: int, hi: int) -> int:
                assert lo == n.EXERCISE_DELTA_MIN
                assert hi == n.EXERCISE_DELTA_MAX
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
                    target['pending_items'] = {'lock_gain_block': n.ITEM_EFFECT_DUEL_ROUNDS}
                    n._save_unlocked(data)

                n.random.SystemRandom = ExerciseRng
                replies = [n.build_deer_checkin_niuniu_text('g1', 'u2', '乙') for _ in range(4)]

                assert all('被锁牛卡压制，本次增长无效' in reply for reply in replies[:3]), replies
                assert '被锁牛卡压制，本次增长无效' not in replies[3], replies
                assert '增长 +4' in replies[3], replies
                with n._StateLock():
                    data = n._load_unlocked()
                    user = data['groups'][n.GLOBAL_GROUP_ID]['users']['u2']
                    assert user['power'] == 64
                    assert 'lock_gain_block' not in user.get('pending_items', {})
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.random.SystemRandom = orig_rng
                n.NIUNIU_USER_COOLDOWN_SECONDS = orig_cooldown

    def t_deer_exercise_consumes_fatigue_state():
        class ExerciseRng:
            def __init__(self):
                self.random_values = iter([0.99, 0.99])

            def random(self) -> float:
                return next(self.random_values)

            def randint(self, lo: int, hi: int) -> int:
                assert lo == n.EXERCISE_DELTA_MIN
                assert hi == n.EXERCISE_DELTA_MAX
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
                assert '锻炼完成，增长 +4' in reply, reply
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
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda group_id, feature: True
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', '10001', '甲')
                    actor['power'] = 100
                    n._user(group, 'g1', '10002', '乙')
                    n._save_unlocked(data)
                ret = n.try_handle('注入', {
                    'scene': 'group',
                    'group_id': 'g1',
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
                rank = n._inject_rank_reply('g1')
                assert '今日注入排行榜' in rank
                assert '【输出榜】' in rank and '【吃货榜】' in rank
                assert '甲' in rank and '乙' in rank and 'mL' in rank
                assert '（今日火力王）' in rank and '（今日榨汁机）' in rank
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled

    test_case('stats_text_helper_contains_core_numbers', t_stats_text_helper_contains_core_numbers)
    test_case('judgement_values_vary_with_probability_roll', t_judgement_values_vary_with_probability_roll)
    test_case('short_duel_and_bond_aliases_parse_with_mention', t_short_duel_and_bond_aliases_parse_with_mention)
    test_case('duel_reply_and_records_show_stats', t_duel_reply_and_records_show_stats)
    test_case('duel_reply_keeps_all_special_status_notes', t_duel_reply_keeps_all_special_status_notes)
    test_case('injection_amount_scales_with_niuniu_length', t_injection_amount_scales_with_niuniu_length)
    test_case('blowout_chance_scales_with_niuniu_length', t_blowout_chance_scales_with_niuniu_length)
    test_case('deer_exercise_can_blowout_by_length', t_deer_exercise_can_blowout_by_length)
    test_case('safe_length_never_blowouts_even_on_zero_roll', t_safe_length_never_blowouts_even_on_zero_roll)
    test_case('duel_can_blowout_by_length', t_duel_can_blowout_by_length)
    test_case('bond_reply_changes_power_by_plus_or_minus_five', t_bond_reply_changes_power_by_plus_or_minus_five)
    test_case('all_item_effects_count_down_as_three_duel_rounds', t_all_item_effects_count_down_as_three_duel_rounds)
    test_case('lock_card_blocks_self_loss_or_target_gain_for_three_duels', t_lock_card_blocks_self_loss_or_target_gain_for_three_duels)
    test_case('lock_card_blocks_deer_exercise_gain_for_three_uses', t_lock_card_blocks_deer_exercise_gain_for_three_uses)
    test_case('deer_exercise_consumes_fatigue_state', t_deer_exercise_consumes_fatigue_state)
    test_case('new_month_rolls_over_power_by_length_bracket_once', t_new_month_rolls_over_power_by_length_bracket_once)
    test_case('inject_reply_records_total_and_avatar_media', t_inject_reply_records_total_and_avatar_media)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
