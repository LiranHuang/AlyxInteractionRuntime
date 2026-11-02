from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


_QQMA_OUTPUT_DELIVERY_KEY = re.compile(r'^[0-9a-f]{64}$')
_QQMA_OUTPUT_DELIVERY_MAX_EFFECTS = 8
_QQMA_OUTPUT_DELIVERY_MAX_CHARS = 12_000
_POST_PRIMARY_DELIVERY_PLUGIN = re.compile(r'^[a-z][a-z0-9_-]{0,63}$')
_POST_PRIMARY_DELIVERY_JOB_ID = re.compile(r'^[A-Za-z0-9:_-]{1,160}$')
_ADAPTER_ACTION_TARGET_ID = re.compile(r'^\d{5,20}$')
_REPLY_TARGET_MESSAGE_ID = re.compile(r'^-?\d{1,20}$')


def runtime_from_events(audit_events: list[dict], scene: str, dry_run: bool) -> dict[str, Any]:
    """Project QQMA audit events into the AIR outbound runtime receipt."""
    runtime = {
        'backend_used': None,
        'fallback_to_cli': False,
        'fallback_used': False,
        'cache_hit': None,
        'cache': 'disabled',
        'route_type': 'chat',
        'skill': None,
        'dry_run': dry_run,
        'manager_tools': {
            'memory_search_called': None,
            'memory_get_called': None,
            'memory_hit': None,
            'knowledge_hit': None,
            'tool_names': [],
            'tool_call_count': 0,
            'knowledge_sources': [],
            'execution_trace_present': False,
            'tool_summary_present': False,
            'system_tools_visible': False,
        },
    }
    for event in audit_events:
        if not isinstance(event, dict):
            continue
        event_type = event.get('event_type')
        payload = event.get('payload', {}) if isinstance(event.get('payload'), dict) else {}
        if event_type == 'defer_decision':
            runtime['cache_hit'] = None
            runtime['cache'] = 'disabled'
            runtime['route_type'] = str(payload.get('defer_task_type', runtime['route_type']) or runtime['route_type'])
        elif event_type == 'backend_selected':
            runtime['backend_used'] = str(payload.get('mode', '') or runtime['backend_used'] or '')
            runtime['fallback_to_cli'] = bool(payload.get('fallback_to_cli_enabled', False))
        elif event_type == 'backend_used':
            runtime['backend_used'] = str(payload.get('backend_used', '') or runtime['backend_used'] or '')
            runtime['fallback_used'] = bool(payload.get('fallback_used', False))
        elif event_type == 'persistent_success':
            runtime['backend_used'] = str(payload.get('backend_used', '') or runtime['backend_used'] or 'persistent_session')
            runtime['fallback_used'] = bool(payload.get('fallback_used', False))
        elif event_type == 'manager_tool_observation':
            runtime['manager_tools'] = {
                'memory_search_called': payload.get('memory_search_called', None),
                'memory_get_called': payload.get('memory_get_called', None),
                'memory_hit': payload.get('memory_hit', None),
                'knowledge_hit': payload.get('knowledge_hit', None),
                'tool_names': list(payload.get('tool_names', []) or [])[:10],
                'tool_call_count': int(payload.get('tool_call_count', 0) or 0),
                'knowledge_sources': list(payload.get('knowledge_sources', []) or [])[:10],
                'execution_trace_present': bool(payload.get('execution_trace_present', False)),
                'tool_summary_present': bool(payload.get('tool_summary_present', False)),
                'system_tools_visible': bool(payload.get('system_tools_visible', False)),
            }
    return runtime


def _first_event_payload(audit_events: list[dict], event_type: str) -> dict[str, Any]:
    for event in audit_events or []:
        if isinstance(event, dict) and event.get('event_type') == event_type:
            return event.get('payload') if isinstance(event.get('payload'), dict) else {}
    return {}


def direct_reply_payload(audit_events: list[dict]) -> dict[str, Any]:
    return _first_event_payload(audit_events, 'qqma_direct_reply_ready')


def events_mark_direct_reply(audit_events: list[dict]) -> bool:
    return bool(direct_reply_payload(audit_events))


def direct_reply_user_id(audit_events: list[dict]) -> str:
    return str(direct_reply_payload(audit_events).get('reply_user_id') or '').strip()


def skill_reply_delivery_payload(audit_events: list[dict]) -> dict[str, Any]:
    return _first_event_payload(audit_events, 'skill_reply_delivery')


def post_primary_delivery_receipts(audit_events: list[dict]) -> list[dict[str, Any]]:
    """Project opaque plugin jobs that wait for the primary outbound receipt."""
    receipts: list[dict[str, Any]] = []
    for event in audit_events or []:
        if not isinstance(event, dict) or event.get('event_type') != 'post_primary_delivery_deferred':
            continue
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        if (
            set(payload) != {'plugin', 'job_id', 'owns_job'}
            or not isinstance(payload.get('plugin'), str)
            or _POST_PRIMARY_DELIVERY_PLUGIN.fullmatch(payload['plugin']) is None
            or not isinstance(payload.get('job_id'), str)
            or _POST_PRIMARY_DELIVERY_JOB_ID.fullmatch(payload['job_id']) is None
            or type(payload.get('owns_job')) is not bool
        ):
            continue
        receipts.append({
            'plugin': payload['plugin'],
            'job_id': payload['job_id'],
            'owns_job': payload['owns_job'],
        })
    return receipts


