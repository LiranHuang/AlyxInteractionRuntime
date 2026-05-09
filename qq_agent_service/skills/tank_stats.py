from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from qq_agent_service.app.group_registry import is_feature_enabled
from qq_agent_service.app.acl import is_leader_or_above, is_system_master
from qq_agent_service.app import blitzkit_tank_resolver as resolver
from qq_agent_service.app import blitzkit_tank_formatter as formatter

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = SERVICE_ROOT / 'logs' / 'qqagent.log'

QUERY_PREFIXES = (
    '查坦克', '查询坦克', '坦克参数', '查询参数', '查车辆', '车辆参数', '查车', '查看坦克'
)
DETAIL_PREFIXES = ('详细坦克', '详细参数', '查看坦克')
COMPARE_PREFIXES = ('对比坦克', '坦克对比', '参数对比')
SELECTION_PREFIXES = ('查坦克第', '坦克第', '选第')


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def is_tank_stats_command(text: str) -> bool:
    s = str(text or '').strip()
    if not s:
        return False
    if any(s.startswith(p) for p in QUERY_PREFIXES + DETAIL_PREFIXES + COMPARE_PREFIXES + SELECTION_PREFIXES):
        return True
    if re.match(r'^[A-Za-z0-9\-\.\s]+\s*参数$', s, re.I):
        return True
    if '对比坦克' in s or '坦克对比' in s:
        return True
    if ('和' in s or 'vs' in s.lower()) and ('参数对比' in s or '坦克' in s):
        return True
    return False


def is_tank_intent_text(text: str) -> bool:
    return is_tank_stats_command(text)


def is_bypass_command_text(text: str) -> bool:
    return is_tank_stats_command(text)


def _extract_query(text: str) -> tuple[str, bool]:
    s = str(text or '').strip()
    detail = False
    for p in DETAIL_PREFIXES:
        if s.startswith(p):
            detail = True
            s = s[len(p):].strip()
            break
    for p in QUERY_PREFIXES:
        if s.startswith(p):
            s = s[len(p):].strip()
            break
    s = re.sub(r'\s*详细参数$', '', s).strip()
    s = re.sub(r'\s*参数$', '', s).strip()
    return s, detail


def _extract_compare(text: str) -> tuple[str, str] | None:
    s = str(text or '').strip()
    for p in COMPARE_PREFIXES:
        if s.startswith(p):
            s = s[len(p):].strip()
            break
    m = re.match(r'(.+?)\s*(?:和|vs|VS)\s*(.+?)\s*(?:参数对比|对比)?$', s)
    if not m:
        return None
    return m.group(1).strip(), m.group(2).strip()


def _handle_selection(text: str, context: dict[str, Any]) -> str | None:
    idx = resolver.parse_selection_index(text)
    if idx is None:
        return None
    group_id = str(context.get('group_id') or '')
    user_id = str(context.get('user_id') or '')
    pending = resolver.load_pending_query(group_id, user_id)
    if not pending:
        return '没有待选的坦克候选喵，请先发送：查坦克 <名字>'
    cands = list(pending.get('candidates') or [])
    if idx < 1 or idx > len(cands):
        return f'候选序号超出范围喵，请在 1~{len(cands)} 之间选择。'
    chosen = cands[idx - 1]
    slug = str(chosen.get('slug') or '')
    tank = resolver.fetch_tank_by_slug(slug, force_refresh=False)
    resolver.clear_pending_query(group_id, user_id)
    if not tank:
        return '这个候选我暂时没拉到数据喵，请换一个或稍后再试。'
    _log('tank_stats_resolve_success', {
        'group_id': group_id,
        'user_id': user_id,
        'query': str(pending.get('query') or ''),
        'canonical_name': str(tank.get('canonical_name') or ''),
        'tank_id': slug,
        'source': 'BlitzKit',
        'cache_hit': True,
    })
    return formatter.format_basic_reply(tank)


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    ctx = context or {}
    scene = str(ctx.get('scene') or '')
    if scene not in {'group', 'private'}:
        return None
    group_id = str(ctx.get('group_id') or '')
    user_id = str(ctx.get('user_id') or '')
    text = str(content or '').strip()
    if not text:
        return None

    if text in {'刷新坦克数据库', '强制刷新坦克数据库'}:
        if not (is_system_master(user_id) or is_leader_or_above(user_id)):
            return {'handled': True, 'reply': '权限不足喵。'}
        force = text.startswith('强制')
        resolved = resolver.resolve_tank('T-62A', force_refresh=force)
        ok = resolved.get('status') == 'found'
        return {'handled': True, 'reply': '坦克数据库刷新完成喵。' if ok else '刷新失败，已保留旧缓存喵。'}

    if not is_tank_stats_command(text):
        return None

    if scene == 'group' and not is_feature_enabled(group_id, 'tank_stats'):
        return {'handled': True, 'reply': '该群暂未开启坦克参数查询喵。'}

    _log('tank_stats_query_requested', {'group_id': group_id, 'user_id': user_id, 'query': text[:120]})

    if any(text.startswith(p) for p in SELECTION_PREFIXES):
        reply = _handle_selection(text, ctx)
        if reply:
            _log('tank_stats_reply_formatted', {'group_id': group_id, 'user_id': user_id, 'mode': 'selection'})
            return {'handled': True, 'reply': reply}

    compare = _extract_compare(text)
    if compare:
        left_q, right_q = compare
        _log('tank_stats_compare_requested', {'group_id': group_id, 'user_id': user_id, 'left': left_q, 'right': right_q})
        left = resolver.resolve_tank(left_q)
        right = resolver.resolve_tank(right_q)
        if left.get('status') != 'found' or right.get('status') != 'found':
            return {'handled': True, 'reply': '对比失败喵：至少一辆坦克没找到，请换写法再试。'}
        reply = formatter.format_compare_reply(left.get('tank') or {}, right.get('tank') or {})
        _log('tank_stats_compare_success', {'group_id': group_id, 'user_id': user_id, 'source': 'BlitzKit'})
        return {'handled': True, 'reply': reply}

    query, detail = _extract_query(text)
    resolved = resolver.resolve_tank(query)
    if resolved.get('status') == 'found':
        tank = resolved.get('tank') if isinstance(resolved.get('tank'), dict) else {}
        reply = formatter.format_detailed_reply(tank) if detail else formatter.format_basic_reply(tank)
        _log('tank_stats_reply_formatted', {
            'group_id': group_id,
            'user_id': user_id,
            'query': query,
            'canonical_name': str(resolved.get('canonical_name') or ''),
            'tank_id': str(resolved.get('tank_id') or ''),
            'source': 'BlitzKit',
            'cache_hit': True,
        })
        return {'handled': True, 'reply': reply}

    if resolved.get('status') == 'candidates':
        cands = list(resolved.get('candidates') or [])
        resolver.store_pending_query(group_id, user_id, query, cands)
        reply = formatter.format_candidates_reply(query, cands)
        _log('tank_stats_resolve_candidates', {'group_id': group_id, 'user_id': user_id, 'query': query, 'candidate_count': len(cands)})
        return {'handled': True, 'reply': reply}

    _log('tank_stats_resolve_not_found', {'group_id': group_id, 'user_id': user_id, 'query': query})
    return {'handled': True, 'reply': f'没找到坦克：{query}。可试试：查坦克 T-62A / 查坦克 Obj.140'}
