#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from app import main as app_main
from plugins.niuniu import runtime as n
from plugins.non_at_business.runtime import route as non_at_group_route


def run() -> dict:
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, fn):
        try:
            fn()
            out['tests_passed'] += 1
        except Exception as exc:
            out['tests_failed'] += 1
            out['failed_tests'].append({'name': name, 'error': str(exc)})

    class FakeMemberListSnowluma:
        def __init__(self, members):
            self.members = members

        def get_group_member_list(self, group_id):
            assert group_id == '123456789'
            return {'ok': True, 'body': {'retcode': 0, 'data': list(self.members)}}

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
            old_client = n.get_snowluma_client
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda group_id, feature: True
                n.get_snowluma_client = lambda: FakeMemberListSnowluma([
                    {'user_id': 10001, 'card': '甲'},
                    {'user_id': 10002, 'card': '乙'},
                ])
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, '123456789')
                    actor = n._user(group, '123456789', '10001', '甲')
                    actor['power'] = 100
                    n._user(group, '123456789', '10002', '乙')
                    n._save_unlocked(data)
                ctx = {
                    'scene': 'group',
                    'group_id': '123456789',
                    'user_id': '10001',
                    'display_name': '甲',
                    'message_segments': [],
                }
                ret = n.try_handle('注入', ctx)
                assert ret and ret.get('handled') is True
                reply = ret.get('reply') or ''
                assert '【注入】' in reply
                assert '本次注入：' in reply
                assert 'mL 脱氧核糖核酸' in reply
                assert '牛牛长度：100' in reply
                assert '疲劳消耗：-1（剩余 19/20）' in reply
                assert '指定注入消耗' not in reply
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
                named_calls = []

                def dispatch_named(name, _content, _route_context):
                    named_calls.append(name)
                    return {'handled': True, 'reply': 'plugin-owned result'} if name == 'niuniu' else None

                local = non_at_group_route('注入', {**ctx, '_plugin_dispatch_named': dispatch_named})
                assert local and local.get('handled') is True
                assert local.get('source') == 'niuniu_non_at'
                assert named_calls[-1] == 'niuniu'
                rank = n._inject_rank_reply('123456789')
                assert '今日注入排行榜' in rank
                assert '【输出榜】' in rank and '【吃货榜】' in rank
                assert '甲' in rank and '乙' in rank and 'mL' in rank
                assert '（今日火力王）' in rank and '（今日榨汁机）' in rank
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled
                n.get_snowluma_client = old_client

    def t_targeted_injection_costs_one_merit_after_validation():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            old_enabled = n.is_feature_enabled
            old_fund_receive = n.fund_receive_user
            old_client = n.get_snowluma_client
            calls = []
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda group_id, feature: True
                n.get_snowluma_client = lambda: FakeMemberListSnowluma([
                    {'user_id': 10001, 'card': '甲'},
                    {'user_id': 10002, 'card': '乙'},
                ])
                n.fund_receive_user = lambda user_id, amount, reason, operator_user_id, tx_type='deduct': (calls.append((user_id, amount, reason, operator_user_id, tx_type)) or ({'available': 7}, {'tx_id': 'tx1'}))
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, '123456789')
                    actor = n._user(group, '123456789', '10001', '甲')
                    actor['power'] = 100
                    n._user(group, '123456789', '10002', '乙')
                    n._save_unlocked(data)
                ret = n.try_handle('注入', {
                    'scene': 'group', 'group_id': '123456789', 'user_id': '10001', 'display_name': '甲',
                    'message_segments': [{'type': 'at', 'data': {'qq': '10002', 'name': '乙'}}],
                })
                assert ret and ret.get('handled') is True
                reply = ret.get('reply') or ''
                assert '指定注入消耗：-1 功勋（剩余 7）' in reply
                assert calls == [('10001', 1, '牛牛指定注入：乙', '10001', 'niuniu_targeted_injection')]
                with n._StateLock():
                    data = n._load_unlocked()
                    assert data['groups'][n.GLOBAL_GROUP_ID]['users']['10001']['fatigue']['value'] == 19
                    assert data['groups'][n.GLOBAL_GROUP_ID]['users']['10002']['daily_injections'][n._date_key()] > 0
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled
                n.fund_receive_user = old_fund_receive
                n.get_snowluma_client = old_client

    def t_targeted_injection_insufficient_merit_does_not_mutate_niuniu_state():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            old_enabled = n.is_feature_enabled
            old_fund_receive = n.fund_receive_user
            old_get_wallet = n.get_wallet
            old_client = n.get_snowluma_client
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda group_id, feature: True
                n.get_snowluma_client = lambda: FakeMemberListSnowluma([
                    {'user_id': 10001, 'card': '甲'},
                    {'user_id': 10002, 'card': '乙'},
                ])
                n.fund_receive_user = lambda *_args, **_kwargs: (_ for _ in ()).throw(n.EconomyError('insufficient available merit'))
                n.get_wallet = lambda user_id: {'available': 0}
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, '123456789')
                    actor = n._user(group, '123456789', '10001', '甲')
                    actor['power'] = 100
                    n._user(group, '123456789', '10002', '乙')
                    n._save_unlocked(data)
                ret = n.try_handle('注入', {
                    'scene': 'group', 'group_id': '123456789', 'user_id': '10001', 'display_name': '甲',
                    'message_segments': [{'type': 'at', 'data': {'qq': '10002', 'name': '乙'}}],
                })
                reply = (ret or {}).get('reply') or ''
                assert '功勋不够' in reply and '指定注入需要 1 功勋' in reply
                assert reply.count('发送[我的资产]查看余额') == 1
                with n._StateLock():
                    data = n._load_unlocked()
                    actor = data['groups'][n.GLOBAL_GROUP_ID]['users']['10001']
                    target = data['groups'][n.GLOBAL_GROUP_ID]['users']['10002']
                    assert actor.get('daily_injections_done', {}) == {}
                    assert actor['fatigue']['value'] == 20
                    assert target.get('daily_injections', {}) == {}
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled
                n.fund_receive_user = old_fund_receive
                n.get_wallet = old_get_wallet
                n.get_snowluma_client = old_client

    def t_random_injection_skips_users_no_longer_in_group():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            old_enabled = n.is_feature_enabled
            old_client = n.get_snowluma_client

            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda group_id, feature: True
                n.get_snowluma_client = lambda: FakeMemberListSnowluma([
                    {'user_id': 10001, 'card': '甲'},
                    {'user_id': 10003, 'card': '仍在群丙'},
                ])
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, '123456789')
                    actor = n._user(group, '123456789', '10001', '甲')
                    actor['power'] = 100
                    n._user(group, '123456789', '10002', '已退群乙')
                    n._user(group, '123456789', '10003', '仍在群丙')
                    n._save_unlocked(data)
                ret = n.try_handle('注入', {
                    'scene': 'group', 'group_id': '123456789', 'user_id': '10001', 'display_name': '甲',
                    'message_segments': [],
                })
                reply = (ret or {}).get('reply') or ''
                assert '目标：仍在群丙' in reply, reply
                assert '已退群乙' not in reply, reply
                with n._StateLock():
                    data = n._load_unlocked()
                    users = data['groups'][n.GLOBAL_GROUP_ID]['users']
                    assert users['10002'].get('daily_injections', {}) == {}
                    assert users['10003']['daily_injections'][n._date_key()] > 0
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled
                n.get_snowluma_client = old_client

    def t_targeted_injection_rejects_user_no_longer_in_group_before_merit_cost():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            old_enabled = n.is_feature_enabled
            old_client = n.get_snowluma_client
            old_fund_receive = n.fund_receive_user
            calls = []

            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda group_id, feature: True
                n.get_snowluma_client = lambda: FakeMemberListSnowluma([
                    {'user_id': 10001, 'card': '甲'},
                ])
                n.fund_receive_user = lambda *args, **kwargs: calls.append((args, kwargs)) or ({'available': 7}, {'tx_id': 'tx1'})
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, '123456789')
                    actor = n._user(group, '123456789', '10001', '甲')
                    actor['power'] = 100
                    n._user(group, '123456789', '10002', '已退群乙')
                    n._save_unlocked(data)
                ret = n.try_handle('注入', {
                    'scene': 'group', 'group_id': '123456789', 'user_id': '10001', 'display_name': '甲',
                    'message_segments': [{'type': 'at', 'data': {'qq': '10002', 'name': '已退群乙'}}],
                })
                reply = (ret or {}).get('reply') or ''
                assert '现在不在本群' in reply, reply
                assert calls == []
                with n._StateLock():
                    data = n._load_unlocked()
                    actor = data['groups'][n.GLOBAL_GROUP_ID]['users']['10001']
                    target = data['groups'][n.GLOBAL_GROUP_ID]['users']['10002']
                    assert actor['fatigue']['value'] == 20
                    assert actor.get('daily_injections_done', {}) == {}
                    assert target.get('daily_injections', {}) == {}
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled
                n.get_snowluma_client = old_client
                n.fund_receive_user = old_fund_receive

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
                assert '疲劳值 0/20' in reply
                assert 'MEDIA:' not in reply
                with n._StateLock():
                    data = n._load_unlocked()
                    actor = data['groups'][n.GLOBAL_GROUP_ID]['users']['10001']
                    assert actor['fatigue']['value'] == 0
                    assert actor.get('daily_injections_done', {}) == {}
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled

    def t_inject_rank_uses_event_ledger_for_actor_and_target_top_five():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                today = n._date_key()
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    group['injections'] = [
                        {'day': today, 'actor_id': 'a1', 'actor_name': '发起1', 'target_id': 't1', 'target_name': '目标1', 'amount_ml': 10},
                        {'day': today, 'actor_id': 'a1', 'actor_name': '发起1', 'target_id': 't2', 'target_name': '目标2', 'amount_ml': 5},
                        {'day': today, 'actor_id': 'a2', 'actor_name': '发起2', 'target_id': 't1', 'target_name': '目标1', 'amount_ml': 7},
                        {'day': today, 'actor_id': 'a3', 'actor_name': '发起3', 'target_id': 't3', 'target_name': '目标3', 'amount_ml': 6},
                        {'day': today, 'actor_id': 'a4', 'actor_name': '发起4', 'target_id': 't4', 'target_name': '目标4', 'amount_ml': 4},
                        {'day': today, 'actor_id': 'a5', 'actor_name': '发起5', 'target_id': 't5', 'target_name': '目标5', 'amount_ml': 3},
                        {'day': today, 'actor_id': 'a6', 'actor_name': '发起6', 'target_id': 't6', 'target_name': '目标6', 'amount_ml': 2},
                        {'day': '2000-01-01', 'actor_id': 'old', 'actor_name': '旧发起', 'target_id': 'oldt', 'target_name': '旧目标', 'amount_ml': 999},
                    ]
                    n._save_unlocked(data)
                rank = n._inject_rank_reply('g1')
                assert rank.count('【输出榜】') == 1
                assert rank.count('【吃货榜】') == 1
                assert '1. 发起1（今日火力王）：15.00 mL' in rank
                assert '1. 目标1（今日榨汁机）：17.00 mL' in rank
                assert '【输出榜】\n1. 发起1' in rank
                assert 'mL\n\n【吃货榜】' in rank
                assert '发起6' not in rank and '目标6' not in rank
                assert '旧发起' not in rank and '旧目标' not in rank
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock

    def t_non_at_injection_reply_context_has_no_media_caption_switch():
        ctx = app_main._local_group_reply_context(
            {'handled': True, 'reply': '注入成功\nMEDIA:/tmp/avatar.jpg'},
            envelope={'message_id': 'mid-1'},
            user_id='10001',
            handler_name='niuniu_duel',
        )
        assert 'allow_group_media_caption' not in ctx
        assert ctx['non_at_handler'] == 'niuniu_duel'
        assert ctx['media_first'] is False

    def t_non_at_selector_owns_media_first_delivery_metadata():
        from plugins.non_at_business import runtime as non_at_runtime
        from qqa_core.plugin_host import PluginHost
        from qqa_plugin_sdk import PluginManifest, PluginServices

        class Plugin:
            def __init__(self, reply): self.reply = reply
            def on_message(self, _context): return {'handled': True, 'reply': self.reply, 'media_first': 'untrusted'}

        host = PluginHost([
            PluginManifest(name='farm', module='plugins.farm', config={'non_at_handler': {'handler_id': 'farm', 'order': 1, 'dispatch': 'message', 'source': 'farm_non_at', 'reason': 'farm', 'mention_sender': False, 'extract_leading_mentions': True, 'media_first': True}}),
            PluginManifest(name='other', module='plugins.other', config={'non_at_handler': {'handler_id': 'other', 'order': 2, 'dispatch': 'message', 'source': 'other_non_at', 'reason': 'other', 'mention_sender': False, 'extract_leading_mentions': False, 'media_first': False}}),
        ], services=PluginServices())
        host.get_plugin = lambda name: Plugin(name) if name in {'farm', 'other'} else None
        base_context = {'scene': 'group', 'group_id': 'g1', 'user_id': '10001'}
        farm = non_at_runtime.route('farm', base_context, selector=host.dispatch_configured_non_at_handlers)
        other = non_at_runtime.route('other', base_context, selector=host.dispatch_configured_non_at_handlers)
        assert farm and farm['media_first'] is True
        assert other and other['media_first'] is False
        farm_delivery = app_main._local_group_reply_context(farm, envelope={'message_id': 'farm-1'}, user_id='10001', handler_name=str(farm['non_at_handler']))
        other_delivery = app_main._local_group_reply_context(other, envelope={'message_id': 'other-1'}, user_id='10001', handler_name=str(other['non_at_handler']))
        assert farm_delivery['media_first'] is True
        assert other_delivery['media_first'] is False

    def t_non_at_injection_is_wotb_gated_before_local_command_route():
        from plugins.non_at_business import runtime as non_at_runtime

        old_route = non_at_runtime.route
        local_calls: list[str] = []

        try:
            non_at_runtime.route = lambda text, _context, *, selector=None: local_calls.append(text) or None

            def dispatch(name, _content, payload):
                operation = payload['_qqa_internal_operation']
                if name == 'wotb' and operation == 'wotb.priority_handle.v1':
                    return {'decision': {'result': None}}
                if name == 'team_match' and operation == 'team_match.due_task_processing.v1':
                    return {'decision': {'processed': True}}
                if name == 'niuniu' and operation == 'niuniu.injection_command_classification.v1':
                    return {'decision': {'is_injection_command': payload['_qqa_internal_payload']['text'] == '注入'}}
                if name == 'wotb' and operation == 'wotb.chat_gate_identity_check.v1':
                    return {'decision': {'gate': {'allowed': False, 'reply': 'WOTB gate denied'}}}
                raise AssertionError(f'unexpected operation: {name}:{operation}')

            context = {'scene': 'group', 'group_id': 'g1', 'user_id': '10001', 'message_segments': [], '_plugin_dispatch_named': dispatch}
            ret = non_at_runtime.orchestrate_ingress('注入', context, chat_gate_enabled=True)
            assert ret == {'kind': 'gate', 'result': {'handled': True, 'reply': 'WOTB gate denied', 'source': 'wotb_chat_gate_before_non_at_injection', 'reason': 'wotb_chat_gate_before_non_at_injection'}}
            assert local_calls == []

            ret = non_at_runtime.orchestrate_ingress('注入排行', context, chat_gate_enabled=True)
            assert ret is None
            assert local_calls == ['注入排行']
            assert n._parse('注入排行', {'message_segments': []}) == {'kind': 'inject_rank', 'mentions': []}
        finally:
            non_at_runtime.route = old_route

    def t_mentions_and_resolved_targets_prefer_sender_card_over_nickname():
        parsed = n._extract_mentions({
            'message_segments': [
                {'type': 'at', 'data': {'qq': '10002', 'name': '昵称乙', 'card': '群名片乙'}},
            ],
        })
        assert parsed == [{'user_id': '10002', 'name': '群名片乙'}]

        class FakeSnowluma:
            def get_group_member_info(self, group_id, user_id, no_cache=False):
                return {'body': {'data': {'card': '群名片乙', 'nickname': '昵称乙'}}}

        old_client = n.get_snowluma_client
        try:
            n.get_snowluma_client = lambda: FakeSnowluma()
            assert n._resolve_group_member_display_name('g1', '10002', '昵称乙') == '群名片乙'
        finally:
            n.get_snowluma_client = old_client

    test_case('injection_amount_scales_with_niuniu_length', t_injection_amount_scales_with_niuniu_length)
    test_case('inject_reply_records_total_and_avatar_media', t_inject_reply_records_total_and_avatar_media)
    test_case('targeted_injection_costs_one_merit_after_validation', t_targeted_injection_costs_one_merit_after_validation)
    test_case('targeted_injection_insufficient_merit_does_not_mutate_niuniu_state', t_targeted_injection_insufficient_merit_does_not_mutate_niuniu_state)
    test_case('random_injection_skips_users_no_longer_in_group', t_random_injection_skips_users_no_longer_in_group)
    test_case('targeted_injection_rejects_user_no_longer_in_group_before_merit_cost', t_targeted_injection_rejects_user_no_longer_in_group_before_merit_cost)
    test_case('injection_is_blocked_when_actor_fatigue_empty', t_injection_is_blocked_when_actor_fatigue_empty)
    test_case('inject_rank_uses_event_ledger_for_actor_and_target_top_five', t_inject_rank_uses_event_ledger_for_actor_and_target_top_five)
    test_case('non_at_injection_reply_context_has_no_media_caption_switch', t_non_at_injection_reply_context_has_no_media_caption_switch)
    test_case('non_at_selector_owns_media_first_delivery_metadata', t_non_at_selector_owns_media_first_delivery_metadata)
    test_case('non_at_injection_is_wotb_gated_before_local_command_route', t_non_at_injection_is_wotb_gated_before_local_command_route)
    test_case('mentions_and_resolved_targets_prefer_sender_card_over_nickname', t_mentions_and_resolved_targets_prefer_sender_card_over_nickname)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
