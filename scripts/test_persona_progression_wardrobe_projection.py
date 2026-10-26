#!/usr/bin/env python3
from __future__ import annotations

import sys
import contextlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qqa_plugin_sdk import PluginContext, PluginResultType
from plugins.persona_progression import plugin as persona_progression


def _operation_context(payload: dict) -> PluginContext:
    return PluginContext.from_legacy('', {
        '_qqa_internal_operation': persona_progression.QQMA_WARDROBE_METADATA_OPERATION,
        '_qqa_internal_payload': payload,
    })


def _possible_scene_operation_context(payload: dict) -> PluginContext:
    return PluginContext.from_legacy('', {
        '_qqa_internal_operation': persona_progression.QQMA_POSSIBLE_SCENE_METADATA_OPERATION,
        '_qqa_internal_payload': payload,
    })


def _profile_context_operation_context(payload: dict) -> PluginContext:
    return PluginContext.from_legacy('', {
        '_qqa_internal_operation': persona_progression.QQMA_PROFILE_CONTEXT_OPERATION,
        '_qqa_internal_payload': payload,
    })


def _prompt_fragment_operation_context(payload: dict) -> PluginContext:
    return PluginContext.from_legacy('', {
        '_qqa_internal_operation': persona_progression.QQMA_PROMPT_FRAGMENTS_OPERATION,
        '_qqa_internal_payload': payload,
    })


def _record_seen_operation_context(payload: dict) -> PluginContext:
    return PluginContext.from_legacy('', {
        '_qqa_internal_operation': persona_progression.RECORD_USER_SEEN_OPERATION,
        '_qqa_internal_payload': payload,
    })


def test_plugin_owns_user_seen_write_and_failure_is_typed() -> None:
    plugin = persona_progression.PersonaProgressionPlugin()
    original = persona_progression.update_user_seen
    try:
        calls: list[tuple] = []

        def record(user_id, group_id, **kwargs):
            calls.append((user_id, group_id, kwargs))
            return {'private_state': 'must_not_be_returned'}

        persona_progression.update_user_seen = record
        result = plugin.on_message(_record_seen_operation_context({
            'user_id': 'u-1', 'group_id': 'g-1', 'display_name': 'Display',
            'card': 'Card', 'message_preview': 'message',
        }))
        assert result.payload['decision'] == {'outcome': 'recorded'}
        assert calls == [('u-1', 'g-1', {
            'display_name': 'Display', 'card': 'Card', 'message_preview': 'message',
        })]

        persona_progression.update_user_seen = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('profile store unavailable'))
        failed = plugin.on_message(_record_seen_operation_context({'user_id': 'u-1'})).payload['decision']
        assert failed['outcome'] == 'failed'
        assert isinstance(failed['error'], str) and failed['error']
    finally:
        persona_progression.update_user_seen = original


def test_router_user_seen_adapter_is_single_attempt_and_nonterminal() -> None:
    from qq_agent_service.app import router

    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.user_profile_service import CHAPTER_STORYLINE, get_affinity_context, load_user_profile, update_user_seen' not in source
    original = router._request_plugin_decision
    calls: list[tuple[str, str, dict]] = []
    try:
        def recorded(plugin: str, operation: str, payload: dict):
            calls.append((plugin, operation, payload))
            return {'outcome': 'recorded'}

        router._request_plugin_decision = recorded
        router._record_user_seen(
            user_id='u-1', group_id='g-1', display_name='Display', card='Card', message_preview='message',
        )
        assert calls == [('persona_progression', persona_progression.RECORD_USER_SEEN_OPERATION, {
            'user_id': 'u-1', 'group_id': 'g-1', 'display_name': 'Display',
            'card': 'Card', 'message_preview': 'message',
        })]

        for decision in (None, {'outcome': 'failed', 'error': 'write failed'}, {'outcome': 'recorded', 'extra': True}):
            calls.clear()
            router._request_plugin_decision = lambda *_args, decision=decision, **_kwargs: decision
            router._record_user_seen(
                user_id='u-1', group_id='g-1', display_name='Display', card='Card', message_preview='message',
            )
            assert calls == []

        calls.clear()
        router._request_plugin_decision = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('dispatch unavailable'))
        router._record_user_seen(
            user_id='u-1', group_id='g-1', display_name='Display', card='Card', message_preview='message',
        )
        assert calls == []
    finally:
        router._request_plugin_decision = original


