#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.persona_progression import plugin as persona_progression
from alyx_interaction_runtime.app import router
from plugins.persona_progression import profile_state as user_profile_service
from alyx_interaction_runtime.app.plugin_dispatch import request_plugin_decision


def _request(content: str, **extra: object) -> dict | None:
    payload = {
        'content': content,
        'actor_user_id': 'actor',
        'group_id': 'group',
        'message_segments': [],
        'target_user_id': '',
    }
    payload.update(extra)
    return request_plugin_decision('persona_progression', persona_progression.AFFINITY_COMMAND_OPERATION, payload)


def _request_non_at(content: str, **extra: object) -> dict | None:
    payload = {
        'content': content,
        'user_id': 'actor',
        'group_id': 'group',
        'sender_card': 'M团 测试者',
        'display_name': '测试者',
        'nickname': '',
        'message_segments': [],
    }
    payload.update(extra)
    return request_plugin_decision(
        'persona_progression',
        persona_progression.NON_AT_AFFINITY_SELF_SERVICE_OPERATION,
        payload,
    )


def _request_terminal(content: str, **extra: object) -> dict | None:
    payload = {
        'content': content,
        'scene': 'group',
        'user_id': 'actor',
        'group_id': 'group',
        'message_id': 'message',
        'message_segments': [],
    }
    payload.update(extra)
    return request_plugin_decision('persona_progression', persona_progression.AFFINITY_COMMAND_OPERATION, payload)


def test_real_target_operation_handles_self_and_passes_noncommands() -> None:
    originals = {
        'get_affinity_status_text': user_profile_service.get_affinity_status_text,
        'get_memory_album_text': user_profile_service.get_memory_album_text,
        'get_weekly_settlement_text': user_profile_service.get_weekly_settlement_text,
    }
    try:
        user_profile_service.get_affinity_status_text = lambda uid, *, include_score, display_name='': f'status:{uid}:{include_score}:{display_name}'
        user_profile_service.get_memory_album_text = lambda uid: f'album:{uid}'
        user_profile_service.get_weekly_settlement_text = lambda uid: f'weekly:{uid}'
        assert _request('查看我的好感度') == {'outcome': 'handled', 'reply': 'status:actor:False:'}
        assert _request('回忆') == {'outcome': 'handled', 'reply': 'album:actor'}
        assert _request('周结算') == {'outcome': 'handled', 'reply': 'weekly:actor'}
        assert _request('普通聊天') == {'outcome': 'pass'}
    finally:
        for name, value in originals.items():
            setattr(user_profile_service, name, value)


def test_real_target_operation_owns_authorization_mutation_and_failure() -> None:
    originals = {
        'is_system_master': persona_progression.is_system_master,
        'load_user_profile': user_profile_service.load_user_profile,
        'get_affinity_context': user_profile_service.get_affinity_context,
        'set_affinity_score': user_profile_service.set_affinity_score,
        'reset_affinity': user_profile_service.reset_affinity,
        'get_affinity_status_text': user_profile_service.get_affinity_status_text,
        'is_affinity_external_query_protected': user_profile_service.is_affinity_external_query_protected,
    }
    calls: list[dict] = []
    try:
        persona_progression.is_system_master = lambda uid: uid == 'master'
        denied = _request('调整 @目标 好感度 +3 原因 测试', target_user_id='target')
        assert denied == {'outcome': 'handled', 'reply': '该命令仅 system master 可用喵。'}
        user_profile_service.load_user_profile = lambda _uid: {'affinity': {'score': 52}}
        user_profile_service.get_affinity_context = lambda _profile: {'score': 52}
        user_profile_service.set_affinity_score = lambda user_id, score, **kwargs: calls.append({'user_id': user_id, 'score': score, **kwargs}) or {'updated': True, 'old_score': 52, 'new_score': score, 'level': 'friendly'}
        handled = _request('调整 @目标 好感度 +3 原因 测试', actor_user_id='master', target_user_id='target')
        assert handled == {'outcome': 'handled', 'reply': '已调整好感度：52 -> 55 (friendly)'}
        assert calls == [{'user_id': 'target', 'score': 55, 'reason': '测试', 'operator_user_id': 'master'}]
        user_profile_service.is_affinity_external_query_protected = lambda _uid: True
        assert _request('查看 @目标 好感度', actor_user_id='master', target_user_id='target') == {'outcome': 'handled', 'reply': '这个用户的好感度不支持被“他的好感度”查询喵。'}
        user_profile_service.is_affinity_external_query_protected = lambda _uid: False
        user_profile_service.reset_affinity = lambda user_id, *, reason='', operator_user_id: {'new_score': 50, 'level': 'neutral'} if (user_id, operator_user_id, reason) == ('target', 'master', '') else {}
        assert _request('重置 @目标 好感度', actor_user_id='master', target_user_id='target') == {'outcome': 'handled', 'reply': '已重置好感度到 50 (neutral)'}
        for ordinary_discussion in ('查看好感度怎么计算', '调整好感度有什么用', '重置好感度是不是会影响章节'):
            assert _request(ordinary_discussion, actor_user_id='master', target_user_id='') == {'outcome': 'pass'}
        user_profile_service.get_affinity_status_text = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('profile storage unavailable'))
        failed = _request('查看我的好感度')
        assert isinstance(failed, dict) and failed.get('outcome') == 'failed' and isinstance(failed.get('error'), str) and failed['error']
    finally:
        for name, value in originals.items():
            setattr(persona_progression if name == 'is_system_master' else user_profile_service, name, value)


