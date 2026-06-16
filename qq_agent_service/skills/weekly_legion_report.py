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
from functools import lru_cache

import httpx

from qq_agent_service.app.acl import is_deputy_or_above, is_leader_or_above, role_members, user_role
from qq_agent_service.app.config_service import get_feature_config, get_qqmanager_group_memory_root, get_qqmanager_memory_knowledge_root
from qq_agent_service.app.group_registry import get_group_config, get_groups_for_feature, is_feature_enabled
from qq_agent_service.app.merit_economy import CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE, EconomyError, settle_weekly_economy
from qq_agent_service.app.outbound_service import send_group_text, send_group_image, send_group_segments, send_group_mixed_text_image, build_image_segment
from qq_agent_service.app.model_backend import generate_reply as generate_model_reply

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'
BRIDGE_OUTBOUND_URL = 'http://127.0.0.1:18910/api/v1/messages/send'

STATE_BASE = SERVICE_ROOT / 'state/weekly_reports'
QQAGENT_CONFIG_PATH = SERVICE_ROOT / 'config/config.yaml'
KB_BASE = get_qqmanager_memory_knowledge_root()
SUBGROUPS_PATH = KB_BASE / '军团战略/subgroups.json'
MASTER_USER_ID = '534612161'
ALLOWED_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp'}
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
WEEKLY_FORWARD_COMMANDS = {'转发到主群', '转发周报到主群'}
WEEKLY_SETTLE_COMMANDS = {'结算本周功勋奖励', '结算每周功勋奖励', '结算功勋奖励', '结算本周功勋', '结算每周功勋', '按进度结算功勋'}
WEEKLY_CONTROL_KEYWORDS = ('查看本周汇报状态', '生成本周汇报', '生成周报', '自动生成本周汇报', '转发到主群', '转发周报到主群', *tuple(sorted(WEEKLY_SETTLE_COMMANDS)))
WEEKLY_GENERATE_COMMANDS = {'生成本周汇报', '生成周报'}
WEEKLY_TRIGGER_KEYWORDS = ('本周汇报', '本周进度', '任务截图', '汇报截图', 'HHC总部汇报', 'HHC总部进度')
WEEKLY_UPLOAD_INTENT_KEYWORDS = ('上传', '提交', '发送', '发一下', '发个', '汇报', '截图')
DIRECT_SUBGROUP_UPLOAD_ACTION_KEYWORDS = ('添加', '提交', '上传', '登记', '记录', '汇报', '发', '发送')
DIRECT_SUBGROUP_UPLOAD_CANCEL_KEYWORDS = ('删除', '删掉', '移除', '清除', '清空', '撤销', '取消', '作废')
WEEKLY_EXPLICIT_UPLOAD_TERMS = ('任务截图', '进度截图', '汇报截图', '上传周报', '提交周报', '上传本周汇报', '提交本周汇报')
WEEKLY_INFO_QUESTION_KEYWORDS = ('介绍', '说明', '讲讲', '聊聊', '怎么看', '如何', '为什么', '近期', '最近', '情况')
WEEKLY_QQMA_SESSION_KEY = 'agent:qqmanageragent:weekly-report-vision-v2'
DEFAULT_WEEKLY_DEADLINE = {'weekday': 3, 'hour': 12, 'minute': 0}
SUBGROUP_PATTERN = re.compile(r'(HHC[- ]?[A-Z]|[A-Z]团|HHC总部|总部|HHC)', re.IGNORECASE)
SUBGROUP_INTENT_PATTERN = re.compile(r'(HHC[- ]?[A-Z]|[A-Z]团|[A-Z]|HHC总部|总部|HHC)\s*(?:本周)?\s*(?:进度|完成情况|汇报|提交)(?:截图)?', re.IGNORECASE)
DIRECT_SUBGROUP_UPLOAD_COMMAND_PATTERN = re.compile(r'(?:请|麻烦|帮我|我要|我想|给我)?\s*(?:添加|提交|上传|登记|记录|汇报|发|发送)?\s*(HHC[- ]?[A-Z]|[A-Z]团|[A-Z]|HHC总部|总部|HHC)\s*(?:本周)?\s*(?:进度|完成情况|汇报|提交)(?:截图)?', re.IGNORECASE)
PROGRESS_PATTERN = re.compile(r'(\d{1,2})\s*/\s*10(?:\s*个?奖励)?')
OCR_TEXT_HINTS = ('军团', '任务', '奖励', '排行榜', '本周排名', '已解锁', '成员')
USERNAME_PATTERN = re.compile(r'[A-Za-z0-9_\-]{3,32}')
USERNAME_STOPWORDS = {'军团', '排行榜', '本周', '排名', '奖励', '领取', '管理员', '任务', 'online'}
TOP_MEMBER_IGNORED_TOKENS = USERNAME_STOPWORDS | {'您', '排名', '分数', 'LV', '奖励', '军团', 'rank', 'reward', 'mission', 'clan', 'score'}
LOOKSTRAIGHT_MONGRELS = 'LookStraightAtMeMongrels'
LOOKSTRAIGHT_HINTS = ('look', 'straight', 'at', 'me', 'mongrels')
PROCESSED_MESSAGES_PATH = STATE_BASE / 'processed_messages.json'
PENDING_UPLOAD_INTENTS_PATH = STATE_BASE / 'pending_upload_intents.json'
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
QQMA_PARSE_PENDING_STATUSES = {'qqma_parse_failed', 'pending_download'}
OCR_DEBUG_ARTIFACTS_ENABLED = os.getenv('QQAGENT_WEEKLY_OCR_DEBUG', '').strip().lower() in {'1', 'true', 'yes', 'on'}
PROGRESS_EARLY_ACCEPT_SCORE = 0.95
RANKING_EARLY_ACCEPT_SCORE = 1.05


