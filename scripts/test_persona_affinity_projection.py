#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qqa_plugin_sdk import PluginContext, PluginResultType, PluginServices
from plugins.persona_progression import plugin as persona_progression


def _context(payload: dict) -> PluginContext:
    return PluginContext.from_legacy('', {
        '_qqa_internal_operation': persona_progression.QQMA_AFFINITY_METADATA_OPERATION,
        '_qqa_internal_payload': payload,
    })


def _payload(*, source_kind: str, message_id: str, affinity: dict | None = None) -> dict:
    return {
        'user_id': 'u-1',
        'group_id': 'g-1',
        'source': {'kind': source_kind, 'message_id': message_id},
        'affinity': affinity if affinity is not None else {
            'delta': 2, 'delta_trust': 1, 'event_type': 'casual', 'scene_id': 'library',
            'chapter_progress_delta': 3, 'confidence': 0.9, 'reason_tag': 'helpful',
        },
        'item_changes': [],
        'reason': 'reply completed',
    }


class _Profile:
    def __init__(self, apply, identity=None):
        self.apply = apply
        self.identity = identity

    def apply_affinity_delta(self, **kwargs):
        return self.apply(**kwargs)

    def build_qqma_identity_augmentation(self, **kwargs):
        if self.identity is None:
            raise RuntimeError('identity projection is not configured')
        return self.identity(**kwargs)


def _plugin(apply) -> persona_progression.PersonaProgressionPlugin:
    return persona_progression.PersonaProgressionPlugin(services=PluginServices(profile=_Profile(apply)))


def _identity_plugin(project) -> persona_progression.PersonaProgressionPlugin:
    return persona_progression.PersonaProgressionPlugin(services=PluginServices(profile=_Profile(lambda **_kwargs: {}, identity=project)))


def _identity_context(*, user_id: str = 'u-identity', group_id: str = 'g-identity', current_text: str = '继续聊天', task_type: str = 'chat') -> PluginContext:
    return PluginContext.from_legacy('', {
        '_qqa_internal_operation': persona_progression.QQMA_IDENTITY_AUGMENTATION_OPERATION,
        '_qqa_internal_payload': {
            'user_id': user_id,
            'group_id': group_id,
            'current_text': current_text,
            'task_type': task_type,
        },
    })


def test_qqma_identity_augmentation_uses_bound_profile_projection() -> None:
    calls: list[dict] = []
    expected = {
        'user_id': 'u-identity',
        'augmentation': {
            'enabled': True,
            'user_id': 'u-identity',
            'profile_summary': '私有摘要',
            'profile_items': [{'key': 'favorite'}],
            'affinity': {'score': 66},
        },
    }
    plugin = _identity_plugin(lambda **kwargs: calls.append(kwargs) or expected)
    decision = plugin.on_message(_identity_context()).payload['decision']
    assert decision == {'outcome': 'available', 'identity': expected}
    assert calls == [{
        'user_id': 'u-identity', 'group_id': 'g-identity', 'current_text': '继续聊天', 'task_type': 'chat',
    }]

    for task in ('group_proactive_topic', 'observed_group_chat'):
        assert plugin.on_message(_identity_context(task_type=task)).payload['decision'] == {'outcome': 'not_applicable'}
    assert len(calls) == 1, 'group observation must not read a user profile'

    for malformed in ({}, {'user_id': 'u-identity'}, {'user_id': 'other', 'augmentation': {}}, {'user_id': 'u-identity', 'augmentation': []}):
        decision = _identity_plugin(lambda **_kwargs: malformed).on_message(_identity_context()).payload['decision']
        assert decision == {'outcome': 'failed', 'error': 'profile_user_mismatch'}

    failed = _identity_plugin(lambda **_kwargs: (_ for _ in ()).throw(RuntimeError('profile unavailable')))
    decision = failed.on_message(_identity_context()).payload['decision']
    assert decision['outcome'] == 'failed' and decision['error'].startswith('RuntimeError:')

    no_user_calls: list[dict] = []
    decision = _identity_plugin(lambda **kwargs: no_user_calls.append(kwargs) or expected).on_message(
        _identity_context(user_id=''),
    ).payload['decision']
    assert decision == {'outcome': 'failed', 'error': 'profile_user_mismatch'}
    assert no_user_calls == []

    source = (ROOT / 'plugins/persona_progression/plugin.py').read_text(encoding='utf-8')
    method = source[source.index('    def _qqma_identity_augmentation'):source.index('    @staticmethod\n    def _relationship_prompt_lines')]
    for retired_reader in ('load_user_profile(', 'summarize_user_profile(', 'get_affinity_context('):
        assert retired_reader not in method


