from __future__ import annotations

from pathlib import Path
import tempfile
from unittest.mock import patch

from qq_agent_service.app import openclaw_persistent_backend as backend
from qq_agent_service.app import router
from plugins.interaction_trigger import image_sources as inbound_image_sources


def test_image_context_plugin_projection_through_runtime() -> None:
    from qqa_core.plugin_host import PluginHost, PluginManifest

    manifest = PluginManifest(name='interaction_trigger', module='plugins.interaction_trigger.plugin', factory='create_plugin', config={
        'router_capabilities': [{'name': 'image-context', 'operation': 'interaction_trigger.image_context.v1'}],
    })
    host = PluginHost([manifest])
    image = {'images': [{'url': 'https://example.invalid/image.jpg'}]}
    assert host.resolve_configured_router_capability('image-context', {'action': 'has_image', 'media': image, 'message_segments': []})['has_image'] is True
    assert host.resolve_configured_router_capability('image-context', {'action': 'has_image', 'media': {}, 'message_segments': []})['has_image'] is False
    sources = [{'index': i, 'path': f'/tmp/image-{i}.jpg', 'is_quoted_image': i == 8, 'is_forward_record_image': i == 9} for i in range(10)]
    with patch.object(router, '_resolve_router_capability', host.resolve_configured_router_capability):
        result = router._attach_image_tool_sources_to_payload({'source_facts': []}, current_text='查看', image_tool_sources=sources)
    assert len(result['source_facts']) == 10
    assert result['image_content_review_scope'] == {'current': True, 'quoted': True, 'forward_record': True}
    assert 'current_image_0' in result['current_user_message']
    assert 'quoted_image_8' in result['current_user_message']
    assert 'forward_record_image_9' in result['current_user_message']
    with patch.object(router, '_resolve_router_capability', lambda *_: None):
        assert router._attach_image_tool_sources_to_payload({'content': '查看'}, current_text='查看', image_tool_sources=sources) == {'content': '查看'}


def test_observed_image_routing_is_owned_by_interaction_trigger() -> None:
    from qqa_core.plugin_host import PluginHost, PluginManifest
    from qqa_plugin_sdk import PluginContext
    from plugins.non_at_business.runtime import orchestrate_ingress

    host = PluginHost([PluginManifest(name='interaction_trigger', module='plugins.interaction_trigger.plugin', factory='create_plugin', config={})])
    image = {'images': [{'url': 'https://example.invalid/image.jpg'}]}
    selected = []
    def dispatch(name, content, ctx):
        return host.dispatch_named_message(name, PluginContext.from_legacy(content, ctx)).to_legacy() if name == 'interaction_trigger' else None
    def selector(text, ctx):
        selected.append(text)
        return {'handled': True, 'reply': 'command'}
    ctx = {'scene': 'group', 'user_id': '123', 'self_id': '456', 'media': image, 'message_segments': [], '_plugin_dispatch_named': dispatch}
    assert orchestrate_ingress('[图片]', ctx, selector=selector) is None
    assert selected == []
    assert orchestrate_ingress('我的农场', ctx, selector=selector)['result']['reply'] == 'command'
    assert selected == ['我的农场']
    ctx['user_id'] = '456'
    assert orchestrate_ingress('[图片]', ctx, selector=selector)['result']['reply'] == 'command'
    def broken_dispatch(name, content, ctx):
        if name == 'interaction_trigger':
            raise RuntimeError('image policy unavailable')
        return None
    ctx['_plugin_dispatch_named'] = broken_dispatch
    assert orchestrate_ingress('我的农场', ctx, selector=selector)['result']['reply'] == 'command'


