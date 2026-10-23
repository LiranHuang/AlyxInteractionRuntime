from __future__ import annotations

from pathlib import Path
import tempfile
from unittest.mock import patch

from qq_agent_service.app import openclaw_persistent_backend as backend
from qq_agent_service.app import router


def test_chat_image_sources_do_not_become_model_attachments() -> None:
    image = Path('/tmp/qqagent-chat-image-tool-test.jpg')
    image.write_bytes(b'fake image bytes')

    original_download = router._download_inbound_image
    original_generate = router.generate_model_reply
    original_rate = router.check_rate_limit
    original_passthrough = router.ironblood_arsenal.is_passthrough_chat
    captured: dict = {}

    def fake_generate(payload: dict, timeout_seconds: int) -> dict:
        captured['payload'] = payload
        captured['timeout_seconds'] = timeout_seconds
        return {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:test', 'run_id': 'test-run', 'reason': 'submitted_to_qqma_session'}

    try:
        router._download_inbound_image = lambda _url, _message_id, _idx: (str(image), image.name)
        router.generate_model_reply = fake_generate
        router.check_rate_limit = lambda *args, **kwargs: True
        router.ironblood_arsenal.is_passthrough_chat = lambda _user_id: True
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
        router.ironblood_arsenal.is_passthrough_chat = original_passthrough
        image.unlink(missing_ok=True)

    assert reply == '__NO_REPLY__'
    payload = captured['payload']
    assert 'attachments' not in payload
    image_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert len(image_facts) == 1
    assert image_facts[0]['path'].endswith('qqagent-chat-image-tool-test.jpg')
    assert image_facts[0]['image_context'] == 'current_user_message'
    assert image_facts[0]['is_quoted_image'] is False
    assert payload['image_content_review_required'] is True
    assert payload['image_content_review_scope'] == {'current': True, 'quoted': False, 'forward_record': False}
    assert '图片内容审核要求' not in payload['current_user_message']
    assert '广告诈骗' not in payload['current_user_message']
    assert '用户自己发送了图片' in payload['current_user_message']
    assert '不要要求用户重发' in payload['current_user_message']
    assert '请调用 image 工具读取这些本地图片路径' in payload['current_user_message']
    assert any(e.get('event_type') == 'image_tool_source_collected' for e in events)
    assert any(e.get('event_type') == 'persistent_direct_dispatch' and e.get('payload', {}).get('image_source_count') == 1 for e in events)


def test_regular_chat_image_sources_forward_up_to_ten_paths() -> None:
    original_download = router._download_inbound_image

    with tempfile.TemporaryDirectory() as td:
        image_paths = []
        for index in range(11):
            image = Path(td) / f'image-{index}.jpg'
            image.write_bytes(f'image-{index}'.encode())
            image_paths.append(image)
        try:
            router._download_inbound_image = lambda _url, _message_id, index: (str(image_paths[index]), image_paths[index].name)
            image_sources, _audit = router._prepare_image_tool_sources(
                {'images': [{'url': f'https://example.invalid/image-{index}.jpg'} for index in range(11)], 'audio': [], 'files': []},
                [{'type': 'image', 'data': {'url': f'https://example.invalid/image-{index}.jpg'}} for index in range(11)],
                'chat-image-tool-limit-test',
            )
        finally:
            router._download_inbound_image = original_download

    payload = router._attach_image_tool_sources_to_payload(
        {'source_facts': []},
        current_text='把这些图都看一下',
        image_tool_sources=image_sources,
    )
    image_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert len(image_facts) == router.QQMA_IMAGE_TOOL_SOURCE_LIMIT == 10
    assert [item['index'] for item in image_facts] == list(range(10))
    assert 'current_image_9:' in payload['current_user_message']
    assert 'current_image_10:' not in payload['current_user_message']


def test_direct_model_image_attachment_selection_remains_limited_to_four() -> None:
    with tempfile.TemporaryDirectory() as td:
        facts = []
        for index in range(11):
            image = Path(td) / f'direct-image-{index}.jpg'
            image.write_bytes(f'direct-image-{index}'.encode())
            facts.append({'type': 'qq_chat_image_path', 'path': str(image), 'mimeType': 'image/jpeg'})
        selected = backend._image_facts_for_payload({'task_type': 'qqma_recharge_dispatch', 'source_facts': facts})
        attachments = backend._attachments_for_model_direct(selected)

    assert len(selected) == backend.QQMA_IMAGE_TOOL_SOURCE_LIMIT == 10
    assert len(attachments) == backend.QQMA_DIRECT_MODEL_IMAGE_ATTACHMENT_LIMIT == 4
    assert [item['fileName'] for item in attachments] == [f'direct-image-{index}.jpg' for index in range(4)]


def test_regular_worker_request_forwards_ten_image_tool_sources() -> None:
    facts = [{'type': 'qq_chat_image_path', 'path': f'/tmp/tool-image-{index}.jpg'} for index in range(11)]
    request = backend._build_worker_request(
        {'task_type': 'chat', 'current_user_message': '看图', 'source_facts': facts},
        45,
        'agent:qqmanageragent:test',
        False,
        'test',
        {'timeout_seconds': 45},
    )

    assert request['image_input_mode'] == 'image_tool'
    assert len(request['image_tool_sources']) == backend.QQMA_IMAGE_TOOL_SOURCE_LIMIT == 10
    assert [item['path'] for item in request['image_tool_sources']] == [f'/tmp/tool-image-{index}.jpg' for index in range(10)]


def test_l1_image_recall_does_not_reduce_current_image_tool_sources_to_four() -> None:
    current_facts = [
        {'type': 'qq_chat_image_path', 'path': f'/tmp/current-image-{index}.jpg'}
        for index in range(11)
    ]

    class FakeMemoryService:
        def assemble_front_prompt(self, **_kwargs):
            return {
                'prompt_text': '记忆上下文',
                'front_prompt': {
                    'l1_injected_message_refs': {},
                    'l1_image_source_facts': [
                        {'type': 'qq_chat_image_path', 'path': '/tmp/recalled-image.jpg'},
                    ],
                },
                'l2_query_rewrite': {},
            }

    payload = {
        'task_type': 'chat',
        'current_user_message': '把当前这些图都看一下',
        'source_facts': current_facts,
        'current_speaker': {'user_id': 'image-limit-test-user', 'group_id': 'image-limit-test-group'},
        'group': {'group_id': 'image-limit-test-group'},
    }
    with patch('qq_agent_service.app.openclaw_persistent_backend.MemoryService', FakeMemoryService):
        request = backend._build_worker_request(
            payload,
            45,
            'agent:qqmanageragent:image-limit-memory-test',
            False,
            'test',
            {'timeout_seconds': 45},
        )

    assert request['image_input_mode'] == 'image_tool'
    assert len(request['image_tool_sources']) == backend.QQMA_IMAGE_TOOL_SOURCE_LIMIT == 10
    assert [item['path'] for item in request['image_tool_sources']] == [
        f'/tmp/current-image-{index}.jpg' for index in range(10)
    ]
    assert '/tmp/recalled-image.jpg' not in [item['path'] for item in request['image_tool_sources']]


def test_quoted_image_sources_are_marked_as_reference_images() -> None:
    image = Path('/tmp/qqagent-quoted-image-tool-test.jpg')
    image.write_bytes(b'fake quoted image bytes')

    original_resolve = router._resolve_quoted_message
    original_generate = router.generate_model_reply
    original_rate = router.check_rate_limit
    original_passthrough = router.ironblood_arsenal.is_passthrough_chat
    captured: dict = {}

    def fake_generate(payload: dict, timeout_seconds: int) -> dict:
        captured['payload'] = payload
        captured['timeout_seconds'] = timeout_seconds
        return {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:test', 'run_id': 'test-run', 'reason': 'submitted_to_qqma_session'}

    quoted = {
        'quoted_message_id': '9988',
        'text': '',
        'user_id': '2267236706',
        'nickname': 'Alyx',
        'sender_card': 'Alyx',
        'image_count': 1,
    }
    quoted_source = {
        'type': 'qq_chat_image_path',
        'index': 0,
        'path': str(image),
        'name': image.name,
        'mime_type': 'image/jpeg',
        'source': 'local_path',
        'image_context': 'quoted_message',
        'is_quoted_image': True,
    }

    try:
        router._resolve_quoted_message = lambda _segments, _message_id: (quoted, [quoted_source], [{'source': 'local_path', 'name': image.name, 'mime_type': 'image/jpeg', 'image_context': 'quoted_message', 'is_quoted_image': True}])
        router.generate_model_reply = fake_generate
        router.check_rate_limit = lambda *args, **kwargs: True
        router.ironblood_arsenal.is_passthrough_chat = lambda _user_id: True
        reply, events = router.handle_message(
            'private',
            '534612161',
            '',
            '评价一下引用图',
            message_id='quoted-image-tool-test',
            media={'images': [], 'audio': [], 'files': []},
            message_segments=[{'type': 'reply', 'data': {'id': '9988'}}, {'type': 'text', 'data': {'text': '评价一下引用图'}}],
            display_name='LeonYellow',
            nickname='LeonYellow',
        )
    finally:
        router._resolve_quoted_message = original_resolve
        router.generate_model_reply = original_generate
        router.check_rate_limit = original_rate
        router.ironblood_arsenal.is_passthrough_chat = original_passthrough
        image.unlink(missing_ok=True)

    assert reply == '__NO_REPLY__'
    payload = captured['payload']
    image_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert len(image_facts) == 1
    assert image_facts[0]['path'].endswith('qqagent-quoted-image-tool-test.jpg')
    assert image_facts[0]['image_context'] == 'quoted_message'
    assert image_facts[0]['is_quoted_image'] is True
    assert payload['image_tool_required'] is False
    assert payload['quoted_image_tool_available'] is True
    assert payload['image_content_review_required'] is True
    assert payload['image_content_review_scope'] == {'current': False, 'quoted': True, 'forward_record': False}
    assert '图片内容审核要求' not in payload['current_user_message']
    assert '引用内容中包含图片' in payload['current_user_message']
    assert '不是当前用户自己新发送的图片' in payload['current_user_message']
    assert '用户自己发送了图片' not in payload['current_user_message']
    assert any(e.get('event_type') == 'quoted_message_resolved' and e.get('payload', {}).get('quoted_image_source_count') == 1 for e in events)


def test_qq_sticker_image_segments_are_forwarded_to_qqma_image_tool() -> None:
    image = Path('/tmp/qqagent-sticker-image-tool-test.jpg')
    image.write_bytes(b'fake sticker bytes')

    original_download = router._download_inbound_image
    original_generate = router.generate_model_reply
    original_rate = router.check_rate_limit
    original_passthrough = router.ironblood_arsenal.is_passthrough_chat
    captured: dict = {}
    download_calls: list[str] = []

    def fake_download(url: str, message_id: str, idx: int) -> tuple[str, str]:
        download_calls.append(url)
        return str(image), image.name

    def fake_generate(payload: dict, timeout_seconds: int) -> dict:
        captured['payload'] = payload
        captured['timeout_seconds'] = timeout_seconds
        return {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:test', 'run_id': 'test-run', 'reason': 'submitted_to_qqma_session'}

    try:
        router._download_inbound_image = fake_download
        router.generate_model_reply = fake_generate
        router.check_rate_limit = lambda *args, **kwargs: True
        router.ironblood_arsenal.is_passthrough_chat = lambda _user_id: True
        reply, events = router.handle_message(
            'private',
            '534612161',
            '',
            '看看这个表情',
            message_id='sticker-image-tool-test',
            media={'images': [{'url': 'https://example.invalid/sticker.jpg', 'summary': '[动画表情]', 'emoji_id': '123', 'emoji_package_id': '456', 'key': 'mface-key'}], 'audio': [], 'files': []},
            message_segments=[{'type': 'text', 'data': {'text': '看看这个表情'}}, {'type': 'image', 'data': {'url': 'https://example.invalid/sticker.jpg', 'summary': '[动画表情]', 'emoji_id': '123', 'emoji_package_id': '456', 'key': 'mface-key'}}],
            display_name='LeonYellow',
            nickname='LeonYellow',
        )
    finally:
        router._download_inbound_image = original_download
        router.generate_model_reply = original_generate
        router.check_rate_limit = original_rate
        router.ironblood_arsenal.is_passthrough_chat = original_passthrough
        image.unlink(missing_ok=True)

    assert reply == '__NO_REPLY__'
    assert download_calls == ['https://example.invalid/sticker.jpg']
    payload = captured['payload']
    assert [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert '用户自己发送了图片' in payload['current_user_message']
    collected = [e for e in events if e.get('event_type') == 'image_tool_source_collected']
    assert collected
    assert collected[-1]['payload']['image_source_count'] == 1
    assert collected[-1]['payload']['items'][0]['source'] == 'downloaded_url'


def test_worker_request_keeps_image_paths_as_source_facts_only() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '看图',
        'content': '看图',
        'current_speaker': {'user_id': '534612161'},
        'source_facts': [{'type': 'qq_chat_image_path', 'path': '/tmp/a.jpg', 'name': 'a.jpg'}],
        'knowledge_context': [],
    }
    req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    system_prompt = backend._extra_system_prompt_for_payload(payload)
    assert 'attachments' not in req
    assert req['source_facts'][0]['path'] == '/tmp/a.jpg'
    assert 'source_reply_delivery_mode' not in req
    assert 'extra_system_prompt' not in req
    assert system_prompt == ''
    assert 'QQMA image content moderation requirement' not in system_prompt
    assert 'MUST use the image tool' not in system_prompt
    assert '【QQMA运行提示】' not in req['message']


def test_observed_non_at_image_without_text_ignores_image_branch() -> None:
    original_submit = router._submit_observed_non_at_to_qqma
    called: dict = {'count': 0}

    def fake_submit(**kwargs):
        called['count'] += 1
        return [{'event_type': 'observed_non_at_qqma_submitted', 'payload': {'message_id': kwargs.get('message_id', '')}}]

    try:
        router._submit_observed_non_at_to_qqma = fake_submit
        reply, events = router.handle_message(
            'group',
            '534612161',
            '111840729',
            '',
            message_id='observed-image-sample-bypass-test',
            raw_text='[图片]'
            ,media={'images': [{'url': 'https://example.invalid/obs.jpg'}], 'audio': [], 'files': []},
            message_segments=[{'type': 'image', 'data': {'url': 'https://example.invalid/obs.jpg'}}],
            observed_non_at=True,
            sender_card='LeonYellow',
            nickname='LeonYellow',
            display_name='LeonYellow',
        )
    finally:
        router._submit_observed_non_at_to_qqma = original_submit

    assert reply == '__NO_REPLY__'
    assert called['count'] == 0
    assert any(e.get('event_type') == 'observed_non_at_skipped_empty' for e in events)
    assert not any(e.get('event_type') == 'observed_non_at_image_listening_path_archived' for e in events)


if __name__ == '__main__':
    test_chat_image_sources_do_not_become_model_attachments()
    test_regular_chat_image_sources_forward_up_to_ten_paths()
    test_direct_model_image_attachment_selection_remains_limited_to_four()
    test_regular_worker_request_forwards_ten_image_tool_sources()
    test_l1_image_recall_does_not_reduce_current_image_tool_sources_to_four()
    test_quoted_image_sources_are_marked_as_reference_images()
    test_qq_sticker_image_segments_are_forwarded_to_qqma_image_tool()
    test_worker_request_keeps_image_paths_as_source_facts_only()
    test_observed_non_at_image_without_text_ignores_image_branch()
    print('OK: chat image tool path verified')