def test_persona_scope_excludes_disabled_groups_and_preserves_enabled_private() -> None:
    calls = []
    identity = lambda **kwargs: calls.append(kwargs) or {'user_id': kwargs['user_id'], 'augmentation': {}}
    plugin = _identity_plugin(identity)
    plugin.config = {'scope': {'default': 'disabled', 'enabled_groups': ['12345'], 'disabled_groups': ['99999'], 'private_enabled': True}}
    def invoke(operation, payload):
        return plugin.on_message(PluginContext.from_legacy('', {
            '_qqa_internal_operation': operation, '_qqa_internal_payload': payload,
        }))
    assert invoke(persona_progression.QQMA_IDENTITY_AUGMENTATION_OPERATION, {'user_id': '1001', 'group_id': '99999', 'task_type': 'chat'}).payload['decision'] == {'outcome': 'not_applicable'}
    assert invoke(persona_progression.QQMA_PROMPT_FRAGMENTS_OPERATION, {'user_id': '1001', 'group_id': '99999'}).payload['decision'] == {'outcome': 'available', 'fragments': []}
    assert invoke(persona_progression.RECORD_USER_SEEN_OPERATION, {'user_id': '1001', 'group_id': '99999'}).payload['decision'] == {'outcome': 'success', 'wrote': False}
    affinity = invoke(persona_progression.QQMA_AFFINITY_METADATA_OPERATION, {'user_id': '1001', 'group_id': '99999', 'affinity': {'delta': 1}}).payload['decision']
    assert affinity['outcome'] == 'applied' and affinity['result'] == {'updated': False, 'reason': 'out_of_scope'}
    for operation in (persona_progression.QQMA_WARDROBE_METADATA_OPERATION, persona_progression.QQMA_POSSIBLE_SCENE_METADATA_OPERATION):
        assert invoke(operation, {'user_id': '1001', 'group_id': '99999'}).payload['decision']['result']['updated'] is False
    state = {'reply': 'unchanged', 'metadata': {'affinity': {'delta': 1}}, 'audit_events': [], 'media': [], 'delivery_effects': []}
    for operation in (persona_progression.QQMA_OUTPUT_AFFINITY_OPERATION, persona_progression.QQMA_OUTPUT_SCENE_WARDROBE_OPERATION):
        decision = invoke(operation, {'state': state, 'context': {'group_id': '99999'}}).payload['decision']
        assert decision == {'outcome': 'available', 'state': state}
    assert not calls
    assert invoke(persona_progression.QQMA_IDENTITY_AUGMENTATION_OPERATION, {'user_id': '1001', 'scene': 'group', 'task_type': 'chat'}).payload['decision'] == {'outcome': 'not_applicable'}
    conflict = invoke(persona_progression.QQMA_OUTPUT_AFFINITY_OPERATION, {'group_id': '99999', 'state': state, 'context': {'group_id': '12345'}}).payload['decision']
    assert conflict == {'outcome': 'available', 'state': state}
    for group in ('12345', ''):
        assert invoke(persona_progression.QQMA_IDENTITY_AUGMENTATION_OPERATION, {'user_id': '1001', 'group_id': group, 'task_type': 'chat'}).payload['decision']['outcome'] == 'available'
    assert len(calls) == 2
    plugin.config['scope']['private_enabled'] = False
    assert invoke(persona_progression.QQMA_IDENTITY_AUGMENTATION_OPERATION, {'user_id': '1001', 'group_id': '', 'task_type': 'chat'}).payload['decision'] == {'outcome': 'not_applicable'}