def test_persona_owns_at_target_display_resolution_with_legacy_fallbacks() -> None:
    originals = {
        'is_system_master': persona_progression.is_system_master,
        'is_affinity_external_query_protected': user_profile_service.is_affinity_external_query_protected,
        'get_affinity_status_text': user_profile_service.get_affinity_status_text,
        'get_snowluma_client': persona_progression.get_snowluma_client,
    }
    lookups: list[tuple[str, str, bool]] = []

    class FakeSnowluma:
        def get_group_member_identity(self, group_id, user_id, no_cache=False):
            lookups.append((group_id, user_id, no_cache))
            if user_id == 'empty':
                return {'ok': True, 'card': '', 'nickname': 'Snow 昵称'}
            if user_id == 'missing':
                return {'ok': False}
            if user_id == 'broken':
                raise RuntimeError('unavailable')
            return {'ok': True, 'card': 'Snow 名片', 'nickname': 'Snow 昵称'}

    try:
        persona_progression.is_system_master = lambda uid: uid == 'master'
        user_profile_service.is_affinity_external_query_protected = lambda _uid: False
        user_profile_service.get_affinity_status_text = lambda uid, *, include_score, display_name='': f'status:{uid}:{include_score}:{display_name}'
        persona_progression.get_snowluma_client = lambda: FakeSnowluma()
        command = '查看 @目标 好感度'
        assert _request(command, actor_user_id='master', target_user_id='target', message_segments=[
            {'type': 'at', 'data': {'qq': 'other', 'card': '别的人'}},
            {'type': 'at', 'data': {'qq': 'target', 'card': '名片', 'name': '名称', 'display': '显示', 'nickname': '昵称'}},
        ]) == {'outcome': 'handled', 'reply': 'status:target:True:名片'}
        assert not lookups
        assert _request(command, actor_user_id='master', target_user_id='target', message_segments=[
            {'type': 'at', 'data': {'qq': 'target', 'name': 'target'}},
        ]) == {'outcome': 'handled', 'reply': 'status:target:True:target'}
        assert not lookups
        assert _request(command, actor_user_id='master', target_user_id='empty', message_segments=[
            {'type': 'at', 'data': {'qq': 'empty'}},
        ]) == {'outcome': 'handled', 'reply': 'status:empty:True:Snow 昵称'}
        assert lookups == [('group', 'empty', False)]
        assert _request(command, actor_user_id='master', target_user_id='missing', message_segments=[
            {'type': 'at', 'data': {'qq': 'missing'}},
        ]) == {'outcome': 'handled', 'reply': 'status:missing:True:missing'}
        assert _request(command, actor_user_id='master', target_user_id='broken', message_segments=[
            {'type': 'at', 'data': {'qq': 'broken'}},
        ]) == {'outcome': 'handled', 'reply': 'status:broken:True:broken'}
        assert _request('普通聊天', actor_user_id='master', target_user_id='target', message_segments=[
            {'type': 'at', 'data': {'qq': 'target'}},
        ]) == {'outcome': 'pass'}
    finally:
        for name, value in originals.items():
            setattr(persona_progression if name in {'is_system_master', 'get_snowluma_client'} else user_profile_service, name, value)


def test_terminal_ingress_owns_mention_target_derivation() -> None:
    originals = {
        'is_system_master': persona_progression.is_system_master,
        'is_affinity_external_query_protected': user_profile_service.is_affinity_external_query_protected,
        'get_affinity_status_text': user_profile_service.get_affinity_status_text,
    }
    try:
        persona_progression.is_system_master = lambda uid: uid == 'master'
        user_profile_service.is_affinity_external_query_protected = lambda _uid: False
        user_profile_service.get_affinity_status_text = lambda uid, *, include_score, display_name='': f'status:{uid}:{include_score}:{display_name}'
        assert _request_terminal('查看 @目标 好感度', user_id='master', message_segments=[
            {'type': 'at', 'data': {'qq': 'target', 'card': '目标名片'}},
        ]) == {'outcome': 'handled', 'reply': 'status:target:True:目标名片'}
    finally:
        for name, value in originals.items():
            setattr(persona_progression if name == 'is_system_master' else user_profile_service, name, value)


