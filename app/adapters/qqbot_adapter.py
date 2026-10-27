from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import re
import threading
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

import yaml
from qq_agent_service.app.config_service import (
    get_snowluma_adapter_config_path,
    get_qqbot_adapter_config_path,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = get_qqbot_adapter_config_path()
SNOWLUMA_CONFIG_PATH = get_snowluma_adapter_config_path()
REGISTRY_PATH = REPO_ROOT / 'qq_agent_service' / 'state' / 'qqbot_identity_registry.json'
_LOCK = threading.RLock()
_INGRESS_TASKS: set[asyncio.Task[Any]] = set()


@dataclass(frozen=True, slots=True)
class QQBotInboundResult:
    status_code: int
    body: dict[str, Any]


class QQBotUserIdentityUnresolved(ValueError):
    def __init__(self, native_user_id: str, sender_name: str, group_id: str) -> None:
        super().__init__('qqbot_user_identity_unresolved')
        self.native_user_id = str(native_user_id or '')
        self.sender_name = str(sender_name or '')
        self.group_id = str(group_id or '')


def load_qqbot_adapter_config() -> dict[str, Any]:
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text(encoding='utf-8')) if CONFIG_PATH.exists() else {}
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}


def load_snowluma_adapter_config() -> dict[str, Any]:
    try:
        data = yaml.safe_load(SNOWLUMA_CONFIG_PATH.read_text(encoding='utf-8')) if SNOWLUMA_CONFIG_PATH.exists() else {}
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}


async def handle_qqbot_inbound(
    *,
    headers: Mapping[str, Any],
    read_json: Callable[[], Awaitable[Any]],
    snowluma_config: Mapping[str, Any],
    submit_to_air: Callable[[dict[str, Any], str], Awaitable[Any]],
    audit: Callable[[str, dict[str, Any]], None],
) -> QQBotInboundResult:
    """Authenticate, normalize and asynchronously submit QQBot ingress once."""

    cfg = load_qqbot_adapter_config()
    if not bool(cfg.get('enabled', False)):
        return QQBotInboundResult(503, {'detail': 'qqbot_adapter_disabled'})
    inbound_cfg = cfg.get('inbound') if isinstance(cfg.get('inbound'), dict) else {}
    expected_token = str(inbound_cfg.get('token') or '').strip()
    if not expected_token or str(headers.get('x-qqagent-token') or '') != expected_token:
        return QQBotInboundResult(401, {'detail': 'bad_qqbot_token'})
    try:
        payload = await read_json()
    except Exception:
        return QQBotInboundResult(400, {'detail': 'invalid_json'})
    if not isinstance(payload, dict):
        return QQBotInboundResult(400, {'detail': 'invalid_payload'})
    native_user_id = str(payload.get('sender_openid') or '').strip()
    if is_qqbot_self(native_user_id):
        return QQBotInboundResult(200, {'accepted': True, 'ignored': True, 'reason': 'qqbot_self_message'})
    overlap = qqbot_onebot_overlap_suppression(payload, cfg=cfg, snowluma_cfg=dict(snowluma_config))
    if bool(overlap.get('suppressed')):
        audit('qqbot_ingress_suppressed_onebot_active', {
            'message_id': str(payload.get('message_id') or ''),
            'group_id': str(overlap.get('group_id') or ''),
            'native_group_id': str(overlap.get('native_group_id') or ''),
            'native_user_id': native_user_id,
            'account_id': str(payload.get('account_id') or ''),
            'reason': str(overlap.get('reason') or ''),
        })
        return QQBotInboundResult(202, {
            'accepted': True, 'ignored': True, 'suppressed': True,
            'reason': str(overlap.get('reason') or 'onebot_runtime_active'),
            'group_id': str(overlap.get('group_id') or ''),
            'message_id': str(payload.get('message_id') or ''),
        })
    try:
        body = qqbot_payload_to_snowluma(payload)
    except QQBotUserIdentityUnresolved as exc:
        audit('qqbot_user_identity_unresolved', {
            'native_user_id': exc.native_user_id,
            'sender_name': exc.sender_name,
            'group_id': exc.group_id,
            'message_id': str(payload.get('message_id') or ''),
        })
        return QQBotInboundResult(200, {
            'accepted': True, 'ignored': True, 'reason': 'qqbot_user_identity_unresolved',
            'message_id': str(payload.get('message_id') or ''),
        })

    async def deliver() -> None:
        try:
            response = await submit_to_air(body, 'qqbot')
            status_code = int(getattr(response, 'status_code', 200) or 200)
            if status_code >= 400:
                audit('qqbot_ingress_processing_failed', {'status_code': status_code})
        except Exception as exc:
            audit('qqbot_ingress_processing_failed', {
                'exception_type': exc.__class__.__name__, 'error_preview': str(exc)[:500],
            })

    task = asyncio.create_task(deliver(), name=f"qqbot-ingress-{str(body.get('message_id') or '')[:40]}")
    _INGRESS_TASKS.add(task)
    task.add_done_callback(_INGRESS_TASKS.discard)
    audit('qqbot_ingress_adapted', {
        'message_id': str(body.get('message_id') or ''),
        'message_type': str(body.get('message_type') or ''),
        'group_id': str(body.get('group_id') or ''),
        'user_id': str(body.get('user_id') or ''),
        'account_id': str(payload.get('account_id') or ''),
        'mentioned': bool(payload.get('mentioned')),
        'media_count': len(payload.get('media_urls') or payload.get('media_paths') or []),
    })
    return QQBotInboundResult(202, {'accepted': True, 'queued': True, 'message_id': str(body.get('message_id') or '')})