def test_plugin_projects_profile_context_and_failure_is_typed() -> None:
    plugin = persona_progression.PersonaProgressionPlugin()
    original_load = persona_progression.load_user_profile
    original_summary = persona_progression.summarize_user_profile
    original_affinity = persona_progression.get_affinity_context
    try:
        calls: list[dict] = []
        persona_progression.load_user_profile = lambda user_id: {
            'user_id': user_id, 'profile_items': [{'topic': 'WOTB'}],
        }
        persona_progression.summarize_user_profile = lambda profile, **kwargs: calls.append(kwargs) or 'profile summary'
        persona_progression.get_affinity_context = lambda _profile: {'score': 71, 'level': 'trusted'}
        result = plugin.on_message(_profile_context_operation_context({
            'user_id': 'u-1', 'group_id': 'g-1', 'current_text': 'hello', 'task_type': 'chat',
        }))
        assert result.type == PluginResultType.REPLY
        assert result.payload['decision'] == {'outcome': 'available', 'result': {
            'user_id': 'u-1', 'profile_summary': 'profile summary',
            'profile_items': [{'topic': 'WOTB'}],
            'affinity': {'score': 71, 'level': 'trusted'},
            'loaded_profile_user_id': 'u-1', 'profile_match': True,
        }}
        assert calls == [{'include_private': True, 'current_text': 'hello', 'task_type': 'chat', 'group_id': 'g-1'}]

        persona_progression.load_user_profile = lambda _user_id: (_ for _ in ()).throw(RuntimeError('profile store unavailable'))
        failed = plugin.on_message(_profile_context_operation_context({'user_id': 'u-1'})).payload['decision']
        assert failed['outcome'] == 'failed'
        assert isinstance(failed['error'], str) and failed['error']
    finally:
        persona_progression.load_user_profile = original_load
        persona_progression.summarize_user_profile = original_summary
        persona_progression.get_affinity_context = original_affinity


