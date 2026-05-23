from __future__ import annotations

from typing import Any
from pathlib import Path
import os
import re
import httpx
from httpx import TimeoutException

ALLOWED_OUTBOUND_IMAGE_ROOT = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/state/weekly_reports').resolve()
OUTBOUND_IMAGE_BASE_URL = os.environ.get('QQAGENT_OUTBOUND_IMAGE_BASE_URL', 'http://host.docker.internal:18910/static/weekly_reports')


def is_allowed_outbound_image_path(path: str) -> bool:
    try:
        candidate = Path(str(path or '')).resolve()
        candidate.relative_to(ALLOWED_OUTBOUND_IMAGE_ROOT)
        return candidate.exists() and candidate.is_file()
    except Exception:
        return False


def outbound_image_url(path: str) -> str:
    candidate = Path(str(path or '')).resolve()
    rel = candidate.relative_to(ALLOWED_OUTBOUND_IMAGE_ROOT).as_posix()
    return f'{OUTBOUND_IMAGE_BASE_URL}/{rel}'

SUPPORTED_SEGMENT_TYPES = {'text', 'at', 'image', 'record', 'file', 'reply', 'forward'}


def parse_napcat_segments(message: Any) -> list[dict[str, Any]]:
    if isinstance(message, list):
        segments: list[dict[str, Any]] = []
        for item in message:
            if not isinstance(item, dict):
                continue
            segment_type = str(item.get('type') or '')
            if segment_type not in SUPPORTED_SEGMENT_TYPES:
                continue
            data = item.get('data', {}) if isinstance(item.get('data'), dict) else {}
            segments.append({'type': segment_type, 'data': data})
        return segments

    if isinstance(message, str):
        text = message.strip()
        if not text:
            return []
        return [{'type': 'text', 'data': {'text': text}}]

    if message is None:
        return []

    return [{'type': 'text', 'data': {'text': str(message)}}]


def napcat_message_to_text(message: Any) -> str:
    if isinstance(message, str):
        text = message
    elif isinstance(message, list):
        parts = []
        for item in parse_napcat_segments(message):
            data = item.get('data', {})
            if item.get('type') == 'text':
                parts.append(str(data.get('text', '')))
            elif item.get('type') == 'at':
                qq = data.get('qq')
                name = data.get('name') or data.get('display') or qq
                parts.append(f"@{name}")
            elif item.get('type') == 'forward':
                title = data.get('title') or data.get('summary') or data.get('desc') or data.get('text') or ''
                fid = data.get('id') or data.get('resid') or data.get('message_id') or ''
                label = str(title or '').strip() or (f'id={fid}' if fid else '合并转发')
                parts.append(f"[合并转发聊天记录卡片:{label}]")
            else:
                parts.append(str(data.get('text', '')))
        text = ''.join(parts)
    else:
        text = str(message or '')

    text = re.sub(r"\[CQ:at,[^\]]*name=([^,\]]+)[^\]]*\]", r"@\1", text)
    text = re.sub(r"\[CQ:at,[^\]]*qq=([^,\]]+)[^\]]*\]", r"@\1", text)
    text = re.sub(r"\[CQ:[^\]]+\]", '', text)
    return text.strip()


