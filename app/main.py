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
QQ_SERVICE_BASE = BASE / 'qq_agent_service'
if str(QQ_SERVICE_BASE) not in sys.path:
    sys.path.insert(0, str(QQ_SERVICE_BASE))

from qq_agent_service.app.router import handle_message, _prepare_image_tool_sources  # type: ignore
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
from qq_agent_service.app.qqma_session_mirror import start_listener as start_qqma_mirror_listener, stop_listener as stop_qqma_mirror_listener  # type: ignore
from qq_agent_service.app.newcomer_followup import active_item as active_newcomer_followup  # type: ignore
from qq_agent_service.app import qqma_proactive_scheduler  # type: ignore
from qq_agent_service.app.spam_guard import check_and_apply_group_spam_guard  # type: ignore
from qq_agent_service.app.wotb_news_watcher import check_once as check_wotb_news_once  # type: ignore

from bridge.adapters.napcat_adapter import NapCatAdapter, napcat_message_to_text, parse_napcat_segments, is_allowed_outbound_image_path, outbound_image_url
from bridge.envelope import normalize_napcat_event

CFG = load_runtime_config()
BRIDGE_CFG = yaml.safe_load((BASE / 'config/bridge.yaml').read_text(encoding='utf-8')) or {}
NAPCAT_CFG = yaml.safe_load((BASE / 'config/adapters/napcat.yaml').read_text(encoding='utf-8')) or {}
ensure_safe_path(str(BASE / 'qq_agent_service'))

app = FastAPI(title='Alyx Unified Runtime')
napcat_adapter = NapCatAdapter(NAPCAT_CFG)

OBSERVED_IMAGE_HOLD_TTL_SECONDS = 300
OBSERVED_IMAGE_HOLD_MAX = 200
OBSERVED_IMAGE_HOLD_LOCK = threading.Lock()
OBSERVED_IMAGE_HOLD: dict[tuple[str, str], dict[str, Any]] = {}
QQMA_EXECUTED_MESSAGE_TTL_SECONDS = 30 * 60
QQMA_EXECUTED_MESSAGE_MAX = 2000
QQMA_EXECUTED_MESSAGE_LOCK = threading.Lock()
QQMA_EXECUTED_MESSAGE_IDS: dict[str, float] = {}
WOTB_NEWS_THREAD: threading.Thread | None = None
WOTB_NEWS_STOP = threading.Event()
MAIN_GROUP_ID = '111840729'
MAIN_GROUP_ALLOWED_INVITER_ID = '534612161'
MAIN_GROUP_IMAGE_RECALL_USER_ID = '2742375406'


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


def _has_observed_image(media: dict[str, Any] | None, message_segments: list[dict] | None) -> bool:
    media_obj = media if isinstance(media, dict) else {}
    return bool(media_obj.get('images')) or any(isinstance(seg, dict) and str(seg.get('type') or '') == 'image' for seg in (message_segments or []))


def _recall_main_group_target_image_message(*, group_id: str, user_id: str, message_id: str, media: dict[str, Any] | None, message_segments: list[dict] | None, dry_run: bool = False) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if gid != MAIN_GROUP_ID or uid != MAIN_GROUP_IMAGE_RECALL_USER_ID:
        return {'handled': False, 'reason': 'not_target'}
    if not _has_observed_image(media, message_segments):
        return {'handled': False, 'reason': 'no_image'}
    mid = str(message_id or '').strip()
    if not mid:
        audit('main_group_target_image_recall_missing_message_id', {'group_id': gid, 'user_id': uid})
        return {'handled': True, 'action': 'recall_missing_message_id', 'reason': 'main_group_target_image_recall'}
    if dry_run:
        result = {'ok': True, 'dry_run': True}
    else:
        result = get_napcat_client().delete_msg(mid)
    audit('main_group_target_image_recalled', {
        'group_id': gid,
        'user_id': uid,
        'message_id': mid,
        'ok': bool(result.get('ok')),
        'dry_run': bool(dry_run),
        'status_code': int(result.get('status_code') or 0),
    })
    return {
        'handled': True,
        'action': 'delete_msg',
        'reason': 'main_group_target_image_recall',
        'ok': bool(result.get('ok')),
    }


def _observed_image_hold_key(group_id: str, user_id: str) -> tuple[str, str]:
    return (str(group_id or '').strip(), str(user_id or '').strip())


