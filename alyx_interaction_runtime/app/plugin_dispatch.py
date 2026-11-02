from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from typing import Any, Callable

from alyx_plugin_runtime import PluginRuntime
from alyx_plugin_sdk import PluginServices

from alyx_interaction_runtime.app.audit_logger import audit as plugin_audit
from alyx_interaction_runtime.app.config_service import resolve_plugin_config_path
from alyx_interaction_runtime.app.framework_bridge import build_framework_bridge
from alyx_interaction_runtime.app.multimodal_service_adapter import build_multimodal_service


def _audit_plugin_event(event_type: str, payload: dict[str, Any]) -> None:
    plugin_audit(event_type, **payload)


def _configured_qqma_prompt_fragment_collector(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Defer the canonical collector lookup until a configured plugin needs it."""
    return collect_qqma_prompt_fragments(payload)


_PLUGIN_RUNTIME = PluginRuntime(config_path=resolve_plugin_config_path(), services=PluginServices(
    logger=_audit_plugin_event,
    framework=build_framework_bridge(),
    multimodal=build_multimodal_service(),
    qqma_prompt_fragment_collector=_configured_qqma_prompt_fragment_collector,
))


def configured_plugin_service(name: str) -> Any:
    """Resolve one configured plugin service through AIR's generic runtime."""
    service = _PLUGIN_RUNTIME.get_service(str(name or '').strip())
    if service is None:
        raise RuntimeError(f'configured_plugin_service_unavailable:{name}')
    return service
_QQMA_PROMPT_SLOT = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
_QQMA_PROMPT_PRIORITY_MIN = 1
_QQMA_PROMPT_PRIORITY_MAX = 99
_QQMA_PROMPT_MAX_FRAGMENTS_PER_PLUGIN = 8
_QQMA_PROMPT_MAX_LINES_PER_FRAGMENT = 19
_QQMA_PROMPT_MAX_LINE_CHARS = 600
_QQMA_PROMPT_MAX_SOURCE_FACTS_PER_PLUGIN = 10
_QQMA_PROMPT_MAX_SOURCE_FACT_BYTES = 4_096
_QQMA_CONTEXT_KEY = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
_QQMA_CONTEXT_MAX_BYTES = 16_000
_QQMA_EXECUTION_LANE = re.compile(r'^[a-z][a-z0-9_-]{0,63}$')
_QQMA_EXECUTION_IMAGE_ROLE = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
_QQMA_EXECUTION_AGENT_ID = re.compile(r'^[a-z][a-z0-9_-]{0,63}$')
_QQMA_EXECUTION_PROFILE_KEYS = frozenset({
    'session_lane', 'message_mode', 'force_direct_image', 'image_source_role',
    'source_facts_mode', 'extra_system_prompt', 'request_context',
    'prompt_fragments', 'allow_group_model_override', 'agent_id', 'delivery_policy',
})
_QQMA_EXECUTION_MESSAGE_MODES = frozenset({'prompt_plan', 'current_user_message'})
_QQMA_EXECUTION_SOURCE_FACTS_MODES = frozenset({'original', 'selected_image_facts'})
_QQMA_EXECUTION_PROMPT_MAX_CHARS = 16_000
_QQMA_EXECUTION_DELIVERY_POLICY_KEYS = frozenset({
    'suppress_final_output', 'suppress_terminal_failure_notice', 'suppress_typing_status',
})
_QQMA_OUTPUT_REPLY_MAX_CHARS = 12_000
_QQMA_OUTPUT_MAX_AUDIT_EVENTS = 32
_QQMA_OUTPUT_MAX_MEDIA = 4
_QQMA_OUTPUT_MAX_MEDIA_CHARS = 2_048
_QQMA_OUTPUT_MAX_DELIVERY_EFFECTS = 8
_QQMA_OUTPUT_MAX_BYTES = 48_000
_OUTBOUND_PRESENTATION_TOKEN = re.compile(
    r'(\[\[\s*([A-Za-z][A-Za-z0-9_-]{0,31})\s*:\s*([^\]\r\n]{1,64})\s*\]\]|\[\s*([A-Za-z][A-Za-z0-9_-]{0,31})\s*:\s*([^\]\r\n]{1,64})\s*\])',
    re.I,
)


def has_outbound_presentation_tokens(text: str, *, runtime: Any | None = None) -> bool:
    selected_runtime = runtime or _PLUGIN_RUNTIME
    namespaces = {
        str(item.get('namespace') or '').lower()
        for item in selected_runtime.outbound_presentation_token_resolvers()
        if isinstance(item, dict)
    }
    return any(
        str(match.group(2) or match.group(4) or '').strip().lower() in namespaces
        for match in _OUTBOUND_PRESENTATION_TOKEN.finditer(str(text or ''))
    )


def split_outbound_presentation_tokens(
    text: str,
    context: dict[str, Any],
    *,
    runtime: Any | None = None,
    dispatch: Callable[[str, str, dict[str, Any] | None], str | dict[str, Any] | None] | None = None,
) -> list[dict[str, str]]:
    """Resolve only manifest-declared presentation tokens to validated assets."""
    selected_runtime = runtime or _PLUGIN_RUNTIME
    resolvers = {
        str(item.get('namespace') or '').lower(): dict(item)
        for item in selected_runtime.outbound_presentation_token_resolvers()
        if isinstance(item, dict)
    }
    source = str(text or '')
    parts: list[dict[str, str]] = []
    position = 0
    target_dispatch = dispatch or selected_runtime.dispatch_named_legacy
    for match in _OUTBOUND_PRESENTATION_TOKEN.finditer(source):
        namespace = str(match.group(2) or match.group(4) or '').strip().lower()
        token_id = str(match.group(3) or match.group(5) or '').strip()
        resolver = resolvers.get(namespace)
        if resolver is None:
            continue
        if match.start() > position:
            parts.append({'type': 'text', 'text': source[position:match.start()]})
        plugin = str(resolver.get('plugin') or '')
        operation = str(resolver.get('operation') or '')
        asset_root = str(resolver.get('asset_root') or '')
        try:
            decision = request_plugin_decision(
                plugin,
                operation,
                {'namespace': namespace, 'token_id': token_id, 'context': deepcopy(context if isinstance(context, dict) else {})},
                dispatch=target_dispatch,
            )
            asset = decision.get('asset') if isinstance(decision, dict) else None
            if not (
                isinstance(decision, dict)
                and set(decision) == {'outcome', 'asset'}
                and decision.get('outcome') == 'resolved'
                and isinstance(asset, dict)
                and set(asset) == {'path'}
                and isinstance(asset.get('path'), str)
            ):
                raise ValueError('presentation_token_receipt_invalid')
            path = selected_runtime.resolve_configured_public_asset(asset_root, asset['path'])
            if path is None:
                raise ValueError('presentation_token_asset_invalid')
            parts.append({'type': 'asset', 'path': str(path), 'namespace': namespace, 'token_id': token_id})
        except Exception as exc:
            plugin_audit('outbound_presentation_token_dropped', plugin=plugin, namespace=namespace, error_type=exc.__class__.__name__)
        position = match.end()
    if position < len(source):
        parts.append({'type': 'text', 'text': source[position:]})
    return [part for part in parts if part.get('type') != 'text' or str(part.get('text') or '').strip()]


def _valid_qqma_context(value: Any) -> dict[str, Any] | None:
    """Accept a bounded JSON object without imposing plugin-domain schema."""
    if not isinstance(value, dict) or len(value) > 32:
        return None
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    except (TypeError, ValueError):
        return None
    return dict(value) if len(encoded.encode('utf-8')) <= _QQMA_CONTEXT_MAX_BYTES else None


def _valid_qqma_execution_delivery_policy(value: Any) -> dict[str, bool] | None:
    """Accept only transport-neutral model-turn delivery controls from a plugin."""
    if not isinstance(value, dict) or not value or set(value) - _QQMA_EXECUTION_DELIVERY_POLICY_KEYS:
        return None
    if any(type(item) is not bool for item in value.values()):
        return None
    return {str(key): bool(item) for key, item in value.items()}


def _valid_qqma_execution_profile(value: Any) -> dict[str, Any] | None:
    """Validate generic mechanics while leaving task semantics to one plugin."""
    if not isinstance(value, dict) or not value or set(value) - _QQMA_EXECUTION_PROFILE_KEYS:
        return None
    profile: dict[str, Any] = {}
    if 'session_lane' in value:
        lane = value.get('session_lane')
        if not isinstance(lane, str) or _QQMA_EXECUTION_LANE.fullmatch(lane) is None:
            return None
        profile['session_lane'] = lane
    if 'message_mode' in value:
        mode = value.get('message_mode')
        if not isinstance(mode, str) or mode not in _QQMA_EXECUTION_MESSAGE_MODES:
            return None
        profile['message_mode'] = mode
    for key in ('force_direct_image', 'allow_group_model_override'):
        if key in value:
            if type(value.get(key)) is not bool:
                return None
            profile[key] = value[key]
    if 'image_source_role' in value:
        role = value.get('image_source_role')
        if not isinstance(role, str) or _QQMA_EXECUTION_IMAGE_ROLE.fullmatch(role) is None:
            return None
        profile['image_source_role'] = role
    if 'agent_id' in value:
        agent_id = value.get('agent_id')
        if not isinstance(agent_id, str) or _QQMA_EXECUTION_AGENT_ID.fullmatch(agent_id) is None:
            return None
        profile['agent_id'] = agent_id
    if 'source_facts_mode' in value:
        mode = value.get('source_facts_mode')
        if not isinstance(mode, str) or mode not in _QQMA_EXECUTION_SOURCE_FACTS_MODES:
            return None
        profile['source_facts_mode'] = mode
    if 'extra_system_prompt' in value:
        prompt = value.get('extra_system_prompt')
        if not isinstance(prompt, str) or len(prompt) > _QQMA_EXECUTION_PROMPT_MAX_CHARS:
            return None
        profile['extra_system_prompt'] = prompt
    if 'request_context' in value:
        context = _valid_qqma_context(value.get('request_context'))
        if context is None:
            return None
        profile['request_context'] = context
    if 'prompt_fragments' in value:
        fragments = _valid_qqma_prompt_fragments(value.get('prompt_fragments'))
        if fragments is None:
            return None
        profile['prompt_fragments'] = fragments
    if 'delivery_policy' in value:
        policy = _valid_qqma_execution_delivery_policy(value.get('delivery_policy'))
        if policy is None:
            return None
        profile['delivery_policy'] = policy
    return profile


def plugin_runtime() -> PluginRuntime:
    """Return the one framework-neutral runtime instance for this process."""
    return _PLUGIN_RUNTIME


def configured_public_asset_url(local_path: str, public_base_url: str) -> str:
    """Resolve a local file through the single manifest-declared asset registry."""
    return str(_PLUGIN_RUNTIME.outbound_public_asset_url(local_path, public_base_url) or '')


def dispatch_named_plugin_legacy(
    name: str,
    content: str,
    context: dict[str, Any] | None = None,
) -> str | dict[str, Any] | None:
    return _PLUGIN_RUNTIME.dispatch_named_legacy(name, content, context)


def request_plugin_decision(
    plugin: str,
    operation: str,
    payload: dict[str, Any],
    *,
    dispatch: Callable[[str, str, dict[str, Any] | None], str | dict[str, Any] | None] | None = None,
) -> dict[str, Any] | None:
    """Invoke exactly one named internal operation and return a copied decision.

    Missing, PASS, and malformed routes deliberately collapse to ``None``.  The
    target plugin owns receipt validation; dispatch failures retain their native
    exception semantics for the caller to handle.
    """
    target_dispatch = dispatch or dispatch_named_plugin_legacy
    routed = target_dispatch(plugin, '', {
        '_alyx_internal_operation': str(operation),
        '_alyx_internal_payload': dict(payload),
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def resolve_configured_qqma_turn_policy(payload: dict[str, Any]) -> dict[str, Any]:
    """Resolve the one manifest-declared QQMA policy through the runtime facade."""
    return _PLUGIN_RUNTIME.resolve_configured_qqma_turn_policy(deepcopy(payload if isinstance(payload, dict) else {}))


def resolve_configured_qqma_turn_entitlement(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve one manifest-declared, plugin-owned QQMA turn entitlement."""
    return _PLUGIN_RUNTIME.resolve_configured_qqma_turn_entitlement(
        deepcopy(payload if isinstance(payload, dict) else {})
    )


def dispatch_configured_admitted_message_action(action: str, payload: dict[str, Any]) -> bool:
    """Dispatch one manifest-declared mechanical ingress action."""
    return _PLUGIN_RUNTIME.dispatch_configured_admitted_message_action(
        str(action or ''), deepcopy(payload if isinstance(payload, dict) else {})
    )


def resolve_configured_admitted_message_action_receipt(action: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Dispatch one declared write action and return its validated structured receipt."""
    return _PLUGIN_RUNTIME.resolve_configured_admitted_message_action_receipt(
        str(action or ''), deepcopy(payload if isinstance(payload, dict) else {})
    )


def resolve_configured_router_capability(capability: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve one manifest-declared, plugin-owned Router projection."""
    return _PLUGIN_RUNTIME.resolve_configured_router_capability(
        str(capability or ''), deepcopy(payload if isinstance(payload, dict) else {})
    )


def resolve_configured_pre_qqma_terminal_command(payload: dict[str, Any], *, phase: str) -> str | None:
    """Resolve one manifest-declared terminal-command phase without translating it."""
    return _PLUGIN_RUNTIME.resolve_configured_pre_qqma_terminal_command(
        deepcopy(payload if isinstance(payload, dict) else {}), phase=phase,
    )


def dispatch_configured_admitted_message_terminal_handlers(payload: dict[str, Any], *, phase: str) -> dict[str, Any] | None:
    """Dispatch one manifest-declared reply-only AIR terminal phase."""
    return _PLUGIN_RUNTIME.dispatch_configured_admitted_message_terminal_handlers(
        deepcopy(payload if isinstance(payload, dict) else {}),
        phase=str(phase or ''),
    )


def dispatch_configured_fail_closed_terminal_commands(payload: dict[str, Any], *, phase: str) -> dict[str, Any] | None:
    """Dispatch a manifest-declared command lane that never lets a candidate reach QQMA."""
    return _PLUGIN_RUNTIME.dispatch_configured_fail_closed_terminal_commands(
        deepcopy(payload if isinstance(payload, dict) else {}),
        phase=str(phase or ''),
    )


def collect_qqma_prompt_context(
    payload: dict[str, Any],
    *,
    runtime: Any | None = None,
    dispatch: Callable[[str, str, dict[str, Any] | None], str | dict[str, Any] | None] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Collect one validated, plugin-owned context snapshot per QQMA turn."""
    selected_runtime = runtime or _PLUGIN_RUNTIME
    contributors = selected_runtime.qqma_prompt_context_enrichers()
    target_dispatch = dispatch or selected_runtime.dispatch_named_legacy
    contexts: dict[str, dict[str, Any]] = {}
    worker_context: dict[str, Any] = {}
    for contributor in contributors:
        plugin = str(contributor.get('plugin') or '')
        operation = str(contributor.get('operation') or '')
        declared_keys = contributor.get('worker_context_keys')
        if not plugin or not operation or not isinstance(declared_keys, list) or any(not isinstance(key, str) for key in declared_keys):
            continue
        try:
            decision = request_plugin_decision(
                plugin, operation, deepcopy(payload if isinstance(payload, dict) else {}), dispatch=target_dispatch,
            )
        except Exception as exc:
            plugin_audit('qqma_prompt_context_enricher_dispatch_failed', plugin=plugin, error_type=exc.__class__.__name__)
            continue
        if not isinstance(decision, dict) or set(decision) != {'outcome', 'context', 'worker_context'} or decision.get('outcome') != 'available':
            plugin_audit('qqma_prompt_context_enricher_receipt_invalid', plugin=plugin)
            continue
        context = _valid_qqma_context(decision.get('context'))
        worker = _valid_qqma_context(decision.get('worker_context'))
        if (
            context is None
            or worker is None
            or set(worker) - set(declared_keys)
            or any(key in worker_context for key in worker)
            or not _QQMA_CONTEXT_KEY.fullmatch(plugin)
        ):
            plugin_audit('qqma_prompt_context_enricher_receipt_invalid', plugin=plugin)
            continue
        contexts[plugin] = context
        worker_context.update(worker)
    return contexts, worker_context


def collect_qqma_identity_augmentation(
    payload: dict[str, Any],
    *,
    runtime: Any | None = None,
    dispatch: Callable[[str, str, dict[str, Any] | None], str | dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Collect one user-bound identity augmentation through a closed contract.

    The returned augmentation stays distinct from core transport identity and
    generic plugin worker context.  A missing, conflicting, malformed, or
    wrong-user provider produces no augmentation.
    """
    request = payload if isinstance(payload, dict) else {}
    user_id = str(request.get('user_id') or '').strip()
    if not user_id:
        return {}
    selected_runtime = runtime or _PLUGIN_RUNTIME
    provider = selected_runtime.qqma_identity_augmentation_provider()
    if not isinstance(provider, dict):
        return {}
    plugin = str(provider.get('plugin') or '')
    operation = str(provider.get('operation') or '')
    if not plugin or not operation:
        return {}
    target_dispatch = dispatch or selected_runtime.dispatch_named_legacy
    try:
        decision = request_plugin_decision(plugin, operation, deepcopy(request), dispatch=target_dispatch)
    except Exception as exc:
        plugin_audit('qqma_identity_augmentation_dispatch_failed', plugin=plugin, error_type=exc.__class__.__name__)
        return {}
    if decision == {'outcome': 'not_applicable'}:
        return {}
    if not isinstance(decision, dict) or set(decision) != {'outcome', 'identity'} or decision.get('outcome') != 'available':
        plugin_audit('qqma_identity_augmentation_receipt_invalid', plugin=plugin)
        return {}
    identity = decision.get('identity')
    if not isinstance(identity, dict) or set(identity) != {'user_id', 'augmentation'}:
        plugin_audit('qqma_identity_augmentation_receipt_invalid', plugin=plugin)
        return {}
    augmentation = _valid_qqma_context(identity.get('augmentation'))
    if str(identity.get('user_id') or '').strip() != user_id or augmentation is None:
        plugin_audit('qqma_identity_augmentation_receipt_invalid', plugin=plugin)
        return {}
    return {'user_id': user_id, 'augmentation': augmentation}


def _valid_qqma_output_state(value: Any) -> dict[str, Any] | None:
    """Validate the only mutable state exposed to QQMA output plugins."""
    if not isinstance(value, dict) or set(value) != {'reply', 'metadata', 'audit_events', 'media', 'delivery_effects'}:
        return None
    reply, metadata, audit_events, media, delivery_effects = (
        value.get('reply'), value.get('metadata'), value.get('audit_events'), value.get('media'),
        value.get('delivery_effects'),
    )
    if not isinstance(reply, str) or len(reply) > _QQMA_OUTPUT_REPLY_MAX_CHARS:
        return None
    metadata = _valid_qqma_context(metadata)
    if metadata is None or not isinstance(audit_events, list) or len(audit_events) > _QQMA_OUTPUT_MAX_AUDIT_EVENTS:
        return None
    normalized_events: list[dict[str, Any]] = []
    for event in audit_events:
        if not isinstance(event, dict) or set(event) != {'event_type', 'payload'}:
            return None
        event_type, payload = event.get('event_type'), event.get('payload')
        if not isinstance(event_type, str) or not event_type or len(event_type) > 120 or not isinstance(payload, dict):
            return None
        try:
            json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        except (TypeError, ValueError):
            return None
        normalized_events.append({'event_type': event_type, 'payload': deepcopy(payload)})
    if (
        not isinstance(media, list)
        or len(media) > _QQMA_OUTPUT_MAX_MEDIA
        or any(not isinstance(item, str) or not item.strip() or len(item) > _QQMA_OUTPUT_MAX_MEDIA_CHARS for item in media)
    ):
        return None
    if not isinstance(delivery_effects, list) or len(delivery_effects) > _QQMA_OUTPUT_MAX_DELIVERY_EFFECTS:
        return None
    normalized_effects: list[dict[str, Any]] = []
    for effect in delivery_effects:
        if not isinstance(effect, dict) or set(effect) != {'plugin', 'operation', 'payload'}:
            return None
        plugin, operation, payload = effect.get('plugin'), effect.get('operation'), effect.get('payload')
        if (
            not isinstance(plugin, str) or not _QQMA_CONTEXT_KEY.fullmatch(plugin)
            or not isinstance(operation, str) or not operation.startswith(f'{plugin}.')
            or not isinstance(payload, dict) or _valid_qqma_context(payload) is None
        ):
            return None
        normalized_effects.append({'plugin': plugin, 'operation': operation, 'payload': deepcopy(payload)})
    normalized = {
        'reply': reply,
        'metadata': metadata,
        'audit_events': normalized_events,
        'media': [item.strip() for item in media],
        'delivery_effects': normalized_effects,
    }
    try:
        encoded = json.dumps(normalized, ensure_ascii=False, separators=(',', ':'))
    except (TypeError, ValueError):
        return None
    return normalized if len(encoded.encode('utf-8')) <= _QQMA_OUTPUT_MAX_BYTES else None


def declared_qqma_model_metadata_keys() -> set[str]:
    """Union the enabled output stages and event consumers."""
    keys = {
        str(item.get('field') or '')
        for item in _PLUGIN_RUNTIME.qqma_model_output_fields()
        if isinstance(item, dict) and str(item.get('field') or '')
    }
    keys.update(_PLUGIN_RUNTIME.qqma_event_metadata_keys())
    for stage in _PLUGIN_RUNTIME.qqma_output_postprocessors():
        keys.update(stage.get('metadata_keys') or [])
    return keys


def declared_qqma_model_output_fields(*, runtime: Any | None = None) -> list[dict[str, Any]]:
    """Expose the enabled plugin-owned response fragments to AIR's compiler."""
    selected_runtime = runtime or _PLUGIN_RUNTIME
    return [deepcopy(item) for item in selected_runtime.qqma_model_output_fields()]


def run_qqma_output_postprocessors(
    state: dict[str, Any],
    context: dict[str, Any],
    *,
    runtime: Any | None = None,
    dispatch: Callable[[str, str, dict[str, Any] | None], str | dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Run manifest-declared QQMA output stages over a closed generic state.

    The framework understands only the state envelope.  All interpretation of
    model metadata, plugin-domain persistence, reply replacement and media
    eligibility remains in the target plugins.
    """
    current = _valid_qqma_output_state(state)
    if current is None:
        raise ValueError('invalid_qqma_output_initial_state')
    selected_runtime = runtime or _PLUGIN_RUNTIME
    target_dispatch = dispatch or selected_runtime.dispatch_named_legacy
    safe_context = deepcopy(context if isinstance(context, dict) else {})
    for contributor in selected_runtime.qqma_output_postprocessors():
        plugin = str(contributor.get('plugin') or '')
        operation = str(contributor.get('operation') or '')
        stage = str(contributor.get('name') or '')
        if not plugin or not operation or not stage:
            continue
        metadata_keys = contributor.get('metadata_keys')
        if not isinstance(metadata_keys, list) or any(not isinstance(key, str) for key in metadata_keys):
            plugin_audit('qqma_output_postprocessor_receipt_invalid', plugin=plugin, stage=stage)
            continue
        stage_state = deepcopy(current)
        stage_state['metadata'] = {
            key: deepcopy(current['metadata'][key])
            for key in metadata_keys
            if key in current['metadata']
        }
        try:
            decision = request_plugin_decision(
                plugin,
                operation,
                {'state': stage_state, 'context': deepcopy(safe_context)},
                dispatch=target_dispatch,
            )
        except Exception as exc:
            plugin_audit('qqma_output_postprocessor_dispatch_failed', plugin=plugin, stage=stage, error_type=exc.__class__.__name__)
            continue
        if not isinstance(decision, dict) or set(decision) != {'outcome', 'state'} or decision.get('outcome') != 'available':
            plugin_audit('qqma_output_postprocessor_receipt_invalid', plugin=plugin, stage=stage)
            continue
        next_state = _valid_qqma_output_state(decision.get('state'))
        if next_state is None:
            plugin_audit('qqma_output_postprocessor_receipt_invalid', plugin=plugin, stage=stage)
            continue
        previous_effects = current['delivery_effects']
        if next_state['delivery_effects'][:len(previous_effects)] != previous_effects or any(
            effect['plugin'] != plugin for effect in next_state['delivery_effects'][len(previous_effects):]
        ):
            plugin_audit('qqma_output_postprocessor_receipt_invalid', plugin=plugin, stage=stage)
            continue
        merged_metadata = deepcopy(current['metadata'])
        for key in metadata_keys:
            if key in next_state['metadata']:
                merged_metadata[key] = deepcopy(next_state['metadata'][key])
            else:
                merged_metadata.pop(key, None)
        next_state['metadata'] = merged_metadata
        next_state = _valid_qqma_output_state(next_state)
        if next_state is None:
            plugin_audit('qqma_output_postprocessor_receipt_invalid', plugin=plugin, stage=stage)
            continue
        current = next_state
        if current['metadata'].get('air_output_disposition') == 'handled':
            break
    return current


def resolve_qqma_output_delivery_effects(
    state: dict[str, Any],
    context: dict[str, Any],
    *,
    runtime: Any | None = None,
    dispatch: Callable[[str, str, dict[str, Any] | None], str | dict[str, Any] | None] | None = None,
) -> list[dict[str, Any]]:
    """Resolve post-delivery plugin effects through one generic text contract."""
    checked = _valid_qqma_output_state(state)
    if checked is None:
        return []
    selected_runtime = runtime or _PLUGIN_RUNTIME
    target_dispatch = dispatch or selected_runtime.dispatch_named_legacy
    deliveries: list[dict[str, Any]] = []
    effect_context = context if isinstance(context, dict) else {}
    delivery_anchor = str(effect_context.get('delivery_anchor') or effect_context.get('message_id') or effect_context.get('output_id') or '').strip()
    if not delivery_anchor:
        plugin_audit('qqma_output_delivery_effect_anchor_missing')
        return []
    for effect in checked['delivery_effects']:
        try:
            decision = request_plugin_decision(
                effect['plugin'], effect['operation'],
                {'effect': deepcopy(effect['payload']), 'context': deepcopy(effect_context)},
                dispatch=target_dispatch,
            )
        except Exception as exc:
            plugin_audit('qqma_output_delivery_effect_dispatch_failed', plugin=effect['plugin'], error_type=exc.__class__.__name__)
            continue
        delivery = decision.get('delivery') if isinstance(decision, dict) else None
        if (
            not isinstance(decision, dict) or set(decision) != {'outcome', 'delivery'} or decision.get('outcome') != 'available'
            or not isinstance(delivery, dict) or set(delivery) != {'text'}
            or not isinstance(delivery.get('text'), str) or not delivery['text'].strip() or len(delivery['text']) > _QQMA_OUTPUT_REPLY_MAX_CHARS
        ):
            plugin_audit('qqma_output_delivery_effect_receipt_invalid', plugin=effect['plugin'])
            continue
        fingerprint = json.dumps({
            'anchor': delivery_anchor,
            'plugin': effect['plugin'],
            'operation': effect['operation'],
            'payload': effect['payload'],
        }, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        deliveries.append({
            'text': delivery['text'].strip(),
            'delivery_key': hashlib.sha256(fingerprint.encode('utf-8')).hexdigest(),
        })
    return deliveries


def _valid_qqma_prompt_fragments(value: Any) -> list[dict[str, Any]] | None:
    """Validate the narrow public receipt shape for one opted-in plugin."""
    if not isinstance(value, list) or len(value) > _QQMA_PROMPT_MAX_FRAGMENTS_PER_PLUGIN:
        return None
    fragments: list[dict[str, Any]] = []
    for raw in value:
        if not isinstance(raw, dict) or set(raw) != {'slot', 'priority', 'lines'}:
            return None
        slot = raw.get('slot')
        priority = raw.get('priority')
        lines = raw.get('lines')
        if (
            not isinstance(slot, str)
            or not _QQMA_PROMPT_SLOT.fullmatch(slot)
            or isinstance(priority, bool)
            or not isinstance(priority, int)
            or not (_QQMA_PROMPT_PRIORITY_MIN <= priority <= _QQMA_PROMPT_PRIORITY_MAX)
            or not isinstance(lines, list)
            or len(lines) > _QQMA_PROMPT_MAX_LINES_PER_FRAGMENT
            or any(not isinstance(line, str) or not line.strip() or len(line) > _QQMA_PROMPT_MAX_LINE_CHARS for line in lines)
        ):
            return None
        fragments.append({'slot': slot, 'priority': priority, 'lines': list(lines)})
    return fragments


def _valid_qqma_prompt_source_facts(value: Any) -> list[dict[str, Any]] | None:
    """Validate bounded model-readable source facts from one opted-in plugin."""
    if not isinstance(value, list) or len(value) > _QQMA_PROMPT_MAX_SOURCE_FACTS_PER_PLUGIN:
        return None
    facts: list[dict[str, Any]] = []
    for raw in value:
        if not isinstance(raw, dict):
            return None
        path = raw.get('path')
        if not isinstance(path, str) or not path.strip():
            return None
        try:
            serialized = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        except (TypeError, ValueError):
            return None
        if len(serialized.encode('utf-8')) > _QQMA_PROMPT_MAX_SOURCE_FACT_BYTES:
            return None
        facts.append(dict(raw))
    return facts


def _required_qqma_prompt_contributor_unavailable(*, plugin: str, task_type: str, stage: str) -> None:
    """Refuse a turn only when its manifest explicitly required this receipt."""
    plugin_audit(
        'qqma_prompt_required_contributor_unavailable',
        plugin=plugin,
        task_type=task_type,
        stage=stage,
    )
    raise RuntimeError(f'required_qqma_prompt_contributor_unavailable:{plugin}:{task_type}')


def collect_qqma_prompt_contributions(
    payload: dict[str, Any],
    *,
    runtime: Any | None = None,
    dispatch: Callable[[str, str, dict[str, Any] | None], str | dict[str, Any] | None] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Collect model prompt contributions from manifest-declared plugins.

    Each contributor is loaded only through its declared named operation. A
    bad declaration, dispatch failure, malformed receipt, or slot collision is
    isolated to the contributor and cannot prevent QQMA payload construction,
    unless that contributor itself declared the current generic task type as
    required.  A contribution can add prompt blocks and model-readable source
    facts in one dispatch, so plugins never need a framework-specific second
    injection path.
    """
    selected_runtime = runtime or _PLUGIN_RUNTIME
    contributors = selected_runtime.qqma_prompt_contributors()
    target_dispatch = dispatch or selected_runtime.dispatch_named_legacy
    task_type = str(payload.get('task_type') or '').strip()
    candidates: list[tuple[dict[str, Any], bool]] = []
    source_fact_candidates: list[dict[str, Any]] = []
    for contributor in contributors:
        plugin = str(contributor.get('plugin') or '')
        operation = str(contributor.get('operation') or '')
        required_task_types = contributor.get('required_task_types')
        required = isinstance(required_task_types, list) and task_type in required_task_types
        if not plugin or not operation:
            continue
        if contributor.get('enabled', True) is not True:
            if required:
                _required_qqma_prompt_contributor_unavailable(plugin=plugin, task_type=task_type, stage='disabled')
            continue
        try:
            decision = request_plugin_decision(
                plugin,
                operation,
                deepcopy(payload if isinstance(payload, dict) else {}),
                dispatch=target_dispatch,
            )
        except Exception as exc:
            plugin_audit('qqma_prompt_contributor_dispatch_failed', plugin=plugin, error_type=exc.__class__.__name__)
            if required:
                _required_qqma_prompt_contributor_unavailable(plugin=plugin, task_type=task_type, stage='dispatch')
            continue
        if (
            not isinstance(decision, dict)
            or set(decision) not in ({'outcome', 'fragments'}, {'outcome', 'fragments', 'source_facts'})
            or decision.get('outcome') != 'available'
        ):
            plugin_audit('qqma_prompt_contributor_receipt_invalid', plugin=plugin)
            if required:
                _required_qqma_prompt_contributor_unavailable(plugin=plugin, task_type=task_type, stage='receipt')
            continue
        fragments = _valid_qqma_prompt_fragments(decision.get('fragments'))
        if fragments is None:
            plugin_audit('qqma_prompt_contributor_receipt_invalid', plugin=plugin)
            if required:
                _required_qqma_prompt_contributor_unavailable(plugin=plugin, task_type=task_type, stage='fragments')
            continue
        source_facts = _valid_qqma_prompt_source_facts(decision.get('source_facts', []))
        if source_facts is None:
            plugin_audit('qqma_prompt_contributor_receipt_invalid', plugin=plugin)
            if required:
                _required_qqma_prompt_contributor_unavailable(plugin=plugin, task_type=task_type, stage='source_facts')
            continue
        for fragment in fragments:
            candidates.append(({
                **fragment,
                'owner': plugin,
                'manifest_position': int(contributor.get('manifest_position') or 0),
            }, required))
        source_fact_candidates.extend(source_facts)
    slot_counts: dict[str, int] = {}
    for fragment, _required in candidates:
        slot = str(fragment['slot'])
        slot_counts[slot] = slot_counts.get(slot, 0) + 1
    for fragment, required in candidates:
        if required and slot_counts[str(fragment['slot'])] > 1:
            _required_qqma_prompt_contributor_unavailable(
                plugin=str(fragment['owner']),
                task_type=task_type,
                stage='slot_collision',
            )
    accepted = [fragment for fragment, _required in candidates if slot_counts[str(fragment['slot'])] == 1]
    for slot, count in slot_counts.items():
        if count > 1:
            plugin_audit('qqma_prompt_contributor_slot_collision', slot=slot, contributor_count=count)
    fragments = sorted(
        accepted,
        key=lambda fragment: (
            int(fragment['priority']),
            int(fragment['manifest_position']),
            str(fragment['owner']),
            str(fragment['slot']),
        ),
    )
    source_facts: list[dict[str, Any]] = []
    seen_source_fact_keys: set[tuple[str, str]] = set()
    for source_fact in source_fact_candidates:
        key = (str(source_fact.get('path') or '').strip(), str(source_fact.get('media_ref') or '').strip())
        if key in seen_source_fact_keys:
            continue
        seen_source_fact_keys.add(key)
        source_facts.append(source_fact)
    return {'fragments': fragments, 'source_facts': source_facts}


def collect_qqma_prompt_fragments(
    payload: dict[str, Any],
    *,
    runtime: Any | None = None,
    dispatch: Callable[[str, str, dict[str, Any] | None], str | dict[str, Any] | None] | None = None,
) -> list[dict[str, Any]]:
    """Project the generic plugin contribution receipt to prompt blocks."""
    return collect_qqma_prompt_contributions(payload, runtime=runtime, dispatch=dispatch)['fragments']


def collect_qqma_execution_profile(
    payload: dict[str, Any],
    *,
    runtime: Any | None = None,
    dispatch: Callable[[str, str, dict[str, Any] | None], str | dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Resolve at most one plugin-owned generic model execution profile.

    AIR never selects a profile by task name. Each declared provider receives
    the normalized turn payload and either passes or returns one bounded set of
    neutral execution mechanics. Ambiguous, malformed, or failed providers are
    isolated rather than affecting a normal QQMA turn.
    """
    selected_runtime = runtime or _PLUGIN_RUNTIME
    target_dispatch = dispatch or selected_runtime.dispatch_named_legacy
    matches: list[dict[str, Any]] = []
    for contributor in selected_runtime.qqma_execution_profile_contributors():
        plugin = str(contributor.get('plugin') or '')
        operation = str(contributor.get('operation') or '')
        if not plugin or not operation:
            continue
        try:
            decision = request_plugin_decision(
                plugin, operation, deepcopy(payload if isinstance(payload, dict) else {}), dispatch=target_dispatch,
            )
        except Exception as exc:
            plugin_audit('qqma_execution_profile_dispatch_failed', plugin=plugin, error_type=exc.__class__.__name__)
            continue
        if decision is None or decision == {'outcome': 'pass'}:
            continue
        if not isinstance(decision, dict) or set(decision) != {'outcome', 'profile'} or decision.get('outcome') != 'available':
            plugin_audit('qqma_execution_profile_receipt_invalid', plugin=plugin)
            continue
        profile = _valid_qqma_execution_profile(decision.get('profile'))
        if profile is None:
            plugin_audit('qqma_execution_profile_receipt_invalid', plugin=plugin)
            continue
        matches.append({
            **profile,
            'owner': plugin,
            'manifest_position': int(contributor.get('manifest_position') or 0),
        })
    if len(matches) != 1:
        if len(matches) > 1:
            plugin_audit('qqma_execution_profile_ambiguous', plugin_count=len(matches))
        return {}
    return matches[0]


def emit_plugin_event(event_type: str, payload: dict[str, Any]):
    """Broadcast a framework-neutral event and return listener outcomes."""
    return _PLUGIN_RUNTIME.emit_event({'event_type': str(event_type), 'payload': dict(payload)})
