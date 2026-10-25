from __future__ import annotations

import fnmatch
import hashlib
import ipaddress
import json
import os
import re
import contextlib
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import asyncio
import httpx
import yaml
from zoneinfo import ZoneInfo
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

BASE = Path(os.environ.get('QQAGENT_REPO_ROOT') or Path(__file__).resolve().parents[1]).resolve()
QQMA_BASE = BASE.parent / 'QQManagerAgent'
QQ_SERVICE_BASE = BASE / 'qq_agent_service'

from qq_agent_service.app.router import complete_private_main_menu_proactive_qqma, handle_message, plugin_runtime, _has_qq_image, _prepare_image_tool_sources  # type: ignore
from qq_agent_service.app.admin_console import (
    CONSOLE_ROOT,
    load_preferences as load_admin_preferences,
    plugin_catalog as admin_plugin_catalog,
    recent_dispatches as admin_recent_dispatches,
    run_plugin_action as admin_run_plugin_action,
    runtime_status as admin_runtime_status,
    save_preferences as save_admin_preferences,
    update_plugin as admin_update_plugin,
)
from qq_agent_service.app.qqma_slash_commands import maybe_handle_slash_command  # type: ignore
from qq_agent_service.app.qq_at_mentions import has_qq_at  # type: ignore
from qq_agent_service.app.group_registry import get_groups_for_feature, is_feature_enabled  # type: ignore
from qq_agent_service.app.config_service import get_snowluma_adapter_config_path, group_message_access_decision, load_runtime_config  # type: ignore
from qq_agent_service.app.mention_rendering import render_text_preserving_context_mentions  # type: ignore
from qq_agent_service.app.reply_normalizer import extract_clean_reply, normalize_outbound_reply  # type: ignore
from qq_agent_service.app.snowluma_client import get_snowluma_client  # type: ignore
from qq_agent_service.app.snowluma_account_runtime import validate_snowluma_inbound_account, is_bot_user_id
from qq_agent_service.app import snowluma_forward_records
from qq_agent_service.app.acl import is_system_master
from qq_agent_service.app.inbound_dedupe_service import should_suppress_duplicate_inbound
from qq_agent_service.app.private_history_reconciler import start_private_history_reconciler, stop_private_history_reconciler
from qq_agent_service.app.audit_logger import audit as unified_audit, read_tail_lines as read_log_tail_lines  # type: ignore
from qq_agent_service.app.qqma_memory_v2.group_memory import append_group_memory  # type: ignore
from qq_agent_service.app.qqma_memory_v2.group_recent_context import record_group_recent_context  # type: ignore
from qq_agent_service.app.qqma_memory_v2.forward_incident_index import record_forward_incident  # type: ignore
from qq_agent_service.app.qqma_memory_v2.message_ids import prompt_message_id  # type: ignore
from qq_agent_service.app.outbound_service import send_group_text, send_private_text, send_group_reply, send_private_reply  # type: ignore
from qq_agent_service.app.security import ensure_safe_path  # type: ignore
from qq_agent_service.app.qqma_session_mirror import ensure_listener as ensure_qqma_mirror_listener, listener_status as qqma_mirror_listener_status, notify_route_polling_activated as notify_qqma_route_polling_activated, start_listener as start_qqma_mirror_listener, stop_listener as stop_qqma_mirror_listener  # type: ignore
from qq_agent_service.app.newcomer_followup import active_item as active_newcomer_followup  # type: ignore
from qq_agent_service.app.time_service import beijing_iso  # type: ignore
from qq_agent_service.app.qqma_recharge_action_payload import recharge_action_payload_from_request_body  # type: ignore
from qq_agent_service.app.qqma_source_reply_relay import forward_source_reply_event  # type: ignore
from app.adapters.qqbot_adapter import (
    QQBotUserIdentityUnresolved,
    is_qqbot_self,
    load_qqbot_adapter_config,
    qqbot_onebot_overlap_suppression,
    qqbot_payload_to_snowluma,
)
from qq_agent_service.app.qqbot_transport import message_transport

from bridge.adapters.snowluma_adapter import SnowlumaAdapter, snowluma_message_to_text, parse_snowluma_segments, is_allowed_outbound_image_path, outbound_image_url
from bridge.envelope import normalize_snowluma_event

CFG = load_runtime_config()
BRIDGE_CFG = yaml.safe_load((BASE / 'config/bridge.yaml').read_text(encoding='utf-8')) or {}
SNOWLUMA_CFG = yaml.safe_load(get_snowluma_adapter_config_path().read_text(encoding='utf-8')) or {}
ensure_safe_path(str(BASE / 'qq_agent_service'))

app = FastAPI(title='Alyx Unified Runtime')


def _plugin_route_service(name: str):
    return plugin_runtime().get_service(name)


def _dispatch_named_plugin(name: str, content: str, context: dict[str, Any] | None = None):
    return plugin_runtime().dispatch_named_legacy(name, content, context)


