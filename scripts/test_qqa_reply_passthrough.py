#!/usr/bin/env python3
from qq_agent_service.app.reply_normalizer import normalize_outbound_reply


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


def test_runtime_reply_passthrough_only_unwraps_shell_and_silence():
    assert normalize_outbound_reply('{"reply":"hello", "safety":"ok"}')['reply'] == 'hello'
    assert normalize_outbound_reply('NO_REPLY')['no_reply'] is True


if __name__ == '__main__':
    test_runtime_reply_passthrough_keeps_qqma_output_intact()
    test_runtime_reply_passthrough_only_unwraps_shell_and_silence()
    print('OK: QQA reply passthrough verified')
