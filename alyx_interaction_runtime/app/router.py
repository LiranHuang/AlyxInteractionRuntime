from __future__ import annotations

from pathlib import Path
import html
import time
import json
import re
import uuid
import hashlib
import yaml
from typing import Any

from app.adapter_runtime import active_qq_adapter_runtime
from alyx_interaction_runtime.app.acl import has_access, is_leader_or_above, is_system_master, role_members
from alyx_interaction_runtime.app.config_service import RuntimeConfigError, get_snowluma_adapter_config_path
from alyx_interaction_runtime.app import snowluma_forward_records
from alyx_interaction_runtime.app.async_reply import release, should_async, try_acquire
from alyx_interaction_runtime.app.manager_client import build_manager_payload, call_manager_agent, filter_manager_output, manager_settings
from alyx_interaction_runtime.app.snowluma_account_runtime import active_snowluma_account_id
from alyx_interaction_runtime.app.mention_rendering import render_text_preserving_context_mentions, render_text_with_at_mentions, trigger_message_segments, trigger_text_sample
from alyx_interaction_runtime.app.model_backend import generate_reply as generate_model_reply, uses_air_task_runtime
from alyx_plugin_sdk.multimodal import IMAGE_TOOL_SOURCE_LIMIT as QQMA_IMAGE_TOOL_SOURCE_LIMIT
from alyx_interaction_runtime.app.audit_logger import audit as plugin_audit
from alyx_interaction_runtime.app.state import (append_turn, check_rate_limit, get_recent,
    mark_private_instruction_turn, reserve_private_instruction_turns, finish_private_instruction_reservation)
from alyx_interaction_runtime.app.reply_normalizer import final_outbound_text_guard
from alyx_interaction_runtime.app.message_ids import prompt_message_id
from alyx_interaction_runtime.app.plugin_dispatch import (
    collect_qqma_identity_augmentation,
    collect_qqma_execution_profile,
    collect_qqma_prompt_context,
    collect_qqma_prompt_contributions,
    dispatch_named_plugin_legacy,
    dispatch_configured_admitted_message_action as shared_dispatch_configured_admitted_message_action,
    dispatch_configured_admitted_message_terminal_handlers as shared_dispatch_configured_admitted_message_terminal_handlers,
    dispatch_configured_fail_closed_terminal_commands as shared_dispatch_configured_fail_closed_terminal_commands,
    emit_plugin_event as shared_emit_plugin_event,
    plugin_runtime,
    resolve_configured_router_capability as shared_resolve_configured_router_capability,
    resolve_configured_pre_qqma_terminal_command as shared_resolve_configured_pre_qqma_terminal_command,
    resolve_configured_qqma_turn_policy as shared_resolve_configured_qqma_turn_policy,
    resolve_configured_qqma_turn_entitlement as shared_resolve_configured_qqma_turn_entitlement,
    request_plugin_decision as shared_request_plugin_decision,
    run_qqma_output_postprocessors,
    resolve_qqma_output_delivery_effects,
)
from alyx_interaction_runtime.app.qqma_session_control import handle_qqma_session_control

SERVICE_ROOT = Path(__file__).resolve().parents[1]


