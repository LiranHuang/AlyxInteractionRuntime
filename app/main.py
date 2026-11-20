from __future__ import annotations

import fnmatch
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import asyncio
import httpx
import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

BASE = Path(os.environ.get('ALYX_REPO_ROOT') or Path(__file__).resolve().parents[1]).resolve()

from alyx_interaction_runtime.app.router import finalize_model_result, handle_message  # type: ignore
from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime  # type: ignore
from alyx_interaction_runtime.app.air_media import append_media_directives  # type: ignore
from alyx_interaction_runtime.app.plugin_dispatch import emit_plugin_event  # type: ignore
from alyx_interaction_runtime.app.plugin_dispatch import plugin_runtime  # type: ignore
from alyx_interaction_runtime.app.admin_console import (
    CONSOLE_ROOT,
    PluginActionExecutionError,
    PluginActionUnavailableError,
    load_preferences as load_admin_preferences,
    plugin_catalog as admin_plugin_catalog,
    recent_dispatches as admin_recent_dispatches,
    run_plugin_action as admin_run_plugin_action,
    runtime_status as admin_runtime_status,
    save_preferences as save_admin_preferences,
    update_plugin as admin_update_plugin,
)
from alyx_interaction_runtime.app.config_service import get_service_log_root, group_message_access_decision, load_runtime_config, private_message_access_decision, resolve_bridge_config_path  # type: ignore
from alyx_interaction_runtime.app.mention_rendering import render_text_preserving_context_mentions, trigger_message_segments, trigger_text_sample  # type: ignore
from alyx_interaction_runtime.app.reply_normalizer import extract_clean_reply, normalize_outbound_reply  # type: ignore
from alyx_interaction_runtime.app.acl import is_system_master
from alyx_interaction_runtime.app.inbound_dedupe_service import complete_inbound_reservation, release_unprocessed_inbound, should_suppress_duplicate_inbound
from alyx_interaction_runtime.app.inbound_recovery import pending_inbound_store
from alyx_interaction_runtime.app.conversation_archive import archive_admitted_message
from alyx_interaction_runtime.app.audit_logger import AUDIT_PATH, audit as unified_audit, read_tail_lines as read_log_tail_lines  # type: ignore
from alyx_interaction_runtime.app.outbound_service import perform_adapter_action_once, send_group_text, send_private_text, send_group_reply, send_private_reply  # type: ignore
from alyx_interaction_runtime.app.security import ensure_safe_path  # type: ignore
from alyx_interaction_runtime.app.time_service import beijing_iso  # type: ignore
from app.qqma_delivery_projection import (
    direct_reply_payload,
    direct_reply_user_id,
    events_mark_direct_reply,
    outbound_result_confirms_delivery,
    runtime_from_events,
    skill_reply_delivery_payload,
)
from alyx_interaction_runtime.app.qqma_session_control import (
    handle_qqma_session_control,
    is_disabled_qqma_session_control_input,
)

from app.adapter_runtime import build_qq_adapter_runtime, register_active_qq_adapter_runtime
from app.air_turn_runtime import AdapterTurnRequest, AirTurnDependencies, AirTurnRuntime, AsyncTurnTracker, reply_segment_gap as runtime_segment_gap

CFG = load_runtime_config()
BRIDGE_CFG = yaml.safe_load(resolve_bridge_config_path().read_text(encoding='utf-8')) or {}
ensure_safe_path(str(BASE / 'alyx_interaction_runtime'))

app = FastAPI(title='Alyx Unified Runtime')
_ASYNC_TURNS = AsyncTurnTracker()


def _dispatch_named_plugin(name: str, content: str, context: dict[str, Any] | None = None):
    """Framework-owned named dispatch bridge supplied to plugin operations."""
    return plugin_runtime().dispatch_named_legacy(name, content, context)


QQ_ADAPTER_RUNTIME = register_active_qq_adapter_runtime(build_qq_adapter_runtime(
    public_asset_url_resolver=lambda path, base_url: plugin_runtime().outbound_public_asset_url(path, base_url),
))

def _internal_plugin_http_response(routed: Any) -> dict[str, Any]:
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if not isinstance(decision, dict):
        raise HTTPException(status_code=502, detail='plugin_capability_unavailable')
    def has_status(value: Any, expected: int | set[int]) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and (value in expected if isinstance(expected, set) else value == expected)
    if (
        set(decision) == {'outcome', 'status', 'body'}
        and decision.get('outcome') == 'http_success'
        and has_status(decision.get('status'), 200)
        and isinstance(decision.get('body'), dict)
    ):
        return dict(decision['body'])
    if (
        set(decision) == {'outcome', 'status', 'detail'}
        and decision.get('outcome') == 'http_rejected'
        and has_status(decision.get('status'), 400)
        and isinstance(decision.get('detail'), str)
        and bool(decision['detail'].strip())
    ):
        raise HTTPException(status_code=400, detail=decision['detail'][:200])
    if (
        set(decision) == {'outcome', 'status', 'detail'}
        and decision.get('outcome') == 'http_denied'
        and has_status(decision.get('status'), 403)
        and isinstance(decision.get('detail'), str)
        and bool(decision['detail'].strip())
    ):
        raise HTTPException(status_code=403, detail=decision['detail'][:200])
    if (
        set(decision) == {'outcome', 'status', 'detail'}
        and decision.get('outcome') == 'http_failed'
        and has_status(decision.get('status'), {500, 502})
        and isinstance(decision.get('detail'), str)
        and bool(decision['detail'].strip())
    ):
        detail_limit = 300 if (
            decision['status'] == 500
            and routed.get('_alyx_internal_http_failure_detail_policy') == 'failed_500_detail_300'
        ) else 200
        raise HTTPException(status_code=int(decision['status']), detail=decision['detail'][:detail_limit])
    raise HTTPException(status_code=502, detail='plugin_capability_invalid_response')


