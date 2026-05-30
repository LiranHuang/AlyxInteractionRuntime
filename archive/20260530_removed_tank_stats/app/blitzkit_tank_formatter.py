from __future__ import annotations

import json
from pathlib import Path
from typing import Any

LOG_PATH = Path(__file__).resolve().parents[1] / 'logs/qqagent.log'


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _fmt(value: Any, suffix: str = '', default: str = '暂无') -> str:
    if value is None or value == '' or value == []:
        return default
    try:
        if isinstance(value, float):
            return f'{value:.2f}{suffix}'
        if isinstance(value, int):
            return f'{value:,}{suffix}'
        return f'{value}{suffix}'
    except Exception:
        return default


def _fmt_pen(pens: list[int] | None) -> str:
    if not pens:
        return '暂无'
    return ' / '.join(str(int(x)) for x in pens[:3])


def _fmt_shells(shells: list[dict[str, Any]] | None) -> str:
    if not shells:
        return '暂无'
    parts = []
    for s in shells[:3]:
        if not isinstance(s, dict):
            continue
        t = str(s.get('type') or s.get('name') or 'SHELL')
        d = _fmt(s.get('damage'))
        p = _fmt(s.get('penetration'))
        v = _fmt(s.get('velocity'))
        parts.append(f'{t} {d}/{p}/{v}')
    return '，'.join(parts) if parts else '暂无'


def format_basic_reply(tank: dict[str, Any]) -> str:
    stats = tank.get('stats') if isinstance(tank.get('stats'), dict) else {}
    name = str(tank.get('canonical_name') or '未知坦克')
    tier = str(tank.get('tier') or '未知')
    nation = str(tank.get('nation_label') or tank.get('nation') or '未知')
    ttype = str(tank.get('tank_type_label') or tank.get('tank_type') or '未知')

    lines = [f'{name} / {tier}级 {nation} {ttype}']
    lines += [
        '', '火力：',
        f"单发：{_fmt(stats.get('alpha'))}",
        f"穿深：{_fmt_pen(stats.get('penetration'))}",
        f"弹种：{_fmt_shells(stats.get('shells'))}",
        f"DPM：{_fmt(stats.get('dpm'))}",
        f"装填：{_fmt(stats.get('reload_s'), 's')}",
        f"弹夹装填：{_fmt(stats.get('clip_reload_s'), 's')}",
        f"弹间装填：{_fmt(stats.get('intraclip_s'), 's')}",
        f"精度：{_fmt(stats.get('accuracy'))}",
        f"移动扩圈：{_fmt(stats.get('dispersion_move'))}",
        f"瞄准：{_fmt(stats.get('aim_time_s'), 's')}",
        f"俯角：{_fmt(stats.get('gun_depression_deg'), '°')}",
        '', '机动：',
        f"极速：{_fmt(stats.get('top_speed_kmh'), ' km/h')}",
        f"倒车：{_fmt(stats.get('reverse_speed_kmh'), ' km/h')}",
        f"推重比：{_fmt(stats.get('power_to_weight'))}",
        f"发动机：{_fmt(stats.get('engine_power_hp'), ' hp')}",
        f"车体转速：{_fmt(stats.get('hull_traverse_deg_s'), ' °/s')}",
        f"炮塔转速：{_fmt(stats.get('turret_traverse_deg_s'), ' °/s')}",
        '', '防护：',
        f"HP：{_fmt(stats.get('hp'))}",
        f"车体：{_fmt(stats.get('hull_armor'))}",
        f"炮塔：{_fmt(stats.get('turret_armor'))}",
        '', '视野/隐蔽：',
        f"视野：{_fmt(stats.get('view_range_m'), 'm')}",
        f"隐蔽(静止/移动)：{_fmt(stats.get('camo_still'))} / {_fmt(stats.get('camo_move'))}",
        '', '数据源：BlitzKit',
    ]
    if bool(tank.get('armor_fallback_used')):
        lines.append(f"装甲补源：{_fmt(tank.get('armor_fallback_source'))}")
    _log('tank_stats_formatter_field_summary', {
        'tank': name,
        'shells_count': len(stats.get('shells') or []),
        'nation_label': nation,
        'type_label': ttype,
        'armor_fallback_used': bool(tank.get('armor_fallback_used')),
    })
    return '\n'.join(lines)


def format_detailed_reply(tank: dict[str, Any]) -> str:
    base = format_basic_reply(tank)
    stats = tank.get('stats') if isinstance(tank.get('stats'), dict) else {}
    extra = [
        '', '详细补充：',
        f"坦克标识：{_fmt(tank.get('slug'))}",
        f"缓存时间：{_fmt(tank.get('fetched_at'))}",
        f"炮口初速：{_fmt_pen(stats.get('shell_velocity'))}",
        f"仰角：{_fmt(stats.get('gun_elevation_deg'), '°')}",
        f"地形阻力(硬/中/软)：{_fmt((stats.get('terrain_resistance') or {}).get('hard'))} / {_fmt((stats.get('terrain_resistance') or {}).get('medium'))} / {_fmt((stats.get('terrain_resistance') or {}).get('soft'))}",
        f"（可继续问：火力详情 / 机动详情 / 装甲详情）",
    ]
    return base + '\n' + '\n'.join(extra)


def format_candidates_reply(query: str, candidates: list[dict[str, str]]) -> str:
    lines = [f'我找到了多个候选喵（{query}）：']
    for i, item in enumerate(candidates[:5], 1):
        lines.append(f'{i}. {item.get("name") or item.get("slug") or "未知"}')
    lines.append('请回复：查坦克第1个 / 选第1个')
    return '\n'.join(lines)


def format_compare_reply(left: dict[str, Any], right: dict[str, Any]) -> str:
    ls = left.get('stats') if isinstance(left.get('stats'), dict) else {}
    rs = right.get('stats') if isinstance(right.get('stats'), dict) else {}
    ln = str(left.get('canonical_name') or left.get('slug') or '左侧')
    rn = str(right.get('canonical_name') or right.get('slug') or '右侧')
    lines = [
        f'{ln} vs {rn}', '',
        '火力：',
        f"单发：{_fmt(ls.get('alpha'))} vs {_fmt(rs.get('alpha'))}",
        f"DPM：{_fmt(ls.get('dpm'))} vs {_fmt(rs.get('dpm'))}",
        f"精度：{_fmt(ls.get('accuracy'))} vs {_fmt(rs.get('accuracy'))}",
        f"俯角：{_fmt(ls.get('gun_depression_deg'), '°')} vs {_fmt(rs.get('gun_depression_deg'), '°')}",
        '', '机动：',
        f"极速：{_fmt(ls.get('top_speed_kmh'))} vs {_fmt(rs.get('top_speed_kmh'))}",
        f"推重比：{_fmt(ls.get('power_to_weight'))} vs {_fmt(rs.get('power_to_weight'))}",
        f"炮塔转速：{_fmt(ls.get('turret_traverse_deg_s'))} vs {_fmt(rs.get('turret_traverse_deg_s'))}",
        '', '防护：',
        f"HP：{_fmt(ls.get('hp'))} vs {_fmt(rs.get('hp'))}",
        f"车体：{_fmt(ls.get('hull_armor'))} vs {_fmt(rs.get('hull_armor'))}",
        f"炮塔：{_fmt(ls.get('turret_armor'))} vs {_fmt(rs.get('turret_armor'))}",
        '', '视野：',
        f"视野：{_fmt(ls.get('view_range_m'))} vs {_fmt(rs.get('view_range_m'))}",
        '', '数据源：BlitzKit',
    ]
    return '\n'.join(lines)
