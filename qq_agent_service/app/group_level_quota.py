from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import yaml

from qq_agent_service.app.acl import ROLE_DEPUTY, ROLE_LEADER, ROLE_NORMAL_MEMBER, ROLE_SYSTEM_MASTER, user_role

SERVICE_ROOT = Path(__file__).resolve().parents[1]
QQAGENT_ROOT = SERVICE_ROOT.parent
RUNTIME_CONFIG_PATH = SERVICE_ROOT / 'config/config.yaml'
ROOT_CONFIG_PATH = QQAGENT_ROOT / 'config/qqagent.yaml'
NAPCAT_CONFIG_PATH = QQAGENT_ROOT / 'config/adapters/napcat.yaml'
STATE_DIR = SERVICE_ROOT / 'state/group_level_quota'
USAGE_PATH = STATE_DIR / 'usage.json'
CACHE_PATH = STATE_DIR / 'member_level_cache.json'
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'
CACHE_TTL_SECONDS = 6 * 3600
DEFAULT_TZ = 'Asia/Shanghai'
UNLIMITED_QUOTA = -1
LEADER_DAILY_QUOTA = 0
DEPUTY_DAILY_QUOTA = 0
PAID_MEMBER_DAILY_QUOTA = 0
DEFAULT_GROUP_DAILY_QUOTA_OVERRIDES = {
    '1051881741': 5,
}

SELF_QUERY_COMMANDS = {'查我的群等级', '我的群等级'}
RULES_COMMANDS = {'群等级额度', '每日对话次数规则'}
RANK_COMMANDS = {'查本群等级排行'}
OTHER_QUERY_PREFIXES = ('查群等级',)


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    except Exception:
        return {}


def load_runtime_config() -> dict[str, Any]:
    return _load_yaml(RUNTIME_CONFIG_PATH)


def load_root_config() -> dict[str, Any]:
    return _load_yaml(ROOT_CONFIG_PATH)


def _quota_cfg() -> dict[str, Any]:
    root = load_root_config().get('group_level_quota', {}) or {}
    runtime = load_runtime_config().get('group_level_quota', {}) or {}
    return runtime or root or {}


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _quota_tz() -> ZoneInfo:
    name = str((_quota_cfg().get('reset_timezone') or DEFAULT_TZ)).strip() or DEFAULT_TZ
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo(DEFAULT_TZ)


def current_quota_day() -> str:
    return datetime.now(_quota_tz()).date().isoformat()


def _usage_key(group_id: str | None, user_id: str | None) -> str:
    return f'group:{str(group_id or "").strip()}:user:{str(user_id or "").strip()}'


def _parse_level_value(value: Any) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    digits = ''.join(ch for ch in text if ch.isdigit())
    if not digits:
        return None
    try:
        return int(digits)
    except Exception:
        return None


def _acl_role_quota(user_id: str | None) -> tuple[str, int]:
    role = user_role(user_id)
    if role == ROLE_SYSTEM_MASTER:
        return role, UNLIMITED_QUOTA
    if role == ROLE_LEADER:
        return role, LEADER_DAILY_QUOTA
    if role == ROLE_DEPUTY:
        return role, DEPUTY_DAILY_QUOTA
    return ROLE_NORMAL_MEMBER, PAID_MEMBER_DAILY_QUOTA


def _group_daily_quota_overrides() -> dict[str, int]:
    overrides = dict(DEFAULT_GROUP_DAILY_QUOTA_OVERRIDES)
    raw = _quota_cfg().get('group_daily_quota_overrides')
    if not isinstance(raw, dict):
        return overrides
    for key, value in raw.items():
        gid = str(key or '').strip()
        if not gid:
            continue
        try:
            overrides[gid] = int(value)
        except Exception:
            continue
    return overrides


def _napcat_cfg() -> dict[str, Any]:
    return ((_load_yaml(NAPCAT_CONFIG_PATH) or {}).get('napcat', {}) or {})


def _napcat_headers() -> dict[str, str]:
    cfg = _napcat_cfg()
    headers = {'Content-Type': 'application/json'}
    auth_cfg = cfg.get('auth', {}) or {}
    if bool(auth_cfg.get('enabled', False)) and auth_cfg.get('token'):
        headers[str(auth_cfg.get('header_name', 'Authorization'))] = str(auth_cfg.get('token'))
    return headers


