"""Stateless authenticated client for the one AIR MCP process boundary."""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any


class AirMcpToolRejected(RuntimeError):
    """The AIR process answered and rejected the tool before task creation."""


def _endpoint() -> str:
    configured = os.environ.get('AIR_MCP_URL', '').strip()
    if configured:
        return configured
    port = int(os.environ.get('ALYX_MCP_PORT', '18911'))
    return f'http://127.0.0.1:{port}/mcp'


def call_tool(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    timeout_seconds: int = 12,
) -> dict[str, Any]:
    """Call one stateless MCP tool without retaining task or session state."""
    token = os.environ.get('ALYX_MCP_TOKEN', '').strip()
    if len(token) < 24:
        raise RuntimeError('AIR MCP token is not configured')
    request = urllib.request.Request(
        _endpoint(),
        data=json.dumps({
            'jsonrpc': '2.0',
            'id': 1,
            'method': 'tools/call',
            'params': {'name': str(tool_name), 'arguments': dict(arguments)},
        }, ensure_ascii=False).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json, text/event-stream',
            'Content-Type': 'application/json',
            'MCP-Protocol-Version': '2025-06-18',
        },
        method='POST',
    )
    with urllib.request.urlopen(request, timeout=max(1, int(timeout_seconds))) as response:
        envelope = json.loads(response.read().decode('utf-8'))
    if not isinstance(envelope, dict) or envelope.get('error') or not isinstance(envelope.get('result'), dict):
        message = str(((envelope or {}).get('error') or {}).get('message') or 'invalid response') if isinstance(envelope, dict) else 'invalid response'
        raise RuntimeError(f'AIR MCP tool failed: {message[:240]}')
    result = envelope['result']
    if result.get('isError') is True or result.get('is_error') is True:
        content = result.get('content') if isinstance(result.get('content'), list) else []
        detail = next((
            str(item.get('text') or '').strip()
            for item in content
            if isinstance(item, dict) and item.get('type') == 'text'
        ), '')
        raise AirMcpToolRejected(
            f"AIR MCP tool rejected the request{f': {detail[:240]}' if detail else ''}",
        )
    structured = result.get('structuredContent') or result.get('structured_content')
    if isinstance(structured, dict):
        return structured
    content = result.get('content') if isinstance(result.get('content'), list) else []
    text = next((item.get('text') for item in content if isinstance(item, dict) and item.get('type') == 'text'), '')
    parsed = json.loads(text) if isinstance(text, str) and text else None
    if not isinstance(parsed, dict):
        raise RuntimeError('AIR MCP tool result is invalid')
    return parsed


def submit_model_task(
    payload: dict[str, Any],
    *,
    account_id: str,
    session_id: str,
    scene: str,
    user_id: str,
    message_id: str,
    group_id: str = '',
    timeout_seconds: int = 12,
) -> dict[str, Any]:
    """Submit one model task through AIR MCP using its active account identity."""
    normalized_account_id = str(account_id or '').strip()
    if not normalized_account_id:
        status = call_tool('air.runtime_status', {}, timeout_seconds=timeout_seconds)
        normalized_account_id = str(status.get('account_id') or '').strip()
        if not normalized_account_id or status.get('account_ready') is not True:
            raise RuntimeError('AIR MCP account identity is not ready')
    arguments = {
        'account_id': normalized_account_id,
        'session_id': str(session_id),
        'scene': str(scene),
        'user_id': str(user_id),
        'group_id': str(group_id),
        'message_id': str(message_id),
        'payload': dict(payload),
    }
    last_error: Exception | None = None
    for _ in range(2):
        try:
            return call_tool('air.task.submit', arguments, timeout_seconds=timeout_seconds)
        except AirMcpToolRejected:
            # A structured tool rejection is a completed server response. It is
            # not an ambiguous transport loss and replay cannot make it safer.
            raise
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f'AIR MCP task submission failed: {last_error}') from last_error