def test_router_validates_profile_context_receipts_without_direct_fallback() -> None:
    from qq_agent_service.app import router

    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    backend_source = (ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py').read_text(encoding='utf-8')
    assert 'summarize_user_profile' not in source
    assert "'user_profile_context': user_profile_ctx" in source
    for retired_symbol in (
        '_AFFINITY_DETAIL_MARKERS', '_user_affinity_prompt_lines',
        '_user_profile_and_affinity_prompt_lines', "plan.add('relationship'", 'CHAPTER_STORYLINE',
    ):
        assert retired_symbol not in backend_source, f'framework retained persona relationship rendering: {retired_symbol}'
    original = router._request_plugin_decision
    original_collect = router.collect_qqma_prompt_fragments
    calls: list[tuple[str, str, dict]] = []
    try:
        def valid(plugin: str, operation: str, payload: dict):
            calls.append((plugin, operation, payload))
            return {'outcome': 'available', 'result': {
                'user_id': 'u-1', 'profile_summary': 'profile summary',
                'profile_items': [{'topic': 'WOTB'}], 'affinity': {'score': 71, 'level': 'trusted'},
                'loaded_profile_user_id': 'u-1', 'profile_match': True,
            }}

        router._request_plugin_decision = valid
        audits: list[dict] = []
        context, loaded_user_id, profile_match = router._persona_profile_context_for_qqma(
            user_id='u-1', group_id='g-1', current_text='hello', task_type='chat', message_id='m-1', audit_events=audits,
        )
        assert calls == [('persona_progression', persona_progression.QQMA_PROFILE_CONTEXT_OPERATION, {
            'user_id': 'u-1', 'group_id': 'g-1', 'current_text': 'hello', 'task_type': 'chat',
        })]
        assert context == {
            'enabled': True, 'user_id': 'u-1', 'profile_summary': 'profile summary',
            'profile_items': [{'topic': 'WOTB'}], 'affinity': {'score': 71, 'level': 'trusted'},
        }
        assert (loaded_user_id, profile_match, audits) == ('u-1', True, [])

        def only_profile_context(plugin: str, operation: str, payload: dict):
            if plugin == 'persona_progression' and operation == persona_progression.QQMA_PROFILE_CONTEXT_OPERATION:
                return valid(plugin, operation, payload)
            return original(plugin, operation, payload)

        router._request_plugin_decision = only_profile_context
        captured_fragment_payloads: list[dict] = []
        router.collect_qqma_prompt_fragments = lambda payload: captured_fragment_payloads.append(dict(payload)) or []
        payload, _context = router._build_qqma_prompt_payload(
            base_payload={'task_type': 'chat', 'message_id': 'm-1'}, task_type='chat',
            current_text='hello', raw_content='hello', user_id='u-1', group_id='g-1',
            display_name='User', sender_card='', nickname='User', current_speaker={}, recent=[],
            quoted_context_obj={'present': False, 'text': ''}, quoted_context='', audit_events=[],
        )
        assert payload['user_profile_context'] == context
        assert len(captured_fragment_payloads) == 1
        contributor_payload = captured_fragment_payloads[0]
        assert {key: contributor_payload[key] for key in ('user_id', 'group_id', 'current_text', 'task_type')} == {
            'user_id': 'u-1', 'group_id': 'g-1', 'current_text': 'hello', 'task_type': 'chat',
        }
        assert contributor_payload['user_profile_context'] == context, (
            'the contributor must receive the same validated profile snapshot without a second read'
        )

        for decision, event in [
            (None, 'qqma_profile_context_malformed'),
            ({'outcome': 'available', 'result': {
                'user_id': 'other-user', 'profile_summary': 'wrong user', 'profile_items': [],
                'affinity': {'score': 99, 'level': 'trusted'},
                'loaded_profile_user_id': 'other-user', 'profile_match': True,
            }}, 'qqma_profile_context_malformed'),
            ({'outcome': 'failed', 'error': 'profile store unavailable'}, 'qqma_profile_context_failed'),
        ]:
            router._request_plugin_decision = lambda *_args, decision=decision, **_kwargs: decision
            audits = []
            context, loaded_user_id, profile_match = router._persona_profile_context_for_qqma(
                user_id='u-1', group_id='g-1', current_text='hello', task_type='chat', message_id='m-2', audit_events=audits,
            )
            assert context == {
                'enabled': True, 'user_id': 'u-1', 'profile_summary': '', 'profile_items': [],
                'affinity': {'score': 50, 'level': 'neutral'},
            }
            assert (loaded_user_id, profile_match) == ('u-1', True)
            assert [row['event_type'] for row in audits] == [event]

        router._request_plugin_decision = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('dispatch unavailable'))
        audits = []
        context, loaded_user_id, profile_match = router._persona_profile_context_for_qqma(
            user_id='u-1', group_id='g-1', current_text='hello', task_type='chat', message_id='m-3', audit_events=audits,
        )
        assert context['profile_summary'] == '' and (loaded_user_id, profile_match) == ('u-1', True)
        assert audits[0]['event_type'] == 'qqma_profile_context_unavailable'
    finally:
        router._request_plugin_decision = original
        router.collect_qqma_prompt_fragments = original_collect


