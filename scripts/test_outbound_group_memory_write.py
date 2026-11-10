from pathlib import Path
import tempfile

from alyx_interaction_runtime.app import outbound_service as outbound


class FakeSnowluma:
    def __init__(self, ok=True):
        self.ok = ok
        self.provider_id = 'snowluma'
        self.client = self
        self.group_calls = []
        self.private_calls = []

    def perform_action(self, action, *, target_id, message=None, segments=None, **_kwargs):
        if action == 'send_group_text':
            return self.send_group_msg(target_id, message)
        if action == 'send_group_segments':
            return self.send_group_segments(target_id, segments)
        if action == 'send_private_text':
            return self.send_private_msg(target_id, message)
        if action == 'send_private_segments':
            return self.send_private_segments(target_id, segments)
        raise AssertionError(f'unexpected action: {action}')

    def send_group_msg(self, group_id, message):
        self.group_calls.append(('text', group_id, message))
        return {'ok': self.ok, 'status_code': 200 if self.ok else 500, 'body': {'retcode': 0 if self.ok else 1, 'status': 'ok' if self.ok else 'failed', 'data': {'message_id': 4242}}}

    def send_group_segments(self, group_id, segments):
        self.group_calls.append(('segments', group_id, segments))
        return {'ok': self.ok, 'status_code': 200 if self.ok else 500, 'body': {'retcode': 0 if self.ok else 1, 'status': 'ok' if self.ok else 'failed', 'data': {'message_id': 4343}}}

    def send_private_msg(self, user_id, message):
        self.private_calls.append(('text', user_id, message))
        return {'ok': self.ok, 'status_code': 200 if self.ok else 500, 'body': {'retcode': 0 if self.ok else 1, 'status': 'ok' if self.ok else 'failed'}}

    def send_private_segments(self, user_id, segments):
        self.private_calls.append(('segments', user_id, segments))
        return {'ok': self.ok, 'status_code': 200 if self.ok else 500, 'body': {'retcode': 0 if self.ok else 1, 'status': 'ok' if self.ok else 'failed'}}


def _with_patches(fake, fn):
    calls = []
    old_runtime = outbound.active_qq_adapter_runtime
    old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
    old_emit = outbound.emit_plugin_event
    try:
        with tempfile.TemporaryDirectory() as td:
            outbound.active_qq_adapter_runtime = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.emit_plugin_event = lambda event_type, payload: calls.append((event_type, payload)) or []
            result = fn()
            return result, calls
    finally:
        outbound.active_qq_adapter_runtime = old_runtime
        outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        outbound.emit_plugin_event = old_emit


def test_successful_group_text_emits_plugin_owned_memory_event():
    fake = FakeSnowluma(ok=True)
    result, calls = _with_patches(fake, lambda: outbound.send_group_text('111840729', '功勋余额不足喵，解锁本轮 5 次对话需要1功勋。', source='router_reply'))
    assert result['success'] is True
    assert len(calls) == 1
    event_type, payload = calls[0]
    assert event_type == 'air.outbound_delivered.v1'
    delivery_id = payload.pop('delivery_id', '')
    assert delivery_id and isinstance(delivery_id, str)
    assert payload == {
        'scene': 'group', 'group_id': '111840729', 'user_id': '2267236706',
        'text': '功勋余额不足喵，解锁本轮 5 次对话需要1功勋。', 'message_id': '4242',
        'display_name': 'Alyx', 'sender_card': 'Alyx', 'nickname': 'Alyx', 'source': 'router_reply',
    }


def test_failed_group_text_emits_no_plugin_event():
    fake = FakeSnowluma(ok=False)
    result, calls = _with_patches(fake, lambda: outbound.send_group_text('111840729', '发送失败不应写入', source='router_reply'))
    assert result['success'] is False
    assert calls == []


def test_private_text_emits_private_plugin_event():
    fake = FakeSnowluma(ok=True)
    result, calls = _with_patches(fake, lambda: outbound.send_private_text('534612161', '私聊不写群记忆', source='ironblood_arsenal_user_notice'))
    assert result['success'] is True
    assert calls == [('air.outbound_delivered.v1', {
        'scene': 'private', 'group_id': '', 'user_id': '534612161', 'text': '私聊不写群记忆',
        'message_id': '', 'source': 'ironblood_arsenal_user_notice',
    })]


def test_private_text_forwards_declared_plugin_metadata():
    fake = FakeSnowluma(ok=True)
    metadata = {'memory': {'instruction_interaction': True}}
    result, calls = _with_patches(fake, lambda: outbound.send_private_text(
        '534612161',
        '军火库订单状态',
        source='ironblood_arsenal_user_notice',
        context={'plugin_event_metadata': metadata},
    ))
    assert result['success'] is True
    assert calls[0][1]['plugin_metadata'] == metadata


def test_memory_plugin_interprets_only_its_metadata_namespace():
    import plugins.memory.plugin as memory_module

    calls = []
    original = memory_module.record_user_recent_context
    memory_module.record_user_recent_context = lambda *args, **kwargs: calls.append(kwargs) or True
    try:
        plugin = memory_module.MemoryPlugin()
        base = {
            'scene': 'private', 'group_id': '', 'user_id': '534612161',
            'text': '军火库订单状态', 'message_id': 'm1',
            'source': 'ironblood_arsenal_user_notice',
        }
        assert plugin.record_outbound_context(base) is True
        assert plugin.record_outbound_context({
            **base,
            'message_id': 'm2',
            'plugin_metadata': {'memory': {'instruction_interaction': True}},
        }) is True
    finally:
        memory_module.record_user_recent_context = original
    assert [call['instruction_interaction'] for call in calls] == [False, True]


def test_arsenal_declares_instruction_memory_metadata():
    from plugins.arsenal.runtime import _instruction_notice_context

    assert _instruction_notice_context(order_id='order-1') == {
        'order_id': 'order-1',
        'plugin_event_metadata': {'memory': {'instruction_interaction': True}},
    }


def test_successful_group_segments_text_emits_plugin_owned_memory_event():
    fake = FakeSnowluma(ok=True)
    segments = [
        {'type': 'at', 'data': {'qq': '3034130255'}},
        {'type': 'text', 'data': {'text': ' '}},
        {'type': 'text', 'data': {'text': '哼，谁坏了，刚才又没 @我。'}},
        {'type': 'image', 'data': {'file': 'file:///tmp/cat.png'}},
    ]
    result, calls = _with_patches(fake, lambda: outbound.send_group_segments(
        '111840729',
        segments,
        source='air_task:test',
        context={'session_id': 's1', 'output_id': 'o1'},
    ))
    assert result['success'] is True
    assert len(calls) == 1
    event_type, payload = calls[0]
    assert event_type == 'air.outbound_delivered.v1'
    assert payload['scene'] == 'group' and payload['text'] == '哼，谁坏了，刚才又没 @我。'
    assert payload['message_id'] == '4343'


if __name__ == '__main__':
    test_successful_group_text_emits_plugin_owned_memory_event()
    test_failed_group_text_emits_no_plugin_event()
    test_private_text_emits_private_plugin_event()
    test_private_text_forwards_declared_plugin_metadata()
    test_memory_plugin_interprets_only_its_metadata_namespace()
    test_arsenal_declares_instruction_memory_metadata()
    test_successful_group_segments_text_emits_plugin_owned_memory_event()
    print('OK: outbound replies emit plugin-owned memory events')