def test_plugin_applies_router_and_mirror_sources_with_legacy_equivalent_arguments() -> None:
    calls: list[dict] = []
    plugin = _plugin(lambda **kwargs: calls.append(kwargs) or {'updated': True, 'new_score': 52})
    for kind, message_id in (('router_direct_reply', 'inbound-1'), ('mirror_output', 'output-2')):
        result = plugin.on_message(_context(_payload(source_kind=kind, message_id=message_id)))
        assert result.type == PluginResultType.REPLY
        decision = result.payload['decision']
        assert decision['outcome'] == 'applied'
        assert decision['result'] == {'updated': True, 'new_score': 52}
        assert decision['effective_affinity']['scene_id'] == 'library'
        assert decision['suppression']['suppressed'] is False
    assert [call['message_id'] for call in calls] == ['inbound-1', 'output-2']
    assert all(call['group_id'] == 'g-1' and call['user_id'] == 'u-1' for call in calls)
    assert all(call['chapter_progress_delta'] == 3 and call['scene_id'] == 'library' for call in calls)


def test_plugin_suppresses_only_blocked_item_story_progress_without_mutating_input() -> None:
    original_profile = persona_progression.load_user_profile
    original_targets = persona_progression.cat_feeding.item_story_targets_from_changes
    original_decision = persona_progression.cat_feeding.item_story_progress_decision
    received: list[dict] = []
    affinity = _payload(source_kind='router_direct_reply', message_id='inbound-3')['affinity']
    try:
        plugin = _plugin(lambda **kwargs: received.append(kwargs) or {'updated': True})
        persona_progression.load_user_profile = lambda _uid: {'affinity': {'chapter': 2, 'chapter_progress': 4}}
        persona_progression.cat_feeding.item_story_targets_from_changes = lambda _changes: [{'item': 'gift'}]
        persona_progression.cat_feeding.item_story_progress_decision = lambda _changes, **_kwargs: {'allowed': False, 'reason': 'item_story_target_blocked', 'targets': ['gift']}
        result = plugin.on_message(_context(_payload(source_kind='router_direct_reply', message_id='inbound-3', affinity=affinity)))
        decision = result.payload['decision']
        assert decision['suppression'] == {
            'suppressed': True, 'reason': 'item_story_target_blocked', 'targets': ['gift'],
            'current_chapter': 2, 'current_progress': 4,
        }
        assert decision['received_chapter_progress_delta'] == 3
        assert decision['effective_affinity']['chapter_progress_delta'] is None
        assert decision['effective_affinity']['scene_id'] == ''
        assert received[0]['chapter_progress_delta'] is None and received[0]['scene_id'] == ''
        assert affinity['chapter_progress_delta'] == 3 and affinity['scene_id'] == 'library'
    finally:
        persona_progression.load_user_profile = original_profile
        persona_progression.cat_feeding.item_story_targets_from_changes = original_targets
        persona_progression.cat_feeding.item_story_progress_decision = original_decision


def test_plugin_missing_input_is_a_noop_and_failures_are_typed() -> None:
    plugin = persona_progression.PersonaProgressionPlugin()
    missing = plugin.on_message(_context({'user_id': '', 'affinity': {}})).payload['decision']
    assert missing['outcome'] == 'applied'
    assert missing['result'] == {'updated': False, 'reason': 'missing_affinity_or_user'}

    failing_plugin = _plugin(lambda **_kwargs: (_ for _ in ()).throw(RuntimeError('storage unavailable')))
    failure = failing_plugin.on_message(_context(_payload(source_kind='mirror_output', message_id='out-4'))).payload['decision']
    assert failure['outcome'] == 'failed'
    assert isinstance(failure['error'], str) and failure['error']


def test_router_explicit_empty_affinity_preserves_legacy_default_write() -> None:
    calls: list[dict] = []
    plugin = _plugin(lambda **kwargs: calls.append(kwargs) or {'updated': True})
    decision = plugin.on_message(_context({
        'user_id': 'u-empty', 'group_id': 'g-empty',
        'source': {'kind': 'router_direct_reply', 'message_id': 'inbound-empty'},
        'affinity': {}, 'item_changes': [], 'reason': '',
    })).payload['decision']
    assert decision['outcome'] == 'applied' and decision['result'] == {'updated': True}
    assert calls == [{
        'user_id': 'u-empty', 'delta': 0, 'delta_affinity': 0, 'delta_trust': 0,
        'event_type': 'casual', 'scene_id': '', 'branch_flag': '',
        'chapter_progress_delta': None, 'confidence': 0.5, 'reason_tag': 'unclear',
        'reason': '', 'key_memory': '', 'key_memories': [], 'item_changes': [],
        'chapter_unlock': {}, 'group_id': 'g-empty', 'message_id': 'inbound-empty',
    }]