def test_plugin_owns_relationship_prompt_fragment_from_router_projection() -> None:
    plugin = persona_progression.PersonaProgressionPlugin()
    payload = {
        'user_id': 'u-1', 'group_id': 'g-1', 'current_text': '讲讲我们的关系和剧情', 'task_type': 'chat',
        'user_profile_context': {'enabled': True, 'user_id': 'u-1', 'affinity': {
            'level': 'neutral', 'key_memories': ['第一次一起修复故障'],
            'status': {
                'level': 'trusted', 'stage': '普通', 'score': 57, 'trust_score': 62,
                'tone_rule': '自然稳妥，低强度友好',
                'storyline': {
                    'chapter': 3, 'title': '信任建立', 'chapter_progress': 40, 'chapter_boundary_progress': 59,
                    'chapter_unlock_interaction': {
                        'target_chapter': 4, 'field': 'chapter_3_to_4_unlock',
                        'event_id': 'chapter_3_trust_bridge', 'title': '建立羁绊',
                        'requirement': '完成一次能证明用户可靠、认真倾听或兑现承诺的门槛互动。',
                    },
                },
            },
        }},
    }
    decision = plugin.on_message(_prompt_fragment_operation_context(payload)).payload['decision']
    assert decision['outcome'] == 'available'
    relationship = next(fragment for fragment in decision['fragments'] if fragment['slot'] == 'relationship')
    assert relationship == {
        'slot': 'relationship', 'priority': 65,
        'lines': [
            '【用户好感度】', '关系=trusted/普通；好感=57；信任=62；语气=自然稳妥，低强度友好',
            '剧情=C3《信任建立》@40%', '下一章=C4；解锁状态=关系数值未达/章节边界未达',
            '门槛=完成一次能证明用户可靠、认真倾听或兑现承诺的门槛互动。',
            '印象画=chapter_3_trust_bridge《建立羁绊》',
            '解锁事件=target_chapter=4,field=chapter_3_to_4_unlock,event_id=chapter_3_trust_bridge',
            '关键记忆=第一次一起修复故障',
        ],
    }
    no_affinity_decision = plugin.on_message(_prompt_fragment_operation_context({
        'user_id': 'u-1', 'task_type': 'chat', 'user_profile_context': {'affinity': {}},
    })).payload['decision']
    assert no_affinity_decision['outcome'] == 'available'
    assert all(fragment['slot'] != 'relationship' for fragment in no_affinity_decision['fragments']), (
        'an absent affinity snapshot must not emit a relationship fragment'
    )
    assert plugin.on_message(_prompt_fragment_operation_context({
        **payload, 'task_type': 'group_proactive_topic',
    })).payload['decision']['fragments'] == [], 'proactive ticks must remain contributor-free'


def test_router_real_collector_renders_persona_relationship_once() -> None:
    """Exercise router -> configured collector -> plugin -> generic prompt rendering."""
    from qq_agent_service.app import openclaw_persistent_backend, router

    original = router._request_plugin_decision
    profile_snapshot = {
        'user_id': 'u-router',
        'profile_summary': 'controlled profile snapshot',
        'profile_items': [{'topic': 'WOTB'}],
        'affinity': {
            'level': 'trusted', 'score': 71,
            'key_memories': ['一次可靠的承诺'],
            'status': {
                'level': 'trusted', 'stage': '普通', 'score': 71, 'trust_score': 62,
                'tone_rule': '自然稳妥，低强度友好',
                'storyline': {
                    'chapter': 3, 'title': '信任建立', 'chapter_progress': 40,
                    'chapter_boundary_progress': 59,
                    'chapter_unlock_interaction': {
                        'target_chapter': 4, 'field': 'chapter_3_to_4_unlock',
                        'event_id': 'chapter_3_trust_bridge', 'title': '建立羁绊',
                        'requirement': '完成一次能证明用户可靠、认真倾听或兑现承诺的门槛互动。',
                    },
                },
            },
        },
        'loaded_profile_user_id': 'u-router',
        'profile_match': True,
    }

    def profile_context_only(plugin: str, operation: str, payload: dict):
        if plugin == 'persona_progression' and operation == persona_progression.QQMA_PROFILE_CONTEXT_OPERATION:
            return {'outcome': 'available', 'result': profile_snapshot}
        return original(plugin, operation, payload)

    try:
        router._request_plugin_decision = profile_context_only
        payload, _context = router._build_qqma_prompt_payload(
            base_payload={'task_type': 'chat', 'message_id': 'm-router'}, task_type='chat',
            current_text='讲讲我们的关系和剧情', raw_content='讲讲我们的关系和剧情',
            user_id='u-router', group_id='g-router', display_name='User', sender_card='', nickname='User',
            current_speaker={'user_id': 'u-router', 'group_id': 'g-router', 'roles': ['normal']},
            recent=[], quoted_context_obj={'present': False, 'text': ''},
            quoted_context='', audit_events=[],
        )
        relationship = [
            fragment for fragment in payload['plugin_prompt_fragments']
            if fragment.get('owner') == 'persona_progression' and fragment.get('slot') == 'relationship'
        ]
        assert len(relationship) == 1, 'the configured collector must yield one persona-owned relationship block'
        assert relationship[0]['priority'] == 65
        rendered = openclaw_persistent_backend._message_text_for_payload(payload)
        assert rendered.count('【用户好感度】') == 1, 'generic backend must render the relationship block once'
        assert '关系=trusted/普通；好感=71；信任=62；语气=自然稳妥，低强度友好' in rendered
        assert '剧情=C3《信任建立》@40%' in rendered

        proactive_payload, _context = router._build_qqma_prompt_payload(
            base_payload={'task_type': 'group_proactive_topic', 'message_id': 'm-proactive'},
            task_type='group_proactive_topic', current_text='旁听话题', raw_content='旁听话题',
            user_id='u-router', group_id='g-router', display_name='User', sender_card='', nickname='User',
            current_speaker={'user_id': 'u-router', 'group_id': 'g-router', 'roles': ['normal']},
            recent=[], quoted_context_obj={'present': False, 'text': ''},
            quoted_context='', audit_events=[],
        )
        proactive_fragments = proactive_payload['plugin_prompt_fragments']
        assert not any(fragment.get('owner') == 'persona_progression' for fragment in proactive_fragments), (
            'proactive ticks must not receive user-specific persona prompt fragments'
        )
        moderation = [
            fragment for fragment in proactive_fragments
            if fragment.get('owner') == 'moderation' and fragment.get('slot') == 'group_moderation'
        ]
        assert len(moderation) == 1 and moderation[0]['priority'] == 20, (
            'the configured moderation contributor must remain available to group proactive ticks'
        )
        proactive_rendered = openclaw_persistent_backend._message_text_for_payload(proactive_payload)
        assert '【用户好感度】' not in proactive_rendered
        assert proactive_rendered.count('【QQMA群管上下文】') == 1
    finally:
        router._request_plugin_decision = original