def _log(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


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
    tmp_path = path.with_suffix(path.suffix + '.tmp')
    tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp_path, path)
    _log('weekly_metadata_atomic_write', {'path_name': path.name})


def _lock_for(mapping: dict[str, threading.Lock], key: str) -> threading.Lock:
    if key not in mapping:
        mapping[key] = threading.Lock()
    return mapping[key]



def _pending_upload_key(group_id: str, user_id: str) -> str:
    return f'{_normalized_group_id(group_id)}:{str(user_id or "").strip()}'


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
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            pass
        try:
            parsed = ast.literal_eval(candidate)
            return parsed if isinstance(parsed, dict) else {}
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


def _resolve_qqma_json_reply(result: dict[str, Any], *, submitted_after_ms: int, timeout_seconds: int, event_prefix: str) -> str:
    direct = str((result or {}).get('reply', '') or '').strip() if isinstance(result, dict) else ''
    if _parse_qqma_weekly_json(direct):
        return direct
    if not isinstance(result, dict) or not bool(result.get('reply_suppressed', False)):
        return direct
    session_key = str(result.get('session_key') or '').strip()
    if not session_key:
        return ''
    worker_url = _weekly_persistent_worker_url().rstrip('/')
    after_ms = max(0, int(submitted_after_ms or 0) - 250)
    deadline = time.time() + max(1, int(timeout_seconds))
    last_text = ''
    _log(f'{event_prefix}_wait_started', {'session_key': session_key, 'after_timestamp_ms': after_ms, 'timeout_seconds': int(timeout_seconds)})
    while time.time() < deadline:
        try:
            payload = _post_worker_json(
                f'{worker_url}/session-outputs',
                {'session_key': session_key, 'after_timestamp_ms': after_ms, 'limit': 20},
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
                if _parse_qqma_weekly_json(text):
                    _log(f'{event_prefix}_wait_finished', {'session_key': session_key, 'output_id': str(output.get('id') or '')[:80]})
                    return text
            time.sleep(0.5)
        except Exception as exc:
            _log(f'{event_prefix}_wait_error', {'session_key': session_key, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:240]})
            time.sleep(0.5)
    _log(f'{event_prefix}_wait_timeout', {'session_key': session_key, 'last_text_preview': last_text[:160]})
    return last_text


def _normalize_progress_value(value: Any, completed_value: Any = None, total_value: Any = None) -> tuple[str, int | None, int, str]:
    # Legion weekly task total is a fixed 10. If QQMA sees an in-image 7 as a denominator,
    # treat that denominator as a visual-layout signal and keep only the completed count.
    total = 10
    raw = str(value or '').strip()
    completed: int | None = None
    matched = PROGRESS_PATTERN.search(raw) or re.search(r'(\d{1,2})\s*/\s*(\d{1,2})', raw)
    if matched:
        try:
            completed = max(0, int(matched.group(1)))
        except Exception:
            completed = None
    if completed is None:
        try:
            if completed_value is not None and str(completed_value).strip() != '':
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

