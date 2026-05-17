from qq_agent_service.app import model_backend
from qq_agent_service.app.openclaw_persistent_backend import NoAssistantReplyError


def test_no_assistant_reply_is_suppressed_with_relay_metadata():
    original = model_backend.generate_reply_via_persistent_session
    payload = {
        'session_key': 'agent:qqmanageragent:conv:test',
        'worker_url': 'http://127.0.0.1:18916',
        'latest_assistant_timestamp': 1234567890,
        'error_type': 'no_assistant_reply',
    }
    try:
        def fake_generate(_payload, _timeout_seconds):
            raise NoAssistantReplyError(payload)
        model_backend.generate_reply_via_persistent_session = fake_generate
        result = model_backend.generate_reply({'task_type': 'chat'}, 1)
    finally:
        model_backend.generate_reply_via_persistent_session = original

    assert result['reply'] == ''
    assert result['reply_suppressed'] is True
    assert result['reason'] == 'no_assistant_reply'
    assert result['deferred_relay']['session_key'] == 'agent:qqmanageragent:conv:test'
    assert '我想了一下但还没想好' not in str(result)


if __name__ == '__main__':
    test_no_assistant_reply_is_suppressed_with_relay_metadata()
    print('OK: QQMA timeout fallback suppression verified')