def test_plugin_preserves_wardrobe_helper_receipt() -> None:
    plugin = persona_progression.PersonaProgressionPlugin()
    original = persona_progression.apply_wardrobe_update
    calls: list[dict] = []
    expected = {'updated': True, 'reason': '', 'action': 'add', 'outfit_id': 'outfit_001'}
    try:
        def fake_apply(**kwargs):
            calls.append(kwargs)
            return dict(expected)

        persona_progression.apply_wardrobe_update = fake_apply
        result = plugin.on_message(_operation_context({
            'update': {'action': 'add', 'name': 'test', 'prompt': 'safe'},
            'approved_by_user_id': '534612161',
            'approval_source_message_id': 'm-1',
            'group_id': 'g-1', 'user_id': 'u-1', 'message_id': 'm-1',
        }))
        assert result.type == PluginResultType.REPLY
        assert result.payload['decision'] == {'outcome': 'applied', 'result': expected}
        assert calls == [{
            'update': {'action': 'add', 'name': 'test', 'prompt': 'safe'},
            'approved_by_user_id': '534612161',
            'approval_source_message_id': 'm-1',
        }]

        no_op = {'updated': False, 'reason': 'duplicate_prompt', 'outfit_id': 'outfit_001'}
        persona_progression.apply_wardrobe_update = lambda **_kwargs: dict(no_op)
        result = plugin.on_message(_operation_context({
            'update': {'action': 'add'}, 'approved_by_user_id': '534612161', 'approval_source_message_id': 'm-2',
        }))
        assert result.payload['decision'] == {'outcome': 'applied', 'result': no_op}
    finally:
        persona_progression.apply_wardrobe_update = original


def test_plugin_failure_is_typed_and_nonempty() -> None:
    plugin = persona_progression.PersonaProgressionPlugin()
    original = persona_progression.apply_wardrobe_update
    try:
        persona_progression.apply_wardrobe_update = lambda **_kwargs: (_ for _ in ()).throw(RuntimeError('storage unavailable'))
        result = plugin.on_message(_operation_context({'update': {}, 'approved_by_user_id': '534612161', 'approval_source_message_id': 'm-3'}))
        decision = result.payload['decision']
        assert result.type == PluginResultType.REPLY
        assert decision['outcome'] == 'failed'
        assert isinstance(decision['error'], str) and decision['error']
    finally:
        persona_progression.apply_wardrobe_update = original