def adapter_action_requests(audit_events: list[dict], *, scene: str, group_id: str) -> list[dict[str, str]]:
    """Project validated plugin requests onto AIR's provider-neutral action surface."""
    requests: list[dict[str, str]] = []
    expected_group = str(group_id or '').strip()
    for event in audit_events or []:
        if not isinstance(event, dict) or event.get('event_type') != 'air_adapter_action_requested':
            continue
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        action = str(payload.get('action') or '').strip()
        target_id = str(payload.get('target_id') or '').strip()
        target_group = str(payload.get('group_id') or '').strip()
        if (
            set(payload) != {'action', 'target_id', 'group_id'}
            or action != 'poke'
            or _ADAPTER_ACTION_TARGET_ID.fullmatch(target_id) is None
            or str(scene or '').strip() != 'group'
            or not expected_group
            or target_group != expected_group
        ):
            continue
        requests.append({'action': action, 'target_id': target_id, 'group_id': target_group})
    return requests[:1]


def reply_target_request(audit_events: list[dict], *, scene: str, group_id: str) -> dict[str, Any]:
    """Project one validated plugin reply target onto AIR's generic group transport."""
    payloads = [
        event.get('payload')
        for event in audit_events or []
        if isinstance(event, dict) and event.get('event_type') == 'air_reply_target_requested'
    ]
    if len(payloads) != 1 or not isinstance(payloads[0], dict):
        return {}
    payload = payloads[0]
    message_id = str(payload.get('message_id') or '').strip()
    user_id = str(payload.get('user_id') or '').strip()
    target_group = str(payload.get('group_id') or '').strip()
    mention_user = payload.get('mention_user')
    if (
        set(payload) != {'message_id', 'user_id', 'mention_user', 'group_id'}
        or str(scene or '').strip() != 'group'
        or target_group != str(group_id or '').strip()
        or (not message_id and not user_id)
        or (message_id and _REPLY_TARGET_MESSAGE_ID.fullmatch(message_id) is None)
        or (user_id and _ADAPTER_ACTION_TARGET_ID.fullmatch(user_id) is None)
        or type(mention_user) is not bool
        or (mention_user and not user_id)
    ):
        return {}
    return {
        'message_id': message_id,
        'user_id': user_id,
        'mention_user': mention_user,
    }


def qqma_output_delivery_effects(audit_events: list[dict]) -> list[dict[str, Any]]:
    """Project Router's opaque, bounded plugin follow-up delivery plan.

    The projection intentionally validates only generic transport fields.  It
    never decodes a plugin operation or domain payload.
    """
    payloads = [
        event.get('payload')
        for event in audit_events or []
        if isinstance(event, dict) and event.get('event_type') == 'qqma_output_delivery_effects_ready'
    ]
    if len(payloads) != 1 or not isinstance(payloads[0], dict) or set(payloads[0]) != {'effects'}:
        return []
    return validate_qqma_output_delivery_effects(payloads[0].get('effects'))


def validate_qqma_output_delivery_effects(raw_effects: Any) -> list[dict[str, Any]]:
    """Validate one opaque plugin follow-up plan for every QQMA delivery path."""
    if not isinstance(raw_effects, list) or len(raw_effects) > _QQMA_OUTPUT_DELIVERY_MAX_EFFECTS:
        return []
    effects: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for effect in raw_effects:
        if (
            not isinstance(effect, dict) or set(effect) != {'text', 'delivery_key'}
            or not isinstance(effect.get('text'), str) or not effect['text'].strip()
            or len(effect['text']) > _QQMA_OUTPUT_DELIVERY_MAX_CHARS
            or not isinstance(effect.get('delivery_key'), str)
            or not _QQMA_OUTPUT_DELIVERY_KEY.fullmatch(effect['delivery_key'])
            or effect['delivery_key'] in seen_keys
        ):
            return []
        seen_keys.add(effect['delivery_key'])
        effects.append({
            'text': effect['text'].strip(),
            'delivery_key': effect['delivery_key'],
        })
    return effects


def outbound_result_confirms_delivery(result: dict[str, Any]) -> bool:
    """Return the one generic receipt predicate required before follow-ups."""
    return (
        bool(result.get('success'))
        and not bool(result.get('skipped'))
        and str(result.get('reason') or '') != 'duplicate_suppressed'
    )


def tail_runtime_from_log(log_path: Path) -> dict[str, Any]:
    runtime: dict[str, Any] = {}
    if not log_path.exists():
        return runtime
    for line in reversed(log_path.read_text(encoding='utf-8', errors='ignore').splitlines()[-120:]):
        try:
            entry = json.loads(line)
        except Exception:
            continue
        event_type = entry.get('event_type')
        payload = entry.get('payload', {}) if isinstance(entry.get('payload'), dict) else {}
        if event_type == 'persistent_success' and 'backend_used' not in runtime:
            runtime['backend_used'] = payload.get('backend_used') or 'persistent_session'
            runtime['fallback_used'] = bool(payload.get('fallback_used', False))
        elif event_type == 'backend_selected' and 'fallback_to_cli' not in runtime:
            runtime['fallback_to_cli'] = bool(payload.get('fallback_to_cli_enabled', False))
            runtime.setdefault('backend_used', payload.get('mode'))
        if {'backend_used', 'fallback_to_cli', 'fallback_used'} <= set(runtime.keys()):
            break
    return runtime