def test_non_at_service_returns_only_a_strict_persona_owned_receipt() -> None:
    originals = {
        'get_affinity_status_text': user_profile_service.get_affinity_status_text,
        'get_memory_album_text': user_profile_service.get_memory_album_text,
        'get_weekly_settlement_text': user_profile_service.get_weekly_settlement_text,
        'is_affinity_external_query_protected': user_profile_service.is_affinity_external_query_protected,
        'is_bot_user_id': persona_progression.is_bot_user_id,
    }
    try:
        user_profile_service.get_affinity_status_text = lambda uid, *, include_score, display_name='': f'status:{uid}:{include_score}:{display_name}'
        user_profile_service.get_memory_album_text = lambda uid: f'album:{uid}'
        user_profile_service.get_weekly_settlement_text = lambda uid: f'weekly:{uid}'
        user_profile_service.is_affinity_external_query_protected = lambda uid: uid == 'protected'
        persona_progression.is_bot_user_id = lambda _uid: False
        assert _request_non_at('我的好感度') == {
            'outcome': 'handled',
            'result': {
                'handled': True,
                'reply': 'status:actor:False:M团 测试者',
                'action': 'affinity_self_view',
                'mention_sender': False,
            },
        }
        assert _request_non_at('回忆') == {
            'outcome': 'handled',
            'result': {'handled': True, 'reply': 'album:actor', 'action': 'affinity_memory_album'},
        }
        assert _request_non_at('周结算') == {
            'outcome': 'handled',
            'result': {'handled': True, 'reply': 'weekly:actor', 'action': 'affinity_weekly_settlement'},
        }
        assert _request_non_at('他的好感度@目标', message_segments=[{
            'type': 'at', 'data': {'qq': 'target', 'name': '目标'},
        }]) == {
            'outcome': 'handled',
            'result': {
                'handled': True,
                'reply': 'status:target:False:目标',
                'action': 'affinity_other_view',
                'mention_sender': False,
            },
        }
        assert _request_non_at('他的好感度@隐私', message_segments=[{
            'type': 'at', 'data': {'qq': 'protected', 'name': '隐私'},
        }]) == {
            'outcome': 'handled',
            'result': {
                'handled': True,
                'reply': '这个用户的好感度不支持被“他的好感度”查询喵。',
                'action': 'affinity_other_view_protected',
                'mention_sender': False,
            },
        }
        assert _request_non_at('他的好感度') == {
            'outcome': 'handled',
            'result': {
                'handled': True,
                'reply': '请 @一个要查询的用户喵。',
                'action': 'affinity_other_view_missing_target',
                'mention_sender': False,
            },
        }
        assert _request_non_at('普通聊天') == {'outcome': 'pass'}
    finally:
        for name, value in originals.items():
            setattr(persona_progression if name == 'is_bot_user_id' else user_profile_service, name, value)


def test_persona_affinity_commands_use_the_profile_service_boundary() -> None:
    source = (ROOT / 'plugins/persona_progression/plugin.py').read_text(encoding='utf-8')
    imports = source[:source.index('\n\nQQMA_WARDROBE_METADATA_OPERATION')]
    for retired_import in (
        'get_affinity_status_text,',
        'get_memory_album_text,',
        'get_weekly_settlement_text,',
        'is_affinity_external_query_protected,',
        'reset_affinity,',
        'set_affinity_score,',
        'summarize_user_profile,',
    ):
        assert retired_import not in imports
    command = source[source.index('    def _handle_affinity_command'):source.index('    @staticmethod\n    def _affinity_command_display_name')]
    non_at = source[source.index('    def _handle_non_at_affinity_self_service'):source.index('    def _apply_affinity_metadata')]
    for method in (command, non_at):
        assert 'self._profile_service()' in method
    assert 'load_user_profile(' not in command
    assert 'get_affinity_context(' not in command


def test_router_does_not_own_affinity_command_or_mention_target_policy() -> None:
    source = (ROOT / 'alyx_interaction_runtime/app/router.py').read_text(encoding='utf-8')
    for retired in (
        'def _parse_affinity_command', 'get_affinity_status_text(', 'get_memory_album_text(',
        'get_weekly_settlement_text(', 'is_affinity_external_query_protected(',
        'set_affinity_score(', 'reset_affinity(', 'def _affinity_target_display_name',
    ):
        assert retired not in source
    assert 'extract_acl_target_from_segments' not in source
    assert 'persona_intent_detected' not in source
    early = source.index("phase='early'")
    assert early < source.index('qqma_turn_policy = _configured_qqma_turn_policy')


if __name__ == '__main__':
    test_real_target_operation_handles_self_and_passes_noncommands()
    test_real_target_operation_owns_authorization_mutation_and_failure()
    test_persona_owns_at_target_display_resolution_with_legacy_fallbacks()
    test_terminal_ingress_owns_mention_target_derivation()
    test_non_at_service_returns_only_a_strict_persona_owned_receipt()
    test_persona_affinity_commands_use_the_profile_service_boundary()
    test_router_does_not_own_affinity_command_or_mention_target_policy()
    print('OK: persona affinity command projection passed')