@app.post('/internal/{capability}')
async def internal_plugin_capability(capability: str, request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        routed = plugin_runtime().dispatch_configured_http_capability_legacy(capability, body)
    except TypeError as exc:
        if str(exc) == 'internal_http_capability_body_must_be_mapping':
            raise HTTPException(status_code=400, detail='invalid_json')
        unified_audit('internal_plugin_capability_dispatch_failed', capability=str(capability or '')[:80], error_type=exc.__class__.__name__)
        raise HTTPException(status_code=502, detail='plugin_capability_unavailable')
    except Exception as exc:
        unified_audit(
            'internal_plugin_capability_dispatch_failed',
            capability=str(capability or '')[:80],
            error_type=exc.__class__.__name__,
        )
        raise HTTPException(status_code=502, detail='plugin_capability_unavailable')
    try:
        return _internal_plugin_http_response(routed)
    except HTTPException as exc:
        if exc.status_code >= 500:
            unified_audit('internal_plugin_capability_failed', capability=str(capability or '')[:80], detail=str(exc.detail)[:120])
        raise


@app.on_event('startup')
async def _startup_plugin_lifecycle_coordinator() -> None:
    await plugin_runtime().dispatch_configured_lifecycle('startup', 'startup.plugins')


@app.on_event('shutdown')
async def _shutdown_plugin_lifecycle_coordinator() -> None:
    drained = await asyncio.to_thread(_ASYNC_TURNS.drain, 60.0)
    if not drained:
        audit('adapter_turn_shutdown_drain_timed_out', {})
    await plugin_runtime().dispatch_configured_lifecycle('shutdown', 'shutdown.plugins')
    audit('plugin_lifecycle_shutdown_complete', {})
AIR_LOG_PATH = get_service_log_root() / 'alyx.log'


def staging_outbound_dry_run() -> bool:
    return bool((CFG.get('staging', {}) or {}).get('outbound_dry_run', False) or (CFG.get('outbound', {}) or {}).get('dry_run', False))


def split_model_reply_on_newlines() -> bool:
    config = load_runtime_config()
    outbound = config.get('outbound') if isinstance(config.get('outbound'), dict) else {}
    return bool(outbound.get('split_model_reply_on_newlines', False))


def reply_segment_pacing() -> tuple[float, float, float]:
    """Fixed thinking time, per-character typing time, and the per-segment cap."""
    config = load_runtime_config()
    outbound = config.get('outbound') if isinstance(config.get('outbound'), dict) else {}

    def seconds(key: str, default: float) -> float:
        try:
            return max(0.0, float(outbound.get(key, default)))
        except (TypeError, ValueError):
            return default

    return (
        seconds('reply_segment_gap_seconds', 2.0),
        seconds('reply_segment_gap_per_char_seconds', 0.4),
        seconds('max_reply_segment_gap_seconds', 15.0),
    )


def reply_segment_gap(segment: str) -> float:
    """Configured think-then-type pause for one follow-up segment."""
    fixed, per_char, cap = reply_segment_pacing()
    return runtime_segment_gap(segment, fixed_seconds=fixed, per_char_seconds=per_char, max_seconds=cap)


def _mentioned_empty_message_prompt(message_segments: list[dict] | None, media: dict | None) -> str:
    segments = message_segments if isinstance(message_segments, list) else []
    media_obj = media if isinstance(media, dict) else {}
    has_image = bool(media_obj.get('images')) or any(isinstance(seg, dict) and seg.get('type') == 'image' for seg in segments)
    if has_image:
        return '请看这张图片'
    has_file = bool(media_obj.get('files')) or any(isinstance(seg, dict) and seg.get('type') == 'file' for seg in segments)
    if has_file:
        return '请看这个文件'
    has_audio = bool(media_obj.get('audio')) or any(isinstance(seg, dict) and seg.get('type') in {'record', 'voice', 'audio'} for seg in segments)
    if has_audio:
        return '请听这段语音'
    return ''


def _onebot_inbound_hook_response(
    hook: str,
    event: dict[str, Any],
    transport: str,
    *,
    dry_run: bool = False,
    effective_self_id: str = '',
) -> JSONResponse:
    """Project one manifest-declared trusted adapter hook without plugin coupling."""
    runtime = plugin_runtime()
    normalized_self_id = str(effective_self_id or '').strip()
    if dry_run or normalized_self_id:
        routed = runtime.dispatch_configured_onebot_inbound_hook_legacy(
            hook,
            event,
            transport,
            **({'dry_run': True} if dry_run else {}),
            **({'effective_self_id': normalized_self_id} if normalized_self_id else {}),
        )
    else:
        routed = runtime.dispatch_configured_onebot_inbound_hook_legacy(hook, event, transport)
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if (
        isinstance(decision, dict)
        and set(decision) == {'outcome', 'status', 'body'}
        and decision.get('outcome') == 'onebot_inbound_hook_response'
        and isinstance(decision.get('status'), int)
        and not isinstance(decision.get('status'), bool)
        and isinstance(decision.get('body'), dict)
    ):
        return JSONResponse(dict(decision['body']), status_code=decision['status'])
    return JSONResponse({'accepted': True, 'handled': False, 'reason': 'onebot_inbound_hook_unavailable'}, status_code=503)


def audit(event_type: str, payload: dict[str, Any]) -> None:
    unified_audit(event_type, **payload)


def admin_token() -> str:
    admin = CFG.get('admin', {}) or {}
    env_name = str(admin.get('auth_token_env', 'ALYX_ADMIN_TOKEN'))
    return str(os.environ.get(env_name, '') or '')


def admin_enabled() -> bool:
    return bool((CFG.get('admin', {}) or {}).get('enabled', True))


def _normalize_ip(value: str) -> str:
    raw = str(value or '').strip()
    if not raw:
        return ''
    try:
        ip = ipaddress.ip_address(raw)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ip)
    except Exception:
        return raw.lower()


def _detect_admin_local_hosts() -> set[str]:
    hosts = {'127.0.0.1', '::1', 'localhost'}
    for name in ['host.docker.internal']:
        try:
            hosts.add(_normalize_ip(socket.gethostbyname(name)))
        except Exception:
            pass
    try:
        proc = subprocess.run(['ip', 'route', 'show', 'default'], capture_output=True, text=True, timeout=2)
        for line in (proc.stdout or '').splitlines():
            parts = line.split()
            if 'via' in parts:
                idx = parts.index('via')
                if idx + 1 < len(parts):
                    hosts.add(_normalize_ip(parts[idx + 1]))
    except Exception:
        pass
    return {x for x in hosts if x}


def _admin_host_allowed(client_host: str, allowed_hosts: list[str] | None = None) -> bool:
    normalized = _normalize_ip(client_host)
    candidates = _detect_admin_local_hosts()
    for entry in list(allowed_hosts or []):
        value = str(entry or '').strip()
        if value:
            candidates.add(value)
    for entry in candidates:
        value = str(entry or '').strip()
        if not value:
            continue
        if '*' in value or '?' in value:
            if fnmatch.fnmatch(normalized.lower(), value.lower()):
                return True
            continue
        if '/' in value:
            try:
                if ipaddress.ip_address(normalized) in ipaddress.ip_network(value, strict=False):
                    return True
            except Exception:
                continue
            continue
        if normalized == _normalize_ip(value):
            return True
    return False


def ensure_admin_request(request: Request) -> None:
    client_host = getattr(request.client, 'host', '') or ''
    admin = CFG.get('admin', {}) or {}
    local_only = bool(admin.get('local_only', admin.get('bind_local_only', True)))
    allowed_hosts = list(admin.get('allowed_hosts', []) or [])
    bearer = request.headers.get('Authorization', '')
    header_token = request.headers.get('X-AlyxInteractionRuntime-Admin-Token', '') or request.headers.get('X-Admin-Token', '')
    query_token = request.query_params.get('token', '')

    audit('admin_request_received', {
        'path': str(request.url.path or ''),
        'method': request.method,
        'client_host': client_host,
        'local_only': local_only,
        'header_token_present': bool(header_token),
        'bearer_present': bool(bearer),
        'query_token_present': bool(query_token),
    })

    if not admin_enabled():
        audit('admin_request_rejected', {'path': str(request.url.path or ''), 'reason': 'admin_disabled', 'client_host': client_host})
        raise HTTPException(status_code=404, detail='admin_disabled')
    if local_only and not _admin_host_allowed(client_host, allowed_hosts):
        audit('admin_request_rejected', {'path': str(request.url.path or ''), 'reason': 'admin_local_only', 'client_host': client_host})
        raise HTTPException(status_code=403, detail='admin_local_only')
    token = admin_token()
    if not token:
        audit('admin_request_rejected', {'path': str(request.url.path or ''), 'reason': 'admin_token_missing_server', 'client_host': client_host})
        raise HTTPException(status_code=503, detail='admin token not configured')
    provided = header_token or (bearer[7:] if bearer.startswith('Bearer ') else '') or query_token
    if provided != token:
        audit('admin_request_rejected', {
            'path': str(request.url.path or ''),
            'reason': 'bad_admin_token',
            'client_host': client_host,
            'header_token_present': bool(header_token),
            'bearer_present': bool(bearer),
            'query_token_present': bool(query_token),
        })
        raise HTTPException(status_code=401, detail='bad_admin_token')

    audit('admin_request_authorized', {'path': str(request.url.path or ''), 'client_host': client_host})


def _resolve_target_id(body: dict[str, Any], scene: str) -> str:
    conv = body.get('conversation_ref', {}) if isinstance(body.get('conversation_ref'), dict) else {}
    conv_id = str(conv.get('id', '') or '').strip()
    target = body.get('target')
    target_id = ''
    if isinstance(target, dict):
        target_id = str(target.get('id', '') or target.get('target') or '').strip()
    else:
        target_id = str(target or '').strip()
    if scene == 'group':
        return conv_id or target_id or str(((body.get('media') or {}) if isinstance(body.get('media'), dict) else {}).get('target', '') or '').strip()
    return conv_id or target_id

def _local_group_reply_context(
    local: dict[str, Any],
    *,
    envelope: dict[str, Any],
    user_id: str,
    handler_name: str,
    ingress_started_at: float = 0.0,
    display_name: str = '',
    sender_card: str = '',
    nickname: str = '',
) -> dict[str, Any]:
    context = {
        'inbound_message_id': str(envelope.get('message_id', '') or ''),
        'sender_user_id': str(user_id or ''),
        'display_name': str(display_name or ''),
        'sender_card': str(sender_card or ''),
        'nickname': str(nickname or ''),
        'non_at_handler': str(handler_name or ''),
        'media_first': local.get('media_first') is True,
        '_ingress_started_at': float(ingress_started_at or 0.0),
        '_handler_elapsed_ms': int(local.get('_handler_elapsed_ms') or 0) if isinstance(local, dict) else 0,
    }
    context.update(QQ_ADAPTER_RUNTIME.inbound_delivery_projection(envelope))
    context.pop('raw_message_id', None)
    context.pop('quote_message_id', None)
    return context


