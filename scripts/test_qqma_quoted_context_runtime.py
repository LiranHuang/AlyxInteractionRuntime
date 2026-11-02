from alyx_interaction_runtime.app import openclaw_persistent_backend as backend
from alyx_interaction_runtime.app import router


def test_reply_context_preserves_id_sender_and_body_in_worker_payload():
    quoted = {
        'quoted_message_id': '12345',
        'user_id': '9988',
        'nickname': 'Quoted User',
        'text': '原始引用正文',
        'image_count': 0,
    }
    _prompt, context = router._build_quoted_context_views(quoted)
    payload = {'current_user_message': '请解释', 'quoted_context': context}
    request = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})

    assert request['quoted_context']['quoted_message_id'] == '12345'
    assert request['quoted_context']['user_id'] == '9988'
    assert request['quoted_context']['sender'] == 'Quoted User'
    assert request['quoted_context']['text'] == '原始引用正文'


def test_message_without_reply_omits_quote_context_from_worker_payload():
    request = backend._build_worker_request(
        {'current_user_message': '普通消息'},
        45,
        'agent:qqmanageragent:test',
        False,
        'test',
        {'timeout_seconds': 45},
    )
    assert 'quoted_context' not in request


def test_inline_reply_segment_preserves_sender_and_text():
    quoted, _attachments, _audit = router._resolve_quoted_message(
        [{'type': 'reply', 'data': {'id': '12345', 'qq': '9988', 'text': '原始引用正文'}}],
        'current-1',
    )
    assert quoted is not None
    assert quoted['quoted_message_id'] == '12345'
    assert quoted['user_id'] == '9988'
    assert quoted['text'] == '原始引用正文'
