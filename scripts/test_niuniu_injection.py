#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from app import main as app_main
from qq_agent_service.skills import niuniu_duel as n
from qq_agent_service.skills.non_at_group_commands import route as non_at_group_route


def run() -> dict:
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, fn):
        try:
            fn()
            out['tests_passed'] += 1
        except Exception as exc:
            out['tests_failed'] += 1
            out['failed_tests'].append({'name': name, 'error': str(exc)})

    def t_injection_amount_scales_with_niuniu_length():
        small = n._injection_amount_ml(20, roll=0.5)
        large = n._injection_amount_ml(180, roll=0.5)
        assert small > 0
        assert large > small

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
                ctx = {
                    'scene': 'group',
                    'group_id': 'g1',
                    'user_id': '10001',
                    'display_name': '甲',
                    'message_segments': [],
                }
                ret = n.try_handle('注入', ctx)
                assert ret and ret.get('handled') is True
                assert ret.get('allow_group_media_caption') is True
                reply = ret.get('reply') or ''
                assert '【注入】' in reply
                assert '脱氧核糖核酸' in reply
                assert '牛牛长度 100' in reply
                assert '当前疲劳值 19/20' in reply
                assert 'MEDIA:https://q1.qlogo.cn/g?b=qq&nk=10002&s=640' in reply
                with n._StateLock():
                    data = n._load_unlocked()
                    actor_state = data['groups'][n.GLOBAL_GROUP_ID]['users']['10001']
                    assert actor_state['fatigue']['value'] == 19
                    assert actor_state['daily_injections_done'][n._date_key()] == 1
                with n._StateLock():
                    data = n._load_unlocked()
                    actor_state = data['groups'][n.GLOBAL_GROUP_ID]['users']['10001']
                    n._mark_user_action(actor_state, '2000-01-01T00:00:00+00:00')
                    n._save_unlocked(data)
                local = non_at_group_route('注入', ctx)
                assert local and local.get('handled') is True
                assert local.get('source') == 'niuniu_duel_non_at'
                assert local.get('allow_group_media_caption') is True
                rank = n._inject_rank_reply('g1')
                assert '今日注入排行榜' in rank
                assert '乙' in rank and 'mL' in rank
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled

    def t_injection_is_blocked_when_actor_fatigue_empty():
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
                    actor['fatigue'] = {'day': n._date_key(), 'value': 0, 'updated_at': n._iso()}
                    n._user(group, 'g1', '10002', '乙')
                    n._save_unlocked(data)
                ret = n.try_handle('注入', {'scene': 'group', 'group_id': 'g1', 'user_id': '10001', 'display_name': '甲', 'message_segments': []})
                assert ret and ret.get('handled') is True
                reply = ret.get('reply') or ''
                assert '累趴了' in reply
                assert 'MEDIA:' not in reply
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled

    def t_non_at_injection_preserves_group_media_caption_opt_in():
        ctx = app_main._local_group_reply_context(
            {'allow_group_media_caption': True},
            envelope={'message_id': 'mid-1'},
            user_id='10001',
            handler_name='niuniu_duel',
        )
        assert ctx['allow_group_media_caption'] is True
        assert ctx['non_at_handler'] == 'niuniu_duel'
        assert ctx['media_first'] is False

    def t_mentions_and_resolved_targets_prefer_sender_card_over_nickname():
        parsed = n._extract_mentions({
            'message_segments': [
                {'type': 'at', 'data': {'qq': '10002', 'name': '昵称乙', 'card': '群名片乙'}},
            ],
        })
        assert parsed == [{'user_id': '10002', 'name': '群名片乙'}]

        class FakeNapcat:
            def get_group_member_info(self, group_id, user_id, no_cache=False):
                return {'body': {'data': {'card': '群名片乙', 'nickname': '昵称乙'}}}

        old_client = n.get_napcat_client
        try:
            n.get_napcat_client = lambda: FakeNapcat()
            assert n._resolve_group_member_display_name('g1', '10002', '昵称乙') == '群名片乙'
        finally:
            n.get_napcat_client = old_client

    test_case('injection_amount_scales_with_niuniu_length', t_injection_amount_scales_with_niuniu_length)
    test_case('inject_reply_records_total_and_avatar_media', t_inject_reply_records_total_and_avatar_media)
    test_case('injection_is_blocked_when_actor_fatigue_empty', t_injection_is_blocked_when_actor_fatigue_empty)
    test_case('non_at_injection_preserves_group_media_caption_opt_in', t_non_at_injection_preserves_group_media_caption_opt_in)
    test_case('mentions_and_resolved_targets_prefer_sender_card_over_nickname', t_mentions_and_resolved_targets_prefer_sender_card_over_nickname)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
