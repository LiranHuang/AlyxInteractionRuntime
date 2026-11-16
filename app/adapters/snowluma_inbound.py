"""SnowLuma-owned inbound admission and envelope normalization."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Callable, Literal, Mapping
import re
import time
import uuid

from app.adapters.snowluma_adapter import parse_snowluma_segments, snowluma_message_to_text
from alyx_interaction_runtime.app.message_ids import prompt_message_id
from app.snowluma_replay_guard import is_stale_replay_message, stale_replay_age_seconds


SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS = 5 * 60
_ACCEPTED_TRANSPORTS = frozenset({'snowluma', 'snowluma_history', 'qqbot'})
#: QQ private events carry no `sender` block at all, so the nickname has to be
#: looked up once and remembered; one cache entry per private peer.
_PRIVATE_NICKNAME_CACHE: dict[str, tuple[float, str]] = {}
_PRIVATE_NICKNAME_TTL_SECONDS = 6 * 60 * 60
_PRIVATE_NICKNAME_MISS_TTL_SECONDS = 10 * 60


def resolve_private_sender_nickname(user_id: str, transport: str) -> str:
    """Return the QQ nickname for one private sender, cached per peer.

    Only SnowLuma can answer this; a failed lookup is cached briefly so a
    stranger without profile access cannot slow down every message.
    """
    uid = str(user_id or '').strip()
    if not uid.isdigit() or str(transport or '').strip().lower() != 'snowluma':
        return ''
    now = time.monotonic()
    cached = _PRIVATE_NICKNAME_CACHE.get(uid)
    if cached and cached[0] > now:
        return cached[1]
    nickname = ''
    try:
        from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client

        identity = get_snowluma_client().get_stranger_identity(uid)
        if bool(identity.get('ok')):
            nickname = str(identity.get('nickname') or '').strip()[:80]
    except Exception:
        nickname = ''
    ttl = _PRIVATE_NICKNAME_TTL_SECONDS if nickname else _PRIVATE_NICKNAME_MISS_TTL_SECONDS
    _PRIVATE_NICKNAME_CACHE[uid] = (now + ttl, nickname)
    return nickname


@dataclass(frozen=True, slots=True)
class InboundAdmission:
    """Provider admission receipt consumed by the transport-neutral webhook."""

    outcome: Literal['accepted', 'deferred', 'ignored', 'rejected']
    transport: str
    effective_runtime: str
    event: Mapping[str, Any] | None
    reason: str
    account_generation: int | None
    diagnostics: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class InboundRouteProjection:
    """Closed provider event-taxonomy result consumed by AIR orchestration."""

    kind: Literal['chat', 'hook', 'poke_self', 'ignored']
    hook: str
    reason: str
    is_message: bool
    self_sent_after_normalization: bool
    effective_self_id: str
    actor_user_id: str
    audit_event: str
    audit_fields: Mapping[str, Any]


_SYSTEM_NOTICE_TYPES_IGNORED_FOR_CHAT = frozenset({
    'essence', 'group_upload', 'group_admin', 'group_decrease', 'group_ban',
    'friend_add', 'group_msg_emoji_like', 'group_recall', 'friend_recall',
    'offline_file', 'client_status',
})
_SYSTEM_NOTIFY_SUBTYPES_IGNORED_FOR_CHAT = frozenset({
    'poke', 'honor', 'lucky_king', 'title', 'profile_like', 'input_status',
})
_SYSTEM_NOTICE_HINT_KEYS = (
    'notice_type', 'request_type', 'meta_event_type', 'message_sent_type',
    'operator_id', 'target_id', 'sub_type',
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_account_ref(event: Mapping[str, Any]) -> dict[str, str]:
    self_id = str(event.get('self_id') or '')
    account_id = str(event.get('account_id') or self_id or 'default')
    return {'account_id': account_id, 'self_id': self_id}


def _extract_media(segments: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    media = {'images': [], 'audio': [], 'files': []}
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


def _extract_reply_segment_id(message_segments: list[dict] | None) -> str:
    for segment in message_segments or []:
        if not isinstance(segment, dict) or str(segment.get('type') or '') != 'reply':
            continue
        data = segment.get('data', {}) if isinstance(segment.get('data'), dict) else {}
        reply_id = str(data.get('id') or data.get('message_id') or '').strip()
        if reply_id:
            return reply_id
    return ''


def reply_targets_snowluma_self(
    message_segments: list[dict] | None,
    self_id: str,
    *,
    get_message: Callable[[str], Any],
    is_self_user_id: Callable[[Any], bool],
) -> tuple[bool, dict[str, Any]]:
    """Resolve a provider reply segment without leaking OneBot wrappers to AIR."""

    reply_id = _extract_reply_segment_id(message_segments)
    if not reply_id or not re.fullmatch(r'-?\d+', reply_id):
        return False, {}
    info: dict[str, Any] = {'quote_message_id': reply_id}
    try:
        result = get_message(reply_id)
    except Exception as exc:
        info.update({'ok': False, 'error_type': exc.__class__.__name__, 'error': str(exc)[:200]})
        return False, info
    body = result.get('body') if isinstance(result, dict) else {}
    if not isinstance(body, dict):
        body = result if isinstance(result, dict) else {}
    data = body.get('data') if isinstance(body.get('data'), dict) else body.get('message')
    if not isinstance(data, dict):
        data = body if isinstance(body.get('user_id'), (str, int)) or isinstance(body.get('sender'), dict) else {}
    if not isinstance(data, dict):
        info.update({'ok': False, 'error': 'quoted_message_missing'})
        return False, info
    sender = data.get('sender') if isinstance(data.get('sender'), dict) else {}
    quoted_user_id = str(
        data.get('user_id')
        or data.get('sender_id')
        or sender.get('user_id')
        or sender.get('uin')
        or sender.get('id')
        or ''
    ).strip()
    info.update({
        'ok': True,
        'quoted_user_id': quoted_user_id,
        'quoted_nickname': str(sender.get('nickname') or '')[:80],
        'quoted_sender_card': str(sender.get('card') or '')[:80],
    })
    normalized_self_id = str(self_id or '').strip()
    return bool(quoted_user_id and (quoted_user_id == normalized_self_id or is_self_user_id(quoted_user_id))), info


def _route_audit_fields(event: Mapping[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType({
        'post_type': str(event.get('post_type') or ''),
        'notice_type': str(event.get('notice_type') or ''),
        'sub_type': str(event.get('sub_type') or ''),
        'message_type': str(event.get('message_type') or ''),
        'group_id': str(event.get('group_id') or ''),
        'user_id': str(event.get('user_id') or ''),
        'message_id': str(event.get('message_id') or ''),
    })


def _poke_actor_user_id(event: Mapping[str, Any], self_id: str) -> str:
    for key in ('operator_id', 'sender_id', 'user_id'):
        candidate = str(event.get(key) or '').strip()
        if candidate and candidate != self_id:
            return candidate
    return ''


def classify_snowluma_inbound_event(
    event: Mapping[str, Any],
    *,
    fallback_self_id: Any = '',
) -> InboundRouteProjection:
    """Classify raw OneBot event taxonomy without invoking AIR policy or hooks."""

    post_type = str(event.get('post_type') or '').strip()
    notice_type = str(event.get('notice_type') or '').strip()
    sub_type = str(event.get('sub_type') or '').strip()
    meta_event_type = str(event.get('meta_event_type') or '').strip()
    request_type = str(event.get('request_type') or '').strip()
    self_id = str(event.get('self_id') or fallback_self_id or '').strip()
    audit_fields = _route_audit_fields(event)

    if post_type == 'request':
        if request_type == 'friend':
            return InboundRouteProjection('hook', 'request.friend', '', False, False, self_id, '', '', audit_fields)
        if request_type == 'group' and sub_type in {'add', 'invite', ''}:
            return InboundRouteProjection('hook', 'request.group_add', '', False, False, self_id, '', '', audit_fields)
        return InboundRouteProjection('ignored', '', f'request:{request_type or "unknown"}', False, False, self_id, '', 'inbound_snowluma_system_event_ignored', audit_fields)

    if post_type == 'notice' and notice_type == 'group_increase':
        return InboundRouteProjection('hook', 'notice.group_increase', '', False, False, self_id, '', '', audit_fields)

    if post_type == 'notice' and notice_type == 'notify' and sub_type == 'poke':
        target_id = str(event.get('target_id') or '').strip()
        actor_id = _poke_actor_user_id(event, self_id)
        if self_id and target_id == self_id and actor_id:
            return InboundRouteProjection('poke_self', 'notice.poke_self', '', False, False, self_id, actor_id, '', audit_fields)
        return InboundRouteProjection('ignored', '', 'notice:notify:poke', False, False, self_id, '', 'inbound_snowluma_system_event_ignored', audit_fields)

    if post_type == 'message':
        return InboundRouteProjection(
            'chat', '', '', True,
            str(event.get('message_sent_type') or '').strip() == 'self',
            self_id, '', '', audit_fields,
        )
    if post_type == 'message_sent':
        return InboundRouteProjection('ignored', '', 'self_sent', False, False, self_id, '', 'inbound_snowluma_system_event_ignored', audit_fields)
    if post_type == 'meta_event':
        return InboundRouteProjection('ignored', '', f'meta_event:{meta_event_type or "unknown"}', False, False, self_id, '', 'inbound_snowluma_system_event_ignored', audit_fields)
    if post_type == 'notice':
        if notice_type in _SYSTEM_NOTICE_TYPES_IGNORED_FOR_CHAT:
            reason = f'notice:{notice_type}'
        else:
            reason = f'notice:{notice_type or "unknown"}:{sub_type or "unknown"}'
        return InboundRouteProjection('ignored', '', reason, False, False, self_id, '', 'inbound_snowluma_system_event_ignored', audit_fields)
    if not post_type and any(key in event for key in _SYSTEM_NOTICE_HINT_KEYS) and 'message_type' not in event:
        return InboundRouteProjection('ignored', '', f'system_event:{notice_type or sub_type or meta_event_type or "unknown"}', False, False, self_id, '', 'inbound_snowluma_system_event_ignored', audit_fields)
    return InboundRouteProjection('chat', '', '', False, False, self_id, '', '', audit_fields)


def inbound_delivery_context(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """Project provider-owned inbound delivery facts for AIR orchestration."""

    metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), Mapping) else {}
    transport = str(metadata.get('transport') or 'snowluma').strip().lower()
    if transport not in {'snowluma', 'qqbot'}:
        transport = 'snowluma'
    context: dict[str, Any] = {
        'transport': transport,
        'raw_message_id': str(metadata.get('raw_message_id') or ''),
        'quote_message_id': prompt_message_id(metadata.get('raw_message_id')),
    }
    if metadata.get('snowluma_account_generation') is not None:
        context['snowluma_account_generation'] = int(metadata.get('snowluma_account_generation') or 0)
    return context


def observed_reply_delivery_context(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """Project the native observed-message quote policy for this adapter."""

    context = inbound_delivery_context(envelope)
    context.pop('raw_message_id', None)
    context['observed_reply_delivery'] = 'snowluma_quote_no_at'
    return context


def format_group_reply(
    reply: str,
    user_id: str,
    scene: str,
    delivery_context: Mapping[str, Any] | None = None,
) -> str:
    """Preserve model-visible text; targeting is owned by AIR metadata."""

    return str(reply or '').strip()


def normalize_snowluma_event(event: Mapping[str, Any], route_key: str) -> dict[str, Any]:
    """Translate one admitted provider event into the canonical envelope."""

    transport = str(event.get('_alyx_transport') or 'snowluma').strip().lower()
    if transport not in {'snowluma', 'qqbot'}:
        transport = 'snowluma'
    message_type = event.get('message_type', 'unknown')
    scene = 'group' if message_type == 'group' else 'private'
    group_id = str(event.get('group_id') or '')
    user_id = str(event.get('user_id', 'unknown'))
    conversation_id = group_id if scene == 'group' and group_id else user_id
    sender = event.get('sender', {}) if isinstance(event.get('sender'), dict) else {}
    sender_nickname = str(sender.get('nickname') or '')
    if scene == 'private' and not sender_nickname:
        # Private QQ events omit `sender` entirely; resolve once instead of
        # injecting a nameless speaker into the model prompt.
        sender_nickname = resolve_private_sender_nickname(user_id, transport)
    sender_card = str(sender.get('card') or '')
    sender_role = str(sender.get('role') or '')
    sender_title = str(sender.get('title') or '')
    display_name = event.get('nickname') or sender_nickname or user_id
    raw_message = event.get('message', '')
    raw_message_id = str(event.get('message_id') or '').strip()
    message_segments = parse_snowluma_segments(raw_message)
    text = snowluma_message_to_text(raw_message)
    quoted_message_id = ''
    for segment in message_segments:
        if segment.get('type') == 'reply':
            data = segment.get('data', {}) if isinstance(segment.get('data'), dict) else {}
            quoted_message_id = str(data.get('id') or data.get('message_id') or '')
            break

    return {
        'message_id': raw_message_id or f"alyx-in-{uuid.uuid4()}",
        'direction': 'inbound',
        'source': {'system': transport, 'adapter': f'{transport}_adapter', 'route_key': route_key},
        'target': {'system': 'openclaw', 'agent_id': 'a11_task_decomposer'},
        'channel': {'platform': 'qq_gateway', 'scene': scene},
        'account_ref': _normalize_account_ref(event),
        'user_ref': {'id': user_id, 'display_name': display_name},
        'conversation_ref': {'id': conversation_id, 'thread_id': None},
        'content_type': 'text',
        'content': {'text': text},
        'message_segments': message_segments,
        'media': _extract_media(message_segments),
        'quoted_message_id': quoted_message_id,
        'timestamp': now_iso(),
        'signature': {'algo': 'hmac-sha256', 'value': ''},
        'metadata': {
            'snowluma_event_type': event.get('post_type', 'unknown'),
            'snowluma_event_time': event.get('time'),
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
            'native_user_id': str(event.get('_alyx_native_user_id') or ''),
            'native_group_id': str(event.get('_alyx_native_group_id') or ''),
            'native_account_id': str(event.get('_alyx_account_id') or ''),
            'explicitly_mentioned': bool(event.get('_alyx_explicitly_mentioned', False)),
            'identity_trusted': bool(event.get('_alyx_identity_trusted', False)),
        },
    }


def admit_snowluma_inbound(
    body: Mapping[str, Any],
    *,
    requested_transport: Any,
    effective_runtime: Any,
    validate_inbound_account: Callable[[Any], tuple[bool, str, dict[str, Any]]],
) -> InboundAdmission:
    """Apply the sole provider-owned inbound admission policy without mutating input."""

    event = dict(body)
    runtime = str(effective_runtime or 'snowluma').strip().lower()
    transport = str(requested_transport or runtime).strip().lower()
    if transport not in _ACCEPTED_TRANSPORTS:
        return InboundAdmission(
            outcome='rejected', transport=transport, effective_runtime=runtime, event=event,
            reason='invalid_transport', account_generation=None,
            diagnostics=MappingProxyType({}),
        )

    account_generation: int | None = None
    diagnostics: dict[str, Any] = {}
    if transport in {'snowluma', 'snowluma_history'}:
        account_ok, account_error, account_state = validate_inbound_account(event.get('self_id'))
        account_generation = int(account_state.get('generation') or 0)
        diagnostics = {
            'active_self_id': str(account_state.get('active_self_id') or ''),
            'observed_self_id': str(event.get('self_id') or ''),
        }
        if not account_ok:
            # Authenticated, expected-account events wait for probe recovery.
            # Explicit offline/mismatch states remain blocked. Check age now,
            # not after a legitimate message has spent time in the inbox.
            expected = str(account_state.get('configured_account_id') or account_state.get('active_self_id') or '')
            deferred = (
                event.get('post_type') == 'message' and event.get('message_type') in {'group', 'private'}
                and account_error == 'snowluma_account_not_ready'
                and expected == str(event.get('self_id') or '') and bool(expected)
                and account_state.get('reconcile_status') in {'initializing', 'probe_degraded', 'reconcile_error'}
                and (transport == 'snowluma_history' or not is_stale_replay_message(event, max_age_seconds=SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS))
            )
            return InboundAdmission(
                outcome='deferred' if deferred else 'ignored', transport=transport, effective_runtime=runtime, event=event,
                reason=str(account_error), account_generation=account_generation,
                diagnostics=MappingProxyType(diagnostics),
            )
        event['_alyx_snowluma_account_generation'] = account_generation

    if transport == 'snowluma' and is_stale_replay_message(
        event,
        max_age_seconds=SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS,
    ):
        diagnostics['age_seconds'] = int(stale_replay_age_seconds(event) or 0)
        diagnostics['max_age_seconds'] = SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS
        return InboundAdmission(
            outcome='ignored', transport=transport, effective_runtime=runtime, event=event,
            reason='snowluma_stale_replay', account_generation=account_generation,
            diagnostics=MappingProxyType(diagnostics),
        )

    return InboundAdmission(
        outcome='accepted', transport=transport, effective_runtime=runtime, event=event,
        reason='', account_generation=account_generation,
        diagnostics=MappingProxyType(diagnostics),
    )


def enrich_snowluma_admitted_envelope(
    envelope: dict[str, Any],
    admission: InboundAdmission,
) -> dict[str, Any]:
    """Attach admission-derived provider metadata after generic routing admits it."""

    if admission.transport not in {'snowluma', 'snowluma_history'}:
        return envelope
    metadata = envelope.setdefault('metadata', {})
    if isinstance(metadata, dict):
        metadata['snowluma_account_generation'] = int(admission.account_generation or 0)
        metadata['onebot_runtime'] = admission.effective_runtime
        metadata['ingress_transport'] = admission.transport
    return envelope