def _observed_quote_reply_context(
    envelope: dict[str, Any],
    *,
    user_id: str,
    display_name: str = '',
    sender_card: str = '',
    nickname: str = '',
    ingress_started_at: float = 0.0,
    source: str = '',
) -> dict[str, Any]:
    inbound_message_id = str(envelope.get('message_id', '') or '')
    context = {
        'inbound_message_id': inbound_message_id,
        'sender_user_id': str(user_id or ''),
        'display_name': str(display_name or ''),
        'sender_card': str(sender_card or ''),
        'nickname': str(nickname or ''),
        'source': str(source or ''),
        '_ingress_started_at': float(ingress_started_at or 0.0),
    }
    context.update(QQ_ADAPTER_RUNTIME.observed_reply_delivery_projection(envelope))
    return context


def _air_turn_dependencies() -> AirTurnDependencies:
    return AirTurnDependencies(
        handle_message=handle_message, normalize_reply=normalize_outbound_reply,
        runtime_from_events=runtime_from_events, direct_reply_marked=events_mark_direct_reply,
        direct_reply_user_id=direct_reply_user_id, skill_reply_delivery=skill_reply_delivery_payload,
        emit_plugin_event=emit_plugin_event,
        outbound_result_confirms_delivery=outbound_result_confirms_delivery,
        send_group_reply=send_group_reply,
        send_private_reply=send_private_reply, dry_run=staging_outbound_dry_run,
        perform_adapter_action=perform_adapter_action_once,
        audit=audit, adapter_runtime=QQ_ADAPTER_RUNTIME,
        segment_gap=reply_segment_gap,
    )


def _run_adapter_turn_guarded(request: AdapterTurnRequest) -> None:
    AirTurnRuntime(_air_turn_dependencies()).guarded(request)


def deliver_completed_air_task(task: dict[str, Any]) -> dict[str, Any]:
    """Finalize and deliver one MCP result through AIR's canonical outbound path."""
    task_id = str(task.get('task_id') or '').strip()
    account_id = str(task.get('account_id') or '').strip()
    owner = str(task.get('delivery_owner') or 'air-outbound').strip()
    context = task.get('delivery_context') if isinstance(task.get('delivery_context'), dict) else {}
    request_data = context.get('request') if isinstance(context.get('request'), dict) else {}
    router_data = context.get('router') if isinstance(context.get('router'), dict) else {}
    payload = task.get('payload') if isinstance(task.get('payload'), dict) else {}
    result = task.get('reply') if isinstance(task.get('reply'), dict) else {}
    tool_kind = str(payload.get('tool_kind') or '')
    if result.get('media_already_queued') is True:
        return {'terminal': True, 'delivered': False, 'reason': 'media_already_queued', 'receipt': {}}
    if not task_id or not account_id or not request_data or not router_data:
        raise ValueError('AIR delivery continuation is incomplete')
    media_items = [
        item for item in (result.get('media') if isinstance(result.get('media'), list) else [])
        if item and (isinstance(item, str) or isinstance(item, dict))
    ]
    prepared = task.get('prepared_delivery') if isinstance(task.get('prepared_delivery'), dict) else None
    model_correlation = {
        'task_id': task_id,
        'account_id': account_id,
        'backend_session_id': str(task.get('backend_session_id') or ''),
        'source_run_id': str(payload.get('run_id') or ''),
    }
    if tool_kind == 'moderation':
        if prepared is not None:
            # An interrupted external action has an ambiguous outcome. Do not
            # repeat a potentially destructive action after process recovery.
            return {'terminal': True, 'delivered': False, 'reason': 'moderation_outcome_unknown', 'receipt': {}}
        get_air_task_runtime().prepare_delivery(task_id, account_id, owner,
            {'reply': 'NO_REPLY', 'audit_events': [], 'moderation_started': True})
        _, action_events = finalize_model_result(
            payload=payload, result=result, scene=str(router_data.get('scene') or ''),
            user_id=str(router_data.get('user_id') or ''), group_id=str(router_data.get('group_id') or ''),
            content=str(router_data.get('content') or ''), message_id=str(router_data.get('message_id') or ''),
            current_text=str(router_data.get('current_text') or ''),
            delivery_state=dict(router_data.get('delivery_state') or {}), audit_events=[],
            model_final_origin='air_mcp', model_final_correlation=model_correlation,
        )
        action_results = []
        for event in action_events:
            audit(str(event.get('event_type') or ''), dict(event.get('payload') or {}))
            if event.get('event_type') == 'qqma_moderation_actions_processed':
                action_results.extend((event.get('payload') or {}).get('results') or [])
        applied = bool(action_results) and all(
            item.get('ok') is True and not item.get('skipped') for item in action_results
        )
        return {
            'terminal': True, 'delivered': applied,
            'reason': 'moderation_applied' if applied else 'moderation_not_applied',
            'receipt': {'actions': action_results},
        }
    if prepared is None:
        if tool_kind == 'message':
            reply = result.get('text', '')
            audit_events = []
            uid = str(result.get('uid') or '')
            message_id = str(result.get('message_id') or '')
            group_id = str(router_data.get('group_id') or '')
            if (uid or message_id) and str(router_data.get('scene') or '') == 'group':
                audit_events.append({'event_type': 'air_reply_target_requested', 'payload': {
                    'group_id': group_id, 'user_id': uid, 'message_id': message_id,
                    'mention_user': bool(uid),
                }})
        elif not str(result.get('text') or '').strip() and media_items:
            # An image-only reply must not acquire the empty-text fallback copy.
            reply = append_media_directives('', media_items)
            audit_events = []
            audit('air_media_only_reply', {'task_id': task_id, 'media_count': len(media_items)})
        else:
            reply, audit_events = finalize_model_result(
                payload=payload, result=result,
                scene=str(router_data.get('scene') or ''),
                user_id=str(router_data.get('user_id') or ''),
                group_id=str(router_data.get('group_id') or ''),
                content=str(router_data.get('content') or ''),
                message_id=str(router_data.get('message_id') or ''),
                current_text=str(router_data.get('current_text') or ''),
                delivery_state=(
                    dict(router_data.get('delivery_state'))
                    if isinstance(router_data.get('delivery_state'), dict) else None
                ),
                audit_events=[],
                model_final_origin='air_mcp',
                model_final_correlation=model_correlation,
            )
            reply = append_media_directives(reply, media_items)
        prepared = get_air_task_runtime().prepare_delivery(
            task_id, account_id, owner,
            {'reply': reply, 'audit_events': audit_events},
        )
    elif media_items:
        prepared = {
            **prepared,
            'reply': append_media_directives(str(prepared.get('reply') or ''), media_items),
        }
    request = AdapterTurnRequest(**request_data)
    return AirTurnRuntime(_air_turn_dependencies()).deliver(
        request,
        str(prepared.get('reply') or ''),
        list(prepared.get('audit_events') or []),
        reply_segments=(
            list(result.get('segments') or [])
            if isinstance(result.get('segments'), list) else None
        ),
        split_reply_on_newlines=split_model_reply_on_newlines(),
        delivery_source=f'air_task:{task_id}',
        dedupe_ttl_seconds=7 * 24 * 60 * 60,
        model_output_task_type=str(router_data.get('task_type') or ''),
        model_output_correlation=model_correlation,
        literal_tool_message=tool_kind == 'message',
        literal_tool_message_id=str(result.get('message_id') or '') if tool_kind == 'message' else '',
    )


def safe_log_excerpt(path: Path, limit: int = 100) -> list[str]:
    lines = read_log_tail_lines(path, max_lines=max(1, int(limit)), max_bytes=2 * 1024 * 1024)
    redacted = []
    for line in lines:
        s = line.replace('/home/leon/OpenClawWorkspaces', '[workspace]')
        for key in ['token', 'auth-profile', 'private_key', 'Authorization']:
            if key.lower() in s.lower():
                s = '[redacted]'
                break
        redacted.append(s[:1000])
    return redacted


@app.get('/health')
async def health():
    plugin_health = plugin_runtime().collect_configured_health_projections()
    return {
        'status': 'ok',
        'service': 'alyx-unified',
        **plugin_health,
    }


@app.get('/static/{asset_root}/{file_path:path}')
async def static_plugin_asset(asset_root: str, file_path: str):
    try:
        candidate = plugin_runtime().resolve_configured_public_asset(asset_root, file_path)
    except Exception:
        raise HTTPException(status_code=404, detail='not_found')
    if candidate is None:
        raise HTTPException(status_code=404, detail='not_found')
    return FileResponse(candidate)


