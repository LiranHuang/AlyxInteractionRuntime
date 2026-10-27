#!/usr/bin/env python3
from __future__ import annotations

import sys
import contextlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qqa_plugin_sdk import PluginContext, PluginResultType, PluginServices
from plugins.persona_progression import plugin as persona_progression


class _Profile:
    def __init__(self, *, seen=None, identity=None):
        self.seen = seen
        self.identity = identity

    def update_user_seen(self, **kwargs):
        if self.seen is None:
            raise RuntimeError('seen writer is not configured')
        return self.seen(**kwargs)

    def build_qqma_identity_augmentation(self, **kwargs):
        if self.identity is None:
            raise RuntimeError('identity projection is not configured')
        return self.identity(**kwargs)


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
        '_qqa_internal_operation': persona_progression.QQMA_IDENTITY_AUGMENTATION_OPERATION,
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
    calls: list[dict] = []
    plugin = persona_progression.PersonaProgressionPlugin(services=PluginServices(
        profile=_Profile(seen=lambda **kwargs: calls.append(kwargs) or {'private_state': 'must_not_be_returned'}),
    ))
    result = plugin.on_message(_record_seen_operation_context({
        'user_id': 'u-1', 'group_id': 'g-1', 'display_name': 'Display',
        'card': 'Card', 'message_preview': 'message',
    }))
    assert result.payload['decision'] == {'outcome': 'recorded'}
    assert calls == [{
        'user_id': 'u-1', 'group_id': 'g-1', 'display_name': 'Display',
        'card': 'Card', 'message_preview': 'message',
    }]

    failed_plugin = persona_progression.PersonaProgressionPlugin(services=PluginServices(
        profile=_Profile(seen=lambda **_kwargs: (_ for _ in ()).throw(RuntimeError('profile store unavailable'))),
    ))
    failed = failed_plugin.on_message(_record_seen_operation_context({'user_id': 'u-1'})).payload['decision']
    assert failed['outcome'] == 'failed'
    assert isinstance(failed['error'], str) and failed['error']

    source = (ROOT / 'plugins/persona_progression/plugin.py').read_text(encoding='utf-8')
    assert '    update_user_seen,\n' not in source
    assert '\n            update_user_seen(' not in source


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


def test_profile_service_adapter_forwards_user_seen_without_rewriting_state() -> None:
    from qqa_plugin_sdk.profile import ProfileService
    from qq_agent_service.app import user_profile_service
    from qq_agent_service.app.plugin_service_adapters import ProfileServiceAdapter

    calls: list[tuple] = []
    original = user_profile_service.update_user_seen
    adapter = ProfileServiceAdapter()
    try:
        user_profile_service.update_user_seen = lambda user_id, group_id, **kwargs: calls.append((user_id, group_id, kwargs)) or {'updated': True}
        result = adapter.update_user_seen(
            user_id='u-1', group_id='g-1', display_name='Display', card='Card', message_preview='message',
        )
    finally:
        user_profile_service.update_user_seen = original
    assert isinstance(adapter, ProfileService)
    assert result == {'updated': True}
    assert calls == [('u-1', 'g-1', {
        'display_name': 'Display', 'card': 'Card', 'message_preview': 'message',
    })]


def test_plugin_projects_identity_augmentation_and_failure_is_typed() -> None:
    calls: list[dict] = []
    identity = {
        'user_id': 'u-1',
        'augmentation': {
            'enabled': True, 'user_id': 'u-1', 'profile_summary': 'profile summary',
            'profile_items': [{'topic': 'WOTB'}], 'affinity': {'score': 71, 'level': 'trusted'},
        },
    }
    plugin = persona_progression.PersonaProgressionPlugin(services=PluginServices(
        profile=_Profile(identity=lambda **kwargs: calls.append(kwargs) or identity),
    ))
    result = plugin.on_message(_profile_context_operation_context({
        'user_id': 'u-1', 'group_id': 'g-1', 'current_text': 'hello', 'task_type': 'chat',
    }))
    assert result.type == PluginResultType.REPLY
    assert result.payload['decision'] == {'outcome': 'available', 'identity': identity}
    assert calls == [{'user_id': 'u-1', 'group_id': 'g-1', 'current_text': 'hello', 'task_type': 'chat'}]

    failed_plugin = persona_progression.PersonaProgressionPlugin(services=PluginServices(
        profile=_Profile(identity=lambda **_kwargs: (_ for _ in ()).throw(RuntimeError('profile store unavailable'))),
    ))
    failed = failed_plugin.on_message(_profile_context_operation_context({'user_id': 'u-1'})).payload['decision']
    assert failed['outcome'] == 'failed'
    assert isinstance(failed['error'], str) and failed['error']