def test_plugin_preserves_possible_scene_helper_receipt_and_failure() -> None:
    from qq_agent_service.app.qqma_memory_v2 import build_l1_packet

    plugin = persona_progression.PersonaProgressionPlugin()
    original = build_l1_packet.update_possible_scene
    calls: list[dict] = []
    expected = {'updated': False, 'reason': 'low_confidence', 'number': 2}
    try:
        def fake_apply(**kwargs):
            calls.append(kwargs)
            return dict(expected)

        build_l1_packet.update_possible_scene = fake_apply
        result = plugin.on_message(_possible_scene_operation_context({
            'user_id': 'u-1', 'group_id': 'g-1', 'scene': {'name': 'library'}, 'source_message_id': 'm-6',
        }))
        assert result.payload['decision'] == {'outcome': 'applied', 'result': expected}
        assert calls == [{
            'user_id': 'u-1', 'group_id': 'g-1', 'scene': {'name': 'library'}, 'source_message_id': 'm-6',
        }]

        build_l1_packet.update_possible_scene = lambda **_kwargs: (_ for _ in ()).throw(RuntimeError('sqlite unavailable'))
        result = plugin.on_message(_possible_scene_operation_context({
            'user_id': 'u-1', 'group_id': 'g-1', 'scene': {}, 'source_message_id': 'm-7',
        }))
        decision = result.payload['decision']
        assert decision['outcome'] == 'failed'
        assert isinstance(decision['error'], str) and decision['error']
    finally:
        build_l1_packet.update_possible_scene = original


def test_router_receipts_do_not_fallback_to_direct_wardrobe_mutation() -> None:
    from qq_agent_service.app import router

    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert 'alyx_wardrobe import apply_wardrobe_update' not in source
    assert 'apply_wardrobe_update(' not in source
    assert 'build_l1_packet import update_possible_scene' not in source
    assert 'update_possible_scene(' not in source

    original = router._request_plugin_decision
    update = {'action': 'add', 'name': 'test', 'prompt': 'safe'}
    try:
        cases = [
            (None, 'persona_progression_unavailable', 'qqma_wardrobe_projection_unavailable'),
            ({'outcome': 'wrong', 'result': {}}, 'persona_progression_malformed_receipt', 'qqma_wardrobe_projection_malformed'),
            ({'outcome': 'failed', 'error': 'write failed'}, 'wardrobe_metadata_failed', 'qqma_wardrobe_apply_failed'),
        ]
        for decision, expected_reason, expected_event in cases:
            router._request_plugin_decision = lambda *_args, decision=decision, **_kwargs: decision
            audits: list[dict] = []
            result = router._project_qqma_wardrobe_metadata(
                update=update, approved_by_user_id='534612161', approval_source_message_id='m-4',
                group_id='g-1', user_id='u-1', message_id='m-4', audit_events=audits,
            )
            assert result == {'updated': False, 'reason': expected_reason}
            assert [event['event_type'] for event in audits] == [expected_event]

        success = {'updated': True, 'action': 'add', 'outfit_id': 'outfit_001'}
        router._request_plugin_decision = lambda *_args, **_kwargs: {'outcome': 'applied', 'result': success}
        audits = []
        assert router._project_qqma_wardrobe_metadata(
            update=update, approved_by_user_id='534612161', approval_source_message_id='m-5',
            group_id='g-1', user_id='u-1', message_id='m-5', audit_events=audits,
        ) == success
        assert audits == []
    finally:
        router._request_plugin_decision = original