def _project_adapter_poke_message(
    body: dict[str, Any],
    *,
    effective_self_id: str,
    actor_user_id: str,
) -> dict[str, Any]:
    """Project a validated self poke into the existing active-message lane."""
    sender = body.get('sender') if isinstance(body.get('sender'), dict) else {}
    # A notice may identify the bot as sender; never attribute that profile to
    # the user who actually poked it.
    if str(sender.get('user_id') or '') != actor_user_id:
        sender = {}
    text = '[戳一戳] 戳了戳你。'
    return {
        **body,
        'post_type': 'message',
        'message_type': 'group' if body.get('group_id') else 'private',
        'self_id': effective_self_id,
        'user_id': actor_user_id,
        'sender': sender,
        'raw_message': text,
        'message': [
            {'type': 'poke', 'data': {'qq': effective_self_id}},
            {'type': 'text', 'data': {'text': text}},
        ],
    }


def _message_user_reception_gate(user_id: str | int | None) -> tuple[bool, str]:
    uid = str(user_id or '').strip()
    if not uid:
        return True, ''
    cfg = load_runtime_config()
    acl = cfg.get('acl') if isinstance(cfg.get('acl'), dict) else {}
    blocked_users: set[str] = set()
    for key in ('blocked_users', 'blocked_user_ids', 'global_blocked_users'):
        blocked_users.update(str(item).strip() for item in (acl.get(key) or []) if str(item).strip())
    if uid in blocked_users:
        return False, 'user_blacklisted'
    return True, ''


@app.post('/api/v1/messages/send')
async def send_message(request: Request):
    body = await request.json()
    scene = 'group' if str(body.get('channel', '')).endswith('group_default') else 'private'
    target_id = _resolve_target_id(body, scene)
    if not target_id:
        raise HTTPException(status_code=400, detail='missing_target_id')
    text = ''
    content = body.get('content')
    if isinstance(content, dict):
        text = str(content.get('text', '') or '')
    elif isinstance(content, str):
        text = content
    effective_dry_run = bool(body.get('dry_run', False)) or staging_outbound_dry_run()
    if effective_dry_run:
        return {'accepted': True, 'dry_run': True, 'target_id': target_id, 'scene': scene, 'text_preview': str(text or '')[:120]}
    if scene == 'group':
        result = send_group_text(target_id, text, source='manual_send', context={'api': '/api/v1/messages/send'})
    else:
        result = send_private_text(target_id, text, source='manual_send', context={'api': '/api/v1/messages/send'})
    if not bool(result.get('success', False)):
        raise HTTPException(status_code=502, detail=result)
    return {'accepted': True, 'adapter_response': result}


def _internal_json_request(body: dict[str, Any], *, path: str, headers: dict[str, str]) -> Request:
    encoded = json.dumps(body, ensure_ascii=False).encode('utf-8')
    delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if delivered:
            return {'type': 'http.request', 'body': b'', 'more_body': False}
        delivered = True
        return {'type': 'http.request', 'body': encoded, 'more_body': False}

    scope = {
        'type': 'http',
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'method': 'POST',
        'scheme': 'http',
        'path': path,
        'raw_path': path.encode('utf-8'),
        'query_string': b'',
        'headers': [(str(key).lower().encode('latin-1'), str(value).encode('latin-1')) for key, value in headers.items()],
        'client': ('127.0.0.1', 0),
        'server': ('127.0.0.1', 18910),
    }
    return Request(scope, receive)


async def _submit_adapter_inbound(body: dict[str, Any], transport: str) -> Any:
    synthetic_request = _internal_json_request(
        body,
        path='/api/v1/webhooks/snowluma',
        headers={
            QQ_ADAPTER_RUNTIME.auth.header_name: QQ_ADAPTER_RUNTIME.auth.token,
            'x-alyx-transport': str(transport or ''),
        },
    )
    return await _adapter_webhook(synthetic_request)


@app.post('/api/v1/webhooks/qqbot')
async def qqbot_webhook(request: Request):
    result = await QQ_ADAPTER_RUNTIME.handle_qqbot_inbound(
        headers=request.headers,
        read_json=request.json,
        submit_to_air=_submit_adapter_inbound,
        audit=audit,
    )
    return JSONResponse(result.body, status_code=result.status_code)


async def _adapter_webhook(request: Request):
    ingress_started_at = time.time()
    body = await request.json()
    return await asyncio.to_thread(_adapter_webhook_sync, request, body, ingress_started_at)