def _fetch_group_member_info(group_id: str, user_id: str, no_cache: bool = False) -> dict[str, Any]:
    _log('group_member_info_fetch_started', {'group_id': str(group_id), 'user_id': str(user_id), 'no_cache': bool(no_cache)})
    cfg = _napcat_cfg()
    api_base = str(cfg.get('api_base', 'http://127.0.0.1:3001')).rstrip('/')
    timeout_seconds = float(cfg.get('timeout_seconds', 45) or 45)
    payload = {'group_id': int(str(group_id)), 'user_id': int(str(user_id)), 'no_cache': bool(no_cache)}
    try:
        with httpx.Client(timeout=timeout_seconds) as client:
            resp = client.post(f'{api_base}/get_group_member_info', json=payload, headers=_napcat_headers())
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        _log('group_member_info_fetch_failed', {'group_id': str(group_id), 'user_id': str(user_id), 'error': str(exc)[:300]})
        return {'ok': False, 'error': 'fetch_failed'}
    body = data.get('data') if isinstance(data, dict) else None
    if not isinstance(body, dict):
        _log('group_member_info_fetch_failed', {'group_id': str(group_id), 'user_id': str(user_id), 'error': 'invalid_payload'})
        return {'ok': False, 'error': 'invalid_payload'}
    level = _parse_level_value(body.get('level'))
    item = {
        'group_id': str(group_id),
        'user_id': str(body.get('user_id') or user_id),
        'nickname': str(body.get('nickname') or ''),
        'card': str(body.get('card') or ''),
        'role': str(body.get('role') or 'member'),
        'level': level,
        'level_raw': body.get('level'),
        'title': str(body.get('title') or ''),
        'join_time': body.get('join_time'),
        'last_sent_time': body.get('last_sent_time'),
        'fetched_at': _now_utc().isoformat(),
    }
    _log('group_member_info_fetch_success', {'group_id': str(group_id), 'user_id': str(user_id), 'level': level, 'role': item['role']})
    return {'ok': True, 'data': item}


def get_member_level_info(group_id: str | None, user_id: str | None, *, refresh: bool = False) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if not gid or not uid:
        return {'ok': False, 'error': 'missing_target'}
    cache = _load_json(CACHE_PATH, {})
    key = _usage_key(gid, uid)
    cached = cache.get(key) if isinstance(cache, dict) else None
    if isinstance(cached, dict) and not refresh:
        fetched_at = str(cached.get('fetched_at') or '')
        try:
            age = (_now_utc() - datetime.fromisoformat(fetched_at)).total_seconds()
        except Exception:
            age = CACHE_TTL_SECONDS + 1
        if age <= CACHE_TTL_SECONDS:
            _log('group_level_cache_hit', {'group_id': gid, 'user_id': uid, 'level': cached.get('level'), 'role': cached.get('role')})
            return {'ok': True, 'data': cached, 'source': 'cache'}
    fetched = _fetch_group_member_info(gid, uid, no_cache=refresh)
    if not fetched.get('ok'):
        return fetched
    item = fetched.get('data') or {}
    cache[key] = item
    _save_json(CACHE_PATH, cache)
    return {'ok': True, 'data': item, 'source': 'live'}


def get_member_quota_snapshot(group_id: str | None, user_id: str | None, *, refresh_level: bool = False) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    level_info = get_member_level_info(gid, uid, refresh=refresh_level)
    level_data = level_info.get('data') if isinstance(level_info.get('data'), dict) else {}
    role = str(level_data.get('role') or 'member') if isinstance(level_data, dict) else 'member'
    level = level_data.get('level') if isinstance(level_data, dict) else None
    level_available = bool(level_info.get('ok')) and level is not None
    acl_role, quota = _acl_role_quota(uid)
    is_master = acl_role == ROLE_SYSTEM_MASTER
    group_overrides = _group_daily_quota_overrides()
    if not is_master and gid in group_overrides:
        group_quota = int(group_overrides[gid])
        quota = UNLIMITED_QUOTA if group_quota < 0 else max(int(quota or 0), group_quota)
    day = current_quota_day()
    usage = _load_json(USAGE_PATH, {})
    day_bucket = usage.get(day, {}) if isinstance(usage, dict) else {}
    item = day_bucket.get(_usage_key(gid, uid), {}) if isinstance(day_bucket, dict) else {}
    used = int((item.get('used') or 0) if isinstance(item, dict) else 0)
    remaining = UNLIMITED_QUOTA if is_master or int(quota) < 0 else max(0, quota - used)
    return {
        'ok': bool(level_info.get('ok')),
        'group_id': gid,
        'user_id': uid,
        'level': level if isinstance(level, int) else None,
        'role': role,
        'acl_role': acl_role,
        'is_master': is_master,
        'quota': quota,
        'used': used,
        'remaining': remaining,
        'level_available': level_available,
        'level_unavailable': not level_available,
        'member': level_data if isinstance(level_data, dict) else {},
        'error': level_info.get('error') if not level_info.get('ok') else '',
        'source': level_info.get('source', 'fallback'),
        'date': day,
    }