def test_profile_service_adapter_preserves_canonical_writer_arguments() -> None:
    from qqa_plugin_sdk.profile import ProfileService
    from plugins.persona_progression import profile_state as user_profile_service
    from plugins.persona_progression.profile_service import PersonaProfileService as ProfileServiceAdapter

    calls: list[dict] = []
    original = user_profile_service.apply_affinity_delta
    adapter = ProfileServiceAdapter()
    try:
        user_profile_service.apply_affinity_delta = lambda **kwargs: calls.append(kwargs) or {'updated': True, 'new_score': 77}
        result = adapter.apply_affinity_delta(
            user_id='u-adapter', delta=2, confidence=0.9, reason_tag='helpful', reason='done',
            group_id='g-adapter', message_id='m-adapter', event_type='casual', delta_affinity=3,
            delta_trust=1, scene_id='library', branch_flag='branch-a', chapter_progress_delta=4,
            key_memory='记忆', key_memories=['记忆'], item_changes=[{'item': 'gift'}], chapter_unlock={'chapter': 2},
        )
    finally:
        user_profile_service.apply_affinity_delta = original
    assert isinstance(adapter, ProfileService)
    assert result == {'updated': True, 'new_score': 77}
    assert calls == [{
        'user_id': 'u-adapter', 'delta': 2, 'confidence': 0.9, 'reason_tag': 'helpful', 'reason': 'done',
        'group_id': 'g-adapter', 'message_id': 'm-adapter', 'event_type': 'casual', 'delta_affinity': 3,
        'delta_trust': 1, 'scene_id': 'library', 'branch_flag': 'branch-a', 'chapter_progress_delta': 4,
        'key_memory': '记忆', 'key_memories': ['记忆'], 'item_changes': [{'item': 'gift'}], 'chapter_unlock': {'chapter': 2},
    }]


def test_profile_service_adapter_preserves_affinity_command_projection_contract() -> None:
    from qqa_plugin_sdk.profile import ProfileService
    from plugins.persona_progression import profile_state as user_profile_service
    from plugins.persona_progression.profile_service import PersonaProfileService as ProfileServiceAdapter

    calls: list[tuple[str, tuple, dict]] = []
    originals = (
        user_profile_service.get_affinity_status_text,
        user_profile_service.get_memory_album_text,
        user_profile_service.get_weekly_settlement_text,
        user_profile_service.is_affinity_external_query_protected,
        user_profile_service.load_user_profile,
        user_profile_service.get_affinity_context,
        user_profile_service.set_affinity_score,
        user_profile_service.reset_affinity,
    )
    try:
        user_profile_service.get_affinity_status_text = lambda *args, **kwargs: calls.append(('status', args, kwargs)) or '状态'
        user_profile_service.get_memory_album_text = lambda *args, **kwargs: calls.append(('album', args, kwargs)) or '回忆'
        user_profile_service.get_weekly_settlement_text = lambda *args, **kwargs: calls.append(('weekly', args, kwargs)) or '结算'
        user_profile_service.is_affinity_external_query_protected = lambda *args, **kwargs: calls.append(('protected', args, kwargs)) or True
        user_profile_service.load_user_profile = lambda *args, **kwargs: calls.append(('load', args, kwargs)) or {'user_id': 'u-command'}
        user_profile_service.get_affinity_context = lambda *args, **kwargs: calls.append(('context', args, kwargs)) or {'score': 52}
        user_profile_service.set_affinity_score = lambda *args, **kwargs: calls.append(('set', args, kwargs)) or {'updated': True}
        user_profile_service.reset_affinity = lambda *args, **kwargs: calls.append(('reset', args, kwargs)) or {'updated': True}

        adapter = ProfileServiceAdapter()
        assert isinstance(adapter, ProfileService)
        assert adapter.affinity_status_text(user_id='u-command', include_score=True, display_name='显示名') == '状态'
        assert adapter.memory_album_text(user_id='u-command') == '回忆'
        assert adapter.weekly_settlement_text(user_id='u-command') == '结算'
        assert adapter.is_affinity_external_query_protected(user_id='u-command') is True
        assert adapter.current_affinity_score(user_id='u-command') == 52
        assert adapter.set_affinity_score(user_id='u-command', score=55, reason='测试', operator_user_id='master') == {'updated': True}
        assert adapter.reset_affinity(user_id='u-command', reason='manual', operator_user_id='master') == {'updated': True}
    finally:
        (
            user_profile_service.get_affinity_status_text,
            user_profile_service.get_memory_album_text,
            user_profile_service.get_weekly_settlement_text,
            user_profile_service.is_affinity_external_query_protected,
            user_profile_service.load_user_profile,
            user_profile_service.get_affinity_context,
            user_profile_service.set_affinity_score,
            user_profile_service.reset_affinity,
        ) = originals
    assert calls == [
        ('status', ('u-command',), {'include_score': True, 'display_name': '显示名'}),
        ('album', ('u-command',), {}),
        ('weekly', ('u-command',), {}),
        ('protected', ('u-command',), {}),
        ('load', ('u-command',), {}),
        ('context', ({'user_id': 'u-command'},), {}),
        ('set', ('u-command', 55), {'reason': '测试', 'operator_user_id': 'master'}),
        ('reset', ('u-command',), {'reason': 'manual', 'operator_user_id': 'master'}),
    ]


