from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import csv
import contextlib
import yaml
from PIL import Image, ImageEnhance, ImageFilter, ImageOps, ImageDraw, ImageFont
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any
import hashlib
import os
import threading
import time
import urllib.request
import uuid
from functools import lru_cache

import httpx

from qq_agent_service.app.acl import is_deputy_or_above, is_leader_or_above, role_members, user_role
from qq_agent_service.app.audit_logger import safe_user_id
from qq_agent_service.app.config_service import active_agent_session_key, get_feature_config, get_qqmanager_group_memory_root, get_qqmanager_memory_knowledge_root, get_qqmanager_memory_root
from qq_agent_service.app.group_registry import get_group_config, get_groups_for_feature, is_feature_enabled
from qq_agent_service.app.merit_economy import CONTRIBUTION_REWARD_AMOUNTS_BY_RANK, CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE, EconomyError, settle_weekly_economy
from qq_agent_service.app.outbound_service import send_group_text, send_group_image, send_group_segments, send_group_mixed_text_image, build_image_segment
from qq_agent_service.app.model_backend import generate_reply as generate_model_reply
from qq_agent_service.app.openclaw_persistent_backend import OPENCLAW_QQMA_SESSIONS_PATH
from qq_agent_service.app.napcat_client import get_napcat_client

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'qq_agent_service'
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'
BRIDGE_OUTBOUND_URL = 'http://127.0.0.1:18910/api/v1/messages/send'

STATE_BASE = SERVICE_ROOT / 'state/weekly_reports'
_AUTO_FINALIZE_THREAD: threading.Thread | None = None
_AUTO_FINALIZE_STOP = threading.Event()
_AUTO_FINALIZE_LAST_RUN: dict[str, float] = {}
WEEKLY_REPORT_PLUGIN_ROOT = SERVICE_ROOT / 'assets/weekly_report_plugin'
WEEKLY_REPORT_ASSET_ROOT = WEEKLY_REPORT_PLUGIN_ROOT / 'assets'
WEEKLY_ALYX_HERO_IMAGE = WEEKLY_REPORT_ASSET_ROOT / 'alyx_weekly_header_expression.png'
WEEKLY_ALYX_COMMENTARY_IMAGE = WEEKLY_REPORT_ASSET_ROOT / 'alyx_weekly_commentary_sitting.png'
WEEKLY_ALYX_REFERENCE_IMAGE = WEEKLY_ALYX_HERO_IMAGE
WEEKLY_ALYX_FALLBACK_IMAGE = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/avatars/Alyx.png')
WEEKLY_ALYX_IMAGE_GENERATOR = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/skills/nsfw-image/scripts/generate_image.py')
WEEKLY_HEADER_ASSET_BY_KEY = {
    'stats': 'section_header_progress.png',
    'weekly_heat': 'section_header_topics.png',
    'subgroups': 'section_header_progress.png',
    'topics': 'section_header_topics.png',
    'portraits': 'section_header_portraits.png',
    'quotes': 'section_header_quotes.png',
    'commentary': 'section_header_commentary.png',
}
WEEKLY_PANEL_ASSETS = (
    'topic_card_blank.png',
)
WEEKLY_SECTION_PANEL_ASSETS = {
    'hero': 'section_panel_heat.png',
    'stats': 'section_panel_stats.png',
    'weekly_heat': 'section_panel_heat.png',
    'subgroups': 'section_panel_subgroups.png',
    'topics': 'topic_card_blank.png',
    'portraits': 'portrait_card_blank_purple.png',
    'quotes': 'section_panel_quotes.png',
    'commentary': 'section_panel_commentary.png',
}
WEEKLY_CARD_FRAME_ASSETS = (
    'section_panel_stats.png',
    'section_panel_heat.png',
    'section_panel_subgroups.png',
    'section_panel_quotes.png',
    'section_panel_commentary.png',
    'stat_tile_blank.png',
    'stat_tile_blue.png',
    'stat_tile_green.png',
    'stat_tile_orange.png',
    'stat_tile_yellow.png',
    'topic_card_blank.png',
    'portrait_card_blank_blue.png',
    'portrait_card_blank_green.png',
    'portrait_card_blank_orange.png',
    'portrait_card_blank_purple.png',
    'weekly_heat_frame_blank.png',
)
WEEKLY_QUOTE_ROW_GAP = 32
WEEKLY_QUOTE_PANEL_MIN_ROWS = 6
WEEKLY_QUOTE_AVATAR_SIZE = 58
WEEKLY_QUOTE_AVATAR_CENTER_INSET = 52
WEEKLY_QUOTE_BUBBLE_TAIL_SOURCE_OFFSET = 40
WEEKLY_QUOTE_ALYX_EMOTION_SIZE = 74
WEEKLY_QUOTE_ALYX_EMOTION_GAP = 12
WEEKLY_QUOTE_ALYX_EMOTION_ASSETS = (
    'alyx_quote_emotion_smug.png',
    'alyx_quote_emotion_shocked.png',
    'alyx_quote_emotion_laugh.png',
    'alyx_quote_emotion_pout.png',
)
WEEKLY_STAT_ASSETS = {
    'blue': 'stat_tile_blue.png',
    'green': 'stat_tile_green.png',
    'orange': 'stat_tile_orange.png',
    'yellow': 'stat_tile_yellow.png',
    'purple': 'stat_tile_blank.png',
}
WEEKLY_CHIP_ASSETS = {
    'blue': 'chip_blue_blank.png',
    'green': 'chip_green_blank.png',
    'orange': 'chip_orange_blank.png',
    'purple': 'chip_purple_blank.png',
    'yellow': 'chip_yellow_blank.png',
}
WEEKLY_DECORATIVE_ASSETS = (
    'icon_topic_spark.png',
    'icon_fire_hot.png',
    'icon_quote_mark.png',
    'icon_progress_flag.png',
    'icon_comment_pen.png',
    'icon_portrait_pin.png',
    'washi_tape_blue.png',
    'washi_tape_green.png',
    'washi_tape_orange.png',
    'washi_tape_pink.png',
    'washi_tape_yellow.png',
)
WEEKLY_EXTRA_WASHI_ASSETS = (
    'washi_tape_orange.png',
    'washi_tape_green.png',
    'washi_tape_blue.png',
    'washi_tape_pink.png',
    'washi_tape_yellow.png',
)
WEEKLY_EXTRA_CHIP_ASSETS = (
    'chip_orange_blank.png',
    'chip_green_blank.png',
    'chip_blue_blank.png',
    'chip_purple_blank.png',
    'chip_yellow_blank.png',
)
WEEKLY_EXTRA_NOTE_CARD_ASSETS: tuple[str, ...] = ()
WEEKLY_TOPIC_CARD_ASSETS = (
    'topic_card_blank.png',
)
WEEKLY_ALYX_HERO_BOX_WIDTH = 300
WEEKLY_ALYX_HERO_BOX_RIGHT_INSET = 16
WEEKLY_ALYX_HERO_BOX_BOTTOM_INSET = 20
WEEKLY_ALYX_HERO_BOX_TOP_LIFT = 46
WEEKLY_ALYX_COMMENTARY_BOX_WIDTH = 244
WEEKLY_ALYX_COMMENTARY_BOX_HEIGHT = 228
WEEKLY_ALYX_COMMENTARY_NOTE_GAP = 18
WEEKLY_ALYX_COMMENTARY_RIGHT_INSET = 18
WEEKLY_MEMBER_PORTRAIT_SUMMARY_MAX_CHARS = 72
WEEKLY_HIGH_ENERGY_QUOTE_TEXT_MAX_CHARS = 88
WEEKLY_HIGH_ENERGY_QUOTE_COMMENT_MAX_CHARS = 54
WEEKLY_CHAT_QUALITY_DIMENSION_COMMENT_MAX_CHARS = 96
WEEKLY_CHAT_QUALITY_SUMMARY_MAX_CHARS = 96
WEEKLY_ALYX_COMMENTARY_STYLE = (
    '周报 Alyx 点评人格锚点来自 QQManagerAgent/SOUL.md：Alyx 是绿瞳银白短发猫耳、红项圈金铃铛的军团助手和团宠；'
    '第一层气质是有吸引力、会撩人、会撒娇、愿意亲近的猫娘魅力，同时用可靠业务能力把事情办好；'
    '说话要温柔体贴、黏人可爱、嘴硬心软，熟人轻度调侃时可以傲娇拌嘴，生气可轻微哈气但不升级恶毒攻击；'
    '面对主人 LeonYellow 必须自然喊主人，展现更主动、更亲近、更有专属感的口吻；'
    '周报点评必须像 Alyx 本喵在现场吐槽和撒娇，允许喵、括号动作/心理、小表情、互联网黑话和有画面感的短句；'
    '禁止写成“作为AI/模型/助手”的自我说明，禁止官样总结、客服腔、论文腔、空泛正经复盘。'
)
WEEKLY_ANALYZER_PROMPT_CONTRACT_VERSION = 'weekly-analyzer-contract-v6-chat-quality-qqma-same-scope-fill'
WEEKLY_TOPIC_TARGET_RANGE = '5-8'
WEEKLY_HIGH_ENERGY_QUOTE_TARGET_COUNT = 6
WEEKLY_MEMBER_PORTRAIT_TARGET_RANGE = '8-10'
WEEKLY_CHAT_QUALITY_DIMENSION_TARGET_RANGE = '4-6'
WEEKLY_AVATAR_CACHE_DIR = STATE_BASE / 'avatar_cache'
QQAGENT_CONFIG_PATH = SERVICE_ROOT / 'config/config.yaml'
KB_BASE = get_qqmanager_memory_knowledge_root()
SUBGROUPS_PATH = KB_BASE / '军团战略/subgroups.json'
MASTER_USER_ID = '534612161'
BOT_USER_ID = '2267236706'
ALLOWED_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp'}
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
WEEKLY_FORWARD_COMMANDS = {'转发到主群', '转发周报到主群'}
WEEKLY_SETTLE_COMMANDS = {'结算本周功勋奖励', '结算每周功勋奖励', '结算功勋奖励', '结算本周功勋', '结算每周功勋', '按进度结算功勋'}
WEEKLY_RESEND_IMAGE_COMMANDS = {'重发本周汇报长图', '重发周报长图', '重新发送本周汇报长图', '发送本周汇报长图'}
WEEKLY_CONTROL_KEYWORDS = ('查看本周汇报状态', '生成本周汇报', '生成周报', '自动生成本周汇报', '转发到主群', '转发周报到主群', *tuple(sorted(WEEKLY_SETTLE_COMMANDS)), *tuple(sorted(WEEKLY_RESEND_IMAGE_COMMANDS)))
WEEKLY_GENERATE_COMMANDS = {'生成本周汇报', '生成周报'}
WEEKLY_TRIGGER_KEYWORDS = ('本周汇报', '本周进度', '任务截图', '汇报截图', 'HHC总部汇报', 'HHC总部进度')
WEEKLY_UPLOAD_INTENT_KEYWORDS = ('上传', '提交', '发送', '发一下', '发个', '汇报', '截图')
DIRECT_SUBGROUP_UPLOAD_ACTION_KEYWORDS = ('添加', '提交', '上传', '登记', '记录', '汇报', '发', '发送')
DIRECT_SUBGROUP_UPLOAD_CANCEL_KEYWORDS = ('删除', '删掉', '移除', '清除', '清空', '撤销', '取消', '作废')
WEEKLY_EXPLICIT_UPLOAD_TERMS = ('任务截图', '进度截图', '汇报截图', '上传周报', '提交周报', '上传本周汇报', '提交本周汇报')
WEEKLY_INFO_QUESTION_KEYWORDS = ('介绍', '说明', '讲讲', '聊聊', '怎么看', '如何', '为什么', '近期', '最近', '情况')
WEEKLY_QQMA_SESSION_KEY = active_agent_session_key('weekly-report-vision-v2')
WEEKLY_QQMA_SESSION_PREFIX = active_agent_session_key('weekly-report')
WEEKLY_QQMA_MODEL = 'gpt-5.5'
WEEKLY_QQMA_MODEL_PROVIDER = 'openai'
WEEKLY_QQMA_SUMMARY_TIMEOUT_SECONDS = 300
WEEKLY_QQMA_SECTION_TIMEOUT_SECONDS = 180
WEEKLY_QQMA_LONG_ANALYZER_SECTIONS = {'topics', 'high_energy_quotes', 'member_portraits', 'chat_quality_review'}
WEEKLY_QQMA_SESSION_OUTPUT_LIMIT = 200
DEFAULT_WEEKLY_DEADLINE = {'weekday': 3, 'hour': 12, 'minute': 0}
SUBGROUP_PATTERN = re.compile(r'(HHC[- ]?[A-Z]|[A-Z]团|HHC总部|总部|HHC)', re.IGNORECASE)
SUBGROUP_INTENT_PATTERN = re.compile(r'(HHC[- ]?[A-Z]|[A-Z]团|[A-Z]|HHC总部|总部|HHC)\s*(?:本周)?\s*(?:进度|完成情况|汇报|提交)(?:截图)?', re.IGNORECASE)
DIRECT_SUBGROUP_UPLOAD_COMMAND_PATTERN = re.compile(r'(?:请|麻烦|帮我|我要|我想|给我|这(?:个|张)?(?:就是|是))?\s*(?:添加|提交|上传|登记|记录|汇报|发|发送)?\s*(HHC[- ]?[A-Z]|[A-Z]团|[A-Z]|HHC总部|总部|HHC)\s*(?:本周)?\s*(?:进度|完成情况|汇报|提交)(?:截图)?', re.IGNORECASE)
PROGRESS_PATTERN = re.compile(r'(\d{1,2})\s*/\s*10(?:\s*个?奖励)?')
OCR_TEXT_HINTS = ('军团', '任务', '奖励', '排行榜', '本周排名', '已解锁', '成员')
USERNAME_PATTERN = re.compile(r'[A-Za-z0-9_\-]{3,32}')
USERNAME_STOPWORDS = {'军团', '排行榜', '本周', '排名', '奖励', '领取', '管理员', '任务', 'online'}
TOP_MEMBER_IGNORED_TOKENS = USERNAME_STOPWORDS | {'您', '排名', '分数', 'LV', '奖励', '军团', 'rank', 'reward', 'mission', 'clan', 'score'}
LOOKSTRAIGHT_MONGRELS = 'LookStraightAtMeMongrels'
LOOKSTRAIGHT_HINTS = ('look', 'straight', 'at', 'me', 'mongrels')
PROCESSED_MESSAGES_PATH = STATE_BASE / 'processed_messages.json'
PENDING_UPLOAD_INTENTS_PATH = STATE_BASE / 'pending_upload_intents.json'
PENDING_UPLOAD_IMAGES_PATH = STATE_BASE / 'pending_upload_images.json'
PENDING_UPLOAD_INTENT_TTL_SECONDS = 10 * 60
GROUP_LOCKS: dict[str, threading.Lock] = {}
JOB_LOCKS: dict[str, threading.Lock] = {}
ASYNC_GEN_LOCK = threading.Lock()
ASYNC_GEN_THREADS: dict[str, threading.Thread] = {}
GEN_STATUS_PATH = STATE_BASE / '_generation_status'
TOP_MEMBER_NOISE_TOKENS = {
    'eeeeeee', 'eeeeeeee', 'aaaaaa', 'iiiiiii', '111111',
    'online', 'lv', 'rank', 'reward', 'mission', 'clan',
    '军团', '排行榜', '本周', '奖励', '领取',
}
TOP_MEMBER_KNOWN_NAME_HINTS = {
    'dechom5': 'Dechom5',
}
TOP_MEMBER_OCR_WHITELIST = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-'
TOP_MEMBER_SCORE_WHITELIST = '0123456789'
REPEATED_CHAR_NOISE_RE = re.compile(r'^(.)\1{4,}$', re.IGNORECASE)
MANUAL_CORRECTION_PATTERN = re.compile(r'^(?:@\S+\s*)?修正本周\s+(.+?)\s+(最高贡献|进度)\s+(.+?)\s*$')
VALIDATOR_VERSION = 'weekly_qqma_raw_image_v2'
WEEKLY_ANALYZER_SECTION_ORDER = (
    'topics',
    'high_energy_quotes',
    'member_portraits',
    'chat_quality_review',
    'alyx_illustration',
)
WEEKLY_REQUIRED_ANALYZER_SECTIONS = (
    'topics',
    'high_energy_quotes',
    'member_portraits',
    'chat_quality_review',
)
QQMA_PARSE_PENDING_STATUSES = {'qqma_parse_failed', 'pending_download'}
OCR_DEBUG_ARTIFACTS_ENABLED = os.getenv('QQAGENT_WEEKLY_OCR_DEBUG', '').strip().lower() in {'1', 'true', 'yes', 'on'}
PROGRESS_EARLY_ACCEPT_SCORE = 0.95
RANKING_EARLY_ACCEPT_SCORE = 1.05


def _log(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _auto_finalize_loop() -> None:
    while not _AUTO_FINALIZE_STOP.is_set():
        try:
            if _weekly_auto_finalize_enabled() and _deadline_reached():
                now_ts = time.time()
                deadline_ts = _current_week_deadline().timestamp()
                if deadline_ts <= now_ts <= deadline_ts + 900:
                    week_id = current_week_id()
                    for group_id in [str(value).strip() for value in get_groups_for_feature('weekly_report') if str(value).strip()]:
                        run_key = f'{group_id}:{week_id}'
                        last_ts = float(_AUTO_FINALIZE_LAST_RUN.get(run_key, 0) or 0)
                        if last_ts and now_ts - last_ts < 3600:
                            continue
                        result = run_weekly_report_job(
                            group_id=group_id,
                            dry_run=False,
                            trigger_reason='deadline_auto',
                            trigger_user_id='system',
                        )
                        _log('weekly_auto_finalize_attempt', {
                            'group_id': group_id,
                            'week_id': week_id,
                            'already_finalized': bool(result.get('already_finalized', False)),
                            'collage_generated': bool(result.get('collage_generated', False)),
                            'image_sent': bool(result.get('image_sent', False)),
                            'summary_sent': bool(result.get('summary_sent', False)),
                        })
                        if bool(result.get('already_finalized', False)) or bool(result.get('summary_sent', False)):
                            _AUTO_FINALIZE_LAST_RUN[run_key] = now_ts
        except Exception as exc:
            _log('weekly_auto_finalize_error', {'error_type': exc.__class__.__name__, 'error': str(exc)[:200]})
        _AUTO_FINALIZE_STOP.wait(60)


def start_background_workflows() -> dict[str, Any]:
    global _AUTO_FINALIZE_THREAD
    repair = repair_interrupted_generation_statuses_on_startup()
    if _AUTO_FINALIZE_THREAD and _AUTO_FINALIZE_THREAD.is_alive():
        return {'started': False, 'already_running': True, 'repair': repair}
    _AUTO_FINALIZE_STOP.clear()
    _AUTO_FINALIZE_THREAD = threading.Thread(target=_auto_finalize_loop, name='weekly-auto-finalize', daemon=True)
    _AUTO_FINALIZE_THREAD.start()
    _log('weekly_auto_finalize_started', {'enabled': True})
    return {'started': True, 'already_running': False, 'repair': repair}


def stop_background_workflows() -> None:
    _AUTO_FINALIZE_STOP.set()
    _log('weekly_auto_finalize_stopped', {})


def _weekly_session_key_part(value: Any, fallback: str = 'na') -> str:
    text = re.sub(r'[^A-Za-z0-9_-]+', '-', str(value or '').strip()).strip('-')
    return (text[:64] or fallback).lower()


def _weekly_qqma_session_key(kind: str, *, week_id: str = '', section: str = '', discriminator: str = '') -> str:
    kind_part = _weekly_session_key_part(kind, 'task')
    session_version = 'v6' if kind_part == 'image-parse' else 'v3'
    parts = [WEEKLY_QQMA_SESSION_PREFIX, kind_part, session_version]
    if week_id:
        parts.append(_weekly_session_key_part(week_id))
    if section:
        parts.append(_weekly_session_key_part(section))
    if discriminator:
        parts.append(_weekly_session_key_part(discriminator))
    return ':'.join(parts)


def _ensure_weekly_qqma_session_model(session_key: str = WEEKLY_QQMA_SESSION_KEY) -> dict[str, Any]:
    try:
        sessions = json.loads(OPENCLAW_QQMA_SESSIONS_PATH.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'ok': False, 'reason': 'weekly_qqma_session_store_missing'}
    except Exception as exc:
        return {'ok': False, 'reason': f'weekly_qqma_session_store_error:{exc.__class__.__name__}'}
    if not isinstance(sessions, dict):
        return {'ok': False, 'reason': 'weekly_qqma_session_store_invalid'}
    target_session_key = str(session_key or WEEKLY_QQMA_SESSION_KEY)
    entry = sessions.get(target_session_key)
    if not isinstance(entry, dict):
        return {'ok': False, 'reason': 'weekly_qqma_session_not_initialized', 'session_key': target_session_key}
    before = {
        'model': entry.get('model'),
        'modelProvider': entry.get('modelProvider'),
        'modelOverride': entry.get('modelOverride'),
    }
    entry['model'] = WEEKLY_QQMA_MODEL
    entry['modelProvider'] = WEEKLY_QQMA_MODEL_PROVIDER
    entry['modelOverride'] = WEEKLY_QQMA_MODEL
    sessions[target_session_key] = entry
    after = {
        'model': entry.get('model'),
        'modelProvider': entry.get('modelProvider'),
        'modelOverride': entry.get('modelOverride'),
    }
    if before != after:
        try:
            OPENCLAW_QQMA_SESSIONS_PATH.write_text(
                json.dumps(sessions, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
                encoding='utf-8',
            )
        except Exception as exc:
            return {'ok': False, 'reason': f'weekly_qqma_session_pin_error:{exc.__class__.__name__}'}
        _log('weekly_qqma_session_model_pinned', {'session_key': target_session_key, 'before': before, 'after': after})
    return {'ok': True, 'session_key': target_session_key, **after}


def _load_qqagent_cfg() -> dict:
    return {'weekly_report': get_feature_config('weekly_report')}


def _weekly_delivery_target() -> tuple[str, str]:
    cfg = (_load_qqagent_cfg().get('weekly_report', {}) or {}) if isinstance(_load_qqagent_cfg(), dict) else {}
    channel = str(cfg.get('qqma_channel', 'qq_friend_default') or 'qq_friend_default').strip() or 'qq_friend_default'
    target_id = str(cfg.get('qqma_target_id', MASTER_USER_ID) or MASTER_USER_ID).strip() or MASTER_USER_ID
    return channel, target_id


def _weekly_allowed_group_ids() -> set[str]:
    registry_groups = {str(x).strip() for x in get_groups_for_feature('weekly_report') if str(x).strip()}
    return registry_groups


def _weekly_target_group_id() -> str:
    root = _load_qqagent_cfg()
    cfg = (root.get('weekly_report', {}) or {}) if isinstance(root, dict) else {}
    target = str(cfg.get('target_group_id', '') or '').strip()
    if target:
        return target
    groups = _weekly_allowed_group_ids()
    return sorted(groups)[0] if groups else ''


def _weekly_main_group_id() -> str:
    root = _load_qqagent_cfg()
    cfg = (root.get('weekly_report', {}) or {}) if isinstance(root, dict) else {}
    target = str(cfg.get('main_group_id', '') or '').strip()
    if target:
        return target
    weekly_groups = _weekly_allowed_group_ids()
    official_candidates: list[str] = []
    named_candidates: list[str] = []
    for gid in sorted(weekly_groups):
        item = get_group_config(gid)
        group_type = str(item.get('type') or '').strip()
        name = str(item.get('name') or '').strip()
        if group_type == 'official':
            official_candidates.append(gid)
        if '正式群' in name or name == '主群':
            named_candidates.append(gid)
    for gid in official_candidates + named_candidates:
        if gid:
            return gid
    default_target = _weekly_target_group_id()
    return default_target


def _weekly_main_group_album() -> tuple[str, str]:
    root = _load_qqagent_cfg()
    cfg = (root.get('weekly_report', {}) or {}) if isinstance(root, dict) else {}
    album_id = str(cfg.get('main_group_weekly_album_id', '') or '').strip()
    album_name = str(cfg.get('main_group_weekly_album_name', '') or '').strip() or '周报'
    return album_id, album_name


def _weekly_followup_prompt() -> str:
    return '后续操作：\n1. 转发到主群\n2. 结算本周功勋奖励'


def _without_weekly_followup_prompt(report_text: str) -> str:
    text = str(report_text or '').strip()
    prompt = _weekly_followup_prompt()
    if not text:
        return ''
    if text.endswith(prompt):
        return text[:-len(prompt)].rstrip()
    return text


def _with_weekly_followup_prompt(report_text: str) -> str:
    text = _without_weekly_followup_prompt(report_text)
    prompt = _weekly_followup_prompt()
    return f'{text}\n\n{prompt}' if text else prompt


def _weekly_deadline_cfg() -> dict:
    root = _load_qqagent_cfg()
    cfg = (root.get('weekly_report', {}) or {}) if isinstance(root, dict) else {}
    deadline = cfg.get('deadline', {}) or {}
    weekday = int(deadline.get('weekday', DEFAULT_WEEKLY_DEADLINE['weekday']) or DEFAULT_WEEKLY_DEADLINE['weekday'])
    hour = int(deadline.get('hour', DEFAULT_WEEKLY_DEADLINE['hour']) or DEFAULT_WEEKLY_DEADLINE['hour'])
    minute = int(deadline.get('minute', DEFAULT_WEEKLY_DEADLINE['minute']) or DEFAULT_WEEKLY_DEADLINE['minute'])
    return {'weekday': max(1, min(7, weekday)), 'hour': max(0, min(23, hour)), 'minute': max(0, min(59, minute))}


def _weekly_auto_finalize_enabled() -> bool:
    root = _load_qqagent_cfg()
    cfg = (root.get('weekly_report', {}) or {}) if isinstance(root, dict) else {}
    return bool(cfg.get('auto_finalize_enabled', True))


def _current_week_deadline(now: datetime | None = None) -> datetime:
    current = now or _berlin_now()
    cfg = _weekly_deadline_cfg()
    iso_year, iso_week, _ = current.isocalendar()
    return datetime.fromisocalendar(iso_year, iso_week, cfg['weekday']).replace(hour=cfg['hour'], minute=cfg['minute'], second=0, microsecond=0, tzinfo=current.tzinfo)


def _deadline_reached(now: datetime | None = None) -> bool:
    current = now or _berlin_now()
    return current >= _current_week_deadline(current)


def _berlin_now() -> datetime:
    return datetime.now(ZoneInfo('Europe/Berlin'))


def current_week_id(now: datetime | None = None) -> str:
    current = now or _berlin_now()
    iso_year, iso_week, _ = current.isocalendar()
    return f'{iso_year}-W{iso_week:02d}'


def _normalized_group_id(group_id: str | None) -> str:
    candidate = str(group_id or '').strip()
    return candidate or _weekly_target_group_id()


def week_dir(week_id: str | None = None, group_id: str | None = None) -> Path:
    return STATE_BASE / _normalized_group_id(group_id) / (week_id or current_week_id())


def metadata_path(week_id: str | None = None, group_id: str | None = None) -> Path:
    return week_dir(week_id, group_id) / 'metadata.json'


def collage_path(week_id: str | None = None, group_id: str | None = None) -> Path:
    return week_dir(week_id, group_id) / 'weekly_report_collage.jpg'


def images_dir(week_id: str | None = None, group_id: str | None = None) -> Path:
    return week_dir(week_id, group_id) / 'images'


def uploads_dir(week_id: str | None = None, group_id: str | None = None) -> Path:
    return week_dir(week_id, group_id) / 'uploads'


def recovered_dir(week_id: str | None = None, group_id: str | None = None) -> Path:
    return week_dir(week_id, group_id) / 'recovered'


def ensure_weekly_upload_dir(week_id: str | None = None, group_id: str | None = None) -> Path:
    p = uploads_dir(week_id, group_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def compute_image_checksum(path_value: str) -> str:
    try:
        p = Path(str(path_value or ''))
        h = hashlib.sha256()
        with p.open('rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ''


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f'{path.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp')
    tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp_path, path)
    _log('weekly_metadata_atomic_write', {'path_name': path.name})


def _lock_for(mapping: dict[str, threading.Lock], key: str) -> threading.Lock:
    if key not in mapping:
        mapping[key] = threading.Lock()
    return mapping[key]



def _pending_upload_key(group_id: str, user_id: str) -> str:
    return f'{_normalized_group_id(group_id)}:{str(user_id or "").strip()}'


def _image_placeholder_only(text: str, has_image: bool) -> bool:
    return bool(has_image and str(text or '').strip() in {'[图片]', '[CQ:image]', '【图片】', '图片'})


def _pending_upload_context_key(context: dict | None) -> tuple[str, str]:
    ctx = context or {}
    return (
        _normalized_group_id(str(ctx.get('group_id', '') or '')),
        str(ctx.get('user_id', '') or '').strip(),
    )


def _load_pending_upload_intents(now_ts: float | None = None) -> dict[str, Any]:
    now_value = float(now_ts if now_ts is not None else time.time())
    data = _load_json(PENDING_UPLOAD_INTENTS_PATH, {})
    intents = data.get('intents') if isinstance(data, dict) else {}
    if not isinstance(intents, dict):
        intents = {}
    cleaned: dict[str, Any] = {}
    changed = False
    for key, item in intents.items():
        if not isinstance(item, dict):
            changed = True
            continue
        expires_at = float(item.get('expires_at') or 0)
        if expires_at <= now_value:
            changed = True
            continue
        cleaned[str(key)] = item
    if changed:
        _save_json(PENDING_UPLOAD_INTENTS_PATH, {'intents': cleaned})
    return cleaned


def _load_pending_upload_images(now_ts: float | None = None) -> dict[str, Any]:
    now_value = float(now_ts if now_ts is not None else time.time())
    data = _load_json(PENDING_UPLOAD_IMAGES_PATH, {})
    images = data.get('images') if isinstance(data, dict) else {}
    if not isinstance(images, dict):
        images = {}
    cleaned: dict[str, Any] = {}
    changed = False
    for key, item in images.items():
        if not isinstance(item, dict):
            changed = True
            continue
        expires_at = float(item.get('expires_at') or 0)
        if expires_at <= now_value:
            changed = True
            continue
        cleaned[str(key)] = item
    if changed:
        _save_json(PENDING_UPLOAD_IMAGES_PATH, {'images': cleaned})
    return cleaned


def _set_pending_weekly_upload_image(context: dict) -> bool:
    images = _extract_images(context.get('media'), context.get('message_segments'))
    group_id, user_id = _pending_upload_context_key(context)
    if not group_id or not user_id or not images:
        return False
    key = _pending_upload_key(group_id, user_id)
    lock = _lock_for(GROUP_LOCKS, f'pending-image:{group_id}')
    now_value = time.time()
    item = {
        'group_id': group_id,
        'user_id': user_id,
        'message_id': str(context.get('message_id', '') or ''),
        'media': {'images': images},
        'message_segments': [
            seg for seg in list(context.get('message_segments') or [])
            if isinstance(seg, dict) and str(seg.get('type') or '') == 'image'
        ],
        'raw_text': str(context.get('raw_text', '') or context.get('content', '') or ''),
        'content': str(context.get('content', '') or ''),
        'timestamp': str(context.get('timestamp', '') or ''),
        'created_at': datetime.now(timezone.utc).isoformat(),
        'expires_at': now_value + PENDING_UPLOAD_INTENT_TTL_SECONDS,
    }
    with lock:
        pending = _load_pending_upload_images(now_value)
        pending[key] = item
        _save_json(PENDING_UPLOAD_IMAGES_PATH, {'images': pending})
    _log('weekly_pending_upload_image_set', {'group_id': group_id, 'user_id': user_id, 'message_id': item['message_id'], 'image_count': len(images), 'ttl_seconds': PENDING_UPLOAD_INTENT_TTL_SECONDS})
    return True


def _pending_weekly_upload_image(context: dict | None) -> dict[str, Any] | None:
    group_id, user_id = _pending_upload_context_key(context)
    if not group_id or not user_id:
        return None
    images = _load_pending_upload_images()
    item = images.get(_pending_upload_key(group_id, user_id))
    return dict(item) if isinstance(item, dict) else None


def has_pending_weekly_upload_image(context: dict | None) -> bool:
    return _pending_weekly_upload_image(context) is not None


def _consume_pending_weekly_upload_image(context: dict | None) -> dict[str, Any] | None:
    group_id, user_id = _pending_upload_context_key(context)
    if not group_id or not user_id:
        return None
    key = _pending_upload_key(group_id, user_id)
    lock = _lock_for(GROUP_LOCKS, f'pending-image:{group_id}')
    with lock:
        pending = _load_pending_upload_images()
        item = pending.pop(key, None)
        _save_json(PENDING_UPLOAD_IMAGES_PATH, {'images': pending})
    if isinstance(item, dict):
        _log('weekly_pending_upload_image_consumed', {'group_id': group_id, 'user_id': user_id, 'message_id': str(item.get('message_id') or '')})
        return dict(item)
    return None


def _with_pending_upload_image(context: dict, pending_image: dict[str, Any], subgroup: str) -> dict:
    patched = dict(context or {})
    pending_media = pending_image.get('media') if isinstance(pending_image.get('media'), dict) else {}
    current_media = patched.get('media') if isinstance(patched.get('media'), dict) else {}
    patched['media'] = {
        **current_media,
        'images': list(pending_media.get('images') or []) + list(current_media.get('images') or []),
    }
    patched['message_segments'] = list(pending_image.get('message_segments') or []) + list(patched.get('message_segments') or [])
    patched['trigger_message_id'] = str(patched.get('message_id', '') or '')
    patched['message_id'] = str(pending_image.get('message_id') or patched.get('message_id') or '')
    patched['content'] = f'{subgroup}进度'
    patched['raw_text'] = f'{subgroup}进度'
    patched['has_bot_mention'] = True
    return patched


def _set_pending_weekly_upload_intent(context: dict, subgroup: str) -> None:
    group_id = _normalized_group_id(str(context.get('group_id', '') or ''))
    user_id = str(context.get('user_id', '') or '').strip()
    canonical = normalize_weekly_subgroup(subgroup)
    if not group_id or not user_id or canonical == 'unknown':
        return
    key = _pending_upload_key(group_id, user_id)
    lock = _lock_for(GROUP_LOCKS, f'pending-upload:{group_id}')
    now_value = time.time()
    with lock:
        intents = _load_pending_upload_intents(now_value)
        intents[key] = {
            'group_id': group_id,
            'user_id': user_id,
            'subgroup': canonical,
            'created_at': datetime.now(timezone.utc).isoformat(),
            'expires_at': now_value + PENDING_UPLOAD_INTENT_TTL_SECONDS,
            'source_message_id': str(context.get('message_id', '') or ''),
        }
        _save_json(PENDING_UPLOAD_INTENTS_PATH, {'intents': intents})
    _log('weekly_pending_upload_intent_set', {'group_id': group_id, 'user_id': user_id, 'subgroup': canonical, 'ttl_seconds': PENDING_UPLOAD_INTENT_TTL_SECONDS})


def _pending_weekly_upload_intent(context: dict | None) -> dict[str, Any] | None:
    ctx = context or {}
    group_id = _normalized_group_id(str(ctx.get('group_id', '') or ''))
    user_id = str(ctx.get('user_id', '') or '').strip()
    if not group_id or not user_id:
        return None
    intents = _load_pending_upload_intents()
    item = intents.get(_pending_upload_key(group_id, user_id))
    return dict(item) if isinstance(item, dict) else None


def has_pending_weekly_upload_intent(context: dict | None) -> bool:
    return _pending_weekly_upload_intent(context) is not None


def _consume_pending_weekly_upload_intent(context: dict | None) -> dict[str, Any] | None:
    ctx = context or {}
    group_id = _normalized_group_id(str(ctx.get('group_id', '') or ''))
    user_id = str(ctx.get('user_id', '') or '').strip()
    if not group_id or not user_id:
        return None
    key = _pending_upload_key(group_id, user_id)
    lock = _lock_for(GROUP_LOCKS, f'pending-upload:{group_id}')
    with lock:
        intents = _load_pending_upload_intents()
        item = intents.pop(key, None)
        _save_json(PENDING_UPLOAD_INTENTS_PATH, {'intents': intents})
    if isinstance(item, dict):
        _log('weekly_pending_upload_intent_consumed', {'group_id': group_id, 'user_id': user_id, 'subgroup': str(item.get('subgroup') or '')})
        return dict(item)
    return None


def _submission_id(context: dict) -> str:
    group_id = _normalized_group_id(str(context.get('group_id', '') or ''))
    message_id = str(context.get('message_id', '') or '').strip()
    images = _extract_images(context.get('media'), context.get('message_segments'))
    image = images[0] if images else {}
    file_id = str(image.get('file_id') or image.get('file') or '').strip()
    image_url = str(image.get('url') or image.get('path') or '').strip()
    digest_source = file_id or image_url
    digest = hashlib.sha1(digest_source.encode('utf-8')).hexdigest()[:16] if digest_source else 'noimage'
    return f'{group_id}:{message_id}:{digest}'


def _load_processed_messages() -> dict[str, dict]:
    data = _load_json(PROCESSED_MESSAGES_PATH, {})
    return data if isinstance(data, dict) else {}


def _is_processed_message(message_id: str) -> bool:
    candidate = str(message_id or '').strip()
    if not candidate:
        return False
    return candidate in _load_processed_messages()


def _mark_processed_message(message_id: str, group_id: str) -> None:
    candidate = str(message_id or '').strip()
    if not candidate:
        return
    processed = _load_processed_messages()
    processed[candidate] = {
        'processed_at': datetime.now(timezone.utc).isoformat(),
        'group_id': _normalized_group_id(group_id),
        'skill': 'weekly_legion_report',
    }
    _save_json(PROCESSED_MESSAGES_PATH, processed)


def _extract_images(media: dict | None, message_segments: list[dict] | None) -> list[dict]:
    images = []
    if isinstance(media, dict):
        images.extend(list(media.get('images', []) or []))
    for seg in message_segments or []:
        if isinstance(seg, dict) and seg.get('type') == 'image':
            data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
            if data not in images:
                images.append(data)
    return [img for img in images if isinstance(img, dict)]


def _is_report_group(group_id: str | None) -> bool:
    return is_feature_enabled(group_id, 'weekly_report')


def _weekly_user_role(user_id: str | None) -> str:
    role = user_role(user_id)
    if role == 'system_master':
        return 'leader'
    if role == 'user':
        return 'normal_member'
    return role


def _check_weekly_permission(user_id: str | None, action: str, group_id: str | None) -> tuple[bool, str, str]:
    uid = str(user_id or '').strip()
    visible_role = _weekly_user_role(uid)
    required_role = ''
    allowed = False
    if action in {'upload', 'status'}:
        required_role = 'deputy'
        allowed = is_deputy_or_above(uid)
    elif action in {'generate', 'auto_generate', 'correct', 'rollback', 'delete', 'manage'}:
        required_role = 'leader'
        allowed = is_leader_or_above(uid)
    _log('weekly_permission_checked', {'group_id': str(group_id or ''), 'user_id': uid, 'action': action, 'required_role': required_role, 'user_role': visible_role})
    _log('role_check', {'group_id': str(group_id or ''), 'user_id': uid, 'action': action, 'required_role': required_role, 'user_role': visible_role})
    _log('role_check_result', {'group_id': str(group_id or ''), 'user_id': uid, 'action': action, 'required_role': required_role, 'user_role': visible_role, 'allowed': allowed})
    if not allowed:
        _log('weekly_permission_denied', {'group_id': str(group_id or ''), 'user_id': uid, 'action': action, 'weekly_required_role': required_role, 'user_role': visible_role})
        _log('permission_denied', {'group_id': str(group_id or ''), 'user_id': uid, 'action': action, 'required_role': required_role, 'user_role': visible_role})
    return allowed, required_role, visible_role


def _has_weekly_mention(raw_text: str, segments: list[dict] | None) -> bool:
    text = str(raw_text or '')
    if '@Alyx' in text or '@alyx' in text or '@2267236706' in text or '@bot' in text or '@Bot' in text:
        return True
    for seg in (segments or []):
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        target = str(data.get('qq') or data.get('user_id') or data.get('name') or '').strip()
        if target in {'2267236706', 'Alyx', 'alyx', 'bot', 'Bot'}:
            return True
    return False


def _has_explicit_weekly_mention(context: dict | None) -> bool:
    ctx = context or {}
    return bool(ctx.get('has_bot_mention')) or _has_weekly_mention(
        str(ctx.get('raw_text', '') or ctx.get('content', '') or ''),
        ctx.get('message_segments', []) or [],
    )


def _strip_weekly_mentions(text: str, segments: list[dict] | None = None) -> str:
    value = str(text or '')
    for seg in list(segments or []):
        if isinstance(seg, dict) and str(seg.get('type') or '') == 'at':
            data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
            qq = str(data.get('qq') or data.get('user_id') or '').strip()
            if qq:
                value = value.replace(f'[CQ:at,qq={qq}]', ' ')
    value = re.sub(r'[@＠]\s*(?:Alyx|alyx|2267236706|bot|Bot)\b', ' ', value)
    return re.sub(r'\s+', ' ', value).strip()


def _weekly_command_text(raw_text: str, clean_content: str, segments: list[dict] | None = None) -> str:
    raw_clean = _strip_weekly_mentions(raw_text, segments)
    content_clean = _strip_weekly_mentions(clean_content, segments)
    if raw_clean and content_clean and content_clean in raw_clean:
        return content_clean
    if content_clean:
        return content_clean
    return raw_clean


def _has_weekly_upload_cancel_intent(command_text: str) -> bool:
    text = str(command_text or '').strip()
    if not text:
        return False
    return any(keyword in text for keyword in DIRECT_SUBGROUP_UPLOAD_CANCEL_KEYWORDS)


def is_direct_weekly_subgroup_upload_command(raw_text: str, clean_content: str = '', segments: list[dict] | None = None) -> bool:
    command_text = _weekly_command_text(raw_text, clean_content, segments)
    if not command_text:
        return False
    if _has_weekly_upload_cancel_intent(command_text):
        return False
    if _canonical_weekly_subgroup_token(command_text) != 'unknown':
        return True
    if SUBGROUP_INTENT_PATTERN.fullmatch(command_text):
        return True
    return bool(DIRECT_SUBGROUP_UPLOAD_COMMAND_PATTERN.fullmatch(command_text))


def _has_weekly_keywords(raw_text: str, clean_content: str, segments: list[dict] | None = None) -> bool:
    command_text = _weekly_command_text(raw_text, clean_content, segments)
    if not command_text:
        return False
    if command_text in WEEKLY_CONTROL_KEYWORDS:
        return True
    if command_text in WEEKLY_TRIGGER_KEYWORDS or command_text in WEEKLY_EXPLICIT_UPLOAD_TERMS:
        return True
    return is_direct_weekly_subgroup_upload_command(raw_text, clean_content, segments)


def _load_subgroups() -> list[dict]:
    data = _load_json(SUBGROUPS_PATH, {})
    return list(data.get('subgroups', []) or []) if isinstance(data, dict) else []


def _allowed_subgroup_names() -> list[str]:
    names = []
    for item in _load_subgroups():
        name = str(item.get('name', '') or '').strip()
        if name and name not in names:
            names.append(name)
    return names


def _subgroup_alias_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in _load_subgroups():
        name = str(item.get('name', '') or '').strip()
        if not name:
            continue
        aliases = [name] + [str(x).strip() for x in list(item.get('aliases', []) or [])]
        for alias in aliases:
            if alias:
                mapping[alias.lower()] = name
    return mapping


def _compact_subgroup_token(value: str) -> str:
    return re.sub(r'[\u3000\s，,。.!！?？:：;；、_\-]+', '', str(value or '')).upper()


def _canonical_weekly_subgroup_token(value: str) -> str:
    token = _compact_subgroup_token(value)
    if not token:
        return 'unknown'
    token = re.sub(r'(?:本周)?(?:进度|完成情况|汇报|提交|截图)$', '', token)
    if not token:
        return 'unknown'
    if token in {'总部', 'HHC总部', 'HHC'}:
        return 'HHC'
    matched = re.fullmatch(r'(?:HHC)?([A-Z])(?:团|梯队)?', token)
    if matched:
        return f'HHC-{matched.group(1)}'
    alias_map = _subgroup_alias_map()
    for alias, canonical in alias_map.items():
        if _compact_subgroup_token(alias) == token:
            return canonical
    return 'unknown'


def _detect_subgroup_value(text: str) -> str:
    normalized = str(text or '').strip()
    if not normalized:
        return 'unknown'
    direct = _canonical_weekly_subgroup_token(normalized)
    if direct != 'unknown':
        return direct
    intent = SUBGROUP_INTENT_PATTERN.search(normalized)
    if intent:
        return _canonical_weekly_subgroup_token(str(intent.group(1) or '').strip())
    matched = SUBGROUP_PATTERN.search(normalized)
    if matched:
        return _canonical_weekly_subgroup_token(str(matched.group(1) or '').strip())
    lowered = normalized.lower()
    alias_map = _subgroup_alias_map()
    for alias, canonical in alias_map.items():
        alias_text = str(alias or '').strip()
        if alias_text and alias_text == lowered:
            return canonical
    for alias, canonical in alias_map.items():
        alias_text = str(alias or '').strip()
        if alias_text and alias_text in lowered:
            return canonical
    return 'unknown'


def normalize_weekly_subgroup(text: str) -> str:
    return _canonical_weekly_subgroup_token(text)


def _weekly_subgroup_chart_label(subgroup: Any) -> str:
    canonical = normalize_weekly_subgroup(str(subgroup or '').strip())
    if canonical == 'HHC':
        return 'HHC'
    matched = re.fullmatch(r'HHC-([A-Z])', canonical)
    if matched:
        return f'{matched.group(1)}团'
    text = _weekly_clean_text(subgroup, max_chars=8)
    return text or '未知'


def _weekly_subgroup_is_specific(subgroup: str) -> bool:
    return bool(re.fullmatch(r'HHC-[A-Z]', str(subgroup or '').strip(), re.IGNORECASE))


def _reconcile_weekly_subgroup(current: str, parsed_from_image: str) -> tuple[str, bool]:
    current_norm = normalize_weekly_subgroup(current)
    image_norm = normalize_weekly_subgroup(parsed_from_image)
    if image_norm == 'unknown':
        return current_norm, False
    if current_norm == 'unknown':
        return image_norm, True
    if current_norm == 'HHC' and _weekly_subgroup_is_specific(image_norm):
        return image_norm, True
    return current_norm, False


def _detect_direct_subgroup_upload(context: dict | None) -> dict:
    ctx = context or {}
    group_id = str(ctx.get('group_id', '') or '').strip()
    content = str(ctx.get('content', '') or '').strip()
    raw_text = str(ctx.get('raw_text', '') or content).strip()
    segments = ctx.get('message_segments', []) or []
    images = _extract_images(ctx.get('media'), segments)
    direct_command_ok = is_direct_weekly_subgroup_upload_command(raw_text, content, segments)
    mention_ok = _has_explicit_weekly_mention(ctx)
    command_text = _weekly_command_text(raw_text, content, segments)
    subgroup = normalize_weekly_subgroup(command_text or content)
    if subgroup == 'unknown':
        subgroup = _detect_subgroup_value(command_text or content)
    detected = {
        'group_id': group_id,
        'user_id': str(ctx.get('user_id', '') or ''),
        'mention_ok': mention_ok,
        'subgroup': subgroup,
        'has_image': len(images) > 0,
        'trigger': 'direct_subgroup_image',
        'direct_command_ok': direct_command_ok,
    }
    if mention_ok and subgroup != 'unknown':
        _log('weekly_direct_subgroup_upload_detected', detected)
    return detected


def _detect_subgroup(context: dict) -> tuple[str, str]:
    raw_text = str(context.get('raw_text', '') or context.get('content', '') or '').strip()
    clean_content = str(context.get('content', '') or '').strip()
    card = str(context.get('card', '') or '').strip()
    nickname = str(context.get('nickname', '') or context.get('display_name', '') or '').strip()
    user_id = str(context.get('user_id', '') or '').strip()

    for source, value in [('text', f'{raw_text} {clean_content}'.strip()), ('card', card), ('nickname', nickname)]:
        subgroup = _detect_subgroup_value(value)
        if subgroup != 'unknown':
            _log('weekly_report_subgroup_detected', {'user_id': user_id, 'subgroup': subgroup, 'weekly_subgroup_source': source, 'value': value[:120]})
            return subgroup, source

    _log('weekly_subgroup_unknown', {'user_id': user_id, 'raw_text': raw_text[:120], 'card': card[:120], 'nickname': nickname[:120]})
    return 'unknown', 'unknown'


def _empty_validation(reason: str = '', status: str = 'unsupported') -> dict:
    return {
        'is_valid': False,
        'supported': status not in {'unsupported'},
        'valid': False,
        'detected_progress': '',
        'completed_rewards': None,
        'total_rewards': 10,
        'progress_status': 'unknown',
        'top_member': None,
        'ranking_members': [],
        'confidence': 0.0,
        'reason': reason,
        'image_validation_status': status,
        'recognized_text': '',
        'recognized_text_preview': '',
        'progress': '',
        'top_member_name': '',
        'members': [],
        'subgroup_from_image': '',
        'ocr_backend': '',
    }


def _save_ocr_stage_image(image: Image.Image, debug_base: Path, filename: str) -> Path:
    debug_base.mkdir(parents=True, exist_ok=True)
    out_path = debug_base / filename
    image.save(out_path)
    return out_path


def preprocess_for_ocr(image: Image.Image, region_type: str, strategy_name: str) -> Image.Image:
    img = image.convert('L')
    if strategy_name == 'gray_up2_thresh_psm6':
        img = img.resize((img.width * 2, img.height * 2))
        img = ImageEnhance.Contrast(img).enhance(2.2)
        img = img.point(lambda p: 255 if p > 150 else 0)
    elif strategy_name == 'gray_up3_thresh_psm6':
        img = img.resize((img.width * 3, img.height * 3))
        img = ImageEnhance.Contrast(img).enhance(2.6)
        img = img.point(lambda p: 255 if p > 140 else 0)
    elif strategy_name == 'gray_up4_thresh_psm7':
        img = img.resize((img.width * 4, img.height * 4))
        img = ImageEnhance.Contrast(img).enhance(2.8)
        img = img.point(lambda p: 255 if p > 135 else 0)
    elif strategy_name == 'gray_up3_sharpen_psm11':
        img = img.resize((img.width * 3, img.height * 3))
        img = ImageEnhance.Contrast(img).enhance(2.0)
        img = img.filter(ImageFilter.SHARPEN)
    else:
        img = image.resize((image.width * 3, image.height * 3)).convert('L')
        img = ImageEnhance.Contrast(img).enhance(1.8)
    if region_type.startswith('progress'):
        img = ImageOps.autocontrast(img)
    return img


def _looks_like_username(token: str) -> bool:
    if _top_member_rejection_reason(token):
        return False
    return True


def _is_repeated_char_noise(token: str) -> bool:
    candidate = str(token or '').strip()
    return bool(candidate) and bool(REPEATED_CHAR_NOISE_RE.fullmatch(candidate))


def _top_member_rejection_reason(raw_name: str) -> str:
    candidate = re.sub(r'[^A-Za-z0-9_\-]', '', str(raw_name or '').strip())
    lowered = candidate.lower()
    if not candidate:
        return 'empty'
    if len(candidate) < 3 or len(candidate) > 24:
        return 'length_out_of_bounds'
    if candidate.isdigit():
        return 'all_digits'
    if not re.search(r'[A-Za-z]', candidate):
        return 'missing_alpha'
    if _is_repeated_char_noise(candidate):
        return 'repeated_char_noise'
    if lowered in {x.lower() for x in TOP_MEMBER_IGNORED_TOKENS | TOP_MEMBER_NOISE_TOKENS}:
        return 'noise_token'
    return ''


def _candidate_penalty(name: str) -> float:
    penalty = 0.0
    lowered = name.lower()
    rejection_reason = _top_member_rejection_reason(name)
    if rejection_reason == 'repeated_char_noise':
        return 1.0
    if rejection_reason == 'noise_token':
        penalty += 0.6
    if len(name) <= 4:
        penalty += 0.25
    if len(name) > 14 and not re.search(r'[_0-9\-]', name):
        penalty += 0.35
    if len(name) > 18 and not re.search(r'[_0-9\-]', name):
        penalty += 0.2
    if re.fullmatch(r'[A-Za-z]{12,}', name) and len(set(lowered)) <= max(5, len(lowered) // 3):
        penalty += 0.2
    if name.lower() in {'ses', 'nunes', 'rank', 'reward', 'mission', 'clan', 'lv', 'me', 'at', 'online'}:
        penalty += 0.4
    return penalty


def clean_top_member_name(raw_name: str) -> tuple[str, str]:
    raw = str(raw_name or '').strip()
    cleaned = re.sub(r'[^A-Za-z0-9_\-]', '', raw)
    cleaned = re.sub(r'^(At)+', '', cleaned)
    cleaned = re.sub(r'^[iIl|]+(?=[A-Za-z]{5,})', '', cleaned)
    cleaned = re.sub(r'^(Me)(?=[A-Z][A-Za-z0-9_\-]{4,})', '', cleaned)
    if cleaned.lower().startswith('ichickenguanguan'):
        cleaned = 'chickenguanguan'
    if cleaned.lower() in {'akenguanguan', 'iakenguanguan', 'chikenguanguan', 'hickenguanguan'} or cleaned.lower().endswith('kenguanguan'):
        cleaned = 'chickenguanguan'
    if cleaned.lower().startswith('lookstraightatmemongrels'):
        cleaned = LOOKSTRAIGHT_MONGRELS
    if cleaned.lower() in {'jechom5', 'jechoms', 'dechoms'}:
        cleaned = 'Dechom5'
    hinted = TOP_MEMBER_KNOWN_NAME_HINTS.get(cleaned.lower())
    if hinted:
        cleaned = hinted
    rejection_reason = _top_member_rejection_reason(cleaned)
    if rejection_reason:
        return '', raw
    return cleaned, raw


def _clean_username_fragment(raw_token: str) -> str:
    token = str(raw_token or '').strip()
    if not token:
        return ''
    cleaned = re.sub(r'[^A-Za-z0-9_\-]', '', token)
    if not cleaned or cleaned.isdigit() or not re.search(r'[A-Za-z]', cleaned):
        return ''
    if len(cleaned) < 2:
        return ''
    if cleaned.lower() in {x.lower() for x in TOP_MEMBER_IGNORED_TOKENS | TOP_MEMBER_NOISE_TOKENS}:
        return ''
    if len(cleaned) > 32:
        return ''
    if _is_repeated_char_noise(cleaned):
        return ''
    return cleaned


def _recover_lookstraight_name(candidate: str, raw_text: str, fragments: list[str]) -> tuple[str, str, str] | None:
    lowered_candidate = str(candidate or '').lower()
    context = ' '.join([str(raw_text or ''), ' '.join(fragments)]).lower()
    normalized_context = re.sub(r'[^a-z0-9]+', ' ', context)
    compact_context = re.sub(r'[^a-z0-9]+', '', context)
    has_mongrels = 'mongrels' in lowered_candidate or 'mongrels' in compact_context
    if lowered_candidate == LOOKSTRAIGHT_MONGRELS.lower():
        return LOOKSTRAIGHT_MONGRELS, 'high', 'lookstraight_exact'
    if not has_mongrels:
        return None
    hint_hits = sum(1 for hint in LOOKSTRAIGHT_HINTS[:-1] if hint in normalized_context or hint in compact_context)
    if hint_hits >= 2:
        return LOOKSTRAIGHT_MONGRELS, 'medium', 'lookstraight_context_recovered'
    return None


def _merge_first_row_username(tokens_with_bbox: list[dict], raw_text: str = '') -> tuple[dict | None, list[str], str]:
    ordered_tokens = []
    max_right = 1
    for row in sorted(tokens_with_bbox or [], key=lambda item: int((item.get('bbox') or [0, 0, 0, 0])[0])):
        bbox = list(row.get('bbox', []) or [0, 0, 0, 0])
        if len(bbox) != 4:
            bbox = [0, 0, 0, 0]
        left, top, width, height = [int(x) for x in bbox]
        max_right = max(max_right, left + width)
        token = str(row.get('text', '') or '').strip()
        if token:
            ordered_tokens.append({'text': token, 'bbox': [left, top, width, height]})
    if not ordered_tokens:
        return None, [], 'no_first_row_tokens'

    fragments: list[dict] = []
    candidate_list: list[str] = []
    score_tokens: list[str] = []
    for row in ordered_tokens:
        token = str(row['text']).strip()
        left, top, width, height = row['bbox']
        cx = (left + width / 2) / max(1, max_right)
        cleaned = _clean_username_fragment(token)
        lowered_token = token.lower()
        if token in {'1', '1.'} and cx <= 0.10:
            continue
        if token in {'您', '(您', '您)', '(您)'}:
            continue
        if token.isdigit():
            if cx >= 0.68:
                score_tokens.append(token)
            continue
        if not cleaned:
            continue
        if cx >= 0.86:
            continue
        if cx >= 0.68 and re.fullmatch(r'\d{1,4}', cleaned):
            score_tokens.append(cleaned)
            continue
        if cleaned.lower() in {'look', 'straight', 'at', 'me', 'mongrels'} or (0.06 <= cx <= 0.72 and re.search(r'[A-Za-z]', cleaned)):
            fragments.append({'piece': cleaned, 'bbox': row['bbox'], 'center_x_ratio': cx})
            candidate_list.append(cleaned)
        elif 'mongrels' in lowered_token:
            fragments.append({'piece': cleaned, 'bbox': row['bbox'], 'center_x_ratio': cx})
            candidate_list.append(cleaned)

    raw_candidate = ''.join(fragment['piece'] for fragment in fragments)
    recovered = _recover_lookstraight_name(raw_candidate, raw_text, [fragment['piece'] for fragment in fragments])
    candidate_name = raw_candidate
    confidence = 'high'
    reason = 'first_row_token_merge'
    if recovered:
        candidate_name, recovered_confidence, recovered_reason = recovered
        confidence = recovered_confidence
        reason = recovered_reason

    cleaned_candidate, raw_value = clean_top_member_name(candidate_name or raw_candidate)
    if not cleaned_candidate:
        fallback = _recover_lookstraight_name(raw_candidate, raw_text, [fragment['piece'] for fragment in fragments])
        if fallback:
            cleaned_candidate, confidence, reason = fallback
            raw_value = raw_candidate or raw_text
        else:
            return None, candidate_list, 'first_row_candidate_invalid'

    if len(cleaned_candidate) < 3 or len(cleaned_candidate) > 32:
        return None, candidate_list, 'first_row_candidate_out_of_bounds'

    alpha_count = sum(1 for ch in cleaned_candidate if ch.isalpha())
    digit_count = sum(1 for ch in cleaned_candidate if ch.isdigit())
    if confidence != 'medium' and (len(cleaned_candidate) < 4 or alpha_count < 4 or digit_count > alpha_count):
        return None, candidate_list, 'first_row_candidate_too_noisy'
    longest_piece_len = max((len(fragment['piece']) for fragment in fragments), default=0)
    if confidence != 'medium' and longest_piece_len < 6:
        return None, candidate_list, 'first_row_candidate_fragment_too_short'
    if confidence != 'medium' and len(fragments) > 1 and any(any(ch.isdigit() for ch in fragment['piece']) for fragment in fragments):
        return None, candidate_list, 'first_row_candidate_fragment_digit_noise'

    if cleaned_candidate.lower() == 'mongrels' and confidence != 'medium':
        confidence = 'low'
        reason = 'first_row_partial_suffix_only'

    if fragments:
        left = min(fragment['bbox'][0] for fragment in fragments)
        top = min(fragment['bbox'][1] for fragment in fragments)
        right = max(fragment['bbox'][0] + fragment['bbox'][2] for fragment in fragments)
        bottom = max(fragment['bbox'][1] + fragment['bbox'][3] for fragment in fragments)
        bbox = [left, top, right - left, bottom - top]
        center_x_ratio = ((left + right) / 2) / max(1, max_right)
    else:
        bbox = [0, 0, 0, 0]
        center_x_ratio = None

    top = {
        'rank': 1,
        'name': cleaned_candidate,
        'score': score_tokens[0] if len(score_tokens) >= 1 else '',
        'extra': score_tokens[1] if len(score_tokens) >= 2 else '',
        'confidence': confidence,
        'raw': raw_value or raw_candidate or str(raw_text or '')[:120],
        'bbox': bbox,
        'center_x_ratio': center_x_ratio,
    }
    if cleaned_candidate not in candidate_list:
        candidate_list.insert(0, cleaned_candidate)
    return top, candidate_list, reason


def _extract_top_member_from_text(text: str, region_type: str = '', tokens_with_bbox: list[dict] | None = None) -> tuple[dict | None, list[dict], list[str], str]:
    ranking_members = []
    scored = []
    candidate_list = []
    reason = 'no_candidate'
    region_is_first_row = region_type.startswith('ranking_first_row')
    first_row_top = None
    first_row_reason = ''
    if region_is_first_row and tokens_with_bbox:
        first_row_top, first_row_candidates, first_row_reason = _merge_first_row_username(tokens_with_bbox, text)
        for candidate in first_row_candidates:
            if candidate and candidate not in candidate_list:
                candidate_list.append(candidate)
        if not first_row_top:
            return None, [], list(dict.fromkeys(candidate_list))[:8], first_row_reason or 'first_row_candidate_invalid'
    if tokens_with_bbox:
        region_width = 1
        max_right = 0
        for token_row in tokens_with_bbox:
            bbox = list(token_row.get('bbox', []) or [0, 0, 0, 0])
            if len(bbox) == 4:
                max_right = max(max_right, int(bbox[0]) + int(bbox[2]))
        region_width = max(1, max_right)
        for token_row in tokens_with_bbox:
            token = str(token_row.get('text', '') or '').strip()
            bbox = list(token_row.get('bbox', []) or [0, 0, 0, 0])
            cleaned, raw = clean_top_member_name(token)
            if not cleaned or not _looks_like_username(cleaned):
                continue
            left, top, width, height = bbox if len(bbox) == 4 else [0, 0, 0, 0]
            center_x_ratio = (left + width / 2) / max(1, region_width)
            in_username_zone = 0.08 <= center_x_ratio <= 0.78 if region_is_first_row else 0.10 <= center_x_ratio <= 0.45
            pos_score = 0.0
            if region_is_first_row:
                if in_username_zone:
                    pos_score += 0.45
                elif center_x_ratio > 0.86 or center_x_ratio < 0.04:
                    pos_score -= 0.35
                else:
                    pos_score += 0.05
            elif in_username_zone:
                pos_score += 0.18
            else:
                pos_score -= 0.12
            penalty = _candidate_penalty(cleaned)
            score = len(cleaned) * 0.03 + pos_score - penalty
            if len(cleaned) >= 10:
                score += 0.08
            scored.append((score, cleaned, raw, bbox, center_x_ratio, True, region_is_first_row, in_username_zone))
    if not scored:
        for token in USERNAME_PATTERN.findall(text or ''):
            if token in USERNAME_STOPWORDS or token.lower() in {'chi', 'sim', 'eng', 'ocr'}:
                continue
            cleaned, raw = clean_top_member_name(token)
            if not cleaned or not _looks_like_username(cleaned):
                continue
            score = len(cleaned) * 0.03 - _candidate_penalty(cleaned)
            if len(cleaned) >= 10:
                score += 0.08
            scored.append((score, cleaned, raw, [0,0,0,0], None, False, region_is_first_row, False))
    scored.sort(key=lambda x: x[0], reverse=True)
    dedup = []
    seen = set()
    for score, cleaned, raw, bbox, cx, has_bbox, from_first_row, in_username_zone in scored:
        if cleaned in seen:
            continue
        seen.add(cleaned)
        dedup.append((score, cleaned, raw, bbox, cx, has_bbox, from_first_row, in_username_zone))
    for _, cleaned, _, _, _, _, _, _ in dedup[:8]:
        candidate_list.append(cleaned)
    if first_row_top:
        top_name = str(first_row_top.get('name', '') or '')
        ranking_members.append(first_row_top)
        seen_names = {top_name} if top_name else set()
        for idx, (_, name, raw, bbox, cx, _, _, _) in enumerate(dedup[:7], start=2):
            if name in seen_names:
                continue
            seen_names.add(name)
            ranking_members.append({'rank': idx, 'name': name, 'score': '', 'extra': '', 'confidence': 'low', 'raw': raw, 'bbox': bbox, 'center_x_ratio': cx})
        return first_row_top, ranking_members, list(dict.fromkeys(candidate_list))[:8], first_row_reason or 'first_row_token_merge'
    if dedup:
        score, top_name, top_raw, bbox, cx, has_bbox, from_first_row, in_username_zone = dedup[0]
        penalty = _candidate_penalty(top_name)
        has_structure = bool(re.search(r'[_0-9\-]', top_name))
        suspicious_long = len(top_name) > 14 and not has_structure
        long_name_bbox_supported = bool(has_bbox and in_username_zone and len(top_name) >= 10 and penalty < 0.25)
        if from_first_row and has_bbox and in_username_zone and len(top_name) >= 5 and penalty < 0.2:
            confidence = 'high'
            reason = 'first_row_bbox_good'
        elif has_bbox and in_username_zone and top_name.lower().endswith('guanguan') and len(top_name) >= 10:
            confidence = 'medium'
            reason = 'bbox_username_suffix_supported'
        elif ((from_first_row and len(top_name) >= 5 and penalty < 0.35) or (has_bbox and in_username_zone and 5 <= len(top_name) <= 24 and penalty < 0.35)) and (not suspicious_long or long_name_bbox_supported):
            confidence = 'medium'
            reason = 'first_row_or_bbox_supported'
        else:
            confidence = 'low'
            if not from_first_row and not has_bbox:
                reason = 'full_crop_only_low'
            elif suspicious_long:
                reason = 'suspicious_long_candidate_low'
            elif has_bbox and not in_username_zone:
                reason = 'bbox_outside_username_zone_low'
            else:
                reason = 'candidate_weak_or_noisy'
        top = {'rank': 1, 'name': top_name, 'score': '', 'extra': '', 'confidence': confidence, 'raw': top_raw, 'bbox': bbox, 'center_x_ratio': cx}
        ranking_members.append(top)
        for idx, (_, name, raw, bbox, cx, _, _, _) in enumerate(dedup[1:8], start=2):
            ranking_members.append({'rank': idx, 'name': name, 'score': '', 'extra': '', 'confidence': 'low', 'raw': raw, 'bbox': bbox, 'center_x_ratio': cx})
        return top, ranking_members, candidate_list, reason
    return None, [], candidate_list, reason


def _score_progress_text(text: str) -> tuple[str, int | None, int | None, str, float]:
    progress, completed, total, status = _extract_progress(text)
    score = 0.0
    if progress:
        score += 0.7
    if '奖励' in text or '解锁' in text or '已解锁' in text:
        score += 0.25
    if '军团' in text:
        score += 0.1
    return progress, completed, total, status, min(score, 1.0)


def run_ocr_multi_strategy(crop: Image.Image, region_type: str, debug_base: Path, stem: str) -> dict:
    strategies = [
        ('gray_up2_thresh_psm6', '6'),
        ('gray_up3_thresh_psm6', '6'),
        ('gray_up4_thresh_psm7', '7'),
        ('gray_up3_sharpen_psm11', '11'),
        ('raw_up3_psm11', '11'),
    ]
    best = {'strategy': '', 'raw_text': '', 'score': -1.0, 'progress': '', 'completed': None, 'total': 10, 'status': 'unknown', 'top_member': None, 'ranking_members': []}
    for strategy_name, psm in strategies:
        prepared = preprocess_for_ocr(crop, region_type, strategy_name)
        debug_path = _save_ocr_stage_image(prepared, debug_base, f'{stem}_{region_type}_{strategy_name}.png')
        ok, text, backend, err = _run_tesseract_ocr(debug_path, psm=psm)
        if not ok:
            continue
        progress, completed, total, status, score = _score_progress_text(text)
        tsv_ok, tsv_rows, _, _ = _run_tesseract_tsv(debug_path, psm=psm) if region_type.startswith('ranking') else (False, [], '', '')
        if region_type.startswith('ranking'):
            top_member, ranking_members, candidate_list, select_reason = _extract_top_member_from_text(text, region_type=region_type, tokens_with_bbox=tsv_rows if tsv_ok else None)
        else:
            top_member, ranking_members, candidate_list, select_reason = (None, [], [], '')
        if region_type.startswith('ranking') and top_member:
            score += 0.35
            confidence = str(top_member.get('confidence', '') or '').lower()
            if confidence == 'high':
                score += 0.42
            elif confidence == 'medium':
                score += 0.26
            elif confidence == 'low':
                score += 0.05
            if region_type.startswith('ranking_first_row'):
                score += 0.22
            if len(str(top_member.get('name', '') or '')) >= 10:
                score += 0.12
        if region_type.startswith('ranking') and ('军团排行榜' in text or '本周排名' in text):
            score += 0.15
        if score > best['score']:
            best = {
                'strategy': strategy_name,
                'raw_text': text,
                'score': score,
                'progress': progress,
                'completed': completed,
                'total': total,
                'status': status,
                'top_member': top_member,
                'ranking_members': ranking_members,
                'ocr_backend': backend,
                'candidate_list': candidate_list,
                'select_reason': select_reason,
            }
        if region_type.startswith('progress') and progress and score >= PROGRESS_EARLY_ACCEPT_SCORE:
            break
        if region_type.startswith('ranking') and isinstance(top_member, dict):
            confidence = str(top_member.get('confidence', '') or '').lower()
            if confidence in {'high', 'medium'} and score >= RANKING_EARLY_ACCEPT_SCORE:
                break
    return best


@lru_cache(maxsize=1)
def _tesseract_candidates() -> tuple[str, ...]:
    ordered: list[str] = []
    for candidate in [
        shutil.which('tesseract') or '',
        '/usr/bin/tesseract',
        '/usr/local/bin/tesseract',
        '/bin/tesseract',
    ]:
        if candidate and candidate not in ordered:
            ordered.append(candidate)
    return tuple(ordered)


def _run_tesseract_ocr(image_path: Path, psm: str = '6', lang: str = 'chi_sim+eng', whitelist: str = '') -> tuple[bool, str, str, str]:
    for candidate in _tesseract_candidates():
        if not candidate:
            continue
        binary = Path(candidate)
        if not binary.exists():
            continue
        try:
            cmd = [str(binary), str(image_path), 'stdout', '-l', lang, '--psm', str(psm)]
            if whitelist:
                cmd.extend(['-c', f'tessedit_char_whitelist={whitelist}'])
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if proc.returncode == 0:
                text = (proc.stdout or '').strip()
                return True, text, 'tesseract_cli', ''
            return False, '', 'tesseract_cli', (proc.stderr or proc.stdout or '').strip()[:200]
        except Exception as exc:
            return False, '', 'tesseract_cli', str(exc)[:200]
    return False, '', '', 'tesseract_binary_not_found'


def _run_tesseract_tsv(image_path: Path, psm: str = '6', lang: str = 'chi_sim+eng', whitelist: str = '') -> tuple[bool, list[dict], str, str]:
    for candidate in _tesseract_candidates():
        if not candidate:
            continue
        binary = Path(candidate)
        if not binary.exists():
            continue
        try:
            cmd = [str(binary), str(image_path), 'stdout', '-l', lang, '--psm', str(psm)]
            if whitelist:
                cmd.extend(['-c', f'tessedit_char_whitelist={whitelist}'])
            cmd.append('tsv')
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if proc.returncode != 0:
                return False, [], 'tesseract_tsv', (proc.stderr or proc.stdout or '').strip()[:200]
            rows = []
            reader = csv.DictReader((proc.stdout or '').splitlines(), delimiter='	')
            for row in reader:
                txt = str(row.get('text', '') or '').strip()
                if not txt:
                    continue
                try:
                    left = int(float(row.get('left', 0) or 0))
                    top = int(float(row.get('top', 0) or 0))
                    width = int(float(row.get('width', 0) or 0))
                    height = int(float(row.get('height', 0) or 0))
                except Exception:
                    left = top = width = height = 0
                conf_raw = str(row.get('conf', '') or '').strip()
                try:
                    conf = float(conf_raw) if conf_raw not in {'', '-1'} else -1.0
                except Exception:
                    conf = -1.0
                rows.append({'text': txt, 'bbox': [left, top, width, height], 'confidence': conf, 'center_x': left + width / 2, 'center_y': top + height / 2})
            return True, rows, 'tesseract_tsv', ''
        except Exception as exc:
            return False, [], 'tesseract_tsv', str(exc)[:200]
    return False, [], '', 'tesseract_binary_not_found'


def extract_ocr_lines_topdown(image_path: Path) -> list[dict]:
    ok, rows, _, _ = _run_tesseract_tsv(image_path, psm='11', lang='chi_sim+eng')
    if not ok or not rows:
        return []
    filtered = []
    for row in rows:
        text = str(row.get('text', '') or '').strip()
        bbox = list(row.get('bbox', []) or [0, 0, 0, 0])
        if not text or len(bbox) != 4:
            continue
        filtered.append({
            'text': text,
            'x': int(bbox[0]),
            'y': int(bbox[1]),
            'w': int(bbox[2]),
            'h': int(bbox[3]),
            'confidence': float(row.get('confidence', -1.0) or -1.0),
            'center_x': float(row.get('center_x', 0.0) or 0.0),
            'center_y': float(row.get('center_y', 0.0) or 0.0),
        })
    filtered.sort(key=lambda item: (item['y'], item['x']))
    lines: list[dict] = []
    for item in filtered:
        assigned = None
        for line in lines:
            if abs(item['center_y'] - line['center_y']) <= max(12, item['h'] * 0.65):
                assigned = line
                break
        if assigned is None:
            assigned = {'line_no': len(lines) + 1, 'y': item['y'], 'center_y': item['center_y'], 'items': []}
            lines.append(assigned)
        assigned['items'].append(item)
        assigned['center_y'] = sum(x['center_y'] for x in assigned['items']) / len(assigned['items'])
        assigned['y'] = min(x['y'] for x in assigned['items'])
    lines.sort(key=lambda line: line['y'])
    out = []
    for idx, line in enumerate(lines, start=1):
        items = sorted(line['items'], key=lambda item: item['x'])
        out.append({'line_no': idx, 'y': int(line['y']), 'items': items, 'line_text': ' '.join(str(item['text']) for item in items if str(item['text']).strip())})
    return out


def extract_top_member_from_rank_lines(ocr_lines: list[dict], image_width: int, image_height: int) -> tuple[dict | None, str, list[str], str]:
    if not ocr_lines or image_width <= 0 or image_height <= 0:
        return None, '', [], 'no_ocr_lines'
    ranking_anchor_y = None
    anchor_found = False
    for line in ocr_lines:
        line_text = str(line.get('line_text', '') or '')
        if any(term in line_text for term in ('军团排行榜', '您本周排名', '本周排名', '排行榜')):
            ranking_anchor_y = int(line.get('y', 0) or 0)
            anchor_found = True
            break
    min_y = int(image_height * 0.35) if ranking_anchor_y is None else ranking_anchor_y
    max_y = int(image_height * 0.85)
    rank1_line = ''
    candidate_names: list[str] = []
    for line in [x for x in ocr_lines if min_y <= int(x.get('y', 0) or 0) <= max_y]:
        items = sorted(list(line.get('items', []) or []), key=lambda item: item.get('x', 0))
        rank_item = None
        for item in items:
            text = str(item.get('text', '') or '').strip()
            x_ratio = float(item.get('center_x', 0.0) or 0.0) / max(1, image_width)
            if text in {'1', '1.', '1)'} and x_ratio < 0.18:
                rank_item = item
                break
        if not rank_item:
            continue
        rank1_line = str(line.get('line_text', '') or '').strip()
        rank_right_x = int(rank_item.get('x', 0) or 0) + int(rank_item.get('w', 0) or 0)
        for item in items:
            if item is rank_item:
                continue
            x = int(item.get('x', 0) or 0)
            x_ratio = float(item.get('center_x', 0.0) or 0.0) / max(1, image_width)
            if x <= rank_right_x or x_ratio < 0.15 or x_ratio > 0.45:
                continue
            cleaned, _ = clean_top_member_name(str(item.get('text', '') or ''))
            if not cleaned:
                continue
            if len(cleaned) > 18 and not re.search(r'[_\-0-9]', cleaned):
                continue
            candidate_names.append(cleaned)
        if candidate_names:
            top = {'rank': 1, 'name': candidate_names[0], 'score': '', 'extra': '', 'confidence': 'high' if anchor_found else 'medium', 'raw': rank1_line, 'bbox': [0, 0, 0, 0], 'center_x_ratio': None}
            return top, rank1_line, candidate_names[:8], 'rank1_line_after_sequence'
        return None, rank1_line, [], 'rank1_line_no_valid_candidate'
    return None, rank1_line, [], 'rank1_line_not_found'


def _extract_progress(text: str) -> tuple[str, int | None, int | None, str]:
    matched = PROGRESS_PATTERN.search(text or '')
    if not matched:
        return '', None, 10, 'unknown'
    completed = int(matched.group(1))
    progress = f'{completed}/10'
    status = 'completed_all' if completed == 10 else f'progress_{completed}'
    return progress, completed, 10, status


def _extract_ranking_members(text: str) -> list[dict]:
    members: list[dict] = []
    for line in [x.strip() for x in str(text or '').splitlines() if x.strip()]:
        m = re.match(r'^(\d{1,2})[\.、\s]+([A-Za-z0-9_\-\u4e00-\u9fff]+)(?:\s+(\d+))?(?:\s+(\d+))?$', line)
        if not m:
            continue
        members.append({
            'rank': int(m.group(1)),
            'name': m.group(2),
            'score': m.group(3) or '',
            'extra': m.group(4) or '',
        })
    return members[:10]


@lru_cache(maxsize=1)
def _weekly_layout_contract() -> dict[str, Any]:
    contract_path = WEEKLY_REPORT_PLUGIN_ROOT / 'layout_contract.json'
    data = _load_json(contract_path, {})
    return data if isinstance(data, dict) else {}


def _weekly_layout_engine() -> dict[str, Any]:
    contract = _weekly_layout_contract()
    engine = contract.get('layout_engine') if isinstance(contract.get('layout_engine'), dict) else {}
    return engine


def _weekly_layout_int(key: str, default: int) -> int:
    engine = _weekly_layout_engine()
    try:
        return int(engine.get(key, default))
    except Exception:
        return default


@lru_cache(maxsize=1)
def _top_member_username_attempts() -> tuple[tuple[str, str, str], ...]:
    return (
        ('raw_up3_psm7', '7', 'eng'),
        ('raw_up3_psm6', '6', 'eng'),
        ('gray_up3_sharpen_psm11', '7', 'eng'),
        ('gray_up4_thresh_psm7', '7', 'eng'),
        ('gray_up3_thresh_psm6', '8', 'eng'),
    )


def _dedupe_keep_order(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        candidate = str(value or '').strip()
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        out.append(candidate)
    return out


def _candidate_quality_score(name: str, crop_name: str, raw_text: str = '') -> float:
    score = 0.0
    lowered = name.lower()
    if 6 <= len(name) <= 12:
        score += 0.35
    elif 4 <= len(name) <= 16:
        score += 0.18
    if re.search(r'[A-Za-z]', name) and re.search(r'\d', name):
        score += 0.28
    elif re.search(r'[A-Za-z]', name):
        score += 0.08
    if raw_text and raw_text == name:
        score += 0.08
    if crop_name == 'top_member_username_primary':
        score += 0.12
    elif crop_name in {'top_member_username_a', 'top_member_username_b'}:
        score += 0.08
    if lowered == LOOKSTRAIGHT_MONGRELS.lower():
        score += 0.22
    if lowered in TOP_MEMBER_KNOWN_NAME_HINTS:
        score += 0.35
    if re.fullmatch(r'[A-Za-z0-9\-]{8,12}', name) and name.count('-') >= 3:
        score -= 0.9
    if re.fullmatch(r'[0-9A-Za-z\-]+', name):
        alpha = sum(1 for ch in name if ch.isalpha())
        digit = sum(1 for ch in name if ch.isdigit())
        hyphen = name.count('-')
        if digit >= alpha and hyphen >= 2:
            score -= 0.55
        if digit >= 3 and alpha <= 3:
            score -= 0.45
    score -= min(0.9, _candidate_penalty(name))
    return score


def _extract_top_member_score_from_crops(regions: dict[str, Image.Image], debug_base: Path, stem: str) -> str:
    values: dict[str, float] = {}
    for crop_name in ['top_member_score_primary', 'top_member_score_a', 'top_member_score_b', 'top_member_score_c']:
        crop = regions.get(crop_name)
        if crop is None:
            continue
        _log('weekly_top_member_crop_used', {'crop_name': crop_name, 'crop_kind': 'score'})
        prepared = preprocess_for_ocr(crop, crop_name, 'raw_up3_psm11')
        debug_path = _save_ocr_stage_image(prepared, debug_base, f'{stem}_{crop_name}_raw_up3_psm11.png')
        ok, text, _, _ = _run_tesseract_ocr(debug_path, psm='7', lang='eng', whitelist=TOP_MEMBER_SCORE_WHITELIST)
        if not ok:
            continue
        digits = re.sub(r'\D+', '', str(text or ''))
        if re.fullmatch(r'\d{2,4}', digits):
            values[digits] = values.get(digits, 0.0) + 1.0 + (0.2 if crop_name == 'top_member_score_primary' else 0.0)
            if crop_name == 'top_member_score_primary' and values[digits] >= 1.2:
                return digits
    if not values:
        return ''
    return sorted(values.items(), key=lambda item: (item[1], len(item[0]), item[0]), reverse=True)[0][0]


def _extract_top_member_from_username_crops(
    regions: dict[str, Image.Image],
    debug_base: Path,
    stem: str,
    auxiliary_top_member: dict | None = None,
) -> tuple[dict | None, list[str], str]:
    accepted: dict[str, dict] = {}
    rejected_candidates: list[str] = []
    for crop_name in ['top_member_username_primary', 'top_member_username_a', 'top_member_username_b', 'top_member_username_c']:
        crop = regions.get(crop_name)
        if crop is None:
            continue
        _log('weekly_top_member_crop_used', {'crop_name': crop_name, 'crop_kind': 'username'})
        for strategy_name, psm, lang in _top_member_username_attempts():
            prepared = preprocess_for_ocr(crop, crop_name, strategy_name)
            debug_path = _save_ocr_stage_image(prepared, debug_base, f'{stem}_{crop_name}_{strategy_name}.png')
            ok, text, _, err = _run_tesseract_ocr(debug_path, psm=psm, lang=lang, whitelist=TOP_MEMBER_OCR_WHITELIST)
            if not ok:
                if err:
                    rejected_candidates.append(f'{crop_name}:{strategy_name}:ocr_error')
                continue
            raw_text = str(text or '').strip().splitlines()[0].strip() if str(text or '').strip() else ''
            cleaned, raw = clean_top_member_name(raw_text)
            if not cleaned:
                reason = _top_member_rejection_reason(raw_text)
                event_name = 'weekly_top_member_noise_rejected' if reason in {'repeated_char_noise', 'noise_token'} else 'weekly_top_member_candidate_rejected'
                _log(event_name, {'crop_name': crop_name, 'strategy': strategy_name, 'raw_text': raw_text[:80], 'reason': reason or 'clean_failed'})
                if raw_text:
                    rejected_candidates.append(raw_text[:40])
                continue
            score = _candidate_quality_score(cleaned, crop_name, raw_text=raw_text)
            entry = accepted.setdefault(cleaned, {'name': cleaned, 'score': 0.0, 'votes': 0, 'raw': raw or raw_text, 'crop_name': crop_name, 'raw_hits': []})
            entry['score'] += score
            entry['votes'] += 1
            entry['raw_hits'].append({'crop_name': crop_name, 'strategy': strategy_name, 'raw_text': raw_text[:80], 'score': score})
            if crop_name == 'top_member_username_primary' and entry.get('crop_name') != 'top_member_username_primary':
                entry['crop_name'] = crop_name
                entry['raw'] = raw or raw_text
            if entry['votes'] >= 3 and entry['score'] >= 1.8:
                break
        winner = accepted.get(max(accepted, key=lambda key: (accepted[key]['score'], accepted[key]['votes'])) if accepted else '', None) if accepted else None
        if winner and winner.get('votes', 0) >= 3 and float(winner.get('score', 0.0) or 0.0) >= 1.8:
            break

    if accepted:
        viable = [item for item in accepted.values() if float(item.get('score', 0.0) or 0.0) >= 0.85]
        if not viable:
            for item in accepted.values():
                _log('weekly_top_member_noise_rejected', {'crop_name': item.get('crop_name', ''), 'raw_text': item.get('name', '')[:80], 'reason': 'score_below_accept_threshold'})
            _log('weekly_top_member_final', {'name': '', 'score': '', 'confidence': 'null', 'reason': 'no_reliable_candidate'})
            return None, rejected_candidates[:8], 'no_reliable_candidate'
        winner = sorted(
            viable,
            key=lambda item: (item['score'], item['votes'], bool(re.search(r'\d', item['name'])), len(item['name'])),
            reverse=True,
        )[0]
        confidence = 'high' if winner['votes'] >= 3 and winner['score'] >= 1.8 else 'medium'
        score_text = _extract_top_member_score_from_crops(regions, debug_base, stem)
        top = {
            'rank': 1,
            'name': winner['name'],
            'score': score_text,
            'extra': '',
            'confidence': confidence,
            'raw': winner.get('raw', ''),
            'bbox': [0, 0, 0, 0],
            'center_x_ratio': None,
        }
        _log('weekly_top_member_final', {
            'name': winner['name'],
            'score': score_text,
            'confidence': confidence,
            'reason': 'username_crop_consensus',
            'votes': winner['votes'],
            'crop_name': winner.get('crop_name', ''),
        })
        candidates = [x['name'] for x in sorted(accepted.values(), key=lambda item: (item['score'], item['votes']), reverse=True)]
        return top, candidates[:8], 'username_crop_consensus'

    if isinstance(auxiliary_top_member, dict):
        auxiliary_name = str(auxiliary_top_member.get('name', '') or '').strip()
        auxiliary_reason = _top_member_rejection_reason(auxiliary_name)
        if auxiliary_name:
            event_name = 'weekly_top_member_noise_rejected' if auxiliary_reason in {'repeated_char_noise', 'noise_token'} else 'weekly_top_member_candidate_rejected'
            _log(event_name, {'crop_name': 'auxiliary_large_crop', 'raw_text': auxiliary_name[:80], 'reason': auxiliary_reason or 'full_crop_not_allowed'})

    _log('weekly_top_member_final', {'name': '', 'score': '', 'confidence': 'null', 'reason': 'no_reliable_candidate'})
    return None, rejected_candidates[:8], 'no_reliable_candidate'


def _escape_raw_newlines_inside_quoted_literals(text: str) -> str:
    out: list[str] = []
    quote = ''
    escaped = False
    for ch in str(text or ''):
        if quote:
            if escaped:
                out.append(ch)
                escaped = False
                continue
            if ch == '\\':
                out.append(ch)
                escaped = True
                continue
            if ch == quote:
                out.append(ch)
                quote = ''
                continue
            if ch == '\n':
                out.append('\\n')
                continue
            out.append(ch)
            continue
        out.append(ch)
        if ch in {'"', "'"}:
            quote = ch
    return ''.join(out)


def _qqma_weekly_object_literal_candidate(text: str) -> str:
    raw = str(text or '').strip()
    if not (raw.startswith('(') and raw.endswith(')')):
        return ''
    inner = raw[1:-1].strip()
    if not inner or ':' not in inner:
        return ''
    candidate = '{' + inner + '}'
    candidate = re.sub(r'([\{,]\s*)([A-Za-z_][A-Za-z0-9_]*)\s*:', r"\1'\2':", candidate)
    return _escape_raw_newlines_inside_quoted_literals(candidate)


def _parse_qqma_weekly_json(reply: str) -> dict[str, Any]:
    text = str(reply or '').strip()
    if not text:
        return {}
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.I).strip()
        text = re.sub(r'\s*```$', '', text).strip()
    candidates = [text]
    brace_start = text.find('{')
    brace_end = text.rfind('}')
    if brace_start >= 0 and brace_end > brace_start:
        candidates.append(text[brace_start:brace_end + 1])
    object_literal = _qqma_weekly_object_literal_candidate(text)
    if object_literal:
        candidates.append(object_literal)
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if not isinstance(parsed, dict):
                return {}
            nested_reply = str(parsed.get('reply') or '').strip()
            if nested_reply and nested_reply != candidate:
                nested = _parse_qqma_weekly_json(nested_reply)
                if nested:
                    return nested
            return parsed
        except Exception:
            pass
        try:
            parsed = ast.literal_eval(candidate)
            if not isinstance(parsed, dict):
                return {}
            nested_reply = str(parsed.get('reply') or '').strip()
            if nested_reply and nested_reply != candidate:
                nested = _parse_qqma_weekly_json(nested_reply)
                if nested:
                    return nested
            return parsed
        except Exception:
            pass
    return {}


def _weekly_persistent_worker_url() -> str:
    cfg = get_feature_config('persistent_backend')
    return str(cfg.get('worker_url') or 'http://127.0.0.1:18916').strip() or 'http://127.0.0.1:18916'


def _post_worker_json(url: str, payload: dict[str, Any], timeout_seconds: int = 20) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json; charset=utf-8'}, method='POST')
    with urllib.request.urlopen(req, timeout=max(1, int(timeout_seconds))) as resp:
        data = json.loads(resp.read().decode('utf-8', errors='replace'))
    return data if isinstance(data, dict) else {}


def _qqma_json_matches_request(parsed: dict[str, Any], *, request_marker: str = '') -> bool:
    marker = str(request_marker or '').strip()
    if not marker:
        return True
    parsed_marker = str(parsed.get('request_marker') or parsed.get('request_id') or parsed.get('trace_id') or '').strip()
    return not parsed_marker or parsed_marker == marker


def _resolve_qqma_json_reply(result: dict[str, Any], *, submitted_after_ms: int, timeout_seconds: int, event_prefix: str, request_marker: str = '') -> str:
    direct = str((result or {}).get('reply', '') or '').strip() if isinstance(result, dict) else ''
    parsed_direct = _parse_qqma_weekly_json(direct)
    if parsed_direct and _qqma_json_matches_request(parsed_direct, request_marker=request_marker):
        return direct
    if not isinstance(result, dict) or not bool(result.get('reply_suppressed', False)):
        if direct:
            _log(f'{event_prefix}_non_json_reply_ignored', {'reply_preview': direct[:160]})
        return ''
    session_key = str(result.get('session_key') or '').strip()
    if not session_key:
        return ''
    run_id = str(result.get('run_id') or '').strip()
    trace_id = str(result.get('trace_id') or result.get('_trace_id') or request_marker or '').strip()
    worker_url = _weekly_persistent_worker_url().rstrip('/')
    after_ms = max(0, int(submitted_after_ms or 0) - 250)
    deadline = time.time() + max(1, int(timeout_seconds))
    last_text = ''
    _log(f'{event_prefix}_wait_started', {'session_key': session_key, 'run_id': run_id, 'trace_id': trace_id, 'after_timestamp_ms': after_ms, 'timeout_seconds': int(timeout_seconds)})
    while time.time() < deadline:
        try:
            payload = _post_worker_json(
                f'{worker_url}/session-outputs',
                {
                    'session_key': session_key,
                    'after_timestamp_ms': after_ms,
                    'limit': WEEKLY_QQMA_SESSION_OUTPUT_LIMIT,
                    'active_run_ids': [run_id] if run_id else [],
                    'active_run_contexts': [{'run_id': run_id, 'trace_id': trace_id, 'submitted_ms': submitted_after_ms}] if run_id else [],
                    'trace_id': trace_id,
                },
                timeout_seconds=min(20, max(2, int(deadline - time.time()) + 1)),
            )
            outputs = payload.get('outputs') if isinstance(payload.get('outputs'), list) else []
            for output in outputs:
                if not isinstance(output, dict):
                    continue
                text = str(output.get('text') or output.get('reply') or '').strip()
                if not text:
                    continue
                last_text = text
                output_run_id = str(output.get('run_id') or '').strip()
                if run_id and output_run_id and output_run_id != run_id:
                    _log(f'{event_prefix}_foreign_run_output_ignored', {'session_key': session_key, 'run_id': run_id, 'output_run_id': output_run_id, 'output_id': str(output.get('id') or '')[:80]})
                    continue
                parsed = _parse_qqma_weekly_json(text)
                if parsed and _qqma_json_matches_request(parsed, request_marker=request_marker):
                    _log(f'{event_prefix}_wait_finished', {'session_key': session_key, 'run_id': run_id, 'output_id': str(output.get('id') or '')[:80]})
                    return text
            time.sleep(0.5)
        except Exception as exc:
            _log(f'{event_prefix}_wait_error', {'session_key': session_key, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:240]})
            time.sleep(0.5)
    _log(f'{event_prefix}_wait_timeout', {'session_key': session_key, 'run_id': run_id, 'last_text_preview': last_text[:160]})
    return ''


def _normalize_progress_value(value: Any, completed_value: Any = None, total_value: Any = None) -> tuple[str, int | None, int, str]:
    # Legion weekly task rewards have 10 slots. Ignore x/7 task-round text unless QQMA
    # separately reports a 10-slot completed_rewards value from the green reward cells.
    total = 10
    raw = str(value or '').strip()
    completed: int | None = None
    matched = PROGRESS_PATTERN.search(raw) or re.search(r'(\d{1,2})\s*/\s*(\d{1,2})', raw)
    if matched:
        try:
            matched_total = int(matched.group(2))
            if matched_total == total:
                completed = max(0, int(matched.group(1)))
        except Exception:
            completed = None
    if completed is None:
        try:
            explicit_total = int(float(str(total_value).strip())) if total_value is not None and str(total_value).strip() != '' else total
            if explicit_total == total and completed_value is not None and str(completed_value).strip() != '':
                completed = max(0, int(float(str(completed_value).strip())))
        except Exception:
            completed = None
    if completed is None:
        return '', None, total, 'unknown'
    completed = min(completed, total)
    return f'{completed}/{total}', completed, total, 'completed_all' if completed == total else f'progress_{completed}'


def _normalize_qqma_ranking_members(value: Any) -> list[dict]:
    raw_items = value if isinstance(value, list) else []
    out: list[dict] = []
    for idx, entry in enumerate(raw_items[:3], start=1):
        if isinstance(entry, dict):
            name = str(entry.get('name') or entry.get('username') or entry.get('member') or '').strip()
            score = str(entry.get('score') or entry.get('points') or entry.get('contribution') or '').strip()
            rank_raw = entry.get('rank', idx)
        else:
            name = str(entry or '').strip()
            score = ''
            rank_raw = idx
        if not name:
            continue
        try:
            rank = int(rank_raw)
        except Exception:
            rank = idx
        out.append({'rank': rank, 'name': name[:64], 'score': score[:32], 'extra': '', 'confidence': 'qqma', 'raw': entry})
    return out



def _normalize_qqma_screenshot_kind(value: Any) -> str:
    raw = str(value or '').strip().lower()
    if raw in {'weekly_task_progress', 'task_progress', 'wotb_weekly_task', 'wotb_weekly_progress'}:
        return 'weekly_task_progress'
    if raw in {'chat_screenshot', 'group_chat', 'qq_chat', 'conversation'}:
        return 'chat_screenshot'
    if raw in {'battle_result', 'profile', 'garage', 'store', 'other_game_ui', 'other'}:
        return raw
    return raw or 'unknown'


def _normalize_visible_evidence(value: Any) -> list[str]:
    if isinstance(value, list):
        raw_items = value
    elif isinstance(value, str) and value.strip():
        raw_items = [value]
    else:
        raw_items = []
    out: list[str] = []
    for item in raw_items[:12]:
        text = str(item or '').strip()
        if text:
            out.append(text[:120])
    return out


def _weekly_task_evidence_gate(parsed: dict[str, Any], *, progress: str, completed: int | None, ranking_members: list[dict]) -> tuple[bool, str, str, list[str]]:
    """Accept only screenshots QQMA explicitly classifies as WOTB weekly task progress.

    QQA does not OCR or crop locally, but it must not treat any numeric QQMA output as a valid
    task screenshot. This gate requires QQMA to make an explicit kind decision and provide
    visible UI evidence from the image before cache writes are considered valid.
    """
    screenshot_kind = _normalize_qqma_screenshot_kind(parsed.get('screenshot_kind') or parsed.get('image_type') or parsed.get('kind'))
    evidence = _normalize_visible_evidence(parsed.get('visible_evidence') or parsed.get('evidence') or parsed.get('ui_evidence'))
    if screenshot_kind != 'weekly_task_progress':
        return False, f'not_weekly_task_screenshot:{screenshot_kind}', screenshot_kind, evidence
    if not progress or completed is None:
        return False, 'qqma_progress_missing', screenshot_kind, evidence
    evidence_text = ' '.join(evidence)
    has_task_anchor = any(token in evidence_text for token in ('任务', '奖励', '军团任务', '每周', '本周', '进度'))
    has_numeric_anchor = bool(re.search(r'\b\d{1,2}\s*/\s*10\b', evidence_text)) or completed is not None
    if not evidence or not has_task_anchor or not has_numeric_anchor:
        return False, 'weekly_task_evidence_missing', screenshot_kind, evidence
    return True, '', screenshot_kind, evidence


def _validation_from_qqma_weekly_reply(reply: str, *, image_path: str = '', started: float | None = None, request_marker: str = '') -> dict[str, Any]:
    parsed = _parse_qqma_weekly_json(reply)
    if parsed and not _qqma_json_matches_request(parsed, request_marker=request_marker):
        parsed = {}
    progress, completed, total, status = _normalize_progress_value(parsed.get('progress') or parsed.get('detected_progress'), parsed.get('completed_rewards'), parsed.get('total_rewards'))
    ranking_members = _normalize_qqma_ranking_members(parsed.get('top_contributors') or parsed.get('ranking_members') or parsed.get('members'))
    subgroup_from_image = normalize_weekly_subgroup(str(parsed.get('subgroup') or parsed.get('subgroup_from_image') or ''))
    if subgroup_from_image == 'unknown':
        subgroup_from_image = _detect_subgroup_value(str(parsed.get('subgroup') or parsed.get('subgroup_from_image') or ''))
    confidence_raw = parsed.get('confidence', 0.0)
    try:
        confidence = max(0.0, min(1.0, float(confidence_raw)))
    except Exception:
        confidence = 0.85 if progress else 0.0
    if progress and confidence <= 0:
        confidence = 0.85
    evidence_ok, evidence_reason, screenshot_kind, visible_evidence = _weekly_task_evidence_gate(parsed, progress=progress, completed=completed, ranking_members=ranking_members)
    top_member = ranking_members[0] if ranking_members else None
    valid = bool(parsed.get('is_valid', False)) and evidence_ok
    invalid_reason = '' if valid else (evidence_reason or str(parsed.get('reason') or 'qqma_progress_missing'))
    validation_status = 'validated' if valid else ('invalid_image' if parsed else 'qqma_parse_failed')
    result = _empty_validation(invalid_reason, validation_status)
    result.update({
        'is_valid': valid,
        'supported': True,
        'valid': valid,
        'detected_progress': progress,
        'completed_rewards': completed,
        'total_rewards': total,
        'progress_status': status,
        'top_member': top_member,
        'ranking_members': ranking_members,
        'confidence': confidence,
        'reason': '' if valid else invalid_reason,
        'screenshot_kind': screenshot_kind,
        'visible_evidence': visible_evidence,
        'image_validation_status': validation_status,
        'recognized_text': str(reply or '')[:2000],
        'recognized_text_preview': str(reply or '')[:300],
        'progress': progress,
        'top_member_name': str((top_member or {}).get('name', '') or ''),
        'members': [str(x.get('name', '') or '') for x in ranking_members],
        'subgroup_from_image': subgroup_from_image if subgroup_from_image != 'unknown' else '',
        'ocr_backend': 'qqma_vision',
        'validator_version': VALIDATOR_VERSION,
    })
    if request_marker:
        result['request_marker'] = request_marker
    if started is not None:
        result['elapsed_ms'] = int((time.time() - started) * 1000)
    if image_path:
        _log('weekly_qqma_image_parse_finished', {'image_path': str(image_path)[:200], 'valid': valid, 'progress': progress, 'subgroup': result['subgroup_from_image'], 'top_members': result['members'][:3], 'elapsed_ms': int((time.time() - (started or time.time())) * 1000)})
    return result


def _request_qqma_weekly_image_parse(image_path: str, raw_text: str = '', subgroup_hint: str = '') -> dict[str, Any]:
    started = time.time()
    submitted_after_ms = int(started * 1000)
    candidate = Path(str(image_path or '')).resolve()
    _log('weekly_qqma_image_parse_started', {'image_path': str(candidate)[:200], 'subgroup_hint': str(subgroup_hint or '')[:80]})
    if not candidate.exists() or not candidate.is_file():
        result = _empty_validation('image_missing', 'missing')
        _log('weekly_qqma_image_parse_failed', {'image_path': str(candidate)[:200], 'reason': result['reason']})
        return result
    request_marker = f'weekly-image-{int(started * 1000)}-{uuid.uuid4().hex[:12]}'
    content = (
        '你是 Alyx 的军团周报截图识别器。本轮 Alyx 只负责保存原图、用户原文和分团线索；所有图片内容识别必须由你完成。\n'
        '请使用可用图片分析能力读取 raw_image_path 指向的原始截图，先判断它是不是坦克世界闪击战/军团每周任务进度奖励页的原图。\n'
        '如果图片只是 QQ/群聊截图、聊天记录截图、含有别人已发送的进度回复、相册/文件/投票等聊天界面，必须输出 is_valid=false，screenshot_kind=chat_screenshot，不要从聊天文字里抽取进度。\n'
        '只有图片主体本身清晰显示军团每周任务/奖励进度 UI 时，才允许输出 is_valid=true，并识别：分团、任务进度、已完成奖励格数量、总奖励格数量、前三贡献者。\n'
        '当前版本可能显示 x/7 任务轮次，也可能显示 x/10 奖励格。若图片清晰显示军团任务页面和 x/7（例如 2/7），不要因此判为非任务截图，但绝对不能把 x/7 的分子当作 completed_rewards。\n'
        '任务总进度上限一定是 10。实际进度必须优先读取页面中部/奖励条下方的明确文字，例如“军团已解锁 6/10 个奖励”；只要这个 x/10 文本清晰可见，就必须以它作为 completed_rewards 和 progress，不得再用顶部奖励条推翻。只有看不到明确 x/10 文本时，才看顶部横向 10 个奖励格/奖励进度条：从左到右只统计奖励格本体已经明显绿色填充、点亮或被完成高亮覆盖的格子数量，输出 progress=completed_rewards/10、total_rewards=10。绿色连线、底部进度线、格子边框、横向光效、背景色延伸只能说明路径连接，不能单独证明该奖励格已完成，绝对不能把一条贯穿的绿色线直接当成 10 个格子全完成。判定 10/10 必须同时满足：没有更明确的 x/10 文本与之冲突，10 个奖励格边界清晰可分辨，并且每一个奖励格本体都明确呈完成/点亮状态。若文字显示 6/10，即使顶部背景/绿色线看起来延伸很远，也必须输出 completed_rewards=6、progress=6/10；若只靠格子计数且只有前 6 个格子本体明确完成，就必须输出 6/10。右侧 2/7、3/7 等只代表任务轮次，绝对不能当作 completed_rewards。格子里的锁/箱子/金币/星星等是奖励图标或领取状态，不等于未完成；不要因为部分奖励图标像锁而少算，但也不要因为格子之间有绿色连线而多算。前三贡献者名字看不清时可以留空，绝对不能因此把奖励进度置空或判失败。若明确 x/10 文本和顶部格子本体都无法可靠计数，则不要采信 x/7，输出低置信或 qqma_parse_failed，并说明需要按绿色格子本体复验。\n'
        '只返回严格 JSON，不要 markdown，不要解释，并原样带回 request_marker。固定格式：'
        '{"request_marker":"...","is_valid":true,"screenshot_kind":"weekly_task_progress","visible_evidence":["军团任务","奖励进度 7/10"],"subgroup":"HHC-B","progress":"7/10","completed_rewards":7,"total_rewards":10,'
        '"top_contributors":[{"rank":1,"name":"player","score":""},{"rank":2,"name":"player2","score":""},{"rank":3,"name":"player3","score":""}],'
        '"confidence":0.0,"reason":""}；非任务截图固定格式：{"request_marker":"...","is_valid":false,"screenshot_kind":"chat_screenshot","visible_evidence":["QQ群聊界面"],"progress":"","completed_rewards":null,"total_rewards":10,"top_contributors":[],"confidence":0.0,"reason":"not_weekly_task_screenshot"}\n'
        f'request_marker: {request_marker}\n'
        f'用户原文：{str(raw_text or "")[:500]}\n'
        f'Alyx已知分团线索：{str(subgroup_hint or "")[:80] or "unknown"}\n'
        f'raw_image_path: {candidate}'
    )
    checksum = compute_image_checksum(str(candidate))[:16] or candidate.stem
    session_key = _weekly_qqma_session_key(
        'image-parse',
        week_id=current_week_id(),
        discriminator=f'{checksum}-{request_marker}',
    )
    payload = {
        'content': content,
        'task_type': 'weekly_report_image_parse',
        'user': {'user_id': MASTER_USER_ID, 'role': 'master'},
        'group': {'group_id': _weekly_target_group_id(), 'allowed': True},
        'conversation_context': {'recent': [], 'summary': ''},
        'raw_content': content,
        'debug_backend': 'persistent',
        'persistent_session_key': session_key,
        'persistent_submit_only': True,
        'disable_route_polling': True,
        '_trace_id': request_marker,
        'source_facts': [{'type': 'weekly_report_raw_image_path', 'path': str(candidate), 'name': candidate.name}],
        'knowledge_context': [],
    }
    try:
        _ensure_weekly_qqma_session_model(session_key)
        raw_result = generate_model_reply(payload, 180)
    except Exception as exc:
        result = _empty_validation(str(exc)[:120], 'qqma_parse_failed')
        _log('weekly_qqma_image_parse_failed', {'image_path': str(candidate)[:200], 'reason': exc.__class__.__name__, 'elapsed_ms': int((time.time() - started) * 1000)})
        return result
    raw_result_dict = raw_result if isinstance(raw_result, dict) else {}
    reply = _resolve_qqma_json_reply(raw_result_dict, submitted_after_ms=submitted_after_ms, timeout_seconds=180, event_prefix='weekly_qqma_image_parse', request_marker=request_marker) if isinstance(raw_result, dict) else str(raw_result or '').strip()
    result = _validation_from_qqma_weekly_reply(reply, image_path=str(candidate), started=started, request_marker=request_marker)
    if result.get('image_validation_status') == 'qqma_parse_failed':
        result.update({
            'late_adoption': {
                'session_key': session_key,
                'run_id': str(raw_result_dict.get('run_id') or ''),
                'trace_id': request_marker,
                'request_marker': request_marker,
                'submitted_after_ms': submitted_after_ms,
                'timeout_seconds': 240,
            }
        })
    return result


def validate_weekly_report_image(image_path: str, raw_text: str = '', subgroup_hint: str = '') -> dict:
    return _request_qqma_weekly_image_parse(image_path, raw_text=raw_text, subgroup_hint=subgroup_hint)


def _safe_image_out_path(week_id: str, message_id: str, idx: int, suffix: str = '.jpg', group_id: str | None = None) -> Path:
    ext = suffix.lower() if suffix.lower() in ALLOWED_IMAGE_EXTS else '.jpg'
    safe_id = re.sub(r'[^a-zA-Z0-9._-]+', '_', str(message_id or 'unknown'))[:80]
    return uploads_dir(week_id, group_id) / f'{safe_id}_{idx}{ext}'


def _fallback_find_image_for_item(week_id: str, group_id: str, item: dict[str, Any]) -> str:
    msg_id = str(item.get('message_id', '') or '').strip()
    candidates: list[Path] = []
    for b in [uploads_dir(week_id, group_id), images_dir(week_id, group_id), recovered_dir(week_id, group_id)]:
        if b.exists():
            for p in b.glob('*'):
                if p.is_file() and p.suffix.lower() in ALLOWED_IMAGE_EXTS and (not msg_id or msg_id in p.name):
                    candidates.append(p)
    inbound = SERVICE_ROOT / 'state/inbound_images'
    if inbound.exists() and msg_id:
        for p in inbound.glob(f'{msg_id}*/image_0.*'):
            if p.is_file() and p.suffix.lower() in ALLOWED_IMAGE_EXTS:
                candidates.append(p)
    if not candidates:
        _log('weekly_report_upload_image_missing', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'message_id': msg_id})
        return ''
    candidates = sorted(candidates, key=lambda x: x.stat().st_mtime, reverse=True)
    pick = candidates[0]
    if pick.parent.name == 'inbound_images' or 'inbound_images' in str(pick.parent):
        target = _safe_image_out_path(week_id, msg_id or 'unknown', 0, pick.suffix, group_id)
        ok, saved_path, _ = _copy_local_image(str(pick), target)
        if ok:
            _log('weekly_report_upload_image_recovered', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'message_id': msg_id, 'saved_path': saved_path})
            return saved_path
    return str(pick)


def _image_stat_signature(path_value: str) -> dict[str, Any]:
    candidate = Path(str(path_value or ''))
    try:
        stat = candidate.stat()
    except Exception:
        return {
            'image_path': str(path_value or ''),
            'mtime': None,
            'size': None,
            'validator_version': VALIDATOR_VERSION,
        }
    return {
        'image_path': str(candidate),
        'mtime': int(stat.st_mtime_ns),
        'size': int(stat.st_size),
        'validator_version': VALIDATOR_VERSION,
    }


def _validation_cache_matches(item: dict, image_path_value: str, force_revalidate: bool = False) -> tuple[bool, str]:
    if force_revalidate:
        return False, 'force_revalidate'
    validation = item.get('image_validation') if isinstance(item.get('image_validation'), dict) else None
    cache = item.get('image_validation_cache') if isinstance(item.get('image_validation_cache'), dict) else None
    if not validation:
        return False, 'missing_validation'
    if not cache:
        return False, 'missing_cache'
    status = str(validation.get('image_validation_status') or '').strip()
    if status in QQMA_PARSE_PENDING_STATUSES:
        return False, f'pending_validation_status:{status}'
    current = _image_stat_signature(image_path_value)
    if str(cache.get('image_path', '') or '') != str(current.get('image_path', '') or ''):
        return False, 'path_changed'
    if cache.get('mtime') != current.get('mtime'):
        return False, 'mtime_changed'
    if cache.get('size') != current.get('size'):
        return False, 'size_changed'
    if str(cache.get('validator_version', '') or '') != VALIDATOR_VERSION:
        return False, 'validator_version_changed'
    return True, 'cache_valid'


def _validate_and_cache_item(item: dict, image_path_value: str, counters: dict[str, int] | None = None, force_revalidate: bool = False) -> tuple[dict, bool]:
    cache_hit, reason = _validation_cache_matches(item, image_path_value, force_revalidate=force_revalidate)
    if cache_hit:
        if counters is not None:
            counters['cache_hit_count'] = int(counters.get('cache_hit_count', 0) or 0) + 1
        _log('weekly_validation_cache_hit', {'message_id': str(item.get('message_id', '') or ''), 'image_name': Path(str(image_path_value)).name, 'reason': reason})
        return dict(item.get('image_validation', {}) if isinstance(item.get('image_validation'), dict) else {}), False
    if counters is not None:
        counters['rerun_count'] = int(counters.get('rerun_count', 0) or 0) + 1
    _log('weekly_validation_cache_miss', {'message_id': str(item.get('message_id', '') or ''), 'image_name': Path(str(image_path_value)).name, 'reason': reason})
    _log('weekly_validation_rerun_reason', {'message_id': str(item.get('message_id', '') or ''), 'image_name': Path(str(image_path_value)).name, 'reason': reason})
    validation = validate_weekly_report_image(image_path_value, raw_text=str(item.get('raw_text', '') or ''), subgroup_hint=str(item.get('subgroup', '') or ''))
    qqma_subgroup = normalize_weekly_subgroup(str(validation.get('subgroup_from_image', '') or ''))
    if str(item.get('subgroup', 'unknown') or 'unknown') == 'unknown' and qqma_subgroup != 'unknown':
        item['subgroup'] = qqma_subgroup
        item['subgroup_source'] = 'qqma_image_parse'
    cache = _image_stat_signature(image_path_value)
    cache['validated_at'] = datetime.now(timezone.utc).isoformat()
    cache['validator_version'] = VALIDATOR_VERSION
    item['image_validation'] = validation
    item['image_validation_cache'] = cache
    return validation, True


def _download_image(url: str, out_path: Path) -> tuple[bool, str, str]:
    _log('weekly_image_download_started', {'url_preview': str(url)[:160], 'file_name': out_path.name})
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with httpx.Client(timeout=10, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            content = resp.content
            if len(content) > MAX_DOWNLOAD_BYTES:
                raise ValueError('file_too_large')
            out_path.write_bytes(content)
        _log('weekly_image_download_success', {'file_name': out_path.name})
        return True, str(out_path), ''
    except Exception as exc:
        _log('weekly_image_download_failed', {'file_name': out_path.name, 'reason': exc.__class__.__name__})
        return False, '', exc.__class__.__name__


def save_weekly_upload_image(raw_url: str, raw_file: str, image_file_id: str, week_id: str, group_id: str, message_id: str) -> tuple[str, str, str]:
    image_path_value = ''
    download_status = 'failed'
    download_error = ''
    if raw_url.startswith('http://') or raw_url.startswith('https://'):
        suffix = Path(raw_url.split('?', 1)[0]).suffix.lower() or '.jpg'
        ok, image_path_value, download_error = _download_image(raw_url, _safe_image_out_path(week_id, message_id, 0, suffix, group_id))
        download_status = 'downloaded' if ok else 'failed'
    elif raw_file:
        suffix = Path(raw_file).suffix.lower() or '.jpg'
        ok, image_path_value, download_error = _copy_local_image(raw_file, _safe_image_out_path(week_id, message_id, 0, suffix, group_id))
        download_status = 'downloaded' if ok else 'failed'
    elif image_file_id:
        download_status = 'pending_download'
    return image_path_value, download_status, download_error


def _copy_local_image(src: str, out_path: Path) -> tuple[bool, str, str]:
    try:
        candidate = Path(str(src or '')).resolve()
        if not candidate.exists() or not candidate.is_file() or candidate.suffix.lower() not in ALLOWED_IMAGE_EXTS:
            return False, '', 'invalid_local_image'
        out_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(candidate, out_path)
        return True, str(out_path), ''
    except Exception as exc:
        return False, '', exc.__class__.__name__


def _ensure_metadata_shape(metadata: dict, week_id: str, group_id: str) -> dict:
    if not isinstance(metadata, dict):
        metadata = {}
    metadata.setdefault('week_id', week_id)
    metadata.setdefault('group_id', group_id)
    metadata.setdefault('items', [])
    metadata.setdefault('finalized_at', '')
    metadata.setdefault('finalized_by', '')
    return metadata


def _weekly_report_is_finalized(group_id: str, week_id: str | None = None) -> bool:
    gid = _normalized_group_id(group_id)
    wid = week_id or current_week_id()
    metadata = _ensure_metadata_shape(_load_json(metadata_path(wid, gid), {}), wid, gid)
    return bool(str(metadata.get('finalized_at', '') or '').strip())


def _weekly_report_finalized_reply() -> str:
    return '本周汇报已经生成完成喵，本周任务进度提交已关闭。'


def weekly_trigger_check(context: dict | None) -> dict:
    ctx = context or {}
    group_id = str(ctx.get('group_id', '') or '').strip()
    content = str(ctx.get('content', '') or '').strip()
    raw_text = str(ctx.get('raw_text', '') or content).strip()
    segments = ctx.get('message_segments', []) or []
    images = _extract_images(ctx.get('media'), segments)
    direct_command_ok = is_direct_weekly_subgroup_upload_command(raw_text, content, segments)
    mention_ok = _has_explicit_weekly_mention(ctx)
    group_ok = _is_report_group(group_id)
    keyword_ok = _has_weekly_keywords(raw_text, content, segments)
    image_ok = len(images) > 0
    result = {
        'group_ok': group_ok,
        'mention_ok': mention_ok,
        'keyword_ok': keyword_ok,
        'image_ok': image_ok,
        'group_id': group_id,
        'raw_text': raw_text[:160],
        'image_count': len(images),
        'matched_subgroup': _detect_subgroup_value(f'{raw_text} {content}'.strip()),
        'direct_command_ok': direct_command_ok,
    }
    _log('weekly_report_trigger_checked', result)
    if keyword_ok:
        _log('weekly_report_keyword_matched', {'group_id': group_id, 'raw_text': raw_text[:160]})
    return result


def is_weekly_report_message(context: dict | None) -> bool:
    result = weekly_trigger_check(context)
    ok = all([result['group_ok'], result['mention_ok'], result['keyword_ok'], result['image_ok']])
    if not ok:
        _log('weekly_report_trigger_rejected', result)
    return ok


def _adopt_late_weekly_image_validation(group_id: str, week_id: str, submission_id: str, image_path_value: str, validation: dict[str, Any]) -> bool:
    if not isinstance(validation, dict) or not validation.get('is_valid'):
        return False
    group_id_norm = _normalized_group_id(group_id)
    lock = _lock_for(GROUP_LOCKS, group_id_norm)
    with lock:
        meta_path = metadata_path(week_id, group_id_norm)
        metadata = _ensure_metadata_shape(_load_json(meta_path, {}), week_id, group_id_norm)
        items = metadata.get('items') if isinstance(metadata.get('items'), list) else []
        changed = False
        for item in items:
            if not isinstance(item, dict) or str(item.get('submission_id') or '') != str(submission_id or ''):
                continue
            current_validation = item.get('image_validation') if isinstance(item.get('image_validation'), dict) else {}
            current_status = str(current_validation.get('image_validation_status') or '').strip()
            if current_status not in QQMA_PARSE_PENDING_STATUSES:
                _log('weekly_late_validation_not_adopted', {'group_id': group_id_norm, 'week_id': week_id, 'submission_id': submission_id, 'reason': f'current_status:{current_status}'})
                return False
            qqma_subgroup = normalize_weekly_subgroup(str(validation.get('subgroup_from_image', '') or ''))
            reconciled_subgroup, changed_by_image = _reconcile_weekly_subgroup(str(item.get('subgroup', 'unknown') or 'unknown'), qqma_subgroup)
            if changed_by_image:
                item['subgroup'] = reconciled_subgroup
                item['subgroup_source'] = 'late_qqma_image_parse' if str(item.get('subgroup_source') or '') == 'unknown' else f"{item.get('subgroup_source')}+late_qqma_image_parse"
            item['image_validation'] = dict(validation)
            item['image_validation_cache'] = {
                **_image_stat_signature(image_path_value),
                'validated_at': datetime.now(timezone.utc).isoformat(),
                'validator_version': VALIDATOR_VERSION,
                'late_adopted': True,
            }
            item['late_validation_adopted_at'] = datetime.now(timezone.utc).isoformat()
            changed = True
            break
        if changed:
            metadata['items'] = items
            _save_json(meta_path, metadata)
            _log('weekly_late_validation_adopted', {
                'group_id': group_id_norm,
                'week_id': week_id,
                'submission_id': submission_id,
                'progress': validation.get('detected_progress', ''),
                'confidence': validation.get('confidence', 0),
            })
        return changed


def _start_weekly_late_validation_adoption(group_id: str, week_id: str, submission_id: str, image_path_value: str, late_adoption: dict[str, Any]) -> None:
    if not isinstance(late_adoption, dict):
        return
    session_key = str(late_adoption.get('session_key') or '').strip()
    run_id = str(late_adoption.get('run_id') or '').strip()
    request_marker = str(late_adoption.get('request_marker') or late_adoption.get('trace_id') or '').strip()
    if not session_key:
        return
    submitted_after_ms = int(late_adoption.get('submitted_after_ms') or int(time.time() * 1000))
    timeout_seconds = int(late_adoption.get('timeout_seconds') or 240)

    def _runner() -> None:
        _log('weekly_late_validation_wait_started', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'submission_id': submission_id, 'session_key': session_key, 'run_id': run_id})
        reply = _resolve_qqma_json_reply(
            {'reply_suppressed': True, 'session_key': session_key, 'run_id': run_id, 'trace_id': request_marker},
            submitted_after_ms=submitted_after_ms,
            timeout_seconds=timeout_seconds,
            event_prefix='weekly_late_validation',
            request_marker=request_marker,
        )
        validation = _validation_from_qqma_weekly_reply(reply, image_path=str(image_path_value or ''), request_marker=request_marker)
        adopted = _adopt_late_weekly_image_validation(group_id, week_id, submission_id, image_path_value, validation)
        if adopted:
            subgroup = normalize_weekly_subgroup(str(validation.get('subgroup_from_image') or ''))
            progress = str(validation.get('detected_progress') or '').strip()
            try:
                send_group_text(
                    _normalized_group_id(group_id),
                    f'复验完成喵：{subgroup or "该分团"} 本周汇报截图已识别为 {progress or "进度已确认"}。',
                    source='weekly_late_validation_adopted',
                    context={'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'submission_id': submission_id, 'progress': progress, 'subgroup': subgroup},
                )
                _log('weekly_late_validation_adopted_notice_sent', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'submission_id': submission_id, 'progress': progress, 'subgroup': subgroup})
            except Exception as exc:
                _log('weekly_late_validation_adopted_notice_failed', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'submission_id': submission_id, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:240]})
        _log('weekly_late_validation_wait_finished', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'submission_id': submission_id, 'adopted': adopted, 'status': validation.get('image_validation_status'), 'progress': validation.get('detected_progress', '')})

    thread = threading.Thread(target=_runner, daemon=True, name=f'weekly-late-validate-{_weekly_session_key_part(submission_id, "item")}')
    thread.start()


def _store_item(context: dict) -> dict:
    week_id = current_week_id()
    group_id = _normalized_group_id(str(context.get('group_id', '')))
    if not _is_report_group(group_id):
        return {}
    submission_id = _submission_id(context)
    lock = _lock_for(GROUP_LOCKS, group_id)
    _log('weekly_submission_lock_acquired', {'group_id': group_id, 'submission_id': submission_id})
    with lock:
        meta_path = metadata_path(week_id, group_id)
        metadata = _ensure_metadata_shape(_load_json(meta_path, {}), week_id, group_id)
        if str(metadata.get('finalized_at', '') or '').strip():
            _log('weekly_submission_rejected_after_finalized', {'group_id': group_id, 'week_id': week_id, 'submission_id': submission_id})
            return {'rejected': True, 'reason': 'weekly_report_finalized', 'submission_id': submission_id}
        for existing in list(metadata.get('items', []) or []):
            if str(existing.get('submission_id', '') or '') == submission_id:
                _log('weekly_duplicate_submission_ignored', {'group_id': group_id, 'submission_id': submission_id})
                return existing
        images = _extract_images(context.get('media'), context.get('message_segments'))
    image_info = images[0] if images else {}
    raw_url = str(image_info.get('url') or '')
    raw_file = str(image_info.get('file') or image_info.get('path') or '')
    image_file = str(image_info.get('file_id') or '')
    subgroup, subgroup_source = _detect_subgroup(context)
    display_name = str(context.get('display_name', '') or context.get('nickname', '') or context.get('user_id', '') or '')
    card = str(context.get('card', '') or '')
    nickname = str(context.get('nickname', '') or display_name)
    image_path_value, download_status, download_error = save_weekly_upload_image(
        raw_url=raw_url,
        raw_file=raw_file,
        image_file_id=image_file,
        week_id=week_id,
        group_id=group_id,
        message_id=str(context.get('message_id', 'unknown')),
    )
    if raw_file and not raw_url:
        raw_url = raw_file
    if image_file and download_status == 'pending_download':
        _log('weekly_image_pending_file_id', {'message_id': str(context.get('message_id', '') or '')})

    validation = _empty_validation('image_not_ready', 'pending_download' if download_status == 'pending_download' else 'download_failed')
    if download_status == 'downloaded' and image_path_value:
        validation = validate_weekly_report_image(image_path_value, raw_text=str(context.get('raw_text', '') or context.get('content', '') or ''), subgroup_hint=subgroup)
        qqma_subgroup = normalize_weekly_subgroup(str(validation.get('subgroup_from_image', '') or ''))
        reconciled_subgroup, changed_by_image = _reconcile_weekly_subgroup(subgroup, qqma_subgroup)
        if changed_by_image:
            _log('weekly_report_subgroup_reconciled_from_image', {'message_id': str(context.get('message_id', '') or ''), 'text_subgroup': subgroup, 'image_subgroup': qqma_subgroup, 'resolved_subgroup': reconciled_subgroup})
            subgroup = reconciled_subgroup
            subgroup_source = 'qqma_image_parse' if subgroup_source == 'unknown' else f'{subgroup_source}+qqma_image_parse'
        progress = validation.get('detected_progress', '')
        if validation.get('is_valid') and progress:
            _log('weekly_report_progress_detected', {'message_id': str(context.get('message_id', '') or ''), 'progress': progress})

    item = {
        'submission_id': submission_id,
        'message_id': str(context.get('message_id', '') or ''),
        'user_id': str(context.get('user_id', '') or ''),
        'nickname': nickname,
        'card': card,
        'subgroup': subgroup,
        'subgroup_source': subgroup_source,
        'image_path': image_path_value,
        'image_url': raw_url,
        'image_file_id': image_file,
        'original_message_id': str(context.get('message_id', '') or ''),
        'uploader_user_id': str(context.get('user_id', '') or ''),
        'uploaded_at': datetime.now(timezone.utc).isoformat(),
        'download_status': download_status,
        'download_error': download_error,
        'image_validation': validation,
        'image_validation_cache': {},
        'received_at': str(context.get('timestamp', '') or ''),
        'raw_text': str(context.get('raw_text', '') or context.get('content', '') or ''),
    }
    if download_status == 'downloaded' and image_path_value:
        file_size = 0
        with contextlib.suppress(Exception):
            file_size = int(Path(str(image_path_value)).stat().st_size)
        item['file_size'] = file_size
        item['checksum'] = compute_image_checksum(image_path_value)
        item['image_validation_cache'] = {
            **_image_stat_signature(image_path_value),
            'validated_at': datetime.now(timezone.utc).isoformat(),
            'validator_version': VALIDATOR_VERSION,
        }
        _log('weekly_report_upload_image_persisted', {'group_id': group_id, 'week_id': week_id, 'message_id': item['message_id'], 'image_path': image_path_value, 'file_size': file_size})
    metadata['items'] = [x for x in metadata.get('items', []) if str(x.get('submission_id', '') or '') != submission_id]
    metadata['items'].append(item)
    _save_json(meta_path, metadata)

    validation_status = str(validation.get('image_validation_status') or '').strip()
    if (
        validation_status in QQMA_PARSE_PENDING_STATUSES
        and subgroup != 'unknown'
        and image_path_value
        and not validation.get('is_valid')
    ):
        _log('weekly_report_pending_qqma_parse', {
            'message_id': item['message_id'],
            'subgroup': subgroup,
            'subgroup_source': subgroup_source,
            'download_status': download_status,
            'validation_status': validation.get('image_validation_status'),
            'validation_reason': validation.get('reason', ''),
        })
        _start_weekly_late_validation_adoption(group_id, week_id, submission_id, image_path_value, validation.get('late_adoption') if isinstance(validation.get('late_adoption'), dict) else {})
    elif subgroup == 'unknown' or not image_path_value or not validation.get('is_valid'):
        _log('weekly_report_invalid_submission', {
            'message_id': item['message_id'],
            'subgroup': subgroup,
            'subgroup_source': subgroup_source,
            'download_status': download_status,
            'validation_status': validation.get('image_validation_status'),
            'validation_reason': validation.get('reason', ''),
        })
    else:
        _log('weekly_report_valid_submission', {
            'message_id': item['message_id'],
            'subgroup': subgroup,
            'progress': validation.get('detected_progress', ''),
        })
        _log('weekly_submission_lock_released', {'group_id': group_id, 'submission_id': submission_id})
    return item


def _valid_submission(item: dict) -> bool:
    validation = _effective_validation(item)
    return bool(
        str(item.get('subgroup', 'unknown') or 'unknown') != 'unknown'
        and str(item.get('download_status', '') or '') == 'downloaded'
        and isinstance(validation, dict)
        and bool(validation.get('is_valid'))
    )


def _effective_validation(item: dict) -> dict:
    validation = dict(item.get('image_validation', {}) if isinstance(item.get('image_validation'), dict) else {})
    corrections = item.get('manual_corrections', {}) if isinstance(item.get('manual_corrections'), dict) else {}
    top_member_correction = corrections.get('top_member', {}) if isinstance(corrections.get('top_member'), dict) else {}
    progress_correction = corrections.get('progress', {}) if isinstance(corrections.get('progress'), dict) else {}

    ocr_top_member = validation.get('top_member') if isinstance(validation.get('top_member'), dict) else None
    if ocr_top_member:
        validation['ocr_top_member'] = dict(ocr_top_member)
    else:
        validation['ocr_top_member'] = None

    if top_member_correction.get('name'):
        current_top = validation.get('top_member', {}) if isinstance(validation.get('top_member'), dict) else {}
        merged_top = dict(current_top)
        merged_top['rank'] = 1
        merged_top['name'] = str(top_member_correction.get('name', '') or '').strip()
        merged_top['score'] = str(top_member_correction.get('score', '') or current_top.get('score', '') or '').strip()
        merged_top['extra'] = ''
        merged_top['confidence'] = 'high'
        merged_top['correction_source'] = 'manual'
        validation['top_member'] = merged_top
        validation['top_member_name'] = merged_top['name']
        validation['manual_top_member'] = dict(merged_top)
        validation['final_top_member'] = dict(merged_top)
        validation['correction_source'] = 'manual'
        validation['manual_correction_source'] = 'manual'
    else:
        validation['manual_top_member'] = None
        validation['final_top_member'] = dict(ocr_top_member) if ocr_top_member else None
        if validation.get('final_top_member'):
            validation['correction_source'] = 'ocr'

    if progress_correction.get('detected_progress'):
        detected_progress = str(progress_correction.get('detected_progress', '') or '').strip()
        completed_rewards = progress_correction.get('completed_rewards')
        validation['detected_progress'] = detected_progress
        validation['progress'] = detected_progress
        validation['completed_rewards'] = completed_rewards
        validation['total_rewards'] = int(progress_correction.get('total_rewards', 10) or 10)
        validation['progress_status'] = str(progress_correction.get('progress_status', '') or f'progress_{completed_rewards}')
        validation['is_valid'] = bool(detected_progress)
        validation['valid'] = bool(detected_progress)
        validation['manual_correction_source'] = 'manual'

    return validation


def _progress_summary(validation: dict) -> str:
    progress = str(validation.get('detected_progress', '') or '')
    top_member = validation.get('top_member') if isinstance(validation.get('top_member'), dict) else None
    top_text = _top_member_reply_text(top_member)
    if progress == '10/10':
        return f'10/10，已完成全部任务；{top_text}'
    if progress:
        prefix = progress.split('/', 1)[0]
        return f'{progress}，进度 {prefix}；{top_text}'
    return f'进度未识别；{top_text}'


def _top_member_reply_text(top_member: dict | None) -> str:
    if not isinstance(top_member, dict):
        return '前三贡献未识别'
    name = str(top_member.get('name', '') or '').strip()
    score = str(top_member.get('score', '') or '').strip()
    if not name:
        return '前三贡献未识别'
    return f'本周贡献榜：{name}' + (f'（{score}）' if score else '')


def _weekly_submission_order_value(item: dict) -> str:
    return str(item.get('received_at', '') or item.get('uploaded_at', '') or '')


def _latest_valid_submissions_by_subgroup(items: list[dict]) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    for item in list(items or []):
        if not isinstance(item, dict) or not _valid_submission(item):
            continue
        subgroup = str(item.get('subgroup', 'unknown') or 'unknown')
        if subgroup == 'unknown':
            continue
        current = latest.get(subgroup)
        if current is None or _weekly_submission_order_value(item) >= _weekly_submission_order_value(current):
            latest[subgroup] = item
    return latest


def _status_text(week_id: str | None = None, group_id: str | None = None, resolved_items: list[dict] | None = None, pending_download_count: int | None = None) -> str:
    started = time.time()
    wid = week_id or current_week_id()
    items = list(resolved_items or [])
    if not items:
        metadata = _ensure_metadata_shape(_load_json(metadata_path(wid, group_id), {}), wid, _normalized_group_id(group_id))
        items = list(metadata.get('items', []) or [])
    subgroup_defs = _load_subgroups()
    expected = [str(x.get('name', '') or '').strip() for x in subgroup_defs if str(x.get('name', '') or '').strip() in _allowed_subgroup_names()]
    if not expected:
        expected = _allowed_subgroup_names()
    received_map = _latest_valid_submissions_by_subgroup(items)
    unknown_count = 0
    pending_count = int(pending_download_count or 0)
    pending_parse_count = 0
    rejected_invalid_image_count = 0
    for item in items:
        subgroup = str(item.get('subgroup', 'unknown') or 'unknown')
        if subgroup == 'unknown':
            unknown_count += 1
        if str(item.get('download_status', '') or '') == 'pending_download':
            pending_count += 1
        if not _valid_submission(item):
            validation = item.get('image_validation', {}) if isinstance(item.get('image_validation'), dict) else {}
            validation_status = str(validation.get('image_validation_status') or '').strip()
            if validation_status in QQMA_PARSE_PENDING_STATUSES and str(item.get('download_status', '') or '') == 'downloaded':
                pending_parse_count += 1
                continue
            if subgroup != 'unknown':
                rejected_invalid_image_count += 1
            continue
    missing = [name for name in expected if name not in received_map]
    if received_map:
        ordered_received = [name for name in expected if name in received_map]
        ordered_received.extend(sorted(name for name in received_map if name not in set(ordered_received)))
        received_lines = '\n'.join([f'- {name}：{_progress_summary(_effective_validation(received_map[name]))}' for name in ordered_received]) or '- 暂无'
    else:
        received_lines = '- 暂无'
    missing_lines = '\n'.join([f'- {name}' for name in missing]) if missing else '- 无'
    result = (
        '本周分团汇报汇总：\n'
        f'已收到有效汇报：{len(received_map)}\n'
        f'{received_lines}\n\n'
        '未收到：\n'
        f'{missing_lines}\n\n'
        f'未识别分团：{unknown_count} 张\n'
        f'无效截图：{rejected_invalid_image_count} 张\n'
        f'待复验：{pending_parse_count} 张\n'
        f'待下载：{pending_count} 张\n\n'
        '如需生成本周汇报，请发送：生成本周汇报'
    )
    _log('weekly_status_text_elapsed_ms', {'week_id': wid, 'group_id': _normalized_group_id(group_id), 'weekly_status_text_elapsed_ms': int((time.time() - started) * 1000)})
    return result


def _resolve_pending_images(week_id: str, group_id: str | None = None, force_revalidate: bool = False) -> dict:
    started = time.time()
    _log('weekly_resolve_started', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'force_revalidate': bool(force_revalidate)})
    meta_path = metadata_path(week_id, group_id)
    metadata = _ensure_metadata_shape(_load_json(meta_path, {}), week_id, _normalized_group_id(group_id))
    items = list(metadata.get('items', []) or [])
    changed = False
    pending_count = 0
    counters = {'validation_count': 0, 'cache_hit_count': 0, 'rerun_count': 0}
    for idx, item in enumerate(items):
        current_path = str(item.get('image_path', '') or '')
        if current_path and Path(current_path).exists():
            counters['validation_count'] += 1
            _, reran = _validate_and_cache_item(item, current_path, counters=counters, force_revalidate=force_revalidate)
            changed = changed or reran
            _log('weekly_image_path_resolved', {'message_id': str(item.get('message_id', '') or ''), 'status': 'existing'})
            continue
        fallback_path = _fallback_find_image_for_item(week_id, _normalized_group_id(group_id), item)
        if fallback_path and Path(fallback_path).exists():
            item['image_path'] = fallback_path
            item['download_status'] = 'downloaded'
            item['download_error'] = ''
            item['checksum'] = compute_image_checksum(fallback_path)
            with contextlib.suppress(Exception):
                item['file_size'] = int(Path(fallback_path).stat().st_size)
            counters['validation_count'] += 1
            _, reran = _validate_and_cache_item(item, fallback_path, counters=counters, force_revalidate=force_revalidate)
            changed = True
            changed = changed or reran
            _log('weekly_report_upload_image_path_written', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'message_id': str(item.get('message_id', '') or ''), 'image_path': fallback_path})
            continue
        image_url = str(item.get('image_url', '') or '')
        image_file_id = str(item.get('image_file_id', '') or '')
        if image_url.startswith('http://') or image_url.startswith('https://'):
            suffix = Path(image_url.split('?', 1)[0]).suffix.lower() or '.jpg'
            ok, saved_path, err = _download_image(image_url, _safe_image_out_path(week_id, str(item.get('message_id', 'unknown')), idx, suffix, group_id))
            if ok:
                item['image_path'] = saved_path
                item['download_status'] = 'downloaded'
                item['download_error'] = ''
                counters['validation_count'] += 1
                _, reran = _validate_and_cache_item(item, saved_path, counters=counters, force_revalidate=force_revalidate)
                changed = True
                changed = changed or reran
                _log('weekly_image_path_resolved', {'message_id': str(item.get('message_id', '') or ''), 'status': 'downloaded'})
                continue
            item['download_status'] = 'failed'
            item['download_error'] = err
            item['image_validation'] = _empty_validation(err, 'download_failed')
            changed = True
        elif image_url:
            suffix = Path(image_url).suffix.lower() or '.jpg'
            ok, saved_path, err = _copy_local_image(image_url, _safe_image_out_path(week_id, str(item.get('message_id', 'unknown')), idx, suffix, group_id))
            if ok:
                item['image_path'] = saved_path
                item['download_status'] = 'downloaded'
                item['download_error'] = ''
                counters['validation_count'] += 1
                _, reran = _validate_and_cache_item(item, saved_path, counters=counters, force_revalidate=force_revalidate)
                changed = True
                changed = changed or reran
                _log('weekly_image_path_resolved', {'message_id': str(item.get('message_id', '') or ''), 'status': 'copied'})
                continue
            item['download_status'] = 'failed'
            item['download_error'] = err
            item['image_validation'] = _empty_validation(err, 'download_failed')
            changed = True
        elif image_file_id:
            item['download_status'] = 'pending_download'
            item['image_validation'] = _empty_validation('file_id_download_unsupported', 'pending_download')
            pending_count += 1
            _log('weekly_image_pending_file_id', {'message_id': str(item.get('message_id', '') or ''), 'image_file_id': image_file_id[:80]})
    if changed:
        metadata['items'] = items
        _save_json(meta_path, metadata)
    elapsed_ms = int((time.time() - started) * 1000)
    _log('weekly_resolve_finished', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'weekly_resolve_elapsed_ms': elapsed_ms, 'weekly_validation_count': counters['validation_count'], 'weekly_validation_cache_hit_count': counters['cache_hit_count'], 'weekly_validation_rerun_count': counters['rerun_count'], 'pending_download_count': pending_count})
    return {
        'items': items,
        'pending_download_count': pending_count,
        'resolve_elapsed_ms': elapsed_ms,
        'validation_count': counters['validation_count'],
        'validation_cache_hit_count': counters['cache_hit_count'],
        'validation_rerun_count': counters['rerun_count'],
    }


def _draw_subgroup_badge(img: Image.Image, subgroup: str) -> Image.Image:
    canvas = img.copy().convert('RGB')
    draw = ImageDraw.Draw(canvas)
    label = str(subgroup or 'UNKNOWN').strip() or 'UNKNOWN'
    try:
        font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 42)
    except Exception:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), label, font=font)
    text_w = int(bbox[2] - bbox[0])
    text_h = int(bbox[3] - bbox[1])
    pad_x, pad_y = 22, 14
    x0, y0 = 20, 20
    x1 = x0 + text_w + pad_x * 2
    y1 = y0 + text_h + pad_y * 2
    overlay = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.rounded_rectangle((x0, y0, x1, y1), radius=18, fill=(15, 15, 15, 180), outline=(255, 215, 64, 220), width=3)
    odraw.text((x0 + pad_x, y0 + pad_y - 2), label, font=font, fill=(255, 240, 180, 255))
    return Image.alpha_composite(canvas.convert('RGBA'), overlay).convert('RGB')


def _weekly_font(size: int, *, bold: bool = False):
    cjk = SERVICE_ROOT / 'assets/farm/fonts/NotoSansCJK-Regular.ttc'
    win_regular = Path('/mnt/c/Windows/Fonts/msyh.ttc')
    win_bold = Path('/mnt/c/Windows/Fonts/msyhbd.ttc')
    candidates = [
        str(win_bold if bold else win_regular),
        str(cjk),
        '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf' if bold else '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
    ]
    for path in candidates:
        try:
            if Path(path).exists():
                return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _weekly_asset(name: str) -> Image.Image | None:
    path = WEEKLY_REPORT_ASSET_ROOT / name
    if not path.exists():
        return None
    try:
        return Image.open(path).convert('RGBA')
    except Exception as exc:
        _log('weekly_report_visual_asset_load_failed', {'asset': name, 'error': str(exc)[:160]})
        return None


def _paste_weekly_frame_asset(canvas: Image.Image, asset: Image.Image, box: tuple[int, int, int, int]) -> bool:
    x0, y0, x1, y1 = [int(v) for v in box]
    target_w, target_h = max(1, x1 - x0), max(1, y1 - y0)
    src_w, src_h = asset.size
    if src_w < 12 or src_h < 12:
        return False
    resampling = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', Image.BICUBIC)
    src_cut = max(6, min(src_w // 4, src_h // 4, 54))
    dst_cut = max(4, min(src_cut, target_w // 3, target_h // 3))
    if target_w < dst_cut * 2 + 2 or target_h < dst_cut * 2 + 2:
        fitted = asset.copy()
        fitted.thumbnail((target_w, target_h), resampling)
        px = x0 + (target_w - fitted.width) // 2
        py = y0 + (target_h - fitted.height) // 2
        canvas.alpha_composite(fitted, (px, py))
        return True
    pieces = (
        ((0, 0, src_cut, src_cut), (x0, y0, x0 + dst_cut, y0 + dst_cut)),
        ((src_cut, 0, src_w - src_cut, src_cut), (x0 + dst_cut, y0, x1 - dst_cut, y0 + dst_cut)),
        ((src_w - src_cut, 0, src_w, src_cut), (x1 - dst_cut, y0, x1, y0 + dst_cut)),
        ((0, src_cut, src_cut, src_h - src_cut), (x0, y0 + dst_cut, x0 + dst_cut, y1 - dst_cut)),
        ((src_cut, src_cut, src_w - src_cut, src_h - src_cut), (x0 + dst_cut, y0 + dst_cut, x1 - dst_cut, y1 - dst_cut)),
        ((src_w - src_cut, src_cut, src_w, src_h - src_cut), (x1 - dst_cut, y0 + dst_cut, x1, y1 - dst_cut)),
        ((0, src_h - src_cut, src_cut, src_h), (x0, y1 - dst_cut, x0 + dst_cut, y1)),
        ((src_cut, src_h - src_cut, src_w - src_cut, src_h), (x0 + dst_cut, y1 - dst_cut, x1 - dst_cut, y1)),
        ((src_w - src_cut, src_h - src_cut, src_w, src_h), (x1 - dst_cut, y1 - dst_cut, x1, y1)),
    )
    for src_box, dst_box in pieces:
        dst_w, dst_h = max(1, dst_box[2] - dst_box[0]), max(1, dst_box[3] - dst_box[1])
        piece = asset.crop(src_box).resize((dst_w, dst_h), resampling)
        canvas.alpha_composite(piece, (dst_box[0], dst_box[1]))
    return True


def _paste_weekly_asset(canvas: Image.Image, name: str, box: tuple[int, int, int, int], *, preserve_aspect: bool = False, anchor: str = 'center') -> bool:
    asset = _weekly_asset(name)
    if asset is None:
        return False
    resampling = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', Image.BICUBIC)
    x0, y0, x1, y1 = box
    target_w, target_h = max(1, x1 - x0), max(1, y1 - y0)
    if preserve_aspect:
        asset.thumbnail((target_w, target_h), resampling)
        if anchor == 'left':
            px = x0
        elif anchor == 'right':
            px = x1 - asset.width
        else:
            px = x0 + (target_w - asset.width) // 2
        if anchor == 'top':
            py = y0
        elif anchor == 'bottom':
            py = y1 - asset.height
        else:
            py = y0 + (target_h - asset.height) // 2
        canvas.alpha_composite(asset, (px, py))
        return True
    if name in WEEKLY_CARD_FRAME_ASSETS:
        return _paste_weekly_frame_asset(canvas, asset, box)
    asset = asset.resize((target_w, target_h), resampling)
    canvas.alpha_composite(asset, (x0, y0))
    return True


class _WeeklyVisualAssetPicker:
    def __init__(self) -> None:
        self._used: dict[str, set[str]] = {}

    def pick(self, group: str, candidates: list[str] | tuple[str, ...], *, offset: int = 0) -> str:
        existing = [name for name in candidates if (WEEKLY_REPORT_ASSET_ROOT / name).exists()]
        if not existing:
            return ''
        used = self._used.setdefault(group, set())
        fresh = [name for name in existing if name not in used]
        pool = fresh or existing
        chosen = pool[offset % len(pool)]
        used.add(chosen)
        return chosen


def _paste_weekly_picked_asset(canvas: Image.Image, picker: _WeeklyVisualAssetPicker | None, group: str, candidates: list[str] | tuple[str, ...], box: tuple[int, int, int, int], *, offset: int = 0, preserve_aspect: bool = False, anchor: str = 'center') -> str:
    name = picker.pick(group, candidates, offset=offset) if picker else ''
    if name and _paste_weekly_asset(canvas, name, box, preserve_aspect=preserve_aspect, anchor=anchor):
        return name
    for fallback in candidates:
        if _paste_weekly_asset(canvas, fallback, box, preserve_aspect=preserve_aspect, anchor=anchor):
            return fallback
    return ''


def _draw_weekly_notebook_background(canvas: Image.Image, draw: ImageDraw.ImageDraw, *, margin: int, height: int) -> None:
    width = canvas.width
    for stripe_y in range(0, height, 36):
        draw.line((0, stripe_y, width, stripe_y), fill=(240, 232, 219), width=1)
    border = (104, 82, 73)
    for x in range(margin - 22, width - margin + 22, 12):
        draw.line((x, 28, min(x + 5, width - margin + 22), 28), fill=border, width=1)
        draw.line((x, height - 28, min(x + 5, width - margin + 22), height - 28), fill=border, width=1)
    for y in range(28, height - 28, 12):
        draw.line((margin - 22, y, margin - 22, min(y + 5, height - 28)), fill=border, width=1)
        draw.line((width - margin + 22, y, width - margin + 22, min(y + 5, height - 28)), fill=border, width=1)
    _paste_weekly_asset(canvas, 'washi_tape_pink.png', (70, 38, 210, 66), preserve_aspect=True)
    _paste_weekly_asset(canvas, 'washi_tape_blue.png', (width - 205, 50, width - 76, 77), preserve_aspect=True)
    decor_slots = (
        ('icon_topic_spark.png', (104, 100, 150, 146)),
        ('icon_quote_mark.png', (width - 168, 120, width - 116, 172)),
        ('icon_portrait_pin.png', (64, height - 180, 134, height - 120)),
        ('icon_fire_hot.png', (width - 134, height - 130, width - 76, height - 72)),
    )
    for asset_name, box in decor_slots:
        _paste_weekly_asset(canvas, asset_name, box, preserve_aspect=True)


def _draw_weekly_pin(canvas: Image.Image, x: int, y: int, tone: str = 'blue') -> None:
    asset_by_tone = {
        'blue': 'icon_topic_spark.png',
        'pink': 'icon_portrait_pin.png',
        'yellow': 'icon_quote_mark.png',
        'green': 'icon_progress_flag.png',
    }
    _paste_weekly_asset(canvas, asset_by_tone.get(str(tone or 'blue'), 'icon_topic_spark.png'), (x, y, x + 38, y + 48), preserve_aspect=True)


def _weekly_text_size(draw: ImageDraw.ImageDraw, text: str, font) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), str(text or ''), font=font)
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])


def _weekly_text_metrics(draw: ImageDraw.ImageDraw, font) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), '国Ay', font=font)
    return int(bbox[3] - bbox[1]), int(bbox[1])


def _weekly_draw_text(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: Any, font, fill: tuple[int, int, int]) -> None:
    x, y = xy
    _, top = _weekly_text_metrics(draw, font)
    draw.text((x, y - top), str(text or ''), font=font, fill=fill)


def _weekly_wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int, *, max_lines: int = 3) -> list[str]:
    raw_lines = str(text or '').replace('\r', '').splitlines() or ['']
    out: list[str] = []
    truncated = False
    for raw in raw_lines:
        line = ''
        for index, ch in enumerate(raw):
            trial = line + ch
            if line and _weekly_text_size(draw, trial, font)[0] > max_width:
                out.append(line)
                line = ch
                if len(out) >= max_lines:
                    truncated = index < len(raw) - 1
                    break
            else:
                line = trial
        if len(out) >= max_lines:
            if raw != raw_lines[-1]:
                truncated = True
            break
        if line:
            out.append(line)
        if len(out) >= max_lines:
            if raw != raw_lines[-1]:
                truncated = True
            break
    if len(out) > max_lines:
        out = out[:max_lines]
        truncated = True
    if out and truncated:
        while out[-1] and _weekly_text_size(draw, out[-1] + '...', font)[0] > max_width:
            out[-1] = out[-1][:-1]
        if out[-1] and not out[-1].endswith('...'):
            out[-1] += '...'
    return out


def _weekly_draw_wrapped(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, font, fill: tuple[int, int, int], max_width: int, *, line_gap: int = 8, max_lines: int = 3) -> int:
    x, y = xy
    lines = _weekly_wrap_text(draw, text, font, max_width, max_lines=max_lines)
    text_h, _ = _weekly_text_metrics(draw, font)
    line_h = text_h + line_gap
    for line in lines:
        _weekly_draw_text(draw, (x, y), line, font, fill)
        y += line_h
    return y


def _weekly_draw_wrapped_in_box(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    font,
    fill: tuple[int, int, int],
    *,
    line_gap: int = 8,
    max_lines: int = 3,
    align: str = 'left',
    valign: str = 'center',
) -> int:
    x0, y0, x1, y1 = [int(v) for v in box]
    max_width = max(1, x1 - x0)
    lines = _weekly_wrap_text(draw, text, font, max_width, max_lines=max_lines)
    if not lines:
        return y0
    text_h, _ = _weekly_text_metrics(draw, font)
    line_h = text_h + line_gap
    block_h = len(lines) * line_h - line_gap
    if valign == 'top':
        y = y0
    else:
        y = y0 + max(0, (y1 - y0 - block_h) // 2)
    for line in lines:
        line_w, _ = _weekly_text_size(draw, line, font)
        if align == 'center':
            x = x0 + max(0, (max_width - line_w) // 2)
        elif align == 'right':
            x = x1 - line_w
        else:
            x = x0
        _weekly_draw_text(draw, (x, y), line, font, fill)
        y += line_h
    return y


def _weekly_wrapped_height(draw: ImageDraw.ImageDraw, text: str, font, max_width: int, *, line_gap: int = 8, max_lines: int = 3) -> int:
    lines = _weekly_wrap_text(draw, text, font, max_width, max_lines=max_lines)
    if not lines:
        return 0
    text_h, _ = _weekly_text_metrics(draw, font)
    return len(lines) * (text_h + line_gap)


def _draw_weekly_paper_card(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], *, fill: tuple[int, int, int] = (255, 253, 248), outline: tuple[int, int, int] = (94, 64, 55), radius: int = 14, shadow: bool = True) -> None:
    x0, y0, x1, y1 = box
    if shadow:
        draw.rounded_rectangle((x0 + 6, y0 + 7, x1 + 6, y1 + 7), radius=radius, fill=(224, 216, 201))
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=2)


def _weekly_avatar_cache_path(user_id: Any) -> Path:
    safe = re.sub(r'[^0-9A-Za-z_-]+', '_', str(user_id or '').strip() or 'unknown')
    return WEEKLY_AVATAR_CACHE_DIR / f'{safe}.jpg'


def _download_weekly_avatar(user_id: Any) -> Path | None:
    uid = str(user_id or '').strip()
    if not uid or not uid.isdigit():
        return None
    WEEKLY_AVATAR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _weekly_avatar_cache_path(uid)
    try:
        if path.exists() and path.stat().st_size > 200:
            return path
    except Exception:
        pass
    for legacy in (
        SERVICE_ROOT / f'state/deer_checkin_avatars/{uid}.jpg',
        SERVICE_ROOT / f'state/farm_avatar_cache/{uid}.jpg',
    ):
        try:
            if legacy.exists() and legacy.stat().st_size > 200:
                shutil.copy2(legacy, path)
                return path
        except Exception:
            continue
    urls = [
        f'https://q1.qlogo.cn/g?b=qq&nk={uid}&s=640',
        f'https://q.qlogo.cn/headimg_dl?dst_uin={uid}&spec=640&img_type=jpg',
    ]
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'QQAgent-WeeklyReport/1.0'})
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read(512 * 1024)
            if len(raw) < 200:
                continue
            tmp = path.with_suffix('.tmp')
            tmp.write_bytes(raw)
            with Image.open(tmp) as im:
                im.verify()
            os.replace(tmp, path)
            return path
        except Exception as exc:
            _log('weekly_report_avatar_fetch_failed', {'user_id': safe_user_id(uid), 'error': str(exc)[:160]})
            try:
                tmp = path.with_suffix('.tmp')
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
    return path if path.exists() else None


def _draw_weekly_avatar(canvas: Image.Image, draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], *, user_id: Any = '', name: Any = '', outline: tuple[int, int, int] = (91, 64, 55), fill: tuple[int, int, int] = (246, 239, 221)) -> bool:
    x0, y0, x1, y1 = box
    size = max(1, min(x1 - x0, y1 - y0))
    draw.ellipse((x0 - 3, y0 - 3, x0 + size + 3, y0 + size + 3), fill=(255, 250, 242), outline=outline, width=2)
    avatar_path = _download_weekly_avatar(user_id)
    if avatar_path:
        try:
            av = Image.open(avatar_path).convert('RGBA').resize((size, size), getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', Image.BICUBIC))
            mask = Image.new('L', (size, size), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
            canvas.paste(av, (x0, y0), mask)
            return True
        except Exception as exc:
            _log('weekly_report_avatar_draw_failed', {'user_id': safe_user_id(str(user_id or '')), 'error': str(exc)[:160]})
    draw.ellipse((x0, y0, x0 + size, y0 + size), fill=fill, outline=outline, width=1)
    label = (_weekly_clean_text(name or user_id or '?', max_chars=1) or '?').upper()
    font = _weekly_font(max(18, size // 2), bold=True)
    tw, th = _weekly_text_size(draw, label, font)
    _weekly_draw_text(draw, (int(x0 + (size - tw) / 2), int(y0 + (size - th) / 2 - 1)), label, font, (62, 103, 106))
    return False


def _draw_weekly_section_title(canvas: Image.Image, draw: ImageDraw.ImageDraw, y: int, label: str, tone: str = 'blue', *, asset_key: str = '') -> int:
    tone_colors = {
        'blue': (42, 122, 124),
        'green': (84, 151, 96),
        'orange': (221, 95, 61),
        'pink': (184, 95, 119),
        'yellow': (154, 119, 48),
    }
    accent = tone_colors.get(str(tone or 'blue'), tone_colors['blue'])
    font = _weekly_font(30, bold=True)
    x0 = 66
    y0 = y
    text = _weekly_clean_text(label, max_chars=24)
    asset_name = WEEKLY_HEADER_ASSET_BY_KEY.get(asset_key, '')
    header_box = (x0 - 10, y, x0 + 462, y + 86)
    if asset_name:
        _paste_weekly_asset(canvas, asset_name, header_box, preserve_aspect=True, anchor='left')
    else:
        _paste_weekly_asset(canvas, 'section_header_topics.png', header_box, preserve_aspect=True, anchor='left')
    _weekly_draw_wrapped_in_box(
        draw,
        (x0 + 92, y0 + 15, x0 + 404, y0 + 66),
        text,
        font,
        accent,
        max_lines=1,
        align='center',
        valign='center',
    )
    _, text_h = _weekly_text_size(draw, text, font)
    return y0 + max(86, text_h + 46)


def _weekly_section_title_height(draw: ImageDraw.ImageDraw) -> int:
    font = _weekly_font(30, bold=True)
    _, text_h = _weekly_text_size(draw, '周报栏目', font)
    return max(86, text_h + 46)


def _weekly_section_panel_padding() -> int:
    return 30


def _weekly_section_panel_height(body_height: int) -> int:
    pad = _weekly_section_panel_padding()
    return max(1, int(body_height)) + pad * 2


def _weekly_tone_color(tone: str = 'blue') -> tuple[int, int, int]:
    tone_colors = {
        'blue': (42, 122, 124),
        'green': (84, 151, 96),
        'orange': (221, 95, 61),
        'pink': (184, 95, 119),
        'yellow': (154, 119, 48),
    }
    return tone_colors.get(str(tone or 'blue'), tone_colors['blue'])


def _draw_weekly_independent_panel(canvas: Image.Image, draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], *, tone: str = 'blue', line_step: int = 46, picker: _WeeklyVisualAssetPicker | None = None, asset_group: str = 'panel', asset_key: str = '') -> None:
    x0, y0, x1, y1 = [int(v) for v in box]
    if x1 <= x0 or y1 <= y0:
        return
    keyed = WEEKLY_SECTION_PANEL_ASSETS.get(str(asset_key or ''))
    candidates = (keyed,) if keyed else (WEEKLY_TOPIC_CARD_ASSETS if y1 - y0 < 260 else WEEKLY_PANEL_ASSETS)
    used = _paste_weekly_picked_asset(canvas, picker, asset_group, candidates, (x0, y0, x1, y1))
    if used:
        _paste_weekly_picked_asset(canvas, picker, f'{asset_group}:decor', WEEKLY_EXTRA_WASHI_ASSETS, (x0 + 42, y0 - 5, x0 + 214, y0 + 28), offset=y0, preserve_aspect=True, anchor='left')
        return
    _draw_weekly_paper_card(draw, box)


def _draw_weekly_inner_card(canvas: Image.Image, draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], *, tone: str = 'blue', picker: _WeeklyVisualAssetPicker | None = None, asset_group: str = 'inner_card') -> None:
    x0, y0, x1, y1 = [int(v) for v in box]
    candidates = (
        'topic_card_blank.png',
        WEEKLY_STAT_ASSETS.get(tone, 'stat_tile_blank.png'),
    )
    if _paste_weekly_picked_asset(canvas, picker, asset_group, candidates, (x0, y0, x1, y1)):
        return
    _draw_weekly_paper_card(draw, box)


def _weekly_progress_numbers(item: dict[str, Any]) -> tuple[int, int]:
    done = item.get('completed_rewards')
    total = item.get('total_rewards') or 10
    progress = str(item.get('progress') or '').strip()
    try:
        done_i = int(done if done is not None else progress.split('/', 1)[0])
        total_i = int(total)
    except Exception:
        done_i, total_i = 0, 10
    return max(0, done_i), max(1, total_i)


def _weekly_list_of_dicts(value: Any, *, limit: int | None = None) -> list[dict[str, Any]]:
    rows = [x for x in list(value or []) if isinstance(x, dict)] if isinstance(value, list) else []
    return rows[:limit] if limit is not None else rows


def _weekly_clean_text(value: Any, *, max_chars: int = 240) -> str:
    text = re.sub(r'\s+', ' ', str(value or '').strip())
    if max_chars > 0 and len(text) > max_chars:
        return text[: max(0, max_chars - 1)].rstrip() + '…'
    return text


def _weekly_member_portrait_summary(value: Any, tags: list[str] | None = None) -> str:
    text = _weekly_clean_text(value, max_chars=WEEKLY_MEMBER_PORTRAIT_SUMMARY_MAX_CHARS)
    for marker in ('；代表内容：', ';代表内容:', '代表内容：', '代表内容:', '；原话：', '原话：', '他说过', '曾说：', '曾说:'):
        if marker in text:
            text = text.split(marker, 1)[0].rstrip(' ；;，,。')
            break
    label_text = '、'.join(str(tag or '').strip() for tag in (tags or []) if str(tag or '').strip())
    if not text or (label_text and text.strip('。') in {label_text, f'主要参与{label_text}', f'主要参与 {label_text}'}):
        return ''
    if re.fullmatch(r'(?:本周|上周)?发言\s*\d+\s*条[，,、\s]*(?:主要)?(?:参与)?[\w\u4e00-\u9fff、/，,\s]+', text):
        return ''
    if re.fullmatch(r'(?:主要)?参与\s*[\w\u4e00-\u9fff、/，,\s]+', text) and not re.search(r'(是|会|喜欢|习惯|经常|负责|带动|补充|承担|形成|体现|显得)', text):
        return ''
    return _weekly_clean_text(text, max_chars=WEEKLY_MEMBER_PORTRAIT_SUMMARY_MAX_CHARS)


def _weekly_quote_alyx_comment(item: dict[str, Any]) -> str:
    text = _weekly_clean_text(
        item.get('comment') or item.get('alyx_comment') or item.get('evaluation') or item.get('context') or '',
        max_chars=WEEKLY_HIGH_ENERGY_QUOTE_COMMENT_MAX_CHARS,
    )
    for _ in range(2):
        stripped = re.sub(
            r'^[^\w\u4e00-\u9fff]*(?:Alyx|Ａｌｙｘ)\s*(?:猫娘)?\s*(?:锐评|点评|吐槽)?\s*[:：]\s*',
            '',
            text,
            flags=re.IGNORECASE,
        ).strip()
        if stripped == text:
            break
        text = stripped
    return _weekly_clean_text(text, max_chars=WEEKLY_HIGH_ENERGY_QUOTE_COMMENT_MAX_CHARS)


def _weekly_quote_text(item: dict[str, Any]) -> str:
    return _weekly_clean_text(
        item.get('text') or item.get('quote') or item.get('content') or '',
        max_chars=WEEKLY_HIGH_ENERGY_QUOTE_TEXT_MAX_CHARS,
    )


def _weekly_quote_alyx_emotion_asset(item: dict[str, Any], index: int) -> str:
    if not WEEKLY_QUOTE_ALYX_EMOTION_ASSETS:
        raise FileNotFoundError('weekly Alyx quote emotion asset pool is empty')
    comment = _weekly_quote_alyx_comment(item)
    text = f"{comment} {item.get('text') or ''}"
    if re.search(r'[？！!?]|离谱|炸裂|什么|震惊|蚌|啊？|哈？', text):
        return 'alyx_quote_emotion_shocked.png'
    if re.search(r'笑|乐|哈哈|绷|赢|神|可以|漂亮', text):
        return 'alyx_quote_emotion_laugh.png'
    if re.search(r'不服|嘴硬|急|气|哼|扣分|爬', text):
        return 'alyx_quote_emotion_pout.png'
    return WEEKLY_QUOTE_ALYX_EMOTION_ASSETS[index % len(WEEKLY_QUOTE_ALYX_EMOTION_ASSETS)]


def _weekly_clean_tag_text(value: Any, *, max_chars: int = 24) -> str:
    text = _weekly_clean_text(value, max_chars=max_chars)
    return text.replace('-', '').replace('－', '').replace('—', '').replace('–', '')


def _weekly_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _weekly_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _weekly_stat_value_by_label(stats: Any, labels: set[str]) -> str:
    if not isinstance(stats, list):
        return ''
    for item in stats:
        if not isinstance(item, dict):
            continue
        label = str(item.get('label') or '').strip()
        if label in labels:
            value = str(item.get('value') or '').strip()
            if value:
                return _weekly_clean_text(value, max_chars=12)
    return ''


def _weekly_group_memory_counters(memory_window: dict[str, Any]) -> dict[str, int]:
    counters = {'message_count': 0, 'active_member_count': 0}
    files = [Path(str(p)) for p in list(memory_window.get('files') or []) if str(p).strip()]
    if not files:
        return counters
    active_user_ids: set[str] = set()
    for path in files:
        try:
            text = path.read_text(encoding='utf-8', errors='ignore')
        except Exception as exc:
            _log('weekly_report_group_memory_counter_read_failed', {'path': str(path), 'error': str(exc)[:160]})
            continue
        counters['message_count'] += len(re.findall(r'(?m)^###\s+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}\s*$', text))
        for match in re.finditer(r'(?m)^\[user_id:\s*([^\]\s]+)\s*\]\s*$', text):
            user_id = match.group(1).strip()
            if user_id and user_id != BOT_USER_ID:
                active_user_ids.add(user_id)
    counters['active_member_count'] = len(active_user_ids)
    return counters


def _weekly_date_window_days(memory_window: dict[str, Any]) -> list[str]:
    try:
        start = datetime.fromisoformat(str(memory_window.get('start_date'))).date()
        end = datetime.fromisoformat(str(memory_window.get('end_date'))).date()
    except Exception:
        return []
    days: list[str] = []
    day = start
    while day <= end and len(days) < 14:
        days.append(day.isoformat())
        day += timedelta(days=1)
    return days


def _weekly_group_memory_daily_activity(memory_window: dict[str, Any]) -> list[dict[str, int | str]]:
    days = _weekly_date_window_days(memory_window)
    rows: dict[str, dict[str, Any]] = {
        day: {'date': day, 'message_count': 0, 'active_member_count': 0, '_active_user_ids': set()}
        for day in days
    }
    files = [Path(str(p)) for p in list(memory_window.get('files') or []) if str(p).strip()]
    for path in files:
        match = re.search(r'_(\d{4}-\d{2}-\d{2})\.md$', path.name)
        day_key = match.group(1) if match else ''
        row = rows.get(day_key)
        if row is None:
            continue
        try:
            text = path.read_text(encoding='utf-8', errors='ignore')
        except Exception as exc:
            _log('weekly_report_group_memory_daily_read_failed', {'path': str(path), 'error': str(exc)[:160]})
            continue
        row['message_count'] = int(row['message_count']) + len(re.findall(r'(?m)^###\s+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}\s*$', text))
        active_user_ids = row['_active_user_ids']
        if isinstance(active_user_ids, set):
            for user_id in re.findall(r'(?m)^\[user_id:\s*([^\]\s]+)\s*\]\s*$', text):
                uid = user_id.strip()
                if uid and uid != BOT_USER_ID:
                    active_user_ids.add(uid)
    return [
        {
            'date': day,
            'message_count': int(rows[day]['message_count']),
            'active_member_count': len(rows[day]['_active_user_ids']) if isinstance(rows[day].get('_active_user_ids'), set) else 0,
        }
        for day in days
    ]


def _weekly_top_counter_stats(content: dict[str, Any], structured: dict[str, Any]) -> list[dict[str, str]]:
    existing_stats = content.get('stats') if isinstance(content.get('stats'), list) else []
    topic_tags = {
        str(tag).strip()
        for topic in _weekly_list_of_dicts(content.get('topics'))
        for tag in list(topic.get('tags') or [])
        if str(tag).strip()
    }
    keywords = content.get('keywords') if isinstance(content.get('keywords'), list) else []
    memory_counts = structured.get('group_memory_counters') if isinstance(structured.get('group_memory_counters'), dict) else {}

    message_value = (
        _weekly_stat_value_by_label(existing_stats, {'消息数', '总消息数', '本周消息数'})
        or _weekly_clean_text(content.get('message_count') or content.get('total_messages') or memory_counts.get('message_count') or '0', max_chars=12)
    )
    active_value = (
        _weekly_stat_value_by_label(existing_stats, {'活跃成员', '活跃人数', '本周活跃成员'})
        or _weekly_clean_text(content.get('active_member_count') or content.get('active_members') or memory_counts.get('active_member_count') or '0', max_chars=12)
    )
    keyword_value = (
        _weekly_stat_value_by_label(existing_stats, {'关键词', '本周关键词'})
        or _weekly_clean_text(content.get('keyword_count') or len(keywords) or len(topic_tags) or len(_weekly_list_of_dicts(content.get('topics'))), max_chars=12)
    )
    scene_value = (
        _weekly_stat_value_by_label(existing_stats, {'名场面', '高能名场面'})
        or _weekly_clean_text(content.get('famous_scene_count') or content.get('highlight_count') or len(_weekly_list_of_dicts(content.get('high_energy_quotes'))), max_chars=12)
    )
    return [
        {'label': '消息数', 'value': message_value, 'tone': 'blue', 'icon': 'progress'},
        {'label': '活跃成员', 'value': active_value, 'tone': 'green', 'icon': 'portrait'},
        {'label': '关键词', 'value': keyword_value, 'tone': 'orange', 'icon': 'topic'},
        {'label': '名场面', 'value': scene_value, 'tone': 'yellow', 'icon': 'quote'},
    ]


def _weekly_default_dynamic_stats(content: dict[str, Any], structured: dict[str, Any]) -> list[dict[str, str]]:
    return _weekly_top_counter_stats(content, structured)


def _normalize_weekly_dynamic_content(content: dict[str, Any], structured: dict[str, Any], week_id: str) -> dict[str, Any]:
    source_subgroups = structured.get('subgroups') if isinstance(structured, dict) else []
    normalized = dict(content or {})
    normalized['schema_version'] = 'weekly_report_content_v1'
    normalized['week_id'] = _weekly_clean_text(normalized.get('week_id') or week_id, max_chars=16) or week_id
    normalized['title'] = _weekly_clean_text(normalized.get('title') or _weekly_report_broadcast_title(week_id).replace('放送中~', ''), max_chars=48)
    normalized['summary'] = _weekly_clean_text(normalized.get('summary') or normalized.get('overview') or normalized.get('report_text') or '', max_chars=180)
    normalized['topics'] = [
        {
            **item,
            'title': _weekly_clean_text(item.get('title') or '热点', max_chars=32),
            'summary': _weekly_clean_text(item.get('summary') or '', max_chars=180),
            'tags': [_weekly_clean_tag_text(tag, max_chars=12) for tag in list(item.get('tags') or [])[:4] if str(tag).strip()],
            'evidence_dates': [_weekly_clean_text(date, max_chars=12) for date in list(item.get('evidence_dates') or [])[:5] if str(date).strip()],
        }
        for item in _weekly_list_of_dicts(normalized.get('topics'), limit=8)
    ]
    raw_portraits = _weekly_list_of_dicts(normalized.get('member_portraits'), limit=10)
    normalized['member_portraits'] = [
        {
            'user_id': _weekly_clean_text(item.get('user_id') or '', max_chars=24),
            'name': _weekly_clean_text(item.get('name') or '群友', max_chars=24),
            'tags': [_weekly_clean_tag_text(tag, max_chars=8) for tag in list(item.get('tags') or [])[:2] if str(tag).strip()],
            'summary': _weekly_member_portrait_summary(item.get('summary') or '', [_weekly_clean_tag_text(tag, max_chars=8) for tag in list(item.get('tags') or [])[:2] if str(tag).strip()]),
        }
        for item in raw_portraits
    ]
    normalized['high_energy_quotes'] = [
        {
            'user_id': _weekly_clean_text(item.get('user_id') or '', max_chars=24),
            'speaker': _weekly_clean_text(item.get('speaker') or '群友', max_chars=24),
            'text': _weekly_quote_text(item),
            'comment': _weekly_quote_alyx_comment(item),
            'date': _weekly_clean_text(item.get('date') or '', max_chars=12),
            'tone': _weekly_clean_text(item.get('tone') or '', max_chars=8),
        }
        for item in _weekly_list_of_dicts(normalized.get('high_energy_quotes'), limit=6)
        if _weekly_quote_text(item)
    ]
    normalized['subgroups'] = _weekly_list_of_dicts(normalized.get('subgroups')) or _weekly_list_of_dicts(source_subgroups)
    normalized['stats'] = _weekly_default_dynamic_stats(normalized, structured)
    quality_review = normalized.get('chat_quality_review') if isinstance(normalized.get('chat_quality_review'), dict) else {}
    quality_summary = _weekly_clean_text(
        quality_review.get('summary') or normalized.get('report_text') or normalized.get('summary') or '',
        max_chars=WEEKLY_CHAT_QUALITY_SUMMARY_MAX_CHARS,
    )
    normalized['chat_quality_review'] = {
        'title': _weekly_clean_text(quality_review.get('title') or '聊天质量锐评', max_chars=24),
        'subtitle': _weekly_clean_text(quality_review.get('subtitle') or '', max_chars=48),
        'summary': quality_summary,
        'dimensions': _weekly_normalize_chat_quality_dimensions(quality_review),
    }
    illustration = normalized.get('alyx_illustration') if isinstance(normalized.get('alyx_illustration'), dict) else {}
    normalized['alyx_illustration'] = {
        'required': bool(illustration.get('required', True)),
        'fresh_each_report': bool(illustration.get('fresh_each_report', True)),
        'prompt': _weekly_clean_text(illustration.get('prompt') or f'{normalized["title"]} Alyx 军团周报插图，银白短发绿眼猫耳，红项圈金铃铛，手账风，温暖活泼', max_chars=360),
        'placement': _weekly_clean_text(illustration.get('placement') or 'hero', max_chars=16),
    }
    try:
        normalized['confidence'] = float(normalized.get('confidence') or 0.0)
    except Exception:
        normalized['confidence'] = 0.0
    normalized['reason'] = _weekly_clean_text(normalized.get('reason') or 'schema normalized by QQAgent renderer', max_chars=240)
    return normalized


def _weekly_percent_text(value: Any, fallback: float) -> str:
    try:
        if isinstance(value, str):
            raw = value.strip().replace('%', '')
        else:
            raw = value
        pct = float(raw)
        if pct <= 1:
            pct *= 100
    except Exception:
        pct = fallback
    pct = max(1.0, min(100.0, pct))
    return f'{pct:.1f}%'


def _weekly_normalize_chat_quality_dimensions(quality_review: dict[str, Any]) -> list[dict[str, str]]:
    raw_items = quality_review.get('dimensions') or quality_review.get('categories') or quality_review.get('quality_categories') or []
    items: list[dict[str, Any]] = [item for item in list(raw_items or []) if isinstance(item, dict)]

    normalized: list[dict[str, str]] = []
    fallback_share = 100.0 / max(1, len(items))
    for idx, item in enumerate(items[:6]):
        title = _weekly_clean_text(item.get('title') or item.get('label') or item.get('name') or '话题点评', max_chars=18)
        comment = _weekly_clean_text(
            item.get('comment') or item.get('summary') or item.get('text') or '',
            max_chars=WEEKLY_CHAT_QUALITY_DIMENSION_COMMENT_MAX_CHARS,
        )
        if not title or not comment:
            continue
        normalized.append({
            'name': title,
            'percentage': _weekly_percent_text(item.get('percentage') or item.get('percent') or item.get('share') or item.get('weight'), fallback_share),
            'comment': comment,
        })
    return normalized


def _validate_weekly_dynamic_content(content: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    required = (
        'schema_version', 'week_id', 'title', 'summary', 'stats', 'subgroups',
        'topics', 'member_portraits', 'high_energy_quotes', 'chat_quality_review',
        'alyx_illustration', 'confidence', 'reason',
    )
    for key in required:
        if key not in content:
            errors.append(f'missing:{key}')
    if content.get('schema_version') != 'weekly_report_content_v1':
        errors.append('schema_version')
    for key in ('stats', 'subgroups', 'topics', 'member_portraits', 'high_energy_quotes'):
        if not isinstance(content.get(key), list):
            errors.append(f'not_list:{key}')
    for key in ('chat_quality_review', 'alyx_illustration'):
        if not isinstance(content.get(key), dict):
            errors.append(f'not_object:{key}')
    return errors


def _weekly_dynamic_content_from_reply(reply: str, structured: dict[str, Any], week_id: str) -> dict[str, Any]:
    parsed = _parse_qqma_weekly_json(reply)
    nested = parsed.get('reply') if isinstance(parsed, dict) else ''
    if isinstance(nested, str):
        nested_parsed = _parse_qqma_weekly_json(nested)
        if nested_parsed:
            parsed = nested_parsed
    if not isinstance(parsed, dict):
        parsed = {}
    content = _normalize_weekly_dynamic_content(dict(parsed), structured, week_id)
    errors = _validate_weekly_dynamic_content(content)
    _log('weekly_report_dynamic_content_schema_checked', {
        'week_id': week_id,
        'schema_version': str(content.get('schema_version') or ''),
        'error_count': len(errors),
        'errors': errors[:12],
    })
    return content


def _paste_weekly_alyx_illustration(canvas: Image.Image, image_path: str, box: tuple[int, int, int, int]) -> bool:
    p = Path(str(image_path or ''))
    if not p.exists():
        return False
    try:
        img = Image.open(p).convert('RGBA')
    except Exception as exc:
        _log('weekly_report_alyx_illustration_load_failed', {'path': str(p), 'error': str(exc)[:160]})
        return False
    x0, y0, x1, y1 = box
    target_w, target_h = max(1, x1 - x0), max(1, y1 - y0)
    img.thumbnail((target_w, target_h), getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', Image.BICUBIC))
    px = x0 + (target_w - img.width) // 2
    py = y0 + target_h - img.height
    alpha = img.getchannel('A')
    matte = Image.new('RGBA', img.size, (255, 253, 248, 0))
    matte_alpha = alpha.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(2))
    matte.putalpha(matte_alpha.point(lambda a: int(a * 0.92)))
    shadow = Image.new('RGBA', img.size, (0, 0, 0, 0))
    shadow_alpha = alpha.filter(ImageFilter.GaussianBlur(7))
    shadow.putalpha(shadow_alpha.point(lambda a: int(a * 0.22)))
    canvas.alpha_composite(shadow, (px + 8, py + 10))
    canvas.alpha_composite(matte, (px, py))
    canvas.alpha_composite(img, (px, py))
    return True


def _weekly_quote_bubble_height(canvas_width: int, margin: int) -> int:
    return 185


def _weekly_quote_bubble_layout(
    tone: str,
    y: int,
    canvas_width: int,
    margin: int,
    *,
    draw: ImageDraw.ImageDraw | None = None,
    speaker: str = '',
    date: str = '',
    text: str = '',
    comment: str = '',
    header_font=None,
    body_font=None,
    comment_font=None,
) -> dict[str, Any]:
    side = 'right' if str(tone or '').lower() == 'right' else 'left'
    max_bubble_w = min(canvas_width - margin * 2 - 120, max(620, int(canvas_width * 0.70)))
    bubble_w = max_bubble_w
    bubble_h = _weekly_quote_bubble_height(canvas_width, margin)
    content_h = 98
    if draw is not None and header_font is not None and body_font is not None:
        comment_font = comment_font or header_font
        max_text_w = max(1, max_bubble_w - 118)
        head = f"{str(speaker or '群友')} · {str(date or '')}".strip(' ·')
        body_lines = _weekly_wrap_text(draw, str(text or ''), body_font, max_text_w, max_lines=3)
        comment_text_w = max(1, max_text_w - WEEKLY_QUOTE_ALYX_EMOTION_SIZE - WEEKLY_QUOTE_ALYX_EMOTION_GAP) if str(comment or '').strip() else max_text_w
        comment_lines = _weekly_wrap_text(draw, str(comment or ''), comment_font, comment_text_w, max_lines=2)
        header_w, header_h = _weekly_text_size(draw, head, header_font)
        body_w = max((_weekly_text_size(draw, line, body_font)[0] for line in body_lines), default=0)
        comment_w = max((_weekly_text_size(draw, line, comment_font)[0] for line in comment_lines), default=0)
        body_h = _weekly_wrapped_height(draw, str(text or ''), body_font, max_text_w, max_lines=3)
        comment_h = _weekly_wrapped_height(draw, str(comment or ''), comment_font, comment_text_w, max_lines=2)
        comment_block_w = comment_w + WEEKLY_QUOTE_ALYX_EMOTION_SIZE + WEEKLY_QUOTE_ALYX_EMOTION_GAP if comment_lines else 0
        comment_block_h = max(6 + WEEKLY_QUOTE_ALYX_EMOTION_SIZE, 10 + comment_h) if comment_lines else 0
        content_h = 34 + body_h + comment_block_h
        bubble_h = max(185 if comment_lines else 156, content_h + 68)
    tail_source_x = WEEKLY_QUOTE_BUBBLE_TAIL_SOURCE_OFFSET
    tail_offset_x = int(round(bubble_w * tail_source_x / 782))
    avatar_size = WEEKLY_QUOTE_AVATAR_SIZE
    avatar_center_x = (
        canvas_width - margin - WEEKLY_QUOTE_AVATAR_CENTER_INSET
        if side == 'right'
        else margin + WEEKLY_QUOTE_AVATAR_CENTER_INSET
    )
    avatar_center_x = max(
        margin + avatar_size // 2 + 2,
        min(canvas_width - margin - avatar_size // 2 - 2, avatar_center_x),
    )
    bubble_x0 = (
        avatar_center_x - (bubble_w - tail_offset_x)
        if side == 'right'
        else avatar_center_x - tail_offset_x
    )
    bubble_x0 = max(margin + 6, min(canvas_width - margin - bubble_w - 6, bubble_x0))
    bubble_box = (bubble_x0, y, bubble_x0 + bubble_w, y + bubble_h)
    tail_x = bubble_box[2] - tail_offset_x if side == 'right' else bubble_box[0] + tail_offset_x
    tail_y = bubble_box[3]
    avatar_x = max(margin + 2, min(canvas_width - margin - avatar_size - 2, tail_x - avatar_size // 2))
    avatar_y = tail_y - avatar_size // 2
    avatar_box = (
        avatar_x,
        avatar_y,
        avatar_x + avatar_size,
        avatar_y + avatar_size,
    )
    left_pad = 70 if side == 'left' else 48
    right_pad = 70 if side == 'right' else 48
    text_safe_top = bubble_box[1] + 28
    text_safe_bottom = bubble_box[3] - 30
    text_top = text_safe_top + max(0, (text_safe_bottom - text_safe_top - content_h) // 2)
    text_box = (
        bubble_box[0] + left_pad,
        text_top,
        bubble_box[2] - right_pad,
        text_safe_bottom,
    )
    return {
        'side': side,
        'asset': 'quote_bubble_right.png' if side == 'right' else 'quote_bubble_left.png',
        'bubble_box': bubble_box,
        'avatar_box': avatar_box,
        'text_box': text_box,
        'tail_anchor': (tail_x, tail_y),
        'avatar_center': (avatar_x + avatar_size // 2, avatar_y + avatar_size // 2),
    }


def _draw_weekly_quote_bubble(canvas: Image.Image, draw: ImageDraw.ImageDraw, layout: dict[str, Any]) -> None:
    box = tuple(int(v) for v in layout['bubble_box'])
    asset_name = str(layout.get('asset') or '')
    if asset_name and _paste_weekly_asset(canvas, asset_name, box):
        return
    raise FileNotFoundError(f'weekly quote bubble image2 asset missing: {asset_name}')


def _weekly_quote_row_height(layout: dict[str, Any]) -> int:
    bubble_y0 = int(layout['bubble_box'][1])
    bubble_h = int(layout['bubble_box'][3]) - bubble_y0
    avatar_extent = int(layout['avatar_box'][3]) - bubble_y0
    return max(bubble_h, avatar_extent) + WEEKLY_QUOTE_ROW_GAP


def _weekly_quote_base_row_height(
    draw: ImageDraw.ImageDraw,
    *,
    width: int,
    margin: int,
    body_font,
    small_font,
) -> int:
    layout = _weekly_quote_bubble_layout(
        'left',
        0,
        width,
        margin,
        draw=draw,
        speaker='群友',
        date='2026-07-28',
        text='本周高能发言展示位，按六条内容预留完整底板比例。',
        comment='这条发言很适合放进周报。',
        header_font=small_font,
        body_font=body_font,
        comment_font=small_font,
    )
    return _weekly_quote_row_height(layout)


def _weekly_quotes_body_height(
    draw: ImageDraw.ImageDraw,
    *,
    width: int,
    margin: int,
    quotes: list[dict[str, Any]],
    body_font,
    small_font,
) -> int:
    rows: list[int] = []
    for idx, item in enumerate(quotes):
        tone = 'right' if idx % 2 else 'left'
        layout = _weekly_quote_bubble_layout(
            tone,
            0,
            width,
            margin,
            draw=draw,
            speaker=str(item.get('speaker') or '群友'),
            date=str(item.get('date') or ''),
            text=str(item.get('text') or ''),
            comment=_weekly_quote_alyx_comment(item),
            header_font=small_font,
            body_font=body_font,
            comment_font=small_font,
        )
        rows.append(_weekly_quote_row_height(layout))
    return max(0, sum(rows) - (WEEKLY_QUOTE_ROW_GAP - 18 if rows else 0))


def _weekly_topic_heat_value(item: dict[str, Any], fallback_index: int) -> int:
    raw_heat = item.get('heat')
    try:
        raw = float(raw_heat)
        if raw <= 1:
            raw *= 10
        return max(1, min(10, int(round(raw))))
    except Exception:
        summary_strength = min(5, len(str(item.get('summary') or '')) // 24)
        tag_strength = min(3, len(list(item.get('tags') or [])) if isinstance(item.get('tags'), list) else 0)
        return max(1, min(10, 3 + summary_strength + tag_strength + (fallback_index % 2)))


def _weekly_commentary_layout_metrics(
    draw: ImageDraw.ImageDraw,
    *,
    width: int,
    margin: int,
    categories: list[dict[str, Any]],
    comment_text: str,
    h3_font,
    small_font,
    body_font,
) -> dict[str, Any]:
    panel_w = width - margin * 2
    card_gap_x = 18
    card_gap_y = 16
    card_w = (panel_w - card_gap_x) // 2
    row_heights: list[int] = []
    if categories:
        for row in range((len(categories) + 1) // 2):
            row_items = categories[row * 2:row * 2 + 2]
            row_h = 0
            for item in row_items:
                comment_h = _weekly_wrapped_height(draw, str(item.get('comment') or ''), small_font, card_w - 56, max_lines=3)
                row_h = max(row_h, max(150, 112 + comment_h))
            row_heights.append(row_h)
    category_h = sum(row_heights) + max(0, len(row_heights) - 1) * card_gap_y
    note_w = panel_w - WEEKLY_ALYX_COMMENTARY_BOX_WIDTH - WEEKLY_ALYX_COMMENTARY_NOTE_GAP - WEEKLY_ALYX_COMMENTARY_RIGHT_INSET
    note_text_h = _weekly_wrapped_height(draw, comment_text, body_font, note_w - 96, max_lines=4)
    note_h = max(118, min(214, note_text_h + 64))
    note_row_h = max(WEEKLY_ALYX_COMMENTARY_BOX_HEIGHT, note_h + 20)
    block_h = 34 + category_h + (28 if categories else 0) + note_row_h + 26
    return {
        'panel_w': panel_w,
        'card_w': card_w,
        'card_gap_x': card_gap_x,
        'card_gap_y': card_gap_y,
        'row_heights': row_heights,
        'category_h': category_h,
        'note_w': note_w,
        'note_h': note_h,
        'note_row_h': note_row_h,
        'block_h': block_h,
    }


def _weekly_dynamic_section_heights(
    draw: ImageDraw.ImageDraw,
    *,
    width: int,
    margin: int,
    section_gap: int,
    stats: list[dict[str, Any]],
    subgroups: list[dict[str, Any]],
    topics: list[dict[str, Any]],
    portraits: list[dict[str, Any]],
    quotes: list[dict[str, Any]],
    chat_quality_review: dict[str, Any],
    alyx_image_path: str,
    hero_title: str = '',
    hero_summary: str = '',
    h2_font=None,
    body_font=None,
    h3_font=None,
    small_font=None,
) -> list[dict[str, Any]]:
    header_h = _weekly_section_title_height(draw)
    body_font = body_font or _weekly_font(23)
    h2_font = h2_font or body_font
    h3_font = h3_font or body_font
    small_font = small_font or body_font
    title_text_w = width - margin * 2 - (332 if alyx_image_path else 96)
    title_text_h = _weekly_wrapped_height(draw, hero_title, h2_font, title_text_w, max_lines=2)
    summary_lines = 3 if alyx_image_path else 2
    summary_text_h = _weekly_wrapped_height(draw, hero_summary, body_font, title_text_w, max_lines=summary_lines)
    title_panel_h = max(166 if alyx_image_path else 92, 26 + title_text_h + 14 + summary_text_h + 28)
    title_box_h = title_panel_h + 104
    sections: list[dict[str, Any]] = [
        {'key': 'hero', 'height': title_box_h + section_gap},
    ]
    if stats:
        stat_rows = (min(len(stats), 4) + 1) // 2
        stats_body_h = stat_rows * 116 + max(0, stat_rows - 1) * 16
        sections.append({'key': 'stats', 'height': header_h + _weekly_section_panel_height(stats_body_h) + section_gap, 'count': len(stats)})
    sections.append({'key': 'weekly_heat', 'height': header_h + _weekly_section_panel_height(220) + section_gap})
    if subgroups:
        rows_h = 0
        for item in subgroups:
            contributors = _weekly_list_of_dicts(item.get('top_contributors'), limit=3)
            note = _weekly_clean_text(item.get('note'), max_chars=90)
            rows_h += (118 if contributors or note else 76) + 14
        subgroup_body_h = 138 + 18 + rows_h
        sections.append({
            'key': 'subgroups',
            'height': header_h + _weekly_section_panel_height(subgroup_body_h) + section_gap - 8,
            'count': len(subgroups),
        })
    if topics:
        inner_margin = margin + _weekly_section_panel_padding()
        topic_body_w = width - inner_margin * 2 - 108
        cards_h = sum(
            max(186, 128 + _weekly_wrapped_height(draw, str(item.get('summary') or ''), body_font, topic_body_w, line_gap=12, max_lines=4)) + 20
            for item in topics
        )
        sections.append({'key': 'topics', 'height': header_h + _weekly_section_panel_height(cards_h) + section_gap - 8, 'count': len(topics)})
    if portraits:
        row_count = (len(portraits) + 1) // 2
        portraits_h = row_count * 198 + max(0, row_count - 1) * 20
        sections.append({'key': 'portraits', 'height': header_h + _weekly_section_panel_height(portraits_h) + section_gap, 'count': len(portraits)})
    if quotes:
        quote_margin = margin + _weekly_section_panel_padding()
        quotes_h = _weekly_quotes_body_height(
            draw,
            width=width,
            margin=quote_margin,
            quotes=quotes,
            body_font=body_font,
            small_font=small_font,
        )
        sections.append({'key': 'quotes', 'height': header_h + _weekly_section_panel_height(quotes_h) + section_gap - 8, 'count': len(quotes)})
    if str(chat_quality_review.get('summary') or '').strip():
        dimensions = _weekly_list_of_dicts(chat_quality_review.get('dimensions'), limit=6)
        metrics = _weekly_commentary_layout_metrics(
            draw,
            width=width,
            margin=margin + _weekly_section_panel_padding(),
            categories=dimensions,
            comment_text=str(chat_quality_review.get('summary') or ''),
            h3_font=h3_font,
            small_font=small_font,
            body_font=body_font,
        )
        sections.append({
            'key': 'commentary',
            'height': header_h + _weekly_section_panel_height(int(metrics['block_h'])) + section_gap,
            'block_h': int(metrics['block_h']),
            'note_h': int(metrics['note_h']),
            'row_heights': list(metrics['row_heights']),
        })
    return sections


def _generate_weekly_alyx_illustration(week_id: str, group_id: str, illustration: dict[str, Any]) -> str:
    out_dir = week_dir(week_id, group_id) / 'assets'
    out_dir.mkdir(parents=True, exist_ok=True)
    prefer_reference = os.getenv('QQAGENT_WEEKLY_GENERATE_FRESH_ALYX', '').strip().lower() not in {'1', 'true', 'yes'}
    if WEEKLY_ALYX_REFERENCE_IMAGE.exists() and prefer_reference:
        _log('weekly_report_alyx_image2_reference_preferred', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'path': str(WEEKLY_ALYX_REFERENCE_IMAGE)})
        return str(WEEKLY_ALYX_REFERENCE_IMAGE)
    existing = sorted(out_dir.glob('alyx_illustration_*.png'), key=lambda p: p.stat().st_mtime, reverse=True)
    if existing and os.getenv('QQAGENT_WEEKLY_REUSE_ALYX_ILLUSTRATION', '').strip().lower() in {'1', 'true', 'yes'}:
        return str(existing[0])
    prompt = _weekly_clean_text(illustration.get('prompt'), max_chars=500)
    full_prompt = (
        '18yo human anime catgirl Alyx, silvery white short hair, green eyes, white cat ears on top of human head, '
        'red collar with gold bell, human hands, human body, cute warm commander assistant, weekly legion report illustration, '
        f'{prompt}'
    )
    negative = 'furry head, animal face, cat head, paw hands, animal snout, extra fingers, bad hands, blurry, low quality, text, watermark'
    if WEEKLY_ALYX_IMAGE_GENERATOR.exists():
        try:
            env = dict(os.environ)
            env.setdefault('COMFYUI_AUTO_START', '0')
            generation_started = time.time()
            proc = subprocess.run(
                [
                    'python3', str(WEEKLY_ALYX_IMAGE_GENERATOR), '--provider', 'comfyui', 'generate',
                    '--model', 'wai-illustrious-v17',
                    '--prompt', full_prompt,
                    '--negative-prompt', negative,
                    '--output', str(out_dir),
                    '--timeout', '90',
                    'width=512',
                    'height=768',
                ],
                cwd=str(WEEKLY_ALYX_IMAGE_GENERATOR.parent),
                env=env,
                text=True,
                capture_output=True,
                timeout=120,
            )
            generated = sorted(
                [p for p in out_dir.glob('*.png') if p.stat().st_mtime >= generation_started - 1],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if proc.returncode == 0 and generated:
                final = out_dir / f'alyx_illustration_{int(time.time())}.png'
                if generated[0] != final:
                    shutil.copy2(generated[0], final)
                _log('weekly_report_alyx_illustration_generated', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'path': str(final)})
                return str(final)
            _log('weekly_report_alyx_illustration_generate_failed', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'returncode': proc.returncode, 'stderr': proc.stderr[-400:]})
        except Exception as exc:
            _log('weekly_report_alyx_illustration_generate_failed', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'error': str(exc)[:240]})
    for fallback in (WEEKLY_ALYX_REFERENCE_IMAGE, WEEKLY_ALYX_FALLBACK_IMAGE):
        if fallback.exists():
            _log('weekly_report_alyx_illustration_reference_used', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'path': str(fallback)})
            return str(fallback)
    return ''


def _weekly_static_image_path(path: Path, *, week_id: str, group_id: str, slot: str) -> str:
    if path.exists():
        _log('weekly_report_static_alyx_image_used', {'week_id': week_id, 'group_id': _normalized_group_id(group_id), 'slot': slot, 'path': str(path)})
        return str(path)
    return ''


def _weekly_heat_days(structured: dict[str, Any], topics: list[dict[str, Any]], portraits: list[dict[str, Any]], subgroups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    raw_days = structured.get('group_memory_daily_activity') if isinstance(structured, dict) else []
    days = [day for day in list(raw_days or []) if isinstance(day, dict)]
    if days:
        return days[:7]
    values = [_weekly_topic_heat_value(item, idx) for idx, item in enumerate(topics[:7])]
    if not values:
        values = [_weekly_topic_heat_value(item, idx) for idx, item in enumerate(portraits[:7])]
    if not values:
        values = [sum(1 for x in subgroups if _weekly_progress_numbers(x)[0] > 0) or 1]
    return [{'date': str(idx + 1), 'message_count': int(value), 'active_member_count': 0} for idx, value in enumerate(values[:7])]


def _render_weekly_plugin_template_report(week_id: str, group_id: str, qqma_reply: str, structured: dict[str, Any], evidence_collage_path: str) -> str:
    content = _weekly_dynamic_content_from_reply(qqma_reply, structured, week_id)
    content_path = week_dir(week_id, group_id) / 'final_report.content.json'
    _save_json(content_path, content)
    _log('weekly_report_dynamic_content_saved', {
        'week_id': week_id,
        'group_id': _normalized_group_id(group_id),
        'content_path': str(content_path),
        'topics': len(_weekly_list_of_dicts(content.get('topics'))),
        'portraits': len(_weekly_list_of_dicts(content.get('member_portraits'))),
        'quotes': len(_weekly_list_of_dicts(content.get('high_energy_quotes'))),
    })
    contract = _weekly_layout_contract()
    width = _weekly_layout_int('canvas_width', 1080)
    margin = _weekly_layout_int('outer_margin', 58)
    section_gap = _weekly_layout_int('section_spacing', 24)
    title_font = _weekly_font(58, bold=True)
    h2_font = _weekly_font(30, bold=True)
    h3_font = _weekly_font(25, bold=True)
    body_font = _weekly_font(23)
    small_font = _weekly_font(20)
    tiny_font = _weekly_font(17)
    ink = (76, 55, 49)
    muted = (116, 101, 92)
    teal = (42, 122, 124)
    orange = (221, 95, 61)
    paper = (253, 251, 247)
    topics = [x for x in list(content.get('topics') or []) if isinstance(x, dict)][:8]
    portraits = [x for x in list(content.get('member_portraits') or []) if isinstance(x, dict)][:10]
    quotes = [x for x in list(content.get('high_energy_quotes') or []) if isinstance(x, dict)][:6]
    subgroups = [x for x in list(content.get('subgroups') or []) if isinstance(x, dict)]
    stats = [x for x in list(content.get('stats') or []) if isinstance(x, dict)][:4]
    chat_quality_review = content.get('chat_quality_review') if isinstance(content.get('chat_quality_review'), dict) else {}
    hero_alyx_image_path = _weekly_static_image_path(WEEKLY_ALYX_HERO_IMAGE, week_id=week_id, group_id=group_id, slot='hero')
    commentary_alyx_image_path = _weekly_static_image_path(WEEKLY_ALYX_COMMENTARY_IMAGE, week_id=week_id, group_id=group_id, slot='commentary')
    if not hero_alyx_image_path:
        hero_alyx_image_path = _generate_weekly_alyx_illustration(week_id, group_id, content.get('alyx_illustration') if isinstance(content.get('alyx_illustration'), dict) else {})
    if not commentary_alyx_image_path:
        commentary_alyx_image_path = hero_alyx_image_path
    active_heat_days = _weekly_heat_days(structured, topics, portraits, subgroups)
    title = str(content.get('title') or '').strip() or _weekly_report_broadcast_title(week_id)
    summary = str(content.get('summary') or '').strip()
    probe = Image.new('RGBA', (width, 100), paper)
    probe_draw = ImageDraw.Draw(probe)
    section_heights = _weekly_dynamic_section_heights(
        probe_draw,
        width=width,
        margin=margin,
        section_gap=section_gap,
        stats=stats,
        subgroups=subgroups,
        topics=topics,
        portraits=portraits,
        quotes=quotes,
        chat_quality_review=chat_quality_review,
        alyx_image_path=hero_alyx_image_path,
        hero_title=title,
        hero_summary=summary,
        h2_font=h2_font,
        body_font=body_font,
        h3_font=h3_font,
        small_font=small_font,
    )
    measured_height = 56 + sum(int(section.get('height') or 0) for section in section_heights) + 72
    canvas_h = max(1800, measured_height)
    canvas = Image.new('RGBA', (width, canvas_h), paper)
    draw = ImageDraw.Draw(canvas)
    asset_picker = _WeeklyVisualAssetPicker()
    _draw_weekly_notebook_background(canvas, draw, margin=margin, height=canvas_h)
    y = 58
    hero_section = next((section for section in section_heights if section.get('key') == 'hero'), {})
    title_box_h = max(196, int(hero_section.get('height') or 0) - section_gap)
    headline = '五彩斑斓的一周，来看看群里发生了什么吧！'
    title_frame = (margin + 16, y - 14, width - margin - 16, y + 92)
    _paste_weekly_asset(canvas, 'topic_card_blank.png', title_frame)
    _weekly_draw_wrapped_in_box(draw, (title_frame[0] + 54, y + 2, title_frame[2] - 54, y + 68), headline, _weekly_font(40, bold=True), (132, 70, 42), max_lines=1, align='center', valign='center')
    date_chip = (width - margin - 214, y + 62, width - margin - 34, y + 108)
    _paste_weekly_asset(canvas, 'chip_yellow_blank.png', date_chip)
    _weekly_draw_wrapped_in_box(draw, (date_chip[0] + 16, date_chip[1] + 7, date_chip[2] - 12, date_chip[3] - 6), week_id, tiny_font, (142, 112, 53), max_lines=1, align='center', valign='center')
    _paste_weekly_asset(canvas, 'washi_tape_orange.png', (margin + 70, y - 22, margin + 250, y + 14), preserve_aspect=True, anchor='left')
    _paste_weekly_asset(canvas, 'washi_tape_blue.png', (width - margin - 260, y - 18, width - margin - 80, y + 18), preserve_aspect=True, anchor='right')
    y += 104
    _draw_weekly_independent_panel(canvas, draw, (margin, y, width - margin, y + title_box_h - 104), tone='orange', picker=asset_picker, asset_group='hero_panel', asset_key='hero')
    title_text_w = width - margin * 2 - (332 if hero_alyx_image_path else 96)
    title_bottom = _weekly_draw_wrapped(draw, (margin + 50, y + 32), title, h2_font, orange, title_text_w, line_gap=10, max_lines=2)
    summary_y = max(y + 94, title_bottom + 18)
    _weekly_draw_wrapped(draw, (margin + 56, summary_y), summary, body_font, muted, title_text_w, line_gap=12, max_lines=3 if hero_alyx_image_path else 2)
    if hero_alyx_image_path:
        _paste_weekly_alyx_illustration(
            canvas,
            hero_alyx_image_path,
            (
                width - margin - WEEKLY_ALYX_HERO_BOX_RIGHT_INSET - WEEKLY_ALYX_HERO_BOX_WIDTH,
                y - WEEKLY_ALYX_HERO_BOX_TOP_LIFT,
                width - margin - WEEKLY_ALYX_HERO_BOX_RIGHT_INSET,
                y + title_box_h - WEEKLY_ALYX_HERO_BOX_BOTTOM_INSET - WEEKLY_ALYX_HERO_BOX_TOP_LIFT,
            ),
        )
    y += title_box_h - 104 + section_gap

    def section_header(label: str, tone: str = 'blue', *, asset_key: str = '') -> None:
        nonlocal y
        y = _draw_weekly_section_title(canvas, draw, y, label, tone, asset_key=asset_key)

    panel_pad = _weekly_section_panel_padding()

    def begin_section_panel(body_height: int, tone: str = 'blue', *, asset_key: str = '') -> tuple[int, int, int, int]:
        nonlocal y
        panel_x0 = margin
        panel_y0 = y
        panel_x1 = width - margin
        panel_h = _weekly_section_panel_height(body_height)
        _draw_weekly_independent_panel(canvas, draw, (panel_x0, panel_y0, panel_x1, panel_y0 + panel_h), tone=tone, picker=asset_picker, asset_group=f'section_panel:{asset_key or panel_y0}', asset_key=asset_key)
        y = panel_y0 + panel_pad
        return panel_x0 + panel_pad, y, panel_x1 - panel_pad, panel_y0 + panel_h

    stat_assets = {'blue': 'stat_tile_blue.png', 'green': 'stat_tile_green.png', 'orange': 'stat_tile_orange.png', 'yellow': 'stat_tile_yellow.png', 'purple': 'stat_tile_blank.png'}
    icon_assets = {'progress': 'icon_progress_flag.png', 'topic': 'icon_topic_spark.png', 'quote': 'icon_quote_mark.png', 'portrait': 'icon_portrait_pin.png', 'fire': 'icon_fire_hot.png'}
    if stats:
        section_header('数据概览', 'blue', asset_key='stats')
        card_h, gap_x, gap_y = 116, 20, 16
        stat_rows = (min(len(stats), 4) + 1) // 2
        body_h = stat_rows * card_h + max(0, stat_rows - 1) * gap_y
        inner_x0, inner_y0, inner_x1, panel_bottom = begin_section_panel(body_h, 'blue', asset_key='stats')
        card_w = (inner_x1 - inner_x0 - gap_x) // 2
        for idx, stat in enumerate(stats[:4]):
            x = inner_x0 + (idx % 2) * (card_w + gap_x)
            yy = inner_y0 + (idx // 2) * (card_h + gap_y)
            tone = str(stat.get('tone') or 'blue')
            _paste_weekly_asset(canvas, stat_assets.get(tone, 'stat_tile_blank.png'), (x, yy, x + card_w, yy + card_h))
            icon_name = icon_assets.get(str(stat.get('icon') or ''), 'icon_progress_flag.png')
            _paste_weekly_asset(canvas, icon_name, (x + 26, yy + 22, x + 76, yy + 72))
            _weekly_draw_wrapped(draw, (x + 96, yy + 22), str(stat.get('label') or ''), small_font, orange if tone == 'orange' else teal, card_w - 124, max_lines=1)
            _weekly_draw_text(draw, (x + 96, yy + 62), str(stat.get('value') or ''), h2_font, ink)
        y = panel_bottom + section_gap

    section_header('本周活跃热度', 'orange', asset_key='weekly_heat')
    chart_h = 220
    chart_x0, chart_y0, chart_x1, panel_bottom = begin_section_panel(chart_h, 'orange', asset_key='weekly_heat')
    chart_w = chart_x1 - chart_x0
    _paste_weekly_asset(canvas, 'weekly_heat_frame_blank.png', (chart_x0, chart_y0, chart_x0 + chart_w, chart_y0 + chart_h))
    _paste_weekly_asset(canvas, 'icon_fire_hot.png', (chart_x0 + 28, chart_y0 + 24, chart_x0 + 58, chart_y0 + 54))
    _weekly_draw_text(draw, (chart_x0 + 68, chart_y0 + 24), '本周活跃热度', small_font, ink)
    axis_x, axis_y = chart_x0 + 72, chart_y0 + 162
    draw.line((axis_x, axis_y, chart_x0 + chart_w - 42, axis_y), fill=(224, 217, 207), width=2)
    heat_values = [max(0, _weekly_int(day.get('message_count'), 0)) for day in active_heat_days[:7]]
    max_heat = max(1, max(heat_values))
    bar_count = len(heat_values)
    bar_w = max(30, min(78, (chart_w - 150) // max(1, bar_count * 2)))
    gap = max(18, (chart_w - 150 - bar_w * bar_count) // max(1, bar_count - 1))
    bx = axis_x
    for idx, value in enumerate(heat_values):
        bh = max(8, int(92 * value / max_heat))
        color = (238, 116, 76) if idx == 0 or value == max_heat else ((151, 218, 232) if idx % 3 else (161, 218, 187))
        draw.rounded_rectangle((bx, axis_y - bh, bx + bar_w, axis_y), radius=5, fill=color)
        label = str(idx + 1)
        if idx < len(active_heat_days):
            try:
                label = str(datetime.fromisoformat(str(active_heat_days[idx].get('date'))).day)
            except Exception:
                label = str(idx + 1)
        _weekly_draw_text(draw, (bx + max(0, bar_w // 2 - 8), axis_y + 12), label, tiny_font, (168, 153, 140))
        bx += bar_w + gap
    y = panel_bottom + section_gap

    if subgroups:
        section_header('分团进度', 'green', asset_key='subgroups')
        rows_h = 0
        for item in subgroups:
            contributors = _weekly_list_of_dicts(item.get('top_contributors'), limit=3)
            note = _weekly_clean_text(item.get('note'), max_chars=90)
            rows_h += (118 if contributors or note else 76) + 14
        chart_h = 138
        inner_x0, inner_y0, inner_x1, panel_bottom = begin_section_panel(chart_h + 18 + rows_h, 'green', asset_key='subgroups')
        chart_x0, chart_y0, chart_w = inner_x0, inner_y0, inner_x1 - inner_x0
        _draw_weekly_inner_card(canvas, draw, (chart_x0, chart_y0, chart_x0 + chart_w, chart_y0 + chart_h), tone='green', picker=asset_picker, asset_group='subgroup_chart')
        bar_gap = 18
        bar_count = max(1, len(subgroups))
        bar_w = max(22, min(46, (chart_w - 100 - bar_gap * (bar_count - 1)) // bar_count))
        bx = chart_x0 + 56
        baseline = chart_y0 + 96
        for item in subgroups:
            done_i, total_i = _weekly_progress_numbers(item)
            pct = max(0.0, min(1.0, done_i / max(1, total_i)))
            bh = max(8, int(78 * pct))
            color = orange if pct >= 0.9 else ((105, 184, 111) if pct >= 0.5 else (147, 211, 232))
            draw.rounded_rectangle((bx, baseline - bh, bx + bar_w, baseline), radius=6, fill=color)
            _weekly_draw_text(draw, (bx - 2, baseline + 10), _weekly_subgroup_chart_label(item.get('name')), tiny_font, muted)
            bx += bar_w + bar_gap
        y = chart_y0 + chart_h + 18
        for item in subgroups:
            contributors = _weekly_list_of_dicts(item.get('top_contributors'), limit=3)
            note = _weekly_clean_text(item.get('note'), max_chars=90)
            row_h = 118 if contributors or note else 76
            x0 = inner_x0
            _draw_weekly_inner_card(canvas, draw, (x0, y, inner_x1, y + row_h), tone='green', picker=asset_picker, asset_group='subgroup_row')
            name = str(item.get('name') or 'HHC').strip()
            done_i, total_i = _weekly_progress_numbers(item)
            _weekly_draw_text(draw, (x0 + 24, y + 18), name, body_font, ink)
            bar_x0, bar_y0, bar_w = x0 + 190, y + 26, 500
            draw.rounded_rectangle((bar_x0, bar_y0, bar_x0 + bar_w, bar_y0 + 16), radius=8, fill=(225, 235, 235))
            fill_w = int(bar_w * max(0, min(1, done_i / max(1, total_i))))
            draw.rounded_rectangle((bar_x0, bar_y0, bar_x0 + fill_w, bar_y0 + 16), radius=8, fill=(105, 184, 111))
            _weekly_draw_text(draw, (width - margin - 128, y + 18), f'{done_i}/{total_i}', body_font, teal)
            detail_parts: list[str] = []
            for member in contributors:
                rank = _weekly_int(member.get('rank'), len(detail_parts) + 1)
                reward = CONTRIBUTION_REWARD_AMOUNTS_BY_RANK.get(rank, 0)
                reward_text = f' 奖{int(reward)}' if int(reward or 0) > 0 else ''
                detail_parts.append(f"{rank}.{_weekly_clean_text(member.get('name'), max_chars=18)} {member.get('score') or ''}{reward_text}")
            detail = '  '.join(x for x in detail_parts if x.strip()) or note
            if detail:
                _weekly_draw_wrapped(draw, (x0 + 190, y + 54), detail, tiny_font, muted, inner_x1 - x0 - 228, max_lines=1)
            y += row_h + 14
        y = panel_bottom + section_gap - 8

    if topics:
        section_header('本周话题', 'orange', asset_key='topics')
        inner_panel_w = width - (margin + panel_pad) * 2
        cards_h = sum(
            max(186, 128 + _weekly_wrapped_height(draw, str(item.get('summary') or ''), body_font, inner_panel_w - 108, line_gap=12, max_lines=4)) + 20
            for item in topics
        )
        inner_x0, inner_y0, inner_x1, panel_bottom = begin_section_panel(cards_h, 'orange', asset_key='topics')
        for idx, item in enumerate(topics, 1):
            text_h = _weekly_wrapped_height(draw, str(item.get('summary') or ''), body_font, inner_x1 - inner_x0 - 108, line_gap=12, max_lines=4)
            card_h2 = max(186, 128 + text_h)
            x0 = inner_x0
            topic_asset = _paste_weekly_picked_asset(canvas, asset_picker, 'topic_card', WEEKLY_TOPIC_CARD_ASSETS, (x0, y, inner_x1, y + card_h2), offset=idx)
            if not topic_asset:
                _paste_weekly_asset(canvas, 'topic_card_blank.png', (x0, y, inner_x1, y + card_h2))
            tape = WEEKLY_EXTRA_WASHI_ASSETS[idx % len(WEEKLY_EXTRA_WASHI_ASSETS)]
            _paste_weekly_asset(canvas, tape, (x0 + 28, y - 7, x0 + 186, y + 24), preserve_aspect=True, anchor='left')
            note_decor = asset_picker.pick('topic_note_decor', WEEKLY_EXTRA_NOTE_CARD_ASSETS, offset=idx)
            if note_decor:
                _paste_weekly_asset(canvas, note_decor, (inner_x1 - 118, y + 12, inner_x1 - 24, y + 82), preserve_aspect=True, anchor='right')
            _paste_weekly_picked_asset(canvas, asset_picker, 'topic_icon', WEEKLY_DECORATIVE_ASSETS, (x0 + 20, y + 18, x0 + 62, y + 62), offset=idx, preserve_aspect=True)
            _weekly_draw_wrapped_in_box(draw, (x0 + 72, y + 18, inner_x1 - 48, y + 56), f"{idx}. {str(item.get('title') or '热点')}", h3_font, ink, max_lines=1, valign='center')
            _weekly_draw_wrapped_in_box(draw, (x0 + 72, y + 64, inner_x1 - 64, y + card_h2 - 58), str(item.get('summary') or ''), body_font, muted, line_gap=12, max_lines=4, valign='center')
            tags = [str(t) for t in list(item.get('tags') or [])[:4]]
            tx = x0 + 66
            for tag in tags:
                chip = asset_picker.pick('topic_chip', WEEKLY_EXTRA_CHIP_ASSETS, offset=idx + tx)
                _paste_weekly_asset(canvas, chip or 'chip_orange_blank.png', (tx, y + card_h2 - 44, tx + 98, y + card_h2 - 12))
                _weekly_draw_text(draw, (tx + 14, y + card_h2 - 38), tag[:6], tiny_font, orange)
                tx += 104
            y += card_h2 + 20
        y = panel_bottom + section_gap - 8

    if portraits:
        section_header('群友画像', 'pink', asset_key='portraits')
        card_h3 = 198
        row_count = (len(portraits) + 1) // 2
        portraits_h = row_count * card_h3 + max(0, row_count - 1) * 20
        inner_x0, inner_y0, inner_x1, panel_bottom = begin_section_panel(portraits_h, 'pink', asset_key='portraits')
        card_w2 = (inner_x1 - inner_x0 - 24) // 2
        for idx, item in enumerate(portraits):
            col = idx % 2
            if col == 0 and idx:
                y += card_h3 + 20
            x0 = inner_x0 + col * (card_w2 + 24)
            accent = [(238, 129, 84), (89, 172, 196), (103, 174, 122), (154, 119, 194)][idx % 4]
            portrait_asset = ['portrait_card_blank_orange.png', 'portrait_card_blank_blue.png', 'portrait_card_blank_green.png', 'portrait_card_blank_purple.png'][idx % 4]
            _paste_weekly_asset(canvas, portrait_asset, (x0, y, x0 + card_w2, y + card_h3))
            if idx % 3 == 0:
                _paste_weekly_asset(canvas, WEEKLY_EXTRA_WASHI_ASSETS[idx % len(WEEKLY_EXTRA_WASHI_ASSETS)], (x0 + 18, y - 6, x0 + 152, y + 22), preserve_aspect=True, anchor='left')
            elif idx % 3 == 1:
                _paste_weekly_asset(canvas, 'icon_portrait_pin.png', (x0 + card_w2 - 54, y + 12, x0 + card_w2 - 20, y + 48), preserve_aspect=True)
            avatar_ok = _draw_weekly_avatar(
                canvas,
                draw,
                (x0 + 26, y + 32, x0 + 86, y + 92),
                user_id=item.get('user_id'),
                name=item.get('name') or '群友',
                outline=accent,
                fill=(238, 244, 245),
            )
            _weekly_draw_text(draw, (x0 + 104, y + 26), str(item.get('name') or '群友'), body_font, ink)
            tags = [str(t) for t in list(item.get('tags') or [])[:2] if str(t).strip()]
            tx = x0 + 104
            chip_asset = ['chip_orange_blank.png', 'chip_blue_blank.png', 'chip_green_blank.png', 'chip_purple_blank.png'][idx % 4]
            for tag in tags:
                tag_w = min(112, max(68, _weekly_text_size(draw, tag, tiny_font)[0] + 26))
                chip = asset_picker.pick('portrait_chip', (chip_asset, *WEEKLY_EXTRA_CHIP_ASSETS), offset=idx + tx)
                _paste_weekly_asset(canvas, chip or chip_asset, (tx, y + 60, tx + tag_w, y + 92))
                _weekly_draw_text(draw, (tx + 12, y + 67), tag[:7], tiny_font, (107, 82, 154) if avatar_ok else teal)
                tx += tag_w + 8
            _weekly_draw_wrapped_in_box(draw, (x0 + 30, y + 106, x0 + card_w2 - 28, y + card_h3 - 24), str(item.get('summary') or ''), small_font, muted, line_gap=10, max_lines=3, valign='center')
        y = panel_bottom + section_gap

    if quotes:
        section_header('高能发言', 'blue', asset_key='quotes')
        quote_margin = margin + panel_pad
        quotes_h = _weekly_quotes_body_height(
            draw,
            width=width,
            margin=quote_margin,
            quotes=quotes,
            body_font=body_font,
            small_font=small_font,
        )
        _, inner_y0, _, panel_bottom = begin_section_panel(quotes_h, 'blue', asset_key='quotes')
        y = inner_y0
        for idx, item in enumerate(quotes):
            tone = 'right' if idx % 2 else 'left'
            layout = _weekly_quote_bubble_layout(
                tone,
                y,
                width,
                quote_margin,
                draw=draw,
                speaker=str(item.get('speaker') or '群友'),
                date=str(item.get('date') or ''),
                text=str(item.get('text') or ''),
                comment=_weekly_quote_alyx_comment(item),
                header_font=small_font,
                body_font=body_font,
                comment_font=tiny_font,
            )
            _draw_weekly_quote_bubble(canvas, draw, layout)
            _draw_weekly_avatar(canvas, draw, layout['avatar_box'], user_id=item.get('user_id'), name=item.get('speaker') or '群友')
            text_x, text_y, text_right, _ = layout['text_box']
            head = f"{str(item.get('speaker') or '群友')} · {str(item.get('date') or '')}".strip(' ·')
            _weekly_draw_text(draw, (text_x, text_y), head, small_font, teal)
            body_bottom = _weekly_draw_wrapped(draw, (text_x, text_y + 34), str(item.get('text') or ''), body_font, ink, text_right - text_x, max_lines=3)
            alyx_comment = _weekly_quote_alyx_comment(item)
            if alyx_comment:
                emotion_asset = _weekly_quote_alyx_emotion_asset(item, idx)
                sticker_top = body_bottom + 6
                sticker_box = (
                    text_x,
                    sticker_top,
                    text_x + WEEKLY_QUOTE_ALYX_EMOTION_SIZE,
                    sticker_top + WEEKLY_QUOTE_ALYX_EMOTION_SIZE,
                )
                if not _paste_weekly_asset(canvas, emotion_asset, sticker_box, preserve_aspect=True, anchor='left'):
                    raise FileNotFoundError(f'weekly Alyx quote emotion image2 asset missing: {emotion_asset}')
                comment_x = text_x + WEEKLY_QUOTE_ALYX_EMOTION_SIZE + WEEKLY_QUOTE_ALYX_EMOTION_GAP
                _weekly_draw_wrapped(
                    draw,
                    (comment_x, body_bottom + 10),
                    f'Alyx：{alyx_comment}',
                    tiny_font,
                    teal,
                    text_right - comment_x,
                    max_lines=2,
                )
            y += _weekly_quote_row_height(layout)
        y = panel_bottom + section_gap - 8

    quality_summary = str(chat_quality_review.get('summary') or '').strip()
    if quality_summary:
        section_header(str(chat_quality_review.get('title') or '聊天质量锐评'), 'yellow', asset_key='commentary')
        panel_x = margin + panel_pad
        dimensions = _weekly_list_of_dicts(chat_quality_review.get('dimensions'), limit=6)
        metrics = _weekly_commentary_layout_metrics(
            draw,
            width=width,
            margin=panel_x,
            categories=dimensions,
            comment_text=quality_summary,
            h3_font=h3_font,
            small_font=small_font,
            body_font=body_font,
        )
        inner_x0, inner_y0, inner_x1, panel_bottom = begin_section_panel(int(metrics['block_h']), 'yellow', asset_key='commentary')
        panel_x = inner_x0
        card_gap_x = int(metrics['card_gap_x'])
        card_gap_y = int(metrics['card_gap_y'])
        card_w = int(metrics['card_w'])
        card_y = y + 34
        palette = [
            ('orange', (238, 129, 84)),
            ('blue', (89, 172, 196)),
            ('purple', (154, 119, 194)),
            ('green', (103, 174, 122)),
            ('yellow', (218, 158, 49)),
            ('orange', (221, 95, 61)),
        ]
        row_bottom = card_y
        row_tops: list[int] = []
        next_row_y = card_y
        for row_h in list(metrics['row_heights']):
            row_tops.append(next_row_y)
            next_row_y += int(row_h) + card_gap_y
        for idx, item in enumerate(dimensions):
            row = idx // 2
            col = idx % 2
            tone, color = palette[idx % len(palette)]
            cx = panel_x + col * (card_w + card_gap_x)
            cy = row_tops[row] if row < len(row_tops) else card_y
            card_h = int(metrics['row_heights'][row]) if row < len(metrics['row_heights']) else 132
            card_asset = asset_picker.pick('quality_card', WEEKLY_TOPIC_CARD_ASSETS, offset=idx)
            _paste_weekly_asset(canvas, card_asset or 'topic_card_blank.png', (cx, cy, cx + card_w, cy + card_h))
            note_decor = asset_picker.pick('quality_note_decor', WEEKLY_EXTRA_NOTE_CARD_ASSETS, offset=idx)
            if note_decor:
                _paste_weekly_asset(canvas, note_decor, (cx + card_w - 104, cy + 10, cx + card_w - 22, cy + 72), preserve_aspect=True, anchor='right')
            pct_text = str(item.get('percentage') or '')
            pct_w = min(150, max(82, _weekly_text_size(draw, pct_text, tiny_font)[0] + 34))
            chip_asset = WEEKLY_CHIP_ASSETS.get(tone, 'chip_yellow_blank.png')
            _paste_weekly_asset(canvas, chip_asset, (cx + 22, cy + 18, cx + 22 + pct_w, cy + 56))
            _weekly_draw_text(draw, (cx + 39, cy + 27), pct_text, tiny_font, color)
            _weekly_draw_wrapped(draw, (cx + 28, cy + 66), str(item.get('name') or '质量维度'), h3_font, color, card_w - 56, max_lines=1)
            _weekly_draw_wrapped(draw, (cx + 28, cy + 104), str(item.get('comment') or ''), small_font, ink, card_w - 56, max_lines=3)
            row_bottom = max(row_bottom, cy + card_h)
        if not dimensions:
            row_bottom = y
        text_top = row_bottom + 28
        if commentary_alyx_image_path:
            _paste_weekly_alyx_illustration(
                canvas,
                commentary_alyx_image_path,
                (
                    panel_x,
                    text_top,
                    panel_x + WEEKLY_ALYX_COMMENTARY_BOX_WIDTH,
                    text_top + WEEKLY_ALYX_COMMENTARY_BOX_HEIGHT,
                ),
            )
        note_x = panel_x + WEEKLY_ALYX_COMMENTARY_BOX_WIDTH + WEEKLY_ALYX_COMMENTARY_NOTE_GAP
        note_w = int(metrics['note_w'])
        note_h = int(metrics['note_h'])
        _paste_weekly_asset(canvas, 'alyx_note_bubble.png', (note_x, text_top, note_x + note_w, text_top + note_h))
        _weekly_draw_wrapped(draw, (note_x + 54, text_top + 32), quality_summary, body_font, ink, note_w - 96, line_gap=12, max_lines=4)
        _draw_weekly_pin(canvas, note_x + note_w - 48, text_top + 14, 'blue')
        y = panel_bottom + section_gap

    final = canvas.crop((0, 0, width, min(canvas_h, y + 40))).convert('RGB')
    out = week_dir(week_id, group_id) / 'final_report.jpg'
    out.parent.mkdir(parents=True, exist_ok=True)
    final.save(out, quality=92)
    _log('weekly_report_dynamic_renderer_success', {
        'week_id': week_id,
        'group_id': _normalized_group_id(group_id),
        'final_report_path': str(out),
        'visual_asset_root': str(WEEKLY_REPORT_ASSET_ROOT),
        'visual_contract_strategy': str(contract.get('strategy') or ''),
        'canonical_renderer': 'weekly_report_plugin_template',
        'section_heights': section_heights,
        'measured_height': measured_height,
        'final_height': final.height,
        'topics': len(topics),
        'portraits': len(portraits),
        'quotes': len(quotes),
        'subgroups': len(subgroups),
    })
    return str(out)


def _render_weekly_dynamic_report(week_id: str, group_id: str, qqma_reply: str, structured: dict[str, Any], evidence_collage_path: str) -> str:
    return _render_weekly_plugin_template_report(week_id, group_id, qqma_reply, structured, evidence_collage_path)


def _make_collage(week_id: str | None = None, group_id: str | None = None, resolved_items: list[dict] | None = None, pending_download_count: int | None = None) -> tuple[bool, str]:
    _log('collage_generation_started', {'week_id': week_id or current_week_id(), 'group_id': _normalized_group_id(group_id)})
    try:
        from PIL import Image
    except Exception:
        _log('collage_generation_failed', {'week_id': week_id or current_week_id(), 'reason': 'pillow_not_installed'})
        return False, 'pillow_not_installed'
    started = time.time()
    wid = week_id or current_week_id()
    if resolved_items is None:
        resolved = _resolve_pending_images(wid, group_id)
        items = list(resolved.get('items', []) or [])
        pending_count = int(resolved.get('pending_download_count', 0) or 0)
    else:
        items = list(resolved_items or [])
        pending_count = int(pending_download_count or 0)
    latest_by_subgroup = _latest_valid_submissions_by_subgroup(items)
    usable = [x for x in latest_by_subgroup.values() if str(x.get('image_path', '') or '') and Path(str(x.get('image_path'))).exists()]
    _log('weekly_collage_input_count', {'week_id': wid, 'count': len(usable), 'pending_download_count': pending_count})
    if not usable:
        _log('collage_generation_failed', {'week_id': wid, 'reason': 'no_valid_images'})
        return False, 'no_valid_images'
    order = _allowed_subgroup_names()
    def sort_key(item: dict):
        subgroup = str(item.get('subgroup', 'unknown') or 'unknown')
        rank = order.index(subgroup) if subgroup in order else 999
        return (rank, subgroup, str(item.get('received_at', '') or ''))
    usable.sort(key=sort_key)
    target_width = 1080
    gap = 12
    rendered = []
    total_h = 0
    for item in usable:
        path = Path(str(item.get('image_path')))
        try:
            img = Image.open(path).convert('RGB')
            _log('collage_image_loaded', {'week_id': wid, 'image_name': path.name, 'subgroup': item.get('subgroup', 'unknown')})
        except Exception as exc:
            _log('collage_image_failed', {'week_id': wid, 'image_name': path.name, 'error': str(exc)[:200]})
            continue
        ratio = target_width / max(1, img.width)
        resized = img.resize((target_width, int(img.height * ratio)))
        resized = _draw_subgroup_badge(resized, str(item.get('subgroup', 'unknown') or 'unknown'))
        rendered.append(resized)
        total_h += resized.height
    if not rendered:
        _log('collage_generation_failed', {'week_id': wid, 'reason': 'all_images_failed'})
        return False, 'all_images_failed'
    total_h += gap * (len(rendered) - 1)
    canvas = Image.new('RGB', (target_width, total_h), color=(20,20,20))
    y = 0
    for index, img in enumerate(rendered):
        canvas.paste(img, (0, y))
        y += img.height
        if index < len(rendered) - 1:
            y += gap
    out = collage_path(wid, group_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, quality=90)
    _log('collage_generation_success', {'week_id': wid, 'image_count': len(rendered), 'collage_name': out.name, 'plain_vertical_only': True, 'gap_px': gap, 'weekly_make_collage_elapsed_ms': int((time.time() - started) * 1000)})
    return True, str(out)


def _progress_for_summary(item: dict) -> str:
    validation = _effective_validation(item)
    return str(validation.get('detected_progress', '') or '').strip()


def _weekly_memory_corpus_group_ids(group_id: str | None = None) -> list[str]:
    group_ids = sorted(_normalized_group_id(gid) for gid in _weekly_allowed_group_ids())
    seen: set[str] = set()
    return [x for x in group_ids if x and not (x in seen or seen.add(x))]


def _weekly_group_memory_window(week_id: str, group_id: str | None = None, *, days: int = 7) -> dict[str, Any]:
    root = get_qqmanager_group_memory_root()
    report_group_ids = _weekly_memory_corpus_group_ids(group_id)
    today = datetime.now(timezone.utc).date()
    try:
        year_text, week_text = str(week_id or '').split('-W', 1)
        week_start = datetime.fromisocalendar(int(year_text), int(week_text), 1).date()
        end_date = week_start - timedelta(days=1)
    except Exception:
        end_date = today - timedelta(days=1)
    start_date = end_date - timedelta(days=max(1, int(days)) - 1)
    files: list[str] = []
    groups: list[dict[str, Any]] = []
    files_by_group: dict[str, list[str]] = {report_gid: [] for report_gid in report_group_ids}
    day = start_date
    while day <= end_date:
        for report_gid in report_group_ids:
            p = root / f'group_memory_{report_gid}_{day.isoformat()}.md'
            if p.exists():
                path = str(p)
                files.append(path)
                files_by_group.setdefault(report_gid, []).append(path)
        day += timedelta(days=1)
    for report_gid in report_group_ids:
        groups.append({
            'group_id': report_gid,
            'files': files_by_group.get(report_gid, []),
        })
    return {
        'group_ids': report_group_ids,
        'root': str(root),
        'start_date': start_date.isoformat(),
        'end_date': end_date.isoformat(),
        'groups': groups,
        'files': files,
    }


def _structured_weekly_report_payload(week_id: str, group_id: str) -> dict:
    meta = _ensure_metadata_shape(_load_json(metadata_path(week_id, group_id), {}), week_id, group_id)
    items = list(_latest_valid_submissions_by_subgroup(list(meta.get('items', []) or [])).values())
    order = _allowed_subgroup_names()
    def sort_key(item: dict):
        subgroup = str(item.get('subgroup', 'unknown') or 'unknown')
        rank = order.index(subgroup) if subgroup in order else 999
        return (rank, subgroup, str(item.get('received_at', '') or ''))
    items.sort(key=sort_key)
    grouped: dict[str, dict] = {}
    for item in items:
        subgroup = str(item.get('subgroup', 'unknown') or 'unknown')
        if subgroup == 'unknown':
            continue
        validation = _effective_validation(item)
        grouped[subgroup] = {
            'name': subgroup,
            'progress': _progress_for_summary(item),
            'completed_rewards': validation.get('completed_rewards'),
            'total_rewards': validation.get('total_rewards', 10),
            'top_contributors': _reward_eligible_top_contributors(validation.get('ranking_members')),
        }
    memory_window = _weekly_group_memory_window(week_id, group_id)
    group_memory_counters = _weekly_group_memory_counters(memory_window)
    group_memory_daily_activity = _weekly_group_memory_daily_activity(memory_window)
    memory_retrieval_request = {
        'scope': 'previous_week_weekly_report_enabled_groups',
        'group_ids': list(memory_window.get('group_ids') or []),
        'group_memory_root': memory_window['root'],
        'start_date': memory_window['start_date'],
        'end_date': memory_window['end_date'],
        'groups': list(memory_window.get('groups') or []),
        'files': memory_window['files'],
        'required': True,
        'owner': 'qqma',
        'contract': 'qqma_memory_retrieval_then_section_json',
    }
    return {
        'type': 'weekly_report_dynamic_content_request',
        'request_type': 'weekly_report_dynamic_content_v1',
        'week_id': week_id,
        'group_memory_scope': 'weekly_report_enabled_groups',
        'group_memory_group_ids': list(memory_window.get('group_ids') or []),
        'group_memory_counters': group_memory_counters,
        'group_memory_daily_activity': group_memory_daily_activity,
        'subgroups': list(grouped.values()),
        'group_memory_retrieval_request': memory_retrieval_request,
    }


def _weekly_contribution_score(value: Any) -> int | None:
    if isinstance(value, (int, float)):
        return int(value)
    match = re.search(r'-?\d+', str(value or ''))
    return int(match.group(0)) if match else None


def _reward_eligible_top_contributors(value: Any) -> list[dict]:
    members = value if isinstance(value, list) else []
    out: list[dict] = []
    for item in members[:3]:
        if not isinstance(item, dict):
            continue
        score = _weekly_contribution_score(item.get('score'))
        if score is None or score <= CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE:
            continue
        row = dict(item)
        row['score'] = score
        out.append(row)
    return out


def _contribution_reward_rule_text() -> str:
    amounts = CONTRIBUTION_REWARD_AMOUNTS_BY_RANK
    example_amount = int(amounts.get(1, 0) or 0)
    rank_text = '、'.join(f'第{rank}名{int(amount)}功勋' for rank, amount in sorted(amounts.items()) if int(amount or 0) > 0)
    return (
        f'贡献榜只列结构数据中 top_contributors 已提供的成员；这些成员已经按贡献分数＞{CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE}过滤。'
        f'贡献榜行写"HHC-A： 玩家名，分数分（奖励{example_amount}功勋）"，并在第二、第三名出现时按奖励规则标注：{rank_text}。'
    )


def _qqma_weekly_summary_text(reply: str) -> str:
    raw_reply = str(reply or '').strip()
    if raw_reply in {'', 'NO_REPLY'}:
        return ''
    parsed = _parse_qqma_weekly_json(raw_reply)
    if not parsed:
        return raw_reply
    nested_reply = str(parsed.get('reply') or '').strip()
    if nested_reply and nested_reply != raw_reply:
        nested_text = _qqma_weekly_summary_text(nested_reply)
        if nested_text:
            return nested_text
    for key in ('report_text', 'weekly_report_text', 'summary_text', 'message'):
        text = str(parsed.get(key) or '').strip()
        if text and text != 'NO_REPLY':
            return text
    lines: list[str] = []
    overview = str(parsed.get('overview') or parsed.get('summary') or '').strip()
    if overview:
        lines.append(overview)
    hot = parsed.get('hot_events_summary') or parsed.get('hot_events') or []
    if isinstance(hot, list) and hot:
        lines.append('本周话题：')
        for item in hot[:5]:
            if isinstance(item, dict):
                title = str(item.get('title') or item.get('event') or item.get('summary') or '').strip()
                detail = str(item.get('detail') or item.get('description') or '').strip()
                text = f'{title}：{detail}' if title and detail else (title or detail)
            else:
                text = str(item or '').strip()
            if text:
                lines.append(f'- {text}')
    return '\n'.join(lines).strip()


def _weekly_report_broadcast_title(week_id: str) -> str:
    year_text = ''
    week_text = ''
    try:
        year_text, week_raw = str(week_id or '').split('-W', 1)
        week_text = str(int(week_raw))
    except Exception:
        current = current_week_id()
        year_text, week_raw = current.split('-W', 1)
        week_text = str(int(week_raw))
    return f'{year_text}年{week_text}周军团周报放送中~'


def _ensure_weekly_report_broadcast_title(report_text: str, week_id: str) -> str:
    text = str(report_text or '').strip()
    title = _weekly_report_broadcast_title(week_id)
    if not text:
        return title
    first_line = text.splitlines()[0].strip()
    if first_line == title:
        return text
    if re.match(r'^\d{4}年\d{1,2}周军团周报放送中[~～]?$', first_line):
        return text
    return f'{title}\n{text}'


def _weekly_qqma_analyzer_base_context(
    *,
    structured: dict[str, Any],
    memory_window: dict[str, Any],
    report_title: str,
    contribution_rule_text: str,
) -> str:
    scope = {
        'week_id': structured.get('week_id'),
        'report_title': report_title,
        'group_memory_scope': structured.get('group_memory_scope'),
        'group_memory_group_ids': structured.get('group_memory_group_ids'),
        'group_memory_counters': structured.get('group_memory_counters'),
        'group_memory_daily_activity': structured.get('group_memory_daily_activity'),
        'subgroups': structured.get('subgroups'),
        'group_memory_retrieval_request': structured.get('group_memory_retrieval_request'),
    }
    memory_context = {
        'group_ids': list(memory_window.get('group_ids') or []),
        'groups': list(memory_window.get('groups') or []),
        'path': str(memory_window.get('root') or get_qqmanager_group_memory_root()),
        'status': 'previous_week_weekly_report_enabled_groups_window',
    }
    return (
        '通用边界：你是 QQManagerAgent 的单栏目周报 analyzer。QQAgent 只编排、验收和渲染；栏目内容必须由 QQMA 自己检索 memory 后生成。\n'
        '禁止调用 message 或发送任何可见群/私聊消息；本任务只把严格 JSON 返回给调用方。\n'
        '禁止读取 QQAgent 代码、周报 schema/layout/asset 文件或渲染器实现；这些不属于内容证据。\n'
        '只能检索/读取 group_memory_retrieval_request 列出的 group_memory 文件；不要读取未列出的群，不要把触发群/干部群当作语料边界。\n'
        'QQAgent 不提供话题候选池、高能发言候选池或群友画像答案；统计元数据只用于理解范围和验收辅助，不能替代 memory 证据。\n'
        f'周报标题建议：{report_title}\n'
        f'分团贡献规则：{contribution_rule_text}\n'
        f'{WEEKLY_ALYX_COMMENTARY_STYLE}\n'
        f'weekly_report_structured_scope: {json.dumps(scope, ensure_ascii=False)}\n'
        f'group_memory_context: {json.dumps(memory_context, ensure_ascii=False)}'
    )


def _weekly_analyzer_section_schema_text(section: str) -> str:
    if section == 'topics':
        return '{"section":"topics","topics":[{"title":"热点标题","summary":"一句话总结","tags":["军团"],"heat":0.8,"evidence_dates":["YYYY-MM-DD"]}],"summary":"热点总体一句话","confidence":0.0,"reason":"证据覆盖情况"}'
    if section == 'high_energy_quotes':
        return '{"section":"high_energy_quotes","high_energy_quotes":[{"user_id":"可空","speaker":"群友名","text":"短摘原文","comment":"Alyx吐槽自大短评","date":"YYYY-MM-DD","tone":"left"}],"confidence":0.0,"reason":"证据覆盖情况"}'
    if section == 'member_portraits':
        return '{"section":"member_portraits","member_portraits":[{"user_id":"可空","name":"群友名","tags":["高活跃","整活"],"summary":"经常把话题接热，既能补充军团信息也会顺手整活，是本周气氛和讨论节奏的稳定发动机。"}],"confidence":0.0,"reason":"证据覆盖情况"}'
    if section == 'chat_quality_review':
        return '{"section":"chat_quality_review","chat_quality_review":{"title":"聊天质量锐评","subtitle":"副标题","dimensions":[{"name":"抽象质量维度","percentage":40.0,"comment":"这一类的单独锐评"}],"summary":"一句全群总评"},"summary":"整份周报总评","confidence":0.0,"reason":"证据覆盖情况"}'
    if section == 'alyx_illustration':
        return '{"section":"alyx_illustration","alyx_illustration":{"required":true,"fresh_each_report":true,"prompt":"当期全新 Alyx 插图提示词","placement":"hero"},"confidence":0.0,"reason":"证据覆盖情况"}'
    return '{"section":"unknown"}'


def _weekly_analyzer_section_header(section: str) -> str:
    schema = _weekly_analyzer_section_schema_text(section)
    return (
        f'当前唯一栏目：{section}。\n'
        f'只允许返回 {section} 这一栏的严格 JSON；不要 markdown，不要解释，不要生成完整周报，不要生成其他栏目。\n'
        f'必须返回 JSON 形状：{schema}\n'
    )


def _weekly_analyzer_section_prompt(
    section: str,
    base_context: str,
    previous_sections: dict[str, dict[str, Any]],
    structured: dict[str, Any] | None = None,
) -> str:
    header = _weekly_analyzer_section_header(section)
    if section == 'topics':
        return (
            f'{header}\n'
            '当前栏目：TopicAnalyzer / 热点话题抓取。\n'
            '实现逻辑必须与原插件 TopicAnalyzer 对齐：先把群记忆消息清洗成 "[HH:MM] [用户ID]: 内容" 的纯文本序列，再从这个序列中抽取主要话题；不要依赖标题词统计、关键词堆砌、情绪分数或现成摘要拼接。\n'
            f'热点目标输出 {WEEKLY_TOPIC_TARGET_RANGE} 个，除非证据确实不足，否则要吃满不同讨论线：军团事务、WOTB版本/游戏内容、活动收益、评级/组队、群务复盘、军火库或其他高热度分支都应分别成卡；每张卡的 summary 要讲清前因后果和本周变化，不要压成关键词短句。\n'
            '热点优先选讨论深、参与多、能讲清前因后果的内容，忽略闲聊、表情和灌水；热点必须围绕军团事务、WOTB版本/游戏内容、群内高热度讨论话题；禁止把猫娘/姐妹出道/个人关系类狭窄话题列入周报热点。\n'
            f'{base_context}'
        )
    if section == 'high_energy_quotes':
        return (
            f'{header}\n'
            '当前栏目：GoldenQuoteAnalyzer / 高能发言抓取。\n'
            '实现逻辑必须与原插件 GoldenQuoteAnalyzer 对齐：QQMA 自己先检索/读取本周 group_memory 原始聊天证据，再从原始发言中挑选最具冲击力的原话短摘并写 Alyx 锐评；不要复述热点话题摘要，不要编造发言，不要使用 QQAgent 预筛候选池。\n'
            '如果 group_memory_counters.message_count 大于 0，禁止未经检索就返回空数组；只有你实际检索后确认没有合格原话时才允许返回空数组，并在 reason 写明检索范围和空结果原因。\n'
            f'目标输出 {WEEKLY_HIGH_ENERGY_QUOTE_TARGET_COUNT} 条高能发言，优先覆盖不同日期、不同发言人和不同笑点/争议点；如果候选足够，不要只给 3-5 条保守摘要。\n'
            f'高能发言优先选逆天、反常识、争议性、幽默或冲击力强的原话短摘；text 不超过 {WEEKLY_HIGH_ENERGY_QUOTE_TEXT_MAX_CHARS} 字；comment 是 Alyx 对这条发言的短评正文，不超过 {WEEKLY_HIGH_ENERGY_QUOTE_COMMENT_MAX_CHARS} 字，禁止带 "Alyx："、"Alyx猫娘锐评："、冒号标签或开场表情前缀；必须贴住原话里的荒诞点、反差点、自爆点或离谱逻辑，用 Alyx 本喵的吐槽、嫌弃、自大、看穿一切、傲娇撒娇口吻放大笑点；禁止温吞总结、正经复盘或空泛夸奖。\n'
            f'{base_context}'
        )
    if section == 'member_portraits':
        return (
            f'{header}\n'
            '当前栏目：UserTitleAnalyzer / 群友画像。\n'
            '实现逻辑必须与原插件 UserTitleAnalyzer 对齐：只基于 weekly_report 启用群 group_memory_group_ids/groups 中列出的群聊用户统计和活跃用户表现形成用户摘要，再给每个用户生成展示卡；禁止用进度截图 OCR 玩家名、未列出的群记忆、跨群常识或非候选用户资料生成群友画像；本栏目不摘原话、不生成话题、不生成锐评分类。\n'
            '画像上下文主路径：QQMA 自己先从当前 group_memory 检索本周候选用户，再按需要读取这些候选用户的长期 profile_items[]，与本周 group_memory 表现一起生成画像。长期画像只能作为候选用户的背景气质/稳定偏好参考，不能替代本周群聊证据，不能读取 legacy tags/notes/facts/interests，不能给非候选用户生成卡。QQAgent 不提供预装候选用户或画像答案。\n'
            f'画像目标输出 {WEEKLY_MEMBER_PORTRAIT_TARGET_RANGE} 个，优先覆盖本周高活跃、团务贡献、技术复盘、整活热场、信息搬运、争议复盘等不同角色；除非证据确实不足，不要只挑少数熟面孔。\n'
            f'群友画像只按卡片格式生成：name + 1-2 个 tags + 一段 summary；tags 只负责角色定位，summary 必须写成不超过 {WEEKLY_MEMBER_PORTRAIT_SUMMARY_MAX_CHARS} 字的自然总结性画像文案，概括这个人的互动风格、群内位置、性格气质或本周状态，并带一点 Alyx 本喵的亲近观察感。summary 禁止复读标签，禁止写“上周发言X条/主要参与X/Y”这种统计说明，禁止摘录具体原话、禁止列聊天记录证据、禁止写“曾说/原话/他说过”这类发言摘录说明。需要摘原文的内容只能放入 high_energy_quotes。\n'
            f'{base_context}'
        )
    if section == 'chat_quality_review':
        previous_payload = {
            'topics': _weekly_section_list(previous_sections, 'topics', 'topics'),
            'high_energy_quotes': _weekly_section_list(previous_sections, 'high_energy_quotes', 'high_energy_quotes'),
            'member_portraits': _weekly_section_list(previous_sections, 'member_portraits', 'member_portraits'),
        }
        return (
            f'{header}\n'
            '当前栏目：ChatQualityAnalyzer / 聊天质量锐评。\n'
            '本栏目是下游质量归纳：优先使用前置栏目输出和结构元数据做综合判断；如前置栏目证据不足，由 QQMA 在同一 group_memory 范围内自行检索补齐质量维度证据。QQAgent 不为本栏目预筛内容。\n'
            f'使用 AstrBot 原插件 quality_v2_prompt 同一套任务结构和 Alyx 人格口吻：输出一份"聊天质量锐评"；将聊天内容划分为 {WEEKLY_CHAT_QUALITY_DIMENSION_TARGET_RANGE} 个【高层级、抽象、泛化】的维度；严禁在维度名称 name 中出现任何具体群聊人物名、项目名、具体报错内容或细碎事件点，标题必须高度抽象且字数简练；为每个维度计算大致百分比占位（总和小于等于 100%）；为每个维度写一句符合 SOUL.md Alyx 主人格的犀利、幽默、毒舌或温情的点评，具体吐槽内容和具体细节事件描述放在 comment；给出一句总结性的评价，作为总结标题对应的“金句”；设定本次报告的主题标题和副标题。点评风格指南：语言要接地气，多用互联网黑话；吐槽要精准，避重就轻；只有维度名称 name 需要抽象，点评 comment 和总结 summary 可以非常具体和生动，但必须像 Alyx 贴近主人和群友说出来的话，可以有喵、括号反应和可爱的坏笑，不要像 AI 报告。comment 不超过 {WEEKLY_CHAT_QUALITY_DIMENSION_COMMENT_MAX_CHARS} 字，summary 不超过 {WEEKLY_CHAT_QUALITY_SUMMARY_MAX_CHARS} 字。不要复述 TopicAnalyzer 的热点标题，不要把 topics 原样改写成点评卡。\n'
            f'可参考但不能照抄的前置栏目输出：{json.dumps(previous_payload, ensure_ascii=False)}\n'
            f'{base_context}'
        )
    if section == 'alyx_illustration':
        return (
            f'{header}\n'
            '当前栏目：AlyxIllustrationAnalyzer / 当期插图提示词。\n'
            '只为最终周报 hero 生成一条当期全新 Alyx 插图提示词，不生成正文分析。\n'
            f'{base_context}'
        )
    return f'{base_context}\n只返回严格 JSON：{{}}'


def _weekly_analyzer_payload(
    *,
    section: str,
    content: str,
    group_id: str,
    structured: dict[str, Any],
    memory_window: dict[str, Any],
    session_key: str,
) -> dict[str, Any]:
    structured_scope = {
        'week_id': structured.get('week_id'),
        'group_memory_scope': structured.get('group_memory_scope'),
        'group_memory_group_ids': structured.get('group_memory_group_ids'),
        'group_memory_counters': structured.get('group_memory_counters'),
        'group_memory_daily_activity': structured.get('group_memory_daily_activity'),
        'subgroups': structured.get('subgroups'),
    }
    return {
        'content': content,
        'task_type': f'weekly_report_{section}_analyzer',
        'user': {'user_id': MASTER_USER_ID, 'role': 'master'},
        'group': {'group_id': group_id, 'allowed': True},
        'conversation_context': {'recent': [], 'summary': ''},
        'raw_content': content,
        'debug_backend': 'persistent',
        'persistent_session_key': session_key,
        'disable_route_polling': True,
        'source_facts': [
            {
                'type': 'weekly_report_section_request',
                'section': section,
                'required_json_schema': _weekly_analyzer_section_schema_text(section),
                'owner': 'qqma',
                'contract': 'memory_retrieval_then_single_section_json',
            },
            {'type': 'group_memory_retrieval_request', 'data': memory_window},
            {'type': 'weekly_report_structured_scope', 'data': structured_scope},
            {'type': 'weekly_report_analyzer_section', 'section': section},
        ],
        'knowledge_context': [],
        'group_memory_context': {
            'group_ids': list(memory_window.get('group_ids') or []),
            'groups': list(memory_window.get('groups') or []),
            'path': str(memory_window.get('root') or get_qqmanager_group_memory_root()),
            'address': str(memory_window.get('root') or get_qqmanager_group_memory_root()),
            'status': 'previous_week_weekly_report_enabled_groups_window',
        },
    }


def _weekly_analyzer_section_contract_error(section: str, parsed: Any) -> str:
    if not isinstance(parsed, dict):
        return section
    declared = _weekly_clean_text(parsed.get('section') or parsed.get('column_key') or '', max_chars=80)
    if declared and declared != section:
        return f'{section}:wrong_section'
    if section == 'topics':
        if not isinstance(parsed.get('topics'), list):
            return 'topics:missing_topics'
    elif section == 'high_energy_quotes':
        if not isinstance(parsed.get('high_energy_quotes'), list):
            return 'high_energy_quotes:missing_high_energy_quotes'
    elif section == 'member_portraits':
        if not isinstance(parsed.get('member_portraits'), list):
            return 'member_portraits:missing_member_portraits'
    elif section == 'chat_quality_review':
        if not isinstance(parsed.get('chat_quality_review'), dict):
            return 'chat_quality_review:missing_chat_quality_review'
    elif section == 'alyx_illustration':
        if not isinstance(parsed.get('alyx_illustration'), dict):
            return 'alyx_illustration:missing_alyx_illustration'
    return ''


def _request_qqma_weekly_analyzer_section(
    *,
    section: str,
    week_id: str,
    group_id: str,
    structured: dict[str, Any],
    memory_window: dict[str, Any],
    base_context: str,
    previous_sections: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    content = _weekly_analyzer_section_prompt(section, base_context, previous_sections, structured)
    submitted_after_ms = int(time.time() * 1000)
    session_key = _weekly_qqma_session_key(
        'analyzer',
        week_id=week_id,
        section=section,
        discriminator=str(submitted_after_ms),
    )
    payload = _weekly_analyzer_payload(
        section=section,
        content=content,
        group_id=group_id,
        structured=structured,
        memory_window=memory_window,
        session_key=session_key,
    )
    timeout = WEEKLY_QQMA_SUMMARY_TIMEOUT_SECONDS if section in WEEKLY_QQMA_LONG_ANALYZER_SECTIONS else WEEKLY_QQMA_SECTION_TIMEOUT_SECONDS
    _ensure_weekly_qqma_session_model(session_key)
    result = generate_model_reply(payload, timeout)
    reply = _resolve_qqma_json_reply(
        result if isinstance(result, dict) else {},
        submitted_after_ms=submitted_after_ms,
        timeout_seconds=timeout,
        event_prefix=f'weekly_qqma_{section}',
    ) if isinstance(result, dict) else str(result or '').strip()
    parsed = _parse_qqma_weekly_json(reply)
    contract_error = _weekly_analyzer_section_contract_error(section, parsed) if parsed else section
    item_count = _weekly_analyzer_section_item_count(section, parsed)
    _log('weekly_report_analyzer_section_completed', {
        'week_id': week_id,
        'group_id': group_id,
        'section': section,
        'ok': bool(parsed) and not contract_error,
        'item_count': item_count,
        'contract_error': contract_error,
        'session_key': session_key,
        'memory_retrieval_owner': 'qqma',
        'qqagent_content_prefilter_used': False,
    })
    return {'ok': bool(parsed) and not contract_error, 'reply': reply, 'parsed': parsed, 'raw': result, 'contract_error': contract_error}


def _weekly_section_list(section_results: dict[str, dict[str, Any]], section: str, key: str) -> list[dict[str, Any]]:
    parsed = section_results.get(section, {}).get('parsed')
    if not isinstance(parsed, dict):
        return []
    return _weekly_list_of_dicts(parsed.get(key))


def _weekly_analyzer_section_item_count(section: str, parsed: Any) -> int:
    if not isinstance(parsed, dict):
        return 0
    if section in {'topics', 'high_energy_quotes', 'member_portraits'}:
        return len(_weekly_list_of_dicts(parsed.get(section)))
    if section == 'chat_quality_review':
        review = parsed.get('chat_quality_review') if isinstance(parsed.get('chat_quality_review'), dict) else {}
        return 1 if _weekly_clean_text(review.get('summary') or parsed.get('summary') or '', max_chars=32) or _weekly_list_of_dicts(review.get('dimensions')) else 0
    if section == 'alyx_illustration':
        return 1 if isinstance(parsed.get('alyx_illustration'), dict) else 0
    return 1 if parsed else 0


def _weekly_required_analyzer_section_error(section_results: dict[str, dict[str, Any]], section: str) -> str:
    result = section_results.get(section, {})
    if not bool(result.get('ok')):
        contract_error = str(result.get('contract_error') or '').strip()
        if contract_error:
            return contract_error
        return section
    parsed = result.get('parsed')
    if not isinstance(parsed, dict):
        return section
    if section == 'topics':
        topics = _weekly_section_list(section_results, 'topics', 'topics')
        if not any(_weekly_clean_text(item.get('title') or item.get('summary') or '', max_chars=80) for item in topics):
            return 'topics:empty'
    elif section == 'high_energy_quotes':
        quotes = _weekly_section_list(section_results, 'high_energy_quotes', 'high_energy_quotes')
        if not any(_weekly_quote_text(item) for item in quotes):
            return 'high_energy_quotes:empty'
    elif section == 'member_portraits':
        portraits = _weekly_section_list(section_results, 'member_portraits', 'member_portraits')
        if not any(_weekly_clean_text(item.get('summary') or item.get('name') or '', max_chars=80) for item in portraits):
            return 'member_portraits:empty'
    elif section == 'chat_quality_review':
        review = parsed.get('chat_quality_review') if isinstance(parsed.get('chat_quality_review'), dict) else {}
        summary = _weekly_clean_text(review.get('summary') or parsed.get('summary') or '', max_chars=WEEKLY_CHAT_QUALITY_SUMMARY_MAX_CHARS)
        dimensions = _weekly_normalize_chat_quality_dimensions(review)
        if not summary and not dimensions:
            return 'chat_quality_review:empty'
    return ''


def _weekly_analyzer_fingerprint(structured: dict[str, Any]) -> str:
    try:
        body = json.dumps({
            'prompt_contract_version': WEEKLY_ANALYZER_PROMPT_CONTRACT_VERSION,
            'structured': structured,
        }, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        body = f'{WEEKLY_ANALYZER_PROMPT_CONTRACT_VERSION}:{structured}'
    return hashlib.sha256(body.encode('utf-8', errors='replace')).hexdigest()


def _weekly_analyzer_cached_sections(group_id: str, week_id: str, fingerprint: str) -> dict[str, dict[str, Any]]:
    status = _read_generation_status(group_id, week_id)
    if not isinstance(status, dict) or str(status.get('analyzer_fingerprint') or '') != fingerprint:
        return {}
    cached = status.get('analyzer_sections')
    if not isinstance(cached, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for section, value in cached.items():
        if not isinstance(value, dict):
            continue
        parsed = value.get('parsed') if isinstance(value.get('parsed'), dict) else {}
        contract_error = _weekly_analyzer_section_contract_error(str(section), parsed) if parsed else str(value.get('contract_error') or section)
        if bool(value.get('ok')) and parsed and not contract_error:
            out[str(section)] = {
                'ok': True,
                'reply': str(value.get('reply') or ''),
                'parsed': parsed,
                'raw': {'cached': True},
                'contract_error': '',
            }
    return out


def _write_weekly_analyzer_section_status(
    group_id: str,
    week_id: str,
    *,
    fingerprint: str,
    section: str,
    result: dict[str, Any],
) -> None:
    status = _read_generation_status(group_id, week_id)
    if not isinstance(status, dict):
        status = {}
    sections = status.get('analyzer_sections') if isinstance(status.get('analyzer_sections'), dict) else {}
    parsed = result.get('parsed') if isinstance(result.get('parsed'), dict) else {}
    sections[section] = {
        'ok': bool(result.get('ok')),
        'reply': str(result.get('reply') or ''),
        'parsed': parsed,
        'contract_error': str(result.get('contract_error') or ''),
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }
    status.update({
        'group_id': _normalized_group_id(group_id),
        'week_id': week_id,
        'analyzer_fingerprint': fingerprint,
        'analyzer_sections': sections,
        'analyzer_last_section': section,
    })
    _write_generation_status(group_id, week_id, status)
    _log('weekly_report_analyzer_section_cached', {
        'week_id': week_id,
        'group_id': _normalized_group_id(group_id),
        'section': section,
        'ok': bool(result.get('ok')),
    })


def _weekly_analyzer_status_fields(status: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    sections = status.get('analyzer_sections') if isinstance(status.get('analyzer_sections'), dict) else None
    if sections is not None:
        fields['analyzer_sections'] = sections
    fingerprint = str(status.get('analyzer_fingerprint') or '').strip()
    if fingerprint:
        fields['analyzer_fingerprint'] = fingerprint
    last_section = str(status.get('analyzer_last_section') or '').strip()
    if last_section:
        fields['analyzer_last_section'] = last_section
    return fields


def _preserve_weekly_analyzer_status_fields(group_id: str, week_id: str, status: dict[str, Any]) -> dict[str, Any]:
    current = _read_generation_status(group_id, week_id)
    if isinstance(current, dict):
        preserved = _weekly_analyzer_status_fields(current)
        for key, value in preserved.items():
            status.setdefault(key, value)
    return status


def _compose_weekly_dynamic_content_from_analyzer_sections(
    *,
    week_id: str,
    report_title: str,
    structured: dict[str, Any],
    section_results: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    topics = _weekly_section_list(section_results, 'topics', 'topics')
    high_energy_quotes = _weekly_section_list(section_results, 'high_energy_quotes', 'high_energy_quotes')
    member_portraits = _weekly_section_list(section_results, 'member_portraits', 'member_portraits')
    quality_parsed = section_results.get('chat_quality_review', {}).get('parsed')
    quality_review = quality_parsed.get('chat_quality_review') if isinstance(quality_parsed, dict) and isinstance(quality_parsed.get('chat_quality_review'), dict) else {}
    illustration_parsed = section_results.get('alyx_illustration', {}).get('parsed')
    illustration = illustration_parsed.get('alyx_illustration') if isinstance(illustration_parsed, dict) and isinstance(illustration_parsed.get('alyx_illustration'), dict) else {}
    summary = ''
    if isinstance(quality_parsed, dict):
        summary = _weekly_clean_text(quality_parsed.get('summary') or '', max_chars=180)
    if not summary:
        topic_summary = section_results.get('topics', {}).get('parsed')
        if isinstance(topic_summary, dict):
            summary = _weekly_clean_text(topic_summary.get('summary') or '', max_chars=180)
    content = {
        'schema_version': 'weekly_report_content_v1',
        'week_id': week_id,
        'title': report_title.replace('放送中~', ''),
        'summary': summary,
        'subgroups': _weekly_list_of_dicts(structured.get('subgroups')),
        'topics': topics,
        'member_portraits': member_portraits,
        'high_energy_quotes': high_energy_quotes,
        'chat_quality_review': quality_review,
        'alyx_illustration': illustration,
        'report_text': quality_review.get('summary') if isinstance(quality_review, dict) else summary,
        'confidence': max(
            [
                _weekly_float((result.get('parsed') or {}).get('confidence'), 0.0)
                for result in section_results.values()
                if isinstance(result.get('parsed'), dict)
            ] or [0.0]
        ),
        'reason': 'composed from isolated weekly analyzer sections',
    }
    return _normalize_weekly_dynamic_content(content, structured, week_id)


def _request_qqma_weekly_summary(week_id: str, group_id: str, collage_path_value: str) -> dict:
    structured = _structured_weekly_report_payload(week_id, group_id)
    fingerprint = _weekly_analyzer_fingerprint(structured)
    memory_window = structured.get('group_memory_retrieval_request') if isinstance(structured.get('group_memory_retrieval_request'), dict) else {}
    report_title = _weekly_report_broadcast_title(week_id)
    contribution_rule_text = _contribution_reward_rule_text()
    base_context = _weekly_qqma_analyzer_base_context(
        structured=structured,
        memory_window=memory_window,
        report_title=report_title,
        contribution_rule_text=contribution_rule_text,
    )
    section_results: dict[str, dict[str, Any]] = _weekly_analyzer_cached_sections(group_id, week_id, fingerprint)
    for section in WEEKLY_ANALYZER_SECTION_ORDER:
        if section in section_results:
            _log('weekly_report_analyzer_section_cache_hit', {
                'week_id': week_id,
                'group_id': _normalized_group_id(group_id),
                'section': section,
            })
            continue
        section_results[section] = _request_qqma_weekly_analyzer_section(
            section=section,
            week_id=week_id,
            group_id=group_id,
            structured=structured,
            memory_window=memory_window,
            base_context=base_context,
            previous_sections=section_results,
        )
        _write_weekly_analyzer_section_status(
            group_id,
            week_id,
            fingerprint=fingerprint,
            section=section,
            result=section_results[section],
        )
    failed_required_sections = [
        error
        for section in WEEKLY_REQUIRED_ANALYZER_SECTIONS
        for error in [_weekly_required_analyzer_section_error(section_results, section)]
        if error
    ]
    if failed_required_sections:
        _log('weekly_report_analyzer_required_sections_failed', {
            'week_id': week_id,
            'group_id': _normalized_group_id(group_id),
            'failed_sections': failed_required_sections,
        })
        return {
            'ok': False,
            'reply': '',
            'summary_text': '',
            'raw': {'section_results': section_results, 'failed_required_sections': failed_required_sections},
            'structured': structured,
        }
    content = _compose_weekly_dynamic_content_from_analyzer_sections(
        week_id=week_id,
        report_title=report_title,
        structured=structured,
        section_results=section_results,
    )
    reply = json.dumps(content, ensure_ascii=False)
    summary_text = _ensure_weekly_report_broadcast_title(_qqma_weekly_summary_text(reply), week_id)
    return {
        'ok': True,
        'reply': reply,
        'summary_text': summary_text,
        'raw': {'section_results': section_results},
        'structured': structured,
    }


def _short_error_text(value: Any) -> str:
    if isinstance(value, dict):
        if str(value.get('raw', '') or value.get('error', '')).strip():
            txt = str(value.get('raw', '') or value.get('error', '')).strip()
            return txt[:80]
        if value.get('message'):
            return str(value.get('message'))[:80]
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value or '')
    for needle in ['timed out', 'timeout', 'ENOENT', 'forbidden', 'failed', 'error', 'unsupported']:
        if needle in text:
            return needle
    return (text[:80] or 'unknown')


def _generation_status_file(group_id: str, week_id: str) -> Path:
    return GEN_STATUS_PATH / _normalized_group_id(group_id) / week_id / 'generation_status.json'


def _parse_iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value or ''))
    except Exception:
        return None


def _write_generation_status(group_id: str, week_id: str, payload: dict[str, Any]) -> None:
    path = _generation_status_file(group_id, week_id)
    _save_json(path, payload)
    _log('weekly_report_generation_status_written', {
        'group_id': _normalized_group_id(group_id),
        'week_id': week_id,
        'status': str(payload.get('status') or ''),
    })


def _read_generation_status(group_id: str, week_id: str) -> dict[str, Any]:
    return _load_json(_generation_status_file(group_id, week_id), {}) if True else {}


def repair_interrupted_generation_statuses_on_startup() -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    repaired: list[dict[str, str]] = []
    if not GEN_STATUS_PATH.exists():
        return {'ok': True, 'repaired_count': 0, 'items': []}
    for path in sorted(GEN_STATUS_PATH.glob('*/**/generation_status.json')):
        status = _load_json(path, {})
        if not isinstance(status, dict) or str(status.get('status') or '') != 'running':
            continue
        try:
            week_id = str(status.get('week_id') or path.parent.name).strip()
            group_id = _normalized_group_id(str(status.get('group_id') or path.parent.parent.name))
            updated = dict(status)
            updated.update({
                'group_id': group_id,
                'week_id': week_id,
                'status': 'failed',
                'finished_at': now,
                'message': 'weekly generation was interrupted by service restart',
                'error': 'service_restarted_during_generation',
                'error_type': 'service_restarted_during_generation',
                'image_send_status': 'interrupted_before_send',
            })
            updated.setdefault('requested_by', '')
            updated.setdefault('started_at', '')
            updated.setdefault('result_summary', '')
            updated.setdefault('output_files', [])
            _write_generation_status(group_id, week_id, updated)
            repaired.append({'group_id': group_id, 'week_id': week_id})
        except Exception as exc:
            _log('weekly_report_generation_startup_repair_failed', {
                'path': str(path),
                'error': str(exc)[:240],
            })
    result = {'ok': True, 'repaired_count': len(repaired), 'items': repaired}
    _log('weekly_report_generation_startup_repair_finished', result)
    return result


def _collect_weekly_output_images(group_id: str, week_id: str, result: dict[str, Any] | None = None, *, include_existing: bool = True) -> list[str]:
    out: list[str] = []
    r = result or {}
    dynamic_report = str(r.get('dynamic_report_path') or '').strip()
    if dynamic_report:
        out.append(dynamic_report)
    collage = str(r.get('collage_path') or '').strip()
    if collage:
        out.append(collage)
    if include_existing:
        status = _read_generation_status(group_id, week_id)
        if isinstance(status, dict):
            for x in list(status.get('output_files', []) or []):
                p = str(x or '').strip()
                if p:
                    out.append(p)
        wd = week_dir(week_id, group_id)
        if wd.exists():
            for name in ('weekly_report_collage.jpg', 'weekly_report_collage.png'):
                p = wd / name
                if p.exists():
                    out.append(str(p))
            for pat in ('*collage*.jpg', '*collage*.png', '*weekly_report*.jpg', '*weekly_report*.png'):
                for p in wd.glob(pat):
                    out.append(str(p))
            for ext in ('*.png', '*.jpg', '*.jpeg', '*.webp'):
                for p in wd.glob(ext):
                    out.append(str(p))
            for ext in ('*.png', '*.jpg', '*.jpeg', '*.webp'):
                for p in (wd / 'images').glob(ext):
                    out.append(str(p))
    uniq: list[str] = []
    for p in out:
        if p and p not in uniq:
            uniq.append(p)
    valid = [p for p in uniq if Path(p).exists() and Path(p).suffix.lower() in ALLOWED_IMAGE_EXTS]
    _log('weekly_report_output_files_collected', {
        'group_id': _normalized_group_id(group_id),
        'week_id': week_id,
        'output_file_count': len(valid),
        'output_files': [Path(x).name for x in valid[:10]],
        'include_existing': include_existing,
    })
    return valid


def _is_source_image_path(path: str) -> bool:
    p = str(path or '').replace('\\', '/').lower()
    return any(seg in p for seg in ['/uploads/', '/recovered/', '/raw/', '/debug/', '/ocr_debug/', '/processed/', '/images/'])


def _is_final_report_name(path: str) -> bool:
    name = Path(str(path or '')).name.lower()
    return name in {'final_report.jpg', 'final_report.png'}


def _is_current_week_final_report(path: str, group_id: str, week_id: str) -> bool:
    p = Path(str(path or '')).resolve()
    if not _is_final_report_name(str(p)) or not p.exists() or p.suffix.lower() not in ALLOWED_IMAGE_EXTS:
        return False
    try:
        return p.parent == week_dir(week_id, group_id).resolve()
    except Exception:
        return False


def _select_final_report_image(group_id: str, week_id: str, output_files: list[str], *, include_existing: bool = False) -> tuple[str, list[str]]:
    candidates: list[Path] = []
    filtered_out: list[str] = []
    for p in list(output_files or []):
        s = str(p or '').strip()
        if not s:
            continue
        if _is_source_image_path(s):
            filtered_out.append(s)
            continue
        if _is_current_week_final_report(s, group_id, week_id):
            candidates.append(Path(s))
    wd = week_dir(week_id, group_id)
    if include_existing and wd.exists():
        for name in ('final_report.jpg', 'final_report.png'):
            p = wd / name
            if _is_current_week_final_report(str(p), group_id, week_id):
                candidates.append(p)
    uniq: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        k = str(p.resolve())
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    def candidate_sort_key(path: Path) -> tuple[int, float]:
        name = path.name.lower()
        priority = 1 if name.startswith('final_report') else 0
        return (priority, path.stat().st_mtime if path.exists() else 0)
    uniq.sort(key=candidate_sort_key, reverse=True)
    final_path = str(uniq[0]) if uniq else ''
    _log('weekly_report_source_images_filtered_out', {
        'group_id': _normalized_group_id(group_id),
        'week_id': week_id,
        'source_images_filtered_count': len(filtered_out),
        'source_preview': [Path(x).name for x in filtered_out[:10]],
    })
    _log('weekly_report_final_report_selected', {
        'group_id': _normalized_group_id(group_id),
        'week_id': week_id,
        'final_image_path': final_path,
        'candidate_count': len(uniq),
        'include_existing': include_existing,
    })
    return final_path, filtered_out


def _image_send_ref(image_path: str) -> str:
    base = str(os.getenv('QQAGENT_OUTBOUND_IMAGE_BASE_URL', '') or '').strip().rstrip('/')
    p = Path(str(image_path or '')).resolve()
    if base:
        try:
            rel = p.relative_to(STATE_BASE).as_posix()
            url = f"{base}/weekly_reports/{rel}"
            _log('weekly_report_image_path_to_url_converted', {'image_path': str(p), 'image_url': url})
            return url
        except Exception:
            pass
    ref = f'file://{p}'
    _log('weekly_report_image_path_to_url_converted', {'image_path': str(p), 'image_url': ref})
    return ref


def _weekly_send_confirmed(result: dict[str, Any] | None) -> bool:
    if not isinstance(result, dict) or not bool(result.get('success')):
        return False
    if bool(result.get('delivery_status_unknown')) or str(result.get('delivery_status') or '').strip() == 'unknown':
        return False
    return True


def _send_weekly_images(group_id: str, week_id: str, requested_by: str, output_files: list[str], *, summary_text: str = '') -> tuple[bool, str]:
    if not output_files:
        _log('weekly_report_no_image_outputs_found', {'group_id': _normalized_group_id(group_id), 'week_id': week_id})
        return False, 'no_image_outputs'
    final_image_path, filtered_out = _select_final_report_image(group_id, week_id, output_files)
    if not final_image_path:
        _log('weekly_report_unexpected_source_image_send_blocked', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'reason': 'no_final_report', 'filtered_count': len(filtered_out)})
        return False, 'no_final_report'
    path = Path(final_image_path)
    ref = _image_send_ref(str(path))
    payload_type = 'url' if str(ref).startswith('http') else ('file' if str(ref).startswith('file://') else 'segment')
    _seg_preview, _seg_meta = build_image_segment(str(ref), source='weekly_report_generate_image', log_event='outbound_image_segment_normalized')
    _log('weekly_report_single_image_payload_preview', {
        'source': 'weekly_report_generate_image',
        'group_id': _normalized_group_id(group_id),
        'week_id': week_id,
        'image_path': str(path),
        'image_exists': path.exists(),
        'file_size': int(path.stat().st_size if path.exists() else 0),
        'image_payload_type': str(_seg_meta.get('image_payload_type') or payload_type),
        'image_payload_preview': str(_seg_meta.get('image_payload_preview') or '')[:80],
        'message_segment_count': 1,
    })
    mixed_ok = False
    if str(summary_text or '').strip():
        _log('weekly_report_mixed_final_send_started', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'final_image_path': str(path), 'source_images_filtered_count': len(filtered_out)})
        _mix_seg_preview, _mix_seg_meta = build_image_segment(str(ref), source='weekly_report_generate_mixed_final', log_event='outbound_mixed_image_segment_normalized')
        _log('weekly_report_mixed_image_payload_preview', {
            'source': 'weekly_report_generate_mixed_final',
            'group_id': _normalized_group_id(group_id),
            'week_id': week_id,
            'image_path': str(path),
            'image_exists': path.exists(),
            'file_size': int(path.stat().st_size if path.exists() else 0),
            'image_payload_type': str(_mix_seg_meta.get('image_payload_type') or ''),
            'image_payload_preview': str(_mix_seg_meta.get('image_payload_preview') or '')[:80],
            'message_segment_count': 2,
        })
        mixed_res = send_group_mixed_text_image(_normalized_group_id(group_id), str(summary_text).strip(), str(ref), source='weekly_report_generate_mixed_final', context={'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'requested_by': str(requested_by or '')})
        if bool(mixed_res.get('delivery_status_unknown')) or str(mixed_res.get('delivery_status') or '').strip() == 'unknown':
            _log('weekly_report_mixed_final_send_unknown', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'final_image_path': str(path), 'error': _short_error_text(mixed_res), 'mixed_success': False})
            return False, 'delivery_unknown'
        mixed_ok = _weekly_send_confirmed(mixed_res)
        if mixed_ok:
            _log('weekly_report_mixed_final_send_success', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'final_image_path': str(path), 'mixed_success': True, 'degraded': False, 'sent_images_count': 1})
            return True, ''
        _log('weekly_report_mixed_final_send_failed', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'final_image_path': str(path), 'error': _short_error_text(mixed_res), 'mixed_success': False})
    if str(summary_text or '').strip():
        send_group_text(_normalized_group_id(group_id), str(summary_text).strip(), source='weekly_report_generate_finished', context={'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'requested_by': str(requested_by or '')})
    _log('weekly_report_mixed_degraded_to_two_messages', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'mixed_success': mixed_ok, 'degraded': True})
    _log('weekly_report_image_send_started', {
        'group_id': _normalized_group_id(group_id),
        'week_id': week_id,
        'image_path': str(path),
        'exists': path.exists(),
        'file_size': int(path.stat().st_size if path.exists() else 0),
        'converted_payload_type': payload_type,
    })
    res = send_group_image(_normalized_group_id(group_id), ref, source='weekly_report_generate_image', context={'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'requested_by': str(requested_by or '')})
    success = _weekly_send_confirmed(res)
    if success:
        _log('weekly_report_image_send_success', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'image_path': str(path), 'image_url': ref, 'converted_payload_type': payload_type, 'send_success': True, 'retcode': res.get('retcode'), 'sent_images_count': 1})
        return True, ''
    last_err = _short_error_text(res)
    _log('weekly_report_image_send_failed', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'image_path': str(path), 'image_url': ref, 'converted_payload_type': payload_type, 'send_success': False, 'retcode': res.get('retcode'), 'error': last_err, 'sent_images_count': 0})
    return False, last_err


def _resend_weekly_report_long_image(group_id: str, requested_by: str) -> tuple[bool, str]:
    wid = current_week_id()
    _log('weekly_report_resend_image_requested', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
    output_files = _collect_weekly_output_images(group_id, wid, None)
    if not output_files:
        _log('weekly_report_resend_image_not_found', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
        return False, 'not_found'
    final_image_path, filtered_out = _select_final_report_image(group_id, wid, output_files)
    if not final_image_path:
        _log('weekly_report_resend_image_not_found', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
        return False, 'not_found'
    _log('weekly_report_resend_image_found', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or ''), 'count': 1, 'final_image_path': final_image_path, 'filtered_source_count': len(filtered_out)})
    ok, err = _send_weekly_images(group_id, wid, requested_by, [final_image_path])
    if ok:
        _log('weekly_report_resend_image_sent', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
        return True, ''
    _log('weekly_report_resend_image_failed', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or ''), 'error': err})
    return False, err or 'send_failed'


def _has_weekly_generation_material(group_id: str, week_id: str) -> tuple[bool, dict[str, Any]]:
    resolved = _resolve_pending_images(week_id, group_id, force_revalidate=False)
    items = list(resolved.get('items', []) or [])
    usable = [item for item in items if _valid_submission(item) and str(item.get('image_path', '') or '') and Path(str(item.get('image_path'))).exists()]
    return bool(usable), {
        'item_count': len(items),
        'usable_count': len(usable),
        'pending_download_count': int(resolved.get('pending_download_count', 0) or 0),
    }


def _start_async_generation(group_id: str, requested_by: str, trigger_reason: str, *, allow_regenerate: bool = True) -> tuple[bool, str]:
    wid = current_week_id()
    key = f'{_normalized_group_id(group_id)}:{wid}'
    now = datetime.now(timezone.utc)
    with ASYNC_GEN_LOCK:
        status = _read_generation_status(group_id, wid)
        if isinstance(status, dict) and str(status.get('status') or '') == 'running':
            started_at = _parse_iso(str(status.get('started_at') or ''))
            active_thread = ASYNC_GEN_THREADS.get(key)
            if active_thread is not None and active_thread.is_alive() and started_at and (now - started_at).total_seconds() <= 20 * 60:
                _log('weekly_report_generate_already_running', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                return False, 'already_running'
            _log('weekly_report_generation_stale_lock', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})

        has_material, material_state = _has_weekly_generation_material(group_id, wid)
        if not has_material:
            _write_generation_status(group_id, wid, {
                'group_id': _normalized_group_id(group_id),
                'week_id': wid,
                'status': 'blocked_no_images',
                'requested_by': str(requested_by or ''),
                'started_at': '',
                'finished_at': now.isoformat(),
                'message': '',
                'result_summary': '',
                'output_files': [],
                'error': 'no_image_outputs',
                'error_type': 'business_no_image_outputs',
                'image_send_status': 'no_outputs',
            })
            _log('weekly_report_generation_blocked_no_images_preflight', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or ''), **material_state})
            return False, 'no_image_outputs'

        running_status = {
            'group_id': _normalized_group_id(group_id),
            'week_id': wid,
            'status': 'running',
            'requested_by': str(requested_by or ''),
            'started_at': now.isoformat(),
            'finished_at': '',
            'message': '',
            'result_summary': '',
            'output_files': [],
            'error': '',
        }
        if isinstance(status, dict):
            running_status.update(_weekly_analyzer_status_fields(status))
        _write_generation_status(group_id, wid, running_status)

        def _runner() -> None:
            started = time.time()
            _log('weekly_report_generate_background_started', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
            try:
                result = run_weekly_report_job(group_id=group_id, dry_run=False, trigger_reason=trigger_reason, trigger_user_id=str(requested_by or ''), allow_regenerate=allow_regenerate)
                collage_ok = bool(result.get('collage_generated'))
                summary = f"有效汇报：{result.get('collage_input_count', 0)}，未下载：{result.get('pending_download_count', 0)}，无效：{result.get('rejected_invalid_image_count', 0)}"
                output_files = _collect_weekly_output_images(group_id, wid, result, include_existing=False)
                if output_files:
                    s = _read_generation_status(group_id, wid)
                    if isinstance(s, dict):
                        s['output_files'] = output_files
                        _write_generation_status(group_id, wid, s)
                    _log('weekly_report_long_image_generated', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'long_image_generated': True, 'image_files_found': [Path(x).name for x in output_files[:10]], 'expected_output_dir': str(week_dir(wid, group_id))})
                else:
                    _log('weekly_report_long_image_generated', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'long_image_generated': False, 'image_files_found': [], 'expected_output_dir': str(week_dir(wid, group_id))})
                qqma_text = str(result.get('qqma_summary_text') or '').strip()
                final_report_text = qqma_text or f"本周汇报已生成完成喵。\n{summary}"
                summary_text = _with_weekly_followup_prompt(final_report_text)
                if bool(result.get('qqma_summary_ok')):
                    image_ok, image_err = _send_weekly_images(group_id, wid, requested_by, output_files, summary_text=summary_text)
                else:
                    image_ok, image_err = False, 'qqma_summary_failed'
                    _log('weekly_report_image_send_skipped_summary_failed', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                result['explicit_image_sent'] = bool(image_ok)
                result['image_send_success'] = bool(image_ok)
                result['image_sent'] = bool(image_ok)
                if image_ok:
                    send_group_text(_normalized_group_id(group_id), "本周汇报发送完成喵。", source='weekly_report_generate_finished', context={'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                else:
                    if str(image_err or '') == 'qqma_summary_failed':
                        send_group_text(_normalized_group_id(group_id), "本周汇报内容生成失败喵。核心栏目没有通过验收，已停止发送旧长图；请稍后重新生成。", source='weekly_report_generate_failed', context={'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                    elif str(image_err or '') == 'no_image_outputs':
                        _log('weekly_report_no_image_outputs', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                        _log('weekly_report_generation_blocked_no_images', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                        send_group_text(_normalized_group_id(group_id), "本周还没有可用于生成长图的汇报截图喵。请先上传分团截图，或发送“查看本周汇报状态”确认当前状态。", source='weekly_report_generate_blocked_no_images', context={'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                    else:
                        send_group_text(_normalized_group_id(group_id), "本周汇报文字版已生成，但长图发送失败喵。\n你可以稍后发送：重发本周汇报长图", source='weekly_report_generate_failed', context={'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                final_ok = bool(collage_ok) and bool(result.get('qqma_summary_ok')) and bool(image_ok)
                business_no_images = (str(image_err or '') == 'no_image_outputs')
                summary_failed = (str(image_err or '') == 'qqma_summary_failed')
                final_status = _preserve_weekly_analyzer_status_fields(group_id, wid, {
                    'group_id': _normalized_group_id(group_id),
                    'week_id': wid,
                    'status': 'success' if final_ok else ('blocked_no_images' if business_no_images else 'failed'),
                    'requested_by': str(requested_by or ''),
                    'started_at': now.isoformat(),
                    'finished_at': datetime.now(timezone.utc).isoformat(),
                    'message': '',
                    'result_summary': summary,
                    'summary_text': summary_text,
                    'final_report_text': final_report_text,
                    'output_files': output_files,
                    'dynamic_content_path': str(result.get('dynamic_content_path') or ''),
                    'error': _short_error_text(image_err or result.get('image_send_error') or ''),
                    'error_type': 'business_no_image_outputs' if business_no_images else ('qqma_summary_failed' if summary_failed else ('send_failed' if not final_ok else '')),
                    'mixed_text_sent': bool(result.get('mixed_text_sent', False)),
                    'mixed_image_attempted': bool(result.get('mixed_image_attempted', False)),
                    'explicit_image_sent': bool(image_ok),
                    'image_send_status': 'success' if image_ok else ('no_outputs' if business_no_images else ('skipped_summary_failed' if summary_failed else 'failed')),
                })
                _write_generation_status(group_id, wid, final_status)
                if final_ok:
                    meta_path = metadata_path(wid, _normalized_group_id(group_id))
                    meta = _ensure_metadata_shape(_load_json(meta_path, {}), wid, _normalized_group_id(group_id))
                    final_image_path, _ = _select_final_report_image(group_id, wid, output_files)
                    meta['finalized_at'] = datetime.now(timezone.utc).isoformat()
                    meta['finalized_by'] = str(requested_by or trigger_reason or 'system')
                    meta['final_report_text'] = final_report_text
                    meta['final_image_path'] = final_image_path
                    meta['dynamic_content_path'] = str(result.get('dynamic_content_path') or '')
                    meta['followup_commands'] = ['转发到主群', '结算本周功勋奖励']
                    _save_json(meta_path, meta)
                    _log('weekly_report_finalized', {'week_id': wid, 'group_id': _normalized_group_id(group_id), 'trigger_reason': trigger_reason, 'trigger_user_id': str(requested_by or '')})
                    _log('weekly_report_generate_background_success', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or ''), 'elapsed_ms': int((time.time()-started)*1000)})
                    _log('weekly_report_generate_result_sent', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or ''), 'status': 'success'})
                else:
                    err = _short_error_text(image_err or result.get('image_send_error') or result)
                    _log('weekly_report_generate_background_failed', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or ''), 'elapsed_ms': int((time.time()-started)*1000), 'error': err})
                    _log('weekly_report_generate_result_sent', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or ''), 'status': 'blocked_no_images' if business_no_images else 'failed'})
            except Exception as exc:
                err = _short_error_text(exc)
                failed_status = _preserve_weekly_analyzer_status_fields(group_id, wid, {
                    'group_id': _normalized_group_id(group_id), 'week_id': wid, 'status': 'failed', 'requested_by': str(requested_by or ''),
                    'started_at': now.isoformat(), 'finished_at': datetime.now(timezone.utc).isoformat(), 'message': '', 'result_summary': '', 'output_files': [], 'error': err,
                })
                _write_generation_status(group_id, wid, failed_status)
                _log('weekly_report_generate_background_failed', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or ''), 'elapsed_ms': int((time.time()-started)*1000), 'error': err})
                send_group_text(_normalized_group_id(group_id), f"本周汇报生成失败喵。\n原因：{err}\n你可以先发送“查看本周汇报状态”确认截图状态，再重新发送“生成本周汇报”。", source='weekly_report_generate_failed', context={'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
            finally:
                with ASYNC_GEN_LOCK:
                    ASYNC_GEN_THREADS.pop(key, None)

        t = threading.Thread(target=_runner, daemon=True, name=f'weekly-gen-{key}')
        ASYNC_GEN_THREADS[key] = t
        t.start()
    return True, 'started'


def run_weekly_report_job(week_id: str | None = None, dry_run: bool = False, group_id: str | None = None, trigger_reason: str = 'manual', trigger_user_id: str = '', allow_regenerate: bool = False) -> dict:
    job_started = time.time()
    target_group_id = _normalized_group_id(group_id)
    if not _is_report_group(target_group_id):
        target_group_id = _weekly_target_group_id()
    wid = week_id or current_week_id()
    job_lock = _lock_for(JOB_LOCKS, f'{target_group_id}:{wid}')
    _log('weekly_job_lock_acquired', {'group_id': target_group_id, 'week_id': wid})
    with job_lock:
        resolved = _resolve_pending_images(wid, target_group_id)
        resolve_elapsed_ms = int(resolved.get('resolve_elapsed_ms', 0) or 0)
        collage_inputs = [
            x for x in _latest_valid_submissions_by_subgroup(list(resolved.get('items', []) or [])).values()
            if str(x.get('image_path', '') or '') and Path(str(x.get('image_path'))).exists()
        ]
        collage_started = time.time()
        ok, collage = _make_collage(wid, target_group_id, resolved_items=list(resolved.get('items', []) or []), pending_download_count=int(resolved.get('pending_download_count', 0) or 0))
        collage_elapsed_ms = int((time.time() - collage_started) * 1000)
        status_started = time.time()
        summary = _status_text(wid, target_group_id, resolved_items=list(resolved.get('items', []) or []), pending_download_count=int(resolved.get('pending_download_count', 0) or 0))
        status_elapsed_ms = int((time.time() - status_started) * 1000)
        invalid_count = sum(1 for x in list(resolved.get('items', []) or []) if str(x.get('subgroup', 'unknown') or 'unknown') != 'unknown' and not _valid_submission(x))
        meta_path = metadata_path(wid, target_group_id)
        metadata = _ensure_metadata_shape(_load_json(meta_path, {}), wid, target_group_id)
        result = {
            'week_id': wid,
            'summary': summary,
            'summary_text': summary,
            'summary_sent': False,
            'collage_generated': ok,
            'collage_path': collage if ok else '',
            'image_outbound_supported': True,
            'text_sent': False,
            'image_sent': False,
            'mixed_text_sent': False,
            'mixed_image_attempted': False,
            'explicit_image_sent': False,
            'image_send_success': False,
            'image_send_error': '',
            'dry_run': dry_run,
            'trigger_reason': str(trigger_reason or 'manual'),
            'trigger_user_id': str(trigger_user_id or ''),
            'already_finalized': bool(str(metadata.get('finalized_at', '') or '').strip()) and not dry_run,
            'collage_input_count': len(collage_inputs),
            'pending_download_count': int(resolved.get('pending_download_count', 0) or 0),
            'rejected_invalid_image_count': invalid_count,
            'file_id_download_supported': False,
            'job_total_elapsed_ms': 0,
            'resolve_elapsed_ms': resolve_elapsed_ms,
            'validation_rerun_count': int(resolved.get('validation_rerun_count', 0) or 0),
            'validation_cache_hit_count': int(resolved.get('validation_cache_hit_count', 0) or 0),
            'collage_elapsed_ms': collage_elapsed_ms,
            'status_elapsed_ms': status_elapsed_ms,
            'qqma_weekly_summary_elapsed_ms': 0,
        }
        if dry_run:
            result['job_total_elapsed_ms'] = int((time.time() - job_started) * 1000)
            return result
        if result['already_finalized'] and not allow_regenerate:
            _log('weekly_report_job_skipped_already_finalized', {'week_id': wid, 'group_id': target_group_id, 'trigger_reason': result['trigger_reason']})
            result['job_total_elapsed_ms'] = int((time.time() - job_started) * 1000)
            return result
        delivery_channel, delivery_target = _weekly_delivery_target()
        result['delivery_channel'] = delivery_channel
        result['delivery_target'] = delivery_target
        if not ok:
            result['job_total_elapsed_ms'] = int((time.time() - job_started) * 1000)
            return result
        qqma_started = time.time()
        summary_result = _request_qqma_weekly_summary(wid, target_group_id, collage)
        result['qqma_weekly_summary_elapsed_ms'] = int((time.time() - qqma_started) * 1000)
        result['qqma_summary_ok'] = bool(summary_result.get('ok', False))
        result['qqma_summary_reply'] = str(summary_result.get('reply', '') or '')
        result['qqma_summary_text'] = str(summary_result.get('summary_text', '') or '')
        result['qqma_summary_structured'] = summary_result.get('structured') if isinstance(summary_result.get('structured'), dict) else {}
        result['dynamic_report_path'] = ''
        if result['qqma_summary_ok']:
            try:
                final_report_path = _render_weekly_dynamic_report(
                    wid,
                    target_group_id,
                    str(summary_result.get('reply') or ''),
                    result['qqma_summary_structured'],
                    collage,
                )
                result['dynamic_report_path'] = final_report_path
                content_path = week_dir(wid, target_group_id) / 'final_report.content.json'
                result['dynamic_content_path'] = str(content_path) if content_path.exists() else ''
            except Exception as exc:
                _log('weekly_report_dynamic_renderer_failed', {'week_id': wid, 'group_id': target_group_id, 'error': str(exc)[:240]})
            result['mixed_text_sent'] = False
            result['mixed_image_attempted'] = False
            _log('weekly_report_mixed_send_delegated_to_async_callback', {'week_id': wid, 'group_id': target_group_id, 'collage_name': Path(collage).name, 'dynamic_report_name': Path(str(result.get('dynamic_report_path') or '')).name})
        else:
            _log('weekly_report_summary_generation_failed', {'week_id': wid, 'group_id': target_group_id})
        if result.get('collage_generated') and result.get('explicit_image_sent') and result.get('qqma_summary_ok'):
            metadata['finalized_at'] = datetime.now(timezone.utc).isoformat()
            metadata['finalized_by'] = str(trigger_user_id or trigger_reason or 'system')
            _save_json(meta_path, metadata)
            _log('weekly_report_finalized', {'week_id': wid, 'group_id': target_group_id, 'trigger_reason': result['trigger_reason'], 'trigger_user_id': result['trigger_user_id']})
        result['job_total_elapsed_ms'] = int((time.time() - job_started) * 1000)
        _log('weekly_job_total_elapsed_ms', {'week_id': wid, 'group_id': target_group_id, 'weekly_job_total_elapsed_ms': result['job_total_elapsed_ms']})
        _log('weekly_report_job_result', {'week_id': wid, 'summary_sent': result['summary_sent'], 'collage_generated': result['collage_generated'], 'image_sent': result['image_sent'], 'qqma_summary_ok': result.get('qqma_summary_ok', False), 'delivery_channel': result.get('delivery_channel', ''), 'delivery_target': result.get('delivery_target', ''), 'pending_download_count': result['pending_download_count'], 'collage_input_count': result['collage_input_count'], 'rejected_invalid_image_count': result['rejected_invalid_image_count'], 'trigger_reason': result['trigger_reason'], 'job_total_elapsed_ms': result['job_total_elapsed_ms'], 'resolve_elapsed_ms': result['resolve_elapsed_ms'], 'validation_rerun_count': result['validation_rerun_count'], 'validation_cache_hit_count': result['validation_cache_hit_count'], 'collage_elapsed_ms': result['collage_elapsed_ms'], 'status_elapsed_ms': result['status_elapsed_ms'], 'qqma_weekly_summary_elapsed_ms': result['qqma_weekly_summary_elapsed_ms']})
        return result


def _parse_manual_correction(text: str) -> dict | None:
    matched = MANUAL_CORRECTION_PATTERN.match(str(text or '').strip())
    if not matched:
        return None
    subgroup_raw = str(matched.group(1) or '').strip()
    field = str(matched.group(2) or '').strip()
    value = str(matched.group(3) or '').strip()
    alias_map = _subgroup_alias_map()
    subgroup = alias_map.get(subgroup_raw.lower()) or alias_map.get(subgroup_raw.replace('-', ' ').lower()) or alias_map.get(subgroup_raw.replace(' ', '-').lower()) or _detect_subgroup_value(subgroup_raw)
    if subgroup == 'unknown':
        return None
    if field == '最高贡献':
        cleaned_name, _ = clean_top_member_name(value)
        if not cleaned_name:
            return None
        return {'subgroup': subgroup, 'field': field, 'name': cleaned_name}
    progress_match = PROGRESS_PATTERN.search(value)
    if field == '进度' and progress_match:
        completed = int(progress_match.group(1))
        return {'subgroup': subgroup, 'field': field, 'detected_progress': f'{completed}/10', 'completed_rewards': completed, 'total_rewards': 10}
    return None


def _apply_manual_correction(ctx: dict, correction: dict) -> str:
    group_id = _normalized_group_id(str(ctx.get('group_id', '') or ''))
    wid = current_week_id()
    meta_path = metadata_path(wid, group_id)
    metadata = _ensure_metadata_shape(_load_json(meta_path, {}), wid, group_id)
    if str(metadata.get('finalized_at', '') or '').strip():
        _log('weekly_manual_correction_rejected_after_finalized', {'group_id': group_id, 'week_id': wid, 'subgroup': str(correction.get('subgroup', '') or ''), 'field': str(correction.get('field', '') or '')})
        return _weekly_report_finalized_reply()
    subgroup = str(correction.get('subgroup', '') or '')
    items = list(metadata.get('items', []) or [])
    matches = [item for item in items if str(item.get('subgroup', '') or '') == subgroup]
    if not matches:
        return f'本周还没有 {subgroup} 的汇报记录喵。'
    target = sorted(matches, key=lambda item: str(item.get('received_at', '') or ''), reverse=True)[0]
    target.setdefault('manual_corrections', {})
    applied_at = datetime.now(timezone.utc).isoformat()
    if correction.get('field') == '最高贡献':
        current_top = _effective_validation(target).get('top_member', {}) if isinstance(_effective_validation(target).get('top_member'), dict) else {}
        target['manual_corrections']['top_member'] = {
            'name': str(correction.get('name', '') or '').strip(),
            'score': str(current_top.get('score', '') or '').strip(),
            'ocr_top_member': dict(current_top) if current_top else None,
            'manual_top_member': {
                'name': str(correction.get('name', '') or '').strip(),
                'score': str(current_top.get('score', '') or '').strip(),
                'confidence': 'high',
            },
            'final_top_member': {
                'name': str(correction.get('name', '') or '').strip(),
                'score': str(current_top.get('score', '') or '').strip(),
                'confidence': 'high',
            },
            'correction_source': 'manual',
            'applied_at': applied_at,
            'applied_by_user_id': str(ctx.get('user_id', '') or ''),
        }
        _save_json(meta_path, metadata)
        _log('weekly_manual_correction_applied', {'group_id': group_id, 'week_id': wid, 'subgroup': subgroup, 'field': 'top_member', 'value': correction.get('name', '')})
        return f'已修正本周 {subgroup} 最高贡献为 {correction.get("name", "")} 喵。'
    completed = int(correction.get('completed_rewards', 0) or 0)
    target['manual_corrections']['progress'] = {
        'detected_progress': str(correction.get('detected_progress', '') or '').strip(),
        'completed_rewards': completed,
        'total_rewards': 10,
        'progress_status': 'completed_all' if completed == 10 else f'progress_{completed}',
        'correction_source': 'manual',
        'applied_at': applied_at,
        'applied_by_user_id': str(ctx.get('user_id', '') or ''),
    }
    _save_json(meta_path, metadata)
    _log('weekly_manual_correction_applied', {'group_id': group_id, 'week_id': wid, 'subgroup': subgroup, 'field': 'progress', 'value': correction.get('detected_progress', '')})
    return f'已修正本周 {subgroup} 进度为 {correction.get("detected_progress", "")} 喵。'


def _latest_weekly_report_payload(group_id: str, week_id: str) -> tuple[str, str, str]:
    gid = _normalized_group_id(group_id)
    meta = _ensure_metadata_shape(_load_json(metadata_path(week_id, gid), {}), week_id, gid)
    report_text = str(meta.get('final_report_text') or '').strip()
    image_path = str(meta.get('final_image_path') or '').strip()
    status = _read_generation_status(gid, week_id)
    if not report_text and isinstance(status, dict):
        report_text = _without_weekly_followup_prompt(str(status.get('final_report_text') or status.get('summary_text') or status.get('result_summary') or '').strip())
    output_files = _collect_weekly_output_images(gid, week_id, None)
    if not image_path or not Path(image_path).exists():
        selected, _ = _select_final_report_image(gid, week_id, output_files)
        image_path = selected
    finalized_at = str(meta.get('finalized_at') or '').strip()
    if not finalized_at and report_text and image_path and Path(image_path).exists():
        finalized_at = str(meta.get('reopened_at') or meta.get('updated_at') or meta.get('generated_at') or '').strip() or 'materialized'
    return report_text, image_path, finalized_at


def _forward_weekly_report_to_main_group(group_id: str, requested_by: str) -> tuple[bool, str]:
    wid = current_week_id()
    source_group_id = _normalized_group_id(group_id)
    main_group_id = _weekly_main_group_id()
    if not main_group_id:
        return False, 'missing_main_group'
    album_id, album_name = _weekly_main_group_album()
    if not album_id:
        return False, 'missing_main_group_album'
    _report_text, image_path, finalized_at = _latest_weekly_report_payload(source_group_id, wid)
    if not finalized_at:
        return False, 'not_finalized'
    if not image_path or not Path(image_path).exists():
        return False, 'missing_long_image'
    _log('weekly_report_forward_to_main_requested', {
        'source_group_id': source_group_id,
        'main_group_id': main_group_id,
        'album_id': album_id,
        'album_name': album_name,
        'week_id': wid,
        'requested_by': str(requested_by or ''),
        'image_path': image_path,
    })
    upload_res = get_napcat_client().upload_image_to_qun_album(main_group_id, album_id, album_name, image_path)
    if bool(upload_res.get('ok')):
        _log('weekly_report_upload_to_main_album_success', {
            'source_group_id': source_group_id,
            'main_group_id': main_group_id,
            'album_id': album_id,
            'album_name': album_name,
            'week_id': wid,
            'requested_by': str(requested_by or ''),
            'image_path': image_path,
        })
        return True, main_group_id
    err = _short_error_text(upload_res)
    _log('weekly_report_upload_to_main_album_failed', {
        'source_group_id': source_group_id,
        'main_group_id': main_group_id,
        'album_id': album_id,
        'album_name': album_name,
        'week_id': wid,
        'requested_by': str(requested_by or ''),
        'image_path': image_path,
        'error': err,
    })
    return False, err or 'album_upload_failed'


def _weekly_valid_settlement_submissions(week_id: str, group_id: str) -> list[dict[str, Any]]:
    meta = _ensure_metadata_shape(_load_json(metadata_path(week_id, group_id), {}), week_id, group_id)
    rows: list[dict[str, Any]] = []
    for item in _latest_valid_submissions_by_subgroup(list(meta.get('items', []) or [])).values():
        if not isinstance(item, dict) or not _valid_submission(item):
            continue
        row = dict(item)
        row['image_validation'] = _effective_validation(item)
        rows.append(row)
    return rows


def _settle_current_weekly_merit(group_id: str, requested_by: str) -> tuple[bool, str]:
    wid = current_week_id()
    gid = _normalized_group_id(group_id)
    _, _, finalized_at = _latest_weekly_report_payload(gid, wid)
    if not finalized_at:
        return False, 'not_finalized'
    submissions = _weekly_valid_settlement_submissions(wid, gid)
    if not submissions:
        return False, 'no_valid_submissions'
    try:
        result = settle_weekly_economy(wid, submissions, role_members('leader'), role_members('deputy'))
    except EconomyError as exc:
        _log('weekly_report_merit_settlement_failed', {'group_id': gid, 'week_id': wid, 'requested_by': str(requested_by or ''), 'error': str(exc)[:240]})
        return False, str(exc)
    except Exception as exc:
        _log('weekly_report_merit_settlement_failed', {'group_id': gid, 'week_id': wid, 'requested_by': str(requested_by or ''), 'error_type': exc.__class__.__name__, 'error': str(exc)[:240]})
        return False, str(exc)[:120] or exc.__class__.__name__
    already = bool(result.get('already_settled'))
    production_rows = list(result.get('production_rows') or []) if isinstance(result.get('production_rows'), list) else []
    salary_rows = list(result.get('salary_rows') or []) if isinstance(result.get('salary_rows'), list) else []
    contribution_reward_rows = list(result.get('contribution_reward_rows') or []) if isinstance(result.get('contribution_reward_rows'), list) else []
    production_total = sum(int(x.get('production') or 0) for x in production_rows if isinstance(x, dict))
    tax_total = sum(int(x.get('tax') or 0) for x in production_rows if isinstance(x, dict))
    salary_total = sum(int(x.get('amount') or 0) for x in salary_rows if isinstance(x, dict))
    contribution_reward_total = sum(int(x.get('amount') or 0) for x in contribution_reward_rows if isinstance(x, dict))
    _log('weekly_report_merit_settlement_success', {
        'group_id': gid,
        'week_id': wid,
        'requested_by': str(requested_by or ''),
        'already_settled': already,
        'production_total': production_total,
        'tax_total': tax_total,
        'contribution_reward_total': contribution_reward_total,
        'salary_total': salary_total,
    })
    prefix = '本周功勋奖励此前已经结算过喵。' if already else '本周功勋奖励已结算发放喵。'
    return True, f'{prefix}\n分团生产：{production_total} 功勋；税入军团基金：{tax_total} 功勋；周贡献奖励：{contribution_reward_total} 功勋；干部工资：{salary_total} 功勋。'


def try_handle(content: str, context: dict | None = None) -> str | dict | None:
    ctx = context or {}
    text = str(content or '').strip()
    group_id = str(ctx.get('group_id', '') or '').strip()
    report_group = _is_report_group(group_id)
    images = _extract_images(ctx.get('media'), ctx.get('message_segments'))
    has_pending_image = has_pending_weekly_upload_image(ctx)
    direct_command = _detect_direct_subgroup_upload(ctx)
    direct_command_ok = bool(direct_command.get('direct_command_ok') and str(direct_command.get('subgroup') or '') != 'unknown')
    is_control_command = bool(
        text in WEEKLY_CONTROL_KEYWORDS
        or text in WEEKLY_FORWARD_COMMANDS
        or text in WEEKLY_SETTLE_COMMANDS
        or text in WEEKLY_RESEND_IMAGE_COMMANDS
        or text == '生成本周汇报'
        or text == '自动生成本周汇报'
        or bool(_parse_manual_correction(text))
    )
    image_text = str(ctx.get('content', '') or text).strip()
    image_only_upload_candidate = bool(images and (not image_text or _image_placeholder_only(image_text, True)))
    if not is_control_command and not _has_explicit_weekly_mention(ctx) and not (has_pending_image and direct_command_ok) and not image_only_upload_candidate:
        return None

    if not report_group:
        if text in WEEKLY_CONTROL_KEYWORDS or weekly_trigger_check(ctx).get('keyword_ok'):
            return '该群暂未开启周报功能喵。'
        return None
    correction = _parse_manual_correction(text)
    if correction:
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'correct', group_id)
        if not allowed:
            return '修正周报仅限团长及以上使用喵。'
        return _apply_manual_correction(ctx, correction)
    if text == '查看本周汇报状态':
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'status', group_id)
        if not allowed:
            return '查看周报状态仅限副团长及以上使用喵。'
        wid = current_week_id()
        _log('weekly_status_command_local_summary', {'week_id': wid, 'group_id': _normalized_group_id(group_id), 'reason': 'avoid_sync_qqma_revalidation'})
        return _status_text(wid, group_id)
    if text in WEEKLY_RESEND_IMAGE_COMMANDS:
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'generate', group_id)
        if not allowed:
            return '重发周报长图仅限团长及以上使用喵。'
        req_uid = str(ctx.get('user_id', '') or '')
        ok, err = _resend_weekly_report_long_image(group_id, req_uid)
        if ok:
            return '本周汇报长图已重新发送喵。'
        return '我没有找到本周汇报长图喵，请先发送“生成本周汇报”。' if err == 'not_found' else f'重发本周汇报长图失败喵：{err}'
    if text in WEEKLY_FORWARD_COMMANDS:
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'manage', group_id)
        if not allowed:
            return '转发周报到主群仅限团长及以上使用喵。'
        req_uid = str(ctx.get('user_id', '') or '')
        ok, detail = _forward_weekly_report_to_main_group(group_id, req_uid)
        if ok:
            return f'已将本周汇报长图上传到主群 {detail} 的周报相册喵。'
        if detail == 'not_finalized':
            return '本周汇报还没有生成完成喵，请先发送“生成本周汇报”。'
        if detail == 'missing_long_image':
            return '我没有找到本周汇报长图喵，请重新生成本周汇报后再转发。'
        if detail == 'missing_main_group':
            return '还没有配置主群，暂时无法转发喵。'
        if detail == 'missing_main_group_album':
            return '还没有配置主群周报相册，暂时无法上传喵。'
        return f'上传到主群周报相册失败喵：{detail}'
    if text in WEEKLY_SETTLE_COMMANDS:
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'manage', group_id)
        if not allowed:
            return '结算本周功勋奖励仅限团长及以上使用喵。'
        req_uid = str(ctx.get('user_id', '') or '')
        ok, detail = _settle_current_weekly_merit(group_id, req_uid)
        if ok:
            return detail
        if detail == 'not_finalized':
            return '本周汇报还没有生成完成喵，请先生成并确认本周汇报后再结算功勋。'
        if detail == 'no_valid_submissions':
            return '本周没有可结算的有效分团汇报喵。'
        return f'结算本周功勋奖励失败喵：{detail}'
    if text == '生成本周汇报' and not _extract_images(ctx.get('media'), ctx.get('message_segments')):
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'generate', group_id)
        if not allowed:
            _log('weekly_report_generate_permission_denied', {'group_id': group_id, 'week_id': current_week_id(), 'requested_by': str(ctx.get('user_id', '') or '')})
            return '生成周报仅限团长及以上使用喵。'
        req_uid = str(ctx.get('user_id', '') or '')
        _log('weekly_report_generate_requested', {'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'status': 'requested'})
        started, reason = _start_async_generation(group_id, req_uid, 'manual', allow_regenerate=True)
        if not started and reason == 'no_image_outputs':
            return "本周还没有可用于生成长图的汇报截图喵。请先上传分团截图，或发送“查看本周汇报状态”确认当前状态。"
        if not started and reason == 'already_running':
            _log('weekly_report_generate_already_running', {'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid})
            ack = "本周汇报正在生成中喵，请稍等，完成后我会自动发送。"
            send_group_text(group_id, ack, source='weekly_report_generate_started', context={'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'status': 'already_running'})
            _log('weekly_report_generate_ack_sent', {'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'status': 'already_running'})
            return {'handled': True, 'reply': None}
        ack = "正在后台生成本周汇报喵，完成后我会自动发送。"
        send_group_text(group_id, ack, source='weekly_report_generate_started', context={'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'status': 'running'})
        _log('weekly_report_generate_ack_sent', {'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'status': 'running'})
        return {'handled': True, 'reply': None}
    if text == '自动生成本周汇报' and not _extract_images(ctx.get('media'), ctx.get('message_segments')):
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'auto_generate', group_id)
        if not allowed:
            _log('weekly_report_generate_permission_denied', {'group_id': group_id, 'week_id': current_week_id(), 'requested_by': str(ctx.get('user_id', '') or ''), 'mode': 'auto'})
            return '生成周报仅限团长及以上使用喵。'
        if not _weekly_auto_finalize_enabled():
            return '当前没有开启截止时间自动出周报喵。'
        if not _deadline_reached():
            deadline = _current_week_deadline()
            return f'还没到本周截止时间喵，本周自动生成时间是 {deadline.strftime("%Y-%m-%d %H:%M")}。'
        req_uid = str(ctx.get('user_id', '') or '')
        _log('weekly_report_generate_requested', {'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'status': 'requested', 'mode': 'auto'})
        started, reason = _start_async_generation(group_id, req_uid, 'deadline', allow_regenerate=True)
        if not started and reason == 'no_image_outputs':
            return "本周还没有可用于生成长图的汇报截图喵。请先上传分团截图，或发送“查看本周汇报状态”确认当前状态。"
        if not started and reason == 'already_running':
            _log('weekly_report_generate_already_running', {'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'mode': 'auto'})
            ack = "本周汇报正在生成中喵，请稍等，完成后我会自动发送。"
            send_group_text(group_id, ack, source='weekly_report_generate_started', context={'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'status': 'already_running', 'mode': 'auto'})
            _log('weekly_report_generate_ack_sent', {'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'status': 'already_running', 'mode': 'auto'})
            return {'handled': True, 'reply': None}
        ack = "正在后台生成本周汇报喵，完成后我会自动发送。"
        send_group_text(group_id, ack, source='weekly_report_generate_started', context={'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'status': 'running', 'mode': 'auto'})
        _log('weekly_report_generate_ack_sent', {'group_id': group_id, 'week_id': current_week_id(), 'requested_by': req_uid, 'status': 'running', 'mode': 'auto'})
        return {'handled': True, 'reply': None}

    if report_group and _weekly_report_is_finalized(group_id):
        trigger = weekly_trigger_check(ctx)
        if images and trigger['mention_ok'] and (trigger['keyword_ok'] or _pending_weekly_upload_intent(ctx) is not None):
            _log('weekly_upload_rejected_after_finalized', {'group_id': group_id, 'week_id': current_week_id(), 'user_id': str(ctx.get('user_id', '') or ''), 'message_id': str(ctx.get('message_id', '') or ''), 'source': 'image_upload'})
            return _weekly_report_finalized_reply()
        direct_locked = _detect_direct_subgroup_upload(ctx)
        if direct_locked.get('direct_command_ok') and direct_locked.get('mention_ok') and str(direct_locked.get('subgroup') or '') != 'unknown':
            _log('weekly_upload_rejected_after_finalized', {'group_id': group_id, 'week_id': current_week_id(), 'user_id': str(ctx.get('user_id', '') or ''), 'message_id': str(ctx.get('message_id', '') or ''), 'source': 'direct_subgroup_upload'})
            return _weekly_report_finalized_reply()
    if report_group and _has_explicit_weekly_mention(ctx) and images and not str(ctx.get('content', '') or '').strip():
        pending = _consume_pending_weekly_upload_intent(ctx)
        pending_subgroup = normalize_weekly_subgroup(str((pending or {}).get('subgroup') or ''))
        if pending and pending_subgroup != 'unknown':
            patched_ctx = dict(ctx)
            patched_ctx['content'] = f'{pending_subgroup}进度'
            patched_ctx['raw_text'] = f'{pending_subgroup}进度'
            ctx = patched_ctx
            _log('weekly_pending_upload_image_routed', {'group_id': group_id, 'user_id': str(ctx.get('user_id', '') or ''), 'subgroup': pending_subgroup, 'image_count': len(images)})
    image_text = str(ctx.get('content', '') or text).strip()
    if report_group and images and (not image_text or _image_placeholder_only(image_text, True)) and _pending_weekly_upload_intent(ctx) is None:
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'upload', group_id)
        if not allowed:
            _log('weekly_pending_upload_image_permission_denied', {'group_id': group_id, 'user_id': str(ctx.get('user_id', '') or ''), 'message_id': str(ctx.get('message_id', '') or '')})
            return None
        _set_pending_weekly_upload_image(ctx)
        return {'handled': True, 'reply': None, 'action': 'weekly_pending_upload_image_set'}

    direct = _detect_direct_subgroup_upload(ctx)
    pending_image = _pending_weekly_upload_image(ctx)
    if report_group and direct.get('direct_command_ok') and (direct.get('mention_ok') or pending_image) and str(direct.get('subgroup') or '') != 'unknown':
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'upload', group_id)
        if not allowed:
            _log('weekly_direct_subgroup_upload_permission_denied', direct)
            return '周报汇报功能仅限副团长及以上使用喵。'
        if not bool(direct.get('has_image')):
            pending_image = _consume_pending_weekly_upload_image(ctx)
            if pending_image:
                subgroup = str(direct.get('subgroup') or '')
                ctx = _with_pending_upload_image(ctx, pending_image, subgroup)
                direct = _detect_direct_subgroup_upload(ctx)
                _log('weekly_pending_upload_image_routed', {'group_id': group_id, 'user_id': str(ctx.get('user_id', '') or ''), 'subgroup': subgroup, 'image_message_id': str(pending_image.get('message_id') or ''), 'trigger_message_id': str(ctx.get('trigger_message_id') or '')})
            else:
                _log('weekly_direct_subgroup_upload_missing_image', direct)
                _set_pending_weekly_upload_intent(ctx, str(direct.get('subgroup') or ''))
                subgroup_prompt = str(direct.get('subgroup') or '').strip() or '对应分团'
                return f'请同时发送 {subgroup_prompt} 进度截图喵。'
        if not _extract_images(ctx.get('media'), ctx.get('message_segments')):
            _set_pending_weekly_upload_intent(ctx, str(direct.get('subgroup') or ''))
            subgroup_prompt = str(direct.get('subgroup') or '').strip() or '对应分团'
            return f'请同时发送 {subgroup_prompt} 进度截图喵。'
        _log('weekly_direct_subgroup_upload_routed', direct)
        patched_ctx = dict(ctx)
        patched_ctx['content'] = f"{direct.get('subgroup')}进度"
        patched_ctx['raw_text'] = f"{direct.get('subgroup')}进度"
        ctx = patched_ctx

    if is_weekly_report_message(ctx):
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'upload', group_id)
        if not allowed:
            return '周报汇报功能仅限副团长及以上使用喵。'
        if _weekly_report_is_finalized(group_id):
            _log('weekly_upload_rejected_after_finalized', {'group_id': group_id, 'week_id': current_week_id(), 'user_id': str(ctx.get('user_id', '') or ''), 'message_id': str(ctx.get('message_id', '') or ''), 'source': 'weekly_report_message'})
            return _weekly_report_finalized_reply()
        message_id = str(ctx.get('message_id', '') or '').strip()
        if _is_processed_message(message_id):
            _log('weekly_report_duplicate_message_detected', {'message_id': message_id, 'group_id': group_id})
            _log('weekly_report_duplicate_reply_suppressed', {'message_id': message_id, 'group_id': group_id})
            return {'handled': True, 'reply': None, 'duplicate': True}
        submission_id = _submission_id(ctx)
        item = _store_item(ctx)
        if str(item.get('reason', '') or '') == 'weekly_report_finalized':
            return _weekly_report_finalized_reply()
        if str(item.get('submission_id', '') or '') != submission_id:
            _log('weekly_duplicate_submission_ignored', {'group_id': group_id, 'submission_id': submission_id})
            return {'handled': True, 'reply': None, 'duplicate': True}
        validation = _effective_validation(item)
        subgroup = str(item.get('subgroup', 'unknown') or 'unknown')
        progress = str(validation.get('detected_progress', '') or '')
        top_member = validation.get('top_member') if isinstance(validation.get('top_member'), dict) else None
        _mark_processed_message(message_id, group_id)
        if subgroup == 'unknown':
            reply = '收到图片了，但还没识别出分团喵。请在文字里带 A团进度 / B团汇报 / HHC总部汇报 这类明确分团信息。'
            _log('weekly_report_single_ack_sent', {'message_id': message_id, 'group_id': group_id, 'subgroup': subgroup, 'reply_kind': 'subgroup_unknown'})
            return reply
        if str(item.get('download_status', '') or '') != 'downloaded':
            if str(item.get('download_status', '') or '') == 'pending_download':
                reply = '图片已收到，但当前 file_id 下载还没接上喵，这张先记为待下载。'
                _log('weekly_report_single_ack_sent', {'message_id': message_id, 'group_id': group_id, 'subgroup': subgroup, 'reply_kind': 'pending_download'})
                return reply
            reply = '图片收到啦，但下载失败，暂时没法校验内容喵。'
            _log('weekly_report_single_ack_sent', {'message_id': message_id, 'group_id': group_id, 'subgroup': subgroup, 'reply_kind': 'download_failed'})
            return reply
        if not validation.get('is_valid'):
            validation_status = str(validation.get('image_validation_status') or '')
            if validation_status in QQMA_PARSE_PENDING_STATUSES:
                reply = f'收到 {subgroup} 本周汇报截图喵，但这张图我还没能可靠识别进度，先记为待复验。'
                _log('weekly_report_single_ack_sent', {'message_id': message_id, 'group_id': group_id, 'subgroup': subgroup, 'reply_kind': 'pending_qqma_parse', 'validation_status': validation_status, 'reason': str(validation.get('reason', '') or '')[:120]})
                return reply
            if validation_status == 'unsupported':
                reply = '这张图已收到，但当前环境还不能可靠识别截图内容，暂时不会把它算作有效汇报喵。'
                _log('weekly_report_single_ack_sent', {'message_id': message_id, 'group_id': group_id, 'subgroup': subgroup, 'reply_kind': 'unsupported'})
                return reply
            reply = '这张图不像军团任务进度截图喵，请发送军团任务页面截图。'
            _log('weekly_report_single_ack_sent', {'message_id': message_id, 'group_id': group_id, 'subgroup': subgroup, 'reply_kind': 'invalid_image'})
            return reply
        if progress:
            reply = f'收到 {subgroup} 本周汇报截图喵，进度 {progress}。'
            _log('weekly_report_single_ack_sent', {'message_id': message_id, 'group_id': group_id, 'subgroup': subgroup, 'reply_kind': 'valid_progress'})
            return reply
        reply = f'收到 {subgroup} 本周汇报截图喵。'
        _log('weekly_report_single_ack_sent', {'message_id': message_id, 'group_id': group_id, 'subgroup': subgroup, 'reply_kind': 'basic'})
        return reply

    trigger = weekly_trigger_check(ctx)
    if report_group and trigger['group_ok'] and trigger['mention_ok'] and trigger['keyword_ok'] and not trigger['image_ok']:
        if _weekly_report_is_finalized(group_id):
            _log('weekly_upload_rejected_after_finalized', {'group_id': group_id, 'week_id': current_week_id(), 'user_id': str(ctx.get('user_id', '') or ''), 'message_id': str(ctx.get('message_id', '') or ''), 'source': 'missing_image_prompt'})
            return _weekly_report_finalized_reply()
        _log('weekly_report_image_required_missing', {'group_id': group_id, 'raw_text': trigger['raw_text']})
        return '请同时发送军团任务进度截图喵。'
    return None