def check_group_level_quota(group_id: str | None, user_id: str | None) -> dict[str, Any]:
    cfg = _quota_cfg()
    if not bool(cfg.get('enabled', False)):
        return {'allowed': True, 'enabled': False}
    snap = get_member_quota_snapshot(group_id, user_id, refresh_level=False)
    _log('group_quota_checked', {'group_id': snap.get('group_id'), 'user_id': snap.get('user_id'), 'quota': snap.get('quota'), 'used': snap.get('used'), 'level': snap.get('level'), 'role': snap.get('role')})
    if int(snap.get('quota', 0)) >= 0 and int(snap.get('used', 0)) >= int(snap.get('quota', 0)):
        _log('group_quota_exceeded', {'group_id': snap.get('group_id'), 'user_id': snap.get('user_id'), 'quota': snap.get('quota'), 'used': snap.get('used'), 'level': snap.get('level'), 'role': snap.get('role')})
        return {'allowed': False, **snap, 'enabled': True}
    _log('group_quota_allowed', {'group_id': snap.get('group_id'), 'user_id': snap.get('user_id'), 'quota': snap.get('quota'), 'used': snap.get('used'), 'level': snap.get('level'), 'role': snap.get('role')})
    return {'allowed': True, **snap, 'enabled': True}


def increment_group_level_usage(group_id: str | None, user_id: str | None) -> dict[str, Any]:
    snap = get_member_quota_snapshot(group_id, user_id, refresh_level=False)
    if int(snap.get('quota', 0)) < 0:
        _log('group_quota_usage_skipped_unlimited', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'quota': snap.get('quota')})
        return snap
    usage = _load_json(USAGE_PATH, {})
    day = str(snap.get('date') or current_quota_day())
    key = _usage_key(group_id, user_id)
    usage.setdefault(day, {})
    usage[day][key] = {
        'used': int(snap.get('used', 0)) + 1,
        'quota': int(snap.get('quota', 0)),
        'level': snap.get('level'),
        'role': snap.get('role'),
        'updated_at': _now_utc().isoformat(),
    }
    _save_json(USAGE_PATH, usage)
    updated = get_member_quota_snapshot(group_id, user_id, refresh_level=False)
    _log('group_quota_usage_incremented', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'quota': updated.get('quota'), 'used': updated.get('used'), 'remaining': updated.get('remaining')})
    return updated


def quota_rules_text() -> str:
    lines = ['Alyx 对话功勋/额度规则：']
    lines.append('master：不限额度，不扣功勋')
    lines.append('团长/副团长：无免费额度，当天第 1、6、11… 次 Alyx 对话各自动扣除 1 功勋')
    for gid, quota in sorted(_group_daily_quota_overrides().items()):
        if int(quota) < 0:
            lines.append(f'{gid} 群：不限额度，不扣功勋')
        elif int(quota) > 0:
            lines.append(f'{gid} 群：每人 {int(quota)} 次/天免费额度')
    lines.append('其他群友：当天第 1、6、11… 次 Alyx 对话各自动扣除 1 功勋')
    return '\n'.join(lines)[:1400]


def is_group_level_command(text: str) -> bool:
    text = str(text or '').strip()
    if text in SELF_QUERY_COMMANDS or text in RULES_COMMANDS or text in RANK_COMMANDS:
        return True
    return any(text.startswith(prefix) for prefix in OTHER_QUERY_PREFIXES)