def test_profile_service_adapter_projects_cutscene_and_notice_without_raw_profile() -> None:
    from qqa_plugin_sdk.profile import ProfileService
    from plugins.persona_progression import profile_state as user_profile_service
    from plugins.persona_progression.profile_service import PersonaProfileService as ProfileServiceAdapter

    profile = {'user_id': 'u-cutscene', 'private': 'do not expose'}
    storyline = {'animation_node': 'scene-a', 'animation_title': '第一幕'}
    calls: list[tuple[str, tuple, dict]] = []
    originals = (
        user_profile_service.get_chapter_unlock_notice_text,
        user_profile_service.load_user_profile,
        user_profile_service.get_affinity_context,
    )
    try:
        user_profile_service.get_chapter_unlock_notice_text = lambda *args, **kwargs: calls.append(('notice', args, kwargs)) or '【章节解锁】'
        user_profile_service.load_user_profile = lambda *args, **kwargs: calls.append(('load', args, kwargs)) or profile
        user_profile_service.get_affinity_context = lambda *args, **kwargs: calls.append(('context', args, kwargs)) or {
            'storyline': storyline, 'chapter_progress': 28,
        }
        adapter = ProfileServiceAdapter()
        assert isinstance(adapter, ProfileService)
        assert adapter.chapter_unlock_notice_text(user_id='u-cutscene', affinity_ret={'chapter': 2}) == '【章节解锁】'
        context = adapter.cutscene_story_context(user_id='u-cutscene')
    finally:
        (
            user_profile_service.get_chapter_unlock_notice_text,
            user_profile_service.load_user_profile,
            user_profile_service.get_affinity_context,
        ) = originals
    assert calls == [
        ('notice', ('u-cutscene', {'chapter': 2}), {}),
        ('load', ('u-cutscene',), {}),
        ('context', (profile,), {}),
    ]
    assert context == {'storyline': storyline, 'chapter_progress': 28}
    context['storyline']['animation_title'] = 'mutated'
    assert storyline['animation_title'] == '第一幕'
    assert 'private' not in context