def _route_plugins(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    return plugin_runtime().dispatch_legacy(content, context)

def _route_named_plugin(name: str, content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    return dispatch_named_plugin_legacy(name, content, context)


def _request_plugin_decision(plugin: str, operation: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Compatibility seam for legacy router callers and focused regression patches."""
    return shared_request_plugin_decision(plugin, operation, payload, dispatch=_route_named_plugin)


def _resolve_qqma_turn_policy(payload: dict[str, Any]) -> dict[str, Any]:
    """Compatibility seam for the closed manifest-declared QQMA policy projection."""
    return shared_resolve_configured_qqma_turn_policy(payload)


def _resolve_qqma_turn_entitlement(payload: dict[str, Any]) -> dict[str, Any] | None:
    return shared_resolve_configured_qqma_turn_entitlement(payload)


def _resolve_router_capability(capability: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve a manifest-declared opaque projection for one Router consumer."""
    try:
        return shared_resolve_configured_router_capability(capability, payload)
    except Exception as exc:
        plugin_audit('router_capability_unavailable', capability=str(capability or ''), error_type=exc.__class__.__name__)
        return None


def _dispatch_admitted_message_terminal_handlers(payload: dict[str, Any], *, phase: str) -> dict[str, Any] | None:
    """Run one generic, plugin-owned terminal handling phase."""
    try:
        decision = shared_dispatch_configured_admitted_message_terminal_handlers(payload, phase=phase)
    except Exception as exc:
        plugin_audit('admitted_message_terminal_handler_unavailable', error_type=exc.__class__.__name__)
        return None
    if (
        isinstance(decision, dict)
        and set(decision) in (
            {'plugin', 'reply'},
            {'plugin', 'reply', 'audit_events'},
            {'plugin', 'reply', 'post_primary_delivery'},
            {'plugin', 'reply', 'audit_events', 'post_primary_delivery'},
        )
        and isinstance(decision.get('plugin'), str)
        and decision['plugin'].strip()
        and isinstance(decision.get('reply'), str)
        and (
            'audit_events' not in decision
            or (
                isinstance(decision.get('audit_events'), list)
                and all(
                    isinstance(event, dict)
                    and set(event) == {'event_type', 'payload'}
                    and isinstance(event.get('event_type'), str)
                    and isinstance(event.get('payload'), dict)
                    for event in decision['audit_events']
                )
            )
        )
    ):
        response: dict[str, Any] = {'plugin': decision['plugin'].strip(), 'reply': decision['reply']}
        if decision.get('audit_events'):
            response['audit_events'] = [
                {'event_type': event['event_type'], 'payload': dict(event['payload'])}
                for event in decision['audit_events']
            ]
        if isinstance(decision.get('post_primary_delivery'), dict):
            response['post_primary_delivery'] = dict(decision['post_primary_delivery'])
        return response
    return None


def _dispatch_fail_closed_terminal_commands(payload: dict[str, Any], *, phase: str) -> dict[str, Any] | None:
    """Run a generic pre-gate command lane before model-facing processing."""
    try:
        decision = shared_dispatch_configured_fail_closed_terminal_commands(payload, phase=phase)
    except Exception as exc:
        plugin_audit('fail_closed_terminal_command_unavailable', error_type=exc.__class__.__name__)
        return {'plugin': 'air', 'reply': '当前命令处理配置不可用，请稍后再试。'}
    if (
        isinstance(decision, dict)
        and set(decision) in ({'plugin', 'reply'}, {'plugin', 'reply', 'audit_events'})
        and isinstance(decision.get('plugin'), str)
        and decision['plugin'].strip()
        and isinstance(decision.get('reply'), str)
        and (
            'audit_events' not in decision
            or (
                isinstance(decision.get('audit_events'), list)
                and all(
                    isinstance(event, dict)
                    and set(event) == {'event_type', 'payload'}
                    and isinstance(event.get('event_type'), str)
                    and isinstance(event.get('payload'), dict)
                    for event in decision['audit_events']
                )
            )
        )
    ):
        response: dict[str, Any] = {'plugin': decision['plugin'].strip(), 'reply': decision['reply']}
        if decision.get('audit_events'):
            response['audit_events'] = [
                {'event_type': event['event_type'], 'payload': dict(event['payload'])}
                for event in decision['audit_events']
            ]
        return response
    return None


def _terminal_command_content(content: str, message_segments: list[dict] | None, bot_self_id: str) -> str:
    """Project structured addressing only for local terminal-command matching.

    The ordinary model input keeps the provider's original text.  This narrow
    projection removes the bot's own @ segment and retains a target @ segment,
    so ``@bot + 授权团长 + @target`` reaches the same ACL command owner as the
    equivalent non-addressed command.
    """
    self_id = str(bot_self_id or '').strip()
    segments = [dict(segment) for segment in (message_segments or []) if isinstance(segment, dict)]
    addressed_to_self = bool(self_id) and any(
        segment.get('type') == 'at'
        and str((segment.get('data') or {}).get('qq') or '').strip() == self_id
        for segment in segments
        if isinstance(segment.get('data'), dict)
    )
    if not addressed_to_self:
        return str(content or '')
    projected = render_text_with_at_mentions(
        str(content or ''), segments, exclude_user_ids={self_id},
    )
    return projected or str(content or '')


def _resolve_pre_qqma_terminal_command(payload: dict[str, Any], *, phase: str) -> str | None:
    """Compatibility seam for a manifest-declared, framework-neutral command phase."""
    return shared_resolve_configured_pre_qqma_terminal_command(payload, phase=phase)


def _postprocess_qqma_output(
    *,
    reply: str,
    metadata: dict[str, Any],
    scene: str,
    user_id: str | None,
    group_id: str | None,
    message_id: str | None,
    task_type: str,
    audit_events: list[dict[str, Any]],
    current_text: str = '',
    turn_context: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    """Apply only the closed generic QQMA output pipeline.

    Plugin stages own all domain meaning in ``metadata``.  AIR only carries a
    bounded reply/metadata/audit/media envelope between them and renders the
    generic media delivery plan after the final validated state.
    """
    try:
        state = run_qqma_output_postprocessors(
            {'reply': str(reply or ''), 'metadata': dict(metadata), 'audit_events': [], 'media': [], 'delivery_effects': []},
            {
                'scene': str(scene or ''), 'actor_user_id': str(user_id or ''),
                'group_id': str(group_id or ''), 'message_id': str(message_id or ''),
                'task_type': str(task_type or ''), 'source_kind': 'air_model_reply',
                'current_text': str(current_text or ''),
                'turn_context': dict(turn_context or {}),
            },
        )
    except Exception as exc:
        audit_events.append({'event_type': 'qqma_output_postprocessing_failed', 'payload': {
            'error_type': exc.__class__.__name__, 'message_id': str(message_id or ''),
        }})
        return str(reply or ''), dict(metadata), []
    audit_events.extend(state['audit_events'])
    final_reply = str(state['reply'] or '')
    for media_path in state['media']:
        marker = f'MEDIA:{media_path}'
        if marker not in final_reply:
            final_reply = (final_reply.rstrip() + '\n' + marker).strip()
    delivery_effects = resolve_qqma_output_delivery_effects(state, {
        'scene': str(scene or ''), 'actor_user_id': str(user_id or ''),
        'group_id': str(group_id or ''), 'message_id': str(message_id or ''),
        'task_type': str(task_type or ''), 'source_kind': 'air_model_reply',
        'delivery_anchor': str(message_id or ''),
    })
    audit_events.append({'event_type': 'qqma_output_delivery_effects_ready', 'payload': {
        'effects': delivery_effects,
    }})
    return final_reply, dict(state['metadata']), delivery_effects


def finalize_model_result(
    *,
    payload: dict[str, Any],
    result: dict[str, Any],
    scene: str,
    user_id: str | None,
    group_id: str | None,
    content: str,
    message_id: str,
    current_text: str,
    delivery_state: dict[str, Any] | None,
    audit_events: list[dict[str, Any]] | None = None,
    model_final_origin: str = '',
    model_final_correlation: dict[str, str] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Finalize one backend result before the single AIR outbound path owns it."""
    events = audit_events if isinstance(audit_events, list) else []
    state = dict(delivery_state) if isinstance(delivery_state, dict) else {
        'prompt_context': {}, 'delivery_effect': None,
    }
    reply = str(result.get('text', '') or '')
    result_profile = result.get('profile') if isinstance(result.get('profile'), dict) else {}
    result_tools = result_profile.get('manager_tools') if isinstance(result_profile.get('manager_tools'), dict) else {}
    allowed, entitlement_reply, state = _apply_qqma_turn_entitlement(
        phase='model_result', scene=scene, user_id=user_id, group_id=group_id,
        content=content, message_id=message_id, delivery_state=state,
        audit_events=events,
        usage_facts={
            'task_type': str(payload.get('task_type') or ''),
            'run_id': str(result.get('run_id') or ''),
            'backend_used': str(result.get('backend_used') or ''),
            'tool_names': result_tools.get('tool_names') or [],
            'reply': reply,
        },
    )
    if not allowed:
        return str(entitlement_reply or ''), events
    events.append({'event_type': 'answer_topic_validation_started', 'payload': {
        'current_text': current_text[:200], 'reply_preview': reply[:200],
    }})
    events.append({'event_type': 'backend_used', 'payload': {
        'backend_used': result.get('backend_used', ''),
        'fallback_used': bool(result.get('fallback_used', False)),
        'debug_backend': str(payload.get('debug_backend') or 'persistent'),
    }})
    metadata = result.get('metadata') if isinstance(result.get('metadata'), dict) else {}
    _emit_plugin_event('alyx.qqma_metadata_observed.v1', {
        'group_id': str(group_id or '') if scene == 'group' else '',
        'user_id': str(user_id or ''), 'message_id': str(message_id or ''),
        'text': current_text if scene == 'group' else '', 'metadata': metadata,
    }, events)
    reply, metadata, _delivery_effects = _postprocess_qqma_output(
        reply=reply, metadata=metadata, scene=scene, user_id=user_id,
        group_id=group_id, message_id=message_id,
        task_type=str(payload.get('task_type') or ''), audit_events=events,
        current_text=current_text,
        turn_context={
            'task_type': str(payload.get('task_type') or ''),
            'reply_delivery': dict(payload.get('reply_delivery') or {}) if isinstance(payload.get('reply_delivery'), dict) else {},
            'plugin_completion': dict(payload.get('plugin_completion') or {}) if isinstance(payload.get('plugin_completion'), dict) else {},
            'model_final_correlation': {
                str(key): str(value)[:200]
                for key, value in (model_final_correlation or {}).items()
                if str(key).strip() and str(value).strip()
            },
        },
    )
    origin = str(model_final_origin or '').strip()
    if origin:
        _emit_plugin_event('air.model_final.v1', {
            'origin': origin,
            'metadata': metadata,
            'reply_text': reply,
            'output_is_interim': False,
            'turn': {
                'reply_delivery': dict(payload.get('reply_delivery') or {}) if isinstance(payload.get('reply_delivery'), dict) else {},
                'task_type': str(payload.get('task_type') or ''),
                'inbound_message_id': str(message_id or ''),
                'speaker_user_id': str(user_id or ''),
                'route': {
                    'scene': str(scene or ''),
                    'group_id': str(group_id or ''),
                    'user_id': str(user_id or ''),
                },
            },
        }, events)
    manager_tools = result_profile.get('manager_tools') if isinstance(result_profile.get('manager_tools'), dict) else {}
    if manager_tools:
        events.append({'event_type': 'manager_tool_observation', 'payload': manager_tools})
    output_disposition = str(metadata.get('air_output_disposition') or '').strip().lower()
    if output_disposition == 'handled' and not str(reply or '').strip():
        reply = 'NO_REPLY'
        events.append({'event_type': 'qqma_plugin_handled_output_suppressed', 'payload': {
            'task_type': str(payload.get('task_type') or ''),
        }})
    else:
        reply = _append_delivery_effect(
            final_outbound_text_guard(reply), state.get('delivery_effect'), user_id,
        )
    if reply not in {'NO_REPLY', '__NO_REPLY__'}:
        events.append({'event_type': 'qqma_direct_reply_ready', 'payload': {
            'group_id': str(group_id or ''), 'user_id': str(user_id or ''),
            'reply_user_id': '', 'message_id': str(message_id or ''),
        }})
    _append_conversation_turn(user_id, group_id, 'assistant', reply)
    return reply, events


def _model_task_delivery_context(
    *,
    scene: str,
    user_id: str | None,
    group_id: str | None,
    content: str,
    current_text: str,
    message_id: str,
    raw_message_id: str,
    timestamp: str,
    transport: str,
    account_id: str,
    trusted_identity: bool,
    display_name: str,
    sender_card: str,
    nickname: str,
    sender_title: str,
    sender_role: str,
    raw_text: str,
    message_segments: list[dict[str, Any]],
    ingress_started_at: float,
    reply_to_bot_mention: bool,
    delivery_state: dict[str, Any],
    task_type: str,
) -> dict[str, Any]:
    """Persist only the AIR continuation facts that an adapter must not own."""
    return {
        'request': {
            'envelope': {
                'message_id': str(message_id or ''), 'timestamp': str(timestamp or ''),
                'metadata': {
                    'identity_trusted': bool(trusted_identity),
                    'raw_message_id': str(raw_message_id or ''),
                    'transport': str(transport or ''),
                    'account_id': str(account_id or ''),
                },
                'account_ref': {'account_id': str(account_id or '')},
            },
            'body': {}, 'allow_debug_skip_rate_limit': False,
            'raw_text': str(raw_text or ''), 'clean_content': str(current_text or ''),
            'message_segments': list(message_segments or []), 'scene': str(scene or ''),
            'user_id': str(user_id or ''), 'group_id': str(group_id or ''),
            'display_name': str(display_name or ''), 'sender_card': str(sender_card or ''),
            'nickname': str(nickname or ''), 'sender_title': str(sender_title or ''),
            'sender_role': str(sender_role or ''),
            'ingress_started_at': float(ingress_started_at or 0.0),
            'reply_to_bot_mention': bool(reply_to_bot_mention),
        },
        'router': {
            'scene': str(scene or ''), 'user_id': str(user_id or ''),
            'group_id': str(group_id or ''), 'content': str(content or ''),
            'message_id': str(message_id or ''), 'current_text': str(current_text or ''),
            'delivery_state': dict(delivery_state), 'task_type': str(task_type or ''),
        },
    }


def _record_user_seen(
    *,
    user_id: str | None,
    group_id: str | None,
    display_name: str,
    card: str,
    message_preview: str,
) -> None:
    """Request one nonterminal persona-owned inbound-seen update without retries."""
    try:
        shared_dispatch_configured_admitted_message_action('profile-seen', {
            'user_id': str(user_id or ''),
            'group_id': str(group_id or ''),
            'display_name': str(display_name or ''),
            'card': str(card or ''),
            'message_preview': str(message_preview or ''),
        })
    except Exception:
        return


def emit_plugin_event(event_type: str, payload: dict[str, Any]):
    """Broadcast a framework-neutral plugin event and return listener outcomes."""
    return shared_emit_plugin_event(event_type, payload)


def _emit_plugin_event(event_type: str, payload: dict[str, Any], audit_events: list[dict]):
    """Emit an event and retain the direct-router audit record."""
    outcomes = emit_plugin_event(event_type, payload)
    audit_events.append({'event_type': 'plugin_event_emitted', 'payload': {
        'event_type': event_type,
        'listener_count': len(outcomes),
        'error_count': sum(item.result.type.value == 'ERROR' for item in outcomes),
    }})
    return outcomes


def _append_post_primary_delivery_receipt(
    audit_events: list[dict],
    *,
    plugin: Any,
    receipt: Any,
) -> None:
    """Project a plugin-owned deferred job through one generic AIR receipt."""
    provider = str(plugin or '').strip()
    if (
        not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', provider)
        or not isinstance(receipt, dict)
        or set(receipt) != {'job_id', 'owns_job'}
        or not isinstance(receipt.get('job_id'), str)
        or re.fullmatch(r'[A-Za-z0-9:_-]{1,160}', receipt['job_id']) is None
        or type(receipt.get('owns_job')) is not bool
    ):
        return
    audit_events.append({'event_type': 'post_primary_delivery_deferred', 'payload': {
        'plugin': provider,
        'job_id': receipt['job_id'],
        'owns_job': receipt['owns_job'],
    }})


def _configured_direct_turn_directive(scene: str | None, group_id: str | None, user_id: str | None, has_bot_mention: bool, message_id: str | None) -> dict[str, Any] | None:
    if str(scene or '') != 'group' or has_bot_mention is not True:
        return None
    decision = _resolve_router_capability('newcomer-followup-active', {
        'scene': str(scene or ''), 'group_id': str(group_id or ''), 'user_id': str(user_id or ''),
        'has_bot_mention': has_bot_mention is True, 'message_id': str(message_id or ''),
    })
    if not isinstance(decision, dict) or decision.get('active') is not True:
        return None
    directive = decision.get('directive')
    if not isinstance(directive, dict) or set(directive) != {'task_type', 'bypass_entitlement', 'context', 'audit_event'}:
        return None
    task_type, context, event = directive['task_type'], directive['context'], directive['audit_event']
    if (not isinstance(task_type, str) or re.fullmatch(r'[a-z][a-z0-9_]{0,63}', task_type) is None
            or type(directive['bypass_entitlement']) is not bool or not isinstance(context, dict)
            or any(not isinstance(key, str) or re.fullmatch(r'[a-z][a-z0-9_]{0,63}', key) is None for key in context)
            or not isinstance(event, dict) or set(event) != {'event_type', 'payload'}
            or not isinstance(event['event_type'], str) or re.fullmatch(r'[a-z][a-z0-9_]{0,95}', event['event_type']) is None
            or not isinstance(event['payload'], dict)):
        return None
    return directive


# One backend-owned cap governs every regular QQ image-tool source sent to
# QQMA.  The separate direct-model attachment limit remains in that owner.
FORWARD_RECORD_IMAGE_SOURCE_LIMIT = QQMA_IMAGE_TOOL_SOURCE_LIMIT
def _canonical_group_id(group_id: str | int | None) -> str:
    value = str(group_id or '').strip()
    return '' if value.lower() == 'private' else value


def _current_inbound_qq_message_id(message_id: Any = '', raw_message_id: Any = '') -> str:
    for value in (message_id, raw_message_id):
        msg_id = prompt_message_id(value)
        if msg_id:
            return msg_id
    return ''


def _group_session_refusal(
    scene: str | None,
    content: str,
    group_id: str | None,
    user_id: str | None,
    message_id: str | None,
) -> dict[str, str] | None:
    """Decode only the strict Moderation-owned group-boundary receipt."""
    decision = _resolve_router_capability('group-session-refusal', {
        'scene': str(scene or ''),
        'content': str(content or ''),
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': str(message_id or ''),
    })
    if not isinstance(decision, dict) or set(decision) != {'outcome', 'result'} or decision.get('outcome') != 'handled':
        return None
    result = decision.get('result')
    if not isinstance(result, dict) or set(result) != {'category', 'reply'}:
        return None
    category = result.get('category')
    reply = result.get('reply')
    if not isinstance(category, str) or not category.strip() or not isinstance(reply, str) or not reply.strip():
        return None
    return {'category': category, 'reply': reply}


def _bot_self_id() -> str:
    active_id = active_snowluma_account_id()
    if active_id:
        return active_id
    try:
        cfg = yaml.safe_load(get_snowluma_adapter_config_path().read_text(encoding='utf-8')) or {}
        accounts = ((cfg.get('snowluma') or {}).get('accounts') or {}) if isinstance(cfg, dict) else {}
        default = accounts.get('default') if isinstance(accounts, dict) else {}
        self_id = str((default or {}).get('self_id') or '').strip() if isinstance(default, dict) else ''
        if self_id:
            return self_id
    except RuntimeConfigError:
        raise
    except (OSError, UnicodeError, yaml.YAMLError):
        pass
    return ''


def _append_conversation_turn(
    user_id: str | None,
    group_id: str | None,
    role: str,
    text: str | None,
    *,
    scene: str | None = None,
    message_id: str | None = '',
    alyx_message_id: str | None = '',
    display_name: str | None = '',
    sender_card: str | None = '',
    nickname: str | None = '',
    instruction_interaction: bool = False,
    account_id: str | None = None,
    entry_id: str | None = None,
) -> None:
    if instruction_interaction or account_id or message_id or alyx_message_id or entry_id:
        # An internal entry identity is only meaningful inside one account's
        # private history; group batches carry their own per-batch identities.
        scoped_entry = entry_id if (account_id and not str(group_id or '').strip()) else None
        append_turn(user_id, group_id, role, text, instruction_interaction=instruction_interaction, account_id=account_id, message_id=prompt_message_id(alyx_message_id) or prompt_message_id(message_id) or None, entry_id=scoped_entry)
    else:
        append_turn(user_id, group_id, role, text)
    recent_message_id = prompt_message_id(alyx_message_id) or prompt_message_id(message_id)
    try:
        shared_dispatch_configured_admitted_message_action('router-turn-context', {
            'user_id': user_id,
            'group_id': group_id,
            'scene': scene or ('group' if str(group_id or '').strip() else 'private'),
            'role': role,
            'text': text,
            'message_id': recent_message_id,
            'display_name': display_name,
            'sender_card': sender_card,
            'nickname': nickname,
            'instruction_interaction': instruction_interaction,
        })
    except Exception:
        pass


def _record_plugin_instruction_interaction(
    skill_reply: Any,
    *,
    user_id: str | None,
    group_id: str | None,
    user_text: str,
    message_id: str | None,
    display_name: str = '',
    sender_card: str = '',
    nickname: str = '',
    account_id: str | None = None,
    entry_id: str | None = None,
) -> bool:
    """Ask the sole L1 owner to upgrade an already-recorded command turn."""
    if not isinstance(skill_reply, dict):
        return False
    # A claimed turn is an instruction interaction by default; a plugin only
    # opts out when it owns a secret-bearing flow it must never promote.
    if skill_reply.get('qqma_unread_instruction_interaction') is False:
        return False
    if not str(group_id or '').strip():
        scoped_entry = entry_id if account_id else None
        if account_id and not (message_id or scoped_entry):
            return False
        try:
            mark_private_instruction_turn(user_id, user_text, account_id=account_id, message_id=message_id or None, entry_id=scoped_entry or None)
        except Exception:
            return False
    try:
        return shared_dispatch_configured_admitted_message_action('router-instruction-interaction', {
            'user_id': user_id,
            'group_id': group_id,
            'scene': 'group' if str(group_id or '').strip() else 'private',
            'role': 'user',
            'text': user_text,
            'message_id': message_id,
            'display_name': display_name,
            'sender_card': sender_card,
            'nickname': nickname,
        })
    except Exception:
        return False


def _role_label(user_id: str | None) -> str:
    uid = str(user_id or '').strip()
    if is_system_master(uid):
        return 'system master'
    if uid in role_members('leader'):
        return '团长'
    if uid in role_members('deputy'):
        return '副团长'
    return '普通成员'


def _read_group_member_identity_for_prompt(
    *,
    scene: str,
    group_id: str | None,
    user_id: str | None,
    audit_events: list[dict] | None = None,
    route: str = '',
    transport: str = 'snowluma',
    display_name: str = '',
    sender_card: str = '',
    nickname: str = '',
    sender_title: str = '',
    sender_role: str = '',
) -> dict[str, Any]:
    if scene != 'group' or not str(group_id or '').strip() or not str(user_id or '').strip():
        return {}
    if str(transport or '').strip().lower() == 'qqbot':
        identity = {
            'ok': True,
            'user_id': str(user_id or '').strip(),
            'card': str(sender_card or '').strip(),
            'nickname': str(nickname or display_name or '').strip(),
            'title': str(sender_title or '').strip(),
            'special_title': str(sender_title or '').strip(),
            'role': str(sender_role or '').strip(),
            'source': 'qqbot.inbound_event',
        }
        if audit_events is not None:
            audit_events.append({'event_type': 'qqbot_inbound_member_identity_used', 'payload': {
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'route': route,
                'has_card': bool(identity['card']),
                'has_nickname': bool(identity['nickname']),
                'role': str(identity['role'])[:40],
            }})
        return identity
    try:
        identity = active_qq_adapter_runtime().perform_action('group_member_identity', group_id=str(group_id or ''), user_id=str(user_id or ''), no_cache=False)
    except Exception as exc:
        if audit_events is not None:
            audit_events.append({'event_type': 'snowluma_group_member_identity_failed', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'route': route, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:200]}})
        return {}
    if audit_events is not None:
        audit_events.append({'event_type': 'snowluma_group_member_identity_read', 'payload': {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'route': route,
            'ok': bool(identity.get('ok')),
            'has_card': bool(str(identity.get('card') or '').strip()),
            'has_nickname': bool(str(identity.get('nickname') or '').strip()),
            'has_title': bool(str(identity.get('title') or identity.get('special_title') or '').strip()),
            'role': str(identity.get('role') or '')[:40],
        }})
    return identity if isinstance(identity, dict) and bool(identity.get('ok')) else {}


def _build_current_speaker(
    scene: str,
    user_id: str | None,
    group_id: str | None,
    display_name: str,
    sender_card: str,
    nickname: str,
    *,
    message_id: str = '',
    sender_title: str = '',
    sender_role: str = '',
    group_member_identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip() if scene == 'group' else 'private'
    member = group_member_identity if isinstance(group_member_identity, dict) else {}
    card = str(member.get('card') or sender_card or '')[:80]
    nick = str(member.get('nickname') or nickname or '')[:80]
    if scene == 'group' and not nick:
        from plugins.interaction_trigger import runtime as interaction_trigger_runtime
        nick = interaction_trigger_runtime.resolve_member_username(gid, uid)[:80]
    title = str(member.get('title') or member.get('special_title') or sender_title or '')[:80]
    role = str(member.get('role') or sender_role or '')[:40]
    return {
        'user_id': uid,
        'message_id': str(message_id or '').strip(),
        'group_id': gid,
        'display_name': str(display_name or nick or uid)[:80],
        'card': card,
        'nickname': nick,
        'title': title,
        'special_title': title,
        'group_role': role,
        'member_info_source': str(member.get('source') or ('inbound_event' if (sender_card or nickname or sender_title or sender_role) else ''))[:80],
        'roles': [_role_label(uid)],
    }


def _recent_identity_from_speaker(
    current_speaker: dict[str, Any] | None,
    *,
    display_name: str = '',
    sender_card: str = '',
    nickname: str = '',
) -> dict[str, str]:
    speaker = current_speaker if isinstance(current_speaker, dict) else {}
    card = str(speaker.get('card') or sender_card or '').strip()[:80]
    nick = str(speaker.get('nickname') or nickname or '').strip()[:80]
    display = str(speaker.get('display_name') or display_name or nick or '').strip()[:80]
    return {
        'display_name': display,
        'sender_card': card,
        'nickname': nick,
    }


def _build_qqma_prompt_payload(
    *,
    base_payload: dict[str, Any] | None,
    task_type: str,
    current_text: str,
    raw_content: str,
    user_id: str | None,
    group_id: str | None,
    display_name: str,
    sender_card: str,
    nickname: str,
    current_speaker: dict[str, Any],
    recent: list[dict] | None,
    quoted_context_obj: dict[str, Any] | None = None,
    quoted_context: str = '',
    message_segments: list[dict] | None = None,
    media: dict | None = None,
    message_id: str = '',
    bot_self_id: str = '',
    debug_backend: str = '',
    debug_force_persistent_fail: bool = False,
    audit_events: list[dict] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the shared QQMA prompt payload used by @ and observed non-@ lanes."""
    payload: dict[str, Any] = dict(base_payload or {})
    current_text = str(current_text or '').strip()
    group_id = _canonical_group_id(group_id)
    quoted_context_obj = quoted_context_obj if isinstance(quoted_context_obj, dict) else {'present': False, 'text': ''}
    quoted_context = str(quoted_context or '')
    recent_list = recent if isinstance(recent, list) else []

    speaker_title = str((current_speaker or {}).get('title') or (current_speaker or {}).get('special_title') or '')
    speaker_group_role = str((current_speaker or {}).get('group_role') or '')
    identity_context = f"[user_id:{str(user_id or '')}][display_name:{str(display_name or '')}][nickname:{str((current_speaker or {}).get('nickname') or nickname or '')}][sender_card:{str((current_speaker or {}).get('card') or sender_card or '')}][title:{speaker_title}][group_role:{speaker_group_role}][group_id:{str(group_id or '')}]"
    composed_user_input = f"{identity_context} 当前用户消息：{current_text}"
    if quoted_context:
        composed_user_input = f"{composed_user_input}\nquoted_context: {quoted_context}"

    effective_task_type = str(payload.get('task_type', '') or task_type or 'chat')
    uid = str(user_id or '').strip()
    mentioned_users = _mentioned_user_context(message_segments, bot_self_id)
    referenced_users = _merge_reference_user_context(mentioned_users, [], current_user_id=str(user_id or ''))
    plugin_context_request = {
        'user_id': uid,
        'group_id': group_id,
        'current_text': current_text,
        'task_type': effective_task_type,
        'scene': 'group' if group_id else 'private',
        'message_id': str(message_id or payload.get('message_id') or ''),
        'media': dict(media or {}),
        'message_segments': list(message_segments or []),
        'quoted_text': quoted_context,
        'recent': recent_list,
        'display_name': str(display_name or ''),
        'sender_card': str(sender_card or ''),
        'nickname': str(nickname or ''),
        'current_speaker': dict(current_speaker) if isinstance(current_speaker, dict) else {},
        'group': dict(payload.get('group') or {}) if isinstance(payload.get('group'), dict) else {},
        'group_recent_context': dict(payload.get('group_recent_context') or {}) if isinstance(payload.get('group_recent_context'), dict) else {},
        'batch_message_ids': list(payload.get('batch_message_ids') or []) if isinstance(payload.get('batch_message_ids'), list) else [],
        'reply_delivery': dict(payload.get('reply_delivery') or {}) if isinstance(payload.get('reply_delivery'), dict) else {},
    }
    plugin_contexts, plugin_worker_context = collect_qqma_prompt_context(plugin_context_request)
    execution_profile = collect_qqma_execution_profile(payload)
    identity_augmentation = collect_qqma_identity_augmentation(plugin_context_request)
    plugin_prompt_contributions = collect_qqma_prompt_contributions({
        **plugin_context_request,
        'identity_augmentation': identity_augmentation,
        'plugin_contexts': plugin_contexts,
    })
    plugin_prompt_fragments = list(plugin_prompt_contributions['fragments'])
    plugin_source_facts = list(plugin_prompt_contributions['source_facts'])
    profile_fragments = execution_profile.get('prompt_fragments') if isinstance(execution_profile.get('prompt_fragments'), list) else []
    claimed_slots = {str(item.get('slot') or '') for item in plugin_prompt_fragments if isinstance(item, dict)}
    for fragment in profile_fragments:
        if not isinstance(fragment, dict):
            continue
        slot = str(fragment.get('slot') or '')
        if not slot or slot in claimed_slots:
            plugin_audit('qqma_execution_profile_prompt_fragment_dropped', plugin=str(execution_profile.get('owner') or ''), slot=slot, reason='slot_collision')
            continue
        claimed_slots.add(slot)
        plugin_prompt_fragments.append({
            **dict(fragment),
            'owner': str(execution_profile.get('owner') or ''),
            'manifest_position': int(execution_profile.get('manifest_position') or 0),
        })
    plugin_prompt_fragments.sort(key=lambda fragment: (
        int(fragment.get('priority') or 0), int(fragment.get('manifest_position') or 0),
        str(fragment.get('owner') or ''), str(fragment.get('slot') or ''),
    ))
    payload.update({
        '_ingress_started_at': float(payload.get('_ingress_started_at') or time.time()),
        'task_type': effective_task_type,
        'content': str(payload.get('content') or current_text),
        'raw_content': str(raw_content or current_text),
        'user_profile': {
            'user_id': str(user_id or ''),
            'display_name': str(display_name or ''),
            'nickname': str(current_speaker.get('nickname') or nickname or ''),
            'sender_card': str(current_speaker.get('card') or sender_card or ''),
            'title': str(current_speaker.get('title') or current_speaker.get('special_title') or ''),
            'special_title': str(current_speaker.get('special_title') or current_speaker.get('title') or ''),
            'group_role': str(current_speaker.get('group_role') or ''),
            'group_id': str(group_id or ''),
        },
        'identity_augmentation': identity_augmentation,
        'current_speaker': current_speaker,
        'mentioned_users': referenced_users,
        'user_input_with_ids': composed_user_input,
        'user_input_with_user_id': f"[user_id:{str(user_id or '')}] 当前用户消息：{current_text}",
        'current_user_message': current_text,
        **({'quoted_context': quoted_context_obj} if quoted_context_obj.get('present') else {}),
        'debug_backend': debug_backend if debug_backend in {'persistent', 'cli'} else 'persistent',
        'debug_force_persistent_fail': bool(debug_force_persistent_fail),
        'conversation_context': {'recent': [], 'summary': ''},
        'recent': [],
        'plugin_contexts': plugin_contexts,
        'plugin_worker_context': plugin_worker_context,
        'plugin_prompt_fragments': plugin_prompt_fragments,
        '_air_execution_profile': execution_profile,
        'turn_prompt_context': payload.get('turn_prompt_context') if isinstance(payload.get('turn_prompt_context'), dict) else {},
        'delivery_effect': payload.get('delivery_effect') if isinstance(payload.get('delivery_effect'), dict) else None,
        'knowledge_context': payload.get('knowledge_context') if isinstance(payload.get('knowledge_context'), list) else [],
        'answer_draft': str(payload.get('answer_draft') or ''),
        'knowledge_memory_miss': bool(payload.get('knowledge_memory_miss', False)),
        'knowledge_mode': str(payload.get('knowledge_mode') or 'native_tool'),
        'knowledge_native_tool_expected': bool(effective_task_type == 'knowledge_native'),
        'knowledge_native_tool_status': payload.get('knowledge_native_tool_status') if isinstance(payload.get('knowledge_native_tool_status'), dict) else {'available': True, 'called': False, 'error': '', 'hit': False},
        'source_facts': [
            *(payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else []),
            *plugin_source_facts,
        ],
        'answer_constraints': {
            'must_use_knowledge_context': False,
            'must_not_contradict_source_facts': False,
            'no_external_homonym': bool(effective_task_type == 'knowledge_native'),
        },
    })
    return payload, {
        'identity_augmentation': identity_augmentation,
        'mentioned_users': referenced_users,
        'recent': recent_list,
        'quoted_context_obj': quoted_context_obj,
        'quoted_context': quoted_context,
    }



def _prepare_image_source_batch(media: dict | None, message_segments: list[dict] | None, forward_image_segments: list[dict] | None, message_id: str, *, image_context: str) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    decision = _resolve_router_capability('image-context', {
        'action': 'prepare_source_batch', 'media': media or {}, 'message_segments': message_segments or [],
        'forward_image_segments': forward_image_segments or [],
        'message_id': str(message_id or ''), 'image_context': image_context,
    })
    if not isinstance(decision, dict) or decision.get('outcome') != 'available':
        return [], [], [], []
    result = tuple(decision.get(key) for key in ('sources', 'forward_sources', 'audit', 'forward_audit'))
    if any(not isinstance(items, list) or any(not isinstance(item, dict) for item in items) for items in result):
        return [], [], [], []
    return result


def _attach_image_tool_sources_to_payload(payload: dict, *, current_text: str, image_tool_sources: list[dict]) -> dict:
    if not image_tool_sources:
        return payload
    decision = _resolve_router_capability('image-context', {
        'current_text': current_text, 'image_tool_sources': image_tool_sources,
    })
    if not isinstance(decision, dict) or decision.get('outcome') != 'available':
        return payload
    projection = decision.get('projection')
    fields = {'current_user_message', 'content', 'raw_content', 'image_tool_required',
              'quoted_image_tool_available', 'forward_record_image_tool_available',
              'image_content_review_required', 'image_content_review_scope'}
    if not isinstance(projection, dict) or set(projection) != fields:
        return payload
    if any(not isinstance(projection[k], str) for k in ('current_user_message', 'content', 'raw_content')):
        return payload
    if any(type(projection[k]) is not bool for k in ('image_tool_required', 'quoted_image_tool_available', 'forward_record_image_tool_available', 'image_content_review_required')):
        return payload
    scope = projection['image_content_review_scope']
    if not isinstance(scope, dict) or set(scope) != {'current', 'quoted', 'forward_record'} or any(type(v) is not bool for v in scope.values()):
        return payload
    source_facts = payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else []
    payload['source_facts'] = [*source_facts, *image_tool_sources]
    payload.update(projection)
    return payload



def _audit_main_qqma_payload_context(
    audit_events: list[dict],
    *,
    group_id: str | None,
    user_id: str | None,
    quoted_context_obj: dict[str, Any],
    current_text: str,
    identity_augmentation: dict[str, Any],
) -> None:
    audit_events.append({'event_type': 'current_speaker_identity_attached', 'payload': {'group_id': str(group_id or ''), 'sender_user_id': str(user_id or ''), 'decision': 'llm'}})
    audit_events.append({'event_type': 'persistent_payload_current_speaker_attached', 'payload': {'group_id': str(group_id or ''), 'sender_user_id': str(user_id or '')}})
    audit_events.append({'event_type': 'persistent_payload_identity_augmentation_attached', 'payload': {'group_id': str(group_id or ''), 'sender_user_id': str(user_id or ''), 'available': bool(identity_augmentation)}})
    audit_events.append({'event_type': 'persistent_payload_quoted_context_attached', 'payload': {'group_id': str(group_id or ''), 'sender_user_id': str(user_id or ''), 'present': bool(quoted_context_obj.get('present')), 'quoted_text_preview': str(quoted_context_obj.get('text') or '')[:120]}})
    audit_events.append({'event_type': 'current_text_used_for_query', 'payload': {'current_text': str(current_text or '')[:300], 'current_text_chars': len(str(current_text or ''))}})



def _configured_qqma_turn_policy(
    content: str,
    raw_text: str,
    group_id: str | None,
    audit_events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Accept only the framework-neutral projection from one configured plugin policy."""
    neutral = {'rate_limit_exempt': False, 'quota_exempt': False, 'quota_exempt_reason': ''}
    try:
        decision = _resolve_qqma_turn_policy({
            'group_id': str(group_id or ''),
            'content': str(content or ''),
            'raw_text': str(raw_text or ''),
        })
    except Exception as exc:
        audit_events.append({'event_type': 'qqma_turn_policy_unavailable', 'payload': {
            'group_id': str(group_id or ''), 'error_type': exc.__class__.__name__,
        }})
        return neutral
    if (
        isinstance(decision, dict)
        and set(decision) == set(neutral)
        and type(decision.get('rate_limit_exempt')) is bool
        and type(decision.get('quota_exempt')) is bool
        and isinstance(decision.get('quota_exempt_reason'), str)
        and re.fullmatch(r'[a-z][a-z0-9_]{0,63}', decision['quota_exempt_reason'])
    ):
        return dict(decision)
    audit_events.append({'event_type': 'qqma_turn_policy_invalid', 'payload': {'group_id': str(group_id or '')}})
    return neutral


def load_config() -> dict:
    from alyx_interaction_runtime.app.config_service import load_runtime_config
    return load_runtime_config()



def _turn_entitlement_receipt_or_none(decision: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(decision, dict) or set(decision) != {'outcome', 'reply', 'prompt_context', 'delivery_effect', 'audit_events'}:
        return None
    outcome, reply = decision.get('outcome'), decision.get('reply')
    context, effect, events = decision.get('prompt_context'), decision.get('delivery_effect'), decision.get('audit_events')
    if outcome not in {'allow', 'deny'} or not isinstance(reply, str) or not isinstance(context, dict) or not isinstance(events, list):
        return None
    if (outcome == 'allow') != (not reply.strip()) or not all(isinstance(item, dict) for item in events):
        return None
    if effect is not None and (
        not isinstance(effect, dict) or set(effect) != {'text', 'recipient_user_id', 'confirmed_primary_only'}
        or not isinstance(effect.get('text'), str) or not effect['text'].strip()
        or not isinstance(effect.get('recipient_user_id'), str) or not effect['recipient_user_id'].strip()
        or effect.get('confirmed_primary_only') is not True
    ):
        return None
    return {'allowed': outcome == 'allow', 'reply': reply.strip() or None, 'prompt_context': dict(context), 'delivery_effect': dict(effect) if isinstance(effect, dict) else None, 'audit_events': list(events)}


def _append_delivery_effect(reply: str, effect: Any, user_id: str | None) -> str:
    text = str(reply or '')
    if text in {'NO_REPLY', '__NO_REPLY__'} or not isinstance(effect, dict):
        return text
    if effect.get('confirmed_primary_only') is not True or str(effect.get('recipient_user_id') or '') != str(user_id or ''):
        return text
    suffix = str(effect.get('text') or '').strip()
    return text if not suffix or suffix in text else f'{text}\n（{suffix}）'


def _apply_qqma_turn_entitlement(
    *, phase: str, scene: str | None, user_id: str | None, group_id: str | None,
    content: str, message_id: str | None, task_type: str = '', quota_exempt: bool = False,
    quota_exempt_reason: str = '', private_access_requested: bool = False,
    usage_kind: str = '', usage_facts: dict[str, Any] | None = None,
    delivery_state: dict[str, Any] | None, audit_events: list[dict],
) -> tuple[bool, str | None, dict[str, Any]]:
    state = delivery_state if isinstance(delivery_state, dict) else {'prompt_context': {}, 'delivery_effect': None}
    try:
        decision = _resolve_qqma_turn_entitlement({
            'phase': str(phase or ''), 'scene': str(scene or ''), 'user_id': str(user_id or ''),
            'group_id': str(group_id or ''), 'content': str(content or ''), 'message_id': str(message_id or ''),
            'task_type': str(task_type or ''), 'quota_exempt': quota_exempt is True,
            'quota_exempt_reason': str(quota_exempt_reason or ''),
            'private_access_requested': private_access_requested is True,
            'usage_kind': str(usage_kind or ''), 'usage_facts': dict(usage_facts or {}),
        })
    except Exception as exc:
        audit_events.append({'event_type': 'qqma_turn_entitlement_unavailable_bypassed', 'payload': {'phase': phase, 'scene': str(scene or ''), 'error_type': exc.__class__.__name__}})
        return True, None, state
    receipt = _turn_entitlement_receipt_or_none(decision)
    if receipt is None:
        audit_events.append({'event_type': 'qqma_turn_entitlement_unavailable_bypassed', 'payload': {'phase': phase, 'scene': str(scene or '')}})
        return True, None, state
    audit_events.extend(receipt['audit_events'])
    if receipt['prompt_context']:
        state['prompt_context'] = dict(receipt['prompt_context'])
    effect = receipt['delivery_effect']
    if effect is not None:
        if str(effect['recipient_user_id']) == str(user_id or ''):
            state['delivery_effect'] = effect
        else:
            audit_events.append({'event_type': 'qqma_delivery_effect_user_mismatch_suppressed', 'payload': {'phase': phase}})
    return receipt['allowed'], receipt['reply'], state


def _handle_group_turn_entitlement(
    group_id: str | None,
    user_id: str | None,
    content: str,
    message_id: str | None,
    audit_events: list[dict],
    *,
    quota_exempt: bool,
    quota_exempt_reason: str,
) -> tuple[bool, str | None, dict[str, Any]]:
    return _apply_qqma_turn_entitlement(phase='admission', scene='group', user_id=user_id, group_id=group_id, content=content, message_id=message_id, quota_exempt=quota_exempt, quota_exempt_reason=quota_exempt_reason, delivery_state=None, audit_events=audit_events)


def _handle_private_turn_entitlement(user_id: str | None, content: str, message_id: str | None, audit_events: list[dict]) -> tuple[bool, str | None, dict[str, Any]]:
    return _apply_qqma_turn_entitlement(phase='admission', scene='private', user_id=user_id, group_id='', content=content, message_id=message_id, private_access_requested=True, delivery_state=None, audit_events=audit_events)


def _append_ingress_perf(
    audit_events: list[dict],
    *,
    stage: str,
    ingress_started_at: float,
    message_id: str | None,
    scene: str | None,
    user_id: str | None,
    group_id: str | None,
    **extra: Any,
) -> None:
    if ingress_started_at <= 0:
        return
    payload = {
        'stage': stage,
        'trace_id': _trace_id_for_message(message_id, ingress_started_at),
        'message_id': str(message_id or ''),
        'elapsed_ms': int((time.time() - ingress_started_at) * 1000),
        'scene': str(scene or ''),
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
    }
    payload.update(extra)
    audit_events.append({'event_type': 'perf_marker', 'payload': payload})


def _trace_id_for_message(message_id: str | None, ingress_started_at: float = 0.0) -> str:
    raw_message_id = str(message_id or '').strip()
    if raw_message_id:
        clean = re.sub(r'[^A-Za-z0-9_.:-]+', '-', raw_message_id).strip('-')[:80]
        if clean:
            return f'alyx-{clean}'
    seed = f'{float(ingress_started_at or 0.0):.6f}' if ingress_started_at > 0 else uuid.uuid4().hex
    return f'alyx-{hashlib.sha256(seed.encode("utf-8")).hexdigest()[:20]}'


def _strip_mentions(text: str, message_segments: list[dict] | None) -> str:
    result = str(text or '')
    for seg in message_segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        for token in [str(data.get('name') or ''), str(data.get('qq') or ''), str(data.get('display') or '')]:
            token = token.strip()
            if token:
                result = result.replace(f'@{token}', ' ')
    return re.sub(r'\s+', ' ', result).strip()


def _text_with_non_bot_at_mentions(text: str, message_segments: list[dict] | None, self_id: str) -> str:
    return render_text_preserving_context_mentions(text, message_segments, self_id)


def _mentioned_user_context(message_segments: list[dict] | None, self_id: str = '') -> list[dict[str, str]]:
    mentioned: list[dict[str, str]] = []
    seen: set[str] = set()
    sid = str(self_id or '').strip()
    for seg in message_segments or []:
        if not isinstance(seg, dict) or str(seg.get('type') or '') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        uid = str(data.get('qq') or '').strip()
        if not uid or uid == sid or uid in seen:
            continue
        seen.add(uid)
        display = str(data.get('name') or data.get('display') or uid).strip()
        mentioned.append({'user_id': uid[:64], 'display': display[:80]})
        if len(mentioned) >= 8:
            break
    return mentioned


def _merge_reference_user_context(
    mentioned_users: list[dict[str, Any]] | None,
    alias_candidates: list[dict[str, Any]] | None,
    *,
    current_user_id: str = '',
) -> list[dict[str, str]]:
    referenced: list[dict[str, str]] = []
    seen: set[str] = set()
    current_uid = str(current_user_id or '').strip()
    for raw in [*(mentioned_users or []), *(alias_candidates or [])]:
        if not isinstance(raw, dict):
            continue
        uid = str(raw.get('user_id') or '').strip()
        if not uid or uid == current_uid or uid in seen:
            continue
        seen.add(uid)
        display = str(raw.get('display') or raw.get('matched_alias') or uid).strip()
        item = {'user_id': uid[:64], 'display': display[:80]}
        source = str(raw.get('source') or '').strip()
        if source:
            item['source'] = source[:80]
        matched_alias = str(raw.get('matched_alias') or '').strip()
        if matched_alias:
            item['matched_alias'] = matched_alias[:80]
        confidence = raw.get('confidence')
        if confidence is not None:
            item['confidence'] = str(confidence)[:16]
        referenced.append(item)
        if len(referenced) >= 8:
            break
    return referenced


def _is_help_command(content: str, message_segments: list[dict] | None) -> bool:
    decision = _resolve_router_capability('help-command-classification', {
        'text': _strip_mentions(content, message_segments).strip(),
    })
    return bool(isinstance(decision, dict) and decision.get('is_help') is True)


def _parse_cq_message_segments(raw_message: str) -> list[dict]:
    text = str(raw_message or '')
    if not text:
        return []
    segments: list[dict] = []
    pos = 0
    for match in re.finditer(r'\[CQ:([^,\]]+)((?:,[^\]]*)?)\]', text):
        if match.start() > pos:
            plain = html.unescape(text[pos:match.start()])
            if plain:
                segments.append({'type': 'text', 'data': {'text': plain}})
        seg_type = str(match.group(1) or '').strip()
        raw_args = str(match.group(2) or '')
        data: dict[str, Any] = {}
        for part in raw_args.split(','):
            if not part or '=' not in part:
                continue
            key, value = part.split('=', 1)
            key = str(key or '').strip()
            if key:
                data[key] = html.unescape(str(value or ''))
        if seg_type:
            segments.append({'type': seg_type, 'data': data})
        pos = match.end()
    if pos < len(text):
        plain = html.unescape(text[pos:])
        if plain:
            segments.append({'type': 'text', 'data': {'text': plain}})
    return segments


def _normalize_snowluma_message_segments(raw_message: Any) -> list[dict]:
    if isinstance(raw_message, list):
        return [dict(seg) for seg in raw_message if isinstance(seg, dict)]
    if isinstance(raw_message, str):
        parsed = _parse_cq_message_segments(raw_message)
        return parsed or ([{'type': 'text', 'data': {'text': raw_message}}] if raw_message else [])
    return [{'type': 'text', 'data': {'text': str(raw_message or '')}}] if raw_message else []




def _segments_to_text(segments: list[dict] | None) -> str:
    parts: list[str] = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get('type') or '')
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        if seg_type == 'text':
            parts.append(str(data.get('text', '') or ''))
        elif seg_type == 'at':
            name = str(data.get('name') or data.get('display') or data.get('qq') or '').strip()
            if name:
                parts.append(f'@{name}')
    return ''.join(parts).strip()


def _extract_media_from_segments(message_segments: list[dict] | None) -> dict[str, list[dict]]:
    media = {'images': [], 'audio': [], 'files': []}
    for seg in message_segments or []:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get('type') or '')
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        if seg_type == 'image':
            media['images'].append(dict(data))
        elif seg_type == 'record':
            media['audio'].append(dict(data))
        elif seg_type == 'file':
            media['files'].append(dict(data))
    return media


def _extract_quoted_message_id(message_segments: list[dict] | None) -> str:
    for seg in message_segments or []:
        if not isinstance(seg, dict) or str(seg.get('type') or '') != 'reply':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        quoted_message_id = str(data.get('id') or data.get('message_id') or '').strip()
        if quoted_message_id:
            return quoted_message_id
    return ''


def _onebot_message_id_int(value: str) -> int | None:
    text = str(value or '').strip()
    if not re.fullmatch(r'-?\d+', text):
        return None
    return int(text)


def _call_selected_adapter(path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    if str(path or '').strip().lstrip('/') != 'get_msg':
        return None
    result = active_qq_adapter_runtime().perform_action('get_message', message_id=str(payload.get('message_id') or ''), timeout=15)
    return result.get('body') if result.get('ok') and isinstance(result.get('body'), dict) else None


def _resolve_quoted_message(message_segments: list[dict] | None, message_id: str) -> tuple[dict[str, Any] | None, list[dict], list[dict]]:
    quoted_message_id = _extract_quoted_message_id(message_segments)
    inline_text = ''
    for segment in message_segments or []:
        if not isinstance(segment, dict) or segment.get('type') != 'reply':
            continue
        data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
        inline_text_value = data.get('text') or data.get('content') or data.get('body') or ''
        if isinstance(inline_text_value, list):
            inline_text = _segments_to_text(_normalize_snowluma_message_segments(inline_text_value))
        else:
            inline_text = str(inline_text_value).strip()
        if inline_text:
            break
    if quoted_message_id and inline_text:
        return {
            'quoted_message_id': quoted_message_id,
            'text': inline_text,
            'forward_record_expanded': False,
            'user_id': str(data.get('user_id') or data.get('sender_id') or data.get('qq') or '').strip(),
            'nickname': str((data.get('sender') or {}).get('nickname') if isinstance(data.get('sender'), dict) else '').strip(),
            'sender_card': str((data.get('sender') or {}).get('card') if isinstance(data.get('sender'), dict) else '').strip(),
            'message_segments': [],
            'media': {'images': [], 'audio': [], 'files': []},
            'image_count': 0,
            'source': 'inbound_reply_context',
        }, [], []
    quoted_message_id_int = _onebot_message_id_int(quoted_message_id)
    if not quoted_message_id or quoted_message_id_int is None:
        return None, [], []
    result = _call_selected_adapter('/get_msg', {'message_id': quoted_message_id_int})
    data = result.get('data') if isinstance(result, dict) else None
    if not isinstance(data, dict):
        return None, [], []
    raw_message = data.get('message', [])
    quoted_segments = _normalize_snowluma_message_segments(raw_message)
    quoted_media = _extract_media_from_segments(quoted_segments)
    text = _segments_to_text(quoted_segments)
    forward_text = ''
    forward_image_segments: list[dict] = []
    try:
        forward_results = snowluma_forward_records.fetch_forward_records_from_message(quoted_segments, text=text, limit_per_forward=50)
        forward_text = snowluma_forward_records.format_forward_records_for_observed(forward_results)
        forward_image_segments = snowluma_forward_records.image_segments_from_forward_results(forward_results, limit=FORWARD_RECORD_IMAGE_SOURCE_LIMIT)
    except Exception:
        forward_text = ''
        forward_image_segments = []
    quoted_attachments, forward_attachments, attachment_audit, forward_attachment_audit = _prepare_image_source_batch(quoted_media, quoted_segments, forward_image_segments, f'{message_id}-quoted', image_context='quoted_message')
    quoted_attachments.extend(forward_attachments)
    attachment_audit.extend(forward_attachment_audit)
    if forward_text:
        text = f'{text}\n\n{forward_text}'.strip() if text else forward_text
    sender = data.get('sender', {}) if isinstance(data.get('sender'), dict) else {}
    summary = {
        'quoted_message_id': quoted_message_id,
        'text': text,
        'forward_record_expanded': bool(forward_text),
        'user_id': str(data.get('user_id', '') or ''),
        'nickname': str(sender.get('nickname') or ''),
        'sender_card': str(sender.get('card') or ''),
        'message_segments': quoted_segments,
        'media': quoted_media,
        'image_count': len(list(quoted_media.get('images', []) or [])),
    }
    return summary, quoted_attachments, attachment_audit


def _build_quoted_context_views(quoted: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    if not isinstance(quoted, dict):
        return '', {'present': False, 'author': '', 'text': '', 'image_count': 0}
    sender_user_id = str(quoted.get('user_id') or '').strip()
    author = str(quoted.get('sender_card') or quoted.get('nickname') or sender_user_id or '').strip()
    text = str(quoted.get('text') or '').strip()
    image_count = int(quoted.get('image_count', 0) or 0)
    prompt_lines = ['[quoted_message]']
    quoted_message_id = str(quoted.get('quoted_message_id') or '').strip()
    if quoted_message_id:
        prompt_lines.append(f'message_id={quoted_message_id}')
    if sender_user_id:
        prompt_lines.append(f'user_id={sender_user_id}')
    if author:
        prompt_lines.append(f'sender={author}')
    if text:
        prompt_lines.append(f'text={text[:500]}')
    if image_count:
        prompt_lines.append(f'images={image_count}')
    payload = {'present': bool(text or image_count), 'author': author[:80], 'sender': author[:80], 'text': text[:1200], 'image_count': image_count, 'quoted_message_id': quoted_message_id, 'user_id': sender_user_id}
    return '\n'.join(prompt_lines), payload




def _append_forward_records_context(content: str, raw_text: str, message_segments: list[dict] | None, audit_events: list[dict], *, group_id: str | None, user_id: str | None, message_id: str) -> tuple[str, str, str, list[dict]]:
    source_text = str(raw_text or content or '')
    results = snowluma_forward_records.fetch_forward_records_from_message(message_segments, text=source_text, limit_per_forward=50)
    forward_text = snowluma_forward_records.format_forward_records_for_observed(results)
    if not forward_text:
        return content, raw_text, '', []
    audit_events.append({'event_type': 'snowluma_forward_records_context_loaded', 'payload': {
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': str(message_id or ''),
        'forward_count': len(results),
        'chars': len(forward_text),
    }})
    next_content = f'{str(content or "").strip()}\n\n{forward_text}'.strip()
    next_raw_text = f'{str(raw_text or "").strip()}\n\n{forward_text}'.strip()
    forward_image_segments = snowluma_forward_records.image_segments_from_forward_results(results, limit=FORWARD_RECORD_IMAGE_SOURCE_LIMIT)
    return next_content, next_raw_text, forward_text, forward_image_segments

def handle_message(scene: str, user_id: str | None, group_id: str | None, content: str, message_id: str = '', debug_backend: str = '', debug_sync: bool = False, debug_skip_cache: bool = False, display_name: str = '', raw_text: str = '', media: dict | None = None, message_segments: list[dict] | None = None, timestamp: str = '', debug_force_persistent_fail: bool = False, debug_skip_rate_limit: bool = False, dry_run: bool = False, sender_card: str = '', nickname: str = '', sender_title: str = '', sender_role: str = '', raw_message_id: str = '', ingress_started_at: float = 0.0, trusted_identity: bool = False, transport: str = 'snowluma', reply_to_bot_mention: bool = False, account_id: str = '', ingress_event_id: str = '') -> tuple[str, list[dict]]:
    audit_events: list[dict] = []
    inbound_transport = str(transport or 'snowluma').strip().lower()
    if inbound_transport not in {'snowluma', 'qqbot'}:
        inbound_transport = 'snowluma'
    trace_id = _trace_id_for_message(message_id, ingress_started_at)
    bot_self_id = _bot_self_id()
    trigger = _resolve_router_capability('conversation-trigger', {
        'scene': str(scene or ''), 'content': trigger_text_sample(content), 'raw_text': trigger_text_sample(raw_text),
        'message_segments': trigger_message_segments(message_segments), 'bot_self_id': bot_self_id,
        'reply_to_bot': bool(reply_to_bot_mention),
    })
    if (not isinstance(trigger, dict) or type(trigger.get('triggered')) is not bool
            or (scene == 'private' and type(trigger.get('suppress_auto_reply')) is not bool)):
        audit_events.append({'event_type': 'conversation_trigger_unavailable', 'payload': {'scene': str(scene or ''), 'message_id': str(message_id or '')}})
        return '__NO_REPLY__', audit_events
    has_bot_mention = trigger['triggered']
    qq_at_segment_hit = trigger.get('at_segment') is True
    textual_hit = trigger.get('textual') is True
    mention_source = str(trigger.get('source') or 'none')
    matched_prefix = str(trigger.get('matched_prefix') or '')
    clean_content = str((raw_text if trigger.get('text_origin') == 'raw_text' else content) or '')
    if not str(content or '').strip() and clean_content.strip():
        content = clean_content.strip()
    # Ordinary group traffic is captured by the inbound memory/proactive path
    # and may reach QQMA only from a later sealed proactive tick.  Do not let
    # direct callers recreate the retired observed-message model lane.
    if scene == 'group' and not has_bot_mention:
        audit_events.append({'event_type': 'non_at_group_router_tick_owned', 'payload': {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
        }})
        return '__NO_REPLY__', audit_events

    if scene == 'group' and not qq_at_segment_hit:
        if textual_hit:
            audit_events.append({'event_type': 'textual_bot_mention_detected', 'payload': {'raw_content': str(content or '')[:200], 'clean_content': str(clean_content or '')[:200], 'mention_source': mention_source, 'matched_prefix': matched_prefix[:40]}})
            audit_events.append({'event_type': 'bot_mention_normalized', 'payload': {'raw_content': str(content or '')[:200], 'clean_content': str(clean_content or '')[:200], 'mention_source': mention_source, 'matched_prefix': matched_prefix[:40]}})
            content = clean_content or ''
        else:
            if re.search(r'alyx', str(content or ''), flags=re.I):
                audit_events.append({'event_type': 'textual_bot_mention_ignored', 'payload': {'raw_content': str(content or '')[:200], 'clean_content': str(content or '')[:200], 'mention_source': 'none', 'matched_prefix': ''}})

    audit_events.append({'event_type': 'router_entry', 'payload': {'trace_id': trace_id, 'content_received_by_router': str(content or '')[:200], 'task_type_initial': '', 'route_candidate': 'precheck', 'has_image': bool(((media or {}).get('images') or [])), 'is_at_bot': has_bot_mention, 'mention_source': mention_source, 'reply_to_bot_mention': bool(reply_to_bot_mention), 'message_id': str(message_id or ''), 'transport': inbound_transport}})
    _append_ingress_perf(audit_events, stage='router_entry', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, mention_source=mention_source)

    if scene == 'private' and trigger.get('suppress_auto_reply') is True:
        audit_events.append({'event_type': 'private_qq_auto_reply_suppressed', 'payload': {'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'content_preview': str(content or raw_text or '')[:120]}})
        return '', audit_events

    session_control = handle_qqma_session_control(
        scene=scene,
        user_id=user_id,
        group_id=group_id,
        content=content,
        message_id=str(message_id or ''),
        transport=inbound_transport,
    )
    if session_control == {'outcome': 'suppressed', 'reason': 'disabled_command'}:
        audit_events.append({'event_type': 'qqma_session_control_suppressed', 'payload': {
            'user_id': str(user_id or ''),
            'group_id': str(group_id or ''),
            'message_id': str(message_id or ''),
            'command_preview': str(content or '')[:120],
        }})
        return '', audit_events
    if isinstance(session_control, dict) and session_control.get('outcome') in {'handled', 'failed'}:
        audit_events.append({'event_type': 'qqma_session_control_handled', 'payload': {
            'user_id': str(user_id or ''),
            'group_id': str(group_id or ''),
            'message_id': str(message_id or ''),
            'command_preview': str(content or '')[:120],
            'outcome': str(session_control.get('outcome') or ''),
        }})
        return str(session_control.get('reply') or '会话控制暂不可用，请稍后重试喵。'), audit_events

    terminal_content = _terminal_command_content(content, message_segments, bot_self_id)
    pre_gate_terminal = _dispatch_fail_closed_terminal_commands({
        'scene': scene,
        'user_id': str(user_id or ''),
        'actor_user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
        'content': terminal_content,
        'message_segments': [dict(segment) for segment in (message_segments or []) if isinstance(segment, dict)],
        'bot_self_id': bot_self_id,
        'message_id': str(message_id or ''),
    }, phase='pre_gate')
    if pre_gate_terminal is not None:
        audit_events.extend(pre_gate_terminal.get('audit_events', []))
        audit_events.append({'event_type': 'fail_closed_terminal_command_handled', 'payload': {
            'phase': 'pre_gate', 'plugin': pre_gate_terminal['plugin'],
        }})
        return pre_gate_terminal['reply'], audit_events

    cfg = load_config()
    _forward_image_segments: list[dict] = []
    _forward_records_text = ''
    input_cfg = (cfg.get('input_policy', {}) or {}) if isinstance(cfg, dict) else {}
    inbound_text_max_chars = int(input_cfg.get('inbound_text_max_chars', 300) or 300)
    if inbound_text_max_chars > 0:
        original_content = str(content or '')
        original_raw_text = str(raw_text or '')
        is_role_exempt = is_leader_or_above(user_id)
        if (len(original_content) > inbound_text_max_chars or len(original_raw_text) > inbound_text_max_chars) and not is_role_exempt:
            audit_events.append({'event_type': 'input_text_rejected_too_long', 'payload': {'original_content_len': len(original_content), 'original_raw_text_len': len(original_raw_text), 'max_chars': inbound_text_max_chars}})
            return '这么多看不完喵，想清楚再发哦。', audit_events
        if (len(original_content) > inbound_text_max_chars or len(original_raw_text) > inbound_text_max_chars) and is_role_exempt:
            audit_events.append({'event_type': 'input_text_limit_bypassed_for_privileged_role', 'payload': {'user_id': str(user_id or ''), 'original_content_len': len(original_content), 'original_raw_text_len': len(original_raw_text), 'max_chars': inbound_text_max_chars}})
    try:
        content, raw_text, _forward_records_text, _forward_image_segments = _append_forward_records_context(content, raw_text, message_segments, audit_events, group_id=group_id, user_id=user_id, message_id=str(message_id or ''))
        if _forward_records_text and scene == 'group':
            forward_ids = [
                *snowluma_forward_records.extract_forward_segment_ids(message_segments),
                *snowluma_forward_records.extract_forward_ids_from_text(str(raw_text or content or '')),
            ]
            plugin_runtime().dispatch_configured_admitted_message_observers('expanded-forward-message', {
                'user_id': user_id, 'group_id': group_id,
                'message_id': _current_inbound_qq_message_id(message_id, raw_message_id),
                'text': _forward_records_text, 'forward_ids': forward_ids, 'observed_at': timestamp,
            })
    except Exception as exc:
        audit_events.append({'event_type': 'snowluma_forward_records_context_failed', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'error_type': exc.__class__.__name__, 'error': str(exc)[:300]}})
    pre_observation_terminal = _dispatch_admitted_message_terminal_handlers({
        'scene': scene,
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
        'display_name': display_name,
        'sender_card': sender_card,
        'nickname': nickname,
        'sender_title': sender_title,
        'sender_role': sender_role,
        'raw_text': raw_text,
        'media': media or {},
        'message_segments': message_segments or [],
        'message_id': message_id,
        'timestamp': timestamp,
        'content': content,
        'mention_stripped_content': _strip_mentions(content, message_segments).strip(),
        'help_command': _is_help_command(content, message_segments),
        'trusted_identity': trusted_identity is True,
        'dry_run': dry_run,
    }, phase='pre_observation')
    if pre_observation_terminal is not None:
        audit_events.append({'event_type': 'admitted_message_terminal_handler_handled', 'payload': {
            'plugin': pre_observation_terminal['plugin'],
        }})
        return pre_observation_terminal['reply'], audit_events

    if scene in {'group', 'private'} and str(user_id or '').strip():
        _emit_plugin_event('alyx.inbound_activity.v1', {
            'scene': scene, 'group_id': group_id, 'user_id': user_id,
            'message_id': str(message_id or ''), 'text': str(raw_text or content or ''),
        }, audit_events)


    if not has_access(user_id):
        audit_events.append({'event_type': 'acl_entry_gate_bypassed', 'payload': {'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'reason': 'acl_reserved_for_feature_permissions'}})

    terminal_reply = _resolve_pre_qqma_terminal_command({
        'content': content,
        'scene': scene,
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
        'message_id': message_id,
        'message_segments': [dict(segment) for segment in (message_segments or []) if isinstance(segment, dict)],
    }, phase='early')
    if terminal_reply is not None:
        audit_events.append({'event_type': 'pre_qqma_terminal_command_handled', 'payload': {'phase': 'early'}})
        _append_conversation_turn(user_id, group_id, 'assistant', terminal_reply)
        return terminal_reply, audit_events

    qqma_turn_policy = _configured_qqma_turn_policy(content, raw_text, group_id, audit_events)
    if debug_skip_rate_limit:
        audit_events.append({'event_type': 'debug_skip_rate_limit_used', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or '')}})
    rate_limit_interval = 0.1 if scene == 'private' else 0.9
    if not qqma_turn_policy['rate_limit_exempt'] and not check_rate_limit(user_id, group_id, skip=debug_skip_rate_limit, min_interval_seconds=rate_limit_interval):
        audit_events.append({'event_type': 'rate_limit_rejected', 'payload': {'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'min_interval_seconds': rate_limit_interval, 'message_id': str(message_id or '')}})
        return '现在消息有点多，稍后再试。', audit_events
    if qqma_turn_policy['rate_limit_exempt']:
        audit_events.append({'event_type': 'qqma_turn_policy_rate_limit_exempt', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or '')}})

    recent = get_recent(user_id, group_id, limit=3)
    private_instruction_context = []
    user_context_text = _text_with_non_bot_at_mentions(str(raw_text or content or ''), message_segments, bot_self_id) or str(content or '')
    group_member_identity = _read_group_member_identity_for_prompt(
        scene=scene, group_id=group_id, user_id=user_id, audit_events=audit_events,
        route='main_qqma_recent', transport=inbound_transport,
        display_name=display_name, sender_card=sender_card, nickname=nickname,
        sender_title=sender_title, sender_role=sender_role,
    )
    inbound_qq_message_id = _current_inbound_qq_message_id(message_id, raw_message_id)
    current_speaker = _build_current_speaker(
        scene, user_id, group_id, display_name, sender_card, nickname,
        message_id=inbound_qq_message_id, sender_title=sender_title,
        sender_role=sender_role, group_member_identity=group_member_identity,
    )
    recent_identity = _recent_identity_from_speaker(current_speaker, display_name=display_name, sender_card=sender_card, nickname=nickname)
    _append_conversation_turn(
        user_id,
        group_id,
        'user',
        user_context_text,
        message_id=str(message_id or ''),
        alyx_message_id=str(raw_message_id or ''),
        account_id=str(account_id or '') or None,
        entry_id=(str(ingress_event_id or '') or None) if not str(group_id or '').strip() else None,
        display_name=recent_identity['display_name'],
        sender_card=recent_identity['sender_card'],
        nickname=recent_identity['nickname'],
    )
    _record_user_seen(
        user_id=str(user_id or ''),
        group_id=str(group_id or ''),
        display_name=str(recent_identity['display_name'] or recent_identity['nickname'] or ''),
        card=str(recent_identity['sender_card'] or ''),
        message_preview=str(content or ''),
    )

    if not str(current_speaker.get('user_id') or '').strip():
        audit_events.append({'event_type': 'current_speaker_missing_blocked', 'payload': {'sender_user_id': str(user_id or ''), 'group_id': str(group_id or '')}})
        return '我暂时拿不到当前发言人身份喵，请稍后再试。', audit_events
    audit_events.append({'event_type': 'current_speaker_identity_built', 'payload': {
        'group_id': str(group_id or ''),
        'sender_user_id': str(user_id or ''),
        'sender_card': str(recent_identity['sender_card'] or '')[:80],
        'sender_nickname': str(recent_identity['nickname'] or '')[:80],
    }})

    is_at_bot = has_bot_mention

    post_context_terminal = _dispatch_admitted_message_terminal_handlers({
        'recent': recent,
        'scene': scene,
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
        'display_name': display_name,
        'sender_card': sender_card,
        'nickname': nickname,
        'sender_title': sender_title,
        'sender_role': sender_role,
        'raw_text': raw_text,
        'media': media or {},
        'message_segments': message_segments or [],
        'message_id': message_id,
        'timestamp': timestamp,
        'content': content,
        'dry_run': dry_run,
        'mention_stripped_content': _strip_mentions(str(raw_text or content or ''), message_segments).strip(),
    }, phase='post_context')
    if post_context_terminal is not None:
        audit_events.extend(post_context_terminal.get('audit_events', []))
        _append_post_primary_delivery_receipt(
            audit_events,
            plugin=post_context_terminal.get('plugin'),
            receipt=post_context_terminal.get('post_primary_delivery'),
        )
        audit_events.append({'event_type': 'admitted_message_terminal_handler_handled', 'payload': {
            'phase': 'post_context', 'plugin': post_context_terminal['plugin'],
        }})
        if post_context_terminal['reply']:
            _append_conversation_turn(user_id, group_id, 'assistant', post_context_terminal['reply'])
        return post_context_terminal['reply'], audit_events

    terminal_reply = _resolve_pre_qqma_terminal_command({
        'content': content,
        'scene': scene,
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
        'message_id': message_id,
        'message_segments': [dict(segment) for segment in (message_segments or []) if isinstance(segment, dict)],
    }, phase='late')
    if terminal_reply is not None:
        audit_events.append({'event_type': 'pre_qqma_terminal_command_handled', 'payload': {'phase': 'late'}})
        _append_conversation_turn(user_id, group_id, 'assistant', terminal_reply)
        return terminal_reply, audit_events
    if scene == 'group' and not dry_run:
        plugin_runtime().dispatch_configured_admitted_message_observers('observed-conversation-message', {
            'group_id': str(group_id or ''), 'user_id': str(user_id or ''),
            'message_id': _current_inbound_qq_message_id(message_id, raw_message_id),
            'ingress_event_id': str(ingress_event_id or ''),
            'raw_text': str(raw_text or content or ''), 'message_segments': list(message_segments or []),
            'self_id': str(bot_self_id or ''), 'media': dict(media or {}), 'nickname': nickname,
        })
    skill_reply = _route_plugins(content, {'recent': recent, 'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'bot_self_id': bot_self_id, 'display_name': display_name, 'sender_card': sender_card, 'nickname': nickname, 'sender_title': sender_title, 'sender_role': sender_role, 'raw_text': raw_text, 'media': media or {}, 'message_segments': message_segments or [], 'message_id': message_id, 'timestamp': timestamp, 'content': content, 'dry_run': dry_run, 'transport': inbound_transport, 'identity_trusted': bool(trusted_identity)})
    if isinstance(skill_reply, dict) and skill_reply.get('handled'):
        if scene == 'group':
            audit_events.append({'event_type': 'group_instruction_reply', 'payload': {}})
        reply_text = str(skill_reply.get('reply') or '')
        _record_plugin_instruction_interaction(
            skill_reply,
            user_id=user_id,
            group_id=group_id,
            user_text=user_context_text,
            account_id=str(account_id or '') or None,
            entry_id=str(ingress_event_id or '') or None,
            message_id=prompt_message_id(str(raw_message_id or '')) or prompt_message_id(str(message_id or '')),
            display_name=recent_identity['display_name'],
            sender_card=recent_identity['sender_card'],
            nickname=recent_identity['nickname'],
        )
        instruction_reply = skill_reply.get('qqma_unread_instruction_reply') is not False
        reply_delivery = skill_reply.get('reply_delivery') if isinstance(skill_reply.get('reply_delivery'), dict) else {}
        if reply_delivery:
            audit_events.append({'event_type': 'skill_reply_delivery', 'payload': reply_delivery})
        if scene == 'private' and instruction_reply:
            audit_events.append({'event_type': 'private_instruction_reply', 'payload': {}})
        if reply_text and scene != 'private':
            _append_conversation_turn(user_id, group_id, 'assistant', reply_text, instruction_interaction=instruction_reply)
        _append_post_primary_delivery_receipt(
            audit_events,
            plugin=skill_reply.get('plugin'),
            receipt=skill_reply.get('post_primary_delivery'),
        )
        return reply_text, audit_events
    if skill_reply:
        _append_conversation_turn(user_id, group_id, 'assistant', skill_reply)
        return skill_reply, audit_events

    post_plugin_terminal = _dispatch_admitted_message_terminal_handlers({
        'content': content,
        'scene': scene,
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
        'display_name': display_name,
        'sender_card': sender_card,
        'nickname': nickname,
        'sender_title': sender_title,
        'sender_role': sender_role,
        'raw_text': raw_text,
        'message_id': message_id,
        'timestamp': timestamp,
        'recent': recent,
        'dry_run': dry_run,
    }, phase='post_plugin')
    if post_plugin_terminal is not None:
        audit_events.extend(post_plugin_terminal.get('audit_events', []))
        _append_post_primary_delivery_receipt(
            audit_events,
            plugin=post_plugin_terminal.get('plugin'),
            receipt=post_plugin_terminal.get('post_primary_delivery'),
        )
        audit_events.append({'event_type': 'admitted_message_terminal_handler_handled', 'payload': {
            'phase': 'post_plugin', 'plugin': post_plugin_terminal['plugin'],
        }})
        if post_plugin_terminal['reply']:
            _append_conversation_turn(user_id, group_id, 'assistant', post_plugin_terminal['reply'], scene=scene)
        return post_plugin_terminal['reply'], audit_events


    _append_ingress_perf(audit_events, stage='qqma_local_routes_done', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id)
    async_enabled, task_type, conversation_id, cache_hit = should_async(scene, content, user_id, group_id, skip_cache=debug_skip_cache)
    quota_checked = False
    qqma_delivery_state: dict[str, Any] = {'prompt_context': {}, 'delivery_effect': None}
    audit_events.append({'event_type': 'before_kb_precheck', 'payload': {'query': str(content or '')[:120], 'message_id': str(message_id or '')}})
    payload_preview = build_manager_payload(content=content, recent=recent, user_id=str(user_id or ''), role='user', group_id=str(group_id or ''), allowed=True)
    classification = _resolve_router_capability('message-task-classification', {
        'content': str(content or ''), 'group_id': str(group_id or ''), 'user_id': str(user_id or ''),
    })
    if isinstance(classification, dict) and set(classification) == {'task_type'}:
        plugin_task_type = classification.get('task_type')
        if isinstance(plugin_task_type, str) and re.fullmatch(r'[a-z][a-z0-9_]{0,63}', plugin_task_type):
            payload_preview['task_type'] = plugin_task_type
    payload_preview['_openclaw_ingress'] = {
        'user_trigger': True,
        'transport': inbound_transport,
        'account_id': str(account_id or '').strip(),
        'user_id': str(user_id or '').strip(),
        'group_id': str(group_id or '').strip(),
    }
    payload_preview['_trace_id'] = trace_id
    if ingress_started_at > 0:
        payload_preview['_ingress_started_at'] = float(ingress_started_at)
    direct_turn = _configured_direct_turn_directive(scene, group_id, user_id, has_bot_mention, message_id)
    reserved_context = set(payload_preview) | {'task_type', 'message_id', 'session_key', 'session_id', 'user_id', 'group_id', 'account_id', 'agent_id', 'model', 'delivery_policy'}
    if direct_turn and not (set(direct_turn['context']) & reserved_context):
        payload_preview.update(direct_turn['context'])
        payload_preview['task_type'] = direct_turn['task_type']
        audit_events.append(direct_turn['audit_event'])
    else:
        direct_turn = None
    group_refusal = _group_session_refusal(scene, content, group_id, user_id, message_id)
    if group_refusal is not None:
        audit_events.append({'event_type': 'qqma_group_session_c_refusal_short_reply', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(message_id or ''), 'category': group_refusal['category'], 'route': 'direct_mention'}})
        _append_conversation_turn(user_id, group_id, 'assistant', group_refusal['reply'])
        return group_refusal['reply'], audit_events
    if scene == 'private' and not dry_run:
        private_allowed, private_reply, private_delivery_state = _handle_private_turn_entitlement(user_id, content, message_id, audit_events)
        qqma_delivery_state = private_delivery_state
        payload_preview['turn_prompt_context'] = private_delivery_state.get('prompt_context', {})
        payload_preview['delivery_effect'] = private_delivery_state.get('delivery_effect')
        if not private_allowed:
            return str(private_reply or ''), audit_events
        quota_checked = True
    if str(payload_preview.get('task_type', '') or '') == 'knowledge_native':
        audit_events.append({'event_type': 'knowledge_native_task_routed', 'payload': {'task_type': 'knowledge_native', 'knowledge_context_attached': False, 'source_facts_attached': False}})
    audit_events.append({'event_type': 'defer_decision', 'payload': {'message_id': message_id, 'conversation_id': conversation_id, 'defer_decision': async_enabled, 'defer_task_type': task_type, 'cache_hit': None, 'cache': 'disabled'}})
    _append_ingress_perf(audit_events, stage='qqma_route_decided', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, task_type=task_type, async_enabled=async_enabled)
    if debug_sync:
        audit_events.append({'event_type': 'debug_sync_enabled', 'payload': {'message_id': message_id, 'debug_backend': debug_backend}})
        audit_events.append({'event_type': 'async_bypassed_for_debug', 'payload': {'message_id': message_id}})
        audit_events.append({'event_type': 'busy_bypassed_for_debug', 'payload': {'message_id': message_id}})
        if debug_skip_cache:
            audit_events.append({'event_type': 'cache_bypassed_for_debug', 'payload': {'message_id': message_id}})
    acquired_sync_lock = False
    direct_reservation_id = ''
    direct_admission_id = ''
    direct_entry_id = ''
    private_admission_id = ''
    private_entry_id = ''
    audit_events.append({'event_type': 'before_any_chat_route', 'payload': {'content': str(content or '')[:160], 'reason': 'pre_persistent_dispatch', 'about_to_route_chat': True, 'task_type': task_type}})
    _append_ingress_perf(audit_events, stage='qqma_sync_lock_wait_start', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, conversation_id=conversation_id)
    if not try_acquire(conversation_id):
        audit_events.append({'event_type': 'sync_reply_busy', 'payload': {'message_id': message_id, 'conversation_id': conversation_id}})
        return str((cfg.get('async_reply', {}) or {}).get('busy_reply', '上一条还在处理，等一下喵。')), audit_events
    acquired_sync_lock = True
    _append_ingress_perf(audit_events, stage='qqma_sync_lock_acquired', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, conversation_id=conversation_id)
    try:
        # Reserve before building the prompt; durable admission settles the exact snapshot.
        if scene == 'private' and not dry_run:
            if not uses_air_task_runtime():
                raise RuntimeError('private unread requires AIR task runtime')
            private_admission_id = 'private-' + uuid.uuid4().hex
            private_instruction_context = reserve_private_instruction_turns(str(account_id or ''), str(user_id or ''), private_admission_id)
        if scene == 'group' and not (direct_turn and direct_turn['bypass_entitlement']):
            quota_allowed, quota_reply, _quota_info = _handle_group_turn_entitlement(
                group_id, user_id, content, message_id, audit_events,
                quota_exempt=qqma_turn_policy['quota_exempt'],
                quota_exempt_reason=qqma_turn_policy['quota_exempt_reason'],
            )
            qqma_delivery_state = _quota_info
            payload_preview['turn_prompt_context'] = _quota_info.get('prompt_context', {})
            payload_preview['delivery_effect'] = _quota_info.get('delivery_effect')
            if not quota_allowed:
                return str(quota_reply or ''), audit_events
            quota_checked = True
        payload = payload_preview
        quoted_message, quoted_attachments, quoted_attachment_audit = _resolve_quoted_message(message_segments, message_id)
        if _extract_quoted_message_id(message_segments):
            audit_events.append({'event_type': 'quoted_message_detected', 'payload': {'quote_message_id': _extract_quoted_message_id(message_segments), 'group_id': str(group_id or ''), 'sender_user_id': str(user_id or '')}})
        quoted_context, quoted_context_obj = _build_quoted_context_views(quoted_message)
        _append_ingress_perf(audit_events, stage='qqma_quote_context_ready', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, quoted=bool(quoted_message))
        if quoted_message:
            audit_events.append({'event_type': 'quoted_message_fetched', 'payload': {'quote_message_id': str(quoted_message.get('quoted_message_id') or ''), 'quoted_text_chars': len(str(quoted_message.get('text') or '')), 'quoted_text_preview': str(quoted_message.get('text') or '')[:120]}})
            audit_events.append({'event_type': 'quoted_context_extracted', 'payload': {'quote_message_id': str(quoted_message.get('quoted_message_id') or ''), 'quoted_text_chars': len(str(quoted_message.get('text') or '')), 'quoted_text_preview': str(quoted_message.get('text') or '')[:120]}})
            audit_events.append({'event_type': 'speaker_identity_quoted_context_separated', 'payload': {
                'group_id': str(group_id or ''),
                'sender_user_id': str(user_id or ''),
                'quoted_user_id': str(quoted_message.get('user_id') or ''),
            }})
        elif _extract_quoted_message_id(message_segments):
            audit_events.append({'event_type': 'quoted_context_fetch_failed', 'payload': {'quote_message_id': _extract_quoted_message_id(message_segments), 'group_id': str(group_id or ''), 'sender_user_id': str(user_id or '')}})
        else:
            audit_events.append({'event_type': 'quoted_context_absent', 'payload': {'group_id': str(group_id or ''), 'sender_user_id': str(user_id or '')}})
        current_text = str(content or '').strip()
        segment_current_text = _text_with_non_bot_at_mentions(str(raw_text or content or ''), message_segments, bot_self_id)
        if segment_current_text and current_text and qq_at_segment_hit:
            current_text = segment_current_text
        if scene == 'group' and has_bot_mention and str(user_id or '').strip():
            payload['message_id'] = inbound_qq_message_id or str(message_id or raw_message_id or '').strip()
            payload['reply_delivery'] = {
                'direct_bot_mention': True,
                'mention_source': mention_source,
                'quote_message_id': inbound_qq_message_id,
                'quote_from_metadata_message_id': True,
                'quote_metadata_with_at': True,
                'allowed_reply_targets': ([{
                    'user_id': str(user_id or '').strip(),
                    'message_id': inbound_qq_message_id,
                }] if inbound_qq_message_id else []),
            }
        if scene == 'group' and has_bot_mention and not dry_run:
            from plugins.interaction_trigger.runtime import recent_unread_context_for_message
            reserved = recent_unread_context_for_message(
                group_id=str(group_id or ''), message_id=str(payload.get('message_id') or message_id or ''),
                ingress_event_id=str(ingress_event_id or ''),
                account_id=str(account_id or ''),
            )
            if reserved:
                direct_reservation_id = str(payload.get('message_id') or message_id or '')
                direct_admission_id = str(reserved.pop('_air_admission_id', '') or '')
                direct_entry_id = str(reserved.pop('_air_current_entry_id', '') or '')
                if not direct_admission_id or not direct_entry_id:
                    raise RuntimeError('direct admission identity missing')
                payload['_air_admission_id'] = direct_admission_id
                # The canonical speaker block is rebuilt from this local object
                # below, so the reservation identity has to ride on it instead of
                # on a payload key that may not exist yet.
                current_speaker['entry_id'] = direct_entry_id
                payload['group_recent_context'] = reserved
        payload, payload_context = _build_qqma_prompt_payload(
            base_payload=payload,
            task_type=task_type,
            current_text=current_text,
            raw_content=content,
            user_id=user_id,
            group_id=group_id,
            display_name=display_name,
            sender_card=sender_card,
            nickname=nickname,
            current_speaker=current_speaker,
            recent=recent,
            quoted_context_obj=quoted_context_obj,
            quoted_context=quoted_context,
            message_segments=message_segments,
            media=media,
            message_id=str(message_id or raw_message_id or ''),
            bot_self_id=bot_self_id,
            debug_backend=debug_backend,
            debug_force_persistent_fail=debug_force_persistent_fail,
            audit_events=audit_events,
        )
        if private_instruction_context:
            payload['private_instruction_context'] = private_instruction_context
        _append_ingress_perf(audit_events, stage='qqma_payload_built', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, task_type=task_type)
        identity_augmentation = payload_context.get('identity_augmentation') if isinstance(payload_context.get('identity_augmentation'), dict) else {}
        _audit_main_qqma_payload_context(
            audit_events,
            group_id=group_id,
            user_id=user_id,
            quoted_context_obj=quoted_context_obj,
            current_text=current_text,
            identity_augmentation=identity_augmentation,
        )
        if quoted_message:
            audit_events.append({'event_type': 'quoted_message_extracted', 'payload': {'raw_message': str(raw_text or '')[:300], 'quoted_text_preview': str(quoted_message.get('text', '') or '')[:200]}})
        inbound_attachments, forward_attachments, attachment_audit, forward_attachment_audit = _prepare_image_source_batch(media, message_segments, _forward_image_segments, message_id, image_context='current_user_message')
        if attachment_audit or forward_attachment_audit:
            audit_events.append({'event_type': 'image_tool_source_collected', 'payload': {'image_source_count': len(inbound_attachments) + len(forward_attachments), 'items': (attachment_audit + forward_attachment_audit)[:4]}})
        if quoted_message:
            audit_events.append({'event_type': 'quoted_message_resolved', 'payload': {
                'quoted_message_id': quoted_message.get('quoted_message_id', ''),
                'quoted_text_preview': str(quoted_message.get('text', '') or '')[:200],
                'quoted_image_count': int(quoted_message.get('image_count', 0) or 0),
                'quoted_image_source_count': len(quoted_attachments),
                'quoted_image_source_items': quoted_attachment_audit[:4],
            }})
        image_tool_sources = (inbound_attachments + quoted_attachments + forward_attachments)[:QQMA_IMAGE_TOOL_SOURCE_LIMIT]
        payload = _attach_image_tool_sources_to_payload(payload, current_text=current_text, image_tool_sources=image_tool_sources)
        if bool(payload.get('image_tool_required')):
            extra_allowed, extra_reply, qqma_delivery_state = _apply_qqma_turn_entitlement(
                phase='usage', usage_kind='image_input', scene=scene,
                user_id=user_id,
                group_id=group_id,
                content=content,
                message_id=message_id,
                delivery_state=qqma_delivery_state,
                audit_events=audit_events,
                usage_facts={'image_source_count': len(image_tool_sources), 'task_type': str(payload.get('task_type') or '')},
            )
            if not extra_allowed:
                return str(extra_reply or ''), audit_events
            payload['turn_prompt_context'] = qqma_delivery_state.get('prompt_context', {})
            payload['delivery_effect'] = qqma_delivery_state.get('delivery_effect')
        _append_ingress_perf(audit_events, stage='qqma_attachments_ready', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, image_source_count=len(image_tool_sources))
        if direct_reservation_id:
            from alyx_interaction_runtime.app.air_model_request import message_text_for_payload
            if payload.get('group_recent_context') != reserved:
                raise RuntimeError('reserved unread projection changed')
            message_text_for_payload(payload)
        if dry_run:
            audit_events.append({'event_type': 'persistent_dispatch_dry_run_skipped', 'payload': {'task_type': str(payload.get('task_type', '') or ''), 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'message_id': str(message_id or '')}})
            return '__NO_REPLY__', audit_events
        audit_events.append({'event_type': 'persistent_direct_dispatch', 'payload': {'task_type': str(payload.get('task_type', '') or ''), 'manager_mode_bypassed': True, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'image_source_count': len(image_tool_sources), 'quoted_message_attached': bool(quoted_message), 'direct_bot_mention': bool((payload.get('reply_delivery') or {}).get('direct_bot_mention'))}})
        _append_ingress_perf(audit_events, stage='qqma_persistent_submit_start', ingress_started_at=ingress_started_at, message_id=message_id, scene=scene, user_id=user_id, group_id=group_id, task_type=str(payload.get('task_type', '') or ''))
        audit_events.append({'event_type': 'persistent_payload_current_message', 'payload': {'preview': current_text[:200]}})
        audit_events.append({'event_type': 'persistent_payload_quoted_context_present', 'payload': {'present': bool(quoted_context), 'preview': str(quoted_context or '')[:160]}})
        audit_events.append({'event_type': 'persistent_payload_recent_context_size', 'payload': {'size': len(recent[-3:])}})
        if uses_air_task_runtime():
            from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime

            session_state = get_air_task_runtime().resolve_conversation(str(account_id or ''), conversation_id)
            payload['message_id'] = str(payload.get('message_id') or message_id or raw_message_id or trace_id)
            payload['_air_session_id'] = str(session_state['session_id'])
            if private_admission_id:
                payload['_air_admission_id'] = private_admission_id
            model_override = str(session_state.get('model_override') or '').strip()
            if model_override:
                payload['model'] = model_override
            payload['_air_delivery_context'] = _model_task_delivery_context(
                scene=scene, user_id=user_id, group_id=group_id, content=content,
                current_text=current_text, message_id=str(message_id or ''),
                raw_message_id=str(raw_message_id or ''), timestamp=timestamp,
                transport=inbound_transport, account_id=str(account_id or ''),
                trusted_identity=trusted_identity, display_name=display_name,
                sender_card=sender_card, nickname=nickname,
                sender_title=sender_title, sender_role=sender_role,
                raw_text=raw_text, message_segments=list(message_segments or []),
                ingress_started_at=ingress_started_at,
                reply_to_bot_mention=reply_to_bot_mention,
                delivery_state=qqma_delivery_state,
                task_type=str(payload.get('task_type') or ''),
            )
        result = generate_model_reply(payload, int(cfg.get('manager', {}).get('timeout_seconds', 45) or 45))
        if bool(result.get('reply_suppressed', False)):
            reply = '__NO_REPLY__'
            suppressed_event = 'air_task_queued' if str(result.get('reason') or '') == 'air_task_pending' else 'model_reply_deferred'
            audit_events.append({'event_type': suppressed_event, 'payload': {
                'message_id': str(message_id or ''),
                'session_key': str(result.get('session_key') or ''),
                'run_id': str(result.get('run_id') or ''),
                'task_id': str(result.get('task_id') or ''),
                'reason': str(result.get('reason', '') or ''),
            }})
            audit_events.append({'event_type': 'backend_used', 'payload': {'backend_used': result.get('backend_used', ''), 'fallback_used': bool(result.get('fallback_used', False)), 'reply_suppressed': True, 'debug_backend': debug_backend or 'persistent'}})
            return reply, audit_events
        return finalize_model_result(
            payload=payload, result=result, scene=scene, user_id=user_id,
            group_id=group_id, content=content, message_id=str(message_id or ''),
            current_text=current_text, delivery_state=qqma_delivery_state,
            audit_events=audit_events,
        )
    except Exception as exc:
        audit_events.append({'event_type': 'persistent_dispatch_failed', 'payload': {'content': content, 'exception_type': exc.__class__.__name__, 'error_preview': str(exc)[:500]}})
        return 'NO_REPLY', audit_events
    finally:
        if private_admission_id:
            try:
                finish_private_instruction_reservation(str(account_id or ''), str(user_id or ''), private_admission_id)
            except Exception as exc:
                audit_events.append({'event_type': 'private_unread_recovery_deferred', 'payload': {'exception_type': exc.__class__.__name__}})
        if direct_reservation_id and direct_admission_id:
            from plugins.interaction_trigger.runtime import finish_direct_reservation
            try:
                finish_direct_reservation(group_id=str(group_id or ''), message_id=direct_reservation_id, admission_id=direct_admission_id, entry_id=direct_entry_id)
            except Exception as exc:
                audit_events.append({'event_type': 'direct_unread_recovery_deferred', 'payload': {'exception_type': exc.__class__.__name__}})
        if acquired_sync_lock:
            release(conversation_id)
