"""NapCat-owned OneBot message parsing and outbound payload projection."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping

from qq_agent_service.app.qq_at_mentions import QQ_AT_RE


SUPPORTED_SEGMENT_TYPES = frozenset({'text', 'at', 'image', 'record', 'file', 'reply', 'forward', 'face', 'mface', 'marketface', 'market_face'})


def build_napcat_action_dispatcher(client: Any) -> Callable[[str, Mapping[str, Any]], Mapping[str, Any]]:
    """Return the selected NapCat provider's outbound action surface."""
    def dispatch(action: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        target = str(payload.get('target_id') or '')
        message = payload.get('message')
        if action == 'send_group_text': return client.send_group_msg(target, str(message or ''))
        if action == 'send_private_text': return client.send_private_msg(target, str(message or ''))
        if action == 'send_group_segments': return client.send_group_segments(target, list(message or []))
        if action == 'send_private_segments': return client.send_private_segments(target, list(message or []))
        if action == 'send_private_forward': return client.call_api('send_private_forward_msg', {'user_id': int(target), 'messages': list(message or [])})
        if action == 'upload_private_file': return client.call_api('upload_private_file', {'user_id': int(target), 'file': str(payload.get('file_ref') or ''), 'name': str(payload.get('name') or '')})
        if action == 'onebot_call': return client.call_api(str(payload.get('name') or ''), dict(payload.get('params') or {}), int(payload.get('timeout') or 12))
        if action == 'onebot_background_call': return client.call_background_api(str(payload.get('name') or ''), dict(payload.get('params') or {}), int(payload.get('timeout') or 12))
        if action == 'typing': return client.call_api('set_input_status', {'user_id': int(target), 'event_type': int(payload.get('event_type') or 1)}, 3)
        if action == 'poke': return client.send_poke(target, group_id=payload.get('group_id'))
        if action == 'delete_message': return client.delete_msg(str(payload.get('message_id') or ''))
        raise RuntimeError(f'unsupported_adapter_action:{action}')
    return dispatch


def parse_napcat_segments(message: Any) -> list[dict[str, Any]]:
    if isinstance(message, list):
        return [
            {'type': str(item.get('type') or ''), 'data': item.get('data') if isinstance(item.get('data'), dict) else {}}
            for item in message if isinstance(item, dict) and str(item.get('type') or '') in SUPPORTED_SEGMENT_TYPES
        ]
    if isinstance(message, str):
        return [{'type': 'text', 'data': {'text': message.strip()}}] if message.strip() else []
    return [] if message is None else [{'type': 'text', 'data': {'text': str(message)}}]


def napcat_message_to_text(message: Any) -> str:
    if isinstance(message, str):
        value = message
    else:
        parts: list[str] = []
        for segment in parse_napcat_segments(message):
            data = segment['data']
            if segment['type'] == 'text': parts.append(str(data.get('text') or ''))
            elif segment['type'] == 'at': parts.append(f"@{data.get('name') or data.get('qq') or ''}")
            elif segment['type'] == 'forward': parts.append('[合并转发聊天记录]')
        value = ''.join(parts)
    return re.sub(r'\[CQ:[^\]]+\]', '', value).strip()


class NapCatAdapter:
    def __init__(self, config: dict[str, Any], *, public_asset_url_resolver: Callable[[str, str], str | None] | None = None) -> None:
        self.cfg = config['napcat']
        self.public_asset_url_resolver = public_asset_url_resolver

    def _asset(self, path: str) -> str:
        if self.public_asset_url_resolver is None:
            raise ValueError('outbound_public_asset_resolver_unavailable')
        resolved = self.public_asset_url_resolver(str(path or ''), '')
        if not resolved:
            raise ValueError('outbound_image_path_not_allowed')
        return str(resolved)

    @staticmethod
    def _group_text(text: str, quote: str = '') -> str | list[dict[str, Any]]:
        matches = list(QQ_AT_RE.finditer(text))
        if not matches:
            return ([{'type': 'reply', 'data': {'id': quote}}, {'type': 'text', 'data': {'text': text}}] if quote else text)
        output: list[dict[str, Any]] = [{'type': 'reply', 'data': {'id': quote}}] if quote else []
        offset = 0
        for match in matches:
            if match.start() > offset: output.append({'type': 'text', 'data': {'text': text[offset:match.start()]}})
            output.append({'type': 'at', 'data': {'qq': str(match.group(1) or '')}})
            offset = match.end()
        if offset < len(text): output.append({'type': 'text', 'data': {'text': text[offset:]}})
        return output

    def to_outbound_payload(self, envelope: dict[str, Any], route: dict[str, Any]) -> dict[str, Any]:
        scene = (route.get('napcat') or {}).get('message_scene', 'private')
        content = envelope.get('content') if isinstance(envelope.get('content'), dict) else {}
        text = str(content.get('text') or '')
        media = envelope.get('media') if isinstance(envelope.get('media'), dict) else {}
        metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), dict) else {}
        quote = '' if scene == 'group' else str(metadata.get('quoted_message_id') or envelope.get('quoted_message_id') or '')
        if str(envelope.get('content_type') or 'text') in {'image', 'mixed'}:
            message: list[dict[str, Any]] = []
            if text: message.extend(self._group_text(text, quote) if scene == 'group' else ([{'type': 'reply', 'data': {'id': quote}}] if quote else []) + [{'type': 'text', 'data': {'text': text}}])
            message.append({'type': 'image', 'data': {'file': self._asset(str(media.get('image_path') or ''))}})
        else:
            message = self._group_text(text, quote) if scene == 'group' else text
        target = str((envelope.get('conversation_ref') or {}).get('id') or '')
        return {'message_type': 'group', 'group_id': target, 'message': message} if scene == 'group' else {'message_type': 'private', 'user_id': target, 'message': message}