def _read_registry() -> dict[str, Any]:
    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding='utf-8')) if REGISTRY_PATH.exists() else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault('users', {})
    data.setdefault('groups', {})
    return data


def _write_registry(data: dict[str, Any]) -> None:
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY_PATH.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(REGISTRY_PATH)


def _explicit_map(kind: str, cfg: dict[str, Any]) -> dict[str, str]:
    identity = cfg.get('identity') if isinstance(cfg.get('identity'), dict) else {}
    key = 'users' if kind == 'user' else 'groups'
    raw = identity.get(key) if isinstance(identity.get(key), dict) else {}
    return {
        str(native).strip(): str(canonical).strip()
        for native, canonical in raw.items()
        if str(native).strip() and str(canonical).strip()
    }


def _known_canonical_identity(kind: str, native_id: Any, cfg: dict[str, Any]) -> str:
    native = str(native_id or '').strip()
    if not native:
        return ''
    normalized_kind = 'group' if kind == 'group' else 'user'
    explicit = _explicit_map(normalized_kind, cfg)
    if native in explicit:
        return explicit[native]
    with _LOCK:
        registry = _read_registry()
    bucket = registry.get('groups' if normalized_kind == 'group' else 'users')
    item = bucket.get(native) if isinstance(bucket, dict) and isinstance(bucket.get(native), dict) else {}
    return str(item.get('canonical_id') or '').strip()


def _onebot_webhook_runtime_active(snowluma_cfg: dict[str, Any]) -> bool:
    snowluma = snowluma_cfg.get('snowluma') if isinstance(snowluma_cfg.get('snowluma'), dict) else {}
    webhook = snowluma.get('webhook') if isinstance(snowluma.get('webhook'), dict) else {}
    if webhook.get('enabled') is False:
        return False
    runtime = str(snowluma.get('runtime') or 'snowluma').strip().lower()
    return runtime in {'snowluma', 'onebot'}


def qqbot_onebot_overlap_suppression(
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any] | None = None,
    snowluma_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    qqbot_cfg = cfg if isinstance(cfg, dict) else load_qqbot_adapter_config()
    inbound = qqbot_cfg.get('inbound') if isinstance(qqbot_cfg.get('inbound'), dict) else {}
    if inbound.get('suppress_when_onebot_runtime_active') is False:
        return {'suppressed': False, 'reason': 'qqbot_overlap_suppression_disabled'}
    if str(payload.get('scene') or '').strip() != 'group':
        return {'suppressed': False, 'reason': 'not_group_message'}
    native_group_id = str(payload.get('group_openid') or '').strip()
    if not native_group_id:
        return {'suppressed': False, 'reason': 'missing_native_group'}
    group_id = _known_canonical_identity('group', native_group_id, qqbot_cfg)
    if not group_id:
        return {'suppressed': False, 'reason': 'unmapped_group'}
    current_snowluma_cfg = snowluma_cfg if isinstance(snowluma_cfg, dict) else load_snowluma_adapter_config()
    if not _onebot_webhook_runtime_active(current_snowluma_cfg):
        return {'suppressed': False, 'reason': 'onebot_runtime_inactive', 'group_id': group_id}
    return {
        'suppressed': True,
        'reason': 'onebot_runtime_active',
        'group_id': group_id,
        'native_group_id': native_group_id,
    }


