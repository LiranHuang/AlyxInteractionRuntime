#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.persona_progression import plugin as persona_progression
from qq_agent_service.app import router
from qq_agent_service.app.plugin_dispatch import request_plugin_decision


def _request(content: str, **extra: object) -> dict | None:
    payload = {
        'content': content,
        'actor_user_id': 'actor',
        'group_id': 'group',
        'message_segments': [],
        'target_user_id': '',
        'target_display_name': '',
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


def test_real_target_operation_handles_self_and_passes_noncommands() -> None:
    originals = {
        'get_affinity_status_text': persona_progression.get_affinity_status_text,
        'get_memory_album_text': persona_progression.get_memory_album_text,
        'get_weekly_settlement_text': persona_progression.get_weekly_settlement_text,
    }
    try:
        persona_progression.get_affinity_status_text = lambda uid, *, include_score, display_name='': f'status:{uid}:{include_score}:{display_name}'
        persona_progression.get_memory_album_text = lambda uid: f'album:{uid}'
        persona_progression.get_weekly_settlement_text = lambda uid: f'weekly:{uid}'
        assert _request('查看我的好感度') == {'outcome': 'handled', 'reply': 'status:actor:False:'}
        assert _request('回忆') == {'outcome': 'handled', 'reply': 'album:actor'}
        assert _request('周结算') == {'outcome': 'handled', 'reply': 'weekly:actor'}
        assert _request('普通聊天') == {'outcome': 'pass'}
    finally:
        for name, value in originals.items():
            setattr(persona_progression, name, value)


def test_real_target_operation_owns_authorization_mutation_and_failure() -> None:
    originals = {
        'is_system_master': persona_progression.is_system_master,
        'load_user_profile': persona_progression.load_user_profile,
        'get_affinity_context': persona_progression.get_affinity_context,
        'set_affinity_score': persona_progression.set_affinity_score,
        'reset_affinity': persona_progression.reset_affinity,
        'get_affinity_status_text': persona_progression.get_affinity_status_text,
        'is_affinity_external_query_protected': persona_progression.is_affinity_external_query_protected,
    }
    calls: list[dict] = []
    try:
        persona_progression.is_system_master = lambda uid: uid == 'master'
        denied = _request('调整 @目标 好感度 +3 原因 测试', target_user_id='target')
        assert denied == {'outcome': 'handled', 'reply': '该命令仅 system master 可用喵。'}
        persona_progression.load_user_profile = lambda _uid: {'affinity': {'score': 52}}
        persona_progression.get_affinity_context = lambda _profile: {'score': 52}
        persona_progression.set_affinity_score = lambda user_id, score, **kwargs: calls.append({'user_id': user_id, 'score': score, **kwargs}) or {'updated': True, 'old_score': 52, 'new_score': score, 'level': 'friendly'}
        handled = _request('调整 @目标 好感度 +3 原因 测试', actor_user_id='master', target_user_id='target')
        assert handled == {'outcome': 'handled', 'reply': '已调整好感度：52 -> 55 (friendly)'}
        assert calls == [{'user_id': 'target', 'score': 55, 'reason': '测试', 'operator_user_id': 'master'}]
        persona_progression.is_affinity_external_query_protected = lambda _uid: True
        assert _request('查看 @目标 好感度', actor_user_id='master', target_user_id='target') == {'outcome': 'handled', 'reply': '这个用户的好感度不支持被“他的好感度”查询喵。'}
        persona_progression.is_affinity_external_query_protected = lambda _uid: False
        persona_progression.reset_affinity = lambda user_id, *, operator_user_id: {'new_score': 50, 'level': 'neutral'} if (user_id, operator_user_id) == ('target', 'master') else {}
        assert _request('重置 @目标 好感度', actor_user_id='master', target_user_id='target') == {'outcome': 'handled', 'reply': '已重置好感度到 50 (neutral)'}
        for ordinary_discussion in ('查看好感度怎么计算', '调整好感度有什么用', '重置好感度是不是会影响章节'):
            assert _request(ordinary_discussion, actor_user_id='master', target_user_id='') == {'outcome': 'pass'}
        persona_progression.get_affinity_status_text = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('profile storage unavailable'))
        failed = _request('查看我的好感度')
        assert isinstance(failed, dict) and failed.get('outcome') == 'failed' and isinstance(failed.get('error'), str) and failed['error']
    finally:
        for name, value in originals.items():
            setattr(persona_progression, name, value)


def test_non_at_service_returns_only_a_strict_persona_owned_receipt() -> None:
    originals = {
        'get_affinity_status_text': persona_progression.get_affinity_status_text,
        'get_memory_album_text': persona_progression.get_memory_album_text,
        'get_weekly_settlement_text': persona_progression.get_weekly_settlement_text,
        'is_affinity_external_query_protected': persona_progression.is_affinity_external_query_protected,
        'is_bot_user_id': persona_progression.is_bot_user_id,
    }
    try:
        persona_progression.get_affinity_status_text = lambda uid, *, include_score, display_name='': f'status:{uid}:{include_score}:{display_name}'
        persona_progression.get_memory_album_text = lambda uid: f'album:{uid}'
        persona_progression.get_weekly_settlement_text = lambda uid: f'weekly:{uid}'
        persona_progression.is_affinity_external_query_protected = lambda uid: uid == 'protected'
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
            setattr(persona_progression, name, value)


def test_router_only_normalizes_transport_context_and_decodes_strict_receipts() -> None:
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    for retired in (
        'def _parse_affinity_command', 'get_affinity_status_text(', 'get_memory_album_text(',
        'get_weekly_settlement_text(', 'is_affinity_external_query_protected(',
        'set_affinity_score(', 'reset_affinity(',
    ):
        assert retired not in source
    original = router._request_plugin_decision
    try:
        router._request_plugin_decision = lambda *_args, **_kwargs: {'outcome': 'handled', 'reply': '插件回包'}
        assert router._route_affinity_command(content='我的好感度', user_id='u', group_id='g', message_segments=[], audit_events=[]) == '插件回包'
        router._request_plugin_decision = lambda *_args, **_kwargs: {'outcome': 'pass'}
        assert router._route_affinity_command(content='普通聊天', user_id='u', group_id='g', message_segments=[], audit_events=[]) is None
        router._request_plugin_decision = lambda *_args, **_kwargs: None
        assert router._route_affinity_command(content='普通聊天', user_id='u', group_id='g', message_segments=[], audit_events=[]) is None
        events: list[dict] = []
        router._request_plugin_decision = lambda *_args, **_kwargs: {'outcome': 'handled', 'reply': ''}
        assert router._route_affinity_command(content='我的好感度', user_id='u', group_id='g', message_segments=[], audit_events=events) == '好感度系统暂不可用喵。'
        assert events and events[-1]['event_type'] == 'affinity_command_plugin_malformed'
    finally:
        router._request_plugin_decision = original


if __name__ == '__main__':
    test_real_target_operation_handles_self_and_passes_noncommands()
    test_real_target_operation_owns_authorization_mutation_and_failure()
    test_non_at_service_returns_only_a_strict_persona_owned_receipt()
    test_router_only_normalizes_transport_context_and_decodes_strict_receipts()
    print('OK: persona affinity command projection passed')
