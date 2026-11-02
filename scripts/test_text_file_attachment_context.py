from __future__ import annotations

from pathlib import Path

from alyx_interaction_runtime.app import router
from plugins.interaction_trigger.plugin import classify_conversation_trigger
from plugins.text_attachments.plugin import TextAttachmentsPlugin, OPERATION
from alyx_interaction_runtime.app.plugin_dispatch import collect_qqma_prompt_contributions
from alyx_interaction_runtime.app.openclaw_persistent_backend import _message_text_for_payload
from alyx_plugin_sdk import PluginContext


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
    plugin = TextAttachmentsPlugin()
    class Runtime:
        def qqma_prompt_contributors(self):
            return [{'plugin': 'text_attachments', 'operation': OPERATION, 'manifest_position': 0, 'enabled': True}]
        def dispatch_named_legacy(self, name, content, context):
            return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()
    runtime = Runtime()
    monkeypatch.setattr(router, 'collect_qqma_prompt_context', lambda *args: ({}, {}))
    monkeypatch.setattr(router, 'collect_qqma_execution_profile', lambda *args: {})
    monkeypatch.setattr(router, 'collect_qqma_identity_augmentation', lambda *args: {})
    monkeypatch.setattr(router, 'collect_qqma_prompt_contributions', lambda value: collect_qqma_prompt_contributions(value, runtime=runtime))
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
    assert 'first line' in _message_text_for_payload(payload)
    assert any(item['owner'] == 'text_attachments' for item in payload['plugin_prompt_fragments'])
    assert payload['current_user_message'] == 'Read this attachment'


def test_text_attachment_scope_and_size_are_plugin_owned(tmp_path: Path):
    path = tmp_path / 'large.txt'
    path.write_bytes(b'x' * (256 * 1024 + 1))
    payload = {'group_id': 'group-a', 'media': {'files': [{'path': str(path), 'name': path.name}]}}
    def resolve(plugin):
        result = plugin.on_message(PluginContext(content='', extras={'_alyx_internal_operation': OPERATION, '_alyx_internal_payload': payload}))
        return result.payload['decision']
    blocked = TextAttachmentsPlugin(config={'scope': {'default': 'disabled'}})
    assert resolve(blocked)['fragments'] == []
    enabled = TextAttachmentsPlugin(config={'scope': {'default': 'enabled'}})
    assert resolve(enabled)['source_facts'] == []
    path.write_text('allowed contents', encoding='utf-8')
    decision = resolve(enabled)
    assert len(decision['source_facts']) == 1
    assert 'allowed contents' in '\n'.join(decision['fragments'][0]['lines'])


def test_attachment_plugin_caps_content_and_resolves_inline_files():
    import base64
    from types import SimpleNamespace
    from alyx_plugin_sdk import PluginServices
    from alyx_interaction_runtime.app.plugin_dispatch import _valid_qqma_prompt_fragments, _valid_qqma_prompt_source_facts

    data = ('a' * 12000 + 'ignored').encode()
    services = PluginServices(framework=SimpleNamespace(resolve_inbound_file=lambda file_id: {
        'ok': True, 'source_kind': 'inline', 'content_base64': base64.b64encode(data).decode(),
    }))
    plugin = TextAttachmentsPlugin(services=services)
    payload = {'group_id': 'group-a', 'message_id': '10002', 'media': {'files': [
        {'file_id': str(i), 'name': f'{i}.txt'} for i in range(5)
    ]}}
    result = plugin.on_message(PluginContext(content='', extras={'_alyx_internal_operation': OPERATION, '_alyx_internal_payload': payload})).payload['decision']
    assert len(result['source_facts']) == 4 and len(result['fragments']) == 8
    assert _valid_qqma_prompt_fragments(result['fragments']) is not None
    assert _valid_qqma_prompt_source_facts(result['source_facts']) is not None
    assert 'ignored' not in ''.join(line for fragment in result['fragments'] for line in fragment['lines'])


def test_declared_plugin_is_loaded_and_disabled_plugin_does_not_inject(tmp_path: Path):
    import yaml
    from alyx_plugin_runtime import PluginHost
    from alyx_plugin_sdk import PluginManifest

    config = yaml.safe_load((Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime/config/plugins.yaml').read_text(encoding='utf-8'))
    raw = next(item for item in config['plugins'] if item['name'] == 'text_attachments')
    file_path = tmp_path / 'document.txt'
    file_path.write_text('declared plugin contents', encoding='utf-8')
    payload = {'task_type': 'chat', 'message_id': '10001', 'media': {'files': [{'path': str(file_path), 'name': file_path.name}]}}
    class Runtime:
        def __init__(self, enabled):
            self.host = PluginHost([PluginManifest.from_dict({**raw, 'enabled': enabled})])
        def qqma_prompt_contributors(self):
            return self.host.qqma_prompt_contributors()
        def dispatch_named_legacy(self, name, content, context):
            return self.host.dispatch_named_message(name, PluginContext.from_legacy(content, context)).to_legacy()
    active = collect_qqma_prompt_contributions(payload, runtime=Runtime(True))
    assert active['source_facts'] and 'declared plugin contents' in active['fragments'][0]['lines']
    disabled = collect_qqma_prompt_contributions(payload, runtime=Runtime(False))
    assert disabled == {'fragments': [], 'source_facts': []}
