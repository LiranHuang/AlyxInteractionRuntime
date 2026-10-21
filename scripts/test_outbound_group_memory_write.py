from pathlib import Path
import tempfile

from qq_agent_service.app import outbound_service as outbound


class FakeSnowluma:
    def __init__(self, ok=True):
        self.ok = ok
        self.group_calls = []
        self.private_calls = []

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
    old_client = outbound.get_snowluma_client
    old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
    old_append = outbound.group_memory.append_group_memory
    try:
        with tempfile.TemporaryDirectory() as td:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.group_memory.append_group_memory = lambda *args, **kwargs: calls.append((args, kwargs)) or True
            result = fn()
            return result, calls
    finally:
        outbound.get_snowluma_client = old_client
        outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        outbound.group_memory.append_group_memory = old_append


def test_successful_group_text_is_written_to_group_memory():
    fake = FakeSnowluma(ok=True)
    result, calls = _with_patches(fake, lambda: outbound.send_group_text('111840729', '功勋余额不足喵，解锁本轮 5 次对话需要1功勋。', source='router_reply'))
    assert result['success'] is True
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[:3] == ('111840729', '2267236706', '功勋余额不足喵，解锁本轮 5 次对话需要1功勋。')
    assert kwargs['sender_card'] == 'Alyx'
    assert kwargs['display_name'] == 'Alyx'
    assert kwargs['nickname'] == 'Alyx'
    assert kwargs['source'] == 'group_bot_reply'
    assert kwargs['message_id'] == '4242'
    assert kwargs['confidence'] == 1.0


def test_failed_group_text_is_not_written_to_group_memory():
    fake = FakeSnowluma(ok=False)
    result, calls = _with_patches(fake, lambda: outbound.send_group_text('111840729', '发送失败不应写入', source='router_reply'))
    assert result['success'] is False
    assert calls == []


def test_private_text_is_not_written_to_group_memory():
    fake = FakeSnowluma(ok=True)
    result, calls = _with_patches(fake, lambda: outbound.send_private_text('534612161', '私聊不写群记忆', source='router_reply'))
    assert result['success'] is True
    assert calls == []


def test_successful_group_segments_text_is_written_to_group_memory():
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
        source='qqma_session_mirror',
        context={'session_id': 's1', 'output_id': 'o1'},
    ))
    assert result['success'] is True
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[:3] == ('111840729', '2267236706', '哼，谁坏了，刚才又没 @我。')
    assert kwargs['message_id'] == '4343'


if __name__ == '__main__':
    test_successful_group_text_is_written_to_group_memory()
    test_failed_group_text_is_not_written_to_group_memory()
    test_private_text_is_not_written_to_group_memory()
    test_successful_group_segments_text_is_written_to_group_memory()
    print('OK: outbound group replies are written to group memory')
