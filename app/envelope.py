from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
import uuid
from app.adapters.napcat_adapter import napcat_message_to_text, parse_napcat_segments


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_account_ref(event: dict[str, Any]) -> dict[str, str]:
    self_id = str(event.get('self_id') or '')
    # _qqa_account_id is written only by authenticated ingress in app.main.
    account_id = str(event.get('_qqa_account_id') or event.get('account_id') or self_id or 'default')
    return {
        'account_id': account_id,
        'self_id': self_id,
    }


def _extract_media(segments: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    media = {
        'images': [],
        'audio': [],
        'files': [],
    }
    for segment in segments:
        segment_type = segment.get('type')
        data = segment.get('data', {}) if isinstance(segment.get('data'), dict) else {}
        if segment_type in {'image', 'mface', 'marketface', 'market_face'}:
            media['images'].append(data)
        elif segment_type == 'record':
            media['audio'].append(data)
        elif segment_type == 'file':
            media['files'].append(data)
    return media


def normalize_napcat_event(event: dict[str, Any], route_key: str) -> dict[str, Any]:
    transport = str(event.get('_qqa_transport') or 'napcat').strip().lower()
    if transport not in {'napcat', 'qqbot'}:
        transport = 'napcat'
    message_type = event.get('message_type', 'unknown')
    scene = 'group' if message_type == 'group' else 'private'
    group_id = str(event.get('group_id') or '')
    user_id = str(event.get('user_id', 'unknown'))
    conversation_id = group_id if scene == 'group' and group_id else user_id
    sender = event.get('sender', {}) if isinstance(event.get('sender'), dict) else {}
    sender_nickname = str(sender.get('nickname') or '')
    sender_card = str(sender.get('card') or '')
    sender_role = str(sender.get('role') or '')
    sender_title = str(sender.get('title') or '')
    display_name = event.get('nickname') or sender_nickname or user_id
    raw_message = event.get('message', '')
    raw_message_id = str(event.get('message_id') or '').strip()
    message_segments = parse_napcat_segments(raw_message)
    text = napcat_message_to_text(raw_message)
    quoted_message_id = ''
    for segment in message_segments:
        if segment.get('type') == 'reply':
            data = segment.get('data', {}) if isinstance(segment.get('data'), dict) else {}
            quoted_message_id = str(data.get('id') or data.get('message_id') or '')
            break

    return {
        'message_id': raw_message_id or f"qqa-in-{uuid.uuid4()}",
        'direction': 'inbound',
        'source': {
            'system': transport,
            'adapter': f'{transport}_adapter',
            'route_key': route_key,
        },
        'target': {
            'system': 'openclaw',
            'agent_id': 'a11_task_decomposer',
        },
        'channel': {
            'platform': 'qq_gateway',
            'scene': scene,
        },
        'account_ref': _normalize_account_ref(event),
        'user_ref': {
            'id': user_id,
            'display_name': display_name,
        },
        'conversation_ref': {
            'id': conversation_id,
            'thread_id': None,
        },
        'content_type': 'text',
        'content': {
            'text': text,
        },
        'message_segments': message_segments,
        'media': _extract_media(message_segments),
        'quoted_message_id': quoted_message_id,
        'timestamp': now_iso(),
        'signature': {
            'algo': 'hmac-sha256',
            'value': '',
        },
        'metadata': {
            'napcat_event_type': event.get('post_type', 'unknown'),
            'napcat_event_time': event.get('time'),
            'raw_message_id': raw_message_id,
            'self_id': str(event.get('self_id') or ''),
            'account_id': str(event.get('account_id') or ''),
            'group_id': group_id,
            'user_id': user_id,
            'nickname': str(event.get('nickname') or sender_nickname or ''),
            'sender_nickname': sender_nickname,
            'sender_card': sender_card,
            'sender_role': sender_role,
            'sender_title': sender_title,
            'raw_message': raw_message,
            'transport': transport,
            'native_user_id': str(event.get('_qqa_native_user_id') or ''),
            'native_group_id': str(event.get('_qqa_native_group_id') or ''),
            'native_account_id': str(event.get('_qqa_account_id') or ''),
            'explicitly_mentioned': bool(event.get('_qqa_explicitly_mentioned', False)),
            'identity_trusted': bool(event.get('_qqa_identity_trusted', False)),
        },
    }
