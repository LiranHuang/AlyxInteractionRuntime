#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / 'alyx_interaction_runtime'))

import app.main as main
from plugins.memory import plugin as memory_plugin
from alyx_plugin_sdk import PluginContext, PluginServices
from plugins.memory import group_memory


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def _retired_main_group_recent_context_records_sticker_placeholder() -> None:
    calls: list[dict] = []

    def fake_recent(group_id, user_id, *, role, text, message_id='', source_facts=None):
        calls.append({'group_id': group_id, 'user_id': user_id, 'role': role, 'text': text, 'message_id': message_id})

    segments = [{'type': 'mface', 'data': {'url': 'https://example.invalid/sticker.png'}}]
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(main, 'record_group_recent_context', fake_recent))
        ret = memory_plugin.MemoryPlugin().capture_group_message({'group_id': '1072756612', 'user_id': '1002', 'message_id': '9002', 'raw_text': '', 'message_segments': segments, 'self_id': '2267236706'})

    assert ret is False
    assert calls == [{
        'group_id': '1072756612',
        'user_id': '1002',
        'role': 'user',
        'text': '{sticker}',
        'message_id': '9002',
    }]


def _retired_main_group_context_records_image_file_path_in_recent_and_memory() -> None:
    recent_calls: list[dict] = []
    memory_calls: list[dict] = []
    image_path = '/home/leon/.openclaw/media/inbound/alyx-img---image-0.jpg'

    def fake_recent(group_id, user_id, *, role, text, message_id='', source_facts=None):
        recent_calls.append({'group_id': group_id, 'user_id': user_id, 'role': role, 'text': text, 'message_id': message_id, 'source_facts': source_facts or []})

    def fake_memory(group_id, user_id, text, **kwargs):
        memory_calls.append({'group_id': group_id, 'user_id': user_id, 'text': text, 'kwargs': kwargs})
        return True

    def fake_prepare(media, message_segments, message_id, *, image_context=''):
        return ([{
            'type': 'qq_chat_image_path',
            'path': image_path,
            'name': 'alyx-img---image-0.jpg',
            'image_context': image_context,
        }], [{'source': 'openclaw_inbound_media', 'name': 'alyx-img---image-0.jpg'}])

    segments = [{'type': 'image', 'data': {'url': 'https://example.invalid/img.jpg'}}]
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(main, 'record_group_recent_context', fake_recent))
        stack.enter_context(Patch(main, 'append_group_memory', fake_memory))
        stack.enter_context(Patch(main, '_prepare_image_tool_sources', fake_prepare))
        ret = memory_plugin.MemoryPlugin().capture_group_message({'group_id': '1072756612', 'user_id': '1002', 'message_id': '9003', 'raw_text': '[图片]', 'message_segments': segments, 'self_id': '2267236706', 'media': {'images': [{'url': 'https://example.invalid/img.jpg'}]}})

    assert ret is True
    assert recent_calls[0]['text'] == '图片:[media_ref=qq_image:9003:0]'
    assert recent_calls[0]['source_facts'][0]['path'] == image_path
    assert memory_calls[0]['text'] == '图片:[media_ref=qq_image:9003:0]'


def _retired_main_group_context_preserves_non_bot_mentions() -> None:
    recent_calls: list[dict] = []
    memory_calls: list[dict] = []
    segments = [
        {'type': 'at', 'data': {'qq': '2267236706', 'name': 'Alyx'}},
        {'type': 'text', 'data': {'text': ' 帮我问问 '}},
        {'type': 'at', 'data': {'qq': '123456789', 'name': '目标用户'}},
        {'type': 'text', 'data': {'text': ' 今天来不来'}},
    ]

    def fake_recent(group_id, user_id, *, role, text, message_id='', source_facts=None):
        recent_calls.append({'group_id': group_id, 'user_id': user_id, 'role': role, 'text': text, 'message_id': message_id})

    def fake_memory(group_id, user_id, text, **kwargs):
        memory_calls.append({'group_id': group_id, 'user_id': user_id, 'text': text, 'kwargs': kwargs})
        return True

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(main, 'record_group_recent_context', fake_recent))
        stack.enter_context(Patch(main, 'append_group_memory', fake_memory))
        ret = memory_plugin.MemoryPlugin().capture_group_message({'group_id': '1072756612', 'user_id': '1002', 'message_id': '9004', 'raw_text': '@Alyx 帮我问问 @目标用户 今天来不来', 'message_segments': segments, 'self_id': '2267236706'})

    assert ret is True
    assert recent_calls[0]['text'] == '帮我问问 @目标用户 今天来不来'
    assert memory_calls[0]['text'] == '帮我问问 @目标用户 今天来不来'


