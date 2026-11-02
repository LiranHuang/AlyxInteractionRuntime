from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from alyx_plugin_sdk import FrameworkBridge
from alyx_interaction_runtime.app.config_service import get_state_root


SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_DIR = get_state_root() / 'plugins' / 'economy' / 'group_level_quota'
USAGE_PATH = STATE_DIR / 'usage.json'
CACHE_PATH = STATE_DIR / 'member_level_cache.json'
CACHE_TTL_SECONDS = 6 * 3600
DEFAULT_TZ = 'Asia/Shanghai'
MASTER_USER_ID = '534612161'
UNLIMITED_QUOTA = -1

SELF_QUERY_COMMANDS = {'查我的群等级', '我的群等级'}
RULES_COMMANDS = {'群等级额度', '每日对话次数规则'}
RANK_COMMANDS = {'查本群等级排行'}
OTHER_QUERY_PREFIXES = ('查群等级',)

_FRAMEWORK: FrameworkBridge | None = None


def configure(*, framework: FrameworkBridge | None = None) -> None:
    global _FRAMEWORK
    _FRAMEWORK = framework


def _framework() -> FrameworkBridge:
    if _FRAMEWORK is None:
        raise RuntimeError('economy group-level quota framework bridge is not configured')
    return _FRAMEWORK


def _log(event_type: str, payload: dict[str, Any]) -> None:
    _framework().audit(event_type, **dict(payload))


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


def _policy_cfg(config: dict[str, Any] | None = None) -> dict[str, Any]:
    return dict(config) if isinstance(config, dict) else {}


def _quota_tz(config: dict[str, Any] | None = None) -> ZoneInfo:
    name = str(_policy_cfg(config).get('reset_timezone') or DEFAULT_TZ).strip() or DEFAULT_TZ
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo(DEFAULT_TZ)


def current_quota_day(config: dict[str, Any] | None = None) -> str:
    return datetime.now(_quota_tz(config)).date().isoformat()


def _usage_key(group_id: str | None, user_id: str | None) -> str:
    return f'group:{str(group_id or "").strip()}:user:{str(user_id or "").strip()}'


def _parse_level_value(value: Any) -> int | None:
    if value is None:
        return None
    digits = ''.join(ch for ch in str(value).strip() if ch.isdigit())
    try:
        return int(digits) if digits else None
    except Exception:
        return None


def _default_quota(config: dict[str, Any] | None = None) -> int:
    try:
        return int(_policy_cfg(config).get('default_daily_quota') or 5)
    except Exception:
        return 5