def _adapter_webhook_sync(request: Request, body: dict, ingress_started_at: float, *, pending_id: str = ''):
    header_token = request.headers.get(QQ_ADAPTER_RUNTIME.auth.header_name, '')
    query_token = request.query_params.get('token', '')
    if not QQ_ADAPTER_RUNTIME.inbound_request_authorized(header_token, query_token):
        raise HTTPException(status_code=401, detail='bad_adapter_token')
    route = QQ_ADAPTER_RUNTIME.classify_inbound_event(
        body,
        fallback_self_id=str((BRIDGE_CFG.get('trigger') or {}).get('self_id') or ''),
    )
    if route.kind == 'poke_self':
        body = _project_adapter_poke_message(
            body, effective_self_id=route.effective_self_id, actor_user_id=route.actor_user_id,
        )
        route = QQ_ADAPTER_RUNTIME.classify_inbound_event(body)
    admission = QQ_ADAPTER_RUNTIME.admit_inbound(
        body,
        requested_transport=request.headers.get('x-alyx-transport'),
    )
    if admission.outcome == 'rejected':
        audit('inbound_transport_rejected', {
            'transport': admission.transport,
            'post_type': str(body.get('post_type') or ''),
            'message_id': str(body.get('message_id') or ''),
        })
        raise HTTPException(status_code=400, detail='invalid_transport')
    recoverable_message = (
        admission.transport in {'snowluma', 'snowluma_history'}
        and body.get('post_type') == 'message' and body.get('message_type') in {'group', 'private'}
    )
    if not pending_id and recoverable_message and (
        admission.outcome == 'deferred'
        or (admission.outcome == 'accepted' and pending_inbound_store().has_pending(str(body.get('self_id') or '')))
    ):
        saved = pending_inbound_store().enqueue(body, int(admission.account_generation or 0), ingress_started_at)
        audit('inbound_account_buffered', message_id=str(body.get('message_id') or ''),
              group_id=str(body.get('group_id') or ''), event_key=saved['event_key'], state=saved['state'])
        return JSONResponse({'accepted': True, 'queued': saved['state'] == 'pending', 'buffered': True,
                             'reason': admission.reason or 'inbound_backlog', **saved})
    if admission.outcome == 'deferred':
        return JSONResponse({'accepted': True, 'buffered': True, 'reason': admission.reason})
    if admission.outcome == 'ignored' and admission.reason != 'snowluma_stale_replay':
        audit('inbound_snowluma_account_ignored', {
            'transport': admission.transport,
            'onebot_runtime': admission.effective_runtime,
            'reason': admission.reason,
            'observed_self_id': str(admission.diagnostics.get('observed_self_id') or ''),
            'active_self_id': str(admission.diagnostics.get('active_self_id') or ''),
            'generation': int(admission.account_generation or 0),
            'message_id': str(body.get('message_id') or ''),
        })
        return JSONResponse({
            'accepted': True,
            'ignored': True,
            'reason': admission.reason,
            'transport': admission.transport,
        })
    if admission.outcome == 'ignored':
        audit('inbound_snowluma_stale_replay_ignored', {
            'transport': admission.transport,
            'onebot_runtime': admission.effective_runtime,
            'age_seconds': int(admission.diagnostics.get('age_seconds') or 0),
            'max_age_seconds': int(admission.diagnostics.get('max_age_seconds') or 0),
            'post_type': str(body.get('post_type') or ''),
            'message_type': str(body.get('message_type', '') or ''),
            'group_id': str(body.get('group_id', '') or ''),
            'user_id': str(body.get('user_id', '') or ''),
            'message_id': str(body.get('message_id', '') or ''),
            'event_time': str(body.get('time') or ''),
        })
        return JSONResponse({'accepted': True, 'ignored': True, 'reason': admission.reason})
    body = dict(admission.event or {})
    ingress_transport = admission.transport
    configured_onebot_runtime = admission.effective_runtime
    if route.kind == 'hook':
        return _onebot_inbound_hook_response(route.hook, body, ingress_transport)
    if route.kind == 'ignored':
        audit(route.audit_event, {
            'transport': ingress_transport,
            'onebot_runtime': configured_onebot_runtime,
            'reason': route.reason,
            **dict(route.audit_fields),
        })
        return JSONResponse({'accepted': True, 'ignored': True, 'reason': route.reason})

    if route.is_message and str(body.get('message_type', '') or '') == 'group':
        allowed, deny_reason = group_message_access_decision(body.get('group_id'))
        if not allowed:
            audit('inbound_group_message_reception_denied', {
                'reason': deny_reason,
                'group_id': str(body.get('group_id', '') or ''),
                'user_id': str(body.get('user_id', '') or ''),
                'message_id': str(body.get('message_id', '') or ''),
            })
            return JSONResponse({'accepted': True, 'ignored': True, 'reason': deny_reason})

    if route.is_message and str(body.get('message_type', '') or '') == 'private':
        allowed, deny_reason = private_message_access_decision()
        if not allowed:
            audit('inbound_private_message_reception_denied', {
                'reason': deny_reason,
                'user_id': str(body.get('user_id', '') or ''),
                'message_id': str(body.get('message_id', '') or ''),
            })
            return JSONResponse({'accepted': True, 'ignored': True, 'reason': deny_reason})

    if route.is_message:
        allowed, deny_reason = _message_user_reception_gate(body.get('user_id'))
        if not allowed:
            audit('inbound_message_user_reception_denied', {
                'reason': deny_reason,
                'message_type': str(body.get('message_type', '') or ''),
                'group_id': str(body.get('group_id', '') or ''),
                'user_id': str(body.get('user_id', '') or ''),
                'message_id': str(body.get('message_id', '') or ''),
            })
            return JSONResponse({'accepted': True, 'ignored': True, 'reason': deny_reason})

    inbound_reservation_id = ''
    scene_for_dedupe = ''
    if route.is_message:
        scene_for_dedupe = 'group' if str(body.get('message_type') or '') == 'group' else 'private'
        dedupe_content = str(body.get('raw_message') or QQ_ADAPTER_RUNTIME.message_to_text(body.get('message')) or '')
        inbound_reservation_id = f'pending-{pending_id}' if pending_id else uuid.uuid4().hex
        if should_suppress_duplicate_inbound(
            scene=scene_for_dedupe,
            user_id=str(body.get('user_id') or ''),
            group_id=str(body.get('group_id') or ''),
            message_id=str(body.get('message_id') or ''),
            content=dedupe_content,
            reservation_id=inbound_reservation_id,
            **({'recover_reservation': True} if pending_id else {}),
        ):
            audit('inbound_message_duplicate_ignored', {
                'transport': ingress_transport,
                'scene': scene_for_dedupe,
                'group_id': str(body.get('group_id') or ''),
                'user_id': str(body.get('user_id') or ''),
                'message_id': str(body.get('message_id') or ''),
            })
            return JSONResponse({'accepted': True, 'ignored': True, 'reason': 'inbound_duplicate'})

        route_key = QQ_ADAPTER_RUNTIME.route_key_for_message_type(body.get('message_type'))
        envelope = QQ_ADAPTER_RUNTIME.normalize_admitted_event(body, route_key, admission)
        archive_result = archive_admitted_message(envelope)
        audit('inbound_conversation_archived', {
            'transport': ingress_transport,
            'scene': scene_for_dedupe,
            'group_id': str(body.get('group_id') or ''),
            'user_id': str(body.get('user_id') or ''),
            'message_id': str(body.get('message_id') or ''),
            **archive_result,
        })

        if is_disabled_qqma_session_control_input(dedupe_content):
            audit('qqma_session_control_suppressed', {
                'scene': scene_for_dedupe,
                'group_id': str(body.get('group_id') or ''),
                'user_id': str(body.get('user_id') or ''),
                'message_id': str(body.get('message_id') or ''),
            })
            return JSONResponse({'accepted': True, 'handled': True, 'reason': 'qqma_session_control_suppressed'})

        ingress_gate = plugin_runtime().dispatch_configured_admitted_message_ingress_gates(body)
        if (
            isinstance(ingress_gate, dict)
            and set(ingress_gate) == {'response_key', 'result'}
            and isinstance(ingress_gate.get('response_key'), str)
            and isinstance(ingress_gate.get('result'), dict)
        ):
            return JSONResponse({'accepted': True, 'handled': True, ingress_gate['response_key']: ingress_gate['result']})

    if not route.is_message:
        route_key = QQ_ADAPTER_RUNTIME.route_key_for_message_type(body.get('message_type'))
        envelope = QQ_ADAPTER_RUNTIME.normalize_admitted_event(body, route_key, admission)
    audit('inbound_snowluma_raw', {
        'transport': ingress_transport,
        'onebot_runtime': configured_onebot_runtime,
        'post_type': str(body.get('post_type', '') or ''),
        'message_type': str(body.get('message_type', '') or ''),
        'group_id': str(body.get('group_id', '') or ''),
        'user_id': str(body.get('user_id', '') or ''),
        'message_id': str(body.get('message_id', '') or ''),
        'event_time': str(body.get('time', '') or ''),
        'message_format': str(body.get('message_format', '') or ''),
        'raw_message': body.get('raw_message', ''),
        'message': body.get('message', []),
    })
    audit('inbound_snowluma_envelope', envelope)
    if route.self_sent_after_normalization:
        audit('inbound_snowluma_self_message_ignored', {
            'transport': ingress_transport,
            'onebot_runtime': configured_onebot_runtime,
            **dict(route.audit_fields),
            'message_sent_type': str(body.get('message_sent_type', '') or ''),
        })
        return JSONResponse({'accepted': True, 'ignored': True, 'reason': 'self_sent'})
    scene = envelope.get('channel', {}).get('scene', 'private')
    raw_text = envelope.get('content', {}).get('text', '')
    message_segments = envelope.get('message_segments', [])
    media = envelope.get('media') if isinstance(envelope.get('media'), dict) else {}
    self_id = str(envelope.get('account_ref', {}).get('self_id') or '')
    user_id = envelope.get('user_ref', {}).get('id') or ''
    group_id = envelope.get('conversation_ref', {}).get('id') if scene == 'group' else ''
    clean_content = str(raw_text or '').strip()
    session_control = handle_qqma_session_control(
        scene=scene,
        user_id=str(user_id or ''),
        group_id=str(group_id or ''),
        content=str(clean_content or '').strip(),
        message_id=str(QQ_ADAPTER_RUNTIME.inbound_delivery_projection(envelope).get('quote_message_id') or envelope.get('message_id', '') or ''),
        transport=ingress_transport,
    )
    if session_control == {'outcome': 'suppressed', 'reason': 'disabled_command'}:
        audit('qqma_session_control_suppressed', {
            'scene': scene,
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(QQ_ADAPTER_RUNTIME.inbound_delivery_projection(envelope).get('quote_message_id') or envelope.get('message_id', '') or ''),
        })
        return JSONResponse({'accepted': True, 'handled': True, 'reason': 'qqma_session_control_suppressed'})
    if isinstance(session_control, dict) and session_control.get('outcome') in {'handled', 'failed'}:
        session_reply = str(session_control.get('reply') or '会话控制暂不可用，请稍后重试喵。')
        slash_context = {
            'inbound_message_id': str(QQ_ADAPTER_RUNTIME.inbound_delivery_projection(envelope).get('quote_message_id') or ''),
            'sender_user_id': str(user_id or ''),
            **{key: value for key, value in QQ_ADAPTER_RUNTIME.inbound_delivery_projection(envelope).items() if key not in {'raw_message_id', 'quote_message_id'}},
        }
        projection = session_control.get('unread_projection')
        raw_input = body.get('raw_message')
        exact_command = projection.get('command') if isinstance(projection, dict) else None
        # The parser receives stripped text. Never infer exactness from that value:
        # the original raw input and every normalized segment must agree.
        plain_segments = isinstance(message_segments, list) and all(
            isinstance(seg, dict) and seg.get('type') == 'text'
            and isinstance(seg.get('data'), dict) and isinstance(seg['data'].get('text'), str)
            for seg in message_segments
        )
        segment_text = ''.join(seg['data']['text'] for seg in message_segments) if plain_segments else None
        safe_projection = (
            exact_command in {'/status', '/new'} and raw_text == exact_command
            and raw_input == exact_command and segment_text == exact_command
            and not any(media.values())
        )
        if safe_projection:
            slash_context.update({
                'native_control_projection': projection,
                'defer_native_control_recording': True,
                'native_control_account_id': str(envelope.get('account_ref', {}).get('account_id') or self_id or ''),
                'private_instruction_reply': True,
                'plugin_event_metadata': {'interaction_trigger': {'instruction_interaction': True}, 'memory': {'instruction_interaction': True}},
            })
        source = f'qqma_session_control_{scene}'
        if scene == 'group':
            receipt = send_group_text(str(group_id or ''), session_reply, source=source, context=slash_context, mention_sender=False)
        else:
            receipt = send_private_text(str(user_id or ''), session_reply, source=source, context=slash_context)
        if (safe_projection and isinstance(receipt, dict) and receipt.get('success') is True
                and receipt.get('delivery_status') == 'success' and receipt.get('delivery_status_unknown') is False
                and not receipt.get('skipped')):
            try:
                if scene == 'group':
                    from plugins.interaction_trigger.runtime import record_group_instruction_pair
                    inbound_id = slash_context['inbound_message_id']
                    if not inbound_id:
                        raise ValueError('native group message identity unavailable')
                    record_group_instruction_pair(
                        group_id=str(group_id or ''), user_id=str(user_id or ''), message_id=inbound_id,
                        user_text=exact_command, assistant_text=projection['reply'],
                        delivery_id=f'native-control:{inbound_id}',
                    )
                elif scene == 'private':
                    from alyx_interaction_runtime.app.state import append_private_instruction_pair
                    account_id = slash_context['native_control_account_id']
                    if not account_id:
                        raise ValueError('native control account unavailable')
                    append_private_instruction_pair(
                        account_id=account_id, user_id=str(user_id or ''), user_text=exact_command,
                        assistant_text=projection['reply'], inbound_message_id=slash_context['inbound_message_id'] or None,
                        outbound_message_id=receipt.get('message_id') or None,
                    )
            except Exception as exc:
                audit('qqma_session_control_projection_failed', {'error_type': exc.__class__.__name__})
        return JSONResponse({'accepted': True, 'handled': True, 'reason': 'qqma_session_control'})

    trigger_facts = {
        'scene': str(scene or ''), 'content': trigger_text_sample(raw_text), 'raw_text': '',
        'message_segments': trigger_message_segments(message_segments), 'bot_self_id': self_id,
        'reply_to_bot': False,
    }
    trigger = plugin_runtime().resolve_configured_router_capability('conversation-trigger', trigger_facts)
    if not isinstance(trigger, dict) or type(trigger.get('triggered')) is not bool:
        audit('conversation_trigger_unavailable', {'scene': str(scene or ''), 'message_id': str(envelope.get('message_id') or '')})
        return JSONResponse({'accepted': False, 'reason': 'conversation_trigger_unavailable'}, status_code=503)
    if trigger.get('needs_reply_lookup') is True:
        reply_hit, reply_info = QQ_ADAPTER_RUNTIME.reply_targets_self(message_segments, self_id)
        if reply_info:
            audit('reply_to_bot_mention_checked', {
                'message_id': str(envelope.get('message_id') or ''),
                'group_id': str((envelope.get('conversation_ref') or {}).get('id') or ''),
                'user_id': str((envelope.get('user_ref') or {}).get('id') or ''),
                'reply_to_bot': bool(reply_hit), 'ok': bool(reply_info.get('ok', False)),
            })
        trigger_facts['reply_to_bot'] = bool(reply_hit)
        trigger = plugin_runtime().resolve_configured_router_capability('conversation-trigger', trigger_facts)
        if not isinstance(trigger, dict) or type(trigger.get('triggered')) is not bool:
            return JSONResponse({'accepted': False, 'reason': 'conversation_trigger_unavailable'}, status_code=503)
    mentioned = trigger['triggered']
    qq_at_segment_hit = trigger.get('at_segment') is True
    textual_bot_mention_hit = trigger.get('textual') is True
    reply_to_bot_mention = trigger.get('reply_to_bot') is True
    mention_source = str(trigger.get('source') or 'none')
    matched_prefix = str(trigger.get('matched_prefix') or '')
    clean_content = render_text_preserving_context_mentions(raw_text, message_segments, self_id) if scene == 'group' and qq_at_segment_hit else str(raw_text or '').strip()
    if textual_bot_mention_hit:
        audit('textual_bot_mention_detected', {'raw_content': str(raw_text or '')[:500], 'clean_content': clean_content[:500], 'mention_source': mention_source, 'matched_prefix': matched_prefix[:80]})

    if mentioned and not str(clean_content or '').strip():
        clean_content = _mentioned_empty_message_prompt(message_segments, envelope.get('media') if isinstance(envelope.get('media'), dict) else {})
    audit('inbound_text_normalized', {
        'raw_message': str(body.get('raw_message', '') or '')[:500],
        'raw_content': str(raw_text or '')[:500],
        'content': str(((envelope.get('content') or {}) if isinstance(envelope.get('content'), dict) else {}).get('text', '') or '')[:500],
        'clean_content': str(clean_content or '')[:500],
        'message_text_preserved': str(clean_content or '')[:500],
        'group_id': str(envelope.get('conversation_ref', {}).get('id') or ''),
        'user_id': str(envelope.get('user_ref', {}).get('id') or ''),
        'message_id': str(envelope.get('message_id', '') or ''),
        'is_at_bot': bool(mentioned),
        'qq_at_segment_hit': bool(qq_at_segment_hit),
        'textual_bot_mention_hit': bool(textual_bot_mention_hit),
        'has_bot_mention': bool(mentioned),
        'reply_to_bot_mention': bool(reply_to_bot_mention),
        'mention_source': mention_source,
        'will_enter_main_route': bool(mentioned),
    })
    audit('current_text_extracted', {
        'raw_message': str(raw_text or '')[:300],
        'current_text': str(clean_content or '')[:300],
        'current_text_chars': len(str(clean_content or '')),
    })
    if scene != 'group' and mentioned and not str(clean_content or '').strip():
        audit('empty_mentioned_message_suppressed', {
            'scene': scene,
            'message_id': str(envelope.get('message_id', '') or ''),
            'user_id': str(envelope.get('user_ref', {}).get('id') or ''),
            'group_id': str(envelope.get('conversation_ref', {}).get('id') or ''),
            'mention_source': mention_source,
        })
        return JSONResponse({'accepted': True, 'ignored': True, 'reason': 'empty_mentioned_message'})
    user_id = envelope.get('user_ref', {}).get('id') or ''
    group_id = envelope.get('conversation_ref', {}).get('id') if scene == 'group' else ''
    display_name = ((envelope.get('user_ref') or {}).get('display_name') if isinstance(envelope.get('user_ref'), dict) else '') or user_id
    metadata = envelope.get('metadata', {}) if isinstance(envelope.get('metadata'), dict) else {}
    sender_card = str(metadata.get('sender_card', '') or '').strip()
    nickname = str(metadata.get('sender_nickname', '') or metadata.get('nickname', '') or '').strip()
    sender_title = str(metadata.get('sender_title', '') or metadata.get('title', '') or '').strip()
    sender_role = str(metadata.get('sender_role', '') or metadata.get('role', '') or '').strip()
    if scene == 'private':
        try:
            plugin_runtime().dispatch_configured_post_normalization_message_gate('moderation-recall', {'scene': 'private', 'user_id': str(user_id or ''), 'text': str(clean_content or raw_text or '')})
        except Exception as exc:
            audit('moderation_group_recall_policy_failed', {'scene': 'private', 'error_type': exc.__class__.__name__})
    if scene == 'group':
        try:
            recall_terminal = plugin_runtime().dispatch_configured_post_normalization_message_gate('moderation-recall', {'scene': 'group', 'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(QQ_ADAPTER_RUNTIME.inbound_delivery_projection(envelope).get('quote_message_id') or envelope.get('message_id', '') or body.get('message_id', '') or ''), 'media': media if isinstance(media, dict) else {}, 'message_segments': message_segments if isinstance(message_segments, list) else [], 'dry_run': staging_outbound_dry_run()})
        except Exception as exc:
            audit('moderation_group_recall_policy_failed', {'scene': 'group', 'error_type': exc.__class__.__name__})
            recall_terminal = None
        if recall_terminal is not None:
            status, response_body = recall_terminal
            return JSONResponse(response_body, status_code=status)
    if scene == 'group':
        tm_ctx = {
            'scene': scene,
            'group_id': str(envelope.get('conversation_ref', {}).get('id') or ''),
            'user_id': str(envelope.get('user_ref', {}).get('id') or ''),
            'display_name': str(display_name or ''),
            'sender_card': str(sender_card or ''),
            'nickname': str(nickname or ''),
            'sender_title': str(sender_title or ''),
            'sender_role': str(sender_role or ''),
            'message_id': str(envelope.get('message_id', '') or ''),
            'self_id': str(self_id or ''),
            'message_segments': message_segments,
            'media': envelope.get('media') if isinstance(envelope.get('media'), dict) else {},
            'raw_text': raw_text,
            'content': clean_content,
            'dry_run': staging_outbound_dry_run(),
            '_ingress_started_at': float(ingress_started_at or 0.0),
            'transport': ingress_transport,
            '_plugin_dispatch_named': _dispatch_named_plugin,
        }
        tm_ctx.update({key: value for key, value in QQ_ADAPTER_RUNTIME.inbound_delivery_projection(envelope).items() if key not in {'raw_message_id', 'quote_message_id'}})
    if not mentioned:
        if scene == 'group':
            media = envelope.get('media') if isinstance(envelope.get('media'), dict) else {}
            if str(user_id or '') != str(self_id or ''):
                try:
                    group_context_message_id = str(QQ_ADAPTER_RUNTIME.inbound_delivery_projection(envelope).get('quote_message_id') or '')
                    plugin_runtime().dispatch_configured_admitted_message_observers('observed-group-message', {
                        'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': group_context_message_id,
                        'ingress_event_id': inbound_reservation_id,
                        'raw_text': str(raw_text or ''), 'message_segments': list(message_segments or []), 'self_id': str(self_id or ''),
                        'sender_card': str(sender_card or ''), 'display_name': str(display_name or ''), 'nickname': str(nickname or ''),
                        'media': dict(media or {}),
                    })
                except Exception as exc:
                    audit('group_message_observation_failed', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(envelope.get('message_id', '') or ''), 'source': 'group_observed_chat', 'error': str(exc)[:300]})
                    if pending_id:
                        raise
            try:
                ingress_decision = plugin_runtime().resolve_configured_admitted_message_ingress_router(tm_ctx)
                if isinstance(ingress_decision, dict):
                    plugin_name = str(ingress_decision.get('plugin') or '').strip()
                    reply_text = str(ingress_decision.get('reply') or '').strip()
                    delivery = ingress_decision.get('delivery') if isinstance(ingress_decision.get('delivery'), dict) else {}
                    mode = str(delivery.get('mode') or '')
                    source = str(delivery.get('source') or '')
                    if reply_text:
                        audit('admitted_message_ingress_router_delivery_prepared', {
                            'plugin': plugin_name,
                            'mode': mode,
                            'group_id': tm_ctx['group_id'],
                            'user_id': tm_ctx['user_id'],
                            'message_id': tm_ctx['message_id'],
                            'source': source,
                            'elapsed_since_ingress_ms': int((time.time() - ingress_started_at) * 1000) if ingress_started_at > 0 else None,
                        })
                        if mode == 'group_text':
                            reply_context = _observed_quote_reply_context(envelope, user_id=str(user_id or ''), display_name=str(display_name or ''), sender_card=str(sender_card or ''), nickname=str(nickname or ''), ingress_started_at=ingress_started_at, source=source)
                            reply_context['plugin_event_metadata'] = {'interaction_trigger': {'instruction_interaction': True}}
                            send_group_text(str(group_id or ''), reply_text, source=source, context=reply_context, mention_sender=False)
                        else:
                            reply_context = _local_group_reply_context({'media_first': delivery.get('media_first') is True}, envelope=envelope, user_id=str(user_id or ''), handler_name=plugin_name, ingress_started_at=ingress_started_at, display_name=str(display_name or ''), sender_card=str(sender_card or ''), nickname=str(nickname or ''))
                            reply_context.update(QQ_ADAPTER_RUNTIME.observed_reply_delivery_projection(envelope))
                            reply_context['plugin_event_metadata'] = {'interaction_trigger': {'instruction_interaction': True}}
                            send_group_reply(str(group_id or ''), reply_text, source=source, context=reply_context, mention_sender=False, mention_user_ids=[])
                    for event in ingress_decision.get('audit_events') or []:
                        if isinstance(event, dict) and isinstance(event.get('event_type'), str) and isinstance(event.get('payload'), dict):
                            audit(event['event_type'], event['payload'])
                    audit('admitted_message_ingress_router_handled', {
                        'plugin': plugin_name,
                        'group_id': tm_ctx['group_id'],
                        'user_id': tm_ctx['user_id'],
                        'message_id': tm_ctx['message_id'],
                        'source': source,
                        'has_reply': bool(reply_text),
                    })
                    return JSONResponse({'accepted': True, 'handled': True, 'reason': 'admitted_message_ingress_router'})
            except Exception as exc:
                audit('admitted_message_ingress_router_failed', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'error': str(exc)[:300]})
        return JSONResponse({'accepted': True, 'ignored': True, 'reason': 'non_at_tick_owned'})
    body_debug_skip_rate_limit = bool(body.get('debug_skip_rate_limit', False))
    header_debug = str(request.headers.get('X-AlyxInteractionRuntime-Debug', '') or '').lower() == 'true'
    header_skip_rl = str(request.headers.get('X-AlyxInteractionRuntime-Debug-Skip-RateLimit', '') or '').lower() == 'true'
    source_value = str(body.get('source', '') or '')
    client_host = getattr(request.client, 'host', '') or ''
    local_request = client_host in {'127.0.0.1', '::1', 'localhost'}
    allow_debug_skip_rate_limit = staging_outbound_dry_run() and (source_value == 'test' or local_request) and (body_debug_skip_rate_limit or header_skip_rl or header_debug)
    if body_debug_skip_rate_limit or header_skip_rl or header_debug:
        audit('debug_skip_rate_limit_used' if allow_debug_skip_rate_limit else 'debug_skip_rate_limit_denied', {'source': source_value, 'user_id': user_id, 'group_id': group_id})

    turn_request = AdapterTurnRequest(
        envelope=envelope,
        body=body,
        allow_debug_skip_rate_limit=allow_debug_skip_rate_limit,
        raw_text=raw_text,
        clean_content=clean_content,
        message_segments=message_segments,
        scene=scene,
        user_id=str(user_id or ''),
        group_id=str(group_id or ''),
        display_name=str(display_name or ''),
        sender_card=str(sender_card or ''),
        nickname=str(nickname or ''),
        sender_title=str(sender_title or ''),
        sender_role=str(sender_role or ''),
        ingress_started_at=ingress_started_at,
        reply_to_bot_mention=bool(reply_to_bot_mention),
        ingress_event_id=inbound_reservation_id,
    )
    # Docker-side OneBot HTTP clients expect a fast webhook ACK.  Keep local
    # test/debug calls synchronous, but decouple real adapter ingress from the
    # slower route/model/outbound chain.
    if local_request and (ingress_transport != 'snowluma_history' or pending_id):
        if pending_id:
            AirTurnRuntime(_air_turn_dependencies()).execute(turn_request)
        else:
            _run_adapter_turn_guarded(turn_request)
        return JSONResponse({'accepted': True, 'processed': True, 'message_id': str(envelope.get('message_id', '') or '')})
    submit_error = ''
    try:
        submitted = _ASYNC_TURNS.submit(_run_adapter_turn_guarded, turn_request)
    except Exception as exc:
        submit_error = exc.__class__.__name__
        submitted = False
    if not submitted:
        release_error = ''
        try:
            released = release_unprocessed_inbound(
                scene=scene_for_dedupe, user_id=str(body.get('user_id') or ''),
                group_id=str(body.get('group_id') or ''), message_id=str(body.get('message_id') or ''),
                reservation_id=inbound_reservation_id,
            )
            if inbound_reservation_id and str(body.get('message_id') or '') and not released:
                release_error = 'reservation_not_found'
        except Exception as exc:
            release_error = exc.__class__.__name__
        try:
            if submit_error:
                audit('adapter_turn_submit_failed', {'error_type': submit_error})
            if release_error:
                audit('inbound_admission_release_failed', {'error_type': release_error})
        except Exception:
            pass
        raise HTTPException(status_code=503, detail='runtime_shutting_down')
    audit('mentioned_message_queued', {
        'transport': ingress_transport,
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': str(envelope.get('message_id', '') or ''),
    })
    return JSONResponse({'accepted': True, 'queued': True, 'message_id': str(envelope.get('message_id', '') or '')})