def _virtual_numeric_id(kind: str, native_id: str, used: set[str]) -> str:
    # Unknown native identities still need a stable decimal container id so
    # the normalized event remains compatible with the OneBot/QQA contract.
    digest = hashlib.sha256(f'qqbot:{kind}:{native_id}'.encode('utf-8')).digest()
    candidate = 9_000_000_000 + (int.from_bytes(digest[:8], 'big') % 900_000_000)
    while str(candidate) in used:
        candidate += 1
        if candidate >= 9_900_000_000:
            candidate = 9_000_000_000
    return str(candidate)


def _sender_name_profile_id(sender_name: str) -> str:
    """Build a stable non-numeric profile key from a QQ display name."""
    normalized = ' '.join(str(sender_name or '').split()).casefold()
    if not normalized:
        return ''
    digest = hashlib.sha256(f'qqbot:sender-name:{normalized}'.encode('utf-8')).hexdigest()[:20]
    return f'qqname_{digest}'


def _retired_virtual_user_ids(registry: dict[str, Any]) -> set[str]:
    users = registry.get('users') if isinstance(registry.get('users'), dict) else {}
    retired: set[str] = set()
    for item in users.values():
        if not isinstance(item, dict):
            continue
        if str(item.get('source') or '') in {'qqbot_virtual', 'sender_name_profile'}:
            value = str(item.get('canonical_id') or '').strip()
            if value:
                retired.add(value)
        value = str(item.get('retired_virtual_id') or '').strip()
        if value:
            retired.add(value)
    return retired


def _resolve_historical_user_id(*, sender_name: str, group_id: str, registry: dict[str, Any]) -> dict[str, Any] | None:
    if not str(sender_name or '').strip() or not str(group_id or '').strip():
        return None
    from qq_agent_service.app.user_profile_service import resolve_user_id_by_exact_alias

    return resolve_user_id_by_exact_alias(
        group_id=str(group_id),
        alias=str(sender_name),
        excluded_user_ids=_retired_virtual_user_ids(registry),
    )