def test_image_source_batch_is_owned_by_interaction_trigger() -> None:
    from qqa_core.plugin_host import PluginHost, PluginManifest

    host = PluginHost([PluginManifest(name='interaction_trigger', module='plugins.interaction_trigger.plugin', factory='create_plugin', config={
        'router_capabilities': [{'name': 'image-context', 'operation': 'interaction_trigger.image_context.v1'}],
    })])
    calls = []

    def prepare(media, segments, message_id, *, image_context):
        calls.append((message_id, image_context, segments))
        return [{'path': f'/tmp/{image_context}.jpg'}], [{'image_context': image_context}]

    with patch.object(router, '_resolve_router_capability', host.resolve_configured_router_capability), patch.object(inbound_image_sources, 'prepare_inbound_image_sources', side_effect=prepare):
        current, forwarded, current_audit, forward_audit = router._prepare_image_source_batch(
            {'images': ['current']}, [{'type': 'image'}], [{'type': 'forward-image'}], 'message-1',
            image_context='quoted_message',
        )
    assert calls == [('message-1', 'quoted_message', [{'type': 'image'}]), ('message-1-forward', 'forward_record_image', [{'type': 'forward-image'}])]
    assert current[0]['path'].endswith('quoted_message.jpg')
    assert forwarded[0]['path'].endswith('forward_record_image.jpg')
    assert current_audit[0]['image_context'] == 'quoted_message'
    assert forward_audit[0]['image_context'] == 'forward_record_image'
    with patch.object(router, '_resolve_router_capability', host.resolve_configured_router_capability), patch.object(inbound_image_sources, 'prepare_inbound_image_sources', side_effect=[OSError('failed'), ([{'path': '/tmp/forward.jpg'}], [])]):
        current, forwarded, current_audit, _forward_audit = router._prepare_image_source_batch({}, [], [], 'message-2', image_context='current_user_message')
    assert current == [] and forwarded == [{'path': '/tmp/forward.jpg'}]
    assert current_audit == [{'source': 'unresolved', 'note': 'OSError'}]
    with patch.object(router, '_resolve_router_capability', return_value={'outcome': 'available', 'sources': [], 'audit': []}):
        assert router._prepare_image_source_batch({}, [], [], 'message-1', image_context='quoted_message') == ([], [], [], [])


