#!/usr/bin/env python3
from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata, normalize_outbound_reply
from qq_agent_service.app import outbound_service as outbound


def test_runtime_reply_passthrough_keeps_qqma_output_intact():
    raw = (
        '# 标题 **不要清理**\n'
        'MEDIA:/home/leon/OpenClawWorkspaces/QQManagerAgent/test_cat1.jpg\n'
        '/home/leon/normal-path.txt\n'
        + '长文本' * 3000
    )
    result = normalize_outbound_reply(raw)
    assert result['no_reply'] is False
    reply = result['reply']
    assert '# 标题 **不要清理**' in reply
    assert 'MEDIA:/home/leon/OpenClawWorkspaces/QQManagerAgent/test_cat1.jpg' in reply
    assert '/home/leon/normal-path.txt' in reply
    assert len(reply) == len(raw.strip())
    assert result['segments'] == [reply]
    assert outbound._prepare_text(raw, 'test_normal_outbound') == raw.strip()


def test_runtime_reply_passthrough_only_unwraps_shell_and_silence():
    assert normalize_outbound_reply('{"reply":"hello", "safety":"ok"}')['reply'] == 'hello'
    assert normalize_outbound_reply('NO_REPLY')['no_reply'] is True


def test_audio_reply_keeps_ordered_media_directives_and_preserves_metadata():
    raw = (
        '{"user_id":"534612161","message_id":"1105",'
        '"reply":"这段文字不得继续发送\\nMEDIA:/tmp/preview.png\\nAUDIO:/tmp/voice.wav",'
        '"reason":"voice generated"}'
    )
    normalized = normalize_model_reply_with_metadata(raw)
    assert normalized['reply'] == 'MEDIA:/tmp/preview.png\nAUDIO:/tmp/voice.wav'
    assert normalized['metadata']['user_id'] == '534612161'
    assert normalized['metadata']['message_id'] == '1105'
    assert normalized['metadata']['reason'] == 'voice generated'

    outbound = normalize_outbound_reply(raw)
    assert outbound['reply'] == 'MEDIA:/tmp/preview.png\nAUDIO:/tmp/voice.wav'
    assert outbound['segments'] == ['MEDIA:/tmp/preview.png\nAUDIO:/tmp/voice.wav']
    assert outbound['no_reply'] is False


def test_all_text_outbound_entrypoints_suppress_silence_tokens():
    transport_calls = []
    old_transport = outbound._outbound_message_transport
    old_group_access = outbound.group_message_access_decision
    try:
        outbound._outbound_message_transport = lambda *_args, **_kwargs: transport_calls.append((_args, _kwargs))
        outbound.group_message_access_decision = lambda _group_id: (True, '')
        results = [
            outbound.send_group_reply(
                '111840729',
                'NO_REPLY',
                source='test_silence_boundary',
                context={
                    'qqma_reply': True,
                    'speaker_user_id': '534612161',
                    'affinity_change': {'updated': True, 'delta': 1, 'trust_delta': 0, 'chapter_progress_delta': 0},
                },
            ),
            outbound.send_group_text('111840729', '__NO_REPLY__', source='test_silence_boundary'),
            outbound.send_private_reply(
                '534612161',
                '{"reply":"NO_REPLY"}',
                source='test_silence_boundary',
                context={
                    'qqma_reply': True,
                    'affinity_change': {'updated': True, 'delta': 1, 'trust_delta': 0, 'chapter_progress_delta': 0},
                },
            ),
            outbound.send_private_text('534612161', 'NO_REPLY', source='test_silence_boundary'),
        ]
    finally:
        outbound._outbound_message_transport = old_transport
        outbound.group_message_access_decision = old_group_access

    assert transport_calls == []
    assert all(result.get('skipped') is True for result in results)
    assert all(result.get('reason') == 'empty' for result in results)


if __name__ == '__main__':
    test_runtime_reply_passthrough_keeps_qqma_output_intact()
    test_runtime_reply_passthrough_only_unwraps_shell_and_silence()
    test_audio_reply_keeps_only_audio_directives_and_preserves_metadata()
    test_all_text_outbound_entrypoints_suppress_silence_tokens()
    print('OK: QQA reply passthrough verified')