def canonical_identity(kind: str, native_id: Any, *, sender_name: str = '', group_id: str = '') -> str:
    native = str(native_id or '').strip()
    if not native:
        return ''
    normalized_kind = 'group' if kind == 'group' else 'user'
    cfg = load_qqbot_adapter_config()
    explicit = _explicit_map(normalized_kind, cfg)
    if native in explicit:
        canonical = explicit[native]
    elif normalized_kind == 'user':
        from qq_agent_service.app.user_profile_service import resolve_user_id_by_external_identity

        with _LOCK:
            registry = _read_registry()
        bucket = registry.get('users') if isinstance(registry.get('users'), dict) else {}
        existing = bucket.get(native) if isinstance(bucket.get(native), dict) else {}
        existing_source = str(existing.get('source') or '')
        existing_canonical = str(existing.get('canonical_id') or '').strip()
        external_match = resolve_user_id_by_external_identity(provider='qqbot', external_id=native)
        external_canonical = str((external_match or {}).get('user_id') or '').strip()
        provisional_external_match = bool(
            external_canonical
            and existing_source == 'qqbot_virtual'
            and existing_canonical == external_canonical
        )
        if external_canonical and not (
            provisional_external_match and str(sender_name or '').strip() and str(group_id or '').strip()
        ):
            canonical = external_canonical
            bucket[native] = {
                **existing,
                'canonical_id': canonical,
                'source': existing_source if provisional_external_match else 'profile_external_id',
                **({'sender_name': str(sender_name or '')[:80]} if sender_name else {}),
                **({'group_id': str(group_id or '')[:64]} if group_id else {}),
            }
            registry['users'] = bucket
            with _LOCK:
                _write_registry(registry)
        elif existing_canonical and existing_source not in {'qqbot_virtual', 'sender_name_profile'}:
            canonical = existing_canonical
        else:
            resolved = _resolve_historical_user_id(sender_name=sender_name, group_id=group_id, registry=registry)
            canonical = str((resolved or {}).get('user_id') or '').strip()
            if resolved:
                source = 'sender_name_exact'
            elif str(sender_name or '').strip():
                canonical = existing_canonical if existing_source == 'sender_name_profile' else _sender_name_profile_id(sender_name)
                source = 'sender_name_profile'
            else:
                canonical = existing_canonical if existing_source in {'qqbot_virtual', 'sender_name_profile'} else ''
                if not canonical:
                    used = {
                        str(item.get('canonical_id') or '').strip()
                        for values in (registry.get('users'), registry.get('groups'))
                        for item in ((values or {}).values() if isinstance(values, dict) else [])
                        if isinstance(item, dict)
                    }
                    canonical = _virtual_numeric_id('user', native, used)
                source = existing_source if canonical and existing_source == 'sender_name_profile' else 'qqbot_virtual'
            retired_virtual_id = existing_canonical if existing_source == 'qqbot_virtual' else ''
            retired_sender_name_profile_id = (
                existing_canonical
                if existing_source == 'sender_name_profile' and resolved and existing_canonical != canonical
                else ''
            )
            bucket[native] = {
                **existing,
                'canonical_id': canonical,
                'source': source,
                **({'sender_name': str(sender_name or '')[:80]} if sender_name else {}),
                **({'group_id': str(group_id or '')[:64]} if group_id else {}),
                'evidence_sources': [str(item or '') for item in list((resolved or {}).get('sources') or [])],
                **({'retired_virtual_id': retired_virtual_id} if retired_virtual_id else {}),
                **({'retired_sender_name_profile_id': retired_sender_name_profile_id} if retired_sender_name_profile_id else {}),
            }
            registry['users'] = bucket
            with _LOCK:
                _write_registry(registry)
    else:
        with _LOCK:
            registry = _read_registry()
            bucket_name = 'groups' if normalized_kind == 'group' else 'users'
            bucket = registry.get(bucket_name) if isinstance(registry.get(bucket_name), dict) else {}
            existing = bucket.get(native) if isinstance(bucket.get(native), dict) else {}
            canonical = str(existing.get('canonical_id') or '').strip()
            if not canonical:
                used = {
                    str(item.get('canonical_id') or '').strip()
                    for values in (registry.get('users'), registry.get('groups'))
                    for item in ((values or {}).values() if isinstance(values, dict) else [])
                    if isinstance(item, dict)
                }
                canonical = _virtual_numeric_id(normalized_kind, native, used)
                bucket[native] = {'canonical_id': canonical, 'source': 'qqbot_virtual'}
                registry[bucket_name] = bucket
                _write_registry(registry)
    with _LOCK:
        registry = _read_registry()
        bucket_name = 'groups' if normalized_kind == 'group' else 'users'
        bucket = registry.get(bucket_name) if isinstance(registry.get(bucket_name), dict) else {}
        current = bucket.get(native) if isinstance(bucket.get(native), dict) else {}
        source = 'explicit_config' if native in explicit else str(current.get('source') or ('qqbot_virtual' if normalized_kind == 'group' else 'sender_name_profile'))
        if str(current.get('canonical_id') or '') != canonical or current.get('source') != source:
            bucket[native] = {
                **current,
                'canonical_id': canonical,
                'source': source,
            }
            registry[bucket_name] = bucket
            _write_registry(registry)
    return canonical


def native_identity(kind: str, canonical_id: Any) -> str:
    canonical = str(canonical_id or '').strip()
    if not canonical:
        return ''
    normalized_kind = 'group' if kind == 'group' else 'user'
    cfg = load_qqbot_adapter_config()
    for native, mapped in _explicit_map(normalized_kind, cfg).items():
        if mapped == canonical:
            return native
    with _LOCK:
        registry = _read_registry()
    bucket = registry.get('groups' if normalized_kind == 'group' else 'users')
    if not isinstance(bucket, dict):
        return ''
    for native, item in bucket.items():
        if isinstance(item, dict) and str(item.get('canonical_id') or '').strip() == canonical:
            return str(native)
    return ''


def is_qqbot_self(native_user_id: Any) -> bool:
    cfg = load_qqbot_adapter_config()
    identity = cfg.get('identity') if isinstance(cfg.get('identity'), dict) else {}
    self_openids = {str(item).strip() for item in (identity.get('self_openids') or []) if str(item).strip()}
    return str(native_user_id or '').strip() in self_openids