def replay_pending_inbound(entry: dict[str, Any]) -> bool:
    body = entry['body']
    request = _internal_json_request(body, path='/api/v1/webhooks/snowluma', headers={
        QQ_ADAPTER_RUNTIME.auth.header_name: QQ_ADAPTER_RUNTIME.auth.token,
        'x-alyx-transport': 'snowluma_history',
    })
    response = _adapter_webhook_sync(request, body, entry['received_at'], pending_id=entry['event_key'])
    result = json.loads(response.body)
    if result.get('buffered') or result.get('reason') in {
        'snowluma_account_not_ready', 'snowluma_account_generation_mismatch', 'snowluma_self_id_missing',
    }:
        return False
    if response.status_code >= 400 or result.get('accepted') is not True:
        raise RuntimeError('pending_inbound_route_failed')
    complete_inbound_reservation(
        scene='group' if body.get('message_type') == 'group' else 'private',
        user_id=str(body.get('user_id') or ''), group_id=str(body.get('group_id') or ''),
        message_id=str(body.get('message_id') or ''), reservation_id=f"pending-{entry['event_key']}",
    )
    return True


@app.post('/api/v1/webhooks/snowluma')
async def snowluma_webhook(request: Request):
    if QQ_ADAPTER_RUNTIME.provider_id != 'snowluma':
        raise HTTPException(status_code=404, detail='adapter_not_selected')
    return await _adapter_webhook(request)