def _request_qqma_weekly_image_parse(image_path: str, raw_text: str = '', subgroup_hint: str = '') -> dict[str, Any]:
    started = time.time()
    submitted_after_ms = int(started * 1000)
    candidate = Path(str(image_path or '')).resolve()
    _log('weekly_qqma_image_parse_started', {'image_path': str(candidate)[:200], 'subgroup_hint': str(subgroup_hint or '')[:80]})
    if not candidate.exists() or not candidate.is_file():
        result = _empty_validation('image_missing', 'missing')
        _log('weekly_qqma_image_parse_failed', {'image_path': str(candidate)[:200], 'reason': result['reason']})
        return result
    content = (
        '你是 Alyx 的军团周报截图识别器。本轮 Alyx 只负责保存原图、用户原文和分团线索；所有图片内容识别必须由你完成。\n'
        '请使用可用图片分析能力读取 raw_image_path 指向的原始截图，先判断它是不是坦克世界闪击战/军团每周任务进度奖励页的原图。\n'
        '如果图片只是 QQ/群聊截图、聊天记录截图、含有别人已发送的进度回复、相册/文件/投票等聊天界面，必须输出 is_valid=false，screenshot_kind=chat_screenshot，不要从聊天文字里抽取进度。\n'
        '只有图片主体本身清晰显示军团每周任务/奖励进度 UI 时，才允许输出 is_valid=true，并识别：分团、任务进度、已完成奖励格数量、总奖励格数量、前三贡献者。\n'
        '任务总进度上限一定是 10。若图片中识别到进度上限/分母是 7（例如 1/7、7个格子/7阶段），必须过滤这个“7作为上限”的信号；改用绿色/已完成奖励格子的数量作为 completed_rewards，并输出 progress=completed_rewards/10、total_rewards=10。\n'
        '只有当可见数字明确是 x/10 时才直接采用；否则用绿色/已完成奖励格数量推断 x/10。\n'
        '只返回严格 JSON，不要 markdown，不要解释。固定格式：'
        '{"is_valid":true,"screenshot_kind":"weekly_task_progress","visible_evidence":["军团任务","奖励进度 7/10"],"subgroup":"HHC-B","progress":"7/10","completed_rewards":7,"total_rewards":10,'
        '"top_contributors":[{"rank":1,"name":"player","score":""},{"rank":2,"name":"player2","score":""},{"rank":3,"name":"player3","score":""}],'
        '"confidence":0.0,"reason":""}；非任务截图固定格式：{"is_valid":false,"screenshot_kind":"chat_screenshot","visible_evidence":["QQ群聊界面"],"progress":"","completed_rewards":null,"total_rewards":10,"top_contributors":[],"confidence":0.0,"reason":"not_weekly_task_screenshot"}\n'
        f'用户原文：{str(raw_text or "")[:500]}\n'
        f'Alyx已知分团线索：{str(subgroup_hint or "")[:80] or "unknown"}\n'
        f'raw_image_path: {candidate}'
    )
    payload = {
        'content': content,
        'task_type': 'weekly_report_image_parse',
        'user': {'user_id': MASTER_USER_ID, 'role': 'master'},
        'group': {'group_id': _weekly_target_group_id(), 'allowed': True},
        'conversation_context': {'recent': [], 'summary': ''},
        'raw_content': content,
        'debug_backend': 'persistent',
        'persistent_session_key': WEEKLY_QQMA_SESSION_KEY,
        'disable_route_polling': True,
        'source_facts': [{'type': 'weekly_report_raw_image_path', 'path': str(candidate), 'name': candidate.name}],
        'knowledge_context': [],
    }
    try:
        raw_result = generate_model_reply(payload, 90)
    except Exception as exc:
        result = _empty_validation(str(exc)[:120], 'qqma_parse_failed')
        _log('weekly_qqma_image_parse_failed', {'image_path': str(candidate)[:200], 'reason': exc.__class__.__name__, 'elapsed_ms': int((time.time() - started) * 1000)})
        return result
    reply = _resolve_qqma_json_reply(raw_result if isinstance(raw_result, dict) else {}, submitted_after_ms=submitted_after_ms, timeout_seconds=90, event_prefix='weekly_qqma_image_parse') if isinstance(raw_result, dict) else str(raw_result or '').strip()
    parsed = _parse_qqma_weekly_json(reply)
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
    result = _empty_validation(invalid_reason, 'validated' if valid else 'qqma_parse_failed')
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
        'image_validation_status': 'validated' if valid else 'qqma_parse_failed',
        'recognized_text': reply[:2000],
        'recognized_text_preview': reply[:300],
        'progress': progress,
        'top_member_name': str((top_member or {}).get('name', '') or ''),
        'members': [str(x.get('name', '') or '') for x in ranking_members],
        'subgroup_from_image': subgroup_from_image if subgroup_from_image != 'unknown' else '',
        'ocr_backend': 'qqma_vision',
        'validator_version': VALIDATOR_VERSION,
    })
    _log('weekly_qqma_image_parse_finished', {'image_path': str(candidate)[:200], 'valid': valid, 'progress': progress, 'subgroup': result['subgroup_from_image'], 'top_members': result['members'][:3], 'elapsed_ms': int((time.time() - started) * 1000)})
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

    if subgroup == 'unknown' or not image_path_value or not validation.get('is_valid'):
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
    received_map: dict[str, dict] = {}
    unknown_count = 0
    pending_count = int(pending_download_count or 0)
    rejected_invalid_image_count = 0
    for item in items:
        subgroup = str(item.get('subgroup', 'unknown') or 'unknown')
        if subgroup == 'unknown':
            unknown_count += 1
        if str(item.get('download_status', '') or '') == 'pending_download':
            pending_count += 1
        if not _valid_submission(item):
            if subgroup != 'unknown':
                rejected_invalid_image_count += 1
            continue
        current = received_map.get(subgroup)
        if current is None or _weekly_submission_order_value(item) >= _weekly_submission_order_value(current):
            received_map[subgroup] = item
    missing = [name for name in expected if name not in received_map]
    if received_map:
        received_lines = '\n'.join([f'- {name}：{_progress_summary(_effective_validation(received_map[name]))}' for name in expected if name in received_map])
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
    usable = [x for x in items if _valid_submission(x) and str(x.get('image_path', '') or '') and Path(str(x.get('image_path'))).exists()]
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


