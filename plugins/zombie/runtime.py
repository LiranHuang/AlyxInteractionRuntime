from __future__ import annotations

import json
import random
import re
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from alyx_plugin_sdk import FrameworkBridge
from alyx_interaction_runtime.app.config_service import get_state_root

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_DIR = get_state_root() / 'plugins' / 'zombie'
STATE_PATH = STATE_DIR / 'zombie_base.json'
LOCK_PATH = STATE_DIR / 'zombie_base.lock'
_FRAMEWORK: FrameworkBridge | None = None

ACTION_MAX = 5
MAX_FACILITY_LEVEL = 5
ACTION_RECOVER_SECONDS = 10 * 60
POOL_REPLENISH_SECONDS = 15 * 60
CONFLICT_WINDOW_SECONDS = 10
BEIJING = timezone(timedelta(hours=8))


def configure(*, framework: FrameworkBridge | None = None) -> None:
    global _FRAMEWORK
    _FRAMEWORK = framework


def configure_state_dir(state_dir: str | Path | None) -> None:
    global STATE_DIR, STATE_PATH, LOCK_PATH
    root = Path(state_dir) if state_dir else get_state_root() / 'plugins' / 'zombie'
    if not root.is_absolute():
        root = SERVICE_ROOT.parent / root
    STATE_DIR = root.resolve()
    STATE_PATH = STATE_DIR / 'zombie_base.json'
    LOCK_PATH = STATE_DIR / 'zombie_base.lock'


def _framework() -> FrameworkBridge:
    if _FRAMEWORK is None:
        raise RuntimeError('zombie framework bridge is not configured')
    return _FRAMEWORK

START_RESOURCES = {'food': 18, 'water': 18, 'medicine': 4, 'ammo': 8, 'materials': 12, 'power': 0}
RESOURCE_NAMES = {'food': '食物', 'water': '水', 'medicine': '药品', 'ammo': '弹药', 'materials': '建材', 'power': '电力'}