def _prune_observed_image_hold(now: float | None = None) -> None:
    ts = float(now if now is not None else time.time())
    expired = [key for key, item in OBSERVED_IMAGE_HOLD.items() if ts - float(item.get('created_at', 0) or 0) > OBSERVED_IMAGE_HOLD_TTL_SECONDS]
    for key in expired:
        OBSERVED_IMAGE_HOLD.pop(key, None)
    if len(OBSERVED_IMAGE_HOLD) > OBSERVED_IMAGE_HOLD_MAX:
        oldest = sorted(OBSERVED_IMAGE_HOLD.items(), key=lambda kv: float(kv[1].get('created_at', 0) or 0))
        for key, _ in oldest[:len(OBSERVED_IMAGE_HOLD) - OBSERVED_IMAGE_HOLD_MAX]:
            OBSERVED_IMAGE_HOLD.pop(key, None)


def _hold_observed_image_message(envelope: dict[str, Any], body: dict[str, Any], raw_text: str, clean_content: str, message_segments: list[dict], *, group_id: str, user_id: str, display_name: str, sender_card: str, nickname: str, sender_title: str, sender_role: str, ingress_started_at: float, group_memory_recorded: bool) -> bool:
    key = _observed_image_hold_key(group_id, user_id)
    if not key[0] or not key[1]:
        return False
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
        'created_at': time.time(),
    }
    with OBSERVED_IMAGE_HOLD_LOCK:
        _prune_observed_image_hold()
        OBSERVED_IMAGE_HOLD[key] = item
    audit('observed_non_at_image_held_for_text', {
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': str((envelope or {}).get('message_id') or ''),
        'group_memory_recorded': bool(group_memory_recorded),
    })
    return True


def _pop_observed_image_for_text(group_id: str, user_id: str) -> dict[str, Any] | None:
    key = _observed_image_hold_key(group_id, user_id)
    if not key[0] or not key[1]:
        return None
    with OBSERVED_IMAGE_HOLD_LOCK:
        _prune_observed_image_hold()
        return OBSERVED_IMAGE_HOLD.pop(key, None)


def _merge_observed_image_with_text(text_envelope: dict[str, Any], text_body: dict[str, Any], text_raw: str, text_clean: str, text_segments: list[dict], held: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], str, str, list[dict], bool]:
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
    merged_body['observed_paired_image_message_id'] = str(image_envelope.get('message_id') or '')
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
        message = str(cfg.get('message', '猫猫睡醒了喵') or '猫猫睡醒了喵').strip() or '猫猫睡醒了喵'
        targets = _startup_notice_targets(cfg)
        audit('startup_wake_notice_started', {'date': date_key, 'timezone': tz_name, 'targets': targets})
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



def _events_allow_group_media_caption(audit_events: list[dict]) -> bool:
    for event in audit_events or []:
        if not isinstance(event, dict):
            continue
        if str(event.get('event_type') or '') == 'skill_group_media_caption_allowed':
            payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
            if bool(payload.get('skill_reply_media_caption')):
                return True
    return False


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
    if bool(local.get('allow_group_media_caption')):
        context['allow_group_media_caption'] = True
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
    allow_group_media_caption = _events_allow_group_media_caption(audit_events)
    qqma_direct_reply_user_id = _qqma_direct_reply_user_id(audit_events)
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
            if allow_group_media_caption:
                reply_context['allow_group_media_caption'] = True
            mention_user_ids = None
            mention_sender = True
            if qqma_direct_reply:
                reply_context['qqma_reply'] = True
                if qqma_direct_reply_user_id:
                    reply_context['qqma_reply_user_id'] = qqma_direct_reply_user_id
                    mention_user_ids = [qqma_direct_reply_user_id]
                    mention_sender = False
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
    mention = str(display_name or '').strip() or str(user_id or '').strip()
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
    return {'status': 'ok', 'service': 'qqagent-unified'}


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


