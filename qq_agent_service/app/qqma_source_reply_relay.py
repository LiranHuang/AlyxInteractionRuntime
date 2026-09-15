from __future__ import annotations

import json
import urllib.request
from typing import Any

from qq_agent_service.app.config_service import get_active_chat_agent_id


def _normalized_payload(body: dict[str, Any]) -> dict[str, Any]:
    session_key = str(body.get('session_key') or body.get('sessionKey') or '').strip()
    text = str(body.get('text') or body.get('message') or '').strip()
    if not session_key.startswith(f'agent:{get_active_chat_agent_id()}:'):
        raise ValueError('invalid_qqma_session_key')
    if not text or len(text) > 5000:
        raise ValueError('invalid_source_reply_text')
    return {
        'session_key': session_key,
        'text': text,
        'timestamp_ms': int(body.get('timestamp_ms') or body.get('timestampMs') or 0),
        'run_id': str(body.get('run_id') or body.get('runId') or '').strip()[:200],
        'tool_call_id': str(body.get('tool_call_id') or body.get('toolCallId') or '').strip()[:200],
        'idempotency_key': str(body.get('idempotency_key') or body.get('idempotencyKey') or '').strip()[:300],
    }


def forward_source_reply_event(body: dict[str, Any], worker_url: str) -> dict[str, Any]:
    payload = _normalized_payload(body)
    target = f"{str(worker_url or '').rstrip('/')}/source-reply-event"
    if not target.startswith('http://127.0.0.1:'):
        raise ValueError('worker_url_must_be_loopback')
    request = urllib.request.Request(
        target,
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={'Content-Type': 'application/json; charset=utf-8'},
        method='POST',
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        result = json.loads(response.read().decode('utf-8', errors='replace'))
    if not isinstance(result, dict) or result.get('ok') is not True:
        raise RuntimeError('worker_rejected_source_reply_event')
    return result
