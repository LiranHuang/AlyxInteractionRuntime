from __future__ import annotations

from typing import Any

from qq_agent_service.app.acl import is_leader_or_above
from qq_agent_service.app.group_registry import is_feature_enabled
from qq_agent_service.app.group_level_quota import (
    OTHER_QUERY_PREFIXES,
    RANK_COMMANDS,
    RULES_COMMANDS,
    SELF_QUERY_COMMANDS,
    get_member_quota_snapshot,
    is_group_level_command,
    quota_rules_text,
    _log,
)

def _strip_mentions(text: str, context: dict[str, Any]) -> str:
    result = str(text or '')
    for seg in context.get('message_segments', []) or []:
        if isinstance(seg, dict) and seg.get('type') == 'at':
            data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
            for token in [str(data.get('name') or ''), str(data.get('qq') or ''), str(data.get('display') or '')]:
                token = token.strip()
                if token:
                    result = result.replace(f'@{token}', '').strip()
    return result.strip()


def _extract_mentioned_user_ids(context: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for seg in context.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip()
        if qq and qq != '2267236706' and qq not in ids:
            ids.append(qq)
    return ids


def _format_self(snapshot: dict[str, Any]) -> str:
    if snapshot.get('level_unavailable'):
        return f"我查到了群成员信息，但 Snowluma 没有返回群等级字段喵。当前按默认额度 {snapshot.get('quota', 5)} 次计算。\n今日已用：{snapshot.get('used', 0)} 次\n剩余：{snapshot.get('remaining', 0)} 次"
    return f"你的本群等级：{snapshot.get('level')}\n今日 QQMA 对话额度：{snapshot.get('quota')} 次\n今日已用：{snapshot.get('used')} 次\n剩余：{snapshot.get('remaining')} 次"


def _format_other(snapshot: dict[str, Any]) -> str:
    if snapshot.get('level_unavailable'):
        return f"我查到了群成员信息，但 Snowluma 没有返回群等级字段喵。当前按默认额度 {snapshot.get('quota', 5)} 次计算。\n今日已用：{snapshot.get('used', 0)} 次"
    return f"该成员本群等级：{snapshot.get('level')}\n今日额度：{snapshot.get('quota')} 次\n今日已用：{snapshot.get('used')} 次"


def _group_level_enabled_for_group(group_id: str | None) -> bool:
    return is_feature_enabled(group_id, 'group_level')


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    ctx = context or {}
    scene = str(ctx.get('scene') or '')
    if scene != 'group':
        return None
    text = str(content or '').strip()
    group_id = str(ctx.get('group_id') or '').strip()
    user_id = str(ctx.get('user_id') or '').strip()
    if not is_group_level_command(text):
        return None
    if not _group_level_enabled_for_group(group_id):
        return {'handled': True, 'reply': '该群暂未开启群等级查询功能喵。'}
    _log('group_level_query_requested', {'group_id': group_id, 'user_id': user_id, 'content': text[:120]})
    if text in RULES_COMMANDS:
        return {'handled': True, 'reply': quota_rules_text()}
    if text in RANK_COMMANDS:
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '这个功能现在只对团长及以上开放喵。'}
        return {'handled': True, 'reply': '本群等级排行功能先设计了，第一版还没上线喵。'}
    if text in SELF_QUERY_COMMANDS:
        snap = get_member_quota_snapshot(group_id, user_id, refresh_level=True)
        return {'handled': True, 'reply': _format_self(snap)}
    target_user_id = ''
    mentions = _extract_mentioned_user_ids(ctx)
    if len(mentions) > 1:
        return {'handled': True, 'reply': '一次只能查一个成员的群等级喵。'}
    if mentions:
        target_user_id = mentions[0]
    else:
        raw = text
        for prefix in OTHER_QUERY_PREFIXES:
            if raw.startswith(prefix):
                raw = raw[len(prefix):].strip()
                break
        raw = _strip_mentions(raw, ctx)
        digits = ''.join(ch for ch in raw if ch.isdigit())
        target_user_id = digits
    if not target_user_id:
        return {'handled': True, 'reply': '请 @一个成员或给我一个 QQ 号喵。'}
    snap = get_member_quota_snapshot(group_id, target_user_id, refresh_level=True)
    return {'handled': True, 'reply': _format_other(snap)}