def _moderation_group_recall_policy(payload: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('moderation', '', {
        '_qqa_internal_operation': 'moderation.group_recall_policy.v1',
        '_qqa_internal_payload': dict(payload),
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if not (isinstance(decision, dict) and set(decision) == {'outcome', 'group_result', 'unlock_result'} and decision.get('outcome') == 'success' and isinstance(decision.get('group_result'), dict) and isinstance(decision.get('unlock_result'), dict)):
        return None
    return dict(decision)


async def _dispatch_named_plugin_async(name: str, content: str, context: dict[str, Any] | None = None):
    return await plugin_runtime().dispatch_named_async_legacy(name, content, context)


async def _arsenal_lifecycle_start() -> dict[str, Any]:
    routed = await _dispatch_named_plugin_async('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.lifecycle_start.v1',
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if isinstance(decision, dict) and set(decision) == {'outcome', 'result'} and decision.get('outcome') == 'started' and isinstance(decision.get('result'), dict):
        return dict(decision['result'])
    error = decision.get('error') if isinstance(decision, dict) else None
    if isinstance(decision, dict) and set(decision) == {'outcome', 'error'} and decision.get('outcome') == 'failed' and isinstance(error, str) and error.strip():
        raise RuntimeError(error)
    raise RuntimeError('arsenal_plugin_unavailable')


async def _arsenal_lifecycle_stop() -> bool:
    routed = await _dispatch_named_plugin_async('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.lifecycle_stop.v1',
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if decision == {'outcome': 'stopped'}:
        return True
    error = decision.get('error') if isinstance(decision, dict) else None
    if isinstance(decision, dict) and set(decision) == {'outcome', 'error'} and decision.get('outcome') == 'failed' and isinstance(error, str) and error.strip():
        raise RuntimeError(error)
    return False


def _arsenal_lifecycle_status_for_health() -> dict[str, dict[str, Any]]:
    unavailable = {
        'arsenal_session_lifecycle': {'alive': False, 'reason': 'arsenal_plugin_unavailable'},
        'qqma_recharge_session_lifecycle': {'alive': False, 'reason': 'arsenal_plugin_unavailable'},
    }
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.lifecycle_status.v1',
        '_qqa_internal_payload': {'ensure': True},
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if isinstance(decision, dict) and set(decision) == {'outcome', 'result'} and decision.get('outcome') == 'success':
        result = decision.get('result')
        required = {'arsenal_session_lifecycle', 'qqma_recharge_session_lifecycle'}
        if isinstance(result, dict) and set(result) == required and all(isinstance(result.get(key), dict) for key in required):
            return {key: dict(result[key]) for key in required}
    error = decision.get('error') if isinstance(decision, dict) else None
    if isinstance(decision, dict) and set(decision) == {'outcome', 'error'} and decision.get('outcome') == 'failed' and isinstance(error, str) and error.strip():
        raise RuntimeError(error)
    return unavailable


def _alyx_daily_welfare_startup_readiness() -> None:
    routed = _dispatch_named_plugin('alyx_daily_welfare', '', {
        '_qqa_internal_operation': 'alyx_daily_welfare.startup_readiness.v1',
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if decision == {'outcome': 'ready'}:
        return
    raise RuntimeError('alyx_daily_welfare_plugin_unavailable')


def _media_generation_decision(plugin: str, operation: str, body: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin(plugin, '', {
        '_qqa_internal_operation': operation,
        '_qqa_internal_payload': {'request': dict(body)},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _meme_learning_management_decision(body: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('meme_learning', '', {
        '_qqa_internal_operation': 'meme_learning.management_action.v1',
        '_qqa_internal_payload': {'request': dict(body)},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _process_team_match_due_tasks(context: dict[str, Any]) -> None:
    try:
        _dispatch_named_plugin('team_match', '', {
            '_qqa_internal_operation': 'team_match.due_task_processing.v1',
            '_qqa_internal_payload': {'context': dict(context)},
        })
    except Exception as exc:
        audit('team_match_due_task_failed', {
            'group_id': str(context.get('group_id') or ''),
            'user_id': str(context.get('user_id') or ''),
            'error': str(exc)[:300],
        })


def _team_match_keyword_hit(text: str, context: dict[str, Any]) -> bool:
    routed = _dispatch_named_plugin('team_match', '', {
        '_qqa_internal_operation': 'team_match.keyword_classification.v1',
        '_qqa_internal_payload': {
            'text': str(text or ''),
            'context': dict(context),
        },
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    return isinstance(decision, dict) and decision.get('keyword_hit') is True


def _wotb_priority_handle(content: str, context: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('wotb', '', {
        '_qqa_internal_operation': 'wotb.priority_handle.v1',
        '_qqa_internal_payload': {
            'content': str(content or ''),
            'context': dict(context),
        },
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    result = decision.get('result') if isinstance(decision, dict) else None
    return dict(result) if isinstance(result, dict) else None


def _wotb_join_card_game_id_candidates(text: str) -> list[str]:
    routed = _dispatch_named_plugin('wotb', '', {
        '_qqa_internal_operation': 'wotb.join_card_game_id_candidates.v1',
        '_qqa_internal_payload': {'text': str(text or '')},
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    candidates = decision.get('candidates') if isinstance(decision, dict) else None
    return list(candidates) if isinstance(candidates, list) and all(isinstance(item, str) for item in candidates) else []


def _arsenal_record_catalog_product_decision(body: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.record_catalog_product.v1',
        '_qqa_internal_payload': {'request': dict(body)},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _arsenal_admin_catalog_decision() -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.admin_catalog.v1',
        '_qqa_internal_payload': {},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _arsenal_admin_product_delete_decision(sku: str) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.admin_product_delete.v1',
        '_qqa_internal_payload': {'request': {'sku': str(sku or '').strip()}},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _arsenal_admin_product_save_decision(body: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.admin_product_save.v1',
        '_qqa_internal_payload': {'request': dict(body)},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _arsenal_catalog_action_decision(body: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.catalog_action.v1',
        '_qqa_internal_payload': {'request': dict(body)},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _arsenal_qqma_recharge_action_decision(action: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.qqma_recharge_action.v1',
        '_qqa_internal_payload': {'action': str(action or '').strip(), 'payload': dict(payload)},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _arsenal_telegram_recharge_update_decision(update: dict[str, Any], dry_run: bool) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.telegram_recharge_update.v1',
        '_qqa_internal_payload': {'update': dict(update), 'dry_run': dry_run is True},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _arsenal_catalog_start_decision(body: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.catalog_start.v1',
        '_qqa_internal_payload': {'request': dict(body)},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _arsenal_catalog_resume_decision(body: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.catalog_resume.v1',
        '_qqa_internal_payload': {'request': dict(body)},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def _arsenal_launch_notice_gate_decision(event: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('arsenal', '', {
        '_qqa_internal_operation': 'arsenal.launch_notice_gate.v1',
        '_qqa_internal_payload': {'event': dict(event)},
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    gate_result = decision.get('gate_result') if isinstance(decision, dict) else None
    return dict(gate_result) if isinstance(gate_result, dict) else None


def _join_workflows_group_add_request_decision(event: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('join_workflows', '', {
        '_qqa_internal_operation': 'join_workflows.group_add_request.v1',
        '_qqa_internal_payload': {'event': dict(event)},
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    result = decision.get('result') if isinstance(decision, dict) else None
    return dict(result) if isinstance(result, dict) else None


def _join_workflows_group_increase_decision(event: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('join_workflows', '', {
        '_qqa_internal_operation': 'join_workflows.group_increase.v1',
        '_qqa_internal_payload': {'event': dict(event)},
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if not isinstance(decision, dict):
        return None
    kind = str(decision.get('kind') or '')
    if kind == 'invite_guard':
        invite_guard_result = decision.get('invite_guard_result')
        if isinstance(invite_guard_result, dict) and invite_guard_result.get('handled') is True:
            return {'kind': kind, 'result': dict(invite_guard_result)}
        return None
    if kind == 'group_increase':
        result = decision.get('result')
        if isinstance(result, dict):
            return {'kind': kind, 'result': dict(result)}
    return None


def _non_at_business_handle_decision(content: str, context: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin('non_at_business', str(content or ''), {
        **dict(context),
        '_qqa_internal_operation': 'non_at_business.handle_non_at.v1',
        '_qqa_internal_payload': {'content': str(content or '')},
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    result = decision.get('result') if isinstance(decision, dict) else None
    return dict(result) if isinstance(result, dict) else None


@app.post('/internal/comfyui-wai-generate')
async def internal_comfyui_wai_generate(request: Request):
    """QQMA's narrow bridge to the sole QQA-owned WAI submission plugin."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        decision = _media_generation_decision('comfyui_wai', 'comfyui_wai.generate.v1', body)
    except Exception as exc:
        unified_audit(
            'internal_comfyui_wai_failed',
            contract=str(body.get('contract') or '')[:80],
            error_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=502, detail='comfyui_wai_generation_failed')
    if str((decision or {}).get('outcome') or '') == 'rejected' and isinstance((decision or {}).get('detail'), str):
        unified_audit('internal_comfyui_wai_rejected', error_type='plugin_rejected')
        raise HTTPException(status_code=400, detail=str(decision['detail'])[:200])
    result = (decision or {}).get('result') if str((decision or {}).get('outcome') or '') == 'success' else None
    if not isinstance(result, dict):
        unified_audit('internal_comfyui_wai_failed', contract=str(body.get('contract') or '')[:80], error_type='plugin_decision_invalid')
        raise HTTPException(status_code=502, detail='comfyui_wai_generation_failed')
    unified_audit(
        'internal_comfyui_wai_finished',
        contract=str(result.get('contract') or '')[:80],
        profile=str(result.get('profile') or '')[:80],
        prompt_id=str(result.get('prompt_id') or '')[:120],
    )
    return result


@app.post('/internal/cosyvoice-tts-generate')
async def internal_cosyvoice_tts_generate(request: Request):
    """OpenClaw's narrow bridge to the sole QQA-owned CosyVoice service."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        decision = _media_generation_decision('cosyvoice_tts', 'cosyvoice_tts.generate.v1', body)
    except Exception as exc:
        unified_audit(
            'internal_cosyvoice_tts_failed',
            contract=str(body.get('contract') or '')[:80],
            error_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=502, detail='cosyvoice_tts_generation_failed')
    if str((decision or {}).get('outcome') or '') == 'rejected' and isinstance((decision or {}).get('detail'), str):
        unified_audit('internal_cosyvoice_tts_rejected', error_type='plugin_rejected')
        raise HTTPException(status_code=400, detail=str(decision['detail'])[:200])
    result = (decision or {}).get('result') if str((decision or {}).get('outcome') or '') == 'success' else None
    if not isinstance(result, dict):
        unified_audit('internal_cosyvoice_tts_failed', contract=str(body.get('contract') or '')[:80], error_type='plugin_decision_invalid')
        raise HTTPException(status_code=502, detail='cosyvoice_tts_generation_failed')
    unified_audit(
        'internal_cosyvoice_tts_finished',
        contract=str(result.get('contract') or '')[:80],
        profile=str(result.get('profile') or '')[:80],
        audio_path=str(result.get('audio_path') or '')[:300],
    )
    return result


@app.post('/internal/singing-generate')
async def internal_singing_generate(request: Request):
    """QQMA's narrow bridge to the sole QQA-owned ACE-Step singing service."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        decision = _media_generation_decision('acestep_singing', 'acestep_singing.generate.v1', body)
    except Exception as exc:
        unified_audit(
            'internal_acestep_singing_failed',
            contract=str(body.get('contract') or '')[:80],
            error_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=502, detail='acestep_singing_generation_failed')
    if str((decision or {}).get('outcome') or '') == 'rejected' and isinstance((decision or {}).get('detail'), str):
        unified_audit('internal_acestep_singing_rejected', error_type='plugin_rejected')
        raise HTTPException(status_code=400, detail=str(decision['detail'])[:200])
    result = (decision or {}).get('result') if str((decision or {}).get('outcome') or '') == 'success' else None
    if not isinstance(result, dict):
        unified_audit('internal_acestep_singing_failed', contract=str(body.get('contract') or '')[:80], error_type='plugin_decision_invalid')
        raise HTTPException(status_code=502, detail='acestep_singing_generation_failed')
    unified_audit(
        'internal_acestep_singing_finished',
        contract=str(result.get('contract') or '')[:80],
        task_id=str(result.get('task_id') or '')[:120],
        audio_path=str(result.get('audio_path') or '')[:300],
    )
    return result


snowluma_adapter = SnowlumaAdapter(SNOWLUMA_CFG)

MENTIONED_IMAGE_TEXT_HOLD_TTL_SECONDS = 300
MENTIONED_IMAGE_TEXT_HOLD_MAX = 200
MENTIONED_IMAGE_TEXT_HOLD_LOCK = threading.Lock()
MENTIONED_IMAGE_TEXT_HOLD: dict[tuple[str, str], dict[str, Any]] = {}
QQMA_EXECUTED_MESSAGE_TTL_SECONDS = 30 * 60
QQMA_EXECUTED_MESSAGE_MAX = 2000
QQMA_EXECUTED_MESSAGE_LOCK = threading.Lock()
QQMA_EXECUTED_MESSAGE_IDS: dict[str, float] = {}
QQBOT_INGRESS_TASKS: set[asyncio.Task[Any]] = set()
SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS = 5 * 60
MAIN_GROUP_ID = '111840729'
MAIN_GROUP_IMAGE_RECALL_USER_ID = '2742375406'
TARGET_GROUP_MESSAGE_RECALL_USER_ID = '1736651719'
GROUP_MESSAGE_RECALL_DEFAULT_USER_IDS: set[str] = set()
GROUP_MESSAGE_RECALL_STATE_PATH = QQ_SERVICE_BASE / 'state' / 'group_message_recall_restrictions.json'
GROUP_MESSAGE_RECALL_UNLOCK_TERMS = ('忏悔', '不该', '乱编')
GROUP_MESSAGE_RECALL_UNLOCK_SUBJECT_TERMS = ('hhc', '铁血')
GROUP_MESSAGE_RECALL_UNLOCK_STORY_TERMS = ('野史', '故事')
RECALL_DELETE_ATTEMPTS = 3
RECALL_DELETE_RETRY_DELAY_SECONDS = 0.35


def _snowluma_event_time_seconds(body: dict[str, Any]) -> float | None:
    value = body.get('time')
    if value is None or value == '':
        return None
    try:
        event_ts = float(value)
    except (TypeError, ValueError):
        return None
    if event_ts <= 0:
        return None
    return event_ts


def _snowluma_stale_replay_age_seconds(body: dict[str, Any], *, now: float | None = None) -> float | None:
    if str(body.get('post_type') or '') != 'message':
        return None
    event_ts = _snowluma_event_time_seconds(body)
    if event_ts is None:
        return None
    return float(now if now is not None else time.time()) - event_ts


def _is_snowluma_stale_replay_message(body: dict[str, Any], *, now: float | None = None, max_age_seconds: int = SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS) -> bool:
    age = _snowluma_stale_replay_age_seconds(body, now=now)
    return age is not None and age > max_age_seconds


@app.post('/internal/qqma-recharge-action')
async def internal_qqma_recharge_action(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    action = str(body.get('action') or '').strip()
    if not action:
        raise HTTPException(status_code=400, detail='missing_action')
    try:
        payload = recharge_action_payload_from_request_body(body)
    except ValueError as exc:
        unified_audit('internal_qqma_recharge_action_rejected', action=action,
                      reason_code='invalid_public_action', body_keys=sorted(str(key) for key in body))
        return {'ok': False, 'result': {
            'ok': False, 'status': 'invalid_recharge_action', 'action': action,
            'reason': str(exc), 'terminal': False, 'executed': False,
            'recovery_hint': 'No action was executed. Correct the public action fields using the shared tool schema. Use waiting with current page_type and reason if a fresh frame is needed, then continue in this turn; rejection is not task termination.',
        }}
    unified_audit(
        'internal_qqma_recharge_action_ingress',
        action=action,
        body_keys=sorted(str(key) for key in body.keys()),
        has_payload=isinstance(body.get('payload'), dict),
        payload_keys=sorted(str(key) for key in (body.get('payload') or {}).keys()) if isinstance(body.get('payload'), dict) else [],
        has_input=isinstance(body.get('input'), dict),
        input_keys=sorted(str(key) for key in (body.get('input') or {}).keys()) if isinstance(body.get('input'), dict) else [],
        has_arguments=isinstance(body.get('arguments'), dict),
        arguments_keys=sorted(str(key) for key in (body.get('arguments') or {}).keys()) if isinstance(body.get('arguments'), dict) else [],
        normalized_payload_keys=sorted(str(key) for key in payload.keys()),
    )
    try:
        decision = _arsenal_qqma_recharge_action_decision(action, payload)
    except Exception as exc:
        unified_audit(
            'internal_qqma_recharge_action_failed',
            action=action,
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    if isinstance(decision, dict) and set(decision) == {'outcome', 'result'} and decision.get('outcome') == 'success' and isinstance(decision.get('result'), dict):
        result = dict(decision['result'])
    else:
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
            detail = 'qqma_recharge_action_failed'
            error_type = 'PluginRuntimeError'
        unified_audit(
            'internal_qqma_recharge_action_failed',
            action=action,
            exception_type=error_type,
            error_preview=detail[:300],
        )
        raise HTTPException(status_code=500, detail=detail[:300])
    unified_audit('internal_qqma_recharge_action_finished', action=action,
                  status=str(result.get('status') or ''), terminal=bool(result.get('terminal')),
                  ok=bool(result.get('ok')))
    return {'ok': True, 'result': result}


@app.post('/internal/leon-meme-action')
async def internal_leon_meme_action(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    action = str(body.get('action') or '').strip()
    if not action:
        raise HTTPException(status_code=400, detail='missing_action')
    # HTTP owns the external trust boundary: private plugin fields are never
    # forwarded. The plugin owns actions, including their authorization.
    sanitized_body = {key: value for key, value in body.items() if not str(key).startswith('_')}
    try:
        decision = _meme_learning_management_decision(sanitized_body)
    except Exception as exc:
        unified_audit(
            'internal_leon_meme_action_failed',
            action=action,
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail='meme_learning_action_failed')
    if str((decision or {}).get('outcome') or '') == 'denied' and isinstance((decision or {}).get('detail'), str):
        unified_audit('internal_leon_meme_action_denied', action=action, error=str(decision['detail'])[:120])
        raise HTTPException(status_code=403, detail=str(decision['detail'])[:120])
    if str((decision or {}).get('outcome') or '') == 'bad_request' and isinstance((decision or {}).get('detail'), str):
        unified_audit('internal_leon_meme_action_bad_request', action=action, error=str(decision['detail'])[:200])
        raise HTTPException(status_code=400, detail=str(decision['detail'])[:200])
    result = (decision or {}).get('result') if str((decision or {}).get('outcome') or '') == 'success' else None
    if not isinstance(result, dict):
        unified_audit('internal_leon_meme_action_failed', action=action, exception_type='plugin_decision_invalid')
        raise HTTPException(status_code=500, detail='meme_learning_action_failed')
    unified_audit('internal_leon_meme_action_finished', action=action, ok=bool(result.get('ok')))
    return {'ok': bool(result.get('ok')), **result}


@app.post('/internal/qqma-source-reply-event')
async def internal_qqma_source_reply_event(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    persistent_cfg = (CFG.get('persistent_backend', {}) or {}) if isinstance(CFG, dict) else {}
    worker_url = str(persistent_cfg.get('worker_url') or 'http://127.0.0.1:18916')
    try:
        result = forward_source_reply_event(body, worker_url)
        notify_qqma_route_polling_activated()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        unified_audit(
            'internal_qqma_source_reply_relay_failed',
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
            run_id=str(body.get('run_id') or body.get('runId') or '')[:200],
            tool_call_id=str(body.get('tool_call_id') or body.get('toolCallId') or '')[:200],
        )
        raise HTTPException(status_code=502, detail='worker_source_reply_relay_failed')
    unified_audit(
        'internal_qqma_source_reply_relayed',
        duplicate=bool(result.get('duplicate')),
        run_id=str(body.get('run_id') or body.get('runId') or '')[:200],
        tool_call_id=str(body.get('tool_call_id') or body.get('toolCallId') or '')[:200],
        text_chars=len(str(body.get('text') or body.get('message') or '')),
    )
    return result


@app.post('/internal/recording-product')
async def internal_recording_product(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        decision = _arsenal_record_catalog_product_decision(body if isinstance(body, dict) else {})
    except Exception as exc:
        unified_audit(
            'internal_recording_product_failed',
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    if (
        str((decision or {}).get('outcome') or '') == 'failed'
        and isinstance((decision or {}).get('detail'), str)
        and isinstance((decision or {}).get('error_type'), str)
        and str(decision['error_type']).strip()
    ):
        detail = str(decision['detail'])[:300]
        unified_audit(
            'internal_recording_product_failed',
            exception_type=str(decision['error_type'])[:120],
            error_preview=detail,
        )
        raise HTTPException(status_code=500, detail=detail)
    result = (decision or {}).get('result') if str((decision or {}).get('outcome') or '') == 'success' else None
    if not isinstance(result, dict):
        unified_audit('internal_recording_product_failed', exception_type='plugin_decision_invalid')
        raise HTTPException(status_code=500, detail='arsenal_recording_product_failed')
    unified_audit(
        'internal_recording_product_finished',
        ok=bool(result.get('ok')),
        recorded=bool(result.get('recorded')),
        run_id=str(result.get('run_id') or ''),
        source_category=str(result.get('source_category') or ''),
        reason=str(result.get('reason') or ''),
    )
    return {'ok': bool(result.get('ok')), 'result': result}


@app.post('/internal/arsenal-catalog-action')
async def internal_arsenal_catalog_action(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    action = str(body.get('action') or '').strip()
    if not action:
        raise HTTPException(status_code=400, detail='missing_action')
    try:
        decision = _arsenal_catalog_action_decision(body)
    except Exception as exc:
        unified_audit(
            'internal_arsenal_catalog_action_failed',
            action=action,
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    if (
        str((decision or {}).get('outcome') or '') == 'failed'
        and isinstance((decision or {}).get('detail'), str)
        and isinstance((decision or {}).get('error_type'), str)
        and str(decision['error_type']).strip()
    ):
        detail = str(decision['detail'])[:300]
        unified_audit(
            'internal_arsenal_catalog_action_failed',
            action=action,
            exception_type=str(decision['error_type'])[:120],
            error_preview=detail,
        )
        raise HTTPException(status_code=500, detail=detail)
    result = (decision or {}).get('result') if str((decision or {}).get('outcome') or '') == 'success' else None
    if not isinstance(result, dict):
        unified_audit('internal_arsenal_catalog_action_failed', action=action, exception_type='plugin_decision_invalid')
        raise HTTPException(status_code=500, detail='arsenal_catalog_action_failed')
    unified_audit(
        'internal_arsenal_catalog_action_finished',
        action=action,
        ok=bool(result.get('ok')),
        run_id=str(result.get('run_id') or ''),
        status=str(result.get('status') or ''),
        terminal=bool(result.get('terminal')),
    )
    return {'ok': bool(result.get('ok')), 'result': result}


@app.post('/internal/arsenal-catalog-start')
async def internal_arsenal_catalog_start(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        decision = _arsenal_catalog_start_decision(body)
    except Exception as exc:
        unified_audit(
            'internal_arsenal_catalog_start_failed',
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    if str((decision or {}).get('outcome') or '') == 'rejected' and isinstance((decision or {}).get('detail'), str):
        raise HTTPException(status_code=400, detail=str(decision['detail'])[:200])
    if (
        str((decision or {}).get('outcome') or '') == 'failed'
        and isinstance((decision or {}).get('detail'), str)
        and isinstance((decision or {}).get('error_type'), str)
        and str(decision['error_type']).strip()
    ):
        detail = str(decision['detail'])[:300]
        unified_audit(
            'internal_arsenal_catalog_start_failed',
            exception_type=str(decision['error_type'])[:120],
            error_preview=detail,
        )
        raise HTTPException(status_code=500, detail=detail)
    result = (decision or {}).get('result') if str((decision or {}).get('outcome') or '') == 'success' else None
    if not isinstance(result, dict):
        unified_audit('internal_arsenal_catalog_start_failed', exception_type='plugin_decision_invalid')
        raise HTTPException(status_code=500, detail='arsenal_catalog_start_failed')
    unified_audit(
        'internal_arsenal_catalog_start_finished',
        started=bool(result.get('started')),
        run_id=str(result.get('run_id') or ''),
        reason=str(result.get('reason') or ''),
    )
    return {'ok': bool(result.get('started')), 'result': result}


@app.post('/internal/arsenal-catalog-resume')
async def internal_arsenal_catalog_resume(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        decision = _arsenal_catalog_resume_decision(body)
    except Exception as exc:
        unified_audit(
            'internal_arsenal_catalog_resume_failed',
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    if str((decision or {}).get('outcome') or '') == 'rejected' and isinstance((decision or {}).get('detail'), str):
        raise HTTPException(status_code=400, detail=str(decision['detail'])[:200])
    if (
        str((decision or {}).get('outcome') or '') == 'failed'
        and isinstance((decision or {}).get('detail'), str)
        and isinstance((decision or {}).get('error_type'), str)
        and str(decision['error_type']).strip()
    ):
        detail = str(decision['detail'])[:300]
        unified_audit(
            'internal_arsenal_catalog_resume_failed',
            exception_type=str(decision['error_type'])[:120],
            error_preview=detail,
        )
        raise HTTPException(status_code=500, detail=detail)
    result = (decision or {}).get('result') if str((decision or {}).get('outcome') or '') == 'success' else None
    if not isinstance(result, dict):
        unified_audit('internal_arsenal_catalog_resume_failed', exception_type='plugin_decision_invalid')
        raise HTTPException(status_code=500, detail='arsenal_catalog_resume_failed')
    unified_audit(
        'internal_arsenal_catalog_resume_finished',
        submitted=bool(result.get('submitted')),
        run_id=str(result.get('run_id') or ''),
        reason=str(result.get('reason') or ''),
    )
    return {'ok': bool(result.get('submitted')), 'result': result}


@app.post('/api/v1/webhooks/telegram/recharge')
async def telegram_recharge_webhook(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        dry_run = str(request.query_params.get('dry_run') or '').strip().lower() in {'1', 'true', 'yes'}
        decision = _arsenal_telegram_recharge_update_decision(body if isinstance(body, dict) else {}, dry_run)
        if isinstance(decision, dict) and set(decision) == {'outcome', 'result'} and decision.get('outcome') == 'success' and isinstance(decision.get('result'), dict):
            result = dict(decision['result'])
        else:
            detail = decision.get('detail') if isinstance(decision, dict) else None
            error_type = decision.get('error_type') if isinstance(decision, dict) else None
            if not (isinstance(decision, dict) and set(decision) == {'outcome', 'detail', 'error_type'} and decision.get('outcome') == 'failed' and isinstance(detail, str) and detail.strip() and isinstance(error_type, str) and error_type.strip()):
                raise RuntimeError('telegram_recharge_webhook_failed')
            raise RuntimeError(detail[:300])
    except Exception as exc:
        unified_audit(
            'telegram_recharge_webhook_failed',
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    return result


def _prune_qqma_executed_message_ids(now: float | None = None) -> None:
    ts = float(now if now is not None else time.time())
    expired = [mid for mid, seen_at in QQMA_EXECUTED_MESSAGE_IDS.items() if ts - float(seen_at or 0) > QQMA_EXECUTED_MESSAGE_TTL_SECONDS]
    for mid in expired:
        QQMA_EXECUTED_MESSAGE_IDS.pop(mid, None)
    if len(QQMA_EXECUTED_MESSAGE_IDS) > QQMA_EXECUTED_MESSAGE_MAX:
        overflow = len(QQMA_EXECUTED_MESSAGE_IDS) - QQMA_EXECUTED_MESSAGE_MAX
        for mid, _seen_at in sorted(QQMA_EXECUTED_MESSAGE_IDS.items(), key=lambda item: item[1])[:overflow]:
            QQMA_EXECUTED_MESSAGE_IDS.pop(mid, None)


def _mark_qqma_message_executing_once(message_id: str, *, group_id: str, user_id: str, reason: str) -> bool:
    mid = str(message_id or '').strip()
    if not mid:
        return True
    with QQMA_EXECUTED_MESSAGE_LOCK:
        now = time.time()
        _prune_qqma_executed_message_ids(now)
        if mid in QQMA_EXECUTED_MESSAGE_IDS:
            audit('qqma_message_execution_duplicate_skipped', {
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'message_id': mid,
                'reason': str(reason or ''),
            })
            return False
        QQMA_EXECUTED_MESSAGE_IDS[mid] = now
    audit('qqma_message_execution_marked', {
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': mid,
        'reason': str(reason or ''),
    })
    return True


def _has_inbound_image(media: dict[str, Any] | None, message_segments: list[dict] | None) -> bool:
    media_obj = media if isinstance(media, dict) else {}
    return bool(media_obj.get('images')) or any(isinstance(seg, dict) and str(seg.get('type') or '') == 'image' for seg in (message_segments or []))


def _recall_main_group_target_image_message(*, group_id: str, user_id: str, message_id: str, media: dict[str, Any] | None, message_segments: list[dict] | None, dry_run: bool = False) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if gid != MAIN_GROUP_ID or uid != MAIN_GROUP_IMAGE_RECALL_USER_ID:
        return {'handled': False, 'reason': 'not_target'}
    if not _has_inbound_image(media, message_segments):
        return {'handled': False, 'reason': 'no_image'}
    mid = str(message_id or '').strip()
    if not mid:
        audit('main_group_target_image_recall_missing_message_id', {'group_id': gid, 'user_id': uid})
        return {'handled': True, 'action': 'recall_missing_message_id', 'reason': 'main_group_target_image_recall'}
    result = _delete_msg_for_recall(mid, group_id=gid, user_id=uid, reason='main_group_target_image_recall', dry_run=dry_run)
    audit('main_group_target_image_recalled', {
        'group_id': gid,
        'user_id': uid,
        'message_id': mid,
        'ok': bool(result.get('ok')),
        'dry_run': bool(dry_run),
        'status_code': int(result.get('status_code') or 0),
        'attempts': int(result.get('attempts') or 1),
    })
    return {
        'handled': True,
        'action': 'delete_msg',
        'reason': 'main_group_target_image_recall',
        'ok': bool(result.get('ok')),
    }


def _recall_target_group_message(*, group_id: str, user_id: str, message_id: str, dry_run: bool = False) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if not gid or not _is_group_message_recall_restricted(uid):
        return {'handled': False, 'reason': 'not_target'}
    mid = str(message_id or '').strip()
    if not mid:
        audit('target_group_message_recall_missing_message_id', {'group_id': gid, 'user_id': uid})
        return {'handled': True, 'action': 'recall_missing_message_id', 'reason': 'target_group_message_recall'}
    result = _delete_msg_for_recall(mid, group_id=gid, user_id=uid, reason='target_group_message_recall', dry_run=dry_run)
    audit('target_group_message_recalled', {
        'group_id': gid,
        'user_id': uid,
        'message_id': mid,
        'ok': bool(result.get('ok')),
        'dry_run': bool(dry_run),
        'status_code': int(result.get('status_code') or 0),
        'attempts': int(result.get('attempts') or 1),
    })
    return {
        'handled': True,
        'action': 'delete_msg',
        'reason': 'target_group_message_recall',
        'ok': bool(result.get('ok')),
    }


def _delete_msg_for_recall(message_id: str, *, group_id: str, user_id: str, reason: str, dry_run: bool = False) -> dict[str, Any]:
    mid = str(message_id or '').strip()
    if dry_run:
        return {'ok': True, 'dry_run': True, 'attempts': 1}
    last_result: dict[str, Any] = {}
    for attempt in range(1, RECALL_DELETE_ATTEMPTS + 1):
        transport_name, transport_client = message_transport(
            group_id or user_id,
            is_group=bool(str(group_id or '').strip()),
            snowluma_client=get_snowluma_client(),
        )
        result = (
            transport_client.delete_msg(mid, group_id=group_id, user_id=user_id)
            if transport_name == 'qqbot'
            else transport_client.delete_msg(mid)
        )
        if isinstance(result, dict):
            last_result = dict(result)
        else:
            last_result = {'ok': False, 'error': 'invalid_delete_msg_result'}
        last_result['attempts'] = attempt
        if bool(last_result.get('ok')):
            return last_result
        if attempt < RECALL_DELETE_ATTEMPTS:
            audit('recall_delete_retry_scheduled', {
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'message_id': mid,
                'reason': str(reason or ''),
                'attempt': attempt,
                'status_code': int(last_result.get('status_code') or 0),
                'error': str(last_result.get('error') or '')[:120],
            })
            time.sleep(RECALL_DELETE_RETRY_DELAY_SECONDS)
    return last_result


def _load_group_message_recall_user_ids() -> set[str]:
    try:
        if GROUP_MESSAGE_RECALL_STATE_PATH.exists():
            data = json.loads(GROUP_MESSAGE_RECALL_STATE_PATH.read_text(encoding='utf-8'))
            values = data.get('restricted_user_ids') if isinstance(data, dict) else None
            if isinstance(values, list):
                return {str(value).strip() for value in values if str(value).strip()}
    except Exception as exc:
        audit('target_group_message_recall_state_load_failed', {'error_type': exc.__class__.__name__, 'error': str(exc)[:200]})
    return set(GROUP_MESSAGE_RECALL_DEFAULT_USER_IDS)


def _save_group_message_recall_user_ids(user_ids: set[str], *, reason: str, operator_user_id: str) -> None:
    payload = {
        'restricted_user_ids': sorted({str(user_id).strip() for user_id in user_ids if str(user_id).strip()}),
        'updated_at': beijing_iso(),
        'reason': str(reason or ''),
        'operator_user_id': str(operator_user_id or ''),
    }
    GROUP_MESSAGE_RECALL_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    GROUP_MESSAGE_RECALL_STATE_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def _is_group_message_recall_restricted(user_id: str) -> bool:
    return str(user_id or '').strip() in _load_group_message_recall_user_ids()


def _is_target_group_message_recall_unlock_confession(text: str) -> bool:
    normalized = re.sub(r'\s+', '', str(text or '').lower())
    if not normalized:
        return False
    return (
        all(term in normalized for term in GROUP_MESSAGE_RECALL_UNLOCK_TERMS)
        and any(term in normalized for term in GROUP_MESSAGE_RECALL_UNLOCK_SUBJECT_TERMS)
        and any(term in normalized for term in GROUP_MESSAGE_RECALL_UNLOCK_STORY_TERMS)
    )


def _maybe_unlock_target_group_message_recall(*, scene: str, user_id: str, text: str) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if str(scene or '') != 'private' or uid != TARGET_GROUP_MESSAGE_RECALL_USER_ID:
        return {'handled': False, 'reason': 'not_target_private'}
    if not _is_target_group_message_recall_unlock_confession(text):
        return {'handled': False, 'reason': 'confession_not_matched'}
    restricted_user_ids = _load_group_message_recall_user_ids()
    if uid not in restricted_user_ids:
        audit('target_group_message_recall_unlock_noop', {'user_id': uid, 'reason': 'already_unlocked'})
        return {'handled': True, 'unlocked': False, 'reason': 'already_unlocked'}
    restricted_user_ids.discard(uid)
    _save_group_message_recall_user_ids(restricted_user_ids, reason='private_hhc_story_confession', operator_user_id=uid)
    audit('target_group_message_recall_unlocked', {'user_id': uid, 'reason': 'private_hhc_story_confession'})
    return {'handled': True, 'unlocked': True, 'reason': 'private_hhc_story_confession'}


def _mentioned_image_text_hold_key(group_id: str, user_id: str) -> tuple[str, str]:
    return (str(group_id or '').strip(), str(user_id or '').strip())


def _prune_mentioned_image_text_hold(now: float | None = None) -> None:
    ts = float(now if now is not None else time.time())
    expired = [key for key, item in MENTIONED_IMAGE_TEXT_HOLD.items() if ts - float(item.get('created_at', 0) or 0) > MENTIONED_IMAGE_TEXT_HOLD_TTL_SECONDS]
    for key in expired:
        MENTIONED_IMAGE_TEXT_HOLD.pop(key, None)
    if len(MENTIONED_IMAGE_TEXT_HOLD) > MENTIONED_IMAGE_TEXT_HOLD_MAX:
        oldest = sorted(MENTIONED_IMAGE_TEXT_HOLD.items(), key=lambda kv: float(kv[1].get('created_at', 0) or 0))
        for key, _ in oldest[:len(MENTIONED_IMAGE_TEXT_HOLD) - MENTIONED_IMAGE_TEXT_HOLD_MAX]:
            MENTIONED_IMAGE_TEXT_HOLD.pop(key, None)


def _hold_mentioned_image_for_text(envelope: dict[str, Any], body: dict[str, Any], raw_text: str, clean_content: str, message_segments: list[dict], *, group_id: str, user_id: str, display_name: str, sender_card: str, nickname: str, sender_title: str, sender_role: str, ingress_started_at: float, group_memory_recorded: bool) -> bool:
    key = _mentioned_image_text_hold_key(group_id, user_id)
    if not key[0] or not key[1]:
        return False
    message_id = str((envelope or {}).get('message_id') or '').strip()
    item = {
        'envelope': dict(envelope or {}),
        'body': dict(body or {}),
        'raw_text': str(raw_text or ''),
        'clean_content': str(clean_content or ''),
        'message_segments': list(message_segments or []),
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'display_name': str(display_name or ''),
        'sender_card': str(sender_card or ''),
        'nickname': str(nickname or ''),
        'sender_title': str(sender_title or ''),
        'sender_role': str(sender_role or ''),
        'ingress_started_at': float(ingress_started_at or time.time()),
        'group_memory_recorded': bool(group_memory_recorded),
        'image_message_ids': [message_id] if message_id else [],
        'created_at': time.time(),
    }
    with MENTIONED_IMAGE_TEXT_HOLD_LOCK:
        _prune_mentioned_image_text_hold()
        previous = MENTIONED_IMAGE_TEXT_HOLD.get(key)
        if isinstance(previous, dict):
            previous_envelope = previous.get('envelope') if isinstance(previous.get('envelope'), dict) else {}
            previous_media = previous_envelope.get('media') if isinstance(previous_envelope.get('media'), dict) else {}
            next_media = item['envelope'].get('media') if isinstance(item['envelope'].get('media'), dict) else {}
            previous_envelope['media'] = {
                'images': list(previous_media.get('images') or []) + list(next_media.get('images') or []),
                'audio': list(previous_media.get('audio') or []),
                'files': list(previous_media.get('files') or []),
            }
            for media_key, value in next_media.items():
                previous_envelope['media'].setdefault(media_key, value)
            previous['envelope'] = previous_envelope
            previous['message_segments'] = list(previous.get('message_segments') or []) + list(item.get('message_segments') or [])
            previous['group_memory_recorded'] = bool(previous.get('group_memory_recorded')) or bool(item.get('group_memory_recorded'))
            previous_ids = [str(mid) for mid in list(previous.get('image_message_ids') or []) if str(mid)]
            for mid in item['image_message_ids']:
                if mid not in previous_ids:
                    previous_ids.append(mid)
            previous['image_message_ids'] = previous_ids
            previous['created_at'] = item['created_at']
            item = previous
        MENTIONED_IMAGE_TEXT_HOLD[key] = item
    audit('mentioned_image_held_for_text', {
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': message_id,
        'image_message_ids': list(item.get('image_message_ids') or []),
        'group_memory_recorded': bool(group_memory_recorded),
    })
    return True


def _pop_mentioned_image_for_text(group_id: str, user_id: str) -> dict[str, Any] | None:
    key = _mentioned_image_text_hold_key(group_id, user_id)
    if not key[0] or not key[1]:
        return None
    with MENTIONED_IMAGE_TEXT_HOLD_LOCK:
        _prune_mentioned_image_text_hold()
        return MENTIONED_IMAGE_TEXT_HOLD.pop(key, None)


def _merge_mentioned_image_with_text(text_envelope: dict[str, Any], text_body: dict[str, Any], text_raw: str, text_clean: str, text_segments: list[dict], held: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], str, str, list[dict], bool]:
    image_envelope = held.get('envelope') if isinstance(held.get('envelope'), dict) else {}
    merged_envelope = dict(text_envelope or {})
    text_media = merged_envelope.get('media') if isinstance(merged_envelope.get('media'), dict) else {}
    image_media = image_envelope.get('media') if isinstance(image_envelope.get('media'), dict) else {}
    merged_media = {
        'images': list(image_media.get('images') or []) + list(text_media.get('images') or []),
        'audio': list(text_media.get('audio') or []),
        'files': list(text_media.get('files') or []),
    }
    for key, value in text_media.items():
        merged_media.setdefault(key, value)
    merged_envelope['media'] = merged_media
    image_segments = [seg for seg in list(held.get('message_segments') or []) if isinstance(seg, dict)]
    merged_segments = image_segments + list(text_segments or [])
    merged_body = dict(text_body or {})
    merged_body['paired_image_message_id'] = str(image_envelope.get('message_id') or '')
    merged_body['paired_image_message_ids'] = [str(mid) for mid in list(held.get('image_message_ids') or []) if str(mid)]
    image_placeholders = {'[图片]', '[CQ:image]', '【图片】', '图片'}
    held_raw = str(held.get('raw_text') or held.get('clean_content') or '').strip()
    held_clean = str(held.get('clean_content') or held.get('raw_text') or '').strip()
    if held_raw in image_placeholders:
        held_raw = ''
    if held_clean in image_placeholders:
        held_clean = ''
    raw = '\n'.join(x for x in (held_raw, str(text_raw or text_clean or '').strip()) if x)
    clean = '\n'.join(x for x in (held_clean, str(text_clean or text_raw or '').strip()) if x)
    memory_recorded = bool(held.get('group_memory_recorded'))
    return merged_envelope, merged_body, raw, clean, merged_segments, memory_recorded


@app.on_event('startup')
async def _startup_weekly_auto_finalize() -> None:
    await _arsenal_lifecycle_start()
    try:
        weekly_result = _weekly_lifecycle_start()
        audit('weekly_report_plugin_background_started', weekly_result)
    except Exception as exc:
        audit('weekly_report_plugin_background_start_failed', {
            'error': f'{exc.__class__.__name__}: {str(exc)[:240]}',
        })
    wake_cfg = _startup_notice_cfg()
    mirror_cfg = (CFG.get('qqma_session_mirror', {}) or {}) if isinstance(CFG, dict) else {}
    persistent_cfg = (CFG.get('persistent_backend', {}) or {}) if isinstance(CFG, dict) else {}
    if bool(mirror_cfg.get('enabled', True)):
        start_qqma_mirror_listener(
            worker_url=str(mirror_cfg.get('worker_url') or persistent_cfg.get('worker_url') or 'http://127.0.0.1:18916'),
            interval_seconds=float(mirror_cfg.get('interval_seconds', 2.0) or 2.0),
            dry_run=bool(mirror_cfg.get('dry_run', False) or staging_outbound_dry_run()),
            max_workers=int(mirror_cfg.get('max_workers') or 1),
        )
    _alyx_daily_welfare_startup_readiness()
    unified_audit('alyx_daily_welfare_dependencies_ready', plugin='alyx_daily_welfare', dependency='comfyui_wai')
    _proactive_lifecycle_start()
    _start_system_request_poll_thread()
    history_cfg = (CFG.get('private_history_reconcile') or {}) if isinstance(CFG, dict) else {}
    if bool(history_cfg.get('enabled', True)):
        snowluma_auth = SNOWLUMA_CFG.get('snowluma', {}).get('auth', {}) if isinstance(SNOWLUMA_CFG.get('snowluma'), dict) else {}
        acl_cfg = (CFG.get('acl') or {}) if isinstance(CFG, dict) else {}
        start_private_history_reconciler(
            client=get_snowluma_client(),
            config=history_cfg,
            priority_user_ids=list(acl_cfg.get('private_allowed_users') or []),
            auth_header=str(snowluma_auth.get('header_name') or 'Authorization'),
            auth_token=str(snowluma_auth.get('token') or ''),
        )
    _wotb_news_watcher_start()
    if bool(wake_cfg.get('enabled', False)):
        delay = int(wake_cfg.get('send_after_startup_seconds', 10) or 10)
        threading.Thread(target=_startup_notice_thread_entry, args=(delay,), name='startup-wake-notice', daemon=True).start()


@app.on_event('shutdown')
async def _shutdown_weekly_auto_finalize() -> None:
    await _arsenal_lifecycle_stop()
    _weekly_lifecycle_stop()
    SYSTEM_REQUEST_POLL_STOP.set()
    stop_private_history_reconciler()
    _wotb_news_watcher_stop()
    stop_qqma_mirror_listener()
    _proactive_lifecycle_stop()
    audit('weekly_auto_finalize_stopped', {})
WEEKLY_REPORTS_DIR = (BASE / 'qq_agent_service/state/weekly_reports').resolve()
AUDIT_PATH = BASE / 'logs/audit.jsonl'
QQ_LOG_PATH = BASE / 'qq_agent_service/logs/qqagent.log'
OUTBOUND_DEDUPE_PATH = BASE / 'qq_agent_service/state/outbound_dedupe.json'
OUTBOUND_DEDUPE_TTL_SECONDS = 180
SYSTEM_REQUEST_POLL_THREAD: threading.Thread | None = None
SYSTEM_REQUEST_POLL_STOP = threading.Event()
SYSTEM_REQUEST_POLL_INTERVAL_SECONDS = 30
SYSTEM_REQUEST_POLL_FAILURE_INTERVAL_SECONDS = 60
JOIN_REQ_SYSTEM_POLL_MAX_AGE_SECONDS = 72 * 60 * 60
JOIN_REQ_STATE_DIR = (BASE / 'qq_agent_service/state/join_request').resolve()
JOIN_REQ_PROCESSED_PATH = JOIN_REQ_STATE_DIR / 'processed_requests.json'
JOIN_REQ_PENDING_CARD_PATH = JOIN_REQ_STATE_DIR / 'pending_card_updates.json'
JOIN_REQ_HISTORY_PATH = JOIN_REQ_STATE_DIR / 'join_request_history.jsonl'
STARTUP_WAKE_STATE_PATH = BASE / 'qq_agent_service/state/startup_wake_notice.json'
STARTUP_WAKE_LOCK_PATH = BASE / 'qq_agent_service/state/startup_wake_notice.lock'


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def staging_outbound_dry_run() -> bool:
    return bool((CFG.get('staging', {}) or {}).get('outbound_dry_run', False) or (CFG.get('outbound', {}) or {}).get('dry_run', False))


def _system_poll_wait_seconds(result: dict[str, Any] | None, *, active_seconds: int, idle_seconds: int) -> int:
    payload = result if isinstance(result, dict) else {}
    if bool(payload.get('ok')) and (int(payload.get('polled') or 0) > 0 or int(payload.get('handled') or 0) > 0):
        return max(1, int(active_seconds or 1))
    return max(1, int(idle_seconds or active_seconds or 1))


def _startup_notice_cfg() -> dict[str, Any]:
    cfg = CFG.get('startup_wake_notice', {}) if isinstance(CFG, dict) else {}
    return cfg if isinstance(cfg, dict) else {}


def _is_primary_runtime_for_startup_notice() -> bool:
    if staging_outbound_dry_run():
        return False
    staging_cfg = CFG.get('staging', {}) if isinstance(CFG, dict) else {}
    if isinstance(staging_cfg, dict) and bool(staging_cfg.get('enabled', False)):
        return False
    outbound_url = str(((CFG.get('bridge') or {}) if isinstance(CFG, dict) else {}).get('outbound_url', '') or '')
    if outbound_url and ':18910' not in outbound_url:
        return False
    return True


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


def _today_in_tz(tz_name: str) -> str:
    try:
        return datetime.now(ZoneInfo(str(tz_name or 'Asia/Shanghai'))).strftime('%Y-%m-%d')
    except Exception:
        return datetime.now().strftime('%Y-%m-%d')


def _startup_notice_targets(cfg: dict[str, Any]) -> list[str]:
    raw = list(cfg.get('groups', []) or [])
    if raw:
        return [str(x).strip() for x in raw if str(x).strip()]
    return get_groups_for_feature('startup_wake_notice')


def _startup_notice_run() -> None:
    cfg = _startup_notice_cfg()
    if not bool(cfg.get('enabled', False)):
        return
    if not _is_primary_runtime_for_startup_notice():
        audit('startup_wake_notice_skipped_not_primary_runtime', {})
        return

    lock_fd: int | None = None
    try:
        STARTUP_WAKE_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(str(STARTUP_WAKE_LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        audit('startup_wake_notice_lock_skip', {})
        return
    except Exception as exc:
        audit('startup_wake_notice_failed', {'error': str(exc)[:200]})
        return

    try:
        tz_name = str(cfg.get('timezone', 'Asia/Shanghai') or 'Asia/Shanghai')
        date_key = _today_in_tz(tz_name)
        message = str(cfg.get('message', '') or '').strip()
        targets = _startup_notice_targets(cfg)
        audit('startup_wake_notice_started', {'date': date_key, 'timezone': tz_name, 'targets': targets})
        if not message:
            audit('startup_wake_notice_no_message', {'date': date_key, 'timezone': tz_name})
            return
        if not targets:
            audit('startup_wake_notice_no_targets', {'date': date_key, 'timezone': tz_name})
            return

        state = _read_json(STARTUP_WAKE_STATE_PATH)
        if not isinstance(state, dict):
            state = {}
        last_date = str(state.get('last_sent_date', '') or '')
        sent_groups = state.get('sent_groups', {}) if isinstance(state.get('sent_groups'), dict) else {}
        if last_date != date_key:
            sent_groups = {}

        updated = False
        for gid in targets:
            if not is_feature_enabled(gid, 'startup_wake_notice'):
                audit('startup_wake_notice_skipped_group_disabled', {'date': date_key, 'timezone': tz_name, 'group_id': gid, 'success': False})
                continue
            if isinstance(sent_groups.get(gid), dict):
                audit('startup_wake_notice_skipped_already_sent', {'date': date_key, 'timezone': tz_name, 'group_id': gid, 'success': True})
                continue
            audit('startup_wake_notice_send_attempt', {'date': date_key, 'timezone': tz_name, 'group_id': gid, 'success': False})
            result = send_group_text(gid, message, source='startup_wake_notice', context={'date': date_key, 'timezone': tz_name})
            success = bool(result.get('success', False))
            retcode = result.get('retcode')
            if success:
                sent_groups[gid] = {'sent_at': now_iso(), 'retcode': retcode if retcode is not None else 0}
                updated = True
                audit('startup_wake_notice_sent', {'date': date_key, 'timezone': tz_name, 'group_id': gid, 'success': True, 'retcode': retcode if retcode is not None else 0})
            else:
                audit('startup_wake_notice_failed', {'date': date_key, 'timezone': tz_name, 'group_id': gid, 'success': False, 'retcode': retcode if retcode is not None else -1})

        if updated:
            state = {'last_sent_date': date_key, 'timezone': tz_name, 'sent_groups': sent_groups}
            _write_json(STARTUP_WAKE_STATE_PATH, state)
            audit('startup_wake_notice_state_written', {'date': date_key, 'timezone': tz_name, 'sent_group_count': len(sent_groups)})
    finally:
        if lock_fd is not None:
            with contextlib.suppress(Exception):
                os.close(lock_fd)
        with contextlib.suppress(Exception):
            STARTUP_WAKE_LOCK_PATH.unlink(missing_ok=True)


def _startup_notice_thread_entry(delay_seconds: int) -> None:
    try:
        time.sleep(max(0, int(delay_seconds)))
        _startup_notice_run()
    except Exception as exc:
        audit('startup_wake_notice_failed', {'error': str(exc)[:200]})


def _snowluma_system_join_rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    data = body.get('data') if isinstance(body, dict) else {}
    if not isinstance(data, dict):
        return []
    rows = data.get('join_requests') or data.get('JoinRequest') or []
    return [row for row in list(rows or []) if isinstance(row, dict)]


def _system_join_request_to_event(row: dict[str, Any]) -> dict[str, Any] | None:
    request_id = str(row.get('request_id') or row.get('flag') or '').strip()
    group_id = str(row.get('group_id') or '').strip()
    user_id = str(row.get('user_id') or row.get('requester_uin') or row.get('invitor_uin') or '').strip()
    comment = str(row.get('comment') or row.get('answer') or row.get('message') or '').strip()
    if not request_id or not group_id or not user_id:
        return None
    return {
        'post_type': 'request',
        'request_type': 'group',
        'sub_type': 'add',
        'group_id': group_id,
        'user_id': user_id,
        'flag': request_id,
        'comment': comment,
        'message': comment,
    }


def _join_request_id_timestamp_seconds(flag: str) -> float:
    raw = str(flag or '').strip()
    if not raw.isdigit():
        return 0.0
    value = int(raw)
    if value >= 10**15:
        return value / 1_000_000.0
    if value >= 10**12:
        return value / 1_000.0
    if value >= 10**9:
        return float(value)
    return 0.0


def _join_request_system_row_stale(row: dict[str, Any], now_ts: float | None = None) -> bool:
    ts = _join_request_id_timestamp_seconds(str(row.get('request_id') or row.get('flag') or ''))
    if ts <= 0:
        return False
    return float(now_ts if now_ts is not None else time.time()) - ts > JOIN_REQ_SYSTEM_POLL_MAX_AGE_SECONDS


def _join_request_already_processed(flag: str) -> str:
    processed = _load_json(JOIN_REQ_PROCESSED_PATH, {})
    if not isinstance(processed, dict):
        return ''
    item = processed.get(str(flag or '').strip())
    if not isinstance(item, dict):
        return ''
    return str(item.get('status') or '').strip()


def _friend_request_event_from_payload(payload: dict[str, Any], source: str) -> dict[str, str] | None:
    flag = str(payload.get('flag') or payload.get('request_id') or '').strip()
    user_id = str(payload.get('user_id') or payload.get('requester_uin') or '').strip()
    verification = str(payload.get('comment') or payload.get('reason') or payload.get('answer') or payload.get('message') or '').strip()
    nickname = str(payload.get('nickname') or payload.get('requester_nick') or '').strip()
    if not flag:
        return None
    return {
        'flag': flag,
        'user_id': user_id,
        'verification': verification,
        'nickname': nickname,
        'source': source,
    }


def _approve_friend_request_event(event: dict[str, str], *, use_doubt_api: bool = False) -> dict[str, Any]:
    flag = str(event.get('flag') or '').strip()
    user_id = str(event.get('user_id') or '').strip()
    verification = str(event.get('verification') or '')
    source = str(event.get('source') or ('doubt_poll' if use_doubt_api else 'webhook'))
    audit('friend_request_auto_approve_started', {
        'source': source,
        'user_id': user_id,
        'flag': flag,
        'verification_preview': verification[:120],
        'verification_empty': not bool(verification),
    })
    if not flag:
        audit('friend_request_auto_approve_failed', {'source': source, 'user_id': user_id, 'reason': 'missing_flag'})
        return {'accepted': True, 'handled': True, 'status': 'failed', 'reason': 'missing_flag'}
    client = get_snowluma_client()
    if use_doubt_api:
        result = client.set_doubt_friends_add_request(flag, approve=True)
    else:
        result = client.set_friend_add_request(flag, approve=True, remark='')
    audit('friend_request_auto_approve_response', {
        'source': source,
        'user_id': user_id,
        'flag': flag,
        'ok': bool(result.get('ok')),
        'status_code': result.get('status_code'),
        'error': str(result.get('error') or '')[:160],
    })
    return {'accepted': True, 'handled': True, 'status': 'approved' if bool(result.get('ok')) else 'failed', 'result': result}


def _snowluma_doubt_friend_rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    data = body.get('data') if isinstance(body, dict) else []
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        rows = data.get('requests') or data.get('friend_requests') or data.get('items') or []
        return [row for row in list(rows or []) if isinstance(row, dict)]
    return []


def poll_snowluma_doubt_friend_requests_once() -> dict[str, Any]:
    client = get_snowluma_client()
    res = client.get_doubt_friends_add_request(count=20)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    if not bool(res.get('ok', False)):
        audit('friend_request_system_poll_failed', {'status_code': int(res.get('status_code') or 0), 'message': str(body.get('message') or body.get('wording') or '')[:160]})
        return {'ok': False, 'polled': 0, 'handled': 0, 'skipped': 0}

    handled = 0
    skipped = 0
    rows = _snowluma_doubt_friend_rows(body)
    for row in rows:
        event = _friend_request_event_from_payload(row, 'doubt_poll')
        if event is None:
            skipped += 1
            audit('friend_request_system_poll_row_skipped', {'reason': 'missing_flag', 'row_keys': sorted([str(k) for k in row.keys()])[:20]})
            continue
        _approve_friend_request_event(event, use_doubt_api=True)
        handled += 1
    if rows:
        audit('friend_request_system_poll_completed', {'row_count': len(rows), 'handled': handled, 'skipped': skipped})
    return {'ok': True, 'polled': len(rows), 'handled': handled, 'skipped': skipped}


def poll_snowluma_system_join_requests_once() -> dict[str, Any]:
    client = get_snowluma_client()
    res = client.call_background_api('get_group_system_msg', {}, timeout=12)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    if not bool(res.get('ok', False)):
        audit('join_request_system_poll_failed', {'status_code': int(res.get('status_code') or 0), 'message': str(body.get('message') or body.get('wording') or '')[:160]})
        return {'ok': False, 'polled': 0, 'handled': 0, 'skipped': 0}

    handled = 0
    skipped = 0
    saw_unchecked = False
    rows = _snowluma_system_join_rows(body)
    for row in rows:
        if bool(row.get('checked', False)):
            skipped += 1
            continue
        request_id = str(row.get('request_id') or row.get('flag') or '').strip()
        if _join_request_system_row_stale(row):
            skipped += 1
            audit('join_request_system_poll_row_skipped', {'reason': 'stale_request_id', 'flag': request_id, 'group_id': str(row.get('group_id') or ''), 'user_id': str(row.get('user_id') or row.get('requester_uin') or row.get('invitor_uin') or '')})
            continue
        existing_status = _join_request_already_processed(request_id)
        if existing_status:
            skipped += 1
            audit('join_request_system_poll_row_skipped', {'reason': 'already_processed', 'flag': request_id, 'existing_status': existing_status, 'group_id': str(row.get('group_id') or ''), 'user_id': str(row.get('user_id') or row.get('requester_uin') or row.get('invitor_uin') or '')})
            continue
        saw_unchecked = True
        event = _system_join_request_to_event(row)
        if event is None:
            skipped += 1
            audit('join_request_system_poll_row_skipped', {'reason': 'missing_required_fields', 'row_keys': sorted([str(k) for k in row.keys()])[:20]})
            continue
        group_id = str(event.get('group_id') or '')
        user_id = str(event.get('user_id') or '')
        flag = str(event.get('flag') or '')
        if not (is_feature_enabled(group_id, 'join_request_review') or is_feature_enabled(group_id, 'join_request_auto_approve')):
            skipped += 1
            audit('join_request_system_poll_group_disabled', {'group_id': group_id, 'user_id': user_id, 'flag': flag})
            continue
        audit('join_request_system_poll_dispatch_started', {'group_id': group_id, 'user_id': user_id, 'flag': flag})
        result = _join_workflows_group_add_request_decision(event)
        if result is None:
            audit('join_request_system_poll_plugin_unavailable', {'group_id': group_id, 'user_id': user_id, 'flag': flag})
            skipped += 1
            continue
        handled += 1
    if handled or saw_unchecked:
        audit('join_request_system_poll_completed', {'row_count': len(rows), 'handled': handled, 'skipped': skipped})
    return {'ok': True, 'polled': len(rows), 'handled': handled, 'skipped': skipped}


def _system_request_poll_loop() -> None:
    poll_join_next = False
    while not SYSTEM_REQUEST_POLL_STOP.is_set():
        result: dict[str, Any] = {'ok': False}
        kind = 'join' if poll_join_next else 'friend'
        try:
            if kind == 'join':
                cfg = (CFG.get('join_request_review') or {}) if isinstance(CFG, dict) else {}
                result = poll_snowluma_system_join_requests_once() if bool(cfg.get('enabled', False)) else {'ok': True, 'polled': 0, 'handled': 0}
            else:
                result = poll_snowluma_doubt_friend_requests_once()
        except Exception as exc:
            audit('system_request_poll_error', {'kind': kind, 'error': str(exc)[:200]})
        poll_join_next = not poll_join_next
        wait_seconds = SYSTEM_REQUEST_POLL_INTERVAL_SECONDS if bool(result.get('ok')) else SYSTEM_REQUEST_POLL_FAILURE_INTERVAL_SECONDS
        SYSTEM_REQUEST_POLL_STOP.wait(wait_seconds)


def _start_system_request_poll_thread() -> None:
    global SYSTEM_REQUEST_POLL_THREAD
    if SYSTEM_REQUEST_POLL_THREAD and SYSTEM_REQUEST_POLL_THREAD.is_alive():
        return
    SYSTEM_REQUEST_POLL_STOP.clear()
    SYSTEM_REQUEST_POLL_THREAD = threading.Thread(target=_system_request_poll_loop, name='system-request-poll', daemon=True)
    SYSTEM_REQUEST_POLL_THREAD.start()
    audit('system_request_poll_started', {
        'interval_seconds': SYSTEM_REQUEST_POLL_INTERVAL_SECONDS,
        'failure_interval_seconds': SYSTEM_REQUEST_POLL_FAILURE_INTERVAL_SECONDS,
        'mode': 'serialized_alternating',
    })


def audit(event_type: str, payload: dict[str, Any]) -> None:
    unified_audit(event_type, **payload)


def _load_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _append_join_history(payload: dict[str, Any]) -> None:
    JOIN_REQ_HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with JOIN_REQ_HISTORY_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(payload, ensure_ascii=False) + '\n')


def _join_cfg() -> dict[str, Any]:
    return (CFG.get('join_request') or {}) if isinstance(CFG, dict) else {}


def _is_join_feature_enabled(group_id: str) -> bool:
    cfg = _join_cfg()
    if not bool(cfg.get('enabled', False)):
        return False
    gid = str(group_id or '').strip()
    return is_feature_enabled(gid, 'join_request_auto_approve')


def parse_join_request_comment(text: str) -> dict[str, Any]:
    raw = str(text or '').strip()
    compact = raw.replace('｜', ' ').replace('|', ' ').replace('/', ' ').replace('-', ' ').replace('，', ' ').replace(',', ' ').replace('：', ' ')
    m = re.search(r'(?:^|\s)([A-Z]团|HHC总部|HHC|总部)(?:\s|$)', compact)
    division = str(m.group(1) if m else '').strip()
    if division in {'HHC', '总部'}:
        division = 'HHC总部'
    cands = _wotb_join_card_game_id_candidates(raw)
    gid = ''
    for c in cands:
        if len(c) >= 3 and re.fullmatch(r'[A-Za-z0-9_-]{3,32}', c or ''):
            gid = c
            break
    confidence = 'high' if division and gid else ('medium' if (division or gid) else 'low')
    reason = '' if division and gid else ('未识别到分团' if not division else '未识别到游戏ID')
    return {'division': division, 'game_id': gid, 'modifier': '', 'confidence': confidence, 'reason': reason}


def extract_game_id_candidates_from_join_answer(text: str) -> dict[str, Any]:
    raw = str(text or '').strip()
    compact = re.sub(r'[，,。；;：:|｜/\\]+', ' ', raw)
    compact = re.sub(r'\s+', ' ', compact).strip()
    hint = ''
    m_hint = re.search(r'(HHC[-_ ]?[A-Z]|HHV[-_ ]?[A-Z]|[A-Z]团|HHC总部|总部|[A-Z])', compact, flags=re.I)
    if m_hint:
        hint = str(m_hint.group(1) or '').strip()
    tokens = re.findall(r'[A-Za-z0-9_-]{3,32}', raw)
    stop = {'HHC', 'HHV', 'ASIA', 'EU', 'NA', 'RU', 'LV100', 'GROUP', 'CLAN'}
    cands: list[str] = []
    for t in tokens:
        u = t.upper()
        if u in stop:
            continue
        if re.fullmatch(r'\d{1,3}', t):
            continue
        if u.startswith('HHC-') or u.startswith('HHV-'):
            continue
        if t not in cands:
            cands.append(t)
    return {'division_hint': hint, 'game_id_candidates': cands}


def _join_wotb_identity_cfg() -> tuple[set[str], dict[str, str]]:
    cfg = (CFG.get('wotb_identity') or {}) if isinstance(CFG, dict) else {}
    managed = {str(x).strip().upper() for x in list(cfg.get('managed_clan_tags', []) or []) if str(x).strip()}
    mapping: dict[str, str] = {}
    div_map = cfg.get('division_clan_map', {}) if isinstance(cfg.get('division_clan_map'), dict) else {}
    for div, clans in div_map.items():
        for c in list(clans or []):
            ctag = str(c or '').strip().upper()
            if ctag:
                mapping[ctag] = str(div or '').strip()
    return managed, mapping


def _division_from_hint_or_clan(hint: str, clan_tag: str) -> str:
    h = str(hint or '').strip().upper().replace('_', '-').replace(' ', '')
    c = str(clan_tag or '').strip().upper()
    _, map_tag_div = _join_wotb_identity_cfg()
    if c and c in map_tag_div:
        return map_tag_div[c]
    if h in {'V', 'V团', 'HHC-V', 'HHV-V'}:
        return 'V团'
    if h in {'B', 'B团', 'HHC-B'}:
        return 'B团'
    if h in {'K', 'K团', 'HHC-K'}:
        return 'K团'
    if h in {'A', 'A团', 'HHC-A'}:
        return 'A团'
    if h in {'C', 'C团', 'HHC-C'}:
        return 'C团'
    if h in {'L', 'L团', 'HHC-L'}:
        return 'L团'
    if h in {'M', 'M团', 'HHC-M', 'HHC'}:
        return 'M团'
    if h in {'总部', 'HHC总部'}:
        return 'HHC总部'
    return ''


def _snowluma_api_call(path: str, payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    client = get_snowluma_client()
    res = client.call_api(path, payload, timeout=12)
    return bool(res.get('ok')), {'status_code': int(res.get('status_code') or 0), 'body': res.get('body') if isinstance(res.get('body'), dict) else {}}


def is_snowluma_success(response_json: dict[str, Any] | None, http_status: int) -> bool:
    body = response_json if isinstance(response_json, dict) else {}
    if int(http_status or 0) < 200 or int(http_status or 0) >= 300:
        return False
    if 'error' in body and body.get('error') not in (None, '', {}):
        return False
    retcode = body.get('retcode', None)
    if retcode is not None:
        try:
            if int(retcode) == 0:
                return True
            return False
        except Exception:
            pass
    status = str(body.get('status', '') or '').strip().lower()
    if status in {'ok', 'success'}:
        return True
    if status in {'failed', 'error'}:
        return False
    message = str(body.get('message', '') or '').strip().lower()
    wording = str(body.get('wording', '') or '').strip().lower()
    fail_words = ('failed', 'error', '权限', 'forbidden', 'not found', 'invalid', '失败', '拒绝')
    if any(w in message for w in fail_words) or any(w in wording for w in fail_words):
        return False
    if message == '' or wording == '':
        return True
    if body.get('data', '__missing__') is None and 'error' not in body:
        return True
    return False


def _extract_textual_bot_mention(content: str) -> tuple[bool, str, str, str]:
    # Delegate to a dependency-light helper module so we can unit-test mention parsing
    # without importing the whole FastAPI runtime.
    from app.mention_parse import extract_textual_bot_mention

    return extract_textual_bot_mention(content)



def _message_has_bot_mention(raw_text: str, clean_content: str, message_segments: list[dict] | None, self_id: str) -> bool:
    sid = str(self_id or '').strip()
    for seg in message_segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        if sid and str(data.get('qq') or '').strip() == sid:
            return True
    for text in (raw_text, clean_content):
        value = str(text or '')
        if not value:
            continue
        try:
            hit, _, _, _ = _extract_textual_bot_mention(value)
            if hit:
                return True
        except Exception:
            pass
        if re.search(r'@\s*alyx\b', value, flags=re.I):
            return True
    return False


def _extract_reply_segment_id(message_segments: list[dict] | None) -> str:
    for seg in message_segments or []:
        if not isinstance(seg, dict) or str(seg.get('type') or '') != 'reply':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        reply_id = str(data.get('id') or data.get('message_id') or '').strip()
        if reply_id:
            return reply_id
    return ''




def _message_replies_to_bot(message_segments: list[dict] | None, self_id: str) -> tuple[bool, dict[str, Any]]:
    reply_id = _extract_reply_segment_id(message_segments)
    if not reply_id or not re.fullmatch(r'-?\d+', reply_id):
        return False, {}
    info: dict[str, Any] = {'quote_message_id': reply_id}
    try:
        result = get_snowluma_client().get_msg(reply_id)
    except Exception as exc:
        info.update({'ok': False, 'error_type': exc.__class__.__name__, 'error': str(exc)[:200]})
        return False, info
    # Snowluma OneBot responses are normally wrapped as ``body.data``.  The
    # Snowluma/recorded replay path can expose the same object directly as
    # ``body`` or ``result.data``; normalize those transport envelopes here so
    # reply-trigger routing does not depend on the adapter's response wrapper.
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
    sid = str(self_id or '').strip()
    return bool(quoted_user_id and (quoted_user_id == sid or is_bot_user_id(quoted_user_id))), info


QQ_STICKER_SEGMENT_TYPES = {'face', 'mface', 'marketface', 'market_face'}
QQ_IMAGE_PLACEHOLDER_TEXTS = {'[图片]', '[CQ:image]', '【图片】', '图片'}


def _has_sticker_segment(message_segments: list[dict] | None) -> bool:
    for seg in message_segments or []:
        if not isinstance(seg, dict):
            continue
        if str(seg.get('type') or '').strip().lower() in QQ_STICKER_SEGMENT_TYPES:
            return True
    return False


def _group_image_reference_text(image_sources: list[dict] | None, *, message_id: str = '') -> str:
    refs: list[str] = []
    sources = [item for item in list(image_sources or []) if isinstance(item, dict) and str(item.get('path') or '').strip()]
    for idx, item in enumerate(sources, start=1):
        label = '图片' if len(sources) == 1 else f'图片{idx}'
        image_index = int(item.get('index') or (idx - 1) or 0)
        mid = str(message_id or '').strip()
        ref = f'qq_image:{mid}:{image_index}' if mid else f'qq_image:{image_index}'
        refs.append(f'{label}:[media_ref={ref}]')
    return ' '.join(refs)


def _group_context_text_for_message(text: str, message_segments: list[dict] | None, self_id: str, *, image_sources: list[dict] | None = None, include_stickers: bool = False, message_id: str = '') -> str:
    clean = render_text_preserving_context_mentions(text, message_segments, self_id)
    if clean in QQ_IMAGE_PLACEHOLDER_TEXTS:
        clean = ''
    if include_stickers and _has_sticker_segment(message_segments):
        clean = (clean + ' {sticker}').strip()
    image_refs = _group_image_reference_text(image_sources, message_id=message_id)
    if image_refs:
        clean = (clean + ' ' + image_refs).strip()
    return re.sub(r'\s+', ' ', clean).strip()


def _has_sensitive_for_memory(text: str) -> bool:
    value = str(text or '').lower()
    words = ['token', 'password', '密码', 'cookie', 'auth-profile', '登录码', '2fa', '私钥']
    if any(w in value for w in words):
        return True
    if re.search(r'[A-Za-z0-9+/]{80,}={0,2}', str(text or '')):
        return True
    return False


def _proactive_group_batch_record(group_id: str, user_id: str, message_id: str, text: str, source_facts: list[dict]) -> None:
    routed = _dispatch_named_plugin('proactive', '', {
        '_qqa_internal_operation': 'proactive.group_batch_record.v1',
        '_qqa_internal_payload': {
            'record': {
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'message_id': str(message_id or ''),
                'text': str(text or ''),
                'source_facts': source_facts,
            },
        },
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if not isinstance(decision, dict):
        return
    error = decision.get('error')
    if str(decision.get('outcome') or '') != 'failed' or not isinstance(error, str) or not error.strip():
        return
    raise RuntimeError(error.strip()[:200])


def _proactive_inbound_activity_record(route_scene: str, group_id: str, user_id: str, message_id: str, text: str) -> None:
    routed = _dispatch_named_plugin('proactive', '', {
        '_qqa_internal_operation': 'proactive.inbound_activity_record.v1',
        '_qqa_internal_payload': {
            'activity': {
                'route_scene': str(route_scene or ''),
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'message_id': str(message_id or ''),
                'text': str(text or ''),
            },
        },
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if not isinstance(decision, dict):
        raise RuntimeError('proactive_plugin_unavailable')
    if decision == {'outcome': 'recorded'}:
        return
    error = decision.get('error')
    if str(decision.get('outcome') or '') == 'failed' and isinstance(error, str) and error.strip():
        raise RuntimeError(error.strip()[:200])
    raise RuntimeError('proactive_plugin_unavailable')


def _wotb_news_watcher_start() -> None:
    routed = _dispatch_named_plugin('wotb', '', {'_qqa_internal_operation': 'wotb.news_watcher_start.v1'})
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if not isinstance(decision, dict):
        return
    error = decision.get('error')
    if decision.get('outcome') == 'failed' and isinstance(error, str) and error.strip():
        raise RuntimeError(error.strip()[:200])


def _wotb_news_watcher_stop() -> None:
    routed = _dispatch_named_plugin('wotb', '', {'_qqa_internal_operation': 'wotb.news_watcher_stop.v1'})
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if not isinstance(decision, dict):
        return
    error = decision.get('error')
    if decision.get('outcome') == 'failed' and isinstance(error, str) and error.strip():
        raise RuntimeError(error.strip()[:200])


def _weekly_lifecycle_start() -> dict[str, Any]:
    routed = _dispatch_named_plugin('weekly_legion_report', '', {
        '_qqa_internal_operation': 'weekly_legion_report.lifecycle_start.v1',
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    result = decision.get('result') if isinstance(decision, dict) and decision.get('outcome') == 'started' else None
    if isinstance(result, dict):
        return result
    error = decision.get('error') if isinstance(decision, dict) else None
    if isinstance(error, str) and error.strip() and decision.get('outcome') == 'failed':
        raise RuntimeError(error.strip()[:240])
    raise RuntimeError('weekly_legion_report_plugin_unavailable')


def _weekly_lifecycle_stop() -> None:
    routed = _dispatch_named_plugin('weekly_legion_report', '', {
        '_qqa_internal_operation': 'weekly_legion_report.lifecycle_stop.v1',
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if decision == {'outcome': 'stopped'}:
        return
    error = decision.get('error') if isinstance(decision, dict) else None
    if isinstance(error, str) and error.strip() and decision.get('outcome') == 'failed':
        raise RuntimeError(error.strip()[:240])


def _proactive_lifecycle_start() -> None:
    routed = _dispatch_named_plugin('proactive', '', {'_qqa_internal_operation': 'proactive.lifecycle_start.v1'})
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if decision == {'outcome': 'started'}:
        return
    if not isinstance(decision, dict):
        raise RuntimeError('proactive_plugin_unavailable')
    error = decision.get('error') if isinstance(decision, dict) else None
    if str(decision.get('outcome') or '') == 'failed' and isinstance(error, str) and error.strip():
        raise RuntimeError(error.strip()[:200])
    raise RuntimeError('proactive_plugin_unavailable')


def _proactive_lifecycle_stop() -> bool:
    routed = _dispatch_named_plugin('proactive', '', {'_qqa_internal_operation': 'proactive.lifecycle_stop.v1'})
    decision = routed.get('decision') if isinstance(routed, dict) else None
    if decision == {'outcome': 'stopped'}:
        return True
    if not isinstance(decision, dict):
        return False
    error = decision.get('error') if isinstance(decision, dict) else None
    if str(decision.get('outcome') or '') == 'failed' and isinstance(error, str) and error.strip():
        raise RuntimeError(error.strip()[:200])
    return False


def _capture_group_memory(group_id: str, user_id: str, message_id: str, raw_text: str, message_segments: list[dict] | None, self_id: str, *, sender_card: str = '', display_name: str = '', nickname: str = '', media: dict | None = None) -> bool:
    image_sources, image_audit = _prepare_image_tool_sources(media, message_segments, message_id, image_context='group_context_memory')
    if image_audit:
        audit('group_memory_image_sources_collected', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'image_source_count': len(image_sources),
            'items': image_audit[:4],
        })
    clean = _group_context_text_for_message(raw_text, message_segments, self_id, image_sources=image_sources, include_stickers=False, message_id=str(message_id or ''))
    recent_text = _group_context_text_for_message(raw_text, message_segments, self_id, image_sources=image_sources, include_stickers=True, message_id=str(message_id or ''))
    audit('group_memory_capture_started', {
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': str(message_id or ''),
        'clean_chars': len(recent_text),
        'source': 'group_observed_chat',
        'preview': recent_text[:80],
    })
    if not recent_text:
        audit('group_memory_capture_skipped_empty', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'clean_chars': 0,
            'source': 'group_observed_chat',
        })
        return False
    if _has_sensitive_for_memory(recent_text):
        audit('group_memory_capture_skipped_sensitive', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'clean_chars': len(recent_text),
            'source': 'group_observed_chat',
        })
        return False
    try:
        record_group_recent_context(str(group_id or ''), str(user_id or ''), role='user', text=recent_text, message_id=str(message_id or ''), source_facts=image_sources)
        forward_ids = [
            *snowluma_forward_records.extract_forward_segment_ids(message_segments),
            *snowluma_forward_records.extract_forward_ids_from_text(raw_text),
        ]
        if forward_ids:
            record_forward_incident(
                user_id=user_id,
                group_id=group_id,
                message_id=message_id,
                text=recent_text,
                forward_ids=forward_ids,
            )
        # The batch stream is downstream of the canonical safely-recorded capture,
        # so ordinary, plugin-handled, @, image, and sticker ingress share one hook.
        _proactive_group_batch_record(group_id, user_id, message_id, recent_text, image_sources)
        audit('group_recent_context_capture_written', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'clean_chars': len(recent_text),
            'source': 'group_observed_chat',
        })
    except Exception as exc:
        audit('group_recent_context_capture_failed', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'clean_chars': len(recent_text),
            'source': 'group_observed_chat',
            'error': str(exc)[:300],
        })
    if len(clean) <= 4:
        audit('group_memory_capture_skipped_short', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'clean_chars': len(clean),
            'source': 'group_observed_chat',
        })
        return False
    wrote = append_group_memory(
        str(group_id or ''),
        str(user_id or ''),
        clean,
        sender_card=str(sender_card or ''),
        display_name=str(display_name or ''),
        nickname=str(nickname or ''),
        source='group_observed_chat',
        confidence=0.60,
        message_id=str(message_id or '').strip(),
    )
    if wrote:
        audit('group_memory_capture_written', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'clean_chars': len(clean),
            'source': 'group_observed_chat',
        })
    else:
        audit('group_memory_capture_not_written', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'clean_chars': len(clean),
            'source': 'group_observed_chat',
        })
    return bool(wrote)


def _snowluma_raw_message_id(envelope: dict[str, Any]) -> str:
    metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), dict) else {}
    return prompt_message_id(metadata.get('raw_message_id'))


def _cleanup_join_state() -> None:
    now = time.time()
    processed = _load_json(JOIN_REQ_PROCESSED_PATH, {})
    if isinstance(processed, dict):
        for k, v in list(processed.items()):
            ts = str((v or {}).get('approved_at') or (v or {}).get('at') or '')
            try:
                t = datetime.fromisoformat(ts).timestamp()
            except Exception:
                t = now
            if now - t > 30 * 86400:
                processed.pop(k, None)
        _save_json(JOIN_REQ_PROCESSED_PATH, processed)
    pending = _load_json(JOIN_REQ_PENDING_CARD_PATH, {})
    if isinstance(pending, dict):
        for k, v in list(pending.items()):
            if (v or {}).get('expires_at') is not None:
                try:
                    exp = float((v or {}).get('expires_at'))
                except Exception:
                    exp = now
                if now > exp:
                    pending.pop(k, None)
                    continue
            ts = str((v or {}).get('created_at') or '')
            try:
                t = datetime.fromisoformat(ts).timestamp()
            except Exception:
                t = now
            if now - t > 86400:
                pending.pop(k, None)
        _save_json(JOIN_REQ_PENDING_CARD_PATH, pending)


def admin_token() -> str:
    admin = CFG.get('admin', {}) or {}
    env_name = str(admin.get('auth_token_env', 'QQAGENT_ADMIN_TOKEN'))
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
    header_token = request.headers.get('X-QQAgent-Admin-Token', '') or request.headers.get('X-Admin-Token', '')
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
        'media_first': str(handler_name or '') == 'ironblood_farm',
        '_ingress_started_at': float(ingress_started_at or 0.0),
        '_handler_elapsed_ms': int(local.get('_handler_elapsed_ms') or 0) if isinstance(local, dict) else 0,
    }
    metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), dict) else {}
    transport = str(metadata.get('transport') or 'snowluma').strip().lower()
    if transport not in {'snowluma', 'qqbot'}:
        transport = 'snowluma'
    if metadata.get('snowluma_account_generation') is not None:
        context['snowluma_account_generation'] = int(metadata.get('snowluma_account_generation') or 0)
    context['transport'] = transport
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
    quote_message_id = _snowluma_raw_message_id(envelope)
    context = {
        'inbound_message_id': inbound_message_id,
        'quote_message_id': quote_message_id,
        'sender_user_id': str(user_id or ''),
        'display_name': str(display_name or ''),
        'sender_card': str(sender_card or ''),
        'nickname': str(nickname or ''),
        'observed_reply_delivery': 'snowluma_quote_no_at',
        'source': str(source or ''),
        '_ingress_started_at': float(ingress_started_at or 0.0),
    }
    metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), dict) else {}
    transport = str(metadata.get('transport') or 'snowluma').strip().lower()
    if transport not in {'snowluma', 'qqbot'}:
        transport = 'snowluma'
    if metadata.get('snowluma_account_generation') is not None:
        context['snowluma_account_generation'] = int(metadata.get('snowluma_account_generation') or 0)
    context['transport'] = transport
    return context


def _runtime_from_events(audit_events: list[dict], scene: str, dry_run: bool) -> dict[str, Any]:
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
        et = event.get('event_type')
        payload = event.get('payload', {}) if isinstance(event.get('payload'), dict) else {}
        if et == 'pdf_context_injected':
            runtime['route_type'] = 'skill'
            runtime['skill'] = 'pdf_reader'
        elif et == 'weekly_report_rate_limit_bypassed':
            runtime['route_type'] = 'skill'
            runtime['skill'] = 'weekly_legion_report'
        elif et == 'defer_decision':
            runtime['cache_hit'] = None
            runtime['cache'] = 'disabled'
            runtime['route_type'] = str(payload.get('defer_task_type', runtime['route_type']) or runtime['route_type'])
        elif et == 'backend_selected':
            runtime['backend_used'] = str(payload.get('mode', '') or runtime['backend_used'] or '')
            runtime['fallback_to_cli'] = bool(payload.get('fallback_to_cli_enabled', False))
        elif et == 'backend_used':
            runtime['backend_used'] = str(payload.get('backend_used', '') or runtime['backend_used'] or '')
            runtime['fallback_used'] = bool(payload.get('fallback_used', False))
        elif et == 'persistent_success':
            runtime['backend_used'] = str(payload.get('backend_used', '') or runtime['backend_used'] or 'persistent_session')
            runtime['fallback_used'] = bool(payload.get('fallback_used', False))
        elif et == 'manager_tool_observation':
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


def _qqma_direct_reply_payload(audit_events: list[dict]) -> dict[str, Any]:
    for event in audit_events or []:
        if isinstance(event, dict) and event.get('event_type') == 'qqma_direct_reply_ready':
            payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
            return payload
    return {}


def _events_mark_qqma_direct_reply(audit_events: list[dict]) -> bool:
    return bool(_qqma_direct_reply_payload(audit_events))


def _qqma_direct_reply_user_id(audit_events: list[dict]) -> str:
    payload = _qqma_direct_reply_payload(audit_events)
    return str(payload.get('reply_user_id') or '').strip()


def _skill_reply_delivery_payload(audit_events: list[dict]) -> dict[str, Any]:
    for event in audit_events or []:
        if isinstance(event, dict) and event.get('event_type') == 'skill_reply_delivery':
            payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
            return payload
    return {}


def _private_main_menu_proactive_job(audit_events: list[dict]) -> dict[str, Any]:
    for event in audit_events or []:
        if not isinstance(event, dict) or event.get('event_type') != 'private_main_menu_proactive_qqma_deferred':
            continue
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        job_id = str(payload.get('job_id') or '').strip()
        if job_id:
            return {'job_id': job_id, 'owns_job': bool(payload.get('owns_job'))}
    return {}


def _outbound_result_confirms_delivery(result: dict[str, Any]) -> bool:
    return (
        bool(result.get('success'))
        and not bool(result.get('skipped'))
        and str(result.get('reason') or '') != 'duplicate_suppressed'
    )


def _tail_runtime_from_log() -> dict[str, Any]:
    runtime = {}
    if not QQ_LOG_PATH.exists():
        return runtime
    for line in reversed(QQ_LOG_PATH.read_text(encoding='utf-8', errors='ignore').splitlines()[-120:]):
        try:
            entry = json.loads(line)
        except Exception:
            continue
        et = entry.get('event_type')
        payload = entry.get('payload', {}) if isinstance(entry.get('payload'), dict) else {}
        if et == 'persistent_success' and 'backend_used' not in runtime:
            runtime['backend_used'] = payload.get('backend_used') or 'persistent_session'
            runtime['fallback_used'] = bool(payload.get('fallback_used', False))
        elif et == 'backend_selected' and 'fallback_to_cli' not in runtime:
            runtime['fallback_to_cli'] = bool(payload.get('fallback_to_cli_enabled', False))
            runtime.setdefault('backend_used', payload.get('mode'))
        if {'backend_used', 'fallback_to_cli', 'fallback_used'} <= set(runtime.keys()):
            break
    return runtime


def _process_snowluma_message_async(envelope: dict[str, Any], body: dict[str, Any], allow_debug_skip_rate_limit: bool, raw_text: str, clean_content: str, message_segments: list[dict], scene: str, user_id: str, group_id: str, display_name: str, sender_card: str, nickname: str, sender_title: str, sender_role: str, ingress_started_at: float, observed_non_at: bool = False, reply_to_bot_mention: bool = False) -> None:
    metadata = envelope.get('metadata', {}) if isinstance(envelope.get('metadata'), dict) else {}
    inbound_message_id = str(envelope.get('message_id', '') or '')
    audit('perf_marker', {'stage': 'snowluma_in', 'message_id': inbound_message_id, 'elapsed_ms': int((time.time() - ingress_started_at) * 1000), 'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or '')})
    if observed_non_at and not _mark_qqma_message_executing_once(inbound_message_id, group_id=group_id, user_id=user_id, reason='observed_non_at'):
        audit('perf_marker', {'stage': 'qqma_duplicate_suppressed', 'message_id': inbound_message_id, 'elapsed_ms': int((time.time() - ingress_started_at) * 1000), 'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or '')})
        return
    reply, audit_events = handle_message(
        scene,
        user_id,
        group_id,
        clean_content,
        inbound_message_id,
        '',
        False,
        False,
        display_name=display_name,
        raw_text=raw_text,
        sender_card=sender_card,
        nickname=nickname,
        sender_title=sender_title,
        sender_role=sender_role,
        media=envelope.get('media') if isinstance(envelope.get('media'), dict) else {},
        message_segments=message_segments,
        timestamp=str(envelope.get('timestamp', '') or ''),
        debug_skip_rate_limit=allow_debug_skip_rate_limit,
        dry_run=staging_outbound_dry_run(),
        observed_non_at=observed_non_at,
        raw_message_id=str(metadata.get('raw_message_id') or ''),
        ingress_started_at=ingress_started_at,
        trusted_identity=bool(metadata.get('identity_trusted', False)),
        transport=str(metadata.get('transport') or 'snowluma'),
        reply_to_bot_mention=reply_to_bot_mention,
        account_id=str(((envelope.get('account_ref') or {}) if isinstance(envelope.get('account_ref'), dict) else {}).get('account_id') or metadata.get('account_id') or metadata.get('native_account_id') or ''),
    )
    audit('perf_marker', {'stage': 'router_done', 'message_id': inbound_message_id, 'elapsed_ms': int((time.time() - ingress_started_at) * 1000), 'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or '')})
    for event in audit_events:
        if isinstance(event, dict) and 'event_type' in event:
            audit(event.get('event_type', 'unknown'), event.get('payload', {}))
    proactive_job = _private_main_menu_proactive_job(audit_events)
    proactive_job_id = str(proactive_job.get('job_id') or '')
    proactive_job_owner = bool(proactive_job.get('owns_job'))
    normalized_reply = normalize_outbound_reply(reply)
    if bool(normalized_reply.get('no_reply', False)):
        if proactive_job_id:
            complete_private_main_menu_proactive_qqma(
                proactive_job_id, menu_sent=False, owns_job=proactive_job_owner
            )
        audit('no_reply_suppressed', {'scene': scene, 'user_id': user_id, 'group_id': group_id, 'message_id': inbound_message_id, 'reason': 'normalized_no_reply'})
        return
    raw_reply = str(normalized_reply.get('reply', '') or '').strip()
    if not raw_reply:
        if proactive_job_id:
            complete_private_main_menu_proactive_qqma(
                proactive_job_id, menu_sent=False, owns_job=proactive_job_owner
            )
        audit('no_reply_suppressed', {'scene': scene, 'user_id': user_id, 'group_id': group_id, 'message_id': inbound_message_id, 'reason': 'empty_normalized_reply'})
        return
    inbound_transport = str(metadata.get('transport') or 'snowluma').strip().lower()
    if inbound_transport not in {'snowluma', 'qqbot'}:
        inbound_transport = 'snowluma'
    final_reply = _format_group_reply(raw_reply, user_id, scene, display_name, group_id=group_id, transport=inbound_transport).strip() or '这个我现在不太确定喵。'
    outbound_target_id = str(group_id or user_id)
    runtime = _runtime_from_events(audit_events, scene, staging_outbound_dry_run())
    runtime['debug_skip_rate_limit_used'] = bool(allow_debug_skip_rate_limit)
    qqma_direct_reply = _events_mark_qqma_direct_reply(audit_events)
    qqma_direct_reply_user_id = _qqma_direct_reply_user_id(audit_events)
    skill_reply_delivery = _skill_reply_delivery_payload(audit_events)
    segments_to_send = [final_reply]
    sent = []
    for idx, segment in enumerate(segments_to_send):
        quoted_message_id = '' if scene == 'group' else str(envelope.get('quoted_message_id') or (metadata.get('raw_message_id') or ''))
        allow_send, dedupe_key = _should_send_outbound_once(scene, outbound_target_id, inbound_message_id, quoted_message_id, str(segment or ''))
        if not allow_send:
            audit('outbound_dedupe_skipped', {
                'scene': scene,
                'target_id': outbound_target_id,
                'inbound_message_id': inbound_message_id,
                'quoted_message_id': quoted_message_id,
                'dedupe_key': dedupe_key,
                'reply_preview': str(segment or '')[:120],
            })
            sent.append({'suppressed': True, 'reason': 'outbound_dedupe', 'dedupe_key': dedupe_key})
            continue
        envelope_out = {
            'message_id': f"reply-{int(time.time())}-{idx+1}",
            'direction': 'outbound',
            'channel': 'qq_group_default' if scene == 'group' else 'qq_friend_default',
            'target': {'system': 'snowluma', 'route_key': 'qq_group_default' if scene == 'group' else 'qq_friend_default'},
            'conversation_ref': {'id': outbound_target_id},
            'content_type': 'text',
            'content': {'text': str(segment or '')},
            'timestamp': envelope.get('timestamp'),
            'source': {'system': 'openclaw', 'adapter': 'qqagent_unified'},
            'user_ref': {'id': user_id, 'display_name': display_name},
            'metadata': ({'quoted_message_id': quoted_message_id} if quoted_message_id else {}),
        }
        if staging_outbound_dry_run():
            would_send_payload = snowluma_adapter.to_snowluma_payload(envelope_out, {'snowluma': {'message_scene': 'group' if scene == 'group' else 'private'}})
            sent.append({'dry_run': True, 'would_send_payload': would_send_payload})
            audit('outbound_dry_run', {'message_id': envelope_out.get('message_id'), 'content_type': envelope_out.get('content_type'), 'channel': envelope_out.get('channel'), 'would_send_payload': would_send_payload, 'dedupe_key': dedupe_key})
        else:
            reply_context = {'inbound_message_id': inbound_message_id, 'sender_user_id': str(user_id or ''), 'display_name': str(display_name or ''), 'sender_card': str(sender_card or ''), 'nickname': str(nickname or ''), 'transport': inbound_transport}
            if metadata.get('snowluma_account_generation') is not None:
                reply_context['snowluma_account_generation'] = int(metadata.get('snowluma_account_generation') or 0)
            mention_user_ids = None
            mention_sender = False
            if qqma_direct_reply:
                reply_context['qqma_reply'] = True
                if qqma_direct_reply_user_id:
                    reply_context['qqma_reply_user_id'] = qqma_direct_reply_user_id
            if bool(skill_reply_delivery.get('suppress_quote')):
                reply_context['suppress_quote'] = True
            try:
                if scene == 'group':
                    result = send_group_reply(outbound_target_id, str(segment or ''), source='router_reply', context=reply_context, mention_user_ids=mention_user_ids, mention_sender=mention_sender)
                else:
                    result = send_private_reply(outbound_target_id, str(segment or ''), source='router_reply', context=reply_context)
            except Exception:
                if proactive_job_id:
                    release = complete_private_main_menu_proactive_qqma(
                        proactive_job_id, menu_sent=False, owns_job=proactive_job_owner
                    )
                    audit('private_main_menu_proactive_qqma_release_result', release)
                    proactive_job_id = ''
                raise
            audit('perf_marker', {'stage': 'outbound_send', 'message_id': inbound_message_id, 'elapsed_ms': int((time.time() - ingress_started_at) * 1000), 'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'status_code': result.get('status_code')})
            sent.append(result)
            if proactive_job_id:
                delivery_confirmed = _outbound_result_confirms_delivery(result)
                release = complete_private_main_menu_proactive_qqma(
                    proactive_job_id,
                    menu_sent=delivery_confirmed,
                    owns_job=proactive_job_owner,
                )
                audit('private_main_menu_proactive_qqma_release_result', release)
                proactive_job_id = ''
    if proactive_job_id:
        release = complete_private_main_menu_proactive_qqma(
            proactive_job_id, menu_sent=False, owns_job=proactive_job_owner
        )
        audit('private_main_menu_proactive_qqma_release_result', release)
    audit('unified_runtime_response', {'content': clean_content[:120], 'runtime': runtime, 'scene': scene})


def _process_snowluma_message_guarded(*args: Any, **kwargs: Any) -> None:
    envelope = args[0] if args and isinstance(args[0], dict) else {}
    try:
        _process_snowluma_message_async(*args, **kwargs)
    except Exception as exc:
        audit('snowluma_message_processing_failed', {
            'message_id': str(envelope.get('message_id', '') or ''),
            'group_id': str(((envelope.get('conversation_ref') or {}) if isinstance(envelope.get('conversation_ref'), dict) else {}).get('id') or ''),
            'user_id': str(((envelope.get('user_ref') or {}) if isinstance(envelope.get('user_ref'), dict) else {}).get('id') or ''),
            'exception_type': exc.__class__.__name__,
            'error_preview': str(exc)[:500],
        })


def _format_group_reply(reply: str, user_id: str, scene: str, display_name: str = '', *, group_id: str = '', transport: str = 'snowluma') -> str:
    text = str(reply or '').strip()
    if scene != 'group':
        return text
    if str(transport or '').strip().lower() == 'qqbot':
        # QQBot replies use the provider message id as the native reply target;
        # a legacy numeric @ prefix would be rendered as plain text.
        return text
    if re.match(r'^\s*(?:MEDIA|AUDIO)\s*:', text, flags=re.IGNORECASE):
        return text
    if has_qq_at(text):
        return text
    mention = str(user_id or '').strip()
    if not mention:
        return text
    if text.startswith(f'@{mention} '):
        return text
    return f'@{mention} {text}'


def _wotb_gate_for_non_at_injection_command(clean_content: str, context: dict[str, Any]) -> dict[str, Any] | None:
    group_id = str(context.get('group_id') or '').strip()
    if not group_id or not is_feature_enabled(group_id, 'chat_gate'):
        return None
    routed_classifier = _dispatch_named_plugin('niuniu', '', {
        '_qqa_internal_operation': 'niuniu.injection_command_classification.v1',
        '_qqa_internal_payload': {'text': str(clean_content or ''), 'context': dict(context)},
    })
    classifier_decision = routed_classifier.get('decision') if isinstance(routed_classifier, dict) else None
    if not isinstance(classifier_decision, dict) or classifier_decision.get('is_injection_command') is not True:
        return None
    try:
        routed = _dispatch_named_plugin('wotb', '', {'_qqa_internal_operation': 'wotb.chat_gate_identity_check.v1', '_qqa_internal_payload': {'context': dict(context), 'content': str(clean_content or '')}})
        decision = routed.get('decision') if isinstance(routed, dict) else None
        if isinstance(decision, dict) and decision.get('outcome') == 'failed':
            raise RuntimeError(str(decision.get('error') or 'wotb_gate_failed'))
        gate = decision.get('gate') if isinstance(decision, dict) else None
        if not isinstance(gate, dict) or not isinstance(gate.get('allowed'), bool):
            audit('wotb_service_unavailable_gate_closed', {'group_id': group_id, 'user_id': str(context.get('user_id') or '')})
            return {'handled': True, 'reply': '身份验证服务暂不可用，请稍后再试。', 'reason': 'wotb_service_unavailable_gate_closed'}
    except Exception as exc:
        payload = {'group_id': group_id, 'user_id': str(context.get('user_id') or ''), 'message_id': str(context.get('message_id') or ''), 'error_type': exc.__class__.__name__, 'error': str(exc)[:300]}
        # Keep the legacy failure audit while recording that enforcement denied the route.
        audit('wotb_chat_gate_before_non_at_injection_failed', payload)
        audit('wotb_service_error_gate_closed', payload)
        return {'handled': True, 'reply': '身份验证服务暂不可用，请稍后再试。', 'reason': 'wotb_service_error_gate_closed'}
    if gate.get('allowed') is not True:
        return {'handled': True, 'reply': str(gate.get('reply') or ''), 'reason': 'wotb_chat_gate_before_non_at_injection'}
    return {'handled': False, 'reason': 'wotb_chat_gate_before_non_at_injection'}


def _guess_task_type(content: str) -> str:
    text = str(content or '')
    if any(x in text for x in ['路线', '怎么走', '公交', '地铁', '火车', '换乘', 'Bühl', 'Karlsruhe']):
        return 'route'
    if any(x in text for x in ['最近', '最新', '电影', '新闻', '上映', '查一下', '搜一下', '联网']):
        return 'search'
    if any(x in text for x in ['解释', '是什么', '什么意思', '区别', '为什么']):
        return 'explain'
    if any(x in text for x in ['分析', '建议', '怎么看']):
        return 'analysis'
    if any(x in text for x in ['你是谁', '你叫什么', '你记得我吗', '关系']):
        return 'persona'
    return 'chat'


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def _normalize_dedupe_content(reply_text: str) -> str:
    return ' '.join(str(reply_text or '').split())


def _outbound_dedupe_key(scene: str, target_id: str, quoted_message_id: str, reply_text: str) -> str:
    raw = json.dumps({
        'scene': scene,
        'target_id': str(target_id or ''),
        'quoted_message_id': str(quoted_message_id or ''),
        'reply_text': _normalize_dedupe_content(reply_text),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _should_send_outbound_once(scene: str, target_id: str, inbound_message_id: str, quoted_message_id: str, reply_text: str, ttl_seconds: int = OUTBOUND_DEDUPE_TTL_SECONDS) -> tuple[bool, str]:
    key = _outbound_dedupe_key(scene, target_id, quoted_message_id, reply_text)
    return True, key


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
    mirror_cfg = (CFG.get('qqma_session_mirror', {}) or {}) if isinstance(CFG, dict) else {}
    persistent_cfg = (CFG.get('persistent_backend', {}) or {}) if isinstance(CFG, dict) else {}
    mirror_status = qqma_mirror_listener_status()
    if bool(mirror_cfg.get('enabled', True)) and not bool(mirror_status.get('alive')):
        mirror_status = ensure_qqma_mirror_listener(
            worker_url=str(mirror_cfg.get('worker_url') or persistent_cfg.get('worker_url') or 'http://127.0.0.1:18916'),
            interval_seconds=float(mirror_cfg.get('interval_seconds', 2.0) or 2.0),
            dry_run=bool(mirror_cfg.get('dry_run', False) or staging_outbound_dry_run()),
            max_workers=int(mirror_cfg.get('max_workers') or 1),
        ).get('after', mirror_status)
    arsenal_lifecycle = _arsenal_lifecycle_status_for_health()
    return {
        'status': 'ok',
        'service': 'qqagent-unified',
        'qqma_mirror_listener': mirror_status,
        'arsenal_session_lifecycle': arsenal_lifecycle['arsenal_session_lifecycle'],
        'qqma_recharge_session_lifecycle': arsenal_lifecycle['qqma_recharge_session_lifecycle'],
    }


@app.get('/static/weekly_reports/{file_path:path}')
async def static_weekly_report(file_path: str):
    try:
        candidate = (WEEKLY_REPORTS_DIR / str(file_path or '')).resolve()
        candidate.relative_to(WEEKLY_REPORTS_DIR)
        if not candidate.exists() or not candidate.is_file():
            raise HTTPException(status_code=404, detail='not_found')
        return FileResponse(candidate)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=403, detail='forbidden')


SYSTEM_NOTICE_TYPES_IGNORED_FOR_CHAT = {
    'essence',
    'group_upload',
    'group_admin',
    'group_decrease',
    'group_ban',
    'friend_add',
    'group_msg_emoji_like',
    'group_recall',
    'friend_recall',
    'offline_file',
    'client_status',
}
SYSTEM_NOTIFY_SUBTYPES_IGNORED_FOR_CHAT = {
    'poke',
    'honor',
    'lucky_king',
    'title',
    'profile_like',
    'input_status',
}
SYSTEM_META_EVENT_TYPES_IGNORED_FOR_CHAT = {'heartbeat', 'lifecycle'}
SYSTEM_NOTICE_HINT_KEYS = (
    'notice_type',
    'request_type',
    'meta_event_type',
    'message_sent_type',
    'operator_id',
    'target_id',
    'sub_type',
)


def _is_system_event_ignored_for_chat(body: dict[str, Any]) -> tuple[bool, str]:
    post_type = str(body.get('post_type', '') or '').strip()
    notice_type = str(body.get('notice_type', '') or '').strip()
    sub_type = str(body.get('sub_type', '') or '').strip()
    meta_event_type = str(body.get('meta_event_type', '') or '').strip()
    if post_type == 'message':
        return False, ''
    if post_type == 'message_sent' or str(body.get('message_sent_type', '') or '') == 'self':
        return True, 'self_sent'
    if post_type == 'meta_event':
        return True, f'meta_event:{meta_event_type or "unknown"}'
    if post_type == 'notice':
        if notice_type == 'group_increase':
            return False, ''
        if notice_type in SYSTEM_NOTICE_TYPES_IGNORED_FOR_CHAT:
            return True, f'notice:{notice_type}'
        if notice_type == 'notify' or sub_type in SYSTEM_NOTIFY_SUBTYPES_IGNORED_FOR_CHAT:
            return True, f'notice:{notice_type or "notify"}:{sub_type or "unknown"}'
        return True, f'notice:{notice_type or "unknown"}'
    if post_type == 'request':
        return True, f'request:{str(body.get("request_type", "") or "unknown")}'
    if not post_type and any(key in body for key in SYSTEM_NOTICE_HINT_KEYS) and 'message_type' not in body:
        return True, f'system_event:{notice_type or sub_type or meta_event_type or "unknown"}'
    return False, ''


def _is_user_poke_to_self(body: dict[str, Any]) -> bool:
    if str(body.get('post_type', '') or '').strip() != 'notice':
        return False
    if str(body.get('notice_type', '') or '').strip() != 'notify':
        return False
    if str(body.get('sub_type', '') or '').strip() != 'poke':
        return False
    self_id = str(body.get('self_id') or BRIDGE_CFG.get('trigger', {}).get('self_id', '') or '').strip()
    target_id = str(body.get('target_id') or '').strip()
    actor_id = _poke_actor_user_id(body)
    if not self_id or not actor_id or not target_id:
        return False
    return target_id == self_id and actor_id != self_id


def _poke_actor_user_id(body: dict[str, Any]) -> str:
    self_id = str(body.get('self_id') or BRIDGE_CFG.get('trigger', {}).get('self_id', '') or '').strip()
    for key in ('operator_id', 'sender_id', 'user_id'):
        candidate = str(body.get(key) or '').strip()
        if candidate and candidate != self_id:
            return candidate
    return ''


def _handle_user_poke_to_self(body: dict[str, Any]) -> dict[str, Any]:
    group_id = str(body.get('group_id') or '').strip()
    user_id = _poke_actor_user_id(body)
    if not user_id:
        audit('inbound_user_poke_ignored', {'reason': 'missing_user_id', 'group_id': group_id})
        return {'accepted': True, 'ignored': True, 'reason': 'missing_user_id'}
    if group_id:
        allowed, deny_reason = group_message_access_decision(group_id)
        if not allowed:
            audit('inbound_user_poke_ignored', {'reason': deny_reason, 'group_id': group_id, 'user_id': user_id})
            return {'accepted': True, 'ignored': True, 'reason': deny_reason}
    audit('inbound_user_poke_received', {
        'group_id': group_id,
        'user_id': user_id,
        'target_id': str(body.get('target_id') or ''),
        'raw_user_id': str(body.get('user_id') or ''),
        'raw_operator_id': str(body.get('operator_id') or ''),
        'raw_sender_id': str(body.get('sender_id') or ''),
    })
    if staging_outbound_dry_run():
        audit('inbound_user_poke_reply_dry_run', {'group_id': group_id, 'user_id': user_id})
        return {'accepted': True, 'handled': True, 'dry_run': True, 'action': 'reply_poke', 'group_id': group_id, 'user_id': user_id}
    try:
        result = get_snowluma_client().send_poke(user_id, group_id=group_id or None)
    except Exception as exc:
        audit('inbound_user_poke_reply_failed', {'group_id': group_id, 'user_id': user_id, 'error_type': exc.__class__.__name__, 'error': str(exc)[:160]})
        return {'accepted': True, 'handled': True, 'action': 'reply_poke', 'success': False, 'error': exc.__class__.__name__}
    success = bool(result.get('ok')) or str(result.get('status', '')).lower() == 'ok' or int(result.get('status_code') or 0) == 200
    audit('inbound_user_poke_reply_sent', {
        'group_id': group_id,
        'user_id': user_id,
        'success': success,
        'status_code': int(result.get('status_code') or 0),
        'error': str(result.get('error') or '')[:120],
    })
    return {'accepted': True, 'handled': True, 'action': 'reply_poke', 'success': success}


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


def _json_request(body: dict[str, Any], *, path: str, headers: dict[str, str]) -> Request:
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


def _qqbot_ingress_done(task: asyncio.Task[Any]) -> None:
    QQBOT_INGRESS_TASKS.discard(task)
    try:
        response = task.result()
        status_code = int(getattr(response, 'status_code', 200) or 200)
        if status_code >= 400:
            audit('qqbot_ingress_processing_failed', {'status_code': status_code})
    except Exception as exc:
        audit('qqbot_ingress_processing_failed', {
            'exception_type': exc.__class__.__name__,
            'error_preview': str(exc)[:500],
        })


@app.post('/api/v1/webhooks/qqbot')
async def qqbot_webhook(request: Request):
    cfg = load_qqbot_adapter_config()
    if not bool(cfg.get('enabled', False)):
        raise HTTPException(status_code=503, detail='qqbot_adapter_disabled')
    inbound_cfg = cfg.get('inbound') if isinstance(cfg.get('inbound'), dict) else {}
    expected_token = str(inbound_cfg.get('token') or '').strip()
    if not expected_token or request.headers.get('x-qqagent-token', '') != expected_token:
        raise HTTPException(status_code=401, detail='bad_qqbot_token')
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail='invalid_payload')
    native_user_id = str(payload.get('sender_openid') or '').strip()
    if is_qqbot_self(native_user_id):
        return JSONResponse({'accepted': True, 'ignored': True, 'reason': 'qqbot_self_message'})
    overlap = qqbot_onebot_overlap_suppression(payload, cfg=cfg, snowluma_cfg=SNOWLUMA_CFG)
    if bool(overlap.get('suppressed')):
        audit('qqbot_ingress_suppressed_onebot_active', {
            'message_id': str(payload.get('message_id') or ''),
            'group_id': str(overlap.get('group_id') or ''),
            'native_group_id': str(overlap.get('native_group_id') or ''),
            'native_user_id': native_user_id,
            'account_id': str(payload.get('account_id') or ''),
            'reason': str(overlap.get('reason') or ''),
        })
        return JSONResponse({
            'accepted': True,
            'ignored': True,
            'suppressed': True,
            'reason': str(overlap.get('reason') or 'onebot_runtime_active'),
            'group_id': str(overlap.get('group_id') or ''),
            'message_id': str(payload.get('message_id') or ''),
        }, status_code=202)
    try:
        body = qqbot_payload_to_snowluma(payload)
    except QQBotUserIdentityUnresolved as exc:
        audit('qqbot_user_identity_unresolved', {
            'native_user_id': exc.native_user_id,
            'sender_name': exc.sender_name,
            'group_id': exc.group_id,
            'message_id': str(payload.get('message_id') or ''),
        })
        return JSONResponse({
            'accepted': True,
            'ignored': True,
            'reason': 'qqbot_user_identity_unresolved',
            'message_id': str(payload.get('message_id') or ''),
        })
    snowluma_auth = SNOWLUMA_CFG.get('snowluma', {}).get('auth', {}) if isinstance(SNOWLUMA_CFG.get('snowluma'), dict) else {}
    header_name = str(snowluma_auth.get('header_name') or 'Authorization')
    synthetic_request = _json_request(
        body,
        path='/api/v1/webhooks/snowluma',
        headers={
            header_name: str(snowluma_auth.get('token') or ''),
            'x-qqagent-transport': 'qqbot',
        },
    )
    task = asyncio.create_task(snowluma_webhook(synthetic_request), name=f"qqbot-ingress-{str(body.get('message_id') or '')[:40]}")
    QQBOT_INGRESS_TASKS.add(task)
    task.add_done_callback(_qqbot_ingress_done)
    audit('qqbot_ingress_adapted', {
        'message_id': str(body.get('message_id') or ''),
        'message_type': str(body.get('message_type') or ''),
        'group_id': str(body.get('group_id') or ''),
        'user_id': str(body.get('user_id') or ''),
        'account_id': str(payload.get('account_id') or ''),
        'mentioned': bool(payload.get('mentioned')),
        'media_count': len(payload.get('media_urls') or payload.get('media_paths') or []),
    })
    return JSONResponse({'accepted': True, 'queued': True, 'message_id': str(body.get('message_id') or '')}, status_code=202)


@app.post('/api/v1/webhooks/snowluma')
async def snowluma_webhook(request: Request):
    ingress_started_at = time.time()
    body = await request.json()
    header_token = request.headers.get(SNOWLUMA_CFG['snowluma']['auth']['header_name'], '')
    query_token = request.query_params.get('token', '')
    expected_token = SNOWLUMA_CFG['snowluma']['auth']['token']
    if SNOWLUMA_CFG['snowluma']['auth']['enabled'] and header_token != expected_token and query_token != expected_token:
        raise HTTPException(status_code=401, detail='bad_snowluma_token')
    runtime_getter = getattr(get_snowluma_client(), 'effective_runtime', None)
    configured_onebot_runtime = str(runtime_getter() if callable(runtime_getter) else 'snowluma').strip().lower()
    ingress_transport = str(request.headers.get('x-qqagent-transport') or configured_onebot_runtime).strip().lower()
    if ingress_transport not in {'snowluma', 'snowluma_history', 'qqbot'}:
        audit('inbound_transport_rejected', {
            'transport': ingress_transport,
            'post_type': str(body.get('post_type') or ''),
            'message_id': str(body.get('message_id') or ''),
        })
        raise HTTPException(status_code=400, detail='invalid_transport')

    if ingress_transport in {'snowluma', 'snowluma_history'}:
        account_ok, account_error, account_state = validate_snowluma_inbound_account(body.get('self_id'))
        if not account_ok:
            audit('inbound_snowluma_account_ignored', {
                'transport': ingress_transport,
                'onebot_runtime': configured_onebot_runtime,
                'reason': account_error,
                'observed_self_id': str(body.get('self_id') or ''),
                'active_self_id': str(account_state.get('active_self_id') or ''),
                'generation': int(account_state.get('generation') or 0),
                'message_id': str(body.get('message_id') or ''),
            })
            return JSONResponse({
                'accepted': True,
                'ignored': True,
                'reason': account_error,
                'transport': ingress_transport,
            })
        body['_qqagent_snowluma_generation'] = int(account_state.get('generation') or 0)

    _cleanup_join_state()
    post_type = str(body.get('post_type', '') or '')
    if ingress_transport == 'snowluma' and _is_snowluma_stale_replay_message(body):
        age = _snowluma_stale_replay_age_seconds(body)
        audit('inbound_snowluma_stale_replay_ignored', {
            'transport': ingress_transport,
            'onebot_runtime': configured_onebot_runtime,
            'age_seconds': int(age or 0),
            'max_age_seconds': SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS,
            'post_type': post_type,
            'message_type': str(body.get('message_type', '') or ''),
            'group_id': str(body.get('group_id', '') or ''),
            'user_id': str(body.get('user_id', '') or ''),
            'message_id': str(body.get('message_id', '') or ''),
            'event_time': str(body.get('time') or ''),
        })
        return JSONResponse({'accepted': True, 'ignored': True, 'reason': 'snowluma_stale_replay'})
    if post_type == 'request':
        request_type = str(body.get('request_type', '') or '')
        sub_type = str(body.get('sub_type', '') or '')
        audit('join_request_webhook_received', {
            'request_type': request_type,
            'sub_type': sub_type,
            'group_id': str(body.get('group_id') or ''),
            'user_id': str(body.get('user_id') or body.get('requester_uin') or body.get('invitor_uin') or ''),
            'flag': str(body.get('flag') or body.get('request_id') or ''),
            'comment_preview': str(body.get('comment') or body.get('answer') or body.get('message') or '')[:120],
        })
        if request_type == 'friend':
            event = _friend_request_event_from_payload(body, 'webhook')
            if event is None:
                user_id = str(body.get('user_id') or body.get('requester_uin') or '').strip()
                result = _approve_friend_request_event({'flag': '', 'user_id': user_id, 'verification': '', 'nickname': '', 'source': 'webhook'})
            else:
                result = _approve_friend_request_event(event, use_doubt_api=False)
            return JSONResponse(result)
        if request_type == 'group' and sub_type in {'add', 'invite', ''}:
            event = dict(body or {})
            if not event.get('user_id'):
                event['user_id'] = event.get('requester_uin') or event.get('invitor_uin') or ''
            if not event.get('flag'):
                event['flag'] = event.get('request_id') or ''
            if not event.get('comment'):
                event['comment'] = event.get('answer') or event.get('message') or ''
            audit('join_request_dispatch_started', {'group_id': str(event.get('group_id') or ''), 'user_id': str(event.get('user_id') or ''), 'flag': str(event.get('flag') or '')})
            result = _join_workflows_group_add_request_decision(event)
            if result is None:
                return JSONResponse({'accepted': True, 'handled': False, 'reason': 'join_workflows_plugin_unavailable'})
            return JSONResponse(result)

    if post_type == 'notice' and str(body.get('notice_type', '') or '') == 'group_increase':
        group_id = str(body.get('group_id') or '')
        user_id = str(body.get('user_id') or '')
        audit('join_notice_dispatch_started', {'group_id': group_id, 'user_id': user_id})
        decision = _join_workflows_group_increase_decision(body)
        if decision is None:
            return JSONResponse({'accepted': True, 'handled': False, 'reason': 'join_workflows_plugin_unavailable'})
        result = decision['result']
        if decision['kind'] == 'invite_guard':
            return JSONResponse({'accepted': True, 'handled': True, 'invite_guard_result': result})
        return JSONResponse({'accepted': True, 'handled': True, **result})

    if _is_user_poke_to_self(body):
        return JSONResponse(_handle_user_poke_to_self(body))

    ignored_system_event, ignore_reason = _is_system_event_ignored_for_chat(body)
    if ignored_system_event:
        audit('inbound_snowluma_system_event_ignored', {
            'transport': ingress_transport,
            'onebot_runtime': configured_onebot_runtime,
            'reason': ignore_reason,
            'post_type': str(body.get('post_type', '') or ''),
            'notice_type': str(body.get('notice_type', '') or ''),
            'sub_type': str(body.get('sub_type', '') or ''),
            'message_type': str(body.get('message_type', '') or ''),
            'group_id': str(body.get('group_id', '') or ''),
            'user_id': str(body.get('user_id', '') or ''),
            'message_id': str(body.get('message_id', '') or ''),
        })
        return JSONResponse({'accepted': True, 'ignored': True, 'reason': ignore_reason})

    if post_type == 'message' and str(body.get('message_type', '') or '') == 'group':
        allowed, deny_reason = group_message_access_decision(body.get('group_id'))
        if not allowed:
            audit('inbound_group_message_reception_denied', {
                'reason': deny_reason,
                'group_id': str(body.get('group_id', '') or ''),
                'user_id': str(body.get('user_id', '') or ''),
                'message_id': str(body.get('message_id', '') or ''),
            })
            return JSONResponse({'accepted': True, 'ignored': True, 'reason': deny_reason})

    if post_type == 'message':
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

    if post_type == 'message':
        scene_for_dedupe = 'group' if str(body.get('message_type') or '') == 'group' else 'private'
        dedupe_content = str(body.get('raw_message') or snowluma_message_to_text(body.get('message')) or '')
        if should_suppress_duplicate_inbound(
            scene=scene_for_dedupe,
            user_id=str(body.get('user_id') or ''),
            group_id=str(body.get('group_id') or ''),
            message_id=str(body.get('message_id') or ''),
            content=dedupe_content,
        ):
            audit('inbound_message_duplicate_ignored', {
                'transport': ingress_transport,
                'scene': scene_for_dedupe,
                'group_id': str(body.get('group_id') or ''),
                'user_id': str(body.get('user_id') or ''),
                'message_id': str(body.get('message_id') or ''),
            })
            return JSONResponse({'accepted': True, 'ignored': True, 'reason': 'inbound_duplicate'})

        gate_result = _arsenal_launch_notice_gate_decision(body)
        if isinstance(gate_result, dict) and gate_result.get('handled') is True:
            return JSONResponse({'accepted': True, 'handled': True, 'arsenal_launch_notice_gate': gate_result})

    route_key = SNOWLUMA_CFG['snowluma']['mapping']['group_scene_route'] if body.get('message_type') == 'group' else SNOWLUMA_CFG['snowluma']['mapping']['private_scene_route']
    envelope = normalize_snowluma_event(body, route_key)
    envelope_metadata = envelope.setdefault('metadata', {})
    if ingress_transport in {'snowluma', 'snowluma_history'} and isinstance(envelope_metadata, dict):
        envelope_metadata['snowluma_account_generation'] = int(body.get('_qqagent_snowluma_generation') or 0)
        envelope_metadata['onebot_runtime'] = configured_onebot_runtime
        envelope_metadata['ingress_transport'] = ingress_transport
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
    if str(body.get('post_type', '') or '') == 'message_sent' or str(body.get('message_sent_type', '') or '') == 'self':
        audit('inbound_snowluma_self_message_ignored', {
            'transport': ingress_transport,
            'onebot_runtime': configured_onebot_runtime,
            'message_id': str(body.get('message_id', '') or ''),
            'post_type': str(body.get('post_type', '') or ''),
            'message_sent_type': str(body.get('message_sent_type', '') or ''),
            'group_id': str(body.get('group_id', '') or ''),
            'user_id': str(body.get('user_id', '') or ''),
        })
        return JSONResponse({'accepted': True, 'ignored': True, 'reason': 'self_sent'})
    scene = envelope.get('channel', {}).get('scene', 'private')
    raw_text = envelope.get('content', {}).get('text', '')
    message_segments = envelope.get('message_segments', [])
    media = envelope.get('media') if isinstance(envelope.get('media'), dict) else {}
    self_id = str(envelope.get('account_ref', {}).get('self_id') or '')
    qq_at_segment_hit = bool(scene == 'private')
    textual_bot_mention_hit = False
    mention_source = 'none'
    matched_prefix = ''
    mentioned = scene == 'private'
    clean_content = raw_text.strip()
    reply_to_bot_mention = False
    reply_to_bot_info: dict[str, Any] = {}
    if scene == 'group':
        qq_at_segment_hit = any(seg.get('type') == 'at' and str((seg.get('data') or {}).get('qq', '')) == self_id for seg in message_segments)
        if qq_at_segment_hit:
            clean_content = render_text_preserving_context_mentions(raw_text, message_segments, self_id)
            mention_source = 'qq_at_segment'
        else:
            textual_hit, textual_source, matched_prefix, textual_clean = _extract_textual_bot_mention(raw_text)
            textual_bot_mention_hit = bool(textual_hit)
            if textual_bot_mention_hit:
                clean_content = str(textual_clean or '').strip()
                mention_source = textual_source
                audit('textual_bot_mention_detected', {
                    'raw_content': str(raw_text or '')[:500],
                    'clean_content': str(clean_content or '')[:500],
                    'mention_source': mention_source,
                    'matched_prefix': str(matched_prefix or '')[:80],
                })
                audit('bot_mention_normalized', {
                    'raw_content': str(raw_text or '')[:500],
                    'clean_content': str(clean_content or '')[:500],
                    'mention_source': mention_source,
                    'matched_prefix': str(matched_prefix or '')[:80],
                })
            else:
                if re.search(r'alyx', str(raw_text or ''), flags=re.I):
                    audit('textual_bot_mention_ignored', {
                        'raw_content': str(raw_text or '')[:500],
                        'clean_content': str(raw_text or '')[:500],
                        'mention_source': 'none',
                        'matched_prefix': '',
                    })
            if not qq_at_segment_hit and not textual_bot_mention_hit:
                reply_to_bot_mention, reply_to_bot_info = _message_replies_to_bot(message_segments, self_id)
                if reply_to_bot_info:
                    audit('reply_to_bot_mention_checked', {
                        'message_id': str(envelope.get('message_id', '') or ''),
                        'group_id': str(envelope.get('conversation_ref', {}).get('id') or ''),
                        'user_id': str(envelope.get('user_ref', {}).get('id') or ''),
                        'reply_to_bot': bool(reply_to_bot_mention),
                        'quote_message_id': str(reply_to_bot_info.get('quote_message_id') or ''),
                        'quoted_user_id': str(reply_to_bot_info.get('quoted_user_id') or ''),
                        'quoted_nickname': str(reply_to_bot_info.get('quoted_nickname') or '')[:80],
                        'quoted_sender_card': str(reply_to_bot_info.get('quoted_sender_card') or '')[:80],
                        'ok': bool(reply_to_bot_info.get('ok', False)),
                        'error': str(reply_to_bot_info.get('error') or '')[:160],
                    })
                if reply_to_bot_mention:
                    mention_source = 'reply_to_bot'
    mentioned = bool(scene == 'private' or qq_at_segment_hit or textual_bot_mention_hit or reply_to_bot_mention)
    if scene == 'private':
        mention_source = 'qq_at_segment'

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
            _moderation_group_recall_policy({'scene': 'private', 'user_id': str(user_id or ''), 'text': str(clean_content or raw_text or '')})
        except Exception as exc:
            audit('moderation_group_recall_policy_failed', {'scene': 'private', 'error_type': exc.__class__.__name__})
    group_memory_recorded = False
    if scene == 'group' and str(user_id or '') != str(self_id or ''):
        try:
            group_context_message_id = _snowluma_raw_message_id(envelope) or str(envelope.get('message_id', '') or '')
            group_memory_recorded = _capture_group_memory(
                str(group_id or ''), str(user_id or ''), group_context_message_id,
                str(raw_text or ''), message_segments, str(self_id or ''),
                sender_card=str(sender_card or ''), display_name=str(display_name or ''),
                nickname=str(nickname or ''), media=media,
            )
        except Exception as exc:
            audit('group_memory_capture_failed', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(envelope.get('message_id', '') or ''), 'source': 'group_observed_chat', 'error': str(exc)[:300]})
    if scene == 'group':
        try:
            recall_decision = _moderation_group_recall_policy({'scene': 'group', 'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': _snowluma_raw_message_id(envelope) or str(envelope.get('message_id', '') or body.get('message_id', '') or ''), 'media': media if isinstance(media, dict) else {}, 'message_segments': message_segments if isinstance(message_segments, list) else [], 'dry_run': staging_outbound_dry_run()})
        except Exception as exc:
            audit('moderation_group_recall_policy_failed', {'scene': 'group', 'error_type': exc.__class__.__name__})
            recall_decision = None
        group_recall = recall_decision.get('group_result') if isinstance(recall_decision, dict) else None
        if isinstance(group_recall, dict) and group_recall.get('handled') is True and group_recall.get('reason') in {'target_group_message_recall', 'main_group_target_image_recall'}:
            key = 'target_group_recall' if group_recall['reason'] == 'target_group_message_recall' else 'target_image_recall'
            return JSONResponse({'accepted': True, 'handled': True, 'reason': group_recall['reason'], key: group_recall})
    if scene == 'group' and not group_memory_recorded:
        try:
            if str(user_id or '') != str(self_id or ''):
                group_context_message_id = _snowluma_raw_message_id(envelope) or str(envelope.get('message_id', '') or '')
                group_memory_recorded = _capture_group_memory(
                    str(group_id or ''),
                    str(user_id or ''),
                    group_context_message_id,
                    str(raw_text or ''),
                    message_segments,
                    str(self_id or ''),
                    sender_card=str(sender_card or ''),
                    display_name=str(display_name or ''),
                    nickname=str(nickname or ''),
                    media=media,
                )
        except Exception as exc:
            group_memory_recorded = False
            audit('group_memory_capture_failed', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(envelope.get('message_id', '') or ''), 'source': 'group_observed_chat', 'error': str(exc)[:300]})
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
            'message_segments': message_segments,
            'media': envelope.get('media') if isinstance(envelope.get('media'), dict) else {},
            'raw_text': raw_text,
            'content': clean_content,
            'dry_run': staging_outbound_dry_run(),
            '_ingress_started_at': float(ingress_started_at or 0.0),
            'transport': ingress_transport,
            '_plugin_dispatch_named': _dispatch_named_plugin,
        }
        if metadata.get('snowluma_account_generation') is not None:
            tm_ctx['snowluma_account_generation'] = int(metadata.get('snowluma_account_generation') or 0)
    if not mentioned:
        slash_handled, slash_reply = maybe_handle_slash_command(
            scene=scene,
            user_id=user_id,
            group_id=group_id,
            content=str(clean_content or '').strip(),
            message_id=_snowluma_raw_message_id(envelope) or str(envelope.get('message_id', '') or ''),
        )
        if slash_handled:
            slash_context = {
                'inbound_message_id': _snowluma_raw_message_id(envelope) or str(envelope.get('message_id', '') or ''),
                'sender_user_id': str(user_id or ''),
                'transport': ingress_transport,
            }
            if metadata.get('snowluma_account_generation') is not None:
                slash_context['snowluma_account_generation'] = int(metadata.get('snowluma_account_generation') or 0)
            if scene == 'group':
                send_group_text(str(group_id or ''), slash_reply, source='qqma_slash_command_non_at', context=slash_context, mention_sender=False)
            else:
                send_private_text(str(user_id or ''), slash_reply, source='qqma_slash_command_non_at', context=slash_context)
            return JSONResponse({'accepted': True, 'handled': True, 'reason': 'qqma_slash_command'})
        if scene == 'group':
            media = envelope.get('media') if isinstance(envelope.get('media'), dict) else {}
            text = re.sub(r'\s+', ' ', str(clean_content or '')).strip()
            image_placeholder_only = _has_inbound_image(media, message_segments) and text in {'[图片]', '[CQ:image]', '【图片】', '图片'}
            if str(user_id or '') != str(self_id or '') and _has_qq_image(media, message_segments) and (not text or image_placeholder_only):
                audit('non_at_image_not_paired_with_later_mention', {
                    'group_id': str(group_id or ''),
                    'user_id': str(user_id or ''),
                    'message_id': str(envelope.get('message_id', '') or ''),
                    'group_memory_recorded': bool(group_memory_recorded),
                })
                return JSONResponse({'accepted': True, 'ignored': True, 'reason': 'non_at_image_tick_owned'})
            try:
                auto_bind_confirm = _wotb_priority_handle(clean_content, tm_ctx)
                if isinstance(auto_bind_confirm, dict) and auto_bind_confirm.get('handled'):
                    audit('wotb_auto_bind_confirm_non_at_detected', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'message_id': tm_ctx['message_id'], 'content_preview': str(clean_content or '')[:80]})
                    reply_text = str(auto_bind_confirm.get('reply') or '').strip()
                    if reply_text:
                        reply_context = _observed_quote_reply_context(envelope, user_id=str(user_id or ''), display_name=str(display_name or ''), sender_card=str(sender_card or ''), nickname=str(nickname or ''), ingress_started_at=ingress_started_at, source='wotb_auto_bind_confirm_non_at')
                        send_group_text(str(group_id or ''), reply_text, source='wotb_auto_bind_confirm_non_at', context=reply_context, mention_sender=False)
                    return JSONResponse({'accepted': True, 'handled': True, 'reason': 'wotb_auto_bind_confirm_non_at'})
            except Exception as exc:
                audit('wotb_auto_bind_confirm_non_at_failed', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'error': str(exc)[:300]})
            _process_team_match_due_tasks(tm_ctx)
            try:
                injection_gate = _wotb_gate_for_non_at_injection_command(clean_content, tm_ctx)
                if isinstance(injection_gate, dict):
                    audit('wotb_chat_gate_before_non_at_injection_checked', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'message_id': tm_ctx['message_id'], 'handled': bool(injection_gate.get('handled'))})
                    if injection_gate.get('handled'):
                        reply_text = str(injection_gate.get('reply') or '').strip()
                        if reply_text:
                            reply_context = _observed_quote_reply_context(
                                envelope,
                                user_id=str(user_id or ''),
                                display_name=str(display_name or ''),
                                sender_card=str(sender_card or ''),
                                nickname=str(nickname or ''),
                                ingress_started_at=ingress_started_at,
                                source='wotb_chat_gate_before_non_at_injection',
                            )
                            send_group_text(str(group_id or ''), reply_text, source='wotb_chat_gate_before_non_at_injection', context=reply_context, mention_sender=False)
                        return JSONResponse({'accepted': True, 'handled': True, 'reason': str(injection_gate.get('reason') or 'wotb_chat_gate_before_non_at_injection')})
            except Exception as exc:
                audit('wotb_chat_gate_before_non_at_injection_failed', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'message_id': tm_ctx['message_id'], 'error': str(exc)[:300]})
            try:
                local = _non_at_business_handle_decision(clean_content, tm_ctx)
                if isinstance(local, dict) and local.get('handled'):
                    reply_text = str(local.get('reply') or '').strip()
                    source = str(local.get('source') or 'non_at_group_command')
                    reason = str(local.get('reason') or local.get('action') or local.get('non_at_handler') or source)
                    if reply_text:
                        handler_name = str(local.get('non_at_handler') or '')
                        reply_context = _local_group_reply_context(
                            local,
                            envelope=envelope,
                            user_id=str(user_id or ''),
                            handler_name=handler_name,
                            ingress_started_at=ingress_started_at,
                            display_name=str(display_name or ''),
                            sender_card=str(sender_card or ''),
                            nickname=str(nickname or ''),
                        )
                        reply_context['quote_message_id'] = _snowluma_raw_message_id(envelope)
                        reply_context['observed_reply_delivery'] = 'snowluma_quote_no_at'
                        if handler_name == 'wotb':
                            audit('wotb_non_at_outbound_prepare', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(envelope.get('message_id', '') or ''), 'handler_elapsed_ms': int(local.get('_handler_elapsed_ms') or 0), 'elapsed_since_ingress_ms': int((time.time() - ingress_started_at) * 1000) if ingress_started_at > 0 else None})
                        send_group_reply(str(group_id or ''), reply_text, source=source, context=reply_context, mention_sender=False, mention_user_ids=[])
                    audit('non_at_group_command_handled', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'handler': str(local.get('non_at_handler') or ''), 'source': source, 'has_reply': bool(reply_text)})
                    return JSONResponse({'accepted': True, 'handled': True, 'reason': reason})
            except Exception as exc:
                audit('non_at_group_command_failed', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'error': str(exc)[:300]})
            try:
                if _team_match_keyword_hit(clean_content, tm_ctx):
                    audit('team_match_non_at_forwarding_to_qqma', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'message_id': tm_ctx['message_id'], 'content_preview': str(clean_content or '')[:120]})
            except Exception as exc:
                audit('team_match_keyword_detection_failed', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'error': str(exc)[:300]})
        if scene == 'group' and str(user_id or '') != str(self_id or ''):
            queued = _queue_observed_non_at_group_message(envelope, body, False, raw_text, clean_content, message_segments, scene, str(user_id or ''), str(group_id or ''), str(display_name or ''), str(sender_card or ''), str(nickname or ''), str(sender_title or ''), str(sender_role or ''), ingress_started_at, group_memory_recorded=group_memory_recorded)
            if queued:
                return JSONResponse({'accepted': True, 'queued': True, 'reason': 'observed_non_at_qqma'})
        return JSONResponse({'accepted': True, 'ignored': True, 'reason': 'not_mentioned'})
    body_debug_skip_rate_limit = bool(body.get('debug_skip_rate_limit', False))
    header_debug = str(request.headers.get('X-QQAgent-Debug', '') or '').lower() == 'true'
    header_skip_rl = str(request.headers.get('X-QQAgent-Debug-Skip-RateLimit', '') or '').lower() == 'true'
    source_value = str(body.get('source', '') or '')
    client_host = getattr(request.client, 'host', '') or ''
    local_request = client_host in {'127.0.0.1', '::1', 'localhost'}
    allow_debug_skip_rate_limit = staging_outbound_dry_run() and (source_value == 'test' or local_request) and (body_debug_skip_rate_limit or header_skip_rl or header_debug)
    if body_debug_skip_rate_limit or header_skip_rl or header_debug:
        audit('debug_skip_rate_limit_used' if allow_debug_skip_rate_limit else 'debug_skip_rate_limit_denied', {'source': source_value, 'user_id': user_id, 'group_id': group_id})

    if scene == 'group' and str(user_id or '') != str(self_id or ''):
        text = re.sub(r'\s+', ' ', str(clean_content or '')).strip()
        media = envelope.get('media') if isinstance(envelope.get('media'), dict) else {}
        has_image = _has_inbound_image(media, message_segments)
        image_placeholder_only = has_image and text in {'[图片]', '[CQ:image]', '【图片】', '图片'}
        if has_image and (not text or image_placeholder_only):
            _hold_mentioned_image_for_text(
                envelope,
                body,
                raw_text,
                clean_content,
                message_segments,
                group_id=str(group_id or ''),
                user_id=str(user_id or ''),
                display_name=str(display_name or ''),
                sender_card=str(sender_card or ''),
                nickname=str(nickname or ''),
                sender_title=str(sender_title or ''),
                sender_role=str(sender_role or ''),
                ingress_started_at=ingress_started_at,
                group_memory_recorded=group_memory_recorded,
            )
            return JSONResponse({'accepted': True, 'queued': True, 'reason': 'mentioned_image_waiting_text'})
        if text:
            held = _pop_mentioned_image_for_text(str(group_id or ''), str(user_id or ''))
            if held:
                envelope, body, raw_text, clean_content, message_segments, _paired_memory_recorded = _merge_mentioned_image_with_text(envelope, body, raw_text, clean_content, message_segments, held)
                audit('mentioned_image_paired_with_text', {
                    'group_id': str(group_id or ''),
                    'user_id': str(user_id or ''),
                    'image_message_id': str((held.get('envelope') or {}).get('message_id') or ''),
                    'text_message_id': str(envelope.get('message_id', '') or ''),
                    'chars': len(re.sub(r'\s+', ' ', str(clean_content or '')).strip()),
                })

    process_args = (envelope, body, allow_debug_skip_rate_limit, raw_text, clean_content, message_segments, scene, str(user_id or ''), str(group_id or ''), str(display_name or ''), str(sender_card or ''), str(nickname or ''), str(sender_title or ''), str(sender_role or ''), ingress_started_at, False, bool(reply_to_bot_mention))
    # Docker-side OneBot HTTP clients expect a fast webhook ACK.  Keep local
    # test/debug calls synchronous, but decouple real adapter ingress from the
    # slower route/model/outbound chain.
    if local_request and ingress_transport != 'snowluma_history':
        await asyncio.to_thread(_process_snowluma_message_guarded, *process_args)
        return JSONResponse({'accepted': True, 'processed': True, 'message_id': str(envelope.get('message_id', '') or '')})
    threading.Thread(
        target=_process_snowluma_message_guarded,
        args=process_args,
        daemon=True,
    ).start()
    audit('mentioned_message_queued', {
        'transport': ingress_transport,
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': str(envelope.get('message_id', '') or ''),
    })
    return JSONResponse({'accepted': True, 'queued': True, 'message_id': str(envelope.get('message_id', '') or '')})


def _queue_observed_non_at_group_message(envelope: dict[str, Any], body: dict[str, Any], allow_debug_skip_rate_limit: bool, raw_text: str, clean_content: str, message_segments: list[dict], scene: str, user_id: str, group_id: str, display_name: str, sender_card: str, nickname: str, sender_title: str, sender_role: str, ingress_started_at: float, *, group_memory_recorded: bool) -> bool:
    if scene != 'group':
        return False
    self_id = str(envelope.get('account_ref', {}).get('self_id') or '')
    if _message_has_bot_mention(raw_text, clean_content, message_segments, self_id):
        audit('observed_non_at_queue_skipped_bot_mention', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(envelope.get('message_id', '') or '')})
        return False
    text = re.sub(r'\s+', ' ', str(clean_content or '')).strip()
    if text in {'[图片]', '[CQ:image]', '【图片】', '图片'}:
        text = ''
    if not text:
        audit('non_at_group_observed_queue_skipped_empty', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(envelope.get('message_id', '') or ''),
            'chars': len(text),
            'group_memory_recorded': bool(group_memory_recorded),
        })
        return False
    newcomer_active = bool(active_newcomer_followup(group_id, user_id))
    has_forward_card = any(isinstance(seg, dict) and str(seg.get('type') or '') == 'forward' for seg in (message_segments or []))
    team_match_keyword_hit = False
    try:
        team_match_keyword_hit = _team_match_keyword_hit(text, {
            'scene': scene,
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(envelope.get('message_id', '') or ''),
        })
    except Exception as exc:
        audit('team_match_keyword_detection_failed', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(envelope.get('message_id', '') or ''), 'error': str(exc)[:300]})
    effective_group_memory_recorded = bool(group_memory_recorded)
    if not (newcomer_active or team_match_keyword_hit or has_forward_card):
        scheduler_message_id = _snowluma_raw_message_id(envelope) or str(envelope.get('message_id', '') or '')
        if effective_group_memory_recorded:
            try:
                _proactive_inbound_activity_record('group', group_id, user_id, scheduler_message_id, text)
                audit('qqma_proactive_activity_recorded', {
                    'group_id': str(group_id or ''),
                    'user_id': str(user_id or ''),
                    'message_id': scheduler_message_id,
                    'source': 'ordinary_non_at_after_l1',
                })
            except Exception as exc:
                audit('qqma_proactive_activity_record_failed', {
                    'group_id': str(group_id or ''),
                    'user_id': str(user_id or ''),
                    'message_id': scheduler_message_id,
                    'source': 'ordinary_non_at_after_l1',
                    'error_type': exc.__class__.__name__,
                    'error': str(exc)[:300],
                })
        else:
            audit('qqma_proactive_activity_skipped_memory_missing', {
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'message_id': scheduler_message_id,
                'source': 'ordinary_non_at_after_l1',
            })
        audit('non_at_group_observed_queue_skipped_tick_owned', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(envelope.get('message_id', '') or ''),
            'chars': len(text),
            'reason': 'ordinary_non_at_replaced_by_proactive_scheduler',
            'group_memory_recorded': bool(effective_group_memory_recorded),
        })
        return False
    if not effective_group_memory_recorded and not newcomer_active and not team_match_keyword_hit:
        audit('non_at_group_observed_queue_blocked_memory_missing', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(envelope.get('message_id', '') or ''),
            'chars': len(text),
            'reason': 'group_memory_not_recorded',
        })
        return False
    threading.Thread(
        target=_process_snowluma_message_guarded,
        args=(envelope, body, allow_debug_skip_rate_limit, raw_text, clean_content, message_segments, scene, str(user_id or ''), str(group_id or ''), str(display_name or ''), str(sender_card or ''), str(nickname or ''), str(sender_title or ''), str(sender_role or ''), ingress_started_at, True),
        daemon=True,
    ).start()
    audit('non_at_group_observed_queued', {
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': str(envelope.get('message_id', '') or ''),
        'chars': len(text),
        'reason': 'team_match_keyword' if team_match_keyword_hit else 'observed_non_at_forward_card',
        'group_memory_recorded': bool(effective_group_memory_recorded),
        'newcomer_active': bool(newcomer_active),
        'team_match_keyword_hit': bool(team_match_keyword_hit),
        'has_forward_card': bool(has_forward_card),
    })
    return True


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
    from qq_agent_service.app.snowluma_account_runtime import read_snowluma_account_state
    snowluma_state = read_snowluma_account_state()
    snowluma_health = 'ok' if bool(snowluma_state.get('api_ready')) else 'down'
    return {
        'service': 'qqagent-unified',
        'backend_mode': (CFG.get('model_backend', {}) or {}).get('mode'),
        'conversation_mode': 'inprocess',
        'async_enabled': bool((CFG.get('async_reply', {}) or {}).get('enabled', False)),
        'persistent_backend_enabled': bool((CFG.get('persistent_backend', {}) or {}).get('enabled', False)),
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
        'weekly_report_target_groups': get_groups_for_feature('weekly_report'),
        'admin_enabled': admin_enabled(),
    }


@app.get('/admin/api/logs')
async def admin_logs(request: Request):
    ensure_admin_request(request)
    return {
        'audit': safe_log_excerpt(AUDIT_PATH),
        'qqagent': safe_log_excerpt(QQ_LOG_PATH),
    }


@app.get('/admin/api/arsenal/catalog')
async def admin_arsenal_catalog(request: Request):
    ensure_admin_request(request)
    decision = _arsenal_admin_catalog_decision()
    if decision is None:
        raise HTTPException(status_code=503, detail='arsenal_plugin_unavailable')
    result = decision.get('result') if str(decision.get('outcome') or '') == 'success' else None
    if not isinstance(result, dict):
        raise HTTPException(status_code=500, detail='arsenal_admin_catalog_failed')
    return result


@app.post('/admin/api/arsenal/products')
async def admin_arsenal_product_save(request: Request):
    ensure_admin_request(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='product_object_required')
    decision = _arsenal_admin_product_save_decision(body)
    if decision is None:
        raise HTTPException(status_code=503, detail='arsenal_plugin_unavailable')
    if str(decision.get('outcome') or '') == 'rejected' and isinstance(decision.get('detail'), str):
        raise HTTPException(status_code=400, detail=str(decision['detail'])[:200])
    result = decision.get('result') if str(decision.get('outcome') or '') == 'success' else None
    product = result.get('product') if isinstance(result, dict) else None
    if (
        not isinstance(result, dict)
        or result.get('ok') is not True
        or not isinstance(result.get('sku'), str)
        or not result['sku'].strip()
        or not isinstance(result.get('replaced'), bool)
        or not isinstance(product, dict)
        or product.get('sku') != result['sku']
    ):
        raise HTTPException(status_code=500, detail='arsenal_admin_product_save_failed')
    audit('admin_arsenal_product_saved', {'sku': result['sku'], 'replaced': result['replaced']})
    return result


@app.delete('/admin/api/arsenal/products/{sku}')
async def admin_arsenal_product_delete(sku: str, request: Request):
    ensure_admin_request(request)
    key = str(sku or '').strip()
    if not key:
        raise HTTPException(status_code=400, detail='sku_required')
    decision = _arsenal_admin_product_delete_decision(key)
    if decision is None:
        raise HTTPException(status_code=503, detail='arsenal_plugin_unavailable')
    if str(decision.get('outcome') or '') == 'rejected' and isinstance(decision.get('detail'), str):
        raise HTTPException(status_code=400, detail=str(decision['detail'])[:200])
    result = decision.get('result') if str(decision.get('outcome') or '') == 'success' else None
    if (
        not isinstance(result, dict)
        or result.get('ok') is not True
        or not isinstance(result.get('sku'), str)
        or result['sku'] != key
        or not isinstance(result.get('removed'), bool)
    ):
        raise HTTPException(status_code=500, detail='arsenal_admin_product_delete_failed')
    audit('admin_arsenal_product_deleted', {'sku': key, 'removed': result['removed']})
    return result


@app.get('/admin/api/weekly-report')
async def admin_weekly_report(request: Request):
    ensure_admin_request(request)
    meta_path = BASE / 'qq_agent_service/state/weekly_reports/2026-W18/metadata.json'
    data = {}
    if meta_path.exists():
        try:
            data = json.loads(meta_path.read_text(encoding='utf-8'))
        except Exception:
            data = {}
    return {
        'status': data.get('status'),
        'pending_download_count': data.get('pending_download_count'),
        'rejected_invalid_image': data.get('rejected_invalid_image'),
        'subgroups': data.get('subgroups', []),
    }


@app.get('/admin/api/knowledge')
async def admin_knowledge(request: Request):
    ensure_admin_request(request)
    manifest = QQMA_BASE / 'knowledge_base/manifest.json'
    listing = {}
    if manifest.exists():
        try:
            listing = json.loads(manifest.read_text(encoding='utf-8'))
        except Exception:
            listing = {}
    return {'manifest': listing}


@app.post('/admin/api/smoke-test')
async def admin_smoke_test(request: Request):
    ensure_admin_request(request)
    body = await request.json()
    content = str(body.get('content', '') or '')
    send_to_qq = bool(body.get('send_to_qq', False))
    reply, events = handle_message('private', '534612161', '', content, message_id='admin-smoke', debug_sync=True, debug_skip_cache=True)
    runtime = _runtime_from_events(events, 'private', staging_outbound_dry_run())
    return {'reply': reply, 'send_to_qq': send_to_qq, 'audit_events': events, 'runtime': runtime}