def _weekly_report_group_ids(group_id: str) -> list[str]:
    group_ids = sorted(_normalized_group_id(gid) for gid in _weekly_allowed_group_ids())
    source_gid = _normalized_group_id(group_id)
    if source_gid and source_gid not in group_ids:
        group_ids.append(source_gid)
    seen: set[str] = set()
    return [x for x in group_ids if x and not (x in seen or seen.add(x))]


def _weekly_group_memory_window(week_id: str, group_id: str, *, days: int = 7) -> dict[str, Any]:
    root = get_qqmanager_group_memory_root()
    gid = _normalized_group_id(group_id)
    report_group_ids = _weekly_report_group_ids(gid)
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
        'group_id': gid,
        'group_ids': report_group_ids,
        'root': str(root),
        'start_date': start_date.isoformat(),
        'end_date': end_date.isoformat(),
        'groups': groups,
        'files': files,
    }


def _structured_weekly_report_payload(week_id: str, group_id: str) -> dict:
    meta = _ensure_metadata_shape(_load_json(metadata_path(week_id, group_id), {}), week_id, group_id)
    items = [x for x in list(meta.get('items', []) or []) if _valid_submission(x)]
    order = _allowed_subgroup_names()
    def sort_key(item: dict):
        subgroup = str(item.get('subgroup', 'unknown') or 'unknown')
        rank = order.index(subgroup) if subgroup in order else 999
        return (rank, subgroup, str(item.get('received_at', '') or ''))
    items.sort(key=sort_key)
    grouped: dict[str, dict] = {}
    for item in items:
        subgroup = str(item.get('subgroup', 'unknown') or 'unknown')
        if subgroup == 'unknown' or subgroup in grouped:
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
    return {
        'type': 'weekly_report_collage',
        'request_type': 'weekly_report_qqma_group_memory_topics_v2',
        'week_id': week_id,
        'source_group_id': group_id,
        'group_memory_scope': 'all_weekly_report_groups',
        'group_memory_group_ids': list(memory_window.get('group_ids') or []),
        'subgroups': list(grouped.values()),
        'group_memory_topic_request': {
            'scope': 'previous_week_all_weekly_report_group_memory',
            'group_ids': list(memory_window.get('group_ids') or []),
            'source_group_id': memory_window['group_id'],
            'group_memory_root': memory_window['root'],
            'start_date': memory_window['start_date'],
            'end_date': memory_window['end_date'],
            'groups': list(memory_window.get('groups') or []),
            'files': memory_window['files'],
            'required': True,
            'owner': 'qqma',
        },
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
        lines.append('上周热点：')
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


def _request_qqma_weekly_summary(week_id: str, group_id: str, collage_path_value: str) -> dict:
    structured = _structured_weekly_report_payload(week_id, group_id)
    memory_window = structured.get('group_memory_topic_request') if isinstance(structured.get('group_memory_topic_request'), dict) else {}
    report_title = _weekly_report_broadcast_title(week_id)
    content = (
        '请使用可用图片分析能力读取 weekly_collage_path 指向的周报长图，并结合结构元数据输出完整QQ群周报：分团进度/前三贡献者 + 上周热点事件总结。\n'
        '热点事件只允许由 QQMA 自己调取/搜索/读取 group memory 后精炼；不要使用、等待或假设 Alyx/QQA 已经预先提炼了热点候选。若没有足够热点，返回空数组并在 report_text 中简短说明。\n'
        'group memory 范围见 source_facts.type=group_memory_topic_request 和 group_memory_context；必须覆盖其中 group_ids/groups 列出的所有军团群，不要只读取 source_group_id 单一群；优先使用可用的 memory_search / memory_get / 文件读取能力核对这些日期范围内的群记忆。\n'
        '热点偏好：热点必须围绕军团事务、WOTB版本/游戏内容、群内高热度讨论话题；禁止把猫娘/姐妹出道/个人关系类狭窄话题列入周报热点。\n'
        f'排版格式：报告使用纯文本群聊风格，不带Markdown标题/表格/分割线。第一行必须是大标题"{report_title}"，随后依次使用"一、分团进度" "二、本周贡献榜" "三、上周军团群热点"。贡献榜只列结构数据中 top_contributors 已提供的成员；这些成员已经按贡献分数＞{CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE}过滤。贡献榜行写"HHC-A： 玩家名，分数分（奖励5功勋）"，并在第二、第三名出现时按奖励规则标注：第1名5功勋、第2名3功勋、第3名1功勋。热点用"1. xxx"编号。适当少量emoji点缀，不要滥用。\n'
        '只返回严格 JSON，不要 markdown，不要解释。固定格式：'
        '{"report_text":"适合直接发到QQ群的完整周报文本，第一行必须是周报大标题，必须包含上周热点事件段落",'
        '"subgroups":[{"name":"HHC-B","progress":"7/10","top_contributors":[{"rank":1,"name":"player","score":""}]}],'
        '"hot_events_summary":[{"title":"热点标题","detail":"一句话总结","participants":["可选"],"evidence_date":"YYYY-MM-DD"}],"confidence":0.0,"reason":""}\n'
        f'结构元数据：{json.dumps(structured, ensure_ascii=False)}\n'
        f'weekly_collage_path: {Path(str(collage_path_value)).resolve()}'
    )
    payload = {
        'content': content,
        'task_type': 'weekly_report_summary',
        'user': {'user_id': MASTER_USER_ID, 'role': 'master'},
        'group': {'group_id': group_id, 'allowed': True},
        'conversation_context': {'recent': [], 'summary': ''},
        'raw_content': content,
        'debug_backend': 'persistent',
        'persistent_session_key': WEEKLY_QQMA_SESSION_KEY,
        'disable_route_polling': True,
        'source_facts': [
            {'type': 'weekly_report_structured_payload', 'data': structured},
            {'type': 'group_memory_topic_request', 'data': memory_window},
            {'type': 'weekly_report_collage_path', 'path': str(Path(str(collage_path_value)).resolve())},
        ],
        'knowledge_context': [],
        'group_memory_context': {
            'group_id': _normalized_group_id(group_id),
            'group_ids': list(memory_window.get('group_ids') or []),
            'groups': list(memory_window.get('groups') or []),
            'path': str(memory_window.get('root') or get_qqmanager_group_memory_root()),
            'address': str(memory_window.get('root') or get_qqmanager_group_memory_root()),
            'status': 'previous_week_all_weekly_report_group_window',
        },
    }
    submitted_after_ms = int(time.time() * 1000)
    result = generate_model_reply(payload, 180)
    reply = _resolve_qqma_json_reply(result if isinstance(result, dict) else {}, submitted_after_ms=submitted_after_ms, timeout_seconds=180, event_prefix='weekly_qqma_summary') if isinstance(result, dict) else str(result or '').strip()
    summary_text = _ensure_weekly_report_broadcast_title(_qqma_weekly_summary_text(reply), week_id) if reply else ''
    return {'ok': bool(reply), 'reply': reply, 'summary_text': summary_text, 'raw': result, 'structured': structured}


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


def _collect_weekly_output_images(group_id: str, week_id: str, result: dict[str, Any] | None = None) -> list[str]:
    out: list[str] = []
    r = result or {}
    collage = str(r.get('collage_path') or '').strip()
    if collage:
        out.append(collage)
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
    })
    return valid