def is_trusted_qqbot_identity(native_user_id: Any, native_group_id: Any = '') -> bool:
    cfg = load_qqbot_adapter_config()
    native_user = str(native_user_id or '').strip()
    user_mapped = native_user in _explicit_map('user', cfg)
    if not user_mapped:
        registry = _read_registry()
        users = registry.get('users') if isinstance(registry.get('users'), dict) else {}
        item = users.get(native_user) if isinstance(users.get(native_user), dict) else {}
        user_mapped = bool(
            str(item.get('canonical_id') or '').strip()
            and str(item.get('source') or '') in {
                'qqbot_virtual', 'sender_name_exact', 'sender_name_profile', 'explicit_config', 'profile_external_id'
            }
        )
    native_group = str(native_group_id or '').strip()
    group_mapped = not native_group or native_group in _explicit_map('group', cfg)
    return bool(user_mapped and group_mapped)


def _media_segment(media_type: str, path: str, url: str) -> dict[str, Any] | None:
    value = str(url or path or '').strip()
    if not value:
        return None
    kind = str(media_type or '').lower()
    if kind.startswith('image/'):
        return {'type': 'image', 'data': {'url': value, 'file': value}}
    if kind.startswith('audio/'):
        return {'type': 'record', 'data': {'url': value, 'file': value}}
    if kind.startswith('video/'):
        return {'type': 'video', 'data': {'url': value, 'file': value}}
    return {'type': 'file', 'data': {'url': value, 'file': value}}


def _canonical_mentioned_users(native_mentions: list[Any], *, group_id: str) -> list[dict[str, str]]:
    users: list[dict[str, str]] = []
    seen: set[str] = set()
    from qq_agent_service.app.user_profile_service import link_user_external_identity, load_user_profile

    for raw_mention in native_mentions:
        mention = raw_mention if isinstance(raw_mention, dict) else {}
        native_id = str(
            mention.get('openid') or mention.get('member_openid') or mention.get('user_openid')
            or mention.get('id') or raw_mention or ''
        ).strip()
        target_name = str(mention.get('name') or mention.get('username') or mention.get('nickname') or '').strip()
        if not native_id or native_id in seen or is_qqbot_self(native_id):
            continue
        seen.add(native_id)
        canonical_id = canonical_identity(
            'user', native_id, sender_name=target_name, group_id=group_id
        )
        if not canonical_id:
            continue
        if target_name:
            link_user_external_identity(
                canonical_id,
                provider='qqbot',
                external_id=native_id,
                display_name=target_name,
                group_id=group_id,
            )
        profile = load_user_profile(canonical_id)
        display_name = target_name or str(profile.get('display_name') or '').strip() or canonical_id
        users.append({
            'native_id': native_id,
            'canonical_id': canonical_id,
            'display_name': display_name[:80],
        })
    return users


def _strip_native_mentions(text: str, native_ids: list[str]) -> str:
    cleaned = str(text or '')
    for native_id in native_ids:
        cleaned = re.sub(rf'<@!?{re.escape(native_id)}>', ' ', cleaned, flags=re.IGNORECASE)
    return re.sub(r'\s+', ' ', cleaned).strip()


def _target_at_segment(mentioned_user: dict[str, str]) -> dict[str, Any]:
    return {'type': 'at', 'data': {
        'qq': mentioned_user['canonical_id'],
        'id': mentioned_user['canonical_id'],
        'name': mentioned_user['display_name'],
        'native_openid': mentioned_user['native_id'],
    }}


def _append_ordered_target_segments(
    segments: list[dict[str, Any]],
    text: str,
    mentioned_users: list[dict[str, str]],
) -> None:
    """Replace native QQ mention tokens without moving their text position."""
    by_native = {
        str(item.get('native_id') or '').casefold(): item
        for item in mentioned_users
        if str(item.get('native_id') or '').strip()
    }
    emitted: set[str] = set()
    cursor = 0
    for match in re.finditer(r'<@!?([A-Za-z0-9._-]+)>', str(text or '')):
        prefix = str(text or '')[cursor:match.start()]
        if prefix:
            segments.append({'type': 'text', 'data': {'text': prefix}})
        native_key = str(match.group(1) or '').casefold()
        mentioned_user = by_native.get(native_key)
        if mentioned_user:
            segments.append(_target_at_segment(mentioned_user))
            emitted.add(native_key)
        else:
            segments.append({'type': 'text', 'data': {'text': match.group(0)}})
        cursor = match.end()
    suffix = str(text or '')[cursor:]
    if suffix:
        segments.append({'type': 'text', 'data': {'text': suffix}})
    # Some official QQBot events expose a structured mention after removing its
    # raw token. Keep the command prefix intact and append that target.
    for native_key, mentioned_user in by_native.items():
        if native_key in emitted:
            continue
        if segments and segments[-1].get('type') == 'text':
            current = str((segments[-1].get('data') or {}).get('text') or '')
            if current and not current[-1].isspace():
                segments.append({'type': 'text', 'data': {'text': ' '}})
        segments.append(_target_at_segment(mentioned_user))