def test_group_memory_allows_only_inbound_image_file_paths() -> None:
    allowed_path = '/home/leon/.openclaw/media/inbound/alyx-img---image-0.jpg'
    clean, sensitive = group_memory.sanitize_group_memory_text(f'图片:{allowed_path}')
    assert sensitive is False
    assert clean == f'图片:{allowed_path}'

    _clean, sensitive = group_memory.sanitize_group_memory_text('/home/leon/.ssh/id_rsa')
    assert sensitive is True


def test_memory_plugin_group_capture_owns_context_and_batch_order() -> None:
    calls: list[tuple[str, object]] = []
    class Proactive:
        def prepare_inbound_image_sources(self, *args, **kwargs): return [], []
        def record_group_batch_message(self, **kwargs):
            calls.append(('batch', kwargs)); return {'recorded': True}
    services = PluginServices(service_lookup=lambda name: Proactive() if name == 'interaction_trigger' else None)
    plugin = memory_plugin.MemoryPlugin(services=services)
    def recent(*args, **kwargs): calls.append(('recent', kwargs))
    def forward(**kwargs): calls.append(('forward', kwargs))
    def memory(*args, **kwargs): calls.append(('memory', kwargs)); return True
    segments = [{'type': 'mface', 'data': {}}, {'type': 'text', 'data': {'text': ' hello'}}]
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(memory_plugin, 'record_group_recent_context', recent))
        stack.enter_context(Patch(memory_plugin, 'record_forward_incident', forward))
        stack.enter_context(Patch(memory_plugin, 'append_group_memory', memory))
        stack.enter_context(Patch(memory_plugin.snowluma_forward_records, 'extract_forward_segment_ids', lambda _s: ['f1']))
        result = plugin.on_message(PluginContext(content='', extras={'_alyx_internal_operation': memory_plugin.GROUP_CAPTURE_OPERATION, '_alyx_internal_payload': {
            'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'raw_text': 'hello', 'message_segments': segments, 'self_id': 'bot'}})).to_legacy()
    assert result['decision'] == {'outcome': 'success', 'wrote': True}
    assert [kind for kind, _ in calls] == ['recent', 'forward', 'memory']
    assert calls[0][1]['text'] == 'hello {sticker}'


def test_memory_image_capture_uses_image_plugin() -> None:
    calls = []
    image_path = '/home/leon/.openclaw/media/inbound/alyx-img---image-0.jpg'
    def prepare(media, segments, message_id, *, image_context):
        calls.append((media, segments, message_id, image_context))
        return ([{'type': 'qq_chat_image_path', 'path': image_path, 'index': 0}], [])
    class Proactive:
        prepare_inbound_image_sources = staticmethod(prepare)
        def record_group_batch_message(self, **kwargs): return {'recorded': True}
    services = PluginServices(service_lookup=lambda name: Proactive() if name == 'interaction_trigger' else None)
    plugin = memory_plugin.MemoryPlugin(services=services)
    recorded = []
    media = {'images': [{'url': 'https://example.invalid/image.jpg'}]}
    segments = [{'type': 'image', 'data': media['images'][0]}]
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(memory_plugin, 'record_group_recent_context', lambda *args, **kwargs: recorded.append(kwargs)))
        stack.enter_context(Patch(memory_plugin, 'append_group_memory', lambda *args, **kwargs: True))
        plugin.capture_group_message({'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'raw_text': '[图片]', 'message_segments': segments, 'media': media})
    assert calls == [(media, segments, 'm1', 'group_context_memory')]
    assert recorded[0]['text'] == '图片:[media_ref=qq_image:m1:0]'
    assert recorded[0]['source_facts'][0]['path'] == image_path


def test_configured_bridge_does_not_own_media_preparation() -> None:
    from alyx_interaction_runtime.app.framework_bridge import build_framework_bridge
    bridge = build_framework_bridge()
    assert not hasattr(bridge, 'prepare_inbound_image_sources')


def test_missing_image_plugin_does_not_block_text_capture() -> None:
    plugin = memory_plugin.MemoryPlugin(services=PluginServices())
    with Patch(memory_plugin, 'record_group_recent_context', lambda *args, **kwargs: None), Patch(memory_plugin, 'append_group_memory', lambda *args, **kwargs: True):
        result = plugin.on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': memory_plugin.GROUP_CAPTURE_OPERATION,
            '_alyx_internal_payload': {'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'raw_text': 'hello'},
        })).to_legacy()
    assert result['decision']['outcome'] == 'success'


def test_memory_scope_controls_observation_turns_and_prompt(monkeypatch) -> None:
    plugin = memory_plugin.MemoryPlugin(config={'scope': {
        'default': 'disabled', 'enabled_groups': ['enabled'], 'disabled_groups': ['blocked'], 'private_enabled': False,
    }})
    calls = []
    for method in ('capture_group_message', 'record_router_turn_context', 'mark_router_instruction_interaction'):
        monkeypatch.setattr(plugin, method, lambda payload, method=method: calls.append((method, payload['group_id'])) or True)
    monkeypatch.setattr(plugin, 'record_forward_incident', lambda payload: calls.append(('forward', payload['group_id'])) or {'recorded': True, 'event_id': 'id'})
    operations = (memory_plugin.GROUP_CAPTURE_OPERATION, memory_plugin.ROUTER_TURN_CONTEXT_OPERATION,
                  memory_plugin.ROUTER_INSTRUCTION_INTERACTION_OPERATION, memory_plugin.FORWARD_INCIDENT_OPERATION)
    for operation in operations:
        for group_id, expected in (('blocked', False), ('other', False), ('private', False), ('enabled', True)):
            result = plugin.on_message(PluginContext(content='', extras={
                '_alyx_internal_operation': operation,
                '_alyx_internal_payload': {'group_id': group_id, 'user_id': 'u1'},
            })).to_legacy()
            assert result['decision'] == {'outcome': 'success', 'wrote': expected}
    assert len(calls) == 4 and all(group == 'enabled' for _method, group in calls)

    class MemoryService:
        def assemble_tick_prompt(self, **kwargs):
            calls.append(('tick', kwargs['group_id']))
            return {'prompt_text': 'tick evidence', 'recall_prompt_text': 'stable tick evidence'}
        def assemble_front_prompt(self, **kwargs):
            calls.append(('front', kwargs['group_id']))
            return {'prompt_text': 'internal L1 evidence', 'recall_prompt_text': 'stable front evidence'}
    monkeypatch.setattr(plugin, '_memory_service', lambda: MemoryService())
    for group_id in ('blocked', 'other'):
        assert plugin.qqma_prompt_contributions({'task_type': 'group_proactive_topic', 'group_id': group_id}) == {'outcome': 'available', 'fragments': []}
        assert plugin.qqma_prompt_contributions({'current_speaker': {'user_id': 'u1', 'group_id': group_id}}) == {'outcome': 'available', 'fragments': []}
    assert plugin.qqma_prompt_contributions({'current_speaker': {'user_id': 'u1', 'group_id': 'private'}}) == {'outcome': 'available', 'fragments': []}
    assert plugin.qqma_prompt_contributions({'task_type': 'group_proactive_topic', 'group_id': 'enabled'})['fragments'][0]['slot'] == 'memory_tick'
    assert plugin.qqma_prompt_contributions({'current_speaker': {'user_id': 'u1', 'group_id': 'enabled'}})['fragments'][0]['slot'] == 'memory_l2_l3'
    assert calls[-2:] == [('tick', 'enabled'), ('front', 'enabled')]


def test_main_uses_declared_admitted_message_action_for_group_capture() -> None:
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    memory_source = (ROOT / 'plugins' / 'memory' / 'plugin.py').read_text(encoding='utf-8')
    assert 'def _capture_group_memory(' not in source
    assert 'memory.group_capture.v1' not in source
    assert source.count("dispatch_configured_admitted_message_observers('observed-group-message'") == 1
    assert 'from plugins.interaction_trigger' not in memory_source
    assert 'render_group_observation_text' in memory_source


if __name__ == '__main__':
    test_memory_plugin_group_capture_owns_context_and_batch_order()
    test_memory_image_capture_uses_image_plugin()
    test_configured_bridge_does_not_own_media_preparation()
    test_missing_image_plugin_does_not_block_text_capture()
    test_main_uses_declared_admitted_message_action_for_group_capture()
    test_group_memory_allows_only_inbound_image_file_paths()
    print('OK: group recent context sticker placeholders verified')