def test_router_possible_scene_receipts_do_not_fallback_or_block() -> None:
    from qq_agent_service.app import router

    original = router._request_plugin_decision
    try:
        cases = [
            (None, 'persona_progression_unavailable', 'qqma_possible_scene_projection_unavailable'),
            ({'outcome': 'wrong', 'result': {}}, 'persona_progression_malformed_receipt', 'qqma_possible_scene_projection_malformed'),
            ({'outcome': 'failed', 'error': 'write failed'}, 'possible_scene_metadata_failed', 'qqma_possible_scene_apply_failed'),
        ]
        for decision, expected_reason, expected_event in cases:
            router._request_plugin_decision = lambda *_args, decision=decision, **_kwargs: decision
            audits: list[dict] = []
            result = router._project_qqma_possible_scene_metadata(
                user_id='u-1', group_id='g-1', scene={'name': 'library'}, source_message_id='m-8', audit_events=audits,
            )
            assert result == {'updated': False, 'reason': expected_reason}
            assert [event['event_type'] for event in audits] == [expected_event]

        success = {'updated': True, 'reason': '', 'number': 3}
        router._request_plugin_decision = lambda *_args, **_kwargs: {'outcome': 'applied', 'result': success}
        audits = []
        assert router._project_qqma_possible_scene_metadata(
            user_id='u-1', group_id='g-1', scene={'name': 'library'}, source_message_id='m-9', audit_events=audits,
        ) == success
        assert audits == []
    finally:
        router._request_plugin_decision = original


def test_scene_projection_failure_preserves_generated_qqma_reply() -> None:
    from qq_agent_service.app import router

    class Patch:
        def __init__(self, name: str, value) -> None:
            self.name, self.value, self.old = name, value, getattr(router, name)

        def __enter__(self):
            setattr(router, self.name, self.value)

        def __exit__(self, *_):
            setattr(router, self.name, self.old)

    patches = [
        Patch('has_access', lambda _user_id: False),
        Patch('is_feature_enabled', lambda _group_id, _feature: False),
        Patch('check_rate_limit', lambda *_args, **_kwargs: True),
        Patch('get_recent', lambda *_args, **_kwargs: []),
        Patch('_record_user_seen', lambda *_args, **_kwargs: None),
        Patch('should_async', lambda *_args, **_kwargs: (False, 'chat', 'group:g1', False)),
        Patch('try_acquire', lambda *_args, **_kwargs: True),
        Patch('release', lambda *_args, **_kwargs: None),
        Patch('build_manager_payload', lambda **kwargs: {'task_type': 'chat', 'content': kwargs.get('content', '')}),
    ]
    original_decision = router._request_plugin_decision

    def failed_scene_projection(plugin: str, operation: str, payload: dict):
        if plugin == 'persona_progression' and operation == persona_progression.QQMA_POSSIBLE_SCENE_METADATA_OPERATION:
            return {'outcome': 'failed', 'error': 'sqlite unavailable'}
        return original_decision(plugin, operation, payload)

    patches.extend([
        Patch('generate_model_reply', lambda *_args, **_kwargs: {
            'reply': 'QQMA回答',
            'metadata': {'scene': {'number': 1, 'text': '图书馆', 'confidence': 1.0}},
        }),
        Patch('_request_plugin_decision', failed_scene_projection),
    ])
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group', 'u1', 'g1', '你好', message_id='scene-projection-failure', raw_text='你好',
            message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}],
        )
    assert reply == 'QQMA回答'
    assert any(event['event_type'] == 'qqma_possible_scene_apply_failed' for event in events)
    applied = next(event for event in events if event['event_type'] == 'qqma_possible_scene_applied')
    assert applied['payload']['updated'] is False
    assert applied['payload']['reason'] == 'possible_scene_metadata_failed'


if __name__ == '__main__':
    test_plugin_owns_user_seen_write_and_failure_is_typed()
    test_router_user_seen_adapter_is_single_attempt_and_nonterminal()
    test_plugin_projects_profile_context_and_failure_is_typed()
    test_router_validates_profile_context_receipts_without_direct_fallback()
    test_plugin_owns_relationship_prompt_fragment_from_router_projection()
    test_router_real_collector_renders_persona_relationship_once()
    test_plugin_preserves_wardrobe_helper_receipt()
    test_plugin_failure_is_typed_and_nonempty()
    test_plugin_preserves_possible_scene_helper_receipt_and_failure()
    test_router_receipts_do_not_fallback_to_direct_wardrobe_mutation()
    test_router_possible_scene_receipts_do_not_fallback_or_block()
    test_scene_projection_failure_preserves_generated_qqma_reply()
    print('OK: persona_progression wardrobe projection passed')
