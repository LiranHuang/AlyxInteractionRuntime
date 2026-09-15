from __future__ import annotations

import io
import json
from unittest import mock

from qq_agent_service.app.qqma_source_reply_relay import forward_source_reply_event


class _Response:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode('utf-8')

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return self._body


def main() -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured['url'] = request.full_url
        captured['payload'] = json.loads(request.data.decode('utf-8'))
        captured['timeout'] = timeout
        return _Response({'ok': True, 'duplicate': False})

    payload = {
        'session_key': 'agent:qqmanageragent:conv:test',
        'text': '短回复喵。',
        'timestamp_ms': 1234,
        'run_id': 'run-1',
        'tool_call_id': 'call-1',
        'idempotency_key': 'reply-1',
    }
    with mock.patch('urllib.request.urlopen', side_effect=fake_urlopen):
        result = forward_source_reply_event(payload, 'http://127.0.0.1:18916')
    assert result['ok'] is True
    assert captured == {
        'url': 'http://127.0.0.1:18916/source-reply-event',
        'payload': payload,
        'timeout': 3,
    }

    for invalid in [
        {**payload, 'session_key': 'agent:main:conv:test'},
        {**payload, 'text': ''},
        {**payload, 'text': 'x' * 5001},
    ]:
        try:
            forward_source_reply_event(invalid, 'http://127.0.0.1:18916')
        except ValueError:
            pass
        else:
            raise AssertionError(f'invalid payload accepted: {invalid.keys()}')

    print(json.dumps({'ok': True, 'proxy_url': captured['url']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
