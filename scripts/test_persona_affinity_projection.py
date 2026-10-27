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
    def __init__(self, apply):
        self.apply = apply

    def apply_affinity_delta(self, **kwargs):
        return self.apply(**kwargs)


def _plugin(apply) -> persona_progression.PersonaProgressionPlugin:
    return persona_progression.PersonaProgressionPlugin(services=PluginServices(profile=_Profile(apply)))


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
    from qq_agent_service.app import user_profile_service
    from qq_agent_service.app.plugin_service_adapters import ProfileServiceAdapter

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


def test_router_and_mirror_use_plugin_receipts_without_direct_state_fallback() -> None:
    from qq_agent_service.app import qqma_session_mirror as mirror
    from qq_agent_service.app import router

    router_source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    mirror_source = (ROOT / 'qq_agent_service/app/qqma_session_mirror.py').read_text(encoding='utf-8')
    for source in (router_source, mirror_source):
        assert 'apply_affinity_delta(' not in source
        assert 'item_story_targets_from_changes(' not in source
        assert 'item_story_progress_decision(' not in source

    original_router = router._request_plugin_decision
    original_mirror = mirror.request_plugin_decision
    calls: list[tuple[str, str, dict]] = []
    successful = {
        'outcome': 'applied', 'result': {'updated': True, 'new_score': 53},
        'effective_affinity': {'scene_id': ''}, 'received_chapter_progress_delta': 4,
        'suppression': {'suppressed': True, 'reason': 'blocked', 'targets': ['gift'], 'current_chapter': 1, 'current_progress': 0},
    }
    try:
        router._request_plugin_decision = lambda plugin, operation, payload: calls.append((plugin, operation, payload)) or successful
        audits: list[dict] = []
        projected = router._project_qqma_affinity_metadata(
            user_id='u-1', group_id='g-1', message_id='inbound-5', affinity={'delta': 1},
            item_changes=[], reason='done', audit_events=audits,
        )
        assert projected == successful
        assert calls == [('persona_progression', persona_progression.QQMA_AFFINITY_METADATA_OPERATION, {
            'user_id': 'u-1', 'group_id': 'g-1',
            'source': {'kind': 'router_direct_reply', 'message_id': 'inbound-5'},
            'affinity': {'delta': 1}, 'item_changes': [], 'reason': 'done',
        })]
        for receipt in (None, {'outcome': 'failed', 'error': 'down'}, {'outcome': 'wrong'}):
            router._request_plugin_decision = lambda *_args, receipt=receipt: receipt
            assert router._project_qqma_affinity_metadata(
                user_id='u-1', group_id='g-1', message_id='inbound-6', affinity={'delta': 1},
                item_changes=[], reason='done', audit_events=[],
            )['result']['updated'] is False

        mirror.request_plugin_decision = lambda plugin, operation, payload: calls.append((plugin, operation, payload)) or successful
        result = mirror._apply_output_affinity(
            {'affinity': {'delta': 1}, 'item_changes': [], 'reason': 'done'},
            {'group_id': 'g-1'}, {'id': 'output-7'}, 'u-1',
        )
        assert result['updated'] is True and result['suppressed_reason'] == 'blocked'
        assert calls[-1][2]['source'] == {'kind': 'mirror_output', 'message_id': 'output-7'}
        mirror.request_plugin_decision = lambda *_args: None
        assert mirror._apply_output_affinity({'affinity': {'delta': 1}}, {'group_id': 'g-1'}, {'id': 'output-8'}, 'u-1') == {
            'updated': False, 'reason': 'persona_progression_unavailable',
        }
    finally:
        router._request_plugin_decision = original_router
        mirror.request_plugin_decision = original_mirror


def test_mirror_empty_affinity_remains_a_noop_before_plugin_dispatch() -> None:
    from qq_agent_service.app import qqma_session_mirror as mirror

    original = mirror.request_plugin_decision
    try:
        mirror.request_plugin_decision = lambda *_args: (_ for _ in ()).throw(AssertionError('must not dispatch'))
        assert mirror._apply_output_affinity({'affinity': {}}, {'group_id': 'g-1'}, {'id': 'out-empty'}, 'u-1') == {
            'updated': False, 'reason': 'missing_affinity_or_user',
        }
    finally:
        mirror.request_plugin_decision = original


def test_real_mirror_dispatch_reaches_persona_plugin_with_output_source_id() -> None:
    from qq_agent_service.app import qqma_session_mirror as mirror
    from qq_agent_service.app.plugin_dispatch import _PLUGIN_RUNTIME

    plugin = _PLUGIN_RUNTIME.host().get_plugin('persona_progression')
    original_profile = plugin.services.profile
    calls: list[dict] = []
    try:
        plugin.services.profile = _Profile(lambda **kwargs: calls.append(kwargs) or {'updated': True, 'new_score': 61})
        result = mirror._apply_output_affinity(
            {'affinity': {'delta': 1, 'confidence': 0.9}, 'item_changes': [], 'reason': 'done'},
            {'group_id': 'g-real'}, {'id': 'out-real', 'run_id': 'run-real'}, 'u-real',
        )
        assert result['updated'] is True and result['new_score'] == 61
        assert calls and calls[0]['message_id'] == 'out-real'
        assert calls[0]['group_id'] == 'g-real' and calls[0]['user_id'] == 'u-real'
    finally:
        plugin.services.profile = original_profile

    source = (ROOT / 'plugins/persona_progression/plugin.py').read_text(encoding='utf-8')
    assert 'user_profile_service import (' in source
    assert '    apply_affinity_delta,\n' not in source
    assert '\n            result = apply_affinity_delta(' not in source


if __name__ == '__main__':
    test_plugin_applies_router_and_mirror_sources_with_legacy_equivalent_arguments()
    test_plugin_suppresses_only_blocked_item_story_progress_without_mutating_input()
    test_plugin_missing_input_is_a_noop_and_failures_are_typed()
    test_router_explicit_empty_affinity_preserves_legacy_default_write()
    test_profile_service_adapter_preserves_canonical_writer_arguments()
    test_router_and_mirror_use_plugin_receipts_without_direct_state_fallback()
    test_mirror_empty_affinity_remains_a_noop_before_plugin_dispatch()
    test_real_mirror_dispatch_reaches_persona_plugin_with_output_source_id()
    print('OK: persona affinity projection passed')