def test_profile_service_adapter_builds_private_bound_identity_projection() -> None:
    from plugins.persona_progression import profile_state as user_profile_service
    from plugins.persona_progression.profile_service import PersonaProfileService as ProfileServiceAdapter

    profile = {
        'user_id': 'u-projection',
        'profile_items': [{'key': 'favorite', 'value': {'text': '咖啡'}}],
        'private_field': 'must not escape',
    }
    summary_calls: list[dict] = []
    originals = (
        user_profile_service.load_user_profile,
        user_profile_service.summarize_user_profile,
        user_profile_service.get_affinity_context,
    )
    try:
        user_profile_service.load_user_profile = lambda user_id: profile
        user_profile_service.summarize_user_profile = lambda value, **kwargs: summary_calls.append({
            'value': value, **kwargs,
        }) or '私人摘要'
        user_profile_service.get_affinity_context = lambda value: {'score': 72, 'key_memories': [{'text': '一起散步'}]}
        result = ProfileServiceAdapter().build_qqma_identity_augmentation(
            user_id='u-projection', group_id='g-projection', current_text='继续聊', task_type='chat',
        )
    finally:
        (
            user_profile_service.load_user_profile,
            user_profile_service.summarize_user_profile,
            user_profile_service.get_affinity_context,
        ) = originals
    assert summary_calls == [{
        'value': profile, 'include_private': True, 'current_text': '继续聊', 'task_type': 'chat', 'group_id': 'g-projection',
    }]
    assert result == {
        'user_id': 'u-projection',
        'augmentation': {
            'enabled': True, 'user_id': 'u-projection', 'profile_summary': '私人摘要',
            'profile_items': [{'key': 'favorite', 'value': {'text': '咖啡'}}],
            'affinity': {'score': 72, 'key_memories': [{'text': '一起散步'}]},
        },
    }
    result['augmentation']['profile_items'][0]['value']['text'] = 'mutated'
    result['augmentation']['affinity']['key_memories'][0]['text'] = 'mutated'
    assert profile['profile_items'][0]['value']['text'] == '咖啡'


def test_profile_service_adapter_rejects_mismatched_profile_before_private_projection() -> None:
    from plugins.persona_progression import profile_state as user_profile_service
    from plugins.persona_progression.profile_service import PersonaProfileService as ProfileServiceAdapter

    calls: list[str] = []
    originals = (
        user_profile_service.load_user_profile,
        user_profile_service.summarize_user_profile,
        user_profile_service.get_affinity_context,
    )
    try:
        user_profile_service.load_user_profile = lambda _user_id: {'user_id': 'other-user', 'profile_items': [{'key': 'private'}]}
        user_profile_service.summarize_user_profile = lambda *_args, **_kwargs: calls.append('summary') or 'must not leak'
        user_profile_service.get_affinity_context = lambda *_args, **_kwargs: calls.append('affinity') or {'score': 99}
        result = ProfileServiceAdapter().build_qqma_identity_augmentation(
            user_id='requested-user', group_id='g', current_text='x', task_type='chat',
        )
    finally:
        (
            user_profile_service.load_user_profile,
            user_profile_service.summarize_user_profile,
            user_profile_service.get_affinity_context,
        ) = originals
    assert result == {}
    assert calls == []


def test_router_and_mirror_use_plugin_receipts_without_direct_state_fallback() -> None:
    from qq_agent_service.app import qqma_session_mirror as mirror
    from qq_agent_service.app import router

    router_source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    mirror_source = (ROOT / 'qq_agent_service/app/qqma_session_mirror.py').read_text(encoding='utf-8')
    for source in (router_source, mirror_source):
        assert 'apply_affinity_delta(' not in source
        assert 'item_story_targets_from_changes(' not in source
        assert 'item_story_progress_decision(' not in source

    original_router = router.run_qqma_output_postprocessors
    original_mirror = mirror.run_qqma_output_postprocessors
    calls: list[tuple[str, dict, dict]] = []
    try:
        audits: list[dict] = []
        router.run_qqma_output_postprocessors = lambda state, context: calls.append(('router', state, context)) or state
        assert router._postprocess_qqma_output(
            reply='done', metadata={}, scene='', user_id='u-1', group_id='g-1', message_id='inbound-5',
            task_type='chat', audit_events=audits,
        ) == ('done', {}, [])
        assert calls == [('router', {
            'reply': 'done', 'metadata': {}, 'audit_events': [], 'media': [], 'delivery_effects': [],
        }, {
            'scene': '', 'actor_user_id': 'u-1', 'group_id': 'g-1', 'message_id': 'inbound-5',
            'task_type': 'chat', 'source_kind': 'direct_reply',
        })]

        captured: list[tuple[dict, dict]] = []
        mirror.run_qqma_output_postprocessors = lambda state, context: captured.append((state, context)) or state
        reply, metadata, events, deliveries = mirror._postprocess_final_output(
            {'text': 'done', 'id': 'output-7'}, {'group_id': 'g-1', 'user_id': 'u-1'}, {'task_type': 'chat'},
            output_id='output-7', output_type='final', terminal_run_id='run-7', timestamp_ms=7,
        )
        assert reply == 'done' and events == [] and deliveries == []
        assert captured == [(
            {'reply': 'done', 'metadata': metadata, 'audit_events': [], 'media': [], 'delivery_effects': []},
            {
                'scene': '', 'actor_user_id': 'u-1', 'group_id': 'g-1', 'message_id': 'output-7',
                'task_type': 'chat', 'source_kind': 'mirror_reply', 'raw_output_text': 'done',
                'route': {'group_id': 'g-1', 'user_id': 'u-1'}, 'turn_context': {'task_type': 'chat'},
                'output_id': 'output-7', 'output_type': 'final', 'terminal_run_id': 'run-7', 'timestamp_ms': 7,
                'output_is_interim': False,
            },
        )]
    finally:
        router.run_qqma_output_postprocessors = original_router
        mirror.run_qqma_output_postprocessors = original_mirror


