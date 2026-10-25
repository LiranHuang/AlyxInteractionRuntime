#!/usr/bin/env python3
from __future__ import annotations

import sys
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


def test_router_receipts_do_not_fallback_to_direct_wardrobe_mutation() -> None:
    from qq_agent_service.app import router

    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert 'alyx_wardrobe import apply_wardrobe_update' not in source
    assert 'apply_wardrobe_update(' not in source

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


if __name__ == '__main__':
    test_plugin_preserves_wardrobe_helper_receipt()
    test_plugin_failure_is_typed_and_nonempty()
    test_router_receipts_do_not_fallback_to_direct_wardrobe_mutation()
    print('OK: persona_progression wardrobe projection passed')
