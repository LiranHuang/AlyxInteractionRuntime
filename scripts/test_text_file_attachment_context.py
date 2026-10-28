from __future__ import annotations

from pathlib import Path

from qq_agent_service.app import router
from plugins.interaction_trigger.plugin import classify_conversation_trigger


def test_text_plain_file_sources_reach_model_payload(tmp_path: Path, monkeypatch) -> None:
    text_file = tmp_path / 'sample.txt'
    text_file.write_text('first line\nsecond line\n', encoding='utf-8')
    captured = {}
    monkeypatch.setattr(router, 'handle_qqma_session_control', lambda **kwargs: None)
    monkeypatch.setattr(router, '_dispatch_fail_closed_terminal_commands', lambda *args, **kwargs: None)
    monkeypatch.setattr(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None)
    monkeypatch.setattr(router, '_dispatch_admitted_message_terminal_handlers', lambda *args, **kwargs: None)
    monkeypatch.setattr(router, '_route_plugins', lambda *args, **kwargs: None)
    monkeypatch.setattr(router, '_emit_plugin_event', lambda *args, **kwargs: None)
    monkeypatch.setattr(router, '_record_user_seen', lambda **kwargs: None)
    monkeypatch.setattr(router, 'check_rate_limit', lambda *args, **kwargs: True)
    monkeypatch.setattr(router, 'get_recent', lambda *args, **kwargs: [])
    monkeypatch.setattr(router, '_configured_qqma_turn_policy', lambda *args, **kwargs: {'rate_limit_exempt': False, 'quota_exempt': False, 'quota_exempt_reason': ''})
    monkeypatch.setattr(router, '_handle_private_turn_entitlement', lambda *args, **kwargs: (True, None, {'prompt_context': {}, 'delivery_effect': None}))
    monkeypatch.setattr(router, '_resolve_router_capability', lambda name, payload: classify_conversation_trigger(payload) if name == 'conversation-trigger' else None)
    monkeypatch.setattr(router, 'try_acquire', lambda *args: True)
    monkeypatch.setattr(router, 'release', lambda *args: None)
    monkeypatch.setattr(router, '_append_conversation_turn', lambda *args, **kwargs: None)
    monkeypatch.setattr(router, '_build_qqma_prompt_payload', lambda **kwargs: ({**kwargs['base_payload'], 'current_user_message': kwargs['current_text'], 'source_facts': []}, {}))
    def generate(payload, timeout_seconds):
        captured['payload'] = payload
        return {'reply_suppressed': True, 'session_key': 'test', 'run_id': 'test-run', 'reason': 'submitted_to_qqma_session'}
    monkeypatch.setattr(router, 'generate_model_reply', generate)
    file_data = {'path': str(text_file), 'name': text_file.name, 'mime_type': 'text/plain'}
    reply, events = router.handle_message('private', '10001', '', 'Read this attachment', message_id='10002', media={'images': [], 'audio': [], 'files': [file_data]}, message_segments=[{'type': 'file', 'data': file_data}])
    assert reply == '__NO_REPLY__', events
    assert 'payload' in captured, events
    payload = captured['payload']
    facts = [item for item in payload['source_facts'] if item.get('type') == 'qq_chat_text_file']
    assert len(facts) == 1 and facts[0]['name'] == 'sample.txt'
    assert facts[0]['text'] == 'first line\nsecond line\n'
    assert 'first line' in payload['current_user_message']
    assert any(event.get('event_type') == 'text_file_source_collected' for event in events)
