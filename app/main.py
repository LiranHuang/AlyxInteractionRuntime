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
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent').resolve()
QQMA_BASE = BASE.parent / 'QQManagerAgent'
QQ_SERVICE_BASE = BASE / 'qq_agent_service'
if str(QQ_SERVICE_BASE) not in sys.path:
    sys.path.insert(0, str(QQ_SERVICE_BASE))

from qq_agent_service.app.router import handle_message, _has_qq_image, _prepare_image_tool_sources  # type: ignore
from qq_agent_service.app.qq_at_mentions import has_qq_at  # type: ignore
from qq_agent_service.app.group_registry import get_groups_for_feature, is_feature_enabled  # type: ignore
from qq_agent_service.app.config_service import load_runtime_config  # type: ignore
from qq_agent_service.app.mention_rendering import render_text_preserving_non_bot_mentions  # type: ignore
from qq_agent_service.app.reply_normalizer import extract_clean_reply, normalize_outbound_reply  # type: ignore
from qq_agent_service.app.napcat_client import get_napcat_client  # type: ignore
from qq_agent_service.app.audit_logger import audit as unified_audit  # type: ignore
from qq_agent_service.app.group_memory_service import append_group_memory  # type: ignore
from qq_agent_service.app.group_recent_context_service import record_group_recent_context  # type: ignore
from qq_agent_service.app.outbound_service import send_group_text, send_private_text, send_group_reply, send_private_reply  # type: ignore
from qq_agent_service.app.security import ensure_safe_path  # type: ignore
from qq_agent_service.app.wotb_blitzstars_client import search_player_by_nickname  # type: ignore
from qq_agent_service.skills.wotb_stats import extract_game_id_candidates_from_card, resolve_wotb_player  # type: ignore
from qq_agent_service.skills import team_match  # type: ignore
from qq_agent_service.skills import niuniu_duel  # type: ignore
from qq_agent_service.skills import wotb_stats  # type: ignore
from qq_agent_service.skills.non_at_group_commands import route as non_at_group_route  # type: ignore
from qq_agent_service.skills import join_request_review, join_card_rename, join_welcome  # type: ignore
from qq_agent_service.skills.router import route as skill_route  # type: ignore
from qq_agent_service.skills import weekly_legion_report  # type: ignore
from qq_agent_service.app.qqma_session_mirror import ensure_listener as ensure_qqma_mirror_listener, listener_status as qqma_mirror_listener_status, start_listener as start_qqma_mirror_listener, stop_listener as stop_qqma_mirror_listener  # type: ignore
from qq_agent_service.app.newcomer_followup import active_item as active_newcomer_followup  # type: ignore
from qq_agent_service.app import qqma_proactive_scheduler  # type: ignore
from qq_agent_service.app import arsenal_catalog, arsenal_catalog_update_recording, arsenal_catalog_update_runner  # type: ignore
from qq_agent_service.app import memory_offline_organizer, memory_tool_api  # type: ignore
from qq_agent_service.app.spam_guard import check_and_apply_group_spam_guard  # type: ignore
from qq_agent_service.app.wotb_news_watcher import check_once as check_wotb_news_once  # type: ignore
from qq_agent_service.app.time_service import beijing_iso  # type: ignore
from qq_agent_service.app.qqma_recharge_action_payload import recharge_action_payload_from_request_body  # type: ignore
from qq_agent_service.app.qqma_recharge_tool_runtime import run_recharge_tool_action  # type: ignore

from bridge.adapters.napcat_adapter import NapCatAdapter, napcat_message_to_text, parse_napcat_segments, is_allowed_outbound_image_path, outbound_image_url
from bridge.envelope import normalize_napcat_event

CFG = load_runtime_config()
BRIDGE_CFG = yaml.safe_load((BASE / 'config/bridge.yaml').read_text(encoding='utf-8')) or {}
NAPCAT_CFG = yaml.safe_load((BASE / 'config/adapters/napcat.yaml').read_text(encoding='utf-8')) or {}
ensure_safe_path(str(BASE / 'qq_agent_service'))

app = FastAPI(title='Alyx Unified Runtime')
napcat_adapter = NapCatAdapter(NAPCAT_CFG)

MENTIONED_IMAGE_TEXT_HOLD_TTL_SECONDS = 300
MENTIONED_IMAGE_TEXT_HOLD_MAX = 200
MENTIONED_IMAGE_TEXT_HOLD_LOCK = threading.Lock()
MENTIONED_IMAGE_TEXT_HOLD: dict[tuple[str, str], dict[str, Any]] = {}
QQMA_EXECUTED_MESSAGE_TTL_SECONDS = 30 * 60
QQMA_EXECUTED_MESSAGE_MAX = 2000
QQMA_EXECUTED_MESSAGE_LOCK = threading.Lock()
QQMA_EXECUTED_MESSAGE_IDS: dict[str, float] = {}
WOTB_NEWS_THREAD: threading.Thread | None = None
WOTB_NEWS_STOP = threading.Event()
MAIN_GROUP_ID = '111840729'
MAIN_GROUP_ALLOWED_INVITER_ID = '534612161'
MAIN_GROUP_IMAGE_RECALL_USER_ID = '2742375406'
TARGET_GROUP_MESSAGE_RECALL_USER_ID = '1736651719'
GROUP_MESSAGE_RECALL_DEFAULT_USER_IDS = {TARGET_GROUP_MESSAGE_RECALL_USER_ID}
GROUP_MESSAGE_RECALL_STATE_PATH = QQ_SERVICE_BASE / 'state' / 'group_message_recall_restrictions.json'
GROUP_MESSAGE_RECALL_UNLOCK_TERMS = ('忏悔', '不该', '乱编')
GROUP_MESSAGE_RECALL_UNLOCK_SUBJECT_TERMS = ('hhc', '铁血')
GROUP_MESSAGE_RECALL_UNLOCK_STORY_TERMS = ('野史', '故事')
RECALL_DELETE_ATTEMPTS = 3
RECALL_DELETE_RETRY_DELAY_SECONDS = 0.35