AREAS: dict[str, dict[str, Any]] = {
    '超市': {'risk': 2, 'cost': 1, 'loot': {'food': (4, 8), 'water': (2, 5)}, 'desc': '食物和饮水较多'},
    '医院': {'risk': 4, 'cost': 1, 'loot': {'medicine': (2, 5), 'materials': (0, 2)}, 'desc': '药品多但感染风险高'},
    '警局': {'risk': 5, 'cost': 1, 'loot': {'ammo': (3, 7), 'materials': (1, 3)}, 'desc': '弹药多，丧尸密度高'},
    '工地': {'risk': 3, 'cost': 1, 'loot': {'materials': (5, 10)}, 'desc': '建材稳定'},
    '居民区': {'risk': 3, 'cost': 1, 'loot': {'food': (1, 4), 'water': (1, 3), 'medicine': (0, 2)}, 'desc': '可能遇到幸存者'},
    '地铁站': {'risk': 6, 'cost': 2, 'loot': {'ammo': (2, 6), 'medicine': (1, 4), 'materials': (3, 8)}, 'desc': '高危高收益'},
}
AREA_ALIASES = {'市区': '居民区', '废弃超市': '超市', '医院区': '医院', '工地废墟': '工地', '地铁': '地铁站'}
AREA_POOL_CAPACITY = {
    '超市': {'food': 80, 'water': 50},
    '医院': {'medicine': 45, 'materials': 20},
    '警局': {'ammo': 55, 'materials': 25},
    '工地': {'materials': 100},
    '居民区': {'food': 40, 'water': 35, 'medicine': 18},
    '地铁站': {'ammo': 45, 'medicine': 25, 'materials': 70},
}
AREA_POOL_REPLENISH = {area: {key: max(1, amount // 10) for key, amount in stock.items()} for area, stock in AREA_POOL_CAPACITY.items()}

FACILITIES: dict[str, dict[str, Any]] = {
    '围墙': {'cost': {'materials': 8}, 'defense': 8, 'desc': '提高尸潮防御'},
    '温室农田': {'cost': {'materials': 10, 'water': 2}, 'daily': {'food': 4}, 'desc': '每日产出食物；独立于铁血农场'},
    '净水器': {'cost': {'materials': 10}, 'daily': {'water': 4}, 'desc': '每日产出水'},
    '医务室': {'cost': {'materials': 12, 'medicine': 2}, 'infection_down': 4, 'desc': '每日降低感染风险'},
    '弹药工坊': {'cost': {'materials': 14}, 'power_required': 1, 'daily': {'ammo': 2}, 'desc': '每日产出弹药；每级占用 1 电力'},
    '宿舍': {'cost': {'materials': 8}, 'capacity': 4, 'desc': '提高人口上限'},
    '瞭望塔': {'cost': {'materials': 10}, 'defense': 4, 'desc': '降低尸潮损失'},
    '发电机': {'cost': {'materials': 12}, 'power_capacity': 1, 'desc': '提供 1 点电力容量'},
    '广播站': {'cost': {'materials': 16}, 'power_required': 2, 'rescue_bonus': 1, 'desc': '提高救援成功率；占用 2 电力'},
}
FACILITY_ALIASES = {'农田': '温室农田', '菜园': '温室农田', '田': '温室农田', '水塔': '净水器'}

EVENTS_GOOD = [
    '在废车后备箱找到一箱罐头。', '雨水收集桶意外装满。', '老工程师修好了一段围栏。',
    '巡逻队发现一条安全小路。', '孩子们整理仓库，找出一包药。', '夜里很安静，大家终于睡了个整觉。',
]
EVENTS_BAD = [
    '腐烂气味引来一小群游荡者。', '仓库角落发现鼠患。', '一名队员高烧，感染风险上升。',
    '发电线路短路，抢修消耗建材。', '夜间争吵让士气下降。', '远处爆炸声惊动尸群。',
]


def _now() -> datetime:
    return datetime.now(BEIJING)


def _iso_now() -> str:
    return _now().isoformat(timespec='seconds')


def _today() -> str:
    return _now().date().isoformat()


def _parse_dt(value: Any) -> datetime | None:
    try:
        text = str(value or '').strip()
        return datetime.fromisoformat(text) if text else None
    except Exception:
        return None


@contextmanager
def _locked():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LOCK_PATH.touch(exist_ok=True)
    with LOCK_PATH.open('r+', encoding='utf-8') as fh:
        try:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass


def _empty() -> dict[str, Any]:
    return {'version': 1, 'bases': {}, 'groups': {}}


def _load() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return _empty()
    data = json.loads(STATE_PATH.read_text(encoding='utf-8') or '{}')
    if not isinstance(data, dict):
        raise ValueError('zombie_base_state_invalid')
    data.setdefault('version', 1)
    data.setdefault('bases', {})
    data.setdefault('groups', {})
    if not isinstance(data.get('bases'), dict):
        raise ValueError('zombie_base_bases_invalid')
    if not isinstance(data.get('groups'), dict):
        raise ValueError('zombie_base_groups_invalid')
    return data


def _save(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='zombie_base.', suffix='.tmp', dir=str(STATE_PATH.parent))
    try:
        with open(fd, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        Path(tmp).replace(STATE_PATH)
    finally:
        if Path(tmp).exists():
            try:
                Path(tmp).unlink()
            except Exception:
                pass


GLOBAL_GROUP_KEY = 'global'


def _base_key(ctx: dict[str, Any], uid: str) -> str:
    return str(uid or '').strip()


def _new_base(uid: str, name: str, ctx: dict[str, Any]) -> dict[str, Any]:
    return {
        'user_id': uid,
        'group_id': str(ctx.get('group_id') or ''),
        'name': name or uid,
        'day': 1,
        'last_settle_date': _today(),
        'created_at': _iso_now(),
        'updated_at': _iso_now(),
        'actions': ACTION_MAX,
        'action_updated_at': _iso_now(),
        'survivors': 6,
        'capacity': 10,
        'morale': 60,
        'infection': 0,
        'defense': 10,
        'resources': dict(START_RESOURCES),
        'facilities': {},
        'professions': {'士兵': 1, '医生': 0, '工程师': 0, '农夫': 1, '拾荒者': 1},
        'log': ['第1天：最后据点建立。'],
        'stats': {'explores': 0, 'rescues': 0, 'clears': 0, 'hordes_survived': 0, 'conflicts': 0, 'conflict_wins': 0},
        'allies': [],
    }


def _normalize_base(b: dict[str, Any], uid: str, name: str, ctx: dict[str, Any]) -> dict[str, Any]:
    b.setdefault('user_id', uid)
    b['name'] = name or str(b.get('name') or uid)
    b.setdefault('group_id', str(ctx.get('group_id') or ''))
    b['resources'] = {k: max(0, int((b.get('resources') or {}).get(k, START_RESOURCES.get(k, 0)) or 0)) for k in START_RESOURCES}
    b['survivors'] = max(0, int(b.get('survivors', 6) or 0))
    b['capacity'] = max(6, int(b.get('capacity', 10) or 10))
    b['morale'] = max(0, min(100, int(b.get('morale', 60) or 60)))
    b['infection'] = max(0, min(100, int(b.get('infection', 0) or 0)))
    b['defense'] = max(0, int(b.get('defense', 10) or 10))
    b['actions'] = max(0, min(ACTION_MAX, int(b.get('actions', ACTION_MAX) or 0)))
    b.setdefault('action_updated_at', _iso_now())
    b.setdefault('last_settle_date', _today())
    b.setdefault('day', 1)
    b['facilities'] = dict(b.get('facilities') or {})
    b['professions'] = dict(b.get('professions') or {})
    b['log'] = list(b.get('log') or [])[-8:]
    b['stats'] = dict(b.get('stats') or {})
    b['allies'] = sorted({str(x).strip() for x in (b.get('allies') or []) if str(x).strip()})
    _refresh_actions(b)
    _settle_days(b)
    return b


def _refresh_actions(b: dict[str, Any]) -> None:
    now = _now()
    current = max(0, min(ACTION_MAX, int(b.get('actions', ACTION_MAX) or 0)))
    anchor = _parse_dt(b.get('action_updated_at')) or now
    if current < ACTION_MAX:
        gained = max(0, int((now - anchor).total_seconds())) // ACTION_RECOVER_SECONDS
        if gained > 0:
            current = min(ACTION_MAX, current + gained)
            anchor = anchor + timedelta(seconds=gained * ACTION_RECOVER_SECONDS)
    else:
        anchor = now
    b['actions'] = current
    b['action_updated_at'] = anchor.isoformat(timespec='seconds')


def _consume_action(b: dict[str, Any], amount: int = 1) -> bool:
    _refresh_actions(b)
    before = int(b.get('actions', 0) or 0)
    if before < amount:
        return False
    after = before - amount
    b['actions'] = after
    if before >= ACTION_MAX and after < ACTION_MAX:
        b['action_updated_at'] = _iso_now()
    return True


def _next_action_text(b: dict[str, Any]) -> str:
    if int(b.get('actions', 0) or 0) >= ACTION_MAX:
        return '已满'
    anchor = _parse_dt(b.get('action_updated_at')) or _now()
    seconds = max(0, int(((anchor + timedelta(seconds=ACTION_RECOVER_SECONDS)) - _now()).total_seconds()))
    return f'约 {max(1, (seconds + 59) // 60)} 分钟后 +1'


def _power_capacity(b: dict[str, Any]) -> int:
    total = 0
    for name, level in (b.get('facilities') or {}).items():
        info = FACILITIES.get(name) or {}
        total += max(0, int(level or 0)) * max(0, int(info.get('power_capacity') or 0))
    return total


def _power_required_for(name: str, level: int) -> int:
    info = FACILITIES.get(name) or {}
    return max(0, int(level or 0)) * max(0, int(info.get('power_required') or 0))


def _power_used(b: dict[str, Any], *, override: tuple[str, int] | None = None) -> int:
    total = 0
    for name, raw_level in (b.get('facilities') or {}).items():
        level = max(0, int(raw_level or 0))
        if override and name == override[0]:
            level = max(0, int(override[1] or 0))
        total += _power_required_for(name, level)
    if override and override[0] not in (b.get('facilities') or {}):
        total += _power_required_for(override[0], override[1])
    return total


def _power_text(b: dict[str, Any]) -> str:
    return f'电力 {_power_used(b)}/{_power_capacity(b)}'


def _res_text(resources: dict[str, int], b: dict[str, Any] | None = None) -> str:
    parts = [f'{RESOURCE_NAMES[k]} {int(resources.get(k, 0))}' for k in ['food', 'water', 'medicine', 'ammo', 'materials']]
    parts.append(_power_text(b) if b is not None else f'电力 {int(resources.get("power", 0))}')
    return '｜'.join(parts)


def _facility_level(b: dict[str, Any], name: str) -> int:
    return max(0, int((b.get('facilities') or {}).get(name, 0) or 0))


def _daily_income(b: dict[str, Any]) -> dict[str, int]:
    income = {k: 0 for k in START_RESOURCES}
    for name, level in (b.get('facilities') or {}).items():
        info = FACILITIES.get(name) or {}
        for key, val in (info.get('daily') or {}).items():
            income[key] = income.get(key, 0) + int(val) * max(0, int(level or 0))
    farmers = max(0, int((b.get('professions') or {}).get('农夫', 0) or 0))
    if _facility_level(b, '温室农田') > 0:
        income['food'] += farmers
    return income


def _append_log(b: dict[str, Any], line: str) -> None:
    logs = list(b.get('log') or [])
    logs.append(str(line or '').strip())
    b['log'] = [x for x in logs if x][-8:]


def _group_id(ctx: dict[str, Any]) -> str:
    return str(ctx.get('group_id') or '').strip() or 'private'


def _group_state(data: dict[str, Any], group_id: str | None = None) -> dict[str, Any]:
    groups = data.setdefault('groups', {})
    gid = GLOBAL_GROUP_KEY
    g = groups.get(gid) if isinstance(groups.get(gid), dict) else {}
    g.setdefault('resource_pools', {})
    g.setdefault('explore_activity', {})
    groups[gid] = g
    _refresh_resource_pools(g)
    return g


def _new_area_pool(area: str) -> dict[str, Any]:
    return {'stock': dict(AREA_POOL_CAPACITY.get(area, {})), 'updated_at': _iso_now()}


def _refresh_area_pool(pool: dict[str, Any], area: str) -> dict[str, Any]:
    now = _now()
    stock = {k: max(0, int((pool.get('stock') or {}).get(k, 0) or 0)) for k in AREA_POOL_CAPACITY.get(area, {})}
    updated_at = _parse_dt(pool.get('updated_at')) or now
    ticks = max(0, int((now - updated_at).total_seconds())) // POOL_REPLENISH_SECONDS
    if ticks > 0:
        for key, amount in AREA_POOL_REPLENISH.get(area, {}).items():
            cap = int(AREA_POOL_CAPACITY.get(area, {}).get(key, 0) or 0)
            stock[key] = min(cap, int(stock.get(key, 0) or 0) + int(amount) * ticks)
        updated_at = updated_at + timedelta(seconds=ticks * POOL_REPLENISH_SECONDS)
    pool['stock'] = stock
    pool['updated_at'] = updated_at.isoformat(timespec='seconds')
    return pool


def _refresh_resource_pools(group_state: dict[str, Any]) -> None:
    pools = group_state.setdefault('resource_pools', {})
    for area in AREAS:
        pool = pools.get(area) if isinstance(pools.get(area), dict) else _new_area_pool(area)
        pools[area] = _refresh_area_pool(pool, area)


def _pool_summary(group_state: dict[str, Any]) -> str:
    _refresh_resource_pools(group_state)
    lines = ['【最后据点｜资源点】']
    pools = group_state.get('resource_pools') or {}
    for area in AREAS:
        stock = ((pools.get(area) or {}).get('stock') or {})
        bits = '、'.join(f'{RESOURCE_NAMES.get(k, k)}{int(v)}' for k, v in stock.items()) or '已搜空'
        lines.append(f'• {area}：{bits}')
    conflict_window = f'{CONFLICT_WINDOW_SECONDS} 秒' if CONFLICT_WINDOW_SECONDS < 60 else f'{CONFLICT_WINDOW_SECONDS // 60} 分钟'
    lines.append(f'资源点每 {POOL_REPLENISH_SECONDS // 60} 分钟补充一次；同区域 {conflict_window}内未结盟探索会交火。')
    return '\n'.join(lines)[:1200]


def _draw_from_pool(group_state: dict[str, Any], area: str, desired: dict[str, int]) -> tuple[dict[str, int], str]:
    _refresh_resource_pools(group_state)
    pool = (group_state.setdefault('resource_pools', {}).get(area) if isinstance(group_state.setdefault('resource_pools', {}).get(area), dict) else _new_area_pool(area))
    pool = _refresh_area_pool(pool, area)
    stock = pool.setdefault('stock', {})
    actual: dict[str, int] = {}
    limited = False
    for key, amount in desired.items():
        want = max(0, int(amount or 0))
        have = max(0, int(stock.get(key, 0) or 0))
        take = min(want, have)
        if take < want:
            limited = True
        if take > 0:
            actual[key] = take
            stock[key] = have - take
    group_state['resource_pools'][area] = pool
    if not actual:
        return {}, '该资源点暂时被搜空了'
    if limited:
        return actual, '资源点库存不足，实际收获减少'
    return actual, '资源点库存充足'


def _are_allied(a: dict[str, Any], a_uid: str, b: dict[str, Any], b_uid: str) -> bool:
    return str(b_uid) in {str(x) for x in (a.get('allies') or [])} and str(a_uid) in {str(x) for x in (b.get('allies') or [])}


def _recent_conflict(group_state: dict[str, Any], area: str, uid: str, base_key: str, b: dict[str, Any], bases: dict[str, Any]) -> str:
    now = _now()
    activity = group_state.setdefault('explore_activity', {})
    rows = [row for row in (activity.get(area) or []) if isinstance(row, dict)]
    fresh: list[dict[str, Any]] = []
    conflict_text = ''
    for row in rows:
        ts = _parse_dt(row.get('at'))
        other_uid = str(row.get('user_id') or '').strip()
        if not ts or (now - ts).total_seconds() > CONFLICT_WINDOW_SECONDS:
            continue
        fresh.append(row)
        if not other_uid or other_uid == uid or conflict_text:
            continue
        other_key = str(row.get('base_key') or '')
        other = bases.get(other_key) if isinstance(bases.get(other_key), dict) else None
        if not other or _are_allied(b, uid, other, other_uid):
            continue
        conflict_text = _resolve_conflict(b, uid, other, other_uid, str(row.get('name') or other.get('name') or other_uid), area)
    fresh.append({'user_id': uid, 'base_key': base_key, 'name': str(b.get('name') or uid), 'at': now.isoformat(timespec='seconds')})
    activity[area] = fresh[-12:]
    return conflict_text


def _resolve_conflict(b: dict[str, Any], uid: str, other: dict[str, Any], other_uid: str, other_name: str, area: str) -> str:
    rng = random.SystemRandom()
    my_power = int(b.get('defense', 0) or 0) + int((b.get('professions') or {}).get('士兵', 0) or 0) * 6 + min(8, int((b.get('resources') or {}).get('ammo', 0) or 0)) + rng.randint(0, 12)
    other_power = int(other.get('defense', 0) or 0) + int((other.get('professions') or {}).get('士兵', 0) or 0) * 6 + min(8, int((other.get('resources') or {}).get('ammo', 0) or 0)) + rng.randint(0, 12)
    b.setdefault('stats', {})['conflicts'] = int(b.setdefault('stats', {}).get('conflicts', 0) or 0) + 1
    other.setdefault('stats', {})['conflicts'] = int(other.setdefault('stats', {}).get('conflicts', 0) or 0) + 1
    my_ammo_spent = 1 if int((b.get('resources') or {}).get('ammo', 0) or 0) > 0 else 0
    other_ammo_spent = 1 if int((other.get('resources') or {}).get('ammo', 0) or 0) > 0 else 0
    my_med_spent = 1 if int((b.get('resources') or {}).get('medicine', 0) or 0) > 0 else 0
    other_med_spent = 1 if int((other.get('resources') or {}).get('medicine', 0) or 0) > 0 else 0
    if my_ammo_spent:
        b['resources']['ammo'] = max(0, int(b['resources'].get('ammo', 0) or 0) - my_ammo_spent)
    if other_ammo_spent:
        other['resources']['ammo'] = max(0, int(other['resources'].get('ammo', 0) or 0) - other_ammo_spent)
    if my_med_spent:
        b['resources']['medicine'] = max(0, int(b['resources'].get('medicine', 0) or 0) - my_med_spent)
    if other_med_spent:
        other['resources']['medicine'] = max(0, int(other['resources'].get('medicine', 0) or 0) - other_med_spent)
    cost_text = f'你消耗弹药 {my_ammo_spent}、药品 {my_med_spent}；对方消耗弹药 {other_ammo_spent}、药品 {other_med_spent}'
    if my_power >= other_power:
        b['morale'] = min(100, int(b.get('morale', 0) or 0) + 2)
        other['morale'] = max(0, int(other.get('morale', 0) or 0) - 3)
        b['stats']['conflict_wins'] = int(b['stats'].get('conflict_wins', 0) or 0) + 1
        text = f'交火：你在{area}遭遇 {other_name} 的搜刮队并压制对方，{cost_text}。'
    else:
        b['morale'] = max(0, int(b.get('morale', 0) or 0) - 3)
        other['morale'] = min(100, int(other.get('morale', 0) or 0) + 2)
        other['stats']['conflict_wins'] = int(other['stats'].get('conflict_wins', 0) or 0) + 1
        text = f'交火：你在{area}遭遇 {other_name} 的搜刮队，被对方压制，{cost_text}。'
    _append_log(b, text)
    _append_log(other, f'交火：{b.get("name") or uid} 的搜刮队进入{area}，双方发生冲突。')
    b['updated_at'] = _iso_now(); other['updated_at'] = _iso_now()
    return text


def _mention_targets(ctx: dict[str, Any], text: str) -> list[str]:
    out: list[str] = []
    for item in ctx.get('mentioned_users') or ctx.get('mentions') or []:
        if isinstance(item, dict):
            val = str(item.get('user_id') or item.get('id') or '').strip()
        else:
            val = str(item or '').strip()
        if val and val not in out:
            out.append(val)
    raw = re.sub(r'^(?:结盟|解除结盟|取消结盟)\s*', '', str(text or '').strip())
    digits = ''.join(ch for ch in raw if ch.isdigit())
    if digits and digits not in out:
        out.append(digits)
    return out[:3]


def _alliance_text(b: dict[str, Any]) -> str:
    allies = [str(x) for x in (b.get('allies') or []) if str(x).strip()]
    return '暂无盟友' if not allies else '、'.join(allies[:20])


def _set_alliance(b: dict[str, Any], uid: str, target_uid: str, bases: dict[str, Any], ctx: dict[str, Any], enabled: bool) -> str:
    if not target_uid or target_uid == uid:
        return '请指定一个其他玩家，例如：结盟 @用户。'
    target_key = _base_key(ctx, target_uid)
    target = bases.get(target_key) if isinstance(bases.get(target_key), dict) else _new_base(target_uid, target_uid, ctx)
    target = _normalize_base(target, target_uid, str(target.get('name') or target_uid), ctx)
    a = set(str(x) for x in (b.get('allies') or []) if str(x).strip())
    ta = set(str(x) for x in (target.get('allies') or []) if str(x).strip())
    if enabled:
        a.add(target_uid); ta.add(uid); verb = '已结盟'
    else:
        a.discard(target_uid); ta.discard(uid); verb = '已解除结盟'
    b['allies'] = sorted(a); target['allies'] = sorted(ta)
    bases[target_key] = target
    b['updated_at'] = _iso_now(); target['updated_at'] = _iso_now()
    return f'{verb}：{target.get("name") or target_uid}。结盟玩家在同一资源点探索不会触发交火。'


def _settle_days(b: dict[str, Any]) -> None:
    today = _today()
    last = str(b.get('last_settle_date') or today)
    if last >= today:
        return
    try:
        start = datetime.fromisoformat(last).date()
        end = datetime.fromisoformat(today).date()
    except Exception:
        b['last_settle_date'] = today
        return
    days = min(7, max(0, (end - start).days))
    for _ in range(days):
        _settle_one_day(b)
    b['last_settle_date'] = today


def _settle_one_day(b: dict[str, Any]) -> None:
    res = b.setdefault('resources', {})
    income = _daily_income(b)
    for key, val in income.items():
        res[key] = max(0, int(res.get(key, 0) or 0) + val)
    survivors = max(0, int(b.get('survivors', 0) or 0))
    food_need = survivors
    water_need = survivors
    food_short = max(0, food_need - int(res.get('food', 0) or 0))
    water_short = max(0, water_need - int(res.get('water', 0) or 0))
    res['food'] = max(0, int(res.get('food', 0) or 0) - food_need)
    res['water'] = max(0, int(res.get('water', 0) or 0) - water_need)
    if food_short or water_short:
        b['morale'] = max(0, int(b.get('morale', 0) or 0) - 5 - food_short - water_short)
        if food_short + water_short >= 4 and survivors > 1:
            b['survivors'] = survivors - 1
            _append_log(b, '补给不足，一名幸存者没能撑过夜晚。')
    else:
        b['morale'] = min(100, int(b.get('morale', 0) or 0) + 1)
    med_level = _facility_level(b, '医务室')
    b['infection'] = max(0, int(b.get('infection', 0) or 0) - med_level * 4)
    if int(b.get('infection', 0) or 0) >= 70 and int(res.get('medicine', 0) or 0) > 0:
        res['medicine'] = int(res.get('medicine', 0) or 0) - 1
        b['infection'] = max(0, int(b.get('infection', 0) or 0) - 12)
    if int(b.get('infection', 0) or 0) >= 90 and int(b.get('survivors', 0) or 0) > 1:
        b['survivors'] = int(b.get('survivors', 0) or 0) - 1
        b['infection'] = max(30, int(b.get('infection', 0) or 0) - 25)
        _append_log(b, '感染失控，基地失去一名幸存者。')
    b['day'] = int(b.get('day', 1) or 1) + 1
    if int(b.get('day', 1) or 1) % 7 == 0:
        _horde(b)


def _horde(b: dict[str, Any]) -> None:
    day = int(b.get('day', 1) or 1)
    strength = 18 + day * 2 + random.SystemRandom().randint(0, 8)
    soldiers = int((b.get('professions') or {}).get('士兵', 0) or 0)
    ammo = int((b.get('resources') or {}).get('ammo', 0) or 0)
    combat = int(b.get('defense', 0) or 0) + soldiers * 4 + min(ammo, 10)
    spent = min(ammo, max(2, strength // 8))
    b['resources']['ammo'] = max(0, ammo - spent)
    if combat >= strength:
        b['morale'] = min(100, int(b.get('morale', 0) or 0) + 6)
        b['stats']['hordes_survived'] = int(b['stats'].get('hordes_survived', 0) or 0) + 1
        _append_log(b, f'第{day}天尸潮：成功守住，消耗弹药 {spent}。')
    else:
        loss = min(3, max(1, (strength - combat) // 10 + 1))
        b['survivors'] = max(1, int(b.get('survivors', 0) or 0) - loss)
        b['morale'] = max(0, int(b.get('morale', 0) or 0) - 12)
        b['defense'] = max(0, int(b.get('defense', 0) or 0) - 5)
        _append_log(b, f'第{day}天尸潮：防线被突破，损失幸存者 {loss}，消耗弹药 {spent}。')


def _status(b: dict[str, Any]) -> str:
    fac = b.get('facilities') or {}
    fac_text = '、'.join(f'{name}Lv{lv}' for name, lv in fac.items() if int(lv or 0) > 0) or '暂无'
    prof = b.get('professions') or {}
    prof_text = '、'.join(f'{k}{v}' for k, v in prof.items() if int(v or 0) > 0) or '暂无'
    logs = '\n'.join(f'• {x}' for x in list(b.get('log') or [])[-4:]) or '• 暂无事件'
    return (
        f'【最后据点】{b.get("name", "幸存者")}｜第 {int(b.get("day", 1))} 天\n'
        f'行动力：{int(b.get("actions", 0))}/{ACTION_MAX}｜恢复：{_next_action_text(b)}\n'
        f'幸存者：{int(b.get("survivors", 0))}/{int(b.get("capacity", 0))}｜士气 {int(b.get("morale", 0))}｜感染 {int(b.get("infection", 0))}｜防御 {int(b.get("defense", 0))}\n'
        f'资源：{_res_text(b.get("resources") or {}, b)}\n'
        f'职业：{prof_text}\n设施：{fac_text}\n最近：\n{logs}\n'
        '指令：探索 <区域>｜建设 <设施>｜救援｜清剿｜末日帮助'
    )[:1300]


def _area_name(raw: str) -> str:
    text = re.sub(r'^[\s:：,，。.-]+|[\s:：,，。.-]+$', '', str(raw or '')).strip() or '超市'
    text = re.sub(r'^(?:去|前往|搜刮|探索)\s*', '', text).strip()
    text = re.sub(r'[\s:：,，。.-]+$', '', text).strip() or '超市'
    return AREA_ALIASES.get(text, text)


def _loot_roll(loot: dict[str, tuple[int, int]], bonus: int = 0) -> dict[str, int]:
    out: dict[str, int] = {}
    rng = random.SystemRandom()
    for key, bounds in loot.items():
        lo, hi = bounds
        val = rng.randint(int(lo), int(hi)) + max(0, bonus)
        if val > 0:
            out[key] = val
    return out


def _apply_resources(b: dict[str, Any], changes: dict[str, int]) -> None:
    res = b.setdefault('resources', {})
    for key, val in changes.items():
        res[key] = max(0, int(res.get(key, 0) or 0) + int(val))


def _changes_text(changes: dict[str, int]) -> str:
    return '、'.join(f'{RESOURCE_NAMES.get(k, k)}+{v}' for k, v in changes.items() if int(v) > 0) or '无'


def _resolve_explore_event(b: dict[str, Any], area: str, risk: int, event: str) -> str:
    res = b.setdefault('resources', {})
    stats = b.setdefault('stats', {})
    risk = max(1, int(risk or 1))
    if event in EVENTS_GOOD:
        b['morale'] = min(100, int(b.get('morale', 0) or 0) + 1)
        if '药' in event:
            res['medicine'] = int(res.get('medicine', 0) or 0) + 1
            return '结算：士气 +1，药品 +1。'
        if '围栏' in event:
            b['defense'] = min(999, int(b.get('defense', 0) or 0) + 1)
            return '结算：士气 +1，防御 +1。'
        return '结算：士气 +1。'
    if '游荡者' in event or '尸群' in event:
        needed = max(1, risk // 2) + (1 if risk >= 6 else 0)
        ammo = max(0, int(res.get('ammo', 0) or 0))
        spent = min(ammo, needed)
        if spent:
            res['ammo'] = ammo - spent
        if spent >= needed:
            b['morale'] = min(100, int(b.get('morale', 0) or 0) + 1)
            text = f'结算：消耗弹药 {spent} 压制尸群，士气 +1。'
        else:
            shortage = needed - spent
            infection_gain = shortage * 3
            morale_loss = max(1, shortage * 2)
            b['infection'] = min(100, int(b.get('infection', 0) or 0) + infection_gain)
            b['morale'] = max(0, int(b.get('morale', 0) or 0) - morale_loss)
            text = f'结算：弹药不足，消耗弹药 {spent}，感染 +{infection_gain}，士气 -{morale_loss}。'
        stats['zombie_encounters'] = int(stats.get('zombie_encounters', 0) or 0) + 1
        stats['explore_ammo_spent'] = int(stats.get('explore_ammo_spent', 0) or 0) + spent
        _append_log(b, f'探索{area}：{event}{text}')
        return text
    if '感染' in event or '高烧' in event:
        b['infection'] = min(100, int(b.get('infection', 0) or 0) + risk)
        med_spent = 1 if int(res.get('medicine', 0) or 0) > 0 else 0
        if med_spent:
            res['medicine'] = max(0, int(res.get('medicine', 0) or 0) - 1)
            b['infection'] = max(0, int(b.get('infection', 0) or 0) - 4)
        return f'结算：感染 +{risk}' + (f'，消耗药品 {med_spent} 稳住病情。' if med_spent else '。')
    if '鼠患' in event:
        lost = min(2, int(res.get('food', 0) or 0))
        res['food'] = max(0, int(res.get('food', 0) or 0) - lost)
        b['morale'] = max(0, int(b.get('morale', 0) or 0) - 1)
        return f'结算：食物 -{lost}，士气 -1。'
    if '建材' in event or '短路' in event:
        lost = min(2, int(res.get('materials', 0) or 0))
        res['materials'] = max(0, int(res.get('materials', 0) or 0) - lost)
        return f'结算：建材 -{lost}。'
    morale_loss = max(1, risk // 2)
    b['morale'] = max(0, int(b.get('morale', 0) or 0) - morale_loss)
    return f'结算：士气 -{morale_loss}。'

def _explore(data: dict[str, Any], bases: dict[str, Any], b: dict[str, Any], uid: str, ctx: dict[str, Any], arg: str) -> str:
    area = _area_name(arg)
    info = AREAS.get(area)
    if not info:
        return '未知区域喵。可探索：' + '、'.join(AREAS)
    cost = int(info.get('cost', 1) or 1)
    if not _consume_action(b, cost):
        return f'行动力不足，{_next_action_text(b)}。'
    group_state = _group_state(data, _group_id(ctx))
    scavenger = int((b.get('professions') or {}).get('拾荒者', 0) or 0)
    desired = _loot_roll(info.get('loot') or {}, bonus=scavenger)
    loot, pool_note = _draw_from_pool(group_state, area, desired)
    risk = int(info.get('risk', 1) or 1)
    event = random.SystemRandom().choice(EVENTS_GOOD if random.SystemRandom().random() > risk / 12 else EVENTS_BAD)
    _apply_resources(b, loot)
    event_text = _resolve_explore_event(b, area, risk, event)
    conflict_text = _recent_conflict(group_state, area, uid, _base_key(ctx, uid), b, bases)
    b['stats']['explores'] = int(b['stats'].get('explores', 0) or 0) + 1
    _append_log(b, f'探索{area}：{_changes_text(loot)}。')
    b['updated_at'] = _iso_now()
    conflict_line = f'\n{conflict_text}' if conflict_text else ''
    return f'【最后据点｜探索{area}】\n收获：{_changes_text(loot)}\n资源点：{pool_note}\n事件：{event}{event_text}{conflict_line}\n行动力：{int(b.get("actions", 0))}/{ACTION_MAX}｜恢复：{_next_action_text(b)}'

def _can_pay(b: dict[str, Any], cost: dict[str, int]) -> bool:
    res = b.get('resources') or {}
    return all(int(res.get(k, 0) or 0) >= int(v) for k, v in cost.items())


def _pay(b: dict[str, Any], cost: dict[str, int]) -> None:
    for key, val in cost.items():
        b['resources'][key] = max(0, int(b['resources'].get(key, 0) or 0) - int(val))


def _build(b: dict[str, Any], arg: str) -> str:
    name = FACILITY_ALIASES.get(str(arg or '').strip(), str(arg or '').strip())
    if not name:
        return '请指定设施，例如：建设 围墙 / 建设 温室农田 / 建设 净水器。'
    info = FACILITIES.get(name)
    if not info:
        return '未知设施喵。可建设：' + '、'.join(FACILITIES)
    level = _facility_level(b, name)
    if level >= MAX_FACILITY_LEVEL:
        return f'{name} 已达到 Lv{MAX_FACILITY_LEVEL} 上限喵。'
    multiplier = level + 1
    cost = {k: int(v) * multiplier for k, v in (info.get('cost') or {}).items()}
    if not _can_pay(b, cost):
        need = '、'.join(f'{RESOURCE_NAMES.get(k, k)}{v}' for k, v in cost.items())
        return f'资源不足，建设/升级 {name} 需要：{need}。'
    next_level = level + 1
    next_power_used = _power_used(b, override=(name, next_level))
    capacity_after = _power_capacity(b) + (int(info.get('power_capacity') or 0) if name not in (b.get('facilities') or {}) else int(info.get('power_capacity') or 0))
    if next_power_used > capacity_after:
        return f'电力容量不足，建设/升级 {name} 后需要占用 {next_power_used}/{capacity_after} 电力。先建设或升级发电机喵。'
    _pay(b, cost)
    b['facilities'][name] = level + 1
    if info.get('defense'):
        b['defense'] = int(b.get('defense', 0) or 0) + int(info['defense'])
    if info.get('capacity'):
        b['capacity'] = int(b.get('capacity', 0) or 0) + int(info['capacity'])
    _append_log(b, f'{name} 升至 Lv{level + 1}。')
    b['updated_at'] = _iso_now()
    return f'【最后据点｜建设】{name} 升至 Lv{level + 1}。\n说明：{info.get("desc", "")}\n资源：{_res_text(b.get("resources") or {}, b)}'


def _rescue(b: dict[str, Any]) -> str:
    cap_left = int(b.get('capacity', 0) or 0) - int(b.get('survivors', 0) or 0)
    if cap_left <= 0:
        return '宿舍容量已满，先建设/升级宿舍喵。'
    if not _consume_action(b, 1):
        return f'行动力不足，{_next_action_text(b)}。'
    chance = 0.35 + 0.08 * _facility_level(b, '广播站')
    if random.SystemRandom().random() < chance:
        gained = min(cap_left, random.SystemRandom().randint(1, 2))
        b['survivors'] = int(b.get('survivors', 0) or 0) + gained
        prof = random.SystemRandom().choice(['士兵', '医生', '工程师', '农夫', '拾荒者'])
        b.setdefault('professions', {})[prof] = int(b.setdefault('professions', {}).get(prof, 0) or 0) + 1
        b['morale'] = min(100, int(b.get('morale', 0) or 0) + 4)
        _append_log(b, f'救回 {gained} 名幸存者，其中一名是{prof}。')
        reply = f'救援成功：幸存者 +{gained}，新增职业 {prof}。'
    else:
        b['infection'] = min(100, int(b.get('infection', 0) or 0) + 4)
        reply = '救援队只找到废弃营地，感染风险 +4。'
    b['stats']['rescues'] = int(b['stats'].get('rescues', 0) or 0) + 1
    b['updated_at'] = _iso_now()
    return f'【最后据点｜救援】{reply}\n行动力：{int(b.get("actions", 0))}/{ACTION_MAX}'


def _clear(b: dict[str, Any]) -> str:
    if not _consume_action(b, 1):
        return f'行动力不足，{_next_action_text(b)}。'
    soldiers = int((b.get('professions') or {}).get('士兵', 0) or 0)
    ammo = int((b.get('resources') or {}).get('ammo', 0) or 0)
    spend = min(ammo, 2 + soldiers)
    b['resources']['ammo'] = max(0, ammo - spend)
    power = int(b.get('defense', 0) or 0) + soldiers * 5 + spend * 3
    target = 18 + random.SystemRandom().randint(0, 12)
    if power >= target:
        b['defense'] = int(b.get('defense', 0) or 0) + 2
        b['morale'] = min(100, int(b.get('morale', 0) or 0) + 3)
        b['infection'] = max(0, int(b.get('infection', 0) or 0) - 3)
        text = f'清剿成功，防御 +2，感染 -3，消耗弹药 {spend}。'
    else:
        b['morale'] = max(0, int(b.get('morale', 0) or 0) - 4)
        b['infection'] = min(100, int(b.get('infection', 0) or 0) + 6)
        text = f'清剿受挫，感染 +6，士气 -4，消耗弹药 {spend}。'
    b['stats']['clears'] = int(b['stats'].get('clears', 0) or 0) + 1
    _append_log(b, text)
    b['updated_at'] = _iso_now()
    return f'【最后据点｜清剿】{text}\n行动力：{int(b.get("actions", 0))}/{ACTION_MAX}'


def _warehouse(b: dict[str, Any]) -> str:
    income = _daily_income(b)
    income_text = '、'.join(f'{RESOURCE_NAMES[k]}+{v}/日' for k, v in income.items() if v > 0) or '暂无稳定产出'
    return f'【最后据点｜仓库】\n库存：{_res_text(b.get("resources") or {}, b)}\n稳定产出：{income_text}'


def _survivors(b: dict[str, Any]) -> str:
    prof = b.get('professions') or {}
    prof_text = '、'.join(f'{k}：{v}' for k, v in prof.items() if int(v or 0) > 0) or '暂无职业加成'
    return f'【最后据点｜幸存者】\n人数：{int(b.get("survivors", 0))}/{int(b.get("capacity", 0))}\n职业：{prof_text}\n士气：{int(b.get("morale", 0))}｜感染：{int(b.get("infection", 0))}'


def _help(expanded: bool = False) -> str:
    if not expanded:
        return (
            '【最后据点｜新手教学】\n\n'
            '故事背景\n'
            '旧城区失联后，零散幸存者把废弃设施改成最后据点。你是据点指挥官，要在尸潮、感染和资源枯竭之间，把大家多带过一天。\n\n'
            '怎么开始\n'
            '1. 发送“基地”建立并查看你的据点。\n'
            '2. 前期优先“探索 超市”拿食物和水。\n'
            '3. 有建材后“建设 温室农田”或“建设 净水器”。\n'
            '4. 感染高就“清剿”或建设“医务室”；人口不够再“救援”。\n\n'
            '常用指令\n'
            '• 基地 / 我的基地 / 末日：查看状态\n'
            '• 探索 <区域>：超市、医院、警局、工地、居民区、地铁站\n'
            '• 建设 <设施>：围墙、温室农田、净水器、医务室、宿舍等\n'
            '• 救援：寻找幸存者和职业成员\n'
            '• 清剿：消耗弹药降低感染并加强防线\n'
            '• 基地仓库 / 幸存者：查看资源和人口\n'
            '• 资源点：查看全局共享区域库存\n'
            '• 结盟 @用户 / 我的盟友：避免同区域探索交火\n\n'
            '示例\n'
            '• 基地\n'
            '• 探索 超市\n'
            '• 建设 温室农田\n'
            '• 清剿\n\n'
            '说明：这里的“温室农田”只属于最后据点，和铁血农场完全隔离。\n'
            '发送“末日帮助 展开”查看完整设施。'
        )[:1200]
    facilities = '\n'.join(f'• {name}：{info["desc"]}' for name, info in FACILITIES.items())
    areas = '\n'.join(f'• {name}：{info["desc"]}｜风险 {info["risk"]}' for name, info in AREAS.items())
    return (
        f'【最后据点完整说明】\n\n故事背景：旧城区失联，广播里只剩断续求救。你带着一小队幸存者占下废弃据点，白天外出搜刮、建设设施、救援同伴，夜里守住围墙，熬过每 7 天一次的尸潮。每个决定都会影响食物、水、士气、感染和防御。\n\n区域：\n{areas}\n\n设施：\n{facilities}\n\n'
        '规则：建筑最高 Lv5；行动力上限 5，每 10 分钟恢复 1；高危探索会消耗弹药压制丧尸。幸存者每日消耗食物和水；补给不足会降低士气，严重时减员。感染过高会消耗药品或造成人员损失。'
        '资源点为全局共享库存，每 15 分钟补充；同一区域 10 秒内未结盟玩家同时探索会交火。'
        '围墙/瞭望塔提升防御；温室农田产食物，净水器产水，医务室降感染，发电机提供电力容量，弹药工坊和广播站占用电力。'
        '本技能独立使用 `zombie_base.json`，不读取、不写入铁血农场状态。'
    )[:1500]


def _extract_arg(text: str, prefixes: tuple[str, ...]) -> str:
    raw = str(text or '').strip()
    for prefix in prefixes:
        if raw.startswith(prefix):
            return raw[len(prefix):].strip()
    return ''


def _is_zombie_build_command(text: str) -> bool:
    raw = str(text or '').strip()
    if raw.startswith(('升级建筑', '农场升级建筑', '农场升级')):
        return False
    if not raw.startswith(('建设', '升级')):
        return False
    arg = _extract_arg(raw, ('建设', '升级'))
    if not arg:
        return True
    name = FACILITY_ALIASES.get(arg.strip(), arg.strip())
    return name in FACILITIES


def try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ctx = context or {}
    text = str(content or '').strip()
    if not text:
        return None
    help_aliases = {'末日帮助', '基地帮助', '最后据点帮助', 'help 末日', '帮助 末日', 'help 最后据点', '帮助 最后据点'}
    command_aliases = {'末日', '基地', '我的基地', '最后据点', '基地状态'}
    starts = ('探索', '搜刮', '救援', '清剿', '结盟', '解除结盟', '取消结盟')
    passive = {'基地仓库', '末日仓库', '基地资源', '幸存者', '基地幸存者', '资源点', '资源池', '我的盟友', '盟友'}
    if text not in command_aliases and text not in passive and text.replace(' 展开', '') not in help_aliases and not text.startswith(starts) and not _is_zombie_build_command(text):
        return None
    if str(ctx.get('scene') or '') == 'group' and not _framework().feature_enabled(str(ctx.get('group_id') or ''), 'zombie_base'):
        return {'handled': True, 'reply': '最后据点暂未在本群开启喵。', 'action': 'zombie_base_disabled'}
    uid = str(ctx.get('user_id') or '').strip()
    if not uid:
        return {'handled': True, 'reply': '没有识别到玩家身份喵。', 'action': 'zombie_base_no_user'}
    name = str(ctx.get('sender_card') or ctx.get('nickname') or ctx.get('name') or uid)
    if text.replace(' 展开', '') in help_aliases:
        return {'handled': True, 'reply': _help('展开' in text), 'action': 'zombie_base_help'}
    with _locked():
        data = _load()
        key = _base_key(ctx, uid)
        bases = data.setdefault('bases', {})
        b = bases.get(key) if isinstance(bases.get(key), dict) else _new_base(uid, name, ctx)
        b = _normalize_base(b, uid, name, ctx)
        group_state = _group_state(data, _group_id(ctx))
        if text in command_aliases:
            reply = _status(b)
        elif text in {'基地仓库', '末日仓库', '基地资源'}:
            reply = _warehouse(b)
        elif text in {'幸存者', '基地幸存者'}:
            reply = _survivors(b)
        elif text in {'资源点', '资源池'}:
            reply = _pool_summary(group_state)
        elif text in {'我的盟友', '盟友'}:
            reply = f'【最后据点｜盟友】{_alliance_text(b)}'
        elif text.startswith(('结盟', '解除结盟', '取消结盟')):
            targets = _mention_targets(ctx, text)
            enabled = text.startswith('结盟')
            reply = _set_alliance(b, uid, targets[0] if targets else '', bases, ctx, enabled)
        elif text.startswith(('探索', '搜刮')):
            reply = _explore(data, bases, b, uid, ctx, _extract_arg(text, ('探索', '搜刮')))
        elif _is_zombie_build_command(text):
            reply = _build(b, _extract_arg(text, ('建设', '升级')))
        elif text.startswith('救援'):
            reply = _rescue(b)
        elif text.startswith('清剿'):
            reply = _clear(b)
        else:
            reply = _help(False)
        b['updated_at'] = _iso_now()
        bases[key] = b
        _save(data)
    return {'handled': True, 'reply': reply, 'action': 'zombie_base'}
