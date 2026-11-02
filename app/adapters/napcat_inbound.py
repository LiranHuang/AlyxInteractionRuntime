"""NapCat-owned OneBot v11 inbound admission and AIR envelope projection."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Callable, Literal, Mapping
import re
import uuid

from app.adapters.napcat_adapter import napcat_message_to_text, parse_napcat_segments
from alyx_interaction_runtime.app.qq_at_mentions import has_qq_at
from alyx_interaction_runtime.app.message_ids import prompt_message_id


@dataclass(frozen=True, slots=True)
class InboundAdmission:
    outcome: Literal['accepted', 'ignored', 'rejected']
    transport: str
    effective_runtime: str
    event: Mapping[str, Any] | None
    reason: str
    account_generation: int | None
    diagnostics: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class InboundRouteProjection:
    kind: Literal['chat', 'hook', 'poke_self', 'ignored']
    hook: str
    reason: str
    is_message: bool
    self_sent_after_normalization: bool
    effective_self_id: str
    actor_user_id: str
    audit_event: str
    audit_fields: Mapping[str, Any]


def _audit_fields(event: Mapping[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType({key: str(event.get(key) or '') for key in ('post_type', 'notice_type', 'sub_type', 'message_type', 'group_id', 'user_id', 'message_id')})


def classify_napcat_inbound_event(event: Mapping[str, Any], *, fallback_self_id: Any = '') -> InboundRouteProjection:
    post_type = str(event.get('post_type') or '').strip()
    notice_type = str(event.get('notice_type') or '').strip()
    sub_type = str(event.get('sub_type') or '').strip()
    request_type = str(event.get('request_type') or '').strip()
    self_id = str(event.get('self_id') or fallback_self_id or '').strip()
    fields = _audit_fields(event)
    if post_type == 'request':
        if request_type == 'friend': return InboundRouteProjection('hook', 'request.friend', '', False, False, self_id, '', '', fields)
        if request_type == 'group' and sub_type in {'add', 'invite', ''}: return InboundRouteProjection('hook', 'request.group_add', '', False, False, self_id, '', '', fields)
        return InboundRouteProjection('ignored', '', f'request:{request_type or "unknown"}', False, False, self_id, '', 'inbound_napcat_system_event_ignored', fields)
    if post_type == 'notice' and notice_type == 'group_increase': return InboundRouteProjection('hook', 'notice.group_increase', '', False, False, self_id, '', '', fields)
    if post_type == 'notice' and notice_type == 'notify' and sub_type == 'poke':
        actor = str(event.get('operator_id') or event.get('user_id') or '').strip()
        if self_id and str(event.get('target_id') or '').strip() == self_id and actor and actor != self_id:
            return InboundRouteProjection('poke_self', 'notice.poke_self', '', False, False, self_id, actor, '', fields)
        return InboundRouteProjection('ignored', '', 'notice:notify:poke', False, False, self_id, '', 'inbound_napcat_system_event_ignored', fields)
    if post_type == 'message':
        return InboundRouteProjection('chat', '', '', True, str(event.get('message_sent_type') or '').strip() == 'self', self_id, '', '', fields)
    if post_type in {'message_sent', 'meta_event', 'notice'}:
        return InboundRouteProjection('ignored', '', f'{post_type}:{notice_type or sub_type or "unknown"}', False, False, self_id, '', 'inbound_napcat_system_event_ignored', fields)
    return InboundRouteProjection('ignored', '', 'unsupported_event', False, False, self_id, '', 'inbound_napcat_system_event_ignored', fields)


def admit_napcat_inbound(body: Mapping[str, Any], *, requested_transport: Any, effective_runtime: Any, validate_inbound_account: Callable[[Any], tuple[bool, str, dict[str, Any]]]) -> InboundAdmission:
    event = dict(body)
    transport = str(requested_transport or 'napcat').strip().lower()
    if transport != 'napcat':
        return InboundAdmission('rejected', transport, 'napcat', event, 'invalid_transport', None, MappingProxyType({}))
    ok, reason, state = validate_inbound_account(event.get('self_id'))
    diagnostics = {'configured_self_id': str(state.get('self_id') or ''), 'observed_self_id': str(event.get('self_id') or '')}
    if not ok:
        return InboundAdmission('ignored', transport, 'napcat', event, str(reason), None, MappingProxyType(diagnostics))
    return InboundAdmission('accepted', transport, 'napcat', event, '', None, MappingProxyType(diagnostics))


def normalize_napcat_event(event: Mapping[str, Any], route_key: str) -> dict[str, Any]:
    scene = 'group' if str(event.get('message_type') or '') == 'group' else 'private'
    group_id, user_id = str(event.get('group_id') or ''), str(event.get('user_id') or '')
    sender = event.get('sender') if isinstance(event.get('sender'), dict) else {}
    segments = parse_napcat_segments(event.get('message'))
    quote = next((str((segment.get('data') or {}).get('id') or (segment.get('data') or {}).get('message_id') or '') for segment in segments if segment.get('type') == 'reply'), '')
    media = {'images': [], 'audio': [], 'files': []}
    for segment in segments:
        data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
        if segment.get('type') in {'image', 'mface', 'marketface', 'market_face'}: media['images'].append(data)
        elif segment.get('type') == 'record': media['audio'].append(data)
        elif segment.get('type') == 'file': media['files'].append(data)
    message_id = str(event.get('message_id') or '').strip()
    return {
        'message_id': message_id or f'alyx-in-{uuid.uuid4()}', 'direction': 'inbound',
        'source': {'system': 'napcat', 'adapter': 'napcat_adapter', 'route_key': route_key},
        'target': {'system': 'openclaw', 'agent_id': 'a11_task_decomposer'},
        'channel': {'platform': 'qq_gateway', 'scene': scene},
        'account_ref': {'account_id': str(event.get('self_id') or ''), 'self_id': str(event.get('self_id') or '')},
        'user_ref': {'id': user_id, 'display_name': str(event.get('nickname') or sender.get('nickname') or user_id)},
        'conversation_ref': {'id': group_id if scene == 'group' else user_id, 'thread_id': None},
        'content_type': 'text', 'content': {'text': napcat_message_to_text(event.get('message'))},
        'message_segments': segments, 'media': media, 'quoted_message_id': quote,
        'timestamp': datetime.now(timezone.utc).isoformat(), 'signature': {'algo': 'hmac-sha256', 'value': ''},
        'metadata': {'napcat_event_type': str(event.get('post_type') or ''), 'raw_message_id': message_id, 'self_id': str(event.get('self_id') or ''), 'group_id': group_id, 'user_id': user_id, 'sender_nickname': str(sender.get('nickname') or ''), 'sender_card': str(sender.get('card') or ''), 'sender_role': str(sender.get('role') or ''), 'raw_message': event.get('message'), 'transport': 'napcat'},
    }


def enrich_napcat_admitted_envelope(envelope: dict[str, Any], _admission: InboundAdmission) -> dict[str, Any]:
    return envelope


def inbound_delivery_context(envelope: Mapping[str, Any]) -> dict[str, Any]:
    metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), Mapping) else {}
    return {'transport': 'napcat', 'raw_message_id': str(metadata.get('raw_message_id') or ''), 'quote_message_id': prompt_message_id(metadata.get('raw_message_id'))}


def observed_reply_delivery_context(envelope: Mapping[str, Any]) -> dict[str, Any]:
    value = inbound_delivery_context(envelope); value.pop('raw_message_id', None); value['observed_reply_delivery'] = 'napcat_quote_no_at'; return value


def format_group_reply(reply: str, user_id: str, scene: str, delivery_context: Mapping[str, Any] | None = None) -> str:
    text = str(reply or '').strip()
    if scene != 'group' or has_qq_at(text) or re.match(r'^\s*(?:MEDIA|AUDIO)\s*:', text, flags=re.I): return text
    return text if not str(user_id or '').strip() else f'@{str(user_id).strip()} {text}'


def reply_targets_napcat_self(message_segments: list[dict] | None, self_id: str, *, get_message: Callable[[str], Any], is_self_user_id: Callable[[Any], bool]) -> tuple[bool, dict[str, Any]]:
    quote = next((str((item.get('data') or {}).get('id') or '') for item in message_segments or [] if isinstance(item, dict) and item.get('type') == 'reply'), '')
    if not quote or not re.fullmatch(r'-?\d+', quote): return False, {}
    result = get_message(quote); body = result.get('body') if isinstance(result, dict) else {}; data = body.get('data') if isinstance(body, dict) and isinstance(body.get('data'), dict) else body
    sender = data.get('sender') if isinstance(data, dict) and isinstance(data.get('sender'), dict) else {}; user_id = str((data or {}).get('user_id') or sender.get('user_id') or '')
    return bool(user_id and (user_id == str(self_id) or is_self_user_id(user_id))), {'quote_message_id': quote, 'quoted_user_id': user_id, 'ok': bool(user_id)}