def test_chat_image_sources_do_not_become_model_attachments() -> None:
    image = Path('/tmp/qqagent-chat-image-tool-test.jpg')
    image.write_bytes(b'fake image bytes')

    original_download = inbound_image_sources._download_inbound_image
    original_generate = router.generate_model_reply
    original_rate = router.check_rate_limit
    original_terminal_dispatch = router._dispatch_admitted_message_terminal_handlers
    captured: dict = {}

    def fake_generate(payload: dict, timeout_seconds: int) -> dict:
        captured['payload'] = payload
        captured['timeout_seconds'] = timeout_seconds
        return {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:test', 'run_id': 'test-run', 'reason': 'submitted_to_qqma_session'}

    try:
        inbound_image_sources._download_inbound_image = lambda _url, _message_id, _idx: (str(image), image.name)
        router.generate_model_reply = fake_generate
        router.check_rate_limit = lambda *args, **kwargs: True
        router._dispatch_admitted_message_terminal_handlers = lambda *_args, **_kwargs: None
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
        inbound_image_sources._download_inbound_image = original_download
        router.generate_model_reply = original_generate
        router.check_rate_limit = original_rate
        router._dispatch_admitted_message_terminal_handlers = original_terminal_dispatch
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
    original_download = inbound_image_sources._download_inbound_image

    with tempfile.TemporaryDirectory() as td:
        image_paths = []
        for index in range(11):
            image = Path(td) / f'image-{index}.jpg'
            image.write_bytes(f'image-{index}'.encode())
            image_paths.append(image)
        try:
            inbound_image_sources._download_inbound_image = lambda _url, _message_id, index: (str(image_paths[index]), image_paths[index].name)
            image_sources, _audit = inbound_image_sources.prepare_inbound_image_sources(
                {'images': [{'url': f'https://example.invalid/image-{index}.jpg'} for index in range(11)], 'audio': [], 'files': []},
                [{'type': 'image', 'data': {'url': f'https://example.invalid/image-{index}.jpg'}} for index in range(11)],
                'chat-image-tool-limit-test',
            )
        finally:
            inbound_image_sources._download_inbound_image = original_download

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


def test_direct_model_image_attachment_selection_uses_ten_image_limit() -> None:
    facts = [{'type': 'qq_chat_image_path', 'path': f'/tmp/direct-image-{index}.jpg', 'mimeType': 'image/jpeg'} for index in range(11)]
    selected = backend._image_facts_for_payload({'task_type': 'qqma_recharge_dispatch', 'source_facts': facts})
    with patch.object(backend, '_model_direct_image_bytes', side_effect=lambda path, mime: (b'image', mime, path.name)):
        attachments = backend._attachments_for_model_direct(selected)
    assert len(selected) == backend.QQMA_IMAGE_TOOL_SOURCE_LIMIT == 10
    assert len(attachments) == backend.QQMA_DIRECT_MODEL_IMAGE_ATTACHMENT_LIMIT == 10
    assert [item['fileName'] for item in attachments] == [f'direct-image-{index}.jpg' for index in range(10)]


def test_dsh_reuses_ten_canonical_direct_image_attachments() -> None:
    from bridge.adapters.dsh_client import worker_request_to_content
    facts = [{'type': 'qq_chat_image_path', 'path': f'/tmp/direct-image-{index}.jpg', 'mimeType': 'image/jpeg'} for index in range(10)]
    with patch.object(backend, '_model_direct_image_bytes', side_effect=lambda path, mime: (b'image', mime, path.name)):
        blocks = worker_request_to_content({'message': '看图', 'image_tool_sources': facts}, prepare_images=backend._attachments_for_model_direct)
    assert len(blocks) == 11
    assert [block['name'] for block in blocks[1:]] == [f'direct-image-{index}.jpg' for index in range(10)]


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


def test_quoted_image_sources_are_marked_as_reference_images() -> None:
    image = Path('/tmp/qqagent-quoted-image-tool-test.jpg')
    image.write_bytes(b'fake quoted image bytes')

    original_resolve = router._resolve_quoted_message
    original_generate = router.generate_model_reply
    original_rate = router.check_rate_limit
    original_terminal_dispatch = router._dispatch_admitted_message_terminal_handlers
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
        router._dispatch_admitted_message_terminal_handlers = lambda *_args, **_kwargs: None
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
        router._dispatch_admitted_message_terminal_handlers = original_terminal_dispatch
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

    original_download = inbound_image_sources._download_inbound_image
    original_generate = router.generate_model_reply
    original_rate = router.check_rate_limit
    original_terminal_dispatch = router._dispatch_admitted_message_terminal_handlers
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
        inbound_image_sources._download_inbound_image = fake_download
        router.generate_model_reply = fake_generate
        router.check_rate_limit = lambda *args, **kwargs: True
        router._dispatch_admitted_message_terminal_handlers = lambda *_args, **_kwargs: None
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
        inbound_image_sources._download_inbound_image = original_download
        router.generate_model_reply = original_generate
        router.check_rate_limit = original_rate
        router._dispatch_admitted_message_terminal_handlers = original_terminal_dispatch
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




if __name__ == '__main__':
    test_image_context_plugin_projection_through_runtime()
    test_observed_image_routing_is_owned_by_interaction_trigger()
    test_image_source_batch_is_owned_by_interaction_trigger()
    test_chat_image_sources_do_not_become_model_attachments()
    test_regular_chat_image_sources_forward_up_to_ten_paths()
    test_direct_model_image_attachment_selection_remains_limited_to_four()
    test_regular_worker_request_forwards_ten_image_tool_sources()
    test_quoted_image_sources_are_marked_as_reference_images()
    test_qq_sticker_image_segments_are_forwarded_to_qqma_image_tool()
    test_worker_request_keeps_image_paths_as_source_facts_only()
    print('OK: chat image tool path verified')
