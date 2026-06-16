from __future__ import annotations

from pathlib import Path

from qq_agent_service.app import router


def test_text_plain_file_sources_are_attached_to_qqma_payload() -> None:
    text_file = Path('/tmp/qqagent-text-file-source-test.txt')
    text_file.write_text('【steam wotb汇率及毛利】\n菲律宾 91.7¥\n中国 113.0¥\n', encoding='utf-8')

    original_generate = router.generate_model_reply
    original_rate = router.check_rate_limit
    original_passthrough = router.ironblood_arsenal.is_passthrough_chat
    captured: dict = {}

    def fake_generate(payload: dict, timeout_seconds: int) -> dict:
        captured['payload'] = payload
        captured['timeout_seconds'] = timeout_seconds
        return {
            'reply_suppressed': True,
            'session_key': 'agent:qqmanageragent:test',
            'run_id': 'test-run',
            'reason': 'submitted_to_qqma_session',
        }

    try:
        router.generate_model_reply = fake_generate
        router.check_rate_limit = lambda *args, **kwargs: True
        router.ironblood_arsenal.is_passthrough_chat = lambda _user_id: True
        reply, events = router.handle_message(
            'private',
            '534612161',
            '',
            '修复无法处理信息的bug',
            message_id='text-file-source-test',
            media={'images': [], 'audio': [], 'files': [{'path': str(text_file), 'name': text_file.name, 'mime_type': 'text/plain'}]},
            message_segments=[{'type': 'file', 'data': {'path': str(text_file), 'name': text_file.name, 'mime_type': 'text/plain'}}],
            display_name='LeonYellow',
            nickname='LeonYellow',
        )
    finally:
        router.generate_model_reply = original_generate
        router.check_rate_limit = original_rate
        router.ironblood_arsenal.is_passthrough_chat = original_passthrough
        text_file.unlink(missing_ok=True)

    assert reply == '__NO_REPLY__'
    payload = captured['payload']
    text_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_text_file']
    assert len(text_facts) == 1
    assert text_facts[0]['name'] == 'qqagent-text-file-source-test.txt'
    assert '菲律宾 91.7¥' in text_facts[0]['text']
    assert '文本文件附件' in payload['current_user_message']
    assert '不要说无法处理附件' in payload['current_user_message']
    assert any(
        e.get('event_type') == 'text_file_source_collected'
        and e.get('payload', {}).get('text_file_source_count') == 1
        for e in events
    )


if __name__ == '__main__':
    test_text_plain_file_sources_are_attached_to_qqma_payload()
    print('OK: text file attachment context verified')
