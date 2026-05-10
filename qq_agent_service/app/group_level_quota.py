from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import yaml

from qq_agent_service.app.acl import load_acl
from qq_agent_service.app.time_service import BEIJING_TZ, BEIJING_TZ_NAME, beijing_date_str

SERVICE_ROOT = Path(__file__).resolve().parents[1]
QQAGENT_ROOT = SERVICE_ROOT.parent
RUNTIME_CONFIG_PATH = SERVICE_ROOT / 'config/config.yaml'
NAPCAT_CONFIG_PATH = QQAGENT_ROOT / 'config/adapters/napcat.yaml'
STATE_DIR = SERVICE_ROOT / 'state/group_level_quota'
USAGE_PATH = STATE_DIR / 'usage.json'
CACHE_PATH = STATE_DIR / 'member_level_cache.json'
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'
CACHE_TTL_SECONDS = 6 * 3600
DEFAULT_TZ = BEIJING_TZ_NAME
MASTER_USER_ID = '534612161'
UNLIMITED_QUOTA = -1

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


def _quota_cfg() -> dict[str, Any]:
    runtime = load_runtime_config().get('group_level_quota', {}) or {}
    return runtime if isinstance(runtime, dict) else {}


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
    # Daily quota reset is fixed to Beijing time by product policy.
    return BEIJING_TZ


def current_quota_day() -> str:
    return beijing_date_str()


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


def _default_quota() -> int:
    try:
        return int((_quota_cfg().get('default_daily_quota') or 5))
    except Exception:
        return 5


def _is_master_user(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    acl = load_acl()
    return uid == MASTER_USER_ID or uid == str(acl.get('master') or '')


def _vip_role_quota(role: str | None) -> int | None:
    vip = _quota_cfg().get('vip_roles', {}) or {}
    if not isinstance(vip, dict):
        return None
    key = str(role or '').strip().lower()
    if key in vip:
        try:
            return int(vip[key])
        except Exception:
            return None
    return None


def quota_for_member(level: int | None, role: str | None) -> int:
    vip_quota = _vip_role_quota(role)
    if vip_quota is not None:
        return vip_quota
    rules = _quota_cfg().get('level_rules', {}) or {}
    if isinstance(rules, dict) and level is not None:
        for band, quota in rules.items():
            text = str(band or '').strip()
            if '-' not in text:
                continue
            left, right = text.split('-', 1)
            try:
                start = int(left.strip())
                end = int(right.strip())
                if start <= level <= end:
                    return int(quota)
            except Exception:
                continue
    return _default_quota()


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
    is_master = _is_master_user(uid)
    quota = UNLIMITED_QUOTA if is_master else quota_for_member(level if isinstance(level, int) else None, role)
    day = current_quota_day()
    usage = _load_json(USAGE_PATH, {})
    day_bucket = usage.get(day, {}) if isinstance(usage, dict) else {}
    item = day_bucket.get(_usage_key(gid, uid), {}) if isinstance(day_bucket, dict) else {}
    used = int((item.get('used') or 0) if isinstance(item, dict) else 0)
    remaining = UNLIMITED_QUOTA if is_master else max(0, quota - used)
    return {
        'ok': bool(level_info.get('ok')),
        'group_id': gid,
        'user_id': uid,
        'level': level if isinstance(level, int) else None,
        'role': role,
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


def check_group_level_quota(group_id: str | None, user_id: str | None, *, cost: int = 1) -> dict[str, Any]:
    cfg = _quota_cfg()
    if not bool(cfg.get('enabled', False)):
        return {'allowed': True, 'enabled': False}
    cost = max(1, int(cost or 1))
    snap = get_member_quota_snapshot(group_id, user_id, refresh_level=False)
    _log('group_quota_checked', {'group_id': snap.get('group_id'), 'user_id': snap.get('user_id'), 'quota': snap.get('quota'), 'used': snap.get('used'), 'cost': cost, 'level': snap.get('level'), 'role': snap.get('role')})
    if int(snap.get('quota', 0)) >= 0 and int(snap.get('used', 0)) + cost > int(snap.get('quota', 0)):
        _log('group_quota_exceeded', {'group_id': snap.get('group_id'), 'user_id': snap.get('user_id'), 'quota': snap.get('quota'), 'used': snap.get('used'), 'cost': cost, 'level': snap.get('level'), 'role': snap.get('role')})
        return {'allowed': False, **snap, 'cost': cost, 'enabled': True}
    _log('group_quota_allowed', {'group_id': snap.get('group_id'), 'user_id': snap.get('user_id'), 'quota': snap.get('quota'), 'used': snap.get('used'), 'cost': cost, 'level': snap.get('level'), 'role': snap.get('role')})
    return {'allowed': True, **snap, 'cost': cost, 'enabled': True}


def increment_group_level_usage(group_id: str | None, user_id: str | None, *, amount: int = 1) -> dict[str, Any]:
    amount = max(1, int(amount or 1))
    snap = get_member_quota_snapshot(group_id, user_id, refresh_level=False)
    if int(snap.get('quota', 0)) < 0:
        _log('group_quota_usage_skipped_unlimited', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'quota': snap.get('quota'), 'amount': amount})
        return snap
    usage = _load_json(USAGE_PATH, {})
    day = str(snap.get('date') or current_quota_day())
    key = _usage_key(group_id, user_id)
    usage.setdefault(day, {})
    usage[day][key] = {
        'used': int(snap.get('used', 0)) + amount,
        'quota': int(snap.get('quota', 0)),
        'level': snap.get('level'),
        'role': snap.get('role'),
        'updated_at': _now_utc().isoformat(),
    }
    _save_json(USAGE_PATH, usage)
    updated = get_member_quota_snapshot(group_id, user_id, refresh_level=False)
    _log('group_quota_usage_incremented', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'quota': updated.get('quota'), 'used': updated.get('used'), 'remaining': updated.get('remaining'), 'amount': amount})
    return updated


def quota_rules_text() -> str:
    cfg = _quota_cfg()
    lines = ['群等级额度规则：']
    rules = cfg.get('level_rules', {}) or {}
    for band, quota in rules.items():
        lines.append(f'{band}级：{quota}次/天')
    vip = cfg.get('vip_roles', {}) or {}
    if isinstance(vip, dict):
        for role, quota in vip.items():
            lines.append(f'{role}：{quota}次/天')
    lines.append('master：不限')
    lines.append(f'默认额度：{_default_quota()}次/天')
    return '\n'.join(lines)[:1400]


def is_group_level_command(text: str) -> bool:
    text = str(text or '').strip()
    if text in SELF_QUERY_COMMANDS or text in RULES_COMMANDS or text in RANK_COMMANDS:
        return True
    return any(text.startswith(prefix) for prefix in OTHER_QUERY_PREFIXES)
