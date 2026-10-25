from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def runtime_from_events(audit_events: list[dict], scene: str, dry_run: bool) -> dict[str, Any]:
    """Project QQMA audit events into the QQA outbound runtime receipt."""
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
        if event_type == 'pdf_context_injected':
            runtime['route_type'] = 'skill'
            runtime['skill'] = 'pdf_reader'
        elif event_type == 'weekly_report_rate_limit_bypassed':
            runtime['route_type'] = 'skill'
            runtime['skill'] = 'weekly_legion_report'
        elif event_type == 'defer_decision':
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


def private_main_menu_proactive_job(audit_events: list[dict]) -> dict[str, Any]:
    for event in audit_events or []:
        if not isinstance(event, dict) or event.get('event_type') != 'private_main_menu_proactive_qqma_deferred':
            continue
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        job_id = str(payload.get('job_id') or '').strip()
        if job_id:
            return {'job_id': job_id, 'owns_job': bool(payload.get('owns_job'))}
    return {}


def outbound_result_confirms_delivery(result: dict[str, Any]) -> bool:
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