class NapCatAdapter:
    def __init__(self, config: dict[str, Any]):
        self.cfg = config['napcat']
        self.api_base = self.cfg['api_base'].rstrip('/')
        self.send_path = self.cfg['send_message_path']
        self.timeout_seconds = self.cfg.get('timeout_seconds', 10)
        self.auth_enabled = self.cfg.get('auth', {}).get('enabled', False)
        self.auth_header_name = self.cfg.get('auth', {}).get('header_name', 'X-NapCat-Token')
        self.auth_token = self.cfg.get('auth', {}).get('token', '')

    def _group_text_segments(self, envelope: dict[str, Any], text: str, quoted_message_id: str = '') -> str | list[dict[str, Any]]:
        content = str(text or '')
        user_ref = envelope.get('user_ref', {}) if isinstance(envelope.get('user_ref'), dict) else {}
        metadata = envelope.get('metadata', {}) if isinstance(envelope.get('metadata'), dict) else {}
        explicit_mentions = [str(x).strip() for x in (metadata.get('mention_user_ids', []) or []) if str(x).strip()]
        if explicit_mentions:
            msg: list[dict[str, Any]] = []
            for idx, mention_user_id in enumerate(explicit_mentions):
                msg.append({'type': 'at', 'data': {'qq': mention_user_id}})
                if idx < len(explicit_mentions) - 1:
                    msg.append({'type': 'text', 'data': {'text': ' '}})
            if content:
                msg.append({'type': 'text', 'data': {'text': f' {content}'}})
            return msg
        mention_user_id = str(user_ref.get('id') or '').strip()
        mention_names = [
            str(user_ref.get('display_name') or '').strip(),
            str(metadata.get('sender_card') or '').strip(),
            str(metadata.get('sender_nickname') or '').strip(),
            mention_user_id,
        ]
        mention_names = [name for name in mention_names if name]
        rest = content
        matched = False
        for name in mention_names:
            prefix = f'@{name} '
            if rest.startswith(prefix):
                rest = rest[len(prefix):]
                matched = True
                break
        if not matched:
            if quoted_message_id:
                return [{'type': 'reply', 'data': {'id': quoted_message_id}}, {'type': 'text', 'data': {'text': content}}]
            return content
        msg: list[dict[str, Any]] = []
        if quoted_message_id:
            msg.append({'type': 'reply', 'data': {'id': quoted_message_id}})
        msg.append({'type': 'at', 'data': {'qq': mention_user_id}})
        if rest:
            msg.append({'type': 'text', 'data': {'text': f' {rest}'}})
        return msg

    def to_napcat_payload(self, envelope: dict[str, Any], route: dict[str, Any]) -> dict[str, Any]:
        scene = route.get('napcat', {}).get('message_scene', 'private')
        content = envelope.get('content', {})
        text = content.get('text', '') if isinstance(content, dict) else str(content or '')
        conversation_id = envelope.get('conversation_ref', {}).get('id')
        content_type = str(envelope.get('content_type', 'text') or 'text')
        media = envelope.get('media', {}) if isinstance(envelope.get('media'), dict) else {}
        metadata = envelope.get('metadata', {}) if isinstance(envelope.get('metadata'), dict) else {}
        quoted_message_id = str(metadata.get('quoted_message_id') or envelope.get('quoted_message_id') or '').strip()
        if scene == 'group':
            quoted_message_id = ''

        if content_type == 'image':
            image_path = str(media.get('image_path', '') or '')
            if not is_allowed_outbound_image_path(image_path):
                raise ValueError('outbound_image_path_not_allowed')
            msg = [{'type': 'image', 'data': {'file': outbound_image_url(image_path)}}]
            if quoted_message_id:
                msg = [{'type': 'reply', 'data': {'id': quoted_message_id}}] + msg
            if scene == 'group':
                return {'message_type': 'group', 'group_id': conversation_id, 'message': msg}
            return {'message_type': 'private', 'user_id': conversation_id, 'message': msg}

        if content_type == 'mixed':
            image_path = str(media.get('image_path', '') or '')
            if not is_allowed_outbound_image_path(image_path):
                raise ValueError('outbound_image_path_not_allowed')
            msg = []
            if scene == 'group':
                text_part = self._group_text_segments(envelope, text, quoted_message_id=quoted_message_id) if text or quoted_message_id else []
                if isinstance(text_part, list):
                    msg.extend(text_part)
                elif text_part:
                    msg.append({'type': 'text', 'data': {'text': str(text_part)}})
            else:
                if quoted_message_id:
                    msg.append({'type': 'reply', 'data': {'id': quoted_message_id}})
                if text:
                    msg.append({'type': 'text', 'data': {'text': text}})
            msg.append({'type': 'image', 'data': {'file': outbound_image_url(image_path)}})
            if scene == 'group':
                return {'message_type': 'group', 'group_id': conversation_id, 'message': msg}
            return {'message_type': 'private', 'user_id': conversation_id, 'message': msg}

        if scene == 'group':
            return {
                'message_type': 'group',
                'group_id': conversation_id,
                'message': self._group_text_segments(envelope, text, quoted_message_id=quoted_message_id),
            }
        return {
            'message_type': 'private',
            'user_id': conversation_id,
            'message': text,
        }

    async def send(self, envelope: dict[str, Any], route: dict[str, Any]) -> dict[str, Any]:
        content_type = str(envelope.get('content_type', 'text') or 'text')
        payload_format = 'text'
        if content_type == 'image':
            payload_format = 'onebot_group_message_array_image'
        elif content_type == 'mixed':
            payload_format = 'onebot_group_message_array_mixed_text_image'

        try:
            payload = self.to_napcat_payload(envelope, route)
        except ValueError as exc:
            return {
                'status_code': 400,
                'body': {'status': 'error', 'raw': str(exc)},
                'request_payload': None,
                'request_url': f"{self.api_base}{self.send_path}",
                'outbound_image_payload_format': payload_format,
                'error': 'invalid_outbound_payload',
            }

        headers = {'Content-Type': 'application/json'}
        if self.auth_enabled and self.auth_token:
            headers[self.auth_header_name] = self.auth_token

        url = f"{self.api_base}{self.send_path}"
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            try:
                resp = await client.post(url, json=payload, headers=headers)
                return {
                    'status_code': resp.status_code,
                    'body': resp.json() if resp.headers.get('content-type', '').startswith('application/json') else resp.text,
                    'request_payload': payload,
                    'request_url': url,
                    'outbound_image_payload_format': payload_format,
                }
            except TimeoutException as exc:
                return {
                    'status_code': 408,
                    'body': {'status': 'error', 'raw': f'timeout: {exc}'},
                    'request_payload': payload,
                    'request_url': url,
                    'outbound_image_payload_format': payload_format,
                    'error': 'timeout',
                }
            except Exception as exc:
                return {
                    'status_code': 502,
                    'body': {'status': 'error', 'raw': str(exc)},
                    'request_payload': payload,
                    'request_url': url,
                    'outbound_image_payload_format': payload_format,
                    'error': 'send_failed',
                }
