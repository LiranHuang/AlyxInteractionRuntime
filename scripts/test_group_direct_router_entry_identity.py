"""A group mention must reach the model even when its identity has no account."""
from __future__ import annotations

import pytest


@pytest.fixture
def group_router(tmp_path, monkeypatch):
    from alyx_interaction_runtime.app import air_task_runtime, router, state

    monkeypatch.setattr(state, 'STATE_PATH', tmp_path / 'state.json')
    tasks = air_task_runtime.AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
    monkeypatch.setattr(air_task_runtime, 'get_air_task_runtime', lambda: tasks)
    monkeypatch.setattr(router, 'uses_air_task_runtime', lambda: True)
    monkeypatch.setattr(router, '_bot_self_id', lambda: '2267236706')
    monkeypatch.setattr(router, 'load_config', lambda: {})
    monkeypatch.setattr(router, 'is_leader_or_above', lambda *_a: False)
    monkeypatch.setattr(router, 'handle_qqma_session_control', lambda **_k: None)
    monkeypatch.setattr(router, '_dispatch_fail_closed_terminal_commands', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_dispatch_admitted_message_terminal_handlers', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_resolve_pre_qqma_terminal_command', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_append_forward_records_context', lambda content, raw, *_a, **_k: (content, raw, '', []))
    monkeypatch.setattr(router, '_route_plugins', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_record_user_seen', lambda *_a, **_k: None)
    monkeypatch.setattr(router, 'shared_dispatch_configured_admitted_message_action', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_emit_plugin_event', lambda *_a, **_k: [])
    monkeypatch.setattr(router, 'should_async', lambda *_a, **_k: (False, 'chat', 'group:g', False))
    monkeypatch.setattr(router, 'check_rate_limit', lambda *_a, **_k: True)
    monkeypatch.setattr(router, 'try_acquire', lambda *_a: True)
    monkeypatch.setattr(router, 'release', lambda *_a: None)
    monkeypatch.setattr(router, '_configured_direct_turn_directive', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_group_session_refusal', lambda *_a, **_k: None)
    monkeypatch.setattr(router, 'collect_qqma_prompt_context', lambda _p: ({}, {}))
    monkeypatch.setattr(router, 'collect_qqma_execution_profile', lambda _p: {'message_mode': 'current_user_message'})
    monkeypatch.setattr(router, 'collect_qqma_identity_augmentation', lambda _p: {})
    monkeypatch.setattr(router, 'collect_qqma_prompt_contributions', lambda _p: {'fragments': [], 'source_facts': []})
    monkeypatch.setattr(router, '_prepare_image_source_batch', lambda *_a, **_k: ([], [], [], []))
    monkeypatch.setattr(router, '_attach_image_tool_sources_to_payload', lambda payload, **_k: payload)
    captured: dict[str, dict] = {}

    def fake_reply(payload, *_a, **_k):
        captured['payload'] = payload
        return {'reply': '在的喵', 'reply_suppressed': False, 'backend_used': 'test', 'fallback_used': False}

    monkeypatch.setattr(router, 'generate_model_reply', fake_reply)
    return router, captured, monkeypatch


def test_group_mention_with_reservation_reaches_model(group_router):
    router, captured, monkeypatch = group_router
    reserved = {
        '_air_admission_id': 'direct-test',
        '_air_current_entry_id': 'ingress-abc',
        'group_id': '1072756612',
        'entries': [
            {'entry_id': 'ingress-abc', 'message_id': '', 'user_id': '534612161', 'role': 'user', 'text': '在么'},
        ],
    }
    from plugins.interaction_trigger import runtime as trigger_runtime
    monkeypatch.setattr(trigger_runtime, 'recent_unread_context_for_message', lambda **_k: dict(reserved))
    reply, events = router.handle_message(
        'group', '534612161', '1072756612', '在么', message_id='', raw_message_id='',
        message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}],
        ingress_event_id='ingress-abc', account_id='acc-1',
    )
    # The fake backend reply shape is irrelevant here; what matters is that the
    # mention survived reservation and reached model submission.
    assert reply != 'NO_REPLY', [e['event_type'] for e in events]
    assert captured, 'group mention never reached the model'
    assert any(e['event_type'] == 'persistent_direct_dispatch' for e in events)
    speaker = captured['payload']['current_speaker']
    assert speaker['entry_id'] == 'ingress-abc'
    assert speaker['group_id'] == '1072756612'
    assert captured['payload']['group_recent_context']['entries'][0]['entry_id'] == 'ingress-abc'