def _is_source_image_path(path: str) -> bool:
    p = str(path or '').replace('\\', '/').lower()
    return any(seg in p for seg in ['/uploads/', '/recovered/', '/raw/', '/debug/', '/ocr_debug/', '/processed/', '/images/'])


def _is_final_collage_name(path: str) -> bool:
    name = Path(str(path or '')).name.lower()
    if name in {'weekly_report_collage.jpg', 'weekly_report_collage.png', 'final_report.jpg', 'final_collage.jpg', 'final_report.png', 'final_collage.png'}:
        return True
    return ('collage' in name) or ('final' in name)


def _select_final_collage_image(group_id: str, week_id: str, output_files: list[str]) -> tuple[str, list[str]]:
    candidates: list[Path] = []
    filtered_out: list[str] = []
    for p in list(output_files or []):
        s = str(p or '').strip()
        if not s:
            continue
        if _is_source_image_path(s):
            filtered_out.append(s)
            continue
        if _is_final_collage_name(s) and Path(s).exists() and Path(s).suffix.lower() in ALLOWED_IMAGE_EXTS:
            candidates.append(Path(s))
    wd = week_dir(week_id, group_id)
    if wd.exists():
        for p in wd.glob('weekly_report_collage.*'):
            if p.exists() and p.suffix.lower() in ALLOWED_IMAGE_EXTS:
                candidates.append(p)
    uniq: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        k = str(p.resolve())
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    uniq.sort(key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True)
    final_path = str(uniq[0]) if uniq else ''
    _log('weekly_report_source_images_filtered_out', {
        'group_id': _normalized_group_id(group_id),
        'week_id': week_id,
        'source_images_filtered_count': len(filtered_out),
        'source_preview': [Path(x).name for x in filtered_out[:10]],
    })
    _log('weekly_report_final_collage_selected', {
        'group_id': _normalized_group_id(group_id),
        'week_id': week_id,
        'final_image_path': final_path,
        'candidate_count': len(uniq),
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


def _send_weekly_images(group_id: str, week_id: str, requested_by: str, output_files: list[str], *, summary_text: str = '') -> tuple[bool, str]:
    if not output_files:
        _log('weekly_report_no_image_outputs_found', {'group_id': _normalized_group_id(group_id), 'week_id': week_id})
        return False, 'no_image_outputs'
    final_image_path, filtered_out = _select_final_collage_image(group_id, week_id, output_files)
    if not final_image_path:
        _log('weekly_report_unexpected_source_image_send_blocked', {'group_id': _normalized_group_id(group_id), 'week_id': week_id, 'reason': 'no_final_collage', 'filtered_count': len(filtered_out)})
        return False, 'no_image_outputs'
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
        mixed_ok = bool(mixed_res.get('success'))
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
    success = bool(res.get('success'))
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
    final_image_path, filtered_out = _select_final_collage_image(group_id, wid, output_files)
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
            if started_at and (now - started_at).total_seconds() <= 20 * 60:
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

        _write_generation_status(group_id, wid, {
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
        })

        def _runner() -> None:
            started = time.time()
            _log('weekly_report_generate_background_started', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
            try:
                result = run_weekly_report_job(group_id=group_id, dry_run=False, trigger_reason=trigger_reason, trigger_user_id=str(requested_by or ''), allow_regenerate=allow_regenerate)
                collage_ok = bool(result.get('collage_generated'))
                summary = f"有效汇报：{result.get('collage_input_count', 0)}，未下载：{result.get('pending_download_count', 0)}，无效：{result.get('rejected_invalid_image_count', 0)}"
                output_files = _collect_weekly_output_images(group_id, wid, result)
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
                image_ok, image_err = _send_weekly_images(group_id, wid, requested_by, output_files, summary_text=summary_text)
                result['explicit_image_sent'] = bool(image_ok)
                result['image_send_success'] = bool(image_ok)
                result['image_sent'] = bool(image_ok)
                if image_ok:
                    send_group_text(_normalized_group_id(group_id), "本周汇报发送完成喵。", source='weekly_report_generate_finished', context={'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                else:
                    if str(image_err or '') == 'no_image_outputs':
                        _log('weekly_report_no_image_outputs', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                        _log('weekly_report_generation_blocked_no_images', {'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                        send_group_text(_normalized_group_id(group_id), "本周还没有可用于生成长图的汇报截图喵。请先上传分团截图，或发送“查看本周汇报状态”确认当前状态。", source='weekly_report_generate_blocked_no_images', context={'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                    else:
                        send_group_text(_normalized_group_id(group_id), "本周汇报文字版已生成，但长图发送失败喵。\n你可以稍后发送：重发本周汇报长图", source='weekly_report_generate_failed', context={'group_id': _normalized_group_id(group_id), 'week_id': wid, 'requested_by': str(requested_by or '')})
                final_ok = bool(collage_ok) and bool(image_ok)
                business_no_images = (str(image_err or '') == 'no_image_outputs')
                _write_generation_status(group_id, wid, {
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
                    'error': _short_error_text(image_err or result.get('image_send_error') or ''),
                    'error_type': 'business_no_image_outputs' if business_no_images else ('send_failed' if not final_ok else ''),
                    'mixed_text_sent': bool(result.get('mixed_text_sent', False)),
                    'mixed_image_attempted': bool(result.get('mixed_image_attempted', False)),
                    'explicit_image_sent': bool(image_ok),
                    'image_send_status': 'success' if image_ok else ('no_outputs' if business_no_images else 'failed'),
                })
                if final_ok:
                    meta_path = metadata_path(wid, _normalized_group_id(group_id))
                    meta = _ensure_metadata_shape(_load_json(meta_path, {}), wid, _normalized_group_id(group_id))
                    final_image_path, _ = _select_final_collage_image(group_id, wid, output_files)
                    meta['finalized_at'] = datetime.now(timezone.utc).isoformat()
                    meta['finalized_by'] = str(requested_by or trigger_reason or 'system')
                    meta['final_report_text'] = final_report_text
                    meta['final_image_path'] = final_image_path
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
                _write_generation_status(group_id, wid, {
                    'group_id': _normalized_group_id(group_id), 'week_id': wid, 'status': 'failed', 'requested_by': str(requested_by or ''),
                    'started_at': now.isoformat(), 'finished_at': datetime.now(timezone.utc).isoformat(), 'message': '', 'result_summary': '', 'output_files': [], 'error': err,
                })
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
        collage_inputs = [x for x in list(resolved.get('items', []) or []) if _valid_submission(x) and str(x.get('image_path', '') or '') and Path(str(x.get('image_path'))).exists()]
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
        if result['qqma_summary_ok']:
            result['mixed_text_sent'] = False
            result['mixed_image_attempted'] = False
            _log('weekly_report_mixed_send_delegated_to_async_callback', {'week_id': wid, 'group_id': target_group_id, 'collage_name': Path(collage).name})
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
        selected, _ = _select_final_collage_image(gid, week_id, output_files)
        image_path = selected
    finalized_at = str(meta.get('finalized_at') or '').strip()
    return report_text, image_path, finalized_at


def _forward_weekly_report_to_main_group(group_id: str, requested_by: str) -> tuple[bool, str]:
    wid = current_week_id()
    source_group_id = _normalized_group_id(group_id)
    main_group_id = _weekly_main_group_id()
    if not main_group_id:
        return False, 'missing_main_group'
    report_text, image_path, finalized_at = _latest_weekly_report_payload(source_group_id, wid)
    if not finalized_at:
        return False, 'not_finalized'
    if not report_text:
        return False, 'missing_report_text'
    if not image_path or not Path(image_path).exists():
        return False, 'missing_long_image'
    ref = _image_send_ref(image_path)
    _log('weekly_report_forward_to_main_requested', {
        'source_group_id': source_group_id,
        'main_group_id': main_group_id,
        'week_id': wid,
        'requested_by': str(requested_by or ''),
        'image_path': image_path,
    })
    mixed_res = send_group_mixed_text_image(main_group_id, report_text, ref, source='weekly_report_forward_to_main', context={'group_id': source_group_id, 'target_group_id': main_group_id, 'week_id': wid, 'requested_by': str(requested_by or '')})
    if bool(mixed_res.get('success')):
        _log('weekly_report_forward_to_main_success', {'source_group_id': source_group_id, 'main_group_id': main_group_id, 'week_id': wid, 'requested_by': str(requested_by or ''), 'mode': 'mixed'})
        return True, main_group_id
    err = _short_error_text(mixed_res)
    _log('weekly_report_forward_to_main_failed', {'source_group_id': source_group_id, 'main_group_id': main_group_id, 'week_id': wid, 'requested_by': str(requested_by or ''), 'error': err})
    return False, err or 'mixed_send_failed'


def _weekly_valid_settlement_submissions(week_id: str, group_id: str) -> list[dict[str, Any]]:
    meta = _ensure_metadata_shape(_load_json(metadata_path(week_id, group_id), {}), week_id, group_id)
    rows: list[dict[str, Any]] = []
    for item in list(meta.get('items', []) or []):
        if not isinstance(item, dict) or not _valid_submission(item):
            continue
        row = dict(item)
        row['image_validation'] = _effective_validation(item)
        rows.append(row)
    return rows


def _settle_current_weekly_merit(group_id: str, requested_by: str) -> tuple[bool, str]:
    wid = current_week_id()
    gid = _normalized_group_id(group_id)
    meta = _ensure_metadata_shape(_load_json(metadata_path(wid, gid), {}), wid, gid)
    if not str(meta.get('finalized_at') or '').strip():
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
    is_control_command = bool(
        text in WEEKLY_CONTROL_KEYWORDS
        or text in WEEKLY_FORWARD_COMMANDS
        or text in WEEKLY_SETTLE_COMMANDS
        or text in {'重发本周汇报长图', '重发周报长图', '重新发送本周汇报长图', '发送本周汇报长图'}
        or text == '生成本周汇报'
        or text == '自动生成本周汇报'
        or bool(_parse_manual_correction(text))
    )
    if not is_control_command and not _has_explicit_weekly_mention(ctx):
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
        return _status_text(group_id=group_id)
    if text in {'重发本周汇报长图', '重发周报长图', '重新发送本周汇报长图', '发送本周汇报长图'}:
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
            return f'已将本周汇报内容和长图转发到主群 {detail} 喵。'
        if detail == 'not_finalized':
            return '本周汇报还没有生成完成喵，请先发送“生成本周汇报”。'
        if detail == 'missing_report_text':
            return '我没有找到本周汇报正文喵，请重新生成本周汇报后再转发。'
        if detail == 'missing_long_image':
            return '我没有找到本周汇报长图喵，请重新生成本周汇报后再转发。'
        if detail == 'missing_main_group':
            return '还没有配置主群，暂时无法转发喵。'
        return f'转发到主群失败喵：{detail}'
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

    images = _extract_images(ctx.get('media'), ctx.get('message_segments'))
    if report_group and _has_explicit_weekly_mention(ctx) and images and not str(ctx.get('content', '') or '').strip():
        pending = _consume_pending_weekly_upload_intent(ctx)
        pending_subgroup = normalize_weekly_subgroup(str((pending or {}).get('subgroup') or ''))
        if pending and pending_subgroup != 'unknown':
            patched_ctx = dict(ctx)
            patched_ctx['content'] = f'{pending_subgroup}进度'
            patched_ctx['raw_text'] = f'{pending_subgroup}进度'
            ctx = patched_ctx
            _log('weekly_pending_upload_image_routed', {'group_id': group_id, 'user_id': str(ctx.get('user_id', '') or ''), 'subgroup': pending_subgroup, 'image_count': len(images)})

    direct = _detect_direct_subgroup_upload(ctx)
    if report_group and direct.get('direct_command_ok') and direct.get('mention_ok') and str(direct.get('subgroup') or '') != 'unknown':
        allowed, _, _ = _check_weekly_permission(ctx.get('user_id'), 'upload', group_id)
        if not allowed:
            _log('weekly_direct_subgroup_upload_permission_denied', direct)
            return '周报汇报功能仅限副团长及以上使用喵。'
        if not bool(direct.get('has_image')):
            _log('weekly_direct_subgroup_upload_missing_image', direct)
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
        message_id = str(ctx.get('message_id', '') or '').strip()
        if _is_processed_message(message_id):
            _log('weekly_report_duplicate_message_detected', {'message_id': message_id, 'group_id': group_id})
            _log('weekly_report_duplicate_reply_suppressed', {'message_id': message_id, 'group_id': group_id})
            return {'handled': True, 'reply': None, 'duplicate': True}
        submission_id = _submission_id(ctx)
        item = _store_item(ctx)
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
                _log('weekly_report_single_ack_suppressed_pending_qqma_parse', {'message_id': message_id, 'group_id': group_id, 'subgroup': subgroup, 'validation_status': validation_status, 'reason': str(validation.get('reason', '') or '')[:120]})
                return None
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
        _log('weekly_report_image_required_missing', {'group_id': group_id, 'raw_text': trigger['raw_text']})
        return '请同时发送军团任务进度截图喵。'
    return None
