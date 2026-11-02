from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from app.adapters.qqbot_adapter import (
    load_qqbot_adapter_config,
    native_identity,
)


WINDOWS_PATH_RE = re.compile(r'^([A-Za-z]):[\\/](.+)$')


def _wsl_media_path(value: Any) -> str:
    raw = str(value or '').strip().replace('file://', '', 1) if str(value or '').startswith('file://') else str(value or '').strip()
    match = WINDOWS_PATH_RE.match(raw)
    if not match:
        return raw
    drive = match.group(1).lower()
    suffix = match.group(2).replace('\\', '/')
    return f'/mnt/{drive}/{suffix}'


def _segment_text(segments: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        kind = str(segment.get('type') or '').strip().lower()
        data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
        if kind == 'text':
            parts.append(str(data.get('text') or ''))
        elif kind == 'at':
            native = native_identity('user', data.get('qq'))
            if native:
                parts.append(f'<@{native}>')
        elif kind in {'image', 'mface', 'marketface', 'market_face'}:
            path = _wsl_media_path(data.get('file') or data.get('url'))
            if path:
                parts.append(f'<qqimg>{path}</qqimg>')
        elif kind in {'record', 'voice', 'audio'}:
            path = _wsl_media_path(data.get('file') or data.get('url'))
            if path:
                parts.append(f'<qqvoice>{path}</qqvoice>')
        elif kind == 'video':
            path = _wsl_media_path(data.get('file') or data.get('url'))
            if path:
                parts.append(f'<qqvideo>{path}</qqvideo>')
        elif kind == 'file':
            path = _wsl_media_path(data.get('file') or data.get('url'))
            if path:
                parts.append(f'<qqfile>{path}</qqfile>')
    return ''.join(parts).strip()


def _outbound_payload(segments: list[dict[str, Any]]) -> dict[str, Any]:
    images: list[str] = []
    has_other_media = False
    content_parts: list[str] = []
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        kind = str(segment.get('type') or '').strip().lower()
        data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
        if kind == 'text':
            content_parts.append(str(data.get('text') or ''))
        elif kind == 'at':
            native = native_identity('user', data.get('qq'))
            if native:
                content_parts.append(f'<@{native}>')
        elif kind in {'image', 'mface', 'marketface', 'market_face'}:
            path = _wsl_media_path(data.get('file') or data.get('url'))
            if path:
                images.append(path)
        elif kind in {'record', 'voice', 'audio', 'video', 'file'}:
            has_other_media = True

    if len(images) == 1 and not has_other_media:
        return {
            'content': ''.join(content_parts).strip(),
            'media': {'kind': 'image', 'source': images[0]},
        }
    return {'text': _segment_text(segments)}


class QQBotTransport:
    name = 'qqbot'

    @staticmethod
    def _config() -> tuple[dict[str, Any], dict[str, Any], str]:
        cfg = load_qqbot_adapter_config()
        outbound = cfg.get('outbound') if isinstance(cfg.get('outbound'), dict) else {}
        token = str(((cfg.get('inbound') or {}) if isinstance(cfg.get('inbound'), dict) else {}).get('token') or '').strip()
        return cfg, outbound, token

    def _post_route(self, url: str, payload: dict[str, Any], *, timeout_seconds: int) -> dict[str, Any]:
        cfg, _outbound, token = self._config()
        if not url or not token:
            return {'ok': False, 'status_code': 0, 'body': {}, 'error': 'qqbot_action_unconfigured', 'duration_ms': 0}
        started = time.time()
        request = urllib.request.Request(
            url,
            data=json.dumps({'account_id': str(cfg.get('account_id') or 'default'), **payload}, ensure_ascii=False).encode('utf-8'),
            method='POST',
            headers={'content-type': 'application/json', 'x-alyx-token': token},
        )
        try:
            with urllib.request.urlopen(request, timeout=max(1, int(timeout_seconds or 45))) as response:
                status_code = int(response.status or 200)
                body = json.loads(response.read().decode('utf-8') or '{}')
            ok = bool(body.get('ok')) and 200 <= status_code < 300
            return {
                'ok': ok,
                'status_code': status_code,
                'body': body.get('data') if isinstance(body.get('data'), dict) else body,
                'error': '' if ok else str(body.get('error') or 'qqbot_action_failed'),
                'duration_ms': int((time.time() - started) * 1000),
                'transport': 'qqbot',
            }
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode('utf-8', errors='ignore')[:500]
            except Exception:
                detail = ''
            return {'ok': False, 'status_code': int(exc.code or 0), 'body': {}, 'error': detail or 'qqbot_http_error', 'duration_ms': int((time.time() - started) * 1000), 'transport': 'qqbot'}
        except Exception as exc:
            return {'ok': False, 'status_code': 0, 'body': {}, 'error': exc.__class__.__name__, 'message': str(exc)[:300], 'duration_ms': int((time.time() - started) * 1000), 'transport': 'qqbot'}

    def _action(self, action: str, target_id: Any, *, is_group: bool, **fields: Any) -> dict[str, Any]:
        cfg, outbound, _token = self._config()
        native = native_identity('group' if is_group else 'user', target_id)
        action_url = str(outbound.get('action_url') or '').strip()
        if not action_url:
            action_url = str(outbound.get('url') or '').replace('/outbound', '/action').strip()
        if not native:
            return {'ok': False, 'status_code': 0, 'body': {}, 'error': 'qqbot_target_unconfigured', 'duration_ms': 0, 'transport': 'qqbot'}
        return self._post_route(
            action_url,
            {
                'action': str(action or ''),
                'target': f"qqbot:{'group' if is_group else 'c2c'}:{native}",
                **fields,
            },
            timeout_seconds=max(1, int(outbound.get('timeout_seconds') or 45)),
        )

    def _send(self, target_id: Any, outbound_payload: dict[str, Any], *, is_group: bool, reply_to_id: str = '') -> dict[str, Any]:
        cfg, outbound, token = self._config()
        url = str(outbound.get('url') or '').strip()
        native = native_identity('group' if is_group else 'user', target_id)
        if not url or not token or not native:
            return {'ok': False, 'status_code': 0, 'body': {}, 'error': 'qqbot_target_unconfigured', 'duration_ms': 0}
        target = f"qqbot:{'group' if is_group else 'c2c'}:{native}"
        payload = {
            'account_id': str(cfg.get('account_id') or 'default'),
            'target': target,
            'reply_to_id': str(reply_to_id or ''),
            **outbound_payload,
        }
        started = time.time()
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
            method='POST',
            headers={'content-type': 'application/json', 'x-alyx-token': token},
        )
        try:
            with urllib.request.urlopen(request, timeout=max(1, int(outbound.get('timeout_seconds') or 45))) as response:
                status_code = int(response.status or 200)
                body = json.loads(response.read().decode('utf-8') or '{}')
            ok = bool(body.get('ok')) and 200 <= status_code < 300
            message_id = str(body.get('message_id') or '')
            return {
                'ok': ok,
                'status_code': status_code,
                'body': {
                    'status': 'ok' if ok else 'failed',
                    'retcode': 0 if ok else -1,
                    'data': {'message_id': message_id},
                    'message_id': message_id,
                    'transport': 'qqbot',
                },
                'error': '' if ok else str(body.get('error') or 'qqbot_send_failed'),
                'duration_ms': int((time.time() - started) * 1000),
            }
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode('utf-8', errors='ignore')[:500]
            except Exception:
                detail = ''
            return {'ok': False, 'status_code': int(exc.code or 0), 'body': {}, 'error': detail or 'qqbot_http_error', 'duration_ms': int((time.time() - started) * 1000)}
        except Exception as exc:
            return {'ok': False, 'status_code': 0, 'body': {}, 'error': exc.__class__.__name__, 'message': str(exc)[:300], 'duration_ms': int((time.time() - started) * 1000)}

    def send_group_msg(self, group_id: Any, message: str, *, reply_to_id: str = '') -> dict[str, Any]:
        return self._send(group_id, {'text': str(message or '')}, is_group=True, reply_to_id=reply_to_id)

    def send_private_msg(self, user_id: Any, message: str, *, reply_to_id: str = '') -> dict[str, Any]:
        return self._send(user_id, {'text': str(message or '')}, is_group=False, reply_to_id=reply_to_id)

    def send_group_segments(self, group_id: Any, segments: list[dict[str, Any]], *, reply_to_id: str = '') -> dict[str, Any]:
        return self._send(group_id, _outbound_payload(segments), is_group=True, reply_to_id=reply_to_id)

    def send_private_segments(self, user_id: Any, segments: list[dict[str, Any]], *, reply_to_id: str = '') -> dict[str, Any]:
        return self._send(user_id, _outbound_payload(segments), is_group=False, reply_to_id=reply_to_id)

    def upload_private_file(self, user_id: Any, file_ref: str, name: str = '') -> dict[str, Any]:
        path = _wsl_media_path(file_ref)
        return self._send(user_id, {'text': f'<qqfile>{path}</qqfile>'}, is_group=False)

    def send_private_forward_msg(self, user_id: Any, messages: list[dict[str, Any]]) -> dict[str, Any]:
        # Official QQBot has no OneBot forward-card primitive. Preserve the
        # feature content as ordinary text rather than failing the plugin.
        texts: list[str] = []
        for node in messages or []:
            data = node.get('data') if isinstance(node, dict) and isinstance(node.get('data'), dict) else {}
            value = data.get('content')
            if isinstance(value, str) and value.strip():
                texts.append(value.strip())
        return self._send(user_id, {'text': '\n\n'.join(texts)}, is_group=False)

    def delete_msg(self, message_id: Any, *, group_id: Any = '', user_id: Any = '') -> dict[str, Any]:
        if str(group_id or '').strip():
            return self._action('recall_message', group_id, is_group=True, message_id=str(message_id or ''))
        if str(user_id or '').strip():
            return self._action('recall_message', user_id, is_group=False, message_id=str(message_id or ''))
        return {'ok': False, 'status_code': 0, 'body': {}, 'error': 'qqbot_recall_target_required', 'duration_ms': 0, 'transport': 'qqbot'}

    def set_group_ban(self, group_id: Any, user_id: Any, duration_seconds: int) -> dict[str, Any]:
        member_openid = native_identity('user', user_id)
        if not member_openid:
            return {'ok': False, 'status_code': 0, 'body': {}, 'error': 'qqbot_user_unconfigured', 'duration_ms': 0, 'transport': 'qqbot'}
        return self._action(
            'set_group_mute', group_id, is_group=True,
            member_openid=member_openid,
            duration_seconds=max(0, int(duration_seconds or 0)),
        )

    def set_input_status(self, user_id: Any, event_type: int = 1, *, reply_to_id: str = '') -> dict[str, Any]:
        if int(event_type or 0) != 1:
            return {'ok': False, 'status_code': 0, 'body': {}, 'error': 'qqbot_input_status_type_unsupported', 'duration_ms': 0, 'transport': 'qqbot'}
        return self._action('input_notify', user_id, is_group=False, reply_to_id=str(reply_to_id or ''), duration_seconds=60)

    def get_group_info(self, group_id: Any) -> dict[str, Any]:
        return self._action('get_group_info', group_id, is_group=True)

    def get_bot_state(self, group_id: Any) -> dict[str, Any]:
        return self._action('get_bot_state', group_id, is_group=True)

    def get_group_mute_state(self, group_id: Any) -> dict[str, Any]:
        return self._action('get_group_mute_state', group_id, is_group=True)

    def get_group_join_requests(self, group_id: Any, *, cursor: str = '', limit: int = 20) -> dict[str, Any]:
        return self._action('list_join_requests', group_id, is_group=True, cursor=str(cursor or ''), limit=max(1, min(100, int(limit or 20))))

    def set_group_add_request(
        self,
        group_id: Any,
        user_id: Any,
        join_request_id: str,
        *,
        approve: bool = True,
        reason: str = '',
        add_to_member_blacklist: bool = False,
    ) -> dict[str, Any]:
        member_openid = native_identity('user', user_id)
        if not member_openid:
            return {'ok': False, 'status_code': 0, 'body': {}, 'error': 'qqbot_user_unconfigured', 'duration_ms': 0, 'transport': 'qqbot'}
        return self._action(
            'review_join_request', group_id, is_group=True,
            member_openid=member_openid,
            join_request_id=str(join_request_id or ''),
            approve=bool(approve),
            reject_reason=str(reason or ''),
            add_to_member_blacklist=bool(add_to_member_blacklist),
        )


_QQBOT_TRANSPORT = QQBotTransport()


def message_transport(target_id: Any, *, is_group: bool, snowluma_client: Any = None, transport: str = 'snowluma') -> tuple[str, Any]:
    if str(transport or '').strip().lower() == 'qqbot':
        return 'qqbot', _QQBOT_TRANSPORT
    if snowluma_client is None:
        from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
        snowluma_client = get_snowluma_client()
    runtime_getter = getattr(snowluma_client, 'effective_runtime', None)
    runtime = str(runtime_getter() if callable(runtime_getter) else 'snowluma').strip().lower()
    return ('snowluma' if runtime != 'qqbot' else 'qqbot'), snowluma_client


def qqbot_reply_to_id(context: dict[str, Any] | None) -> str:
    ctx = context or {}
    if bool(ctx.get('suppress_quote')):
        return ''
    for value in (
        ctx.get('quote_message_id'),
        ctx.get('inbound_message_id'),
        ((ctx.get('current_turn') or {}).get('inbound_message_id') if isinstance(ctx.get('current_turn'), dict) else ''),
    ):
        message_id = str(value or '').strip()
        if message_id:
            return message_id
    return ''
