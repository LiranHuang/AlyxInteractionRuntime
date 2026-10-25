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
        Patch('update_user_seen', lambda *_args, **_kwargs: None),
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
    test_plugin_preserves_wardrobe_helper_receipt()
    test_plugin_failure_is_typed_and_nonempty()
    test_plugin_preserves_possible_scene_helper_receipt_and_failure()
    test_router_receipts_do_not_fallback_to_direct_wardrobe_mutation()
    test_router_possible_scene_receipts_do_not_fallback_or_block()
    test_scene_projection_failure_preserves_generated_qqma_reply()
    print('OK: persona_progression wardrobe projection passed')