def test_router_uses_generic_identity_augmentation_without_persona_reader() -> None:
    from qq_agent_service.app import router

    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    backend_source = (ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py').read_text(encoding='utf-8')
    assert 'collect_qqma_identity_augmentation(' in source
    assert '_persona_profile_context_for_qqma' not in source
    assert 'persona_progression.qqma_profile_context.v1' not in source
    assert "'profile_summary':" not in source
    assert 'def _identity_augmentation_profile_context(' in backend_source
    for retired_symbol in (
        '_AFFINITY_DETAIL_MARKERS', '_user_affinity_prompt_lines',
        '_user_profile_and_affinity_prompt_lines', "plan.add('relationship'", 'CHAPTER_STORYLINE',
    ):
        assert retired_symbol not in backend_source, f'framework retained persona relationship rendering: {retired_symbol}'


def test_plugin_owns_relationship_prompt_fragment_from_router_projection() -> None:
    plugin = persona_progression.PersonaProgressionPlugin()
    payload = {
        'user_id': 'u-1', 'group_id': 'g-1', 'current_text': '讲讲我们的关系和剧情', 'task_type': 'chat',
        'identity_augmentation': {'user_id': 'u-1', 'augmentation': {
            'enabled': True, 'user_id': 'u-1', 'affinity': {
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
        'user_id': 'u-1', 'task_type': 'chat',
        'identity_augmentation': {'user_id': 'u-1', 'augmentation': {'affinity': {}}},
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
    from qq_agent_service.app import openclaw_persistent_backend, router, user_profile_service

    original_load = user_profile_service.load_user_profile
    original_summary = user_profile_service.summarize_user_profile
    original_affinity = user_profile_service.get_affinity_context
    loads: list[str] = []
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

    try:
        user_profile_service.load_user_profile = lambda user_id: loads.append(user_id) or {
            'user_id': user_id, 'profile_items': list(profile_snapshot['profile_items']),
        }
        user_profile_service.summarize_user_profile = lambda _profile, **_kwargs: profile_snapshot['profile_summary']
        user_profile_service.get_affinity_context = lambda _profile: dict(profile_snapshot['affinity'])
        payload, _context = router._build_qqma_prompt_payload(
            base_payload={'task_type': 'chat', 'message_id': 'm-router'}, task_type='chat',
            current_text='讲讲我们的关系和剧情', raw_content='讲讲我们的关系和剧情',
            user_id='u-router', group_id='g-router', display_name='User', sender_card='', nickname='User',
            current_speaker={'user_id': 'u-router', 'group_id': 'g-router', 'roles': ['normal']},
            recent=[], quoted_context_obj={'present': False, 'text': ''},
            quoted_context='', audit_events=[],
        )
        assert loads == ['u-router'], 'the identity provider must read Persona state once per turn'
        assert payload['identity_augmentation']['user_id'] == 'u-router'
        assert 'user_profile_context' not in payload
        worker_request = openclaw_persistent_backend._build_worker_request(
            payload, 45, 'agent:qqmanageragent:persona-cutover', False, 'test', {'timeout_seconds': 45},
        )
        assert worker_request['user_profile_context']['user_id'] == 'u-router'
        assert worker_request['user_profile_context']['profile_summary'] == 'controlled profile snapshot'
        mismatched_projection = dict(payload)
        mismatched_projection['identity_augmentation'] = {
            'user_id': 'u-router', 'augmentation': {'user_id': 'other-user', 'profile_summary': 'must remain bound'},
        }
        safe_worker_request = openclaw_persistent_backend._build_worker_request(
            mismatched_projection, 45, 'agent:qqmanageragent:persona-cutover', False, 'test', {'timeout_seconds': 45},
        )
        assert safe_worker_request['user_profile_context']['user_id'] == 'u-router'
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
        assert loads == ['u-router'], 'proactive ticks must not read Persona user state'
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
        user_profile_service.load_user_profile = original_load
        user_profile_service.summarize_user_profile = original_summary
        user_profile_service.get_affinity_context = original_affinity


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
    expected = {'updated': False, 'reason': 'low_confidence', 'number': 2}
    calls: list[dict] = []

    class _Memory:
        def update_possible_scene(self, **kwargs):
            calls.append(kwargs)
            return dict(expected)

    plugin = persona_progression.PersonaProgressionPlugin(services=PluginServices(memory=_Memory()))
    result = plugin.on_message(_possible_scene_operation_context({
        'user_id': 'u-1', 'group_id': 'g-1', 'scene': {'name': 'library'}, 'source_message_id': 'm-6',
    }))
    assert result.payload['decision'] == {'outcome': 'applied', 'result': expected}
    assert calls == [{
        'user_id': 'u-1', 'group_id': 'g-1', 'scene': {'name': 'library'}, 'source_message_id': 'm-6',
    }]

    class _FailingMemory:
        def update_possible_scene(self, **_kwargs):
            raise RuntimeError('sqlite unavailable')

    failed_plugin = persona_progression.PersonaProgressionPlugin(services=PluginServices(memory=_FailingMemory()))
    result = failed_plugin.on_message(_possible_scene_operation_context({
        'user_id': 'u-1', 'group_id': 'g-1', 'scene': {}, 'source_message_id': 'm-7',
    }))
    decision = result.payload['decision']
    assert decision['outcome'] == 'failed'
    assert isinstance(decision['error'], str) and decision['error']

    source = (ROOT / 'plugins/persona_progression/plugin.py').read_text(encoding='utf-8')
    assert 'build_l1_packet import update_possible_scene' not in source
    assert '\n            result = update_possible_scene(' not in source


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
    test_profile_service_adapter_forwards_user_seen_without_rewriting_state()
    test_plugin_projects_identity_augmentation_and_failure_is_typed()
    test_router_uses_generic_identity_augmentation_without_persona_reader()
    test_plugin_owns_relationship_prompt_fragment_from_router_projection()
    test_router_real_collector_renders_persona_relationship_once()
    test_plugin_preserves_wardrobe_helper_receipt()
    test_plugin_failure_is_typed_and_nonempty()
    test_plugin_preserves_possible_scene_helper_receipt_and_failure()
    test_router_receipts_do_not_fallback_to_direct_wardrobe_mutation()
    test_router_possible_scene_receipts_do_not_fallback_or_block()
    test_scene_projection_failure_preserves_generated_qqma_reply()
    print('OK: persona_progression wardrobe projection passed')
