from __future__ import annotations

import http.client
import base64
import binascii
import json
import threading
import uuid
from http.cookies import SimpleCookie
from urllib.parse import urlencode


class DshProtocolError(RuntimeError):
    pass


def worker_request_to_content(request: dict, *, prepare_images=None) -> list[dict]:
    """Convert the already-assembled AIR prompt and direct attachments to DSH blocks."""
    if not isinstance(request, dict):
        raise ValueError('invalid AIR worker request')
    if str(request.get('extra_system_prompt') or '').strip():
        raise ValueError('DSH system prompt injection is not configured')
    message = request.get('message')
    if not isinstance(message, str) or not message.strip():
        raise ValueError('AIR worker message is empty')
    attachments = request.get('attachments') or []
    sources = request.get('image_tool_sources') or []
    if sources:
        if not isinstance(sources, list) or attachments or not callable(prepare_images):
            raise ValueError('AIR image sources require direct attachment preparation')
        attachments = prepare_images(sources)
        if not isinstance(attachments, list) or len(attachments) != len(sources):
            raise ValueError('AIR image preparation was incomplete')
    if not isinstance(attachments, list) or len(attachments) > 10:
        raise ValueError('invalid AIR image attachments')
    blocks = [{'type': 'text', 'text': message}]
    for item in attachments:
        if not isinstance(item, dict) or item.get('type') != 'image':
            raise ValueError('unsupported AIR attachment')
        mime = item.get('mimeType')
        content = item.get('content')
        if mime not in {'image/png', 'image/jpeg', 'image/webp', 'image/gif'} or not isinstance(content, str):
            raise ValueError('unsupported AIR image')
        try:
            if not base64.b64decode(content, validate=True):
                raise ValueError('empty AIR image')
        except (ValueError, binascii.Error) as exc:
            raise ValueError('invalid AIR image data') from exc
        block = {'type': 'image', 'mediaType': mime, 'data': content}
        if isinstance(item.get('fileName'), str) and item['fileName']:
            block['name'] = item['fileName']
        blocks.append(block)
    return blocks


class DshClient:
    """Use DSH's process token to establish its native in-memory API peer."""

    def __init__(self, host: str, port: int, authority: str, launch_token: str, *, timeout: float = 20):
        if not host or not authority or not launch_token or not 0 < int(port) < 65536:
            raise ValueError('invalid DSH connection configuration')
        self._host, self._port, self._authority = host, int(port), authority
        self._token, self._timeout = launch_token, timeout
        self._cookie = ''
        self._auth_lock = threading.Lock()

    def _connection(self):
        return http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)

    def _authenticate(self):
        with self._auth_lock:
            if self._cookie:
                return self._cookie
            connection = self._connection()
            try:
                path = '/connect?' + urlencode({'token': self._token, 'interactions': 'none'})
                connection.request('GET', path, headers={'Host': self._authority})
                response = connection.getresponse()
                raw_cookie = response.getheader('Set-Cookie', '')
                response.read()
                if response.status != 302 or not raw_cookie:
                    raise DshProtocolError(f'DSH authentication rejected: HTTP {response.status}')
                parsed = SimpleCookie()
                parsed.load(raw_cookie)
                if len(parsed) != 1:
                    raise DshProtocolError('DSH authentication returned an invalid cookie')
                item = next(iter(parsed.values()))
                self._cookie = f'{item.key}={item.value}'
                return self._cookie
            finally:
                connection.close()

    def submit_worker_request(self, account: str, request: dict, *, prepare_images=None) -> dict:
        """Submit one AIR request and return the existing asynchronous worker receipt."""
        if not isinstance(request, dict) or request.get('submit_only') is not True:
            raise DshProtocolError('DSH synchronous worker requests are not supported yet')
        session_key = request.get('session_key')
        identity = request.get('idempotency_key') or request.get('trace_id')
        if not all(isinstance(value, str) and value.strip() for value in (account, session_key, identity)):
            raise ValueError('AIR account, session and stable request identity are required')
        value = self.call('air.session.submit', {
            'account': account,
            'sessionId': session_key,
            'requestId': identity,
            'content': worker_request_to_content(request, prepare_images=prepare_images),
        })
        if value.get('accepted') is not True:
            raise DshProtocolError('DSH did not accept the AIR request')
        return {'ok': True, 'run_id': identity, 'reply_suppressed': True, 'backend_used': 'dsh', 'session_key': session_key}

    def call(self, method: str, payload: dict) -> dict:
        if method not in {'air.session.submit', 'air.session.outputs'} or not isinstance(payload, dict):
            raise ValueError('unsupported DSH RPC')
        rpc_id = str(uuid.uuid4())
        body = json.dumps({'type': 'client-request', 'rpcId': rpc_id, 'method': method, 'payload': payload}, ensure_ascii=False).encode('utf-8')
        cookie = self._authenticate()
        connection = self._connection()
        try:
            connection.request('POST', '/api/' + method, body=body, headers={
                'Host': self._authority, 'Cookie': cookie, 'Content-Type': 'application/json',
            })
            response = connection.getresponse()
            raw = response.read(2_000_001)
            if response.status != 200:
                if response.status == 401:
                    with self._auth_lock:
                        if self._cookie == cookie:
                            self._cookie = ''
                raise DshProtocolError(f'DSH RPC rejected: HTTP {response.status}')
            if len(raw) > 2_000_000:
                raise DshProtocolError('DSH RPC response too large')
            try:
                envelope = json.loads(raw)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise DshProtocolError('invalid DSH RPC response') from exc
            if not isinstance(envelope, dict) or envelope.get('type') != 'server-response' or envelope.get('rpcId') != rpc_id:
                raise DshProtocolError('invalid DSH RPC response identity')
            result = envelope.get('result')
            if not isinstance(result, dict) or result.get('ok') is not True:
                raise DshProtocolError('DSH RPC returned an error')
            value = result.get('value')
            if not isinstance(value, dict):
                raise DshProtocolError('invalid DSH RPC result')
            return value
        finally:
            connection.close()