@app.post('/internal/qqma-recharge-action')
async def internal_qqma_recharge_action(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    action = str(body.get('action') or '').strip()
    if not action:
        raise HTTPException(status_code=400, detail='missing_action')
    payload = recharge_action_payload_from_request_body(body)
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
        result = run_recharge_tool_action(action, payload)
    except Exception as exc:
        unified_audit(
            'internal_qqma_recharge_action_failed',
            action=action,
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    return {'ok': True, 'result': result}


@app.post('/internal/recording-product')
async def internal_recording_product(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        result = arsenal_catalog_update_recording.record_product(body if isinstance(body, dict) else {})
    except Exception as exc:
        unified_audit(
            'internal_recording_product_failed',
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail=str(exc)[:300])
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
        result = arsenal_catalog_update_runner.run_catalog_action(action, body)
    except Exception as exc:
        unified_audit(
            'internal_arsenal_catalog_action_failed',
            action=action,
            exception_type=exc.__class__.__name__,
            error_preview=str(exc)[:300],
        )
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    unified_audit(
        'internal_arsenal_catalog_action_finished',
        action=action,
        ok=bool(result.get('ok')),
        run_id=str(result.get('run_id') or ''),
        status=str(result.get('status') or ''),
        terminal=bool(result.get('terminal')),
    )
    return {'ok': bool(result.get('ok')), 'result': result}


def _wotb_news_cfg() -> dict[str, Any]:
    cfg = CFG.get('wotb_news', {}) if isinstance(CFG, dict) else {}
    return cfg if isinstance(cfg, dict) else {}


def _wotb_news_loop() -> None:
    cfg = _wotb_news_cfg()
    if not bool(cfg.get('enabled', False)):
        audit('wotb_news_watch_disabled', {'enabled': False})
        return
    initial_delay = max(0, int(cfg.get('initial_delay_seconds') or 30))
    interval = max(60, int(cfg.get('poll_interval_seconds') or 300))
    audit('wotb_news_watch_started', {'enabled': True, 'initial_delay_seconds': initial_delay, 'poll_interval_seconds': interval})
    if WOTB_NEWS_STOP.wait(initial_delay):
        audit('wotb_news_watch_stopped', {'reason': 'shutdown_before_first_run'})
        return
    while not WOTB_NEWS_STOP.is_set():
        try:
            result = check_wotb_news_once()
            audit('wotb_news_watch_checked', {
                'ok': bool(result.get('ok')),
                'new_items': int(result.get('new_items') or 0),
                'sent': int(result.get('sent') or 0),
                'processed_count': len(result.get('processed') or []),
            })
        except Exception as exc:
            audit('wotb_news_watch_failed', {'error_type': exc.__class__.__name__, 'error': str(exc)[:200]})
        if WOTB_NEWS_STOP.wait(interval):
            break
    audit('wotb_news_watch_stopped', {'reason': 'shutdown'})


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
        result = get_napcat_client().delete_msg(mid)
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
    global WEEKLY_AUTO_THREAD, WOTB_NEWS_THREAD
    if WEEKLY_AUTO_THREAD and WEEKLY_AUTO_THREAD.is_alive():
        return
    WEEKLY_AUTO_STOP.clear()
    WEEKLY_AUTO_THREAD = threading.Thread(target=_weekly_auto_finalize_loop, name='weekly-auto-finalize', daemon=True)
    WEEKLY_AUTO_THREAD.start()
    audit('weekly_auto_finalize_started', {'enabled': True})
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
    qqma_proactive_scheduler.start()
    _start_join_request_system_poll_thread()
    _start_friend_request_system_poll_thread()
    if bool(_wotb_news_cfg().get('enabled', False)) and not (WOTB_NEWS_THREAD and WOTB_NEWS_THREAD.is_alive()):
        WOTB_NEWS_STOP.clear()
        WOTB_NEWS_THREAD = threading.Thread(target=_wotb_news_loop, name='wotb-news-watch', daemon=True)
        WOTB_NEWS_THREAD.start()
    if bool(wake_cfg.get('enabled', False)):
        delay = int(wake_cfg.get('send_after_startup_seconds', 10) or 10)
        threading.Thread(target=_startup_notice_thread_entry, args=(delay,), name='startup-wake-notice', daemon=True).start()


@app.on_event('shutdown')
async def _shutdown_weekly_auto_finalize() -> None:
    WEEKLY_AUTO_STOP.set()
    JOIN_REQ_SYSTEM_POLL_STOP.set()
    FRIEND_REQ_SYSTEM_POLL_STOP.set()
    WOTB_NEWS_STOP.set()
    stop_qqma_mirror_listener()
    qqma_proactive_scheduler.stop()
    audit('weekly_auto_finalize_stopped', {})
WEEKLY_REPORTS_DIR = (BASE / 'qq_agent_service/state/weekly_reports').resolve()
AUDIT_PATH = BASE / 'logs/audit.jsonl'
QQ_LOG_PATH = BASE / 'qq_agent_service/logs/qqagent.log'
OUTBOUND_DEDUPE_PATH = BASE / 'qq_agent_service/state/outbound_dedupe.json'
OUTBOUND_DEDUPE_TTL_SECONDS = 180
WEEKLY_AUTO_THREAD: threading.Thread | None = None
WEEKLY_AUTO_STOP = threading.Event()
WEEKLY_AUTO_LAST_RUN: dict[str, float] = {}
JOIN_REQ_SYSTEM_POLL_THREAD: threading.Thread | None = None
JOIN_REQ_SYSTEM_POLL_STOP = threading.Event()
JOIN_REQ_SYSTEM_POLL_INTERVAL_SECONDS = 15
JOIN_REQ_SYSTEM_POLL_IDLE_INTERVAL_SECONDS = 60
JOIN_REQ_SYSTEM_POLL_MAX_AGE_SECONDS = 72 * 60 * 60
FRIEND_REQ_SYSTEM_POLL_THREAD: threading.Thread | None = None
FRIEND_REQ_SYSTEM_POLL_STOP = threading.Event()
FRIEND_REQ_SYSTEM_POLL_INTERVAL_SECONDS = 15
FRIEND_REQ_SYSTEM_POLL_IDLE_INTERVAL_SECONDS = 60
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


def _weekly_auto_finalize_loop() -> None:
    while not WEEKLY_AUTO_STOP.is_set():
        try:
            if weekly_legion_report._weekly_auto_finalize_enabled() and weekly_legion_report._deadline_reached():
                now_ts = time.time()
                deadline = weekly_legion_report._current_week_deadline()
                deadline_ts = deadline.timestamp()
                if now_ts >= deadline_ts and now_ts - deadline_ts <= 900:
                    week_id = weekly_legion_report.current_week_id()
                    group_ids = get_groups_for_feature('weekly_report')
                    for group_id in [str(x).strip() for x in group_ids if str(x).strip()]:
                        run_key = f'{group_id}:{week_id}'
                        last_ts = float(WEEKLY_AUTO_LAST_RUN.get(run_key, 0) or 0)
                        if last_ts and now_ts - last_ts < 3600:
                            continue
                        result = weekly_legion_report.run_weekly_report_job(group_id=group_id, dry_run=False, trigger_reason='deadline_auto', trigger_user_id='system')
                        audit('weekly_auto_finalize_attempt', {'group_id': group_id, 'week_id': week_id, 'already_finalized': bool(result.get('already_finalized', False)), 'collage_generated': bool(result.get('collage_generated', False)), 'image_sent': bool(result.get('image_sent', False)), 'summary_sent': bool(result.get('summary_sent', False))})
                        if bool(result.get('already_finalized', False)) or bool(result.get('summary_sent', False)):
                            WEEKLY_AUTO_LAST_RUN[run_key] = now_ts
        except Exception as exc:
            audit('weekly_auto_finalize_error', {'error': str(exc)[:200]})
        WEEKLY_AUTO_STOP.wait(60)


def _napcat_system_join_rows(body: dict[str, Any]) -> list[dict[str, Any]]:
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
    client = get_napcat_client()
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


def _napcat_doubt_friend_rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    data = body.get('data') if isinstance(body, dict) else []
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        rows = data.get('requests') or data.get('friend_requests') or data.get('items') or []
        return [row for row in list(rows or []) if isinstance(row, dict)]
    return []


def poll_napcat_doubt_friend_requests_once() -> dict[str, Any]:
    client = get_napcat_client()
    res = client.get_doubt_friends_add_request(count=20)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    if not bool(res.get('ok', False)):
        audit('friend_request_system_poll_failed', {'status_code': int(res.get('status_code') or 0), 'message': str(body.get('message') or body.get('wording') or '')[:160]})
        return {'ok': False, 'polled': 0, 'handled': 0, 'skipped': 0}

    handled = 0
    skipped = 0
    rows = _napcat_doubt_friend_rows(body)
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


def _friend_request_system_poll_loop() -> None:
    while not FRIEND_REQ_SYSTEM_POLL_STOP.is_set():
        wait_seconds = FRIEND_REQ_SYSTEM_POLL_IDLE_INTERVAL_SECONDS
        try:
            result = poll_napcat_doubt_friend_requests_once()
            wait_seconds = _system_poll_wait_seconds(result, active_seconds=FRIEND_REQ_SYSTEM_POLL_INTERVAL_SECONDS, idle_seconds=FRIEND_REQ_SYSTEM_POLL_IDLE_INTERVAL_SECONDS)
        except Exception as exc:
            audit('friend_request_system_poll_error', {'error': str(exc)[:200]})
        FRIEND_REQ_SYSTEM_POLL_STOP.wait(wait_seconds)


def _start_friend_request_system_poll_thread() -> None:
    global FRIEND_REQ_SYSTEM_POLL_THREAD
    if FRIEND_REQ_SYSTEM_POLL_THREAD and FRIEND_REQ_SYSTEM_POLL_THREAD.is_alive():
        return
    FRIEND_REQ_SYSTEM_POLL_STOP.clear()
    FRIEND_REQ_SYSTEM_POLL_THREAD = threading.Thread(target=_friend_request_system_poll_loop, name='friend-request-system-poll', daemon=True)
    FRIEND_REQ_SYSTEM_POLL_THREAD.start()
    audit('friend_request_system_poll_started', {'interval_seconds': FRIEND_REQ_SYSTEM_POLL_INTERVAL_SECONDS, 'idle_interval_seconds': FRIEND_REQ_SYSTEM_POLL_IDLE_INTERVAL_SECONDS})


def poll_napcat_system_join_requests_once() -> dict[str, Any]:
    client = get_napcat_client()
    res = client.call_api('get_group_system_msg', {}, timeout=12)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    if not bool(res.get('ok', False)):
        audit('join_request_system_poll_failed', {'status_code': int(res.get('status_code') or 0), 'message': str(body.get('message') or body.get('wording') or '')[:160]})
        return {'ok': False, 'polled': 0, 'handled': 0, 'skipped': 0}

    handled = 0
    skipped = 0
    saw_unchecked = False
    rows = _napcat_system_join_rows(body)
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
        join_request_review.handle_group_add_request(event, audit=audit)
        handled += 1
    if handled or saw_unchecked:
        audit('join_request_system_poll_completed', {'row_count': len(rows), 'handled': handled, 'skipped': skipped})
    return {'ok': True, 'polled': len(rows), 'handled': handled, 'skipped': skipped}


def _join_request_system_poll_loop() -> None:
    while not JOIN_REQ_SYSTEM_POLL_STOP.is_set():
        wait_seconds = JOIN_REQ_SYSTEM_POLL_IDLE_INTERVAL_SECONDS
        try:
            result = poll_napcat_system_join_requests_once()
            wait_seconds = _system_poll_wait_seconds(result, active_seconds=JOIN_REQ_SYSTEM_POLL_INTERVAL_SECONDS, idle_seconds=JOIN_REQ_SYSTEM_POLL_IDLE_INTERVAL_SECONDS)
        except Exception as exc:
            audit('join_request_system_poll_error', {'error': str(exc)[:200]})
        JOIN_REQ_SYSTEM_POLL_STOP.wait(wait_seconds)


def _start_join_request_system_poll_thread() -> None:
    global JOIN_REQ_SYSTEM_POLL_THREAD
    cfg = (CFG.get('join_request_review') or {}) if isinstance(CFG, dict) else {}
    if not bool(cfg.get('enabled', False)):
        return
    if JOIN_REQ_SYSTEM_POLL_THREAD and JOIN_REQ_SYSTEM_POLL_THREAD.is_alive():
        return
    JOIN_REQ_SYSTEM_POLL_STOP.clear()
    JOIN_REQ_SYSTEM_POLL_THREAD = threading.Thread(target=_join_request_system_poll_loop, name='join-request-system-poll', daemon=True)
    JOIN_REQ_SYSTEM_POLL_THREAD.start()
    audit('join_request_system_poll_started', {'interval_seconds': JOIN_REQ_SYSTEM_POLL_INTERVAL_SECONDS, 'idle_interval_seconds': JOIN_REQ_SYSTEM_POLL_IDLE_INTERVAL_SECONDS})


def audit(event_type: str, payload: dict[str, Any]) -> None:
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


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
    cands = extract_game_id_candidates_from_card(raw)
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


def _napcat_api_call(path: str, payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    client = get_napcat_client()
    res = client.call_api(path, payload, timeout=12)
    return bool(res.get('ok')), {'status_code': int(res.get('status_code') or 0), 'body': res.get('body') if isinstance(res.get('body'), dict) else {}}


def is_napcat_success(response_json: dict[str, Any] | None, http_status: int) -> bool:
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


def _strip_all_mentions_for_memory(text: str, message_segments: list[dict] | None, self_id: str) -> str:
    result = str(text or '')
    for seg in message_segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip()
        name = str(data.get('name') or data.get('display') or '').strip()
        if qq:
            result = result.replace(f'@{qq}', ' ')
        if name:
            result = result.replace(f'@{name}', ' ')
    result = re.sub(r'@\s*alyx\b', ' ', result, flags=re.I)
    if self_id:
        result = result.replace(f'@{self_id}', ' ')
    return re.sub(r'\s+', ' ', result).strip()


def _strip_bot_mentions_for_group_context(text: str, message_segments: list[dict] | None, self_id: str) -> str:
    return render_text_preserving_non_bot_mentions(text, message_segments, self_id)


QQ_STICKER_SEGMENT_TYPES = {'face', 'mface', 'marketface', 'market_face'}
QQ_IMAGE_PLACEHOLDER_TEXTS = {'[图片]', '[CQ:image]', '【图片】', '图片'}


def _has_sticker_segment(message_segments: list[dict] | None) -> bool:
    for seg in message_segments or []:
        if not isinstance(seg, dict):
            continue
        if str(seg.get('type') or '').strip().lower() in QQ_STICKER_SEGMENT_TYPES:
            return True
    return False


def _group_image_reference_text(image_sources: list[dict] | None) -> str:
    refs: list[str] = []
    sources = [item for item in list(image_sources or []) if isinstance(item, dict) and str(item.get('path') or '').strip()]
    for idx, item in enumerate(sources, start=1):
        path = str(item.get('path') or '').strip()
        label = '图片' if len(sources) == 1 else f'图片{idx}'
        refs.append(f'{label}:{path}')
    return ' '.join(refs)


def _group_context_text_for_message(text: str, message_segments: list[dict] | None, self_id: str, *, image_sources: list[dict] | None = None, include_stickers: bool = False) -> str:
    clean = _strip_bot_mentions_for_group_context(text, message_segments, self_id)
    if clean in QQ_IMAGE_PLACEHOLDER_TEXTS:
        clean = ''
    if include_stickers and _has_sticker_segment(message_segments):
        clean = (clean + ' {sticker}').strip()
    image_refs = _group_image_reference_text(image_sources)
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
    clean = _group_context_text_for_message(raw_text, message_segments, self_id, image_sources=image_sources, include_stickers=False)
    recent_text = _group_context_text_for_message(raw_text, message_segments, self_id, image_sources=image_sources, include_stickers=True)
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
        record_group_recent_context(str(group_id or ''), str(user_id or ''), role='user', text=recent_text, message_id=str(message_id or ''))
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


def _napcat_raw_message_id(envelope: dict[str, Any]) -> str:
    metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), dict) else {}
    value = str(metadata.get('raw_message_id') or '').strip()
    return value if value.isdigit() else ''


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
    quote_message_id = _napcat_raw_message_id(envelope)
    return {
        'inbound_message_id': inbound_message_id,
        'quote_message_id': quote_message_id,
        'sender_user_id': str(user_id or ''),
        'display_name': str(display_name or ''),
        'sender_card': str(sender_card or ''),
        'nickname': str(nickname or ''),
        'observed_reply_delivery': 'napcat_quote_no_at',
        'source': str(source or ''),
        '_ingress_started_at': float(ingress_started_at or 0.0),
    }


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
            'knowledge_base_search_called': None,
            'knowledge_base_read_called': None,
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
                'knowledge_base_search_called': payload.get('knowledge_base_search_called', None),
                'knowledge_base_read_called': payload.get('knowledge_base_read_called', None),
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


def _process_napcat_message_async(envelope: dict[str, Any], body: dict[str, Any], allow_debug_skip_rate_limit: bool, raw_text: str, clean_content: str, message_segments: list[dict], scene: str, user_id: str, group_id: str, display_name: str, sender_card: str, nickname: str, sender_title: str, sender_role: str, ingress_started_at: float, observed_non_at: bool = False) -> None:
    metadata = envelope.get('metadata', {}) if isinstance(envelope.get('metadata'), dict) else {}
    inbound_message_id = str(envelope.get('message_id', '') or '')
    audit('perf_marker', {'stage': 'napcat_in', 'message_id': inbound_message_id, 'elapsed_ms': int((time.time() - ingress_started_at) * 1000), 'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or '')})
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
    )
    audit('perf_marker', {'stage': 'router_done', 'message_id': inbound_message_id, 'elapsed_ms': int((time.time() - ingress_started_at) * 1000), 'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or '')})
    for event in audit_events:
        if isinstance(event, dict) and 'event_type' in event:
            audit(event.get('event_type', 'unknown'), event.get('payload', {}))
    normalized_reply = normalize_outbound_reply(reply)
    if bool(normalized_reply.get('no_reply', False)):
        audit('no_reply_suppressed', {'scene': scene, 'user_id': user_id, 'group_id': group_id, 'message_id': inbound_message_id, 'reason': 'normalized_no_reply'})
        return
    raw_reply = str(normalized_reply.get('reply', '') or '').strip()
    if not raw_reply:
        audit('no_reply_suppressed', {'scene': scene, 'user_id': user_id, 'group_id': group_id, 'message_id': inbound_message_id, 'reason': 'empty_normalized_reply'})
        return
    final_reply = _format_group_reply(raw_reply, user_id, scene, display_name).strip() or '这个我现在不太确定喵。'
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
            'target': {'system': 'napcat', 'route_key': 'qq_group_default' if scene == 'group' else 'qq_friend_default'},
            'conversation_ref': {'id': outbound_target_id},
            'content_type': 'text',
            'content': {'text': str(segment or '')},
            'timestamp': envelope.get('timestamp'),
            'source': {'system': 'openclaw', 'adapter': 'qqagent_unified'},
            'user_ref': {'id': user_id, 'display_name': display_name},
            'metadata': ({'quoted_message_id': quoted_message_id} if quoted_message_id else {}),
        }
        if staging_outbound_dry_run():
            would_send_payload = napcat_adapter.to_napcat_payload(envelope_out, {'napcat': {'message_scene': 'group' if scene == 'group' else 'private'}})
            sent.append({'dry_run': True, 'would_send_payload': would_send_payload})
            audit('outbound_dry_run', {'message_id': envelope_out.get('message_id'), 'content_type': envelope_out.get('content_type'), 'channel': envelope_out.get('channel'), 'would_send_payload': would_send_payload, 'dedupe_key': dedupe_key})
        else:
            reply_context = {'inbound_message_id': inbound_message_id, 'sender_user_id': str(user_id or ''), 'display_name': str(display_name or ''), 'sender_card': str(sender_card or ''), 'nickname': str(nickname or '')}
            mention_user_ids = None
            mention_sender = False
            if qqma_direct_reply:
                reply_context['qqma_reply'] = True
                if qqma_direct_reply_user_id:
                    reply_context['qqma_reply_user_id'] = qqma_direct_reply_user_id
            if bool(skill_reply_delivery.get('suppress_quote')):
                reply_context['suppress_quote'] = True
            if scene == 'group':
                result = send_group_reply(outbound_target_id, str(segment or ''), source='router_reply', context=reply_context, mention_user_ids=mention_user_ids, mention_sender=mention_sender)
            else:
                result = send_private_reply(outbound_target_id, str(segment or ''), source='router_reply', context=reply_context)
            audit('perf_marker', {'stage': 'outbound_send', 'message_id': inbound_message_id, 'elapsed_ms': int((time.time() - ingress_started_at) * 1000), 'scene': scene, 'user_id': str(user_id or ''), 'group_id': str(group_id or ''), 'status_code': result.get('status_code')})
            sent.append(result)
    audit('unified_runtime_response', {'content': clean_content[:120], 'runtime': runtime, 'scene': scene})


def _format_group_reply(reply: str, user_id: str, scene: str, display_name: str = '') -> str:
    text = str(reply or '').strip()
    if scene != 'group':
        return text
    if re.match(r'^\s*MEDIA\s*:', text, flags=re.IGNORECASE):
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
    if not niuniu_duel.is_injection_command_text(clean_content, context):
        return None
    gate = wotb_stats.chat_gate_wotb_identity_check(context, clean_content)
    if not bool(gate.get('allowed', False)):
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
    if not path.exists():
        return []
    lines = path.read_text(encoding='utf-8', errors='ignore').splitlines()[-limit:]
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
    return {'status': 'ok', 'service': 'qqagent-unified', 'qqma_mirror_listener': mirror_status}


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
        allowed, deny_reason = _group_message_reception_gate(group_id)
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
        result = get_napcat_client().send_poke(user_id, group_id=group_id or None)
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


def _group_message_reception_gate(group_id: str | int | None) -> tuple[bool, str]:
    gid = str(group_id or '').strip()
    if not gid:
        return False, 'missing_group_id'
    cfg = load_runtime_config()
    acl = cfg.get('acl') if isinstance(cfg.get('acl'), dict) else {}
    allowed_groups = {str(item).strip() for item in (acl.get('allowed_groups') or []) if str(item).strip()}
    if gid not in allowed_groups:
        return False, 'group_not_allowed'
    return True, ''


def _group_increase_operator_id(body: dict[str, Any]) -> str:
    for key in ('operator_id', 'inviter_id', 'invitor_uin'):
        candidate = str(body.get(key) or '').strip()
        if candidate:
            return candidate
    return ''


def _group_increase_is_invite(body: dict[str, Any]) -> bool:
    return str(body.get('sub_type') or '').strip().lower() == 'invite'


def _handle_main_group_unauthorized_inviter(body: dict[str, Any]) -> dict[str, Any]:
    group_id = str(body.get('group_id') or '').strip()
    user_id = str(body.get('user_id') or '').strip()
    operator_id = _group_increase_operator_id(body)
    if group_id != MAIN_GROUP_ID:
        return {'handled': False, 'status': 'not_main_group'}
    if not _group_increase_is_invite(body):
        audit('main_group_invite_guard_skipped', {'group_id': group_id, 'user_id': user_id, 'reason': 'not_invite_increase', 'sub_type': str(body.get('sub_type') or ''), 'operator_id': operator_id})
        return {'handled': False, 'status': 'not_invite_increase', 'operator_id': operator_id}
    if not user_id:
        audit('main_group_invite_guard_skipped', {'group_id': group_id, 'reason': 'missing_user_id', 'operator_id': operator_id})
        return {'handled': False, 'status': 'missing_user_id'}
    if not operator_id:
        audit('main_group_invite_guard_skipped', {'group_id': group_id, 'user_id': user_id, 'reason': 'missing_operator_id'})
        return {'handled': False, 'status': 'missing_operator_id'}
    if operator_id == MAIN_GROUP_ALLOWED_INVITER_ID:
        audit('main_group_invite_guard_allowed', {'group_id': group_id, 'user_id': user_id, 'operator_id': operator_id})
        return {'handled': False, 'status': 'allowed_inviter', 'operator_id': operator_id}

    audit('main_group_invite_guard_kick_started', {'group_id': group_id, 'user_id': user_id, 'operator_id': operator_id})
    if staging_outbound_dry_run():
        audit('main_group_invite_guard_kick_dry_run', {'group_id': group_id, 'user_id': user_id, 'operator_id': operator_id})
        return {'handled': True, 'status': 'dry_run_kicked_unauthorized_inviter', 'operator_id': operator_id, 'success': True}
    try:
        result = get_napcat_client().call_api('set_group_kick', {'group_id': int(group_id), 'user_id': int(user_id), 'reject_add_request': False}, timeout=12)
    except Exception as exc:
        audit('main_group_invite_guard_kick_failed', {'group_id': group_id, 'user_id': user_id, 'operator_id': operator_id, 'error_type': exc.__class__.__name__, 'error': str(exc)[:200]})
        return {'handled': True, 'status': 'kick_failed', 'operator_id': operator_id, 'success': False, 'error': exc.__class__.__name__}
    success = bool(result.get('ok')) or str(result.get('status', '')).lower() == 'ok' or int(result.get('status_code') or 0) == 200
    audit('main_group_invite_guard_kick_finished', {
        'group_id': group_id,
        'user_id': user_id,
        'operator_id': operator_id,
        'success': success,
        'status_code': int(result.get('status_code') or 0),
        'error': str(result.get('error') or '')[:120],
    })
    return {'handled': True, 'status': 'kicked_unauthorized_inviter' if success else 'kick_failed', 'operator_id': operator_id, 'success': success}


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


@app.post('/api/v1/webhooks/napcat')
async def napcat_webhook(request: Request):
    ingress_started_at = time.time()
    body = await request.json()
    header_token = request.headers.get(NAPCAT_CFG['napcat']['auth']['header_name'], '')
    query_token = request.query_params.get('token', '')
    expected_token = NAPCAT_CFG['napcat']['auth']['token']
    if NAPCAT_CFG['napcat']['auth']['enabled'] and header_token != expected_token and query_token != expected_token:
        raise HTTPException(status_code=401, detail='bad_napcat_token')

    _cleanup_join_state()
    post_type = str(body.get('post_type', '') or '')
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
            result = join_request_review.handle_group_add_request(event, audit=audit)
            return JSONResponse(result)

    if post_type == 'notice' and str(body.get('notice_type', '') or '') == 'group_increase':
        group_id = str(body.get('group_id') or '')
        user_id = str(body.get('user_id') or '')
        audit('join_notice_dispatch_started', {'group_id': group_id, 'user_id': user_id})
        invite_guard_result = _handle_main_group_unauthorized_inviter(body)
        if bool(invite_guard_result.get('handled')):
            return JSONResponse({'accepted': True, 'handled': True, 'invite_guard_result': invite_guard_result})
        rename_result = join_card_rename.handle_group_increase(body, audit=audit)
        welcome_result = join_welcome.handle_group_increase(body, rename_result=rename_result, audit=audit)
        return JSONResponse({'accepted': True, 'handled': True, 'rename_result': rename_result, 'welcome_result': welcome_result})

    if _is_user_poke_to_self(body):
        return JSONResponse(_handle_user_poke_to_self(body))

    ignored_system_event, ignore_reason = _is_system_event_ignored_for_chat(body)
    if ignored_system_event:
        audit('inbound_napcat_system_event_ignored', {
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
        allowed, deny_reason = _group_message_reception_gate(body.get('group_id'))
        if not allowed:
            audit('inbound_group_message_reception_denied', {
                'reason': deny_reason,
                'group_id': str(body.get('group_id', '') or ''),
                'user_id': str(body.get('user_id', '') or ''),
                'message_id': str(body.get('message_id', '') or ''),
            })
            return JSONResponse({'accepted': True, 'ignored': True, 'reason': deny_reason})

    route_key = NAPCAT_CFG['napcat']['mapping']['group_scene_route'] if body.get('message_type') == 'group' else NAPCAT_CFG['napcat']['mapping']['private_scene_route']
    envelope = normalize_napcat_event(body, route_key)
    audit('inbound_napcat_raw', {
        'post_type': str(body.get('post_type', '') or ''),
        'message_type': str(body.get('message_type', '') or ''),
        'group_id': str(body.get('group_id', '') or ''),
        'user_id': str(body.get('user_id', '') or ''),
        'message_id': str(body.get('message_id', '') or ''),
        'message_format': str(body.get('message_format', '') or ''),
        'raw_message': body.get('raw_message', ''),
        'message': body.get('message', []),
    })
    audit('inbound_napcat_envelope', envelope)
    if str(body.get('post_type', '') or '') == 'message_sent' or str(body.get('message_sent_type', '') or '') == 'self':
        audit('inbound_napcat_self_message_ignored', {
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
    self_id = str(envelope.get('account_ref', {}).get('self_id') or BRIDGE_CFG.get('trigger', {}).get('self_id', ''))
    qq_at_segment_hit = bool(scene == 'private')
    textual_bot_mention_hit = False
    mention_source = 'none'
    matched_prefix = ''
    mentioned = scene == 'private'
    clean_content = raw_text.strip()
    if scene == 'group':
        qq_at_segment_hit = any(seg.get('type') == 'at' and str((seg.get('data') or {}).get('qq', '')) == self_id for seg in message_segments)
        if qq_at_segment_hit:
            clean_content = render_text_preserving_non_bot_mentions(raw_text, message_segments, self_id)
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
    mentioned = bool(scene == 'private' or qq_at_segment_hit or textual_bot_mention_hit)
    if scene == 'private':
        mention_source = 'qq_at_segment'

    if mentioned and not str(clean_content or '').strip():
        clean_content = _mentioned_empty_message_prompt(message_segments, envelope.get('media') if isinstance(envelope.get('media'), dict) else {})
    audit('inbound_text_normalized', {
        'raw_message': str(body.get('raw_message', '') or '')[:500],
        'raw_content': str(raw_text or '')[:500],
        'content': str(((envelope.get('content') or {}) if isinstance(envelope.get('content'), dict) else {}).get('text', '') or '')[:500],
        'clean_content': str(clean_content or '')[:500],
        'message_text_after_at_removed': str(clean_content or '')[:500],
        'group_id': str(envelope.get('conversation_ref', {}).get('id') or ''),
        'user_id': str(envelope.get('user_ref', {}).get('id') or ''),
        'message_id': str(envelope.get('message_id', '') or ''),
        'is_at_bot': bool(mentioned),
        'qq_at_segment_hit': bool(qq_at_segment_hit),
        'textual_bot_mention_hit': bool(textual_bot_mention_hit),
        'has_bot_mention': bool(mentioned),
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
        _maybe_unlock_target_group_message_recall(
            scene=str(scene or ''),
            user_id=str(user_id or ''),
            text=str(clean_content or raw_text or ''),
        )
    if scene == 'group':
        target_group_recall = _recall_target_group_message(
            group_id=str(group_id or ''),
            user_id=str(user_id or ''),
            message_id=_napcat_raw_message_id(envelope) or str(envelope.get('message_id', '') or body.get('message_id', '') or ''),
            dry_run=staging_outbound_dry_run(),
        )
        if bool(target_group_recall.get('handled')):
            return JSONResponse({'accepted': True, 'handled': True, 'reason': 'target_group_message_recall', 'target_group_recall': target_group_recall})
        target_image_recall = _recall_main_group_target_image_message(
            group_id=str(group_id or ''),
            user_id=str(user_id or ''),
            message_id=_napcat_raw_message_id(envelope) or str(envelope.get('message_id', '') or body.get('message_id', '') or ''),
            media=media,
            message_segments=message_segments,
            dry_run=staging_outbound_dry_run(),
        )
        if bool(target_image_recall.get('handled')):
            return JSONResponse({'accepted': True, 'handled': True, 'reason': 'main_group_target_image_recall', 'target_image_recall': target_image_recall})
        spam_guard_result = check_and_apply_group_spam_guard(
            group_id=str(group_id or ''),
            user_id=str(user_id or ''),
            text=str(clean_content or raw_text or ''),
            message_id=str(envelope.get('message_id', '') or ''),
            message_segments=message_segments,
            sender_role=sender_role,
            self_id=self_id,
            dry_run=staging_outbound_dry_run(),
        )
        if bool(spam_guard_result.get('handled')):
            audit('inbound_group_spam_guard_handled', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(envelope.get('message_id', '') or ''), 'action': str(spam_guard_result.get('action') or ''), 'reason': str(spam_guard_result.get('reason') or '')})
            return JSONResponse({'accepted': True, 'handled': True, 'reason': 'spam_guard', 'spam_guard': {'action': spam_guard_result.get('action'), 'reason': spam_guard_result.get('reason')}})
    group_memory_recorded = False
    if scene == 'group':
        try:
            if str(user_id or '') != str(self_id or ''):
                group_context_message_id = _napcat_raw_message_id(envelope) or str(envelope.get('message_id', '') or '')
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
        }
    if not mentioned:
        if scene == 'group':
            media = envelope.get('media') if isinstance(envelope.get('media'), dict) else {}
            text = re.sub(r'\s+', ' ', str(clean_content or '')).strip()
            image_placeholder_only = _has_inbound_image(media, message_segments) and text in {'[图片]', '[CQ:image]', '【图片】', '图片'}
            if str(user_id or '') != str(self_id or '') and _has_qq_image(media, message_segments) and (not text or image_placeholder_only):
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
                return JSONResponse({'accepted': True, 'queued': True, 'reason': 'image_waiting_mentioned_text'})
            try:
                auto_bind_confirm = wotb_stats.maybe_handle_auto_bind_confirmation(clean_content, tm_ctx)
                if isinstance(auto_bind_confirm, dict) and auto_bind_confirm.get('handled'):
                    audit('wotb_auto_bind_confirm_non_at_detected', {
                        'group_id': tm_ctx['group_id'],
                        'user_id': tm_ctx['user_id'],
                        'message_id': tm_ctx['message_id'],
                        'content_preview': str(clean_content or '')[:80],
                    })
                    reply_text = str(auto_bind_confirm.get('reply') or '').strip()
                    if reply_text:
                        reply_context = _observed_quote_reply_context(
                            envelope,
                            user_id=str(user_id or ''),
                            display_name=str(display_name or ''),
                            sender_card=str(sender_card or ''),
                            nickname=str(nickname or ''),
                            ingress_started_at=ingress_started_at,
                            source='wotb_auto_bind_confirm_non_at',
                        )
                        send_group_text(str(group_id or ''), reply_text, source='wotb_auto_bind_confirm_non_at', context=reply_context, mention_sender=False)
                    return JSONResponse({'accepted': True, 'handled': True, 'reason': 'wotb_auto_bind_confirm_non_at'})
            except Exception as exc:
                audit('wotb_auto_bind_confirm_non_at_failed', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'error': str(exc)[:300]})
            try:
                team_match.maybe_process_team_match_due_tasks(tm_ctx)
            except Exception as exc:
                audit('team_match_due_task_failed', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'error': str(exc)[:300]})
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
                local = non_at_group_route(clean_content, tm_ctx)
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
                        reply_context['quote_message_id'] = _napcat_raw_message_id(envelope)
                        reply_context['observed_reply_delivery'] = 'napcat_quote_no_at'
                        if handler_name == 'wotb':
                            audit('wotb_non_at_outbound_prepare', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(envelope.get('message_id', '') or ''), 'handler_elapsed_ms': int(local.get('_handler_elapsed_ms') or 0), 'elapsed_since_ingress_ms': int((time.time() - ingress_started_at) * 1000) if ingress_started_at > 0 else None})
                        send_group_reply(str(group_id or ''), reply_text, source=source, context=reply_context, mention_sender=False, mention_user_ids=[])
                    audit('non_at_group_command_handled', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'handler': str(local.get('non_at_handler') or ''), 'source': source, 'has_reply': bool(reply_text)})
                    return JSONResponse({'accepted': True, 'handled': True, 'reason': reason})
            except Exception as exc:
                audit('non_at_group_command_failed', {'group_id': tm_ctx['group_id'], 'user_id': tm_ctx['user_id'], 'error': str(exc)[:300]})
            try:
                if team_match.is_team_match_keyword_message(clean_content, tm_ctx):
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

    threading.Thread(target=_process_napcat_message_async, args=(envelope, body, allow_debug_skip_rate_limit, raw_text, clean_content, message_segments, scene, str(user_id or ''), str(group_id or ''), str(display_name or ''), str(sender_card or ''), str(nickname or ''), str(sender_title or ''), str(sender_role or ''), ingress_started_at), daemon=True).start()
    return JSONResponse({'accepted': True, 'queued': True, 'message_id': str(envelope.get('message_id', '') or '')})


def _queue_observed_non_at_group_message(envelope: dict[str, Any], body: dict[str, Any], allow_debug_skip_rate_limit: bool, raw_text: str, clean_content: str, message_segments: list[dict], scene: str, user_id: str, group_id: str, display_name: str, sender_card: str, nickname: str, sender_title: str, sender_role: str, ingress_started_at: float, *, group_memory_recorded: bool) -> bool:
    if scene != 'group':
        return False
    self_id = str(envelope.get('account_ref', {}).get('self_id') or BRIDGE_CFG.get('trigger', {}).get('self_id', ''))
    if _message_has_bot_mention(raw_text, clean_content, message_segments, self_id):
        audit('observed_non_at_queue_skipped_bot_mention', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(envelope.get('message_id', '') or '')})
        return False
    text_with_mentions = re.sub(r'\s+', ' ', str(clean_content or '')).strip()
    text = _strip_all_mentions_for_memory(text_with_mentions, message_segments, '')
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
        team_match_keyword_hit = team_match.is_team_match_keyword_message(text, {
            'scene': scene,
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(envelope.get('message_id', '') or ''),
        })
    except Exception as exc:
        audit('team_match_keyword_detection_failed', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'message_id': str(envelope.get('message_id', '') or ''), 'error': str(exc)[:300]})
    effective_group_memory_recorded = bool(group_memory_recorded)
    if not (newcomer_active or team_match_keyword_hit or has_forward_card):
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
        target=_process_napcat_message_async,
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


ADMIN_FEATURES: tuple[dict[str, Any], ...] = (
    {'id': 'runtime', 'name': '运行时 / 群功能开关', 'summary': 'QQA 主配置、群功能开关、ACL、限流和模型后端。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['runtime_config'], 'log_keywords': ['admin_', 'inbound_', 'outbound_', 'runtime']},
    {'id': 'arsenal', 'name': '铁血军火库 / 我的资产', 'summary': '商品前台、付款码、订单与功勋充值。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['arsenal_shop_front', 'arsenal_payment_qr'], 'log_keywords': ['arsenal', 'merit', 'order']},
    {'id': 'niuniu', 'name': '牛牛决斗', 'summary': '牛牛长度、爆缸、道具商店、通缉与战报。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['niuniu_state', 'warehouse_catalog'], 'log_keywords': ['niuniu']},
    {'id': 'deer', 'name': '鹿管签到', 'summary': '签到、鹿榜、牛牛锻炼联动与每日功勋入口。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['merit_state'], 'log_keywords': ['deer', 'sign', 'merit']},
    {'id': 'farm', 'name': '铁血农场', 'summary': '农场状态、商店、图鉴、偷菜与资产联动。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['farm_state'], 'log_keywords': ['farm']},
    {'id': 'zombie', 'name': '最后据点 / 末日基地', 'summary': '末日基地玩法状态、背包、任务与排行。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['zombie_state'], 'log_keywords': ['zombie', 'base']},
    {'id': 'team', 'name': '组队匹配', 'summary': '组队意图、主动/被动候选、匹配历史与 tick 状态。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['team_active', 'team_passive', 'team_pending'], 'log_keywords': ['team_match']},
    {'id': 'weekly', 'name': '军团周报', 'summary': '周报截图、生成状态、分团配置、结算与转发。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['weekly_subgroups', 'weekly_pending_uploads'], 'log_keywords': ['weekly_report', 'weekly_']},
    {'id': 'join', 'name': '入群审核 / 名片', 'summary': '入群请求、自动审批、名片预览和整改提醒。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['join_history'], 'log_keywords': ['join_request', 'join_notice', 'card']},
    {'id': 'knowledge', 'name': '知识库 / 军团档案', 'summary': '知识库索引、军团信条、编年史与私聊文档。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['knowledge_manifest'], 'log_keywords': ['knowledge', 'group_memory']},
    {'id': 'wotb', 'name': 'WOTB 账号 / 战绩', 'summary': '账号绑定、战绩查询、成员识别和新闻监听。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['runtime_config'], 'log_keywords': ['wotb']},
    {'id': 'profile', 'name': '用户画像 / 好感度', 'summary': '画像注入、群记忆、近期上下文和好感度状态。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['group_recent_context'], 'log_keywords': ['profile', 'affinity', 'group_memory']},
    {'id': 'memory_review', 'name': '记忆审核 / 治理', 'summary': 'Dream 候选、人工批准/拒绝、approved 写回和审计回滚。', 'status': 'online', 'parameters': [], 'lists': [], 'log_keywords': ['memory_', 'review_candidates', 'DreamOfflineOrganizer']},
    {'id': 'qqma', 'name': 'QQMA 持久后端', 'summary': 'QQMA prompt 注入、会话镜像、主动调度和输出契约。', 'status': 'online', 'parameters': ['runtime_config'], 'lists': ['qqma_daily_access', 'qqma_proactive'], 'log_keywords': ['qqma', 'persistent_backend']},
)

ADMIN_RESOURCE_DEFS: dict[str, dict[str, Any]] = {
    'runtime_config': {'label': '运行配置', 'path': BASE / 'config/config.yaml', 'format': 'yaml', 'write': True},
    'arsenal_shop_front': {'label': '军火库商品前台', 'path': arsenal_catalog.SHOP_FRONT_PATH, 'format': 'json', 'write': True},
    'arsenal_payment_qr': {'label': '军火库付款码', 'path': arsenal_catalog.PAYMENT_QR_PATH, 'format': 'json', 'write': True},
    'niuniu_state': {'label': '牛牛状态', 'path': BASE / 'qq_agent_service/state/niuniu_duel.json', 'format': 'json', 'write': True},
    'warehouse_catalog': {'label': '资产道具目录', 'path': BASE / 'qq_agent_service/app/user_warehouse.py', 'format': 'text', 'write': False},
    'merit_state': {'label': '功勋账本状态', 'path': BASE / 'qq_agent_service/state/merit', 'format': 'directory', 'write': False},
    'farm_state': {'label': '农场状态', 'path': BASE / 'qq_agent_service/state/farm', 'format': 'directory', 'write': False},
    'zombie_state': {'label': '末日基地状态', 'path': BASE / 'qq_agent_service/state/zombie', 'format': 'directory', 'write': False},
    'team_active': {'label': '组队主动请求', 'path': BASE / 'qq_agent_service/state/team_match/active_requests.json', 'format': 'json', 'write': True},
    'team_passive': {'label': '组队被动候选', 'path': BASE / 'qq_agent_service/state/team_match/passive_candidates.json', 'format': 'json', 'write': True},
    'team_pending': {'label': '组队待确认', 'path': BASE / 'qq_agent_service/state/team_match/pending_confirm.json', 'format': 'json', 'write': True},
    'weekly_subgroups': {'label': '周报分团配置', 'path': QQMA_BASE / 'knowledge_base/军团战略/subgroups.json', 'format': 'json', 'write': True},
    'weekly_pending_uploads': {'label': '周报待上传意图', 'path': BASE / 'qq_agent_service/state/weekly_reports/pending_upload_intents.json', 'format': 'json', 'write': True},
    'join_history': {'label': '入群处理历史', 'path': BASE / 'qq_agent_service/state/join_requests/history.jsonl', 'format': 'jsonl', 'write': False},
    'knowledge_manifest': {'label': '知识库清单', 'path': QQMA_BASE / 'knowledge_base/manifest.json', 'format': 'json', 'write': False},
    'group_recent_context': {'label': '群近期上下文', 'path': BASE / 'qq_agent_service/state/group_recent_context', 'format': 'directory', 'write': False},
    'qqma_daily_access': {'label': 'QQMA 每日额度', 'path': BASE / 'qq_agent_service/state/merit/qqma_daily_access.json', 'format': 'json', 'write': True},
    'qqma_proactive': {'label': 'QQMA 主动调度', 'path': BASE / 'qq_agent_service/state/qqma_proactive', 'format': 'directory', 'write': False},
}


def _admin_relative_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(BASE))
    except Exception:
        return str(path)


def _admin_feature_by_id(feature_id: str) -> dict[str, Any]:
    key = str(feature_id or '').strip()
    for feature in ADMIN_FEATURES:
        if feature['id'] == key:
            return dict(feature)
    raise HTTPException(status_code=404, detail='unknown_feature')


def _admin_resource_def(resource_id: str) -> dict[str, Any]:
    key = str(resource_id or '').strip()
    if key.startswith('feature_list_'):
        feature_id = key.removeprefix('feature_list_')
        feature = _admin_feature_by_id(feature_id)
        return {
            'id': key,
            'label': f"{feature['name']} 维护列表",
            'path': BASE / 'qq_agent_service/state/admin_feature_lists' / f'{feature_id}.json',
            'format': 'json',
            'write': True,
        }
    item = ADMIN_RESOURCE_DEFS.get(key)
    if not item:
        raise HTTPException(status_code=404, detail='unknown_resource')
    row = dict(item)
    row['id'] = key
    row['path'] = Path(row['path'])
    return row


def _admin_feature_payload(feature: dict[str, Any]) -> dict[str, Any]:
    row = dict(feature)
    resource_ids = list(dict.fromkeys(list(row.get('parameters') or []) + list(row.get('lists') or [])))
    resource_ids.append(f"feature_list_{row['id']}")
    resources = []
    for resource_id in resource_ids:
        try:
            resource = _admin_resource_def(resource_id)
        except HTTPException:
            continue
        path = Path(resource['path'])
        resources.append({
            'id': resource['id'],
            'label': resource['label'],
            'format': resource['format'],
            'write': bool(resource.get('write', False)),
            'path': _admin_relative_path(path),
            'exists': path.exists(),
        })
    row['resources'] = resources
    return row


def _admin_read_text(path: Path, limit_bytes: int = 768_000) -> str:
    if path.is_dir():
        listing = []
        for item in sorted(path.glob('*'))[:200]:
            listing.append({'name': item.name, 'type': 'dir' if item.is_dir() else 'file'})
        return json.dumps({'path': _admin_relative_path(path), 'entries': listing}, ensure_ascii=False, indent=2)
    if not path.exists():
        return ''
    return path.read_bytes()[:limit_bytes].decode('utf-8', errors='replace')


def _admin_write_resource(resource: dict[str, Any], content: str) -> None:
    if not bool(resource.get('write', False)):
        raise HTTPException(status_code=403, detail='resource_read_only')
    path = Path(resource['path'])
    fmt = str(resource.get('format') or '')
    if fmt == 'json':
        parsed = json.loads(content or '{}')
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + '.tmp')
        tmp.write_text(json.dumps(parsed, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        tmp.replace(path)
        return
    if fmt == 'yaml':
        yaml.safe_load(content or '{}')
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + '.tmp')
        tmp.write_text(content, encoding='utf-8')
        tmp.replace(path)
        return
    raise HTTPException(status_code=400, detail='unsupported_resource_format')


def _feature_log_lines(feature: dict[str, Any], limit: int = 120) -> list[str]:
    keywords = [str(x).lower() for x in list(feature.get('log_keywords') or []) if str(x or '').strip()]
    lines = safe_log_excerpt(AUDIT_PATH, limit=800) + safe_log_excerpt(QQ_LOG_PATH, limit=800)
    if keywords:
        lines = [line for line in lines if any(keyword in line.lower() for keyword in keywords)]
    return lines[-limit:]


def _admin_load_arsenal_catalog() -> dict[str, Any]:
    data = arsenal_catalog.shop_front_config()
    return data if isinstance(data, dict) else {'version': 1, 'products': [], 'entries': []}


def _admin_save_arsenal_catalog(data: dict[str, Any]) -> None:
    arsenal_catalog._write_shop_front_payload(data)


def _normalize_admin_product(raw: dict[str, Any]) -> dict[str, Any]:
    product = dict(raw)
    sku = str(product.get('sku') or '').strip()
    name = str(product.get('name') or '').strip()
    category = str(product.get('category') or '').strip()
    if not sku or not name or not category:
        raise HTTPException(status_code=400, detail='sku_name_category_required')
    product['sku'] = sku
    product['name'] = name
    product['category'] = category
    product['status'] = str(product.get('status') or 'available').strip() or 'available'
    if 'base_price_cny' in product and product.get('base_price_cny') not in ('', None):
        try:
            product['base_price_cny'] = float(product.get('base_price_cny'))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail='base_price_cny_invalid')
    raw_paths = product.get('image_paths')
    if isinstance(raw_paths, str):
        product['image_paths'] = [line.strip() for line in raw_paths.splitlines() if line.strip()]
    elif isinstance(raw_paths, list):
        product['image_paths'] = [str(item or '').strip() for item in raw_paths if str(item or '').strip()]
    else:
        product['image_paths'] = []
    product.setdefault('source', 'manual')
    product.setdefault('source_detail', '管理后台维护')
    product['updated_at'] = beijing_iso()
    return product


def _admin_remove_sku_from_shop_front(sku: str) -> None:
    config = arsenal_catalog.shop_front_config()
    entries = []
    for entry in config.get('entries') if isinstance(config.get('entries'), list) else []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get('sku') or '') == sku:
            continue
        if isinstance(entry.get('skus'), list):
            row = dict(entry)
            row['skus'] = [item for item in row['skus'] if str(item or '') != sku]
            entries.append(row)
            continue
        entries.append(entry)
    config['entries'] = entries
    arsenal_catalog._write_shop_front_payload(config)


def _admin_memory_actor(request: Request, body: dict[str, Any] | None = None) -> str:
    if body:
        actor = str(body.get('actor_user_id') or '').strip()
        if actor:
            return actor
    return str(request.headers.get('X-QQMA-Actor-User-Id') or request.query_params.get('actor_user_id') or '534612161').strip()


def _admin_candidate_ids(value: Any) -> list[str]:
    if isinstance(value, str):
        return [item.strip() for item in value.split(',') if item.strip()]
    if isinstance(value, list):
        return [str(item or '').strip() for item in value if str(item or '').strip()]
    return []


@app.get('/admin', response_class=HTMLResponse)
async def admin_home():
    if not admin_enabled():
        raise HTTPException(status_code=404, detail='admin_disabled')
    if not admin_token():
        return HTMLResponse('admin token not configured', status_code=503)
    return HTMLResponse('''<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Alyx Control</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #101217;
      --panel: #171a22;
      --panel-2: #20242f;
      --line: #323746;
      --text: #eceff6;
      --muted: #9aa4b5;
      --accent: #df6f9f;
      --accent-2: #67d7c7;
      --warn: #f4b86a;
      --danger: #ff6b7a;
      --ok: #74df95;
    }
    * { box-sizing: border-box; }
    body { margin: 0; min-height: 100vh; background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif; }
    button, input, textarea, select { font: inherit; }
    button { border: 1px solid var(--line); background: var(--panel-2); color: var(--text); padding: 8px 11px; border-radius: 8px; cursor: pointer; }
    button.primary { border-color: color-mix(in srgb, var(--accent) 65%, var(--line)); background: color-mix(in srgb, var(--accent) 24%, var(--panel-2)); }
    button.danger { border-color: color-mix(in srgb, var(--danger) 65%, var(--line)); color: #ffd7dc; }
    input, textarea, select { width: 100%; border: 1px solid var(--line); border-radius: 8px; background: #0d0f14; color: var(--text); padding: 9px 10px; min-width: 0; }
    textarea { min-height: 220px; resize: vertical; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; line-height: 1.45; }
    h1, h2, h3 { margin: 0; letter-spacing: 0; }
    h1 { font-size: 20px; }
    h2 { font-size: 18px; }
    h3 { font-size: 15px; color: var(--muted); font-weight: 600; }
    .hidden { display: none !important; }
    .login { max-width: 420px; margin: 12vh auto; background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 22px; }
    .login h1 { margin-bottom: 8px; }
    .login form { display: grid; grid-template-columns: 1fr auto; gap: 10px; margin-top: 18px; }
    .shell { min-height: 100vh; display: grid; grid-template-columns: 270px minmax(0, 1fr); }
    .side { border-right: 1px solid var(--line); background: #0d0f14; padding: 16px; position: sticky; top: 0; height: 100vh; overflow: auto; }
    .brand { display: flex; align-items: center; justify-content: space-between; margin-bottom: 16px; }
    .brand-mark { width: 34px; height: 34px; border-radius: 8px; background: linear-gradient(135deg, var(--accent), var(--accent-2)); display: grid; place-items: center; color: #0d0f14; font-weight: 800; }
    .nav { display: grid; gap: 6px; }
    .nav button { text-align: left; display: grid; gap: 3px; padding: 10px; background: transparent; }
    .nav button.active { background: var(--panel); border-color: color-mix(in srgb, var(--accent) 58%, var(--line)); }
    .nav-name { font-weight: 650; }
    .nav-meta { color: var(--muted); font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .main { min-width: 0; padding: 18px; }
    .topbar { display: flex; gap: 12px; align-items: center; justify-content: space-between; margin-bottom: 16px; }
    .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
    .hidden { display: none; }
    .status-ok { color: var(--ok); }
    .status-error { color: var(--danger); }
    .muted { color: var(--muted); }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; }
    .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 14px; }
    .metric { background: var(--panel-2); border: 1px solid var(--line); border-radius: 8px; padding: 12px; }
    .metric .label { font-size: 12px; color: var(--muted); margin-bottom: 4px; }
    .metric .value { font-size: 16px; font-weight: 600; word-break: break-word; }
    .tabs { display: flex; gap: 8px; border-bottom: 1px solid var(--line); margin: 14px 0; overflow-x: auto; }
    .tabs button { border-bottom-left-radius: 0; border-bottom-right-radius: 0; border-bottom-color: transparent; white-space: nowrap; }
    .tabs button.active { background: color-mix(in srgb, var(--accent) 18%, var(--panel-2)); border-color: color-mix(in srgb, var(--accent) 55%, var(--line)); }
    .split { display: grid; grid-template-columns: minmax(240px, 360px) minmax(0, 1fr); gap: 12px; }
    .resource-list { display: grid; gap: 8px; }
    .resource-list button { text-align: left; }
    .table-wrap { overflow: auto; border: 1px solid var(--line); border-radius: 8px; }
    table { width: 100%; border-collapse: collapse; min-width: 820px; }
    th, td { border-bottom: 1px solid var(--line); padding: 9px; text-align: left; vertical-align: top; }
    th { color: var(--muted); font-weight: 600; background: #12151c; }
    .thumb { width: 72px; height: 54px; border: 1px dashed var(--line); border-radius: 8px; display: grid; place-items: center; color: var(--muted); font-size: 12px; background: #0d0f14; }
    .form-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }
    .form-grid label { display: grid; gap: 6px; color: var(--muted); font-size: 12px; }
    .form-wide { grid-column: 1 / -1; }
    .memory-toolbar { display: grid; grid-template-columns: 150px 120px minmax(180px, 1fr) minmax(180px, 1fr); gap: 10px; align-items: end; margin-bottom: 12px; }
    .memory-toolbar label { display: grid; gap: 6px; color: var(--muted); font-size: 12px; }
    .memory-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
    .memory-list { display: grid; gap: 10px; }
    .memory-item { display: grid; grid-template-columns: 28px minmax(0, 1fr); gap: 10px; background: var(--panel-2); border: 1px solid var(--line); border-radius: 8px; padding: 12px; }
    .memory-head { display: flex; flex-wrap: wrap; gap: 7px; align-items: center; margin-bottom: 8px; }
    .pill { border: 1px solid var(--line); border-radius: 999px; padding: 2px 8px; color: var(--muted); font-size: 12px; background: #12151c; }
    .memory-text { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.48; }
    .memory-source { color: var(--muted); font-size: 12px; margin-top: 8px; overflow-wrap: anywhere; }
    pre { white-space: pre-wrap; word-break: break-word; background: #090b10; color: #dce4f2; padding: 12px; border-radius: 8px; min-height: 80px; max-height: 520px; overflow: auto; }
    @media (max-width: 840px) {
      .shell { grid-template-columns: 1fr; }
      .side { position: static; height: auto; }
      .split, .form-grid, .memory-toolbar { grid-template-columns: 1fr; }
      .login { margin: 18px; }
      .login form { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <section id="loginPanel" class="login">
    <h1>Alyx Control</h1>
    <div class="muted">QQAgent 功能维护台</div>
    <form id="loginForm">
      <input id="adminToken" type="password" placeholder="Admin Token" autocomplete="off" />
      <button class="primary" id="loginButton" type="submit">登录</button>
    </form>
    <p id="loginMessage" class="muted"></p>
  </section>

  <section id="dashboardPanel" class="shell hidden">
    <aside class="side">
      <div class="brand">
        <div class="row"><div class="brand-mark">A</div><div><h1>Alyx</h1><div class="muted">QQAgent Admin</div></div></div>
      </div>
      <div id="featureNav" class="nav"></div>
    </aside>

    <main class="main">
      <div class="topbar">
        <div>
          <h2 id="featureTitle">控制台</h2>
          <div id="featureSummary" class="muted">已登录</div>
        </div>
        <div class="row">
          <button type="button" id="reloadStatusButton">刷新</button>
          <button type="button" id="logoutButton">退出</button>
        </div>
      </div>

      <section id="overviewPanel" class="panel">
        <div class="row" style="justify-content: space-between; margin-bottom: 10px;">
          <h3>运行状态</h3>
          <span id="sessionState" class="status-ok">已登录</span>
        </div>
        <div id="statusGrid" class="grid">
          <div class="metric"><div class="label">服务</div><div class="value" id="serviceValue">-</div></div>
          <div class="metric"><div class="label">后端模式</div><div class="value" id="backendModeValue">-</div></div>
          <div class="metric"><div class="label">会话模式</div><div class="value" id="conversationModeValue">-</div></div>
          <div class="metric"><div class="label">异步回复</div><div class="value" id="asyncEnabledValue">-</div></div>
          <div class="metric"><div class="label">持久后端</div><div class="value" id="persistentBackendValue">-</div></div>
          <div class="metric"><div class="label">NapCat</div><div class="value" id="napcatHealthValue">-</div></div>
        </div>
      </section>

      <div class="tabs">
        <button type="button" id="tabResources" class="active">参数 / 列表</button>
        <button type="button" id="tabArsenal">军火库商品</button>
        <button type="button" id="tabMemoryReview">记忆审核</button>
        <button type="button" id="tabLogs">日志</button>
      </div>

      <section id="resourcesPanel" class="split">
        <div class="panel">
          <h3>维护资源</h3>
          <div id="resourceList" class="resource-list" style="margin-top: 10px;"></div>
        </div>
        <div class="panel">
          <div class="row" style="justify-content: space-between; margin-bottom: 10px;">
            <h3 id="resourceTitle">请选择资源</h3>
            <div class="row">
              <button type="button" id="reloadResourceButton">重载</button>
              <button type="button" class="primary" id="saveResourceButton">保存</button>
            </div>
          </div>
          <textarea id="resourceEditor" spellcheck="false"></textarea>
          <div id="resourceMeta" class="muted" style="margin-top: 8px;"></div>
        </div>
      </section>

      <section id="arsenalPanel" class="hidden">
        <div class="panel">
          <div class="row" style="justify-content: space-between; margin-bottom: 12px;">
            <h3>商品维护</h3>
            <button type="button" class="primary" id="newProductButton">新商品</button>
          </div>
          <div class="form-grid">
            <label>SKU<input id="productSku" /></label>
            <label>名称<input id="productName" /></label>
            <label>分类<select id="productCategory"></select></label>
            <label>人民币价格<input id="productPrice" inputmode="decimal" /></label>
            <label>状态<select id="productStatus"><option value="available">available</option><option value="expired">expired</option><option value="hidden">hidden</option></select></label>
            <label>自助下单<select id="productOrderEnabled"><option value="">默认</option><option value="true">true</option><option value="false">false</option></select></label>
            <label class="form-wide">图片路径，每行一个<textarea id="productImages" style="min-height: 82px;"></textarea></label>
            <label class="form-wide">商品 JSON<textarea id="productJson" style="min-height: 120px;"></textarea></label>
          </div>
          <div class="row" style="margin-bottom: 12px;">
            <button type="button" class="primary" id="saveProductButton">保存商品</button>
            <button type="button" class="danger" id="deleteProductButton">删除商品</button>
          </div>
          <div class="table-wrap"><table><thead><tr><th>图</th><th>SKU</th><th>名称</th><th>分类</th><th>价格</th><th>状态</th><th>图片路径</th><th>操作</th></tr></thead><tbody id="productRows"></tbody></table></div>
        </div>
      </section>

      <section id="memoryReviewPanel" class="hidden">
        <div class="panel">
          <div class="row" style="justify-content: space-between; margin-bottom: 12px;">
            <h3>候选审核</h3>
            <span id="memoryReviewSummary" class="muted">等待加载。</span>
          </div>
          <div class="memory-toolbar">
            <label>状态<select id="memoryReviewStatus"><option value="pending_review">pending_review</option><option value="approved">approved</option><option value="rejected">rejected</option><option value="applied">applied</option><option value="">全部</option></select></label>
            <label>数量<input id="memoryReviewLimit" type="number" min="1" max="240" value="80" /></label>
            <label>操作者 QQ<input id="memoryReviewActor" value="534612161" /></label>
            <label>原因<input id="memoryReviewReason" placeholder="review reason" /></label>
          </div>
          <div class="memory-actions">
            <button type="button" class="primary" id="memoryReviewReloadButton">刷新候选</button>
            <button type="button" id="memoryReviewApproveButton">批准选中</button>
            <button type="button" class="danger" id="memoryReviewRejectButton">拒绝选中</button>
            <button type="button" id="memoryReviewApplyButton">写回 approved</button>
            <button type="button" class="danger" id="memoryReviewRollbackButton">回滚上一条审核</button>
          </div>
          <div id="memoryReviewStatusLine" class="muted" style="margin-bottom: 10px;"></div>
          <div id="memoryReviewList" class="memory-list"></div>
        </div>
      </section>

      <section id="logsPanel" class="hidden panel">
        <div class="row" style="justify-content: space-between; margin-bottom: 10px;">
          <h3>功能日志</h3>
          <button type="button" id="reloadLogsButton">刷新日志</button>
        </div>
        <pre id="logOutput">等待加载。</pre>
      </section>

      <section class="panel" style="margin-top: 12px;">
        <h3>原始响应</h3>
        <pre id="apiOutput">等待操作。</pre>
      </section>
    </main>
  </section>

  <script>
    const TOKEN_KEY = 'qqagent_admin_token';
    let features = [];
    let currentFeatureId = 'runtime';
    let currentResourceId = '';
    let currentTab = 'resources';
    let arsenalProducts = [];
    let editingSku = '';
    let memoryReviewItems = [];

    function el(id) { return document.getElementById(id); }
    function setText(id, value) { const node = el(id); if (node) node.textContent = value; }
    function escapeHtml(value) {
      return String(value ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
    }
    function getStoredToken() { return sessionStorage.getItem(TOKEN_KEY) || ''; }
    function setStoredToken(token) { sessionStorage.setItem(TOKEN_KEY, token); }
    function clearStoredToken() { sessionStorage.removeItem(TOKEN_KEY); }
    function request(path, options = {}) {
      const headers = Object.assign({ 'X-QQAgent-Admin-Token': getStoredToken() }, options.headers || {});
      return fetch(path, Object.assign({}, options, { headers }));
    }
    async function readText(res) { try { return await res.text(); } catch (e) { return String(e); } }
    function output(status, text) { setText('apiOutput', '状态: ' + status + '\\n\\n' + text); }
    function formatValue(value) {
      if (value === true) return '是';
      if (value === false) return '否';
      if (value === 'ok') return '正常';
      if (value === 'unavailable' || value === 'down') return '不可用';
      if (value === 'degraded') return '异常';
      return String(value ?? '-');
    }
    function showLogin(message, isError) {
      el('loginPanel').classList.remove('hidden');
      el('dashboardPanel').classList.add('hidden');
      const node = el('loginMessage');
      node.textContent = message || '请输入管理口令。';
      node.className = isError ? 'status-error' : 'muted';
    }
    function showDashboard(message) {
      el('loginPanel').classList.add('hidden');
      el('dashboardPanel').classList.remove('hidden');
      setText('sessionState', message || '已登录');
    }
    function renderStatus(data) {
      setText('serviceValue', formatValue(data.service));
      setText('backendModeValue', formatValue(data.backend_mode));
      setText('conversationModeValue', formatValue(data.conversation_mode));
      setText('asyncEnabledValue', formatValue(data.async_enabled));
      setText('persistentBackendValue', formatValue(data.persistent_backend_enabled));
      setText('napcatHealthValue', formatValue(data.napcat_api_health));
    }
    function renderFeatures() {
      const nav = el('featureNav');
      nav.innerHTML = '';
      for (const feature of features) {
        const btn = document.createElement('button');
        btn.className = feature.id === currentFeatureId ? 'active' : '';
        btn.innerHTML = '<span class="nav-name"></span><span class="nav-meta"></span>';
        btn.querySelector('.nav-name').textContent = feature.name;
        btn.querySelector('.nav-meta').textContent = feature.summary;
        btn.addEventListener('click', () => selectFeature(feature.id));
        nav.appendChild(btn);
      }
    }
    function activeFeature() {
      return features.find(item => item.id === currentFeatureId) || features[0] || {};
    }
    function renderFeatureDetail() {
      const feature = activeFeature();
      setText('featureTitle', feature.name || '控制台');
      setText('featureSummary', feature.summary || '');
      el('tabArsenal').classList.toggle('hidden', currentFeatureId !== 'arsenal');
      el('tabMemoryReview').classList.toggle('hidden', currentFeatureId !== 'memory_review');
      if (currentFeatureId !== 'arsenal' && currentTab === 'arsenal') currentTab = 'resources';
      if (currentFeatureId !== 'memory_review' && currentTab === 'memory_review') currentTab = 'resources';
      if (currentFeatureId === 'memory_review') currentTab = 'memory_review';
      showTab(currentTab);
      const list = el('resourceList');
      list.innerHTML = '';
      for (const resource of feature.resources || []) {
        const btn = document.createElement('button');
        btn.textContent = resource.label + ' · ' + resource.format + (resource.write ? ' · 可写' : ' · 只读');
        btn.addEventListener('click', () => loadResource(resource.id));
        list.appendChild(btn);
      }
      if ((feature.resources || []).length) {
        loadResource(feature.resources[0].id);
      } else {
        setText('resourceTitle', '无维护资源');
        el('resourceEditor').value = '';
      }
      loadLogs();
      if (currentFeatureId === 'arsenal') loadArsenal();
      if (currentFeatureId === 'memory_review') loadMemoryReview();
    }
    function selectFeature(id) {
      currentFeatureId = id;
      renderFeatures();
      renderFeatureDetail();
    }
    function showTab(tab) {
      currentTab = tab;
      el('resourcesPanel').classList.toggle('hidden', tab !== 'resources');
      el('arsenalPanel').classList.toggle('hidden', tab !== 'arsenal');
      el('memoryReviewPanel').classList.toggle('hidden', tab !== 'memory_review');
      el('logsPanel').classList.toggle('hidden', tab !== 'logs');
      el('tabResources').classList.toggle('active', tab === 'resources');
      el('tabArsenal').classList.toggle('active', tab === 'arsenal');
      el('tabMemoryReview').classList.toggle('active', tab === 'memory_review');
      el('tabLogs').classList.toggle('active', tab === 'logs');
    }
    async function loadFeatures() {
      const res = await request('/admin/api/features');
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
      if (res.status !== 200) throw new Error(text);
      const data = JSON.parse(text);
      features = data.features || [];
      renderFeatures();
      renderFeatureDetail();
    }
    async function loadResource(resourceId) {
      currentResourceId = resourceId || currentResourceId;
      if (!currentResourceId) return;
      const res = await request('/admin/api/resources/' + encodeURIComponent(currentResourceId));
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
      if (res.status !== 200) return;
      const data = JSON.parse(text);
      setText('resourceTitle', data.label || data.id);
      setText('resourceMeta', (data.path || '') + ' · ' + (data.format || '') + (data.write ? ' · 可写' : ' · 只读'));
      el('resourceEditor').value = data.content || '';
      el('saveResourceButton').disabled = !data.write;
    }
    async function saveResource() {
      if (!currentResourceId) return;
      const res = await request('/admin/api/resources/' + encodeURIComponent(currentResourceId), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: el('resourceEditor').value })
      });
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
    }
    async function loadLogs() {
      const res = await request('/admin/api/features/' + encodeURIComponent(currentFeatureId) + '/logs');
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
      if (res.status !== 200) return;
      const data = JSON.parse(text);
      setText('logOutput', (data.lines || []).join('\\n') || '暂无日志。');
    }
    function renderProductOptions(categories) {
      el('productCategory').innerHTML = '';
      for (const row of categories || []) {
        const opt = document.createElement('option');
        opt.value = row.id;
        opt.textContent = row.label + ' (' + row.id + ')';
        el('productCategory').appendChild(opt);
      }
    }
    function renderProducts() {
      const body = el('productRows');
      body.innerHTML = '';
      for (const product of arsenalProducts) {
        const tr = document.createElement('tr');
        const images = Array.isArray(product.image_paths) ? product.image_paths.filter(Boolean) : [];
        const cells = [
          '<div class="thumb">' + (images.length ? '已配置' : '图片位') + '</div>',
          product.sku || '',
          product.name || '',
          product.category || '',
          product.base_price_cny ?? '',
          product.status || '',
          images.join('\\n'),
          ''
        ];
        cells.forEach((value, idx) => {
          const td = document.createElement('td');
          if (idx === 0) td.innerHTML = value; else td.textContent = String(value);
          tr.appendChild(td);
        });
        const edit = document.createElement('button');
        edit.textContent = '编辑';
        edit.addEventListener('click', () => editProduct(product));
        tr.lastChild.appendChild(edit);
        body.appendChild(tr);
      }
    }
    function editProduct(product) {
      editingSku = product.sku || '';
      el('productSku').value = product.sku || '';
      el('productName').value = product.name || '';
      el('productCategory').value = product.category || 'tank';
      el('productPrice').value = product.base_price_cny ?? '';
      el('productStatus').value = product.status || 'available';
      el('productOrderEnabled').value = product.order_enabled === true ? 'true' : product.order_enabled === false ? 'false' : '';
      el('productImages').value = Array.isArray(product.image_paths) ? product.image_paths.join('\\n') : '';
      el('productJson').value = JSON.stringify(product, null, 2);
    }
    function newProduct() {
      editingSku = '';
      const product = { sku: '', name: '', category: 'tank', base_price_cny: '', status: 'available', order_enabled: false, image_paths: [] };
      editProduct(product);
    }
    async function loadArsenal() {
      const res = await request('/admin/api/arsenal/catalog');
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
      if (res.status !== 200) return;
      const data = JSON.parse(text);
      renderProductOptions(data.categories || []);
      arsenalProducts = data.products || [];
      renderProducts();
      if (!editingSku && arsenalProducts[0]) editProduct(arsenalProducts[0]);
    }
    function productFromForm() {
      let product = {};
      try { product = JSON.parse(el('productJson').value || '{}'); } catch (e) { product = {}; }
      product.sku = el('productSku').value.trim();
      product.name = el('productName').value.trim();
      product.category = el('productCategory').value;
      product.status = el('productStatus').value;
      product.image_paths = el('productImages').value.split('\\n').map(x => x.trim()).filter(Boolean);
      if (el('productPrice').value.trim()) product.base_price_cny = Number(el('productPrice').value.trim());
      const enabled = el('productOrderEnabled').value;
      if (enabled === 'true') product.order_enabled = true;
      if (enabled === 'false') product.order_enabled = false;
      return product;
    }
    async function saveProduct() {
      const product = productFromForm();
      const res = await request('/admin/api/arsenal/products', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(product)
      });
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
      if (res.status === 200) { editingSku = product.sku; await loadArsenal(); }
    }
    async function deleteProduct() {
      const sku = el('productSku').value.trim();
      if (!sku || !confirm('删除商品 ' + sku + '？')) return;
      const res = await request('/admin/api/arsenal/products/' + encodeURIComponent(sku), { method: 'DELETE' });
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
      if (res.status === 200) { editingSku = ''; newProduct(); await loadArsenal(); }
    }
    function selectedMemoryCandidateIds() {
      return Array.from(document.querySelectorAll('input[data-memory-candidate]:checked')).map(input => input.value);
    }
    function setMemoryReviewStatus(text, isError) {
      const node = el('memoryReviewStatusLine');
      node.textContent = text || '';
      node.className = isError ? 'status-error' : 'muted';
    }
    function renderMemoryReview() {
      const root = el('memoryReviewList');
      if (!memoryReviewItems.length) {
        root.innerHTML = '<div class="metric"><div class="value">暂无候选</div><div class="label">当前筛选没有可显示记录</div></div>';
        return;
      }
      root.innerHTML = memoryReviewItems.map(item => {
        const cid = escapeHtml(item.candidate_id || '');
        const text = escapeHtml(item.text || item.evidence_text || '');
        const source = escapeHtml(item.source || item.message_id || '');
        return '<article class="memory-item">' +
          '<input type="checkbox" data-memory-candidate value="' + cid + '" aria-label="select ' + cid + '">' +
          '<div><div class="memory-head">' +
          '<strong>' + cid + '</strong>' +
          '<span class="pill">' + escapeHtml(item.status || '') + '</span>' +
          '<span class="pill">' + escapeHtml(item.candidate_type || '') + '</span>' +
          '<span class="pill">user ' + escapeHtml(item.user_id || '') + '</span>' +
          '<span class="pill">conf ' + escapeHtml(item.confidence ?? '') + '</span>' +
          '</div><div class="memory-text">' + text + '</div>' +
          '<div class="memory-source">' + source + '</div>' +
          '<div class="row" style="margin-top:10px;"><button type="button" data-memory-action="approve" data-id="' + cid + '">批准</button><button type="button" class="danger" data-memory-action="reject" data-id="' + cid + '">拒绝</button></div>' +
          '</div></article>';
      }).join('');
      document.querySelectorAll('button[data-memory-action]').forEach(button => {
        button.addEventListener('click', () => reviewMemoryCandidates([button.dataset.id], button.dataset.memoryAction, button.dataset.memoryAction === 'approve'));
      });
    }
    async function loadMemoryReview() {
      setMemoryReviewStatus('加载中', false);
      const params = new URLSearchParams({ status: el('memoryReviewStatus').value, limit: el('memoryReviewLimit').value });
      const res = await request('/admin/api/memory-review/candidates?' + params.toString());
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
      if (res.status !== 200) {
        setMemoryReviewStatus(text || '加载失败', true);
        return;
      }
      const data = JSON.parse(text);
      memoryReviewItems = data.candidates || [];
      setText('memoryReviewSummary', 'returned ' + (data.returned || 0) + ' / total ' + (data.total || 0));
      setMemoryReviewStatus('已加载 ' + memoryReviewItems.length + ' 条候选', false);
      renderMemoryReview();
    }
    async function reviewMemoryCandidates(ids, action, applyApproved) {
      ids = (ids || []).filter(Boolean);
      if (!ids.length) {
        setMemoryReviewStatus('没有选中候选', true);
        return;
      }
      const res = await request('/admin/api/memory-review/review', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          actor_user_id: el('memoryReviewActor').value.trim(),
          candidate_ids: ids,
          action,
          reason: el('memoryReviewReason').value || action,
          apply_approved: Boolean(applyApproved),
        })
      });
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
      if (res.status !== 200) {
        setMemoryReviewStatus(text || '审核失败', true);
        return;
      }
      const data = JSON.parse(text);
      const applied = data.applied ? ', 写回 ' + (data.applied.applied || 0) : '';
      setMemoryReviewStatus('更新 ' + ((data.review || {}).updated || 0) + applied, false);
      await loadMemoryReview();
    }
    async function applyApprovedMemory() {
      const res = await request('/admin/api/memory-review/apply-approved', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ actor_user_id: el('memoryReviewActor').value.trim() })
      });
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
      if (res.status !== 200) {
        setMemoryReviewStatus(text || '写回失败', true);
        return;
      }
      const data = JSON.parse(text);
      setMemoryReviewStatus('写回 ' + (data.applied || 0) + '，跳过 ' + (data.skipped || 0), false);
      await loadMemoryReview();
    }
    async function rollbackMemoryReview() {
      if (!confirm('回滚上一条记忆审核审计事件？')) return;
      const res = await request('/admin/api/memory-review/rollback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ actor_user_id: el('memoryReviewActor').value.trim(), audit_event_index: -1 })
      });
      const text = await readText(res);
      output(res.status + ' ' + res.statusText, text);
      if (res.status !== 200) {
        setMemoryReviewStatus(text || '回滚失败', true);
        return;
      }
      const data = JSON.parse(text);
      setMemoryReviewStatus('已恢复 ' + (data.restored || 0), false);
      await loadMemoryReview();
    }
    async function login(event) {
      if (event) event.preventDefault();
      const token = (el('adminToken').value || '').trim();
      if (!token) { showLogin('管理口令无效', true); return; }
      try {
        const res = await fetch('/admin/api/status', { headers: { 'X-QQAgent-Admin-Token': token } });
        const text = await readText(res);
        output(res.status + ' ' + res.statusText, text);
        if (res.status === 200) {
          setStoredToken(token);
          showDashboard('已登录');
          renderStatus(JSON.parse(text));
          el('adminToken').value = '';
          await loadFeatures();
          return;
        }
        clearStoredToken();
        showLogin('管理口令无效', true);
      } catch (e) {
        clearStoredToken();
        showLogin('登录请求失败', true);
      }
    }
    async function reloadStatus() {
      if (!getStoredToken()) { showLogin('请输入管理口令。', false); return; }
      try {
        const res = await request('/admin/api/status');
        const text = await readText(res);
        output(res.status + ' ' + res.statusText, text);
        if (res.status === 200) {
          showDashboard('已登录');
          renderStatus(JSON.parse(text));
          return;
        }
        if (res.status === 401 || res.status === 403) {
          clearStoredToken();
          showLogin('管理口令无效', true);
          return;
        }
        setText('sessionState', '已登录，但刷新状态失败');
      } catch (e) {
        setText('sessionState', '已登录，但请求失败');
      }
    }
    function logout() {
      clearStoredToken();
      el('adminToken').value = '';
      showLogin('已退出登录。', false);
    }
    window.addEventListener('error', function (e) {
      setText('apiOutput', '脚本错误: ' + (e && e.message ? e.message : String(e)));
    });
    el('loginForm').addEventListener('submit', login);
    el('reloadStatusButton').addEventListener('click', async () => { await reloadStatus(); await loadFeatures(); });
    el('logoutButton').addEventListener('click', logout);
    el('tabResources').addEventListener('click', () => showTab('resources'));
    el('tabArsenal').addEventListener('click', () => { showTab('arsenal'); loadArsenal(); });
    el('tabMemoryReview').addEventListener('click', () => { showTab('memory_review'); loadMemoryReview(); });
    el('tabLogs').addEventListener('click', () => { showTab('logs'); loadLogs(); });
    el('reloadResourceButton').addEventListener('click', () => loadResource(currentResourceId));
    el('saveResourceButton').addEventListener('click', saveResource);
    el('reloadLogsButton').addEventListener('click', loadLogs);
    el('newProductButton').addEventListener('click', newProduct);
    el('saveProductButton').addEventListener('click', saveProduct);
    el('deleteProductButton').addEventListener('click', deleteProduct);
    el('memoryReviewReloadButton').addEventListener('click', loadMemoryReview);
    el('memoryReviewStatus').addEventListener('change', loadMemoryReview);
    el('memoryReviewApproveButton').addEventListener('click', () => reviewMemoryCandidates(selectedMemoryCandidateIds(), 'approve', true));
    el('memoryReviewRejectButton').addEventListener('click', () => reviewMemoryCandidates(selectedMemoryCandidateIds(), 'reject', false));
    el('memoryReviewApplyButton').addEventListener('click', applyApprovedMemory);
    el('memoryReviewRollbackButton').addEventListener('click', rollbackMemoryReview);
    window.addEventListener('load', function () {
      if (getStoredToken()) {
        showDashboard('已登录');
        reloadStatus().then(loadFeatures).catch(() => showLogin('会话恢复失败', true));
      } else {
        showLogin('请输入管理口令。', false);
      }
    });
  </script>
</body>
</html>''')

@app.get('/admin/api/status')
async def admin_status(request: Request):
    ensure_admin_request(request)
    napcat_health = 'unknown'
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.get(NAPCAT_CFG['napcat']['api_base'])
            napcat_health = 'ok' if r.status_code < 500 else 'degraded'
    except Exception:
        napcat_health = 'down'
    return {
        'service': 'qqagent-unified',
        'backend_mode': (CFG.get('model_backend', {}) or {}).get('mode'),
        'conversation_mode': 'inprocess',
        'async_enabled': bool((CFG.get('async_reply', {}) or {}).get('enabled', False)),
        'persistent_backend_enabled': bool((CFG.get('persistent_backend', {}) or {}).get('enabled', False)),
        'napcat_api_health': napcat_health,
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


@app.get('/admin/api/features')
async def admin_features(request: Request):
    ensure_admin_request(request)
    return {'features': [_admin_feature_payload(feature) for feature in ADMIN_FEATURES]}


@app.get('/admin/api/features/{feature_id}/logs')
async def admin_feature_logs(feature_id: str, request: Request):
    ensure_admin_request(request)
    feature = _admin_feature_by_id(feature_id)
    return {'feature': feature['id'], 'lines': _feature_log_lines(feature)}


@app.get('/admin/api/resources/{resource_id}')
async def admin_resource_get(resource_id: str, request: Request):
    ensure_admin_request(request)
    resource = _admin_resource_def(resource_id)
    path = Path(resource['path'])
    return {
        'id': resource['id'],
        'label': resource['label'],
        'format': resource['format'],
        'write': bool(resource.get('write', False)),
        'path': _admin_relative_path(path),
        'exists': path.exists(),
        'content': _admin_read_text(path),
    }


@app.put('/admin/api/resources/{resource_id}')
async def admin_resource_put(resource_id: str, request: Request):
    ensure_admin_request(request)
    resource = _admin_resource_def(resource_id)
    body = await request.json()
    content = str(body.get('content') if isinstance(body, dict) else '')
    _admin_write_resource(resource, content)
    audit('admin_resource_updated', {'resource_id': resource['id'], 'path': _admin_relative_path(Path(resource['path']))})
    return {'ok': True, 'resource_id': resource['id']}


@app.get('/admin/api/memory-review/candidates')
async def admin_memory_review_candidates(request: Request, status: str = 'pending_review', limit: int = 80):
    ensure_admin_request(request)
    result = memory_offline_organizer.list_review_candidates(
        status=str(status or ''),
        limit=min(max(1, int(limit or 80)), 240),
    )
    return {'ok': True, **result}


@app.post('/admin/api/memory-review/review')
async def admin_memory_review_action(request: Request):
    ensure_admin_request(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json_object')
    candidate_ids = _admin_candidate_ids(body.get('candidate_ids'))
    if not candidate_ids:
        raise HTTPException(status_code=400, detail='missing_candidate_ids')
    action = str(body.get('action') or '').strip()
    result = memory_tool_api.memory_review(
        actor_user_id=_admin_memory_actor(request, body),
        candidate_ids=candidate_ids,
        action=action,
        reason=str(body.get('reason') or action),
    )
    if not result.get('ok'):
        status_code = 403 if result.get('reason') == 'unauthorized_reviewer' else 400
        return JSONResponse({'ok': False, 'review': result}, status_code=status_code)
    payload: dict[str, Any] = {'ok': True, 'review': result}
    if action == 'approve' and bool(body.get('apply_approved', False)):
        payload['applied'] = memory_tool_api.memory_apply_approved(actor_user_id=_admin_memory_actor(request, body))
    audit('admin_memory_review_action', {'action': action, 'candidate_ids': candidate_ids[:40], 'updated': result.get('updated')})
    return payload


@app.post('/admin/api/memory-review/apply-approved')
async def admin_memory_review_apply_approved(request: Request):
    ensure_admin_request(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    result = memory_tool_api.memory_apply_approved(actor_user_id=_admin_memory_actor(request, body))
    status_code = 200 if result.get('ok') else 403
    audit('admin_memory_review_apply_approved', {'ok': bool(result.get('ok')), 'applied': result.get('applied'), 'skipped': result.get('skipped')})
    return JSONResponse(result, status_code=status_code)


@app.post('/admin/api/memory-review/rollback')
async def admin_memory_review_rollback(request: Request):
    ensure_admin_request(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json_object')
    try:
        audit_event_index = int(body.get('audit_event_index', -1))
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_audit_event_index')
    result = memory_offline_organizer.rollback_review_event(
        actor_user_id=_admin_memory_actor(request, body),
        audit_event_index=audit_event_index,
    )
    status_code = 200 if result.get('ok') else 400
    audit('admin_memory_review_rollback', {'ok': bool(result.get('ok')), 'restored': result.get('restored')})
    return JSONResponse(result, status_code=status_code)


@app.get('/admin/api/arsenal/catalog')
async def admin_arsenal_catalog(request: Request):
    ensure_admin_request(request)
    data = _admin_load_arsenal_catalog()
    rows = data.get('products') if isinstance(data.get('products'), list) else []
    products = [dict(row) for row in rows if isinstance(row, dict)]
    products.sort(key=lambda item: (str(item.get('category') or ''), str(item.get('sku') or '')))
    return {
        'categories': [{'id': key, 'label': arsenal_catalog.category_label(key)} for key in arsenal_catalog.CATEGORY_ORDER],
        'products': products,
        'shop_front': arsenal_catalog.shop_front_config(),
    }


@app.post('/admin/api/arsenal/products')
async def admin_arsenal_product_save(request: Request):
    ensure_admin_request(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='product_object_required')
    product = _normalize_admin_product(body)
    data = _admin_load_arsenal_catalog()
    rows = data.get('products') if isinstance(data.get('products'), list) else []
    products = [dict(row) for row in rows if isinstance(row, dict)]
    replaced = False
    for idx, row in enumerate(products):
        if str(row.get('sku') or '') == product['sku']:
            products[idx] = product
            replaced = True
            break
    if not replaced:
        products.append(product)
    data['products'] = products
    _admin_save_arsenal_catalog(data)
    audit('admin_arsenal_product_saved', {'sku': product['sku'], 'replaced': replaced})
    return {'ok': True, 'sku': product['sku'], 'replaced': replaced, 'product': product}


@app.delete('/admin/api/arsenal/products/{sku}')
async def admin_arsenal_product_delete(sku: str, request: Request):
    ensure_admin_request(request)
    key = str(sku or '').strip()
    if not key:
        raise HTTPException(status_code=400, detail='sku_required')
    data = _admin_load_arsenal_catalog()
    rows = data.get('products') if isinstance(data.get('products'), list) else []
    before = len(rows) if isinstance(rows, list) else 0
    data['products'] = [dict(row) for row in rows if isinstance(row, dict) and str(row.get('sku') or '') != key]
    removed = before != len(data['products'])
    _admin_save_arsenal_catalog(data)
    _admin_remove_sku_from_shop_front(key)
    audit('admin_arsenal_product_deleted', {'sku': key, 'removed': removed})
    return {'ok': True, 'sku': key, 'removed': removed}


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
