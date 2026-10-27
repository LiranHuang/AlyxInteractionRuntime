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
    captured = []

    def fake_urlopen(request, timeout):
        captured.append({
            'url': request.full_url,
            'payload': json.loads(request.data.decode('utf-8')),
            'timeout': timeout,
        })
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
        compose_result = forward_source_reply_event(payload, 'http://worker:18916')
    assert result['ok'] is True
    assert compose_result['ok'] is True
    assert captured == [
        {
            'url': 'http://127.0.0.1:18916/source-reply-event',
            'payload': payload,
            'timeout': 3,
        },
        {
            'url': 'http://worker:18916/source-reply-event',
            'payload': payload,
            'timeout': 3,
        },
    ]

    rejected_worker_urls = [
        'https://worker:18916',
        'http://worker',
        'http://worker:18917',
        'http://worker.evil:18916',
        'http://localhost:18916',
        'http://[::1]:18916',
        'http://127.0.0.1.evil:18916',
        'http://127.0.0.1@evil:18916',
        'http://worker:18916/other',
        'http://worker:18916?target=other',
        'http://worker:18916#other',
    ]
    with mock.patch('urllib.request.urlopen') as blocked_urlopen:
        for worker_url in rejected_worker_urls:
            try:
                forward_source_reply_event(payload, worker_url)
            except ValueError as exc:
                assert str(exc) == 'worker_url_not_allowed'
            else:
                raise AssertionError(f'unsafe worker URL accepted: {worker_url}')
        blocked_urlopen.assert_not_called()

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

    print(json.dumps({'ok': True, 'proxy_urls': [item['url'] for item in captured]}, ensure_ascii=False))


if __name__ == '__main__':
    main()
