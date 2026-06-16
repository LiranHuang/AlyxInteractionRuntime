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
            actor_fatigue=1, target_fatigue=0,
        )
        assert '甲(本轮判定52)' in text
        assert '⚔️' in text
        assert '乙(本轮判定73)' in text
        assert '(胜方)🎉乙反杀成功！' in text
        assert '长度 95 (+5)' in text
        assert '(败方)🐷甲' in text
        assert '长度 97 (-3)' in text
        assert '————————————\n甲轻度疲劳🥱' in text
        heavy_text = n._fatigue_panel_line('甲', 2)
        assert heavy_text == '甲重度疲劳😵‍💫'
        no_fatigue_text = n._duel_stats_text(
            actor_label='甲', target_label='乙',
            actor_power=100, target_power=90,
            actor_final_power=105, target_final_power=88,
            actor_judgement=55, target_judgement=27,
            result='actor_win',
            actor_fatigue=0, target_fatigue=0,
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
                assert '最终战力' not in reply and '胜率 ' not in reply and '掷点 ' not in reply and '/20' not in reply
                records = n._records_reply('111840729', 'u1', '挑战者')
                assert '本轮判定 ' in records
                assert '长度 ' in records
                assert '🎲' not in records and '📏' not in records
                assert '最终战力 ' not in records and '掷点 ' not in records
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock


    def t_injection_amount_scales_with_niuniu_length():
        small = n._injection_amount_ml(20, roll=0.5)
        large = n._injection_amount_ml(180, roll=0.5)
        assert small > 0
        assert large > small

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

    def t_deer_exercise_fatigue_can_shrink_power():
        class ExerciseFatigueRng:
            def __init__(self):
                self.random_values = iter([0.99, 0.0])

            def random(self) -> float:
                return next(self.random_values)

            def randint(self, lo: int, hi: int) -> int:
                assert lo == n.EXERCISE_FATIGUE_SHRINK_MIN
                assert hi == n.EXERCISE_FATIGUE_SHRINK_MAX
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
                assert n._exercise_fatigue_shrink_chance(2) > n._fatigue_shrink_chance(2)
                n.random.SystemRandom = ExerciseFatigueRng
                reply = n.build_deer_checkin_niuniu_text('g1', 'u1', '甲')
                assert '疲劳反噬，长度 -4' in reply, reply
                assert '当前长度 56（60->56）' in reply, reply
                with n._StateLock():
                    data = n._load_unlocked()
                    assert data['groups'][n.GLOBAL_GROUP_ID]['users']['u1']['power'] == 56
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
                assert ret.get('allow_group_media_caption') is True
                reply = ret.get('reply') or ''
                assert '【注入】💉' in reply
                assert '发起方：甲' in reply
                assert '目标：乙' in reply
                assert '本次注入：' in reply and '✨' in reply
                assert 'mL 脱氧核糖核酸' in reply
                assert '今日累计：' in reply
                assert '牛牛长度：100' in reply
                assert '疲劳消耗：-1' in reply
                assert reply.count('💉') == 1
                assert 'MEDIA:https://q1.qlogo.cn/g?b=qq&nk=10002&s=640' in reply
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
    test_case('duel_reply_and_records_show_stats', t_duel_reply_and_records_show_stats)
    test_case('injection_amount_scales_with_niuniu_length', t_injection_amount_scales_with_niuniu_length)
    test_case('bond_reply_changes_power_by_plus_or_minus_five', t_bond_reply_changes_power_by_plus_or_minus_five)
    test_case('deer_exercise_fatigue_can_shrink_power', t_deer_exercise_fatigue_can_shrink_power)
    test_case('new_month_rolls_over_power_by_length_bracket_once', t_new_month_rolls_over_power_by_length_bracket_once)
    test_case('inject_reply_records_total_and_avatar_media', t_inject_reply_records_total_and_avatar_media)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
