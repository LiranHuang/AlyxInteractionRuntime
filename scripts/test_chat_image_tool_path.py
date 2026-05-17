from __future__ import annotations

from pathlib import Path

from qq_agent_service.app import openclaw_persistent_backend as backend
from qq_agent_service.app import router


def test_chat_image_sources_do_not_become_model_attachments() -> None:
    image = Path('/tmp/qqagent-chat-image-tool-test.jpg')
    image.write_bytes(b'fake image bytes')

    original_download = router._download_inbound_image
    original_generate = router.generate_model_reply
    original_rate = router.check_rate_limit
    captured: dict = {}

    def fake_generate(payload: dict, timeout_seconds: int) -> dict:
        captured['payload'] = payload
        captured['timeout_seconds'] = timeout_seconds
        return {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:test', 'run_id': 'test-run', 'reason': 'submitted_to_qqma_session'}

    try:
        router._download_inbound_image = lambda _url, _message_id, _idx: (str(image), image.name)
        router.generate_model_reply = fake_generate
        router.check_rate_limit = lambda *args, **kwargs: True
        reply, events = router.handle_message(
            'private',
            '534612161',
            '',
            '宝宝好好回一下哦',
            message_id='chat-image-tool-test',
            media={'images': [{'url': 'https://example.invalid/image.jpg'}], 'audio': [], 'files': []},
            message_segments=[{'type': 'text', 'data': {'text': '宝宝好好回一下哦'}}, {'type': 'image', 'data': {'url': 'https://example.invalid/image.jpg'}}],
            display_name='LeonYellow',
            nickname='LeonYellow',
        )
    finally:
        router._download_inbound_image = original_download
        router.generate_model_reply = original_generate
        router.check_rate_limit = original_rate
        image.unlink(missing_ok=True)

    assert reply == '__NO_REPLY__'
    payload = captured['payload']
    assert 'attachments' not in payload
    image_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert len(image_facts) == 1
    assert image_facts[0]['path'].endswith('qqagent-chat-image-tool-test.jpg')
    assert '调用 image 工具读取这些本地图片路径' in payload['current_user_message']
    assert any(e.get('event_type') == 'image_tool_source_collected' for e in events)
    assert any(e.get('event_type') == 'persistent_direct_dispatch' and e.get('payload', {}).get('image_source_count') == 1 for e in events)


def test_worker_request_keeps_image_paths_as_source_facts_only() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '看图',
        'content': '看图',
        'current_speaker': {'user_id': '534612161'},
        'source_facts': [{'type': 'qq_chat_image_path', 'path': '/tmp/a.jpg', 'name': 'a.jpg'}],
        'memory': {'persona_context': ''},
        'knowledge_context': [],
    }
    req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    system_prompt = backend._extra_system_prompt_for_payload(payload)
    assert 'attachments' not in req
    assert req['source_facts'][0]['path'] == '/tmp/a.jpg'
    assert 'MUST use the image tool' in system_prompt


if __name__ == '__main__':
    test_chat_image_sources_do_not_become_model_attachments()
    test_worker_request_keeps_image_paths_as_source_facts_only()
    print('OK: chat image tool path verified')