def _is_master_user(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    return bool(uid) and (uid == MASTER_USER_ID or _framework().is_system_master(uid))


def _vip_role_quota(role: str | None, config: dict[str, Any] | None = None) -> int | None:
    vip = _policy_cfg(config).get('vip_roles') or {}
    if not isinstance(vip, dict):
        return None
    try:
        return int(vip[str(role or '').strip().lower()])
    except (KeyError, TypeError, ValueError):
        return None


def quota_for_member(level: int | None, role: str | None, config: dict[str, Any] | None = None) -> int:
    vip_quota = _vip_role_quota(role, config)
    if vip_quota is not None:
        return vip_quota
    rules = _policy_cfg(config).get('level_rules') or {}
    if isinstance(rules, dict) and level is not None:
        for band, quota in rules.items():
            try:
                left, right = str(band).split('-', 1)
                if int(left.strip()) <= level <= int(right.strip()):
                    return int(quota)
            except (TypeError, ValueError):
                continue
    return _default_quota(config)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _fetch_group_member_info(group_id: str, user_id: str, *, refresh: bool) -> dict[str, Any]:
    _log('group_member_info_fetch_started', {'group_id': group_id, 'user_id': user_id, 'no_cache': refresh})
    try:
        response = _framework().group_member_info(group_id, user_id, refresh=refresh)
    except Exception as exc:
        _log('group_member_info_fetch_failed', {'group_id': group_id, 'user_id': user_id, 'error': exc.__class__.__name__})
        return {'ok': False, 'error': 'fetch_failed'}
    body = response.get('body') if isinstance(response.get('body'), dict) else response.get('data')
    if isinstance(body, dict) and isinstance(body.get('data'), dict):
        body = body['data']
    if not bool(response.get('ok')) or not isinstance(body, dict):
        _log('group_member_info_fetch_failed', {'group_id': group_id, 'user_id': user_id, 'error': str(response.get('error') or 'invalid_payload')[:120]})
        return {'ok': False, 'error': 'fetch_failed'}
    item = {
        'group_id': group_id,
        'user_id': str(body.get('user_id') or user_id),
        'nickname': str(body.get('nickname') or ''),
        'card': str(body.get('card') or ''),
        'role': str(body.get('role') or 'member'),
        'level': _parse_level_value(body.get('level')),
        'level_raw': body.get('level'),
        'title': str(body.get('title') or ''),
        'join_time': body.get('join_time'),
        'last_sent_time': body.get('last_sent_time'),
        'fetched_at': _now_utc().isoformat(),
    }
    _log('group_member_info_fetch_success', {'group_id': group_id, 'user_id': user_id, 'level': item['level'], 'role': item['role']})
    return {'ok': True, 'data': item}


def get_member_level_info(group_id: str | None, user_id: str | None, *, refresh: bool = False) -> dict[str, Any]:
    gid, uid = str(group_id or '').strip(), str(user_id or '').strip()
    if not gid or not uid:
        return {'ok': False, 'error': 'missing_target'}
    cache = _load_json(CACHE_PATH, {})
    key = _usage_key(gid, uid)
    cached = cache.get(key) if isinstance(cache, dict) else None
    if isinstance(cached, dict) and not refresh:
        try:
            age = (_now_utc() - datetime.fromisoformat(str(cached.get('fetched_at') or ''))).total_seconds()
        except Exception:
            age = CACHE_TTL_SECONDS + 1
        if age <= CACHE_TTL_SECONDS:
            _log('group_level_cache_hit', {'group_id': gid, 'user_id': uid, 'level': cached.get('level'), 'role': cached.get('role')})
            return {'ok': True, 'data': cached, 'source': 'cache'}
    fetched = _fetch_group_member_info(gid, uid, refresh=refresh)
    if not fetched.get('ok'):
        return fetched
    item = fetched.get('data') or {}
    cache = cache if isinstance(cache, dict) else {}
    cache[key] = item
    _save_json(CACHE_PATH, cache)
    return {'ok': True, 'data': item, 'source': 'live'}


def get_member_quota_snapshot(group_id: str | None, user_id: str | None, *, refresh_level: bool = False, config: dict[str, Any] | None = None) -> dict[str, Any]:
    gid, uid = str(group_id or '').strip(), str(user_id or '').strip()
    level_info = get_member_level_info(gid, uid, refresh=refresh_level)
    member = level_info.get('data') if isinstance(level_info.get('data'), dict) else {}
    role = str(member.get('role') or 'member')
    level = member.get('level')
    is_master = _is_master_user(uid)
    quota = UNLIMITED_QUOTA if is_master else quota_for_member(level if isinstance(level, int) else None, role, config)
    day = current_quota_day(config)
    usage = _load_json(USAGE_PATH, {})
    bucket = usage.get(day, {}) if isinstance(usage, dict) else {}
    item = bucket.get(_usage_key(gid, uid), {}) if isinstance(bucket, dict) else {}
    used = int(item.get('used') or 0) if isinstance(item, dict) else 0
    return {'ok': bool(level_info.get('ok')), 'group_id': gid, 'user_id': uid, 'level': level if isinstance(level, int) else None, 'role': role, 'is_master': is_master, 'quota': quota, 'used': used, 'remaining': UNLIMITED_QUOTA if is_master else max(0, quota - used), 'level_available': bool(level_info.get('ok')) and isinstance(level, int), 'level_unavailable': not (bool(level_info.get('ok')) and isinstance(level, int)), 'member': member, 'error': level_info.get('error') if not level_info.get('ok') else '', 'source': level_info.get('source', 'fallback'), 'date': day}


def check_group_level_quota(group_id: str | None, user_id: str | None, *, config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = _policy_cfg(config)
    if not bool(cfg.get('enabled', False)):
        return {'allowed': True, 'enabled': False}
    snap = get_member_quota_snapshot(group_id, user_id, config=cfg)
    allowed = int(snap.get('quota', 0)) < 0 or int(snap.get('used', 0)) < int(snap.get('quota', 0))
    _log('group_quota_checked', {'group_id': snap.get('group_id'), 'user_id': snap.get('user_id'), 'allowed': allowed, 'quota': snap.get('quota'), 'used': snap.get('used'), 'level': snap.get('level'), 'role': snap.get('role')})
    _log('group_quota_allowed' if allowed else 'group_quota_exceeded', {'group_id': snap.get('group_id'), 'user_id': snap.get('user_id'), 'quota': snap.get('quota'), 'used': snap.get('used'), 'level': snap.get('level'), 'role': snap.get('role')})
    return {'allowed': allowed, **snap, 'enabled': True}


def increment_group_level_usage(group_id: str | None, user_id: str | None, *, config: dict[str, Any] | None = None) -> dict[str, Any]:
    snap = get_member_quota_snapshot(group_id, user_id, config=config)
    if int(snap.get('quota', 0)) < 0:
        _log('group_quota_usage_skipped_unlimited', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'quota': snap.get('quota')})
        return snap
    usage = _load_json(USAGE_PATH, {})
    usage = usage if isinstance(usage, dict) else {}
    day, key = str(snap.get('date') or current_quota_day(config)), _usage_key(group_id, user_id)
    usage.setdefault(day, {})[key] = {'used': int(snap.get('used', 0)) + 1, 'quota': int(snap.get('quota', 0)), 'level': snap.get('level'), 'role': snap.get('role'), 'updated_at': _now_utc().isoformat()}
    _save_json(USAGE_PATH, usage)
    updated = get_member_quota_snapshot(group_id, user_id, config=config)
    _log('group_quota_usage_incremented', {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'quota': updated.get('quota'), 'used': updated.get('used'), 'remaining': updated.get('remaining')})
    return updated


def quota_rules_text(config: dict[str, Any] | None = None) -> str:
    cfg = _policy_cfg(config)
    lines = ['群等级额度规则：']
    level_rules = cfg.get('level_rules')
    for band, quota in (level_rules.items() if isinstance(level_rules, dict) else ()):
        lines.append(f'{band}级：{quota}次/天')
    vip_roles = cfg.get('vip_roles')
    for role, quota in (vip_roles.items() if isinstance(vip_roles, dict) else ()):
        lines.append(f'{role}：{quota}次/天')
    lines.extend(['master：不限', f'默认额度：{_default_quota(cfg)}次/天'])
    return '\n'.join(lines)[:1400]


def is_group_level_command(text: str) -> bool:
    raw = str(text or '').strip()
    return raw in SELF_QUERY_COMMANDS | RULES_COMMANDS | RANK_COMMANDS or any(raw.startswith(prefix) for prefix in OTHER_QUERY_PREFIXES)


def _strip_mentions(text: str, context: dict[str, Any]) -> str:
    result = str(text or '')
    for segment in context.get('message_segments', []) or []:
        if not isinstance(segment, dict) or segment.get('type') != 'at':
            continue
        data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
        for token in (data.get('name'), data.get('qq'), data.get('display')):
            if str(token or '').strip():
                result = result.replace(f'@{str(token).strip()}', '')
    return result.strip()


def _mentioned_users(context: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for segment in context.get('message_segments', []) or []:
        if isinstance(segment, dict) and segment.get('type') == 'at':
            data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
            user_id = str(data.get('qq') or '').strip()
            if user_id and user_id != '2267236706' and user_id not in ids:
                ids.append(user_id)
    return ids


def _format_snapshot(snapshot: dict[str, Any], *, own: bool) -> str:
    subject = '你的本群等级' if own else '该成员本群等级'
    if snapshot.get('level_unavailable'):
        return f'我查到了群成员信息，但 SnowLuma 没有返回群等级字段喵。当前按默认额度 {snapshot.get("quota", 5)} 次计算。\n今日已用：{snapshot.get("used", 0)} 次\n剩余：{snapshot.get("remaining", 0)} 次'
    lines = [f'{subject}：{snapshot.get("level")}', f'今日额度：{snapshot.get("quota")} 次', f'今日已用：{snapshot.get("used")} 次']
    if own:
        lines.append(f'剩余：{snapshot.get("remaining")} 次')
    return '\n'.join(lines)


def try_handle_command(content: str, context: dict[str, Any] | None = None, *, config: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ctx, text = context or {}, str(content or '').strip()
    if str(ctx.get('scene') or '') != 'group' or not is_group_level_command(text):
        return None
    group_id, user_id = str(ctx.get('group_id') or '').strip(), str(ctx.get('user_id') or '').strip()
    _log('group_level_query_requested', {'group_id': group_id, 'user_id': user_id, 'content': text[:120]})
    if text in RULES_COMMANDS:
        return {'handled': True, 'reply': quota_rules_text(config)}
    if text in RANK_COMMANDS:
        if not _framework().is_leader_or_above(user_id):
            return {'handled': True, 'reply': '这个功能现在只对团长及以上开放喵。'}
        return {'handled': True, 'reply': '本群等级排行功能先设计了，第一版还没上线喵。'}
    if text in SELF_QUERY_COMMANDS:
        return {'handled': True, 'reply': _format_snapshot(get_member_quota_snapshot(group_id, user_id, refresh_level=True, config=config), own=True)}
    mentions = _mentioned_users(ctx)
    if len(mentions) > 1:
        return {'handled': True, 'reply': '一次只能查一个成员的群等级喵。'}
    target = mentions[0] if mentions else ''.join(ch for ch in _strip_mentions(next((text[len(prefix):].strip() for prefix in OTHER_QUERY_PREFIXES if text.startswith(prefix)), text), ctx) if ch.isdigit())
    if not target:
        return {'handled': True, 'reply': '请 @一个成员或给我一个 QQ 号喵。'}
    return {'handled': True, 'reply': _format_snapshot(get_member_quota_snapshot(group_id, target, refresh_level=True, config=config), own=False)}