def test_mirror_postprocessor_failure_preserves_raw_output() -> None:
    from qq_agent_service.app import qqma_session_mirror as mirror

    original = mirror.run_qqma_output_postprocessors
    try:
        mirror.run_qqma_output_postprocessors = lambda *_args: (_ for _ in ()).throw(RuntimeError('dispatch unavailable'))
        reply, metadata, events, deliveries = mirror._postprocess_final_output(
            {'text': 'raw', 'id': 'out-empty'}, {'group_id': 'g-1'}, {},
            output_id='out-empty', output_type='final', terminal_run_id='run-empty', timestamp_ms=1,
        )
        assert reply == 'raw' and isinstance(metadata, dict) and events == [] and deliveries == []
    finally:
        mirror.run_qqma_output_postprocessors = original


def test_real_mirror_dispatch_reaches_persona_plugin_with_output_source_id() -> None:
    from qq_agent_service.app.plugin_dispatch import _PLUGIN_RUNTIME, run_qqma_output_postprocessors

    plugin = _PLUGIN_RUNTIME.host().get_plugin('persona_progression')
    original_profile = plugin.services.profile
    calls: list[dict] = []
    try:
        plugin.services.profile = _Profile(lambda **kwargs: calls.append(kwargs) or {'updated': True, 'new_score': 61})
        result = run_qqma_output_postprocessors(
            {'reply': 'done', 'metadata': {'user_id': 'u-real', 'affinity': {'delta': 1, 'confidence': 0.9}, 'reason': 'done'}, 'audit_events': [], 'media': [], 'delivery_effects': []},
            {'group_id': 'g-real', 'actor_user_id': 'u-real', 'message_id': 'out-real', 'source_kind': 'mirror_reply'},
        )
        assert result['reply'] == 'done'
        assert calls and calls[0]['message_id'] == 'out-real'
        assert calls[0]['group_id'] == 'g-real' and calls[0]['user_id'] == 'u-real'
    finally:
        plugin.services.profile = original_profile

    source = (ROOT / 'plugins/persona_progression/plugin.py').read_text(encoding='utf-8')
    assert 'profile_state import (' in source
    assert '    apply_affinity_delta,\n' not in source
    assert '\n            result = apply_affinity_delta(' not in source


if __name__ == '__main__':
    test_qqma_identity_augmentation_uses_bound_profile_projection()
    test_plugin_applies_router_and_mirror_sources_with_legacy_equivalent_arguments()
    test_plugin_suppresses_only_blocked_item_story_progress_without_mutating_input()
    test_plugin_missing_input_is_a_noop_and_failures_are_typed()
    test_router_explicit_empty_affinity_preserves_legacy_default_write()
    test_profile_service_adapter_preserves_canonical_writer_arguments()
    test_profile_service_adapter_preserves_affinity_command_projection_contract()
    test_profile_service_adapter_projects_cutscene_and_notice_without_raw_profile()
    test_profile_service_adapter_builds_private_bound_identity_projection()
    test_profile_service_adapter_rejects_mismatched_profile_before_private_projection()
    test_router_and_mirror_use_plugin_receipts_without_direct_state_fallback()
    test_mirror_postprocessor_failure_preserves_raw_output()
    test_real_mirror_dispatch_reaches_persona_plugin_with_output_source_id()
    print('OK: persona affinity projection passed')