@app.post('/api/v1/webhooks/napcat')
async def napcat_webhook(request: Request):
    if QQ_ADAPTER_RUNTIME.provider_id != 'napcat':
        raise HTTPException(status_code=404, detail='adapter_not_selected')
    return await _adapter_webhook(request)


@app.post('/api/v1/webhooks/{webhook:path}')
async def external_plugin_webhook(webhook: str, request: Request):
    """Route an explicitly manifest-declared public webhook to its plugin owner."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        routed = plugin_runtime().dispatch_configured_external_webhook_legacy(
            webhook,
            body,
            dict(request.query_params),
        )
        if routed is None:
            raise HTTPException(status_code=404, detail='external_webhook_not_found')
        decision = routed.get('decision') if isinstance(routed, dict) else None
        if isinstance(decision, dict) and set(decision) == {'outcome', 'result'} and decision.get('outcome') == 'success' and isinstance(decision.get('result'), dict):
            return dict(decision['result'])
        detail = decision.get('detail') if isinstance(decision, dict) else None
        error_type = decision.get('error_type') if isinstance(decision, dict) else None
        if not (
            isinstance(decision, dict)
            and set(decision) == {'outcome', 'detail', 'error_type'}
            and decision.get('outcome') == 'failed'
            and isinstance(detail, str)
            and detail.strip()
            and isinstance(error_type, str)
            and error_type.strip()
        ):
            raise RuntimeError('external_plugin_webhook_failed')
        raise RuntimeError(detail[:300])
    except HTTPException:
        raise
    except Exception as exc:
        unified_audit(
            'external_plugin_webhook_failed',
            webhook=str(webhook or '')[:160],
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail=str(exc)[:300])




@app.get('/admin')
async def admin_home():
    if not admin_enabled():
        raise HTTPException(status_code=404, detail='admin_disabled')
    if not admin_token():
        return HTMLResponse('admin token not configured', status_code=503)
    return FileResponse(CONSOLE_ROOT / 'index.html')


@app.get('/admin/console')
async def admin_console_compat():
    return RedirectResponse('/admin', status_code=308)


@app.get('/admin/assets/{asset_name}')
@app.get('/admin/console/assets/{asset_name}')
async def admin_console_asset(asset_name: str):
    if not admin_enabled():
        raise HTTPException(status_code=404, detail='admin_disabled')
    allowed = {'app.js', 'styles.css'}
    if asset_name not in allowed:
        raise HTTPException(status_code=404, detail='asset_not_found')
    return FileResponse(CONSOLE_ROOT / asset_name)


@app.get('/admin/api/plugins')
async def admin_plugins(request: Request):
    ensure_admin_request(request)
    return admin_plugin_catalog(plugin_runtime())


@app.patch('/admin/api/plugins/{plugin_name}')
async def admin_plugin_update(plugin_name: str, request: Request):
    ensure_admin_request(request)
    try:
        payload = await request.json()
        return admin_update_plugin(
            plugin_runtime(),
            plugin_name,
            payload,
            actor=getattr(request.client, 'host', '') or 'admin',
        )
    except KeyError:
        raise HTTPException(status_code=404, detail='plugin_not_found')
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post('/admin/api/plugins/{plugin_name}/actions/{action_name}')
async def admin_plugin_action(plugin_name: str, action_name: str, request: Request):
    ensure_admin_request(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    params = body.get('params') if isinstance(body, dict) else {}
    try:
        return admin_run_plugin_action(
            plugin_runtime(),
            plugin_name,
            action_name,
            params=params if isinstance(params, dict) else {},
            actor=getattr(request.client, 'host', '') or 'admin',
        )
    except KeyError:
        raise HTTPException(status_code=404, detail='plugin_not_found')
    except PluginActionUnavailableError:
        raise HTTPException(status_code=503, detail='plugin_unavailable')
    except PluginActionExecutionError:
        raise HTTPException(status_code=502, detail='plugin_action_failed')
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get('/admin/api/runtime-status')
async def admin_console_runtime_status(request: Request):
    ensure_admin_request(request)
    return admin_runtime_status(plugin_runtime())


@app.get('/admin/api/dispatches')
async def admin_console_dispatches(request: Request, limit: int = 80):
    ensure_admin_request(request)
    return await asyncio.to_thread(admin_recent_dispatches, limit)


@app.get('/admin/api/preferences')
async def admin_console_preferences(request: Request):
    ensure_admin_request(request)
    return load_admin_preferences()


@app.put('/admin/api/preferences')
async def admin_console_preferences_update(request: Request):
    ensure_admin_request(request)
    try:
        payload = await request.json()
        return save_admin_preferences(payload, actor=getattr(request.client, 'host', '') or 'admin')
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get('/admin/api/status')
async def admin_status(request: Request):
    ensure_admin_request(request)
    from alyx_interaction_runtime.app.snowluma_account_runtime import read_snowluma_account_state
    snowluma_state = read_snowluma_account_state()
    snowluma_health = 'ok' if bool(snowluma_state.get('api_ready')) else 'down'
    return {
        'service': 'alyx-unified',
        'backend_mode': (CFG.get('model_backend', {}) or {}).get('mode'),
        'conversation_mode': 'inprocess',
        'async_enabled': False,
        'snowluma_api_health': snowluma_health,
    }


@app.get('/admin/api/config')
async def admin_config(request: Request):
    ensure_admin_request(request)
    acl = CFG.get('acl', {}) or {}
    return {
        'allowed_groups': acl.get('allowed_groups', []),
        'private_allowed_users': acl.get('private_allowed_users', []),
        'rate_limit': CFG.get('rate_limit', {}),
        'backend_mode': (CFG.get('model_backend', {}) or {}).get('mode'),
        'admin_enabled': admin_enabled(),
    }


@app.get('/admin/api/logs')
async def admin_logs(request: Request):
    ensure_admin_request(request)
    return {
        'audit': safe_log_excerpt(AUDIT_PATH),
        'alyx': safe_log_excerpt(AIR_LOG_PATH),
    }


@app.post('/admin/api/smoke-test')
async def admin_smoke_test(request: Request):
    ensure_admin_request(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    user_id = body.get('user_id')
    if isinstance(user_id, bool) or not isinstance(user_id, (str, int)):
        raise HTTPException(status_code=400, detail='user_id_required')
    user_id = str(user_id).strip()
    if not user_id or len(user_id) > 128 or any(ord(char) < 32 for char in user_id):
        raise HTTPException(status_code=400, detail='user_id_invalid')
    content = str(body.get('content', '') or '')
    send_to_qq = bool(body.get('send_to_qq', False))
    reply, events = handle_message('private', user_id, '', content, message_id='admin-smoke', debug_sync=True, debug_skip_cache=True)
    runtime = runtime_from_events(events, 'private', staging_outbound_dry_run())
    return {'reply': reply, 'send_to_qq': send_to_qq, 'audit_events': events, 'runtime': runtime}