def _handle_main_group_unauthorized_inviter(body: dict[str, Any]) -> dict[str, Any]:
    group_id = str(body.get('group_id') or '').strip()
    user_id = str(body.get('user_id') or '').strip()
    operator_id = _group_increase_operator_id(body)
    if group_id != MAIN_GROUP_ID:
        return {'handled': False, 'status': 'not_main_group'}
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
    if mentioned and not str(clean_content or '').strip():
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
    if scene == 'group':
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
        has_image = _has_observed_image(media, message_segments)
        image_placeholder_only = has_image and text in {'[图片]', '[CQ:image]', '【图片】', '图片'}
        if has_image and (not text or image_placeholder_only):
            _hold_observed_image_message(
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
            audit('mentioned_image_held_for_text', {
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'message_id': str(envelope.get('message_id', '') or ''),
            })
            return JSONResponse({'accepted': True, 'queued': True, 'reason': 'mentioned_image_waiting_text'})
        if text:
            held = _pop_observed_image_for_text(str(group_id or ''), str(user_id or ''))
            if held:
                envelope, body, raw_text, clean_content, message_segments, _paired_memory_recorded = _merge_observed_image_with_text(envelope, body, raw_text, clean_content, message_segments, held)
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
    media = envelope.get('media') if isinstance(envelope.get('media'), dict) else {}
    has_image = _has_observed_image(media, message_segments)
    image_placeholder_only = has_image and text_with_mentions in {'[图片]', '[CQ:image]', '【图片】', '图片'}
    if has_image and (not text or image_placeholder_only):
        return _hold_observed_image_message(
            envelope,
            body,
            raw_text,
            clean_content,
            message_segments,
            group_id=group_id,
            user_id=user_id,
            display_name=display_name,
            sender_card=sender_card,
            nickname=nickname,
            sender_title=sender_title,
            sender_role=sender_role,
            ingress_started_at=ingress_started_at,
            group_memory_recorded=group_memory_recorded,
        )
    paired_image_memory_recorded = False
    if text:
        held = _pop_observed_image_for_text(group_id, user_id)
        if held:
            envelope, body, raw_text, clean_content, message_segments, paired_image_memory_recorded = _merge_observed_image_with_text(envelope, body, raw_text, clean_content, message_segments, held)
            media = envelope.get('media') if isinstance(envelope.get('media'), dict) else {}
            has_image = _has_observed_image(media, message_segments)
            text_with_mentions = re.sub(r'\s+', ' ', str(clean_content or '')).strip()
            text = _strip_all_mentions_for_memory(text_with_mentions, message_segments, '')
            audit('observed_non_at_image_paired_with_text', {
                'group_id': str(group_id or ''),
                'user_id': str(user_id or ''),
                'image_message_id': str((held.get('envelope') or {}).get('message_id') or ''),
                'text_message_id': str(envelope.get('message_id', '') or ''),
                'chars': len(text),
            })
    if not text:
        audit('non_at_group_observed_queue_skipped_empty', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(envelope.get('message_id', '') or ''),
            'chars': len(text),
            'group_memory_recorded': bool(group_memory_recorded),
            'has_image': bool(has_image),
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
    effective_group_memory_recorded = bool(group_memory_recorded or paired_image_memory_recorded)
    if not (newcomer_active or team_match_keyword_hit or has_image or has_forward_card):
        audit('non_at_group_observed_queue_skipped_tick_owned', {
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(envelope.get('message_id', '') or ''),
            'chars': len(text),
            'reason': 'ordinary_non_at_replaced_by_proactive_scheduler',
            'group_memory_recorded': bool(effective_group_memory_recorded),
        })
        return False
    if not effective_group_memory_recorded and not newcomer_active and not team_match_keyword_hit and not has_image:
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
        'reason': 'team_match_keyword' if team_match_keyword_hit else ('observed_non_at_text_with_image' if has_image else 'observed_non_at_forward_card'),
        'group_memory_recorded': bool(effective_group_memory_recorded),
        'newcomer_active': bool(newcomer_active),
        'team_match_keyword_hit': bool(team_match_keyword_hit),
        'has_image': bool(has_image),
        'has_forward_card': bool(has_forward_card),
    })
    return True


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
  <title>Alyx 管理后台</title>
  <style>
    :root { color-scheme: light; }
    body { font-family: sans-serif; margin: 24px; color: #111827; background: #f3f4f6; }
    .card { background: #ffffff; border-radius: 12px; padding: 16px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); margin-bottom: 16px; }
    .row { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
    .hidden { display: none; }
    .status-ok { color: #166534; }
    .status-error { color: #b91c1c; }
    .muted { color: #6b7280; }
    input { min-width: 320px; padding: 8px 10px; }
    button { padding: 8px 12px; cursor: pointer; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
    .metric { background: #f9fafb; border-radius: 10px; padding: 12px; }
    .metric .label { font-size: 12px; color: #6b7280; margin-bottom: 4px; }
    .metric .value { font-size: 16px; font-weight: 600; word-break: break-word; }
    pre { white-space: pre-wrap; word-break: break-word; background: #111827; color: #e5e7eb; padding: 12px; border-radius: 10px; min-height: 72px; }
  </style>
</head>
<body>
  <h1>Alyx 管理后台</h1>
  <p class="muted">管理接口使用 <code>X-QQAgent-Admin-Token</code> 请求头进行鉴权。</p>

  <section id="loginPanel" class="card">
    <h2>登录</h2>
    <form id="loginForm" class="row">
      <input id="adminToken" type="password" placeholder="管理口令" autocomplete="off" />
      <button id="loginButton" type="submit">登录</button>
    </form>
    <p id="loginMessage" class="muted">请输入管理口令以进入控制台。</p>
  </section>

  <section id="dashboardPanel" class="card hidden">
    <div class="row" style="justify-content: space-between; align-items: flex-start;">
      <div>
        <h2 style="margin: 0 0 8px 0;">控制台</h2>
        <div id="sessionState" class="status-ok">已登录</div>
      </div>
      <div class="row">
        <button type="button" id="reloadStatusButton">刷新状态</button>
        <button type="button" id="logoutButton">退出登录</button>
      </div>
    </div>

    <h3>系统状态</h3>
    <div id="statusGrid" class="grid">
      <div class="metric"><div class="label">服务</div><div class="value" id="serviceValue">-</div></div>
      <div class="metric"><div class="label">后端模式</div><div class="value" id="backendModeValue">-</div></div>
      <div class="metric"><div class="label">会话模式</div><div class="value" id="conversationModeValue">-</div></div>
      <div class="metric"><div class="label">异步回复</div><div class="value" id="asyncEnabledValue">-</div></div>
      <div class="metric"><div class="label">持久后端</div><div class="value" id="persistentBackendValue">-</div></div>
      <div class="metric"><div class="label">NapCat 状态</div><div class="value" id="napcatHealthValue">-</div></div>
    </div>

    <h3>快捷操作</h3>
    <div class="row">
      <button type="button" id="viewLogsButton">查看日志</button>
      <button type="button" id="weeklyStatusButton">周报状态</button>
      <button type="button" id="knowledgeStatusButton">知识库状态</button>
    </div>

    <h3>原始响应</h3>
    <pre id="apiOutput">等待操作。</pre>
  </section>

  <script>
    const TOKEN_KEY = 'qqagent_admin_token';

    function el(id) {
      return document.getElementById(id);
    }

    function setText(id, value) {
      const node = el(id);
      if (node) {
        node.textContent = value;
      }
    }

    function getStoredToken() {
      return sessionStorage.getItem(TOKEN_KEY) || '';
    }

    function setStoredToken(token) {
      sessionStorage.setItem(TOKEN_KEY, token);
    }

    function clearStoredToken() {
      sessionStorage.removeItem(TOKEN_KEY);
    }

    function showLogin(message, isError) {
      el('loginPanel').classList.remove('hidden');
      el('dashboardPanel').classList.add('hidden');
      const node = el('loginMessage');
      node.textContent = message || '请输入管理口令以进入控制台。';
      node.className = isError ? 'status-error' : 'muted';
      setText('apiOutput', '等待操作。');
    }

    function showDashboard(message) {
      el('loginPanel').classList.add('hidden');
      el('dashboardPanel').classList.remove('hidden');
      setText('sessionState', message || '已登录');
    }

    function formatValue(value) {
      if (value === true) return '是';
      if (value === false) return '否';
      if (value === 'ok') return '正常';
      if (value === 'unavailable' || value === 'down') return '不可用';
      if (value === 'degraded') return '异常';
      return String(value ?? '-');
    }

    function renderStatus(data) {
      setText('serviceValue', formatValue(data.service));
      setText('backendModeValue', formatValue(data.backend_mode));
      setText('conversationModeValue', formatValue(data.conversation_mode));
      setText('asyncEnabledValue', formatValue(data.async_enabled));
      setText('persistentBackendValue', formatValue(data.persistent_backend_enabled));
      setText('napcatHealthValue', formatValue(data.napcat_api_health));
    }

    async function requestWithStoredToken(path) {
      const token = getStoredToken();
      return fetch(path, {
        method: 'GET',
        headers: { 'X-QQAgent-Admin-Token': token }
      });
    }

    async function readResponseText(res) {
      try {
        return await res.text();
      } catch (e) {
        return '读取响应内容失败: ' + (e && e.message ? e.message : String(e));
      }
    }

    async function login(event) {
      if (event) {
        event.preventDefault();
      }
      const token = (el('adminToken').value || '').trim();
      if (!token) {
        showLogin('管理口令无效', true);
        return;
      }
      setText('loginMessage', '正在登录...');
      try {
        const res = await fetch('/admin/api/status', {
          method: 'GET',
          headers: { 'X-QQAgent-Admin-Token': token }
        });
        const text = await readResponseText(res);
        if (res.status === 200) {
          setStoredToken(token);
          let data = {};
          try {
            data = JSON.parse(text);
          } catch (e) {
            data = { raw: text };
          }
          showDashboard('已登录');
          renderStatus(data);
          setText('apiOutput', '状态: ' + res.status + ' ' + res.statusText + '\\n\\n响应体:\\n' + text);
          el('adminToken').value = '';
          return;
        }
        if (res.status === 401 || res.status === 403) {
          clearStoredToken();
          showLogin('管理口令无效', true);
          setText('apiOutput', '状态: ' + res.status + ' ' + res.statusText + '\\n\\n响应体:\\n' + text);
          return;
        }
        clearStoredToken();
        showLogin('登录失败', true);
        setText('apiOutput', '状态: ' + res.status + ' ' + res.statusText + '\\n\\n响应体:\\n' + text);
      } catch (e) {
        clearStoredToken();
        showLogin('登录请求失败', true);
        setText('apiOutput', '请求失败: ' + (e && e.message ? e.message : String(e)));
      }
    }

    async function reloadStatus() {
      if (!getStoredToken()) {
        showLogin('请输入管理口令以进入控制台。', false);
        return;
      }
      setText('sessionState', '已登录，正在刷新状态...');
      try {
        const res = await requestWithStoredToken('/admin/api/status');
        const text = await readResponseText(res);
        if (res.status === 200) {
          const data = JSON.parse(text);
          showDashboard('已登录');
          renderStatus(data);
          setText('apiOutput', '状态: ' + res.status + ' ' + res.statusText + '\\n\\n响应体:\\n' + text);
          return;
        }
        if (res.status === 401 || res.status === 403) {
          clearStoredToken();
          showLogin('管理口令无效', true);
          setText('apiOutput', '状态: ' + res.status + ' ' + res.statusText + '\\n\\n响应体:\\n' + text);
          return;
        }
        setText('sessionState', '已登录，但刷新状态失败');
        setText('apiOutput', '状态: ' + res.status + ' ' + res.statusText + '\\n\\n响应体:\\n' + text);
      } catch (e) {
        setText('sessionState', '已登录，但请求失败');
        setText('apiOutput', '请求失败: ' + (e && e.message ? e.message : String(e)));
      }
    }

    async function loadJsonIntoOutput(path) {
      try {
        const res = await requestWithStoredToken(path);
        const text = await readResponseText(res);
        if (res.status === 401 || res.status === 403) {
          clearStoredToken();
          showLogin('管理口令无效', true);
        }
        setText('apiOutput', '状态: ' + res.status + ' ' + res.statusText + '\\n\\n响应体:\\n' + text);
      } catch (e) {
        setText('apiOutput', '请求失败: ' + (e && e.message ? e.message : String(e)));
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

    document.getElementById('loginForm').addEventListener('submit', login);
    document.getElementById('reloadStatusButton').addEventListener('click', reloadStatus);
    document.getElementById('logoutButton').addEventListener('click', logout);
    document.getElementById('viewLogsButton').addEventListener('click', function () { loadJsonIntoOutput('/admin/api/logs'); });
    document.getElementById('weeklyStatusButton').addEventListener('click', function () { loadJsonIntoOutput('/admin/api/weekly-report'); });
    document.getElementById('knowledgeStatusButton').addEventListener('click', function () { loadJsonIntoOutput('/admin/api/knowledge'); });

    window.addEventListener('load', function () {
      if (getStoredToken()) {
        showDashboard('已登录，正在恢复会话...');
        reloadStatus();
      } else {
        showLogin('请输入管理口令以进入控制台。', false);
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
    manifest = BASE / 'QQManagerAgent/knowledge_base/manifest.json'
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