def qqbot_payload_to_snowluma(payload: dict[str, Any]) -> dict[str, Any]:
    scene = 'group' if str(payload.get('scene') or '').strip() == 'group' else 'private'
    native_user_id = str(payload.get('sender_openid') or '').strip()
    native_group_id = str(payload.get('group_openid') or '').strip()
    group_id = canonical_identity('group', native_group_id) if scene == 'group' else ''
    display_name = str(payload.get('sender_name') or '').strip()
    sender_card = str(payload.get('sender_card') or payload.get('member_card') or payload.get('group_card') or '').strip()
    user_id = canonical_identity('user', native_user_id, sender_name=display_name, group_id=group_id)
    if not user_id:
        raise QQBotUserIdentityUnresolved(native_user_id, display_name, group_id)
    from qq_agent_service.app.user_profile_service import link_user_external_identity
    link_user_external_identity(
        user_id,
        provider='qqbot',
        external_id=native_user_id,
        display_name=display_name,
        group_id=group_id,
    )
    cfg = load_qqbot_adapter_config()
    identity = cfg.get('identity') if isinstance(cfg.get('identity'), dict) else {}
    self_id = str(identity.get('legacy_bot_id') or '2267236706').strip()
    text = str(payload.get('text') or '')
    mentioned = bool(payload.get('mentioned')) if scene == 'group' else True
    segments: list[dict[str, Any]] = []
    reply_to_id = str(payload.get('reply_to_id') or '').strip()
    reply_to_body = str(payload.get('reply_to_body') or '').strip()
    if reply_to_id:
        reply_data = {'id': reply_to_id}
        if reply_to_body:
            reply_data['text'] = reply_to_body
            reply_data['content'] = reply_to_body
        segments.append({'type': 'reply', 'data': reply_data})
    if scene == 'group' and mentioned:
        segments.append({'type': 'at', 'data': {'qq': self_id}})
        segments.append({'type': 'text', 'data': {'text': ' '}})
    native_mentions = (
        list(payload.get('mentioned_users') or [])
        if isinstance(payload.get('mentioned_users'), list) and payload.get('mentioned_users')
        else list(payload.get('mentioned_user_ids') or [])
    )
    mentioned_users = _canonical_mentioned_users(native_mentions, group_id=group_id)
    _append_ordered_target_segments(segments, text, mentioned_users)
    text = _strip_native_mentions(text, [item['native_id'] for item in mentioned_users])
    media_paths = payload.get('media_paths') if isinstance(payload.get('media_paths'), list) else []
    media_urls = payload.get('media_urls') if isinstance(payload.get('media_urls'), list) else []
    media_types = payload.get('media_types') if isinstance(payload.get('media_types'), list) else []
    for index in range(max(len(media_paths), len(media_urls), len(media_types))):
        segment = _media_segment(
            str(media_types[index] if index < len(media_types) else ''),
            str(media_paths[index] if index < len(media_paths) else ''),
            str(media_urls[index] if index < len(media_urls) else ''),
        )
        if segment:
            segments.append(segment)
    display_name = display_name or str(user_id)
    event: dict[str, Any] = {
        'post_type': 'message',
        'message_type': scene,
        'sub_type': 'normal',
        'message_id': str(payload.get('message_id') or '').strip(),
        'self_id': self_id,
        'user_id': user_id,
        'time': int(payload.get('timestamp_seconds') or 0),
        'message_format': 'array',
        'message': segments,
        'raw_message': text,
        'nickname': display_name,
        'sender': {
            'user_id': user_id,
            'nickname': display_name,
            'card': sender_card,
            'role': '',
            'title': '',
        },
        '_qqa_transport': 'qqbot',
        '_qqa_native_user_id': native_user_id,
        '_qqa_native_group_id': native_group_id,
        '_qqa_account_id': str(payload.get('account_id') or 'default'),
        '_qqa_explicitly_mentioned': mentioned,
        '_qqa_identity_trusted': is_trusted_qqbot_identity(native_user_id, native_group_id),
        '_qqa_mentioned_user_ids': [item['canonical_id'] for item in mentioned_users],
    }
    if group_id:
        event['group_id'] = group_id
    return event
