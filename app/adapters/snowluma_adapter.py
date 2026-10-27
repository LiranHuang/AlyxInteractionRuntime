from __future__ import annotations

from typing import Any, Callable
import asyncio
import os
import re
from qq_agent_service.app.qq_at_mentions import QQ_AT_RE


def public_asset_base_url() -> str:
    """Origin used only with a manifest-authorized local public asset."""
    return str(os.environ.get('QQAGENT_PUBLIC_ASSET_BASE_URL') or 'http://host.docker.internal:18910').strip().rstrip('/')

SUPPORTED_SEGMENT_TYPES = {'text', 'at', 'image', 'record', 'file', 'reply', 'forward', 'face', 'mface', 'marketface', 'market_face'}


def parse_snowluma_segments(message: Any) -> list[dict[str, Any]]:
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


def snowluma_message_to_text(message: Any) -> str:
    if isinstance(message, str):
        text = message
    elif isinstance(message, list):
        parts = []
        for item in parse_snowluma_segments(message):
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


class SnowlumaAdapter:
    def __init__(self, config: dict[str, Any], *, public_asset_url_resolver: Callable[[str, str], str | None] | None = None):
        self.cfg = config['snowluma']
        self.timeout_seconds = self.cfg.get('timeout_seconds', 10)
        self.public_asset_url_resolver = public_asset_url_resolver

    def _outbound_local_asset_url(self, image_path: str) -> str:
        if self.public_asset_url_resolver is None:
            raise ValueError('outbound_public_asset_resolver_unavailable')
        resolved = self.public_asset_url_resolver(str(image_path or ''), public_asset_base_url())
        if not resolved:
            raise ValueError('outbound_image_path_not_allowed')
        return str(resolved)

    def _group_text_segments(self, envelope: dict[str, Any], text: str, quoted_message_id: str = '') -> str | list[dict[str, Any]]:
        content = str(text or '')
        matches = list(QQ_AT_RE.finditer(content))
        if not matches:
            if quoted_message_id:
                return [{'type': 'reply', 'data': {'id': quoted_message_id}}, {'type': 'text', 'data': {'text': content}}]
            return content
        msg: list[dict[str, Any]] = []
        if quoted_message_id:
            msg.append({'type': 'reply', 'data': {'id': quoted_message_id}})
        pos = 0
        seen_mentions: set[str] = set()
        for match in matches:
            if match.start() > pos:
                msg.append({'type': 'text', 'data': {'text': content[pos:match.start()]}})
            mention_user_id = str(match.group(1) or '').strip()
            if mention_user_id and mention_user_id not in seen_mentions:
                msg.append({'type': 'at', 'data': {'qq': mention_user_id}})
                seen_mentions.add(mention_user_id)
            pos = match.end()
        if pos < len(content):
            msg.append({'type': 'text', 'data': {'text': content[pos:]}})
        return msg

    def to_outbound_payload(self, envelope: dict[str, Any], route: dict[str, Any]) -> dict[str, Any]:
        scene = route.get('snowluma', {}).get('message_scene', 'private')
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
            msg = [{'type': 'image', 'data': {'file': self._outbound_local_asset_url(image_path)}}]
            if quoted_message_id:
                msg = [{'type': 'reply', 'data': {'id': quoted_message_id}}] + msg
            if scene == 'group':
                return {'message_type': 'group', 'group_id': conversation_id, 'message': msg}
            return {'message_type': 'private', 'user_id': conversation_id, 'message': msg}

        if content_type == 'mixed':
            image_path = str(media.get('image_path', '') or '')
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
            msg.append({'type': 'image', 'data': {'file': self._outbound_local_asset_url(image_path)}})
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

    def to_snowluma_payload(self, envelope: dict[str, Any], route: dict[str, Any]) -> dict[str, Any]:
        """Compatibility method retained for provider-local callers only."""
        return self.to_outbound_payload(envelope, route)

    async def send(self, envelope: dict[str, Any], route: dict[str, Any]) -> dict[str, Any]:
        content_type = str(envelope.get('content_type', 'text') or 'text')
        payload_format = 'text'
        if content_type == 'image':
            payload_format = 'onebot_group_message_array_image'
        elif content_type == 'mixed':
            payload_format = 'onebot_group_message_array_mixed_text_image'

        try:
            payload = self.to_outbound_payload(envelope, route)
        except ValueError as exc:
            return {
                'status_code': 400,
                'body': {'status': 'error', 'raw': str(exc)},
                'request_payload': None,
                'request_url': 'snowluma-account-aware:send_msg',
                'outbound_image_payload_format': payload_format,
                'error': 'invalid_outbound_payload',
            }

        from qq_agent_service.app.snowluma_client import get_snowluma_client
        result = await asyncio.to_thread(
            get_snowluma_client().call_api,
            'send_msg',
            payload,
            int(self.timeout_seconds),
        )
        return {
            'status_code': int(result.get('status_code') or 0),
            'body': result.get('body') or {},
            'request_payload': payload,
            'request_url': 'snowluma-account-aware:send_msg',
            'outbound_image_payload_format': payload_format,
            'error': result.get('error') or '',
        }
