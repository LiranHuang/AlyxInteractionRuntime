from __future__ import annotations

import http.client
import hashlib
import ipaddress
import base64
import binascii
import json
import os
import re
import subprocess
import uuid


class DshProtocolError(RuntimeError):
    pass


class DshSubmissionUncertain(RuntimeError):
    """A submit may have been accepted; callers must not submit it again."""

    error_type = 'dsh_submission_unconfirmed'

    def __init__(self, session_key: str, request_id: str):
        super().__init__('DSH submission outcome is unconfirmed')
        self.session_key = session_key
        self.candidate_run_id = request_id


def _credential_from_windows_user_environment(name: str) -> str:
    """Read a named user secret without persisting it in the WSL service unit."""
    if os.name == 'nt' or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name):
        return ''
    executable = 'powershell.exe'
    mounted_windows_powershell = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
    if os.path.exists(mounted_windows_powershell):
        executable = mounted_windows_powershell
    command = f"[Console]::Out.Write([Environment]::GetEnvironmentVariable('{name}', [EnvironmentVariableTarget]::User))"
    try:
        result = subprocess.run(
            [executable, '-NoProfile', '-NonInteractive', '-Command', command],
            check=False,
            capture_output=True,
            text=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ''
    if result.returncode != 0 or not isinstance(result.stdout, bytes):
        return ''
    try:
        return result.stdout.decode('ascii').strip()
    except UnicodeDecodeError:
        return ''


def worker_request_to_content(request: dict, *, prepare_images=None) -> list[dict]:
    """Convert the already-assembled AIR prompt and direct attachments to DSH blocks."""
    if not isinstance(request, dict):
        raise ValueError('invalid AIR worker request')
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
    """Use one account-scoped AIR credential; never use a DSH owner token."""

    def __init__(self, host: str, port: int, authority: str, account: str, credential: str, *, timeout: float = 20):
        if not host or not authority or not account or not isinstance(credential, str) or not re.fullmatch(r'[A-Za-z0-9_-]{32,}', credential) or not 0 < int(port) < 65536:
            raise ValueError('invalid DSH connection configuration')
        self._host, self._port, self._authority = host, int(port), authority
        self._account, self._credential, self._timeout = account, credential, timeout

    def _connection(self):
        return http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)

    @classmethod
    def from_config(cls, config: dict) -> tuple['DshClient', str]:
        """Resolve the per-instance account and credential without persisting secrets."""
        profile = config.get('dsh') if isinstance(config, dict) else None
        if not isinstance(profile, dict):
            raise ValueError('DSH account configuration is required')
        account = profile.get('account')
        credential_env = profile.get('credential_env')
        host = profile.get('host')
        authority = profile.get('authority')
        port = profile.get('port')
        bridge_enabled = profile.get('wsl_bridge') is True
        try:
            bridge_host = ipaddress.ip_address(host) if isinstance(host, str) else None
        except ValueError:
            bridge_host = None
        allowed_host = host in {'127.0.0.1', 'localhost', 'host.docker.internal'} or (bridge_enabled and isinstance(bridge_host, ipaddress.IPv4Address) and bridge_host.is_private)
        if not allowed_host or not isinstance(account, str) or not account.strip() or not isinstance(credential_env, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', credential_env):
            raise ValueError('invalid DSH account configuration')
        credential = os.environ.get(credential_env, '')
        if not credential and profile.get('windows_user_credential') is True:
            credential = _credential_from_windows_user_environment(credential_env)
        return cls(host, port, authority, account, credential), account

    def submit_worker_request(self, account: str, request: dict, *, prepare_images=None) -> dict:
        """Submit one AIR request and return the existing asynchronous worker receipt."""
        if not isinstance(request, dict) or request.get('submit_only') is not True:
            raise DshProtocolError('DSH synchronous worker requests are not supported yet')
        session_key = request.get('session_key')
        seed = request.get('idempotency_key') or request.get('trace_id')
        if account != self._account or not all(isinstance(value, str) and value.strip() for value in (account, session_key, seed)):
            raise ValueError('AIR account, session and stable request identity are required')
        identity = 'qqagent-' + hashlib.sha256(seed.encode('utf-8')).hexdigest()[:32] if request.get('idempotency_key') else seed
        extra = request.get('extra_system_prompt', '')
        if not isinstance(extra, str) or len(extra) > 200_000:
            raise ValueError('invalid AIR system prompt')
        payload = {
            'account': account,
            'sessionId': session_key,
            'requestId': identity,
            'content': worker_request_to_content(request, prepare_images=prepare_images),
            'extraSystemPrompt': extra,
            'taskType': str(request.get('task_type') or 'chat'),
        }
        try:
            value = self.call('air.session.submit', payload)
        except (OSError, http.client.HTTPException) as submit_error:
            # A lost response does not prove that DSH rejected the request.
            # Restore the AIR correlation only when this exact identity has a
            # durable acceptance record; an unknown or failed lookup stays uncertain.
            try:
                status = self.request_status(account, session_key, identity)
            except Exception as status_error:
                raise DshSubmissionUncertain(session_key, identity) from status_error
            if status.get('state') not in {'queued', 'claimed', 'terminal'}:
                raise DshSubmissionUncertain(session_key, identity) from submit_error
            return {'ok': True, 'run_id': identity, 'reply_suppressed': True, 'backend_used': 'dsh',
                    'session_key': session_key, 'submit_receipt_recovered': True,
                    'profile': {'dsh_request_evidence': status['state']}}
        if value.get('accepted') is not True:
            raise DshProtocolError('DSH did not accept the AIR request')
        return {'ok': True, 'run_id': identity, 'reply_suppressed': True, 'backend_used': 'dsh', 'session_key': session_key}

    def completed_turns(self, account: str, session_key: str, after_seq: int, active_run_ids: list[str]) -> list[dict]:
        """Read completed DSH turns without advancing AIR's delivery cursor."""
        if account != self._account or not isinstance(session_key, str) or not session_key.strip():
            raise ValueError('invalid AIR session binding')
        if type(after_seq) is not int or not 0 <= after_seq <= 2**53 - 1:
            raise ValueError('invalid DSH event cursor')
        if not isinstance(active_run_ids, list) or any(not isinstance(value, str) or not value for value in active_run_ids):
            raise ValueError('invalid AIR active runs')
        if not active_run_ids:
            return []
        value = self.call('air.session.outputs', {'account': account, 'sessionId': session_key, 'afterSeq': after_seq, 'activeRequestIds': active_run_ids})
        raw = value.get('outputs')
        if not isinstance(raw, list):
            raise DshProtocolError('invalid DSH turn outputs')
        active = set(active_run_ids)
        result = []
        previous = after_seq
        for item in raw:
            if not isinstance(item, dict):
                raise DshProtocolError('invalid DSH turn output')
            seq, timestamp, ids = item.get('seq'), item.get('timestampMs'), item.get('requestIds')
            if type(seq) is not int or seq <= previous or type(timestamp) is not int or timestamp <= 0 or not isinstance(ids, list) or any(not isinstance(x, str) or not x for x in ids):
                raise DshProtocolError('invalid DSH turn metadata')
            if not isinstance(item.get('id'), str) or not item['id'] or not isinstance(item.get('status'), str) or not isinstance(item.get('text'), str):
                raise DshProtocolError('invalid DSH turn data')
            previous = seq
            matching = list(dict.fromkeys(x for x in ids if x in active))
            if matching:
                result.append({'id': item['id'], 'seq': seq, 'timestamp_ms': timestamp, 'run_ids': matching, 'request_ids': list(dict.fromkeys(ids)), 'status': item['status'], 'text': item['text']})
        return result

    def request_status(self, account: str, session_key: str, run_id: str) -> dict:
        """Read durable request evidence; a claimed event does not prove liveness."""
        if account != self._account or not all(isinstance(x, str) and x.strip() for x in (session_key, run_id)):
            raise ValueError('invalid AIR request identity')
        value = self.call('air.session.requestStatus', {'account': account, 'sessionId': session_key, 'requestId': run_id})
        state = value.get('state')
        if state not in {'unknown', 'queued', 'claimed', 'canceled', 'terminal'}:
            raise DshProtocolError('invalid DSH request status')
        if state != 'unknown' and (type(value.get('seq')) is not int or value['seq'] < 0):
            raise DshProtocolError('invalid DSH request status sequence')
        if state == 'terminal' and not isinstance(value.get('reason'), str):
            raise DshProtocolError('invalid DSH terminal reason')
        return value

    def cancel_request(self, account: str, session_key: str, run_id: str) -> dict:
        if account != self._account or not all(isinstance(x, str) and x.strip() for x in (session_key, run_id)):
            raise ValueError('invalid AIR request identity')
        value = self.call('air.session.cancelRequest', {'account': account, 'sessionId': session_key, 'requestId': run_id})
        if value.get('state') not in {'canceled_queued', 'cancel_requested', 'terminal', 'canceled', 'unknown'}:
            raise DshProtocolError('invalid DSH cancellation result')
        return value

    def call(self, method: str, payload: dict) -> dict:
        if method not in {'air.session.submit', 'air.session.outputs', 'air.session.requestStatus', 'air.session.cancelRequest'} or not isinstance(payload, dict) or payload.get('account') != self._account:
            raise ValueError('unsupported DSH RPC')
        rpc_id = str(uuid.uuid4())
        body = json.dumps({'type': 'client-request', 'rpcId': rpc_id, 'method': method, 'payload': payload}, ensure_ascii=False).encode('utf-8')
        connection = self._connection()
        try:
            connection.request('POST', '/air/v1/session', body=body, headers={
                'Host': self._authority, 'X-Air-Account': self._account,
                'Authorization': 'Bearer ' + self._credential, 'Content-Type': 'application/json',
            })
            response = connection.getresponse()
            raw = response.read(2_000_001)
            if response.status != 200:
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
