"""Composition boundary for the QQ adapter selected by the AIR runtime.

Provider protocol, account policy, and client implementations deliberately stay
with their provider modules.  This module only binds the selected provider to
the provider-neutral surface consumed by :mod:`app.main`.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import os
import re
import threading
from types import MappingProxyType
from typing import Any, Awaitable, Callable, Mapping

import yaml


_HTTP_FIELD_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_ACTIVE_RUNTIME_LOCK = threading.RLock()
_ACTIVE_RUNTIME: 'AIRdapterRuntime | None' = None


@dataclass(frozen=True, slots=True)
class AdapterAuth:
    """Inbound authentication material projected from the selected adapter."""

    enabled: bool
    header_name: str
    token: str


@dataclass(frozen=True, slots=True)
class AIRdapterActions:
    """Provider-owned action capability for the one selected AIR adapter."""

    dispatch: Callable[[str, Mapping[str, Any]], Mapping[str, Any]]

    def invoke(self, action: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        value = self.dispatch(str(action or '').strip(), MappingProxyType(dict(payload or {})))
        if not isinstance(value, Mapping):
            raise RuntimeError('adapter_action_result_invalid')
        return dict(value)


@dataclass(frozen=True, slots=True)
class AIRdapterRuntime:
    """The complete provider-neutral dependency surface used by ``app.main``."""

    provider_id: str
    provider_config: Mapping[str, Any]
    auth: AdapterAuth
    adapter: Any
    client: Any
    message_to_text: Callable[[Any], str]
    parse_segments: Callable[[Any], list[dict[str, Any]]]
    normalize_event: Callable[[dict[str, Any], str], dict[str, Any]]
    validate_inbound_account: Callable[[Any], tuple[bool, str, dict[str, Any]]]
    is_self_user_id: Callable[[Any], bool]
    self_user_ids: Callable[[], set[str]]
    inbound_admitter: Callable[..., Any]
    enrich_admitted_envelope: Callable[[dict[str, Any], Any], dict[str, Any]]
    reply_target_resolver: Callable[..., tuple[bool, dict[str, Any]]]
    inbound_route_classifier: Callable[..., Any]
    inbound_delivery_context: Callable[[Mapping[str, Any]], dict[str, Any]]
    observed_reply_delivery_context: Callable[[Mapping[str, Any]], dict[str, Any]]
    group_reply_formatter: Callable[[str, str, str, Mapping[str, Any] | None], str]
    qqbot_inbound_handler: Callable[..., Awaitable[Any]]
    actions: AIRdapterActions

    def perform_action(self, action: str, **payload: Any) -> dict[str, Any]:
        return self.actions.invoke(action, payload)

    def route_key_for_message_type(self, message_type: Any) -> str:
        mapping = self.provider_config.get('mapping')
        if not isinstance(mapping, Mapping):
            raise RuntimeError('adapter_runtime_mapping_unavailable')
        key = 'group_scene_route' if str(message_type or '').strip() == 'group' else 'private_scene_route'
        route_key = str(mapping.get(key) or '').strip()
        if not route_key:
            raise RuntimeError(f'adapter_runtime_route_unavailable:{key}')
        return route_key

    def outbound_payload(self, envelope: dict[str, Any], *, scene: str) -> dict[str, Any]:
        return self.adapter.to_outbound_payload(
            envelope,
            {self.provider_id: {'message_scene': 'group' if scene == 'group' else 'private'}},
        )

    def inbound_delivery_projection(self, envelope: Mapping[str, Any]) -> dict[str, Any]:
        return self.inbound_delivery_context(envelope)

    def classify_inbound_event(self, event: Mapping[str, Any], *, fallback_self_id: Any = '') -> Any:
        return self.inbound_route_classifier(event, fallback_self_id=fallback_self_id)

    def observed_reply_delivery_projection(self, envelope: Mapping[str, Any]) -> dict[str, Any]:
        return self.observed_reply_delivery_context(envelope)

    def format_group_reply(
        self,
        reply: str,
        user_id: str,
        scene: str,
        delivery_context: Mapping[str, Any] | None = None,
    ) -> str:
        return self.group_reply_formatter(reply, user_id, scene, delivery_context)

    def outbound_target(self, scene: str) -> dict[str, str]:
        return {
            'system': self.provider_id,
            'route_key': self.route_key_for_message_type('group' if scene == 'group' else 'private'),
        }

    def inbound_request_authorized(self, header_token: Any, query_token: Any) -> bool:
        if not self.auth.enabled:
            return True
        expected = self.auth.token
        return str(header_token or '') == expected or str(query_token or '') == expected

    def admit_inbound(
        self,
        body: Mapping[str, Any],
        *,
        requested_transport: Any,
    ) -> Any:
        runtime_getter = getattr(self.client, 'effective_runtime', None)
        effective_runtime = runtime_getter() if callable(runtime_getter) else self.provider_id
        return self.inbound_admitter(
            body,
            requested_transport=requested_transport,
            effective_runtime=effective_runtime,
            validate_inbound_account=self.validate_inbound_account,
        )

    def normalize_admitted_event(self, event: dict[str, Any], route_key: str, admission: Any) -> dict[str, Any]:
        return self.enrich_admitted_envelope(self.normalize_event(event, route_key), admission)

    def reply_targets_self(self, message_segments: list[dict] | None, self_id: str) -> tuple[bool, dict[str, Any]]:
        return self.reply_target_resolver(
            message_segments,
            self_id,
            get_message=lambda message_id: self.client.get_msg(message_id),
            is_self_user_id=self.is_self_user_id,
        )

    async def handle_qqbot_inbound(
        self,
        *,
        headers: Mapping[str, Any],
        read_json: Callable[[], Awaitable[Any]],
        submit_to_air: Callable[[dict[str, Any], str], Awaitable[Any]],
        audit: Callable[[str, dict[str, Any]], None],
    ) -> Any:
        return await self.qqbot_inbound_handler(
            headers=headers,
            read_json=read_json,
            snowluma_config={self.provider_id: dict(self.provider_config)},
            submit_to_air=submit_to_air,
            audit=audit,
        )

    def with_auth_enabled(self, enabled: bool) -> 'AIRdapterRuntime':
        """Return a testable immutable projection with inbound auth toggled."""
        return replace(self, auth=replace(self.auth, enabled=bool(enabled)))

    def with_client(self, client: Any) -> 'AIRdapterRuntime':
        """Return a testable immutable projection with a replacement client."""
        return replace(self, client=client)

    def with_inbound_account_validator(
        self,
        validator: Callable[[Any], tuple[bool, str, dict[str, Any]]],
    ) -> 'AIRdapterRuntime':
        """Return a testable immutable projection with account validation injected."""
        return replace(self, validate_inbound_account=validator)

    def with_event_normalizer(
        self,
        normalizer: Callable[[dict[str, Any], str], dict[str, Any]],
    ) -> 'AIRdapterRuntime':
        """Return a testable immutable projection with inbound normalization injected."""
        return replace(self, normalize_event=normalizer)


def _selected_adapter_id(adapter_id: str | None) -> str:
    selected = str(adapter_id if adapter_id is not None else os.getenv('ALYX_INBOUND_ADAPTER', 'snowluma')).strip().lower()
    if selected not in {'snowluma', 'napcat'}:
        raise RuntimeError(f'unsupported_qq_adapter:{selected or "empty"}')
    return selected


def _build_snowluma_runtime(*, public_asset_url_resolver: Callable[[str, str], str | None]) -> AIRdapterRuntime:
    # These remain provider-owned imports.  The framework only consumes the
    # returned runtime surface and never parses provider configuration itself.
    from app.adapters.qqbot_adapter import handle_qqbot_inbound
    from app.adapters.snowluma_adapter import SnowlumaAdapter, parse_snowluma_segments, snowluma_message_to_text
    from app.adapters.snowluma_inbound import (
        admit_snowluma_inbound,
        classify_snowluma_inbound_event,
        enrich_snowluma_admitted_envelope,
        format_group_reply,
        inbound_delivery_context,
        normalize_snowluma_event,
        observed_reply_delivery_context,
        reply_targets_snowluma_self,
    )

    from alyx_interaction_runtime.app.config_service import get_snowluma_adapter_config_path
    from alyx_interaction_runtime.app.snowluma_account_runtime import bot_user_ids, is_bot_user_id, validate_snowluma_inbound_account
    from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client

    raw_config = yaml.safe_load(get_snowluma_adapter_config_path().read_text(encoding='utf-8')) or {}
    provider_config = raw_config.get('snowluma') if isinstance(raw_config, dict) else None
    if not isinstance(provider_config, dict):
        raise RuntimeError('adapter_runtime_snowluma_config_invalid')
    auth_config = provider_config.get('auth')
    if not isinstance(auth_config, dict):
        raise RuntimeError('adapter_runtime_snowluma_auth_invalid')
    enabled = auth_config.get('enabled')
    if not isinstance(enabled, bool):
        raise RuntimeError('adapter_runtime_snowluma_auth_enabled_invalid')
    header_name = auth_config.get('header_name')
    if not isinstance(header_name, str) or not _HTTP_FIELD_NAME_RE.fullmatch(header_name):
        raise RuntimeError('adapter_runtime_snowluma_auth_header_invalid')
    token = os.getenv('ALYX_SNOWLUMA_WEBHOOK_TOKEN') or auth_config.get('token')
    if not isinstance(token, str) or (enabled and not token.strip()):
        raise RuntimeError('adapter_runtime_snowluma_auth_token_invalid')
    client = get_snowluma_client()
    from app.adapters.snowluma_adapter import build_snowluma_action_dispatcher

    return AIRdapterRuntime(
        provider_id='snowluma',
        provider_config=MappingProxyType(dict(provider_config)),
        auth=AdapterAuth(
            enabled=enabled,
            header_name=header_name,
            token=token,
        ),
        adapter=SnowlumaAdapter(raw_config, public_asset_url_resolver=public_asset_url_resolver),
        client=client,
        message_to_text=snowluma_message_to_text,
        parse_segments=parse_snowluma_segments,
        normalize_event=normalize_snowluma_event,
        validate_inbound_account=validate_snowluma_inbound_account,
        is_self_user_id=is_bot_user_id,
        self_user_ids=bot_user_ids,
        inbound_admitter=admit_snowluma_inbound,
        enrich_admitted_envelope=enrich_snowluma_admitted_envelope,
        reply_target_resolver=reply_targets_snowluma_self,
        inbound_route_classifier=classify_snowluma_inbound_event,
        inbound_delivery_context=inbound_delivery_context,
        observed_reply_delivery_context=observed_reply_delivery_context,
        group_reply_formatter=format_group_reply,
        qqbot_inbound_handler=handle_qqbot_inbound,
        actions=AIRdapterActions(build_snowluma_action_dispatcher(client, container_name=str(provider_config.get('container_name') or ''), file_mount=provider_config.get('file_mount'))),
    )


def _build_napcat_runtime(*, public_asset_url_resolver: Callable[[str, str], str | None]) -> AIRdapterRuntime:
    """Build the provider-owned NapCat runtime without SnowLuma fallback."""
    from app.adapters.napcat_adapter import NapCatAdapter, napcat_message_to_text, parse_napcat_segments
    from app.adapters.napcat_client import get_napcat_client
    from app.adapters.napcat_inbound import (
        admit_napcat_inbound, classify_napcat_inbound_event, enrich_napcat_admitted_envelope,
        format_group_reply, inbound_delivery_context, normalize_napcat_event,
        observed_reply_delivery_context, reply_targets_napcat_self,
    )
    from alyx_interaction_runtime.app.config_service import get_napcat_adapter_config_path

    raw_config = yaml.safe_load(get_napcat_adapter_config_path().read_text(encoding='utf-8')) or {}
    provider_config = raw_config.get('napcat') if isinstance(raw_config, dict) else None
    if not isinstance(provider_config, dict):
        raise RuntimeError('adapter_runtime_napcat_config_invalid')
    auth_config = provider_config.get('auth')
    if not isinstance(auth_config, dict) or not isinstance(auth_config.get('enabled'), bool):
        raise RuntimeError('adapter_runtime_napcat_auth_invalid')
    header_name = auth_config.get('header_name')
    token = auth_config.get('token')
    if not isinstance(header_name, str) or not _HTTP_FIELD_NAME_RE.fullmatch(header_name):
        raise RuntimeError('adapter_runtime_napcat_auth_header_invalid')
    if not isinstance(token, str) or (auth_config['enabled'] and not token.strip()):
        raise RuntimeError('adapter_runtime_napcat_auth_token_invalid')
    self_id = str(provider_config.get('self_id') or '').strip()
    if not self_id.isdigit():
        raise RuntimeError('adapter_runtime_napcat_self_id_invalid')
    if not str(provider_config.get('onebot_base') or '').strip().startswith(('http://', 'https://')):
        raise RuntimeError('adapter_runtime_napcat_onebot_base_invalid')

    def validate_inbound_account(observed: Any) -> tuple[bool, str, dict[str, Any]]:
        value = str(observed or '').strip()
        return (value == self_id, '' if value == self_id else 'napcat_self_id_mismatch', {'self_id': self_id})

    async def reject_qqbot_inbound(**_kwargs: Any) -> Any:
        raise RuntimeError('qqbot_ingress_unavailable_for_napcat')

    client = get_napcat_client()
    from app.adapters.napcat_adapter import build_napcat_action_dispatcher

    return AIRdapterRuntime(
        provider_id='napcat', provider_config=MappingProxyType(dict(provider_config)),
        auth=AdapterAuth(enabled=auth_config['enabled'], header_name=header_name, token=token),
        adapter=NapCatAdapter(raw_config, public_asset_url_resolver=public_asset_url_resolver),
        client=client, message_to_text=napcat_message_to_text,
        parse_segments=parse_napcat_segments, normalize_event=normalize_napcat_event,
        validate_inbound_account=validate_inbound_account, is_self_user_id=lambda value: str(value or '').strip() == self_id,
        self_user_ids=lambda: {self_id},
        inbound_admitter=admit_napcat_inbound, enrich_admitted_envelope=enrich_napcat_admitted_envelope,
        reply_target_resolver=reply_targets_napcat_self, inbound_route_classifier=classify_napcat_inbound_event,
        inbound_delivery_context=inbound_delivery_context, observed_reply_delivery_context=observed_reply_delivery_context,
        group_reply_formatter=format_group_reply, qqbot_inbound_handler=reject_qqbot_inbound,
        actions=AIRdapterActions(build_napcat_action_dispatcher(client)),
    )


def build_qq_adapter_runtime(
    *,
    public_asset_url_resolver: Callable[[str, str], str | None],
    adapter_id: str | None = None,
) -> AIRdapterRuntime:
    """Build the one configured QQ adapter runtime; unsupported choices fail closed."""

    selected = _selected_adapter_id(adapter_id)
    if selected == 'snowluma':
        return _build_snowluma_runtime(public_asset_url_resolver=public_asset_url_resolver)
    if selected == 'napcat':
        return _build_napcat_runtime(public_asset_url_resolver=public_asset_url_resolver)
    raise AssertionError('unreachable selected adapter')


def register_active_qq_adapter_runtime(runtime: AIRdapterRuntime) -> AIRdapterRuntime:
    """Register the one selected runtime for framework action consumers.

    ``app.main`` constructs the runtime with its manifest-bound asset resolver.
    Framework services consume this registered instance instead of resolving a
    second provider client on their own.  The registration is intentionally
    process-local: an AIR container has exactly one selected adapter.
    """
    if not isinstance(runtime, AIRdapterRuntime):
        raise TypeError('active_adapter_runtime_invalid')
    global _ACTIVE_RUNTIME
    with _ACTIVE_RUNTIME_LOCK:
        _ACTIVE_RUNTIME = runtime
    return runtime


def active_qq_adapter_runtime() -> AIRdapterRuntime:
    """Return the process's explicitly registered selected adapter runtime."""
    with _ACTIVE_RUNTIME_LOCK:
        runtime = _ACTIVE_RUNTIME
    if runtime is None:
        raise RuntimeError('active_adapter_runtime_unregistered')
    return runtime


def active_qq_adapter_client() -> Any:
    """Return the action client owned by the selected adapter runtime."""
    return active_qq_adapter_runtime().client
