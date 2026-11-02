from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from alyx_plugin_sdk import FrameworkBridge
from alyx_interaction_runtime.app.config_service import get_service_log_root, get_state_root

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_DIR = get_state_root() / 'all_members_counter'
COUNTS_PATH = STATE_DIR / 'counts.json'
SEEN_PATH = STATE_DIR / 'seen_messages.json'
ARCHIVE_PATH = STATE_DIR / 'archive.jsonl'
LOG_PATH = get_service_log_root() / 'alyx.log'
_FRAMEWORK: FrameworkBridge | None = None
_CONFIG: dict[str, Any] = {}

STATS_COMMANDS = {'查看本周@全体统计', '查看@全体次数', '@全体统计'}
RESET_COMMANDS = {'重置本周@全体统计'}


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def configure(*, framework: FrameworkBridge | None = None, config: dict[str, Any] | None = None) -> None:
    global _FRAMEWORK, _CONFIG
    _FRAMEWORK = framework
    _CONFIG = dict(config or {})


def _framework() -> FrameworkBridge:
    if _FRAMEWORK is None:
        raise RuntimeError('all-members counter framework bridge is not configured')
    return _FRAMEWORK


def _ensure_state() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    _ensure_state()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _cfg() -> dict[str, Any]:
    return dict(_CONFIG)


def _tz() -> ZoneInfo:
    name = str(_cfg().get('timezone') or 'Asia/Shanghai')
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo('Asia/Shanghai')


def _week_id() -> str:
    d = datetime.now(_tz()).date()
    y, w, _ = d.isocalendar()
    return f'{y}-W{w:02d}'


def _group_allowed(group_id: str) -> bool:
    scope = _CONFIG.get('scope') if isinstance(_CONFIG.get('scope'), dict) else {}
    group = str(group_id or '').strip()
    disabled = {str(value).strip() for value in (scope.get('disabled_groups') or [])}
    enabled = {str(value).strip() for value in (scope.get('enabled_groups') or [])}
    return bool(group and group not in disabled and (group in enabled or str(scope.get('default') or 'disabled').lower() == 'enabled'))


def _is_enabled(group_id: str) -> bool:
    return bool(_cfg().get('enabled', False)) and _group_allowed(group_id)


def _normalize_text(text: str, segments: list[dict[str, Any]] | None) -> str:
    result = str(text or '')
    for seg in segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        for token in [str(data.get('name') or ''), str(data.get('qq') or ''), str(data.get('display') or '')]:
            token = token.strip()
            if token:
                result = result.replace(f'@{token}', ' ')
    return re.sub(r'\s+', ' ', result).strip()


def _is_stats_command(content: str, segments: list[dict[str, Any]] | None) -> bool:
    return _normalize_text(content, segments) in STATS_COMMANDS


def _is_reset_command(content: str, segments: list[dict[str, Any]] | None) -> bool:
    return _normalize_text(content, segments) in RESET_COMMANDS


def _contains_all_members_mention(content: str, raw_text: str, segments: list[dict[str, Any]] | None) -> bool:
    del content, raw_text
    for seg in segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip().lower()
        if qq == 'all':
            return True
    return False


def _is_group_admin_sender(ctx: dict[str, Any]) -> bool:
    role = str(ctx.get('sender_role') or ctx.get('group_role') or '').strip().lower()
    return role in {'owner', 'admin', 'administrator', 'manager', '群主', '管理员', '管理'}


def _seen_key(group_id: str, message_id: str) -> str:
    return f'{group_id}:{message_id}'


def _seen_has(group_id: str, message_id: str) -> bool:
    seen = _load_json(SEEN_PATH, {})
    if not isinstance(seen, dict):
        return False
    return _seen_key(group_id, message_id) in seen


def _seen_put(group_id: str, message_id: str) -> None:
    if not message_id:
        return
    seen = _load_json(SEEN_PATH, {})
    if not isinstance(seen, dict):
        seen = {}
    seen[_seen_key(group_id, message_id)] = datetime.now(_tz()).isoformat()
    # keep bounded
    keys = sorted(seen.keys(), key=lambda k: str(seen.get(k) or ''))
    if len(keys) > 5000:
        for k in keys[: len(keys) - 5000]:
            seen.pop(k, None)
    _save_json(SEEN_PATH, seen)


def _get_count_row(counts: dict[str, Any], week_id: str, group_id: str, user_id: str) -> dict[str, Any]:
    wk = counts.get(week_id)
    if not isinstance(wk, dict):
        wk = {}
        counts[week_id] = wk
    gp = wk.get(group_id)
    if not isinstance(gp, dict):
        gp = {}
        wk[group_id] = gp
    row = gp.get(user_id)
    if not isinstance(row, dict):
        row = {}
        gp[user_id] = row
    row.setdefault('count', 0)
    row.setdefault('first_used_at', '')
    row.setdefault('last_used_at', '')
    row.setdefault('message_ids', [])
    return row


def _increment(group_id: str, user_id: str, message_id: str) -> int:
    now_iso = datetime.now(_tz()).isoformat()
    week_id = _week_id()
    counts = _load_json(COUNTS_PATH, {})
    if not isinstance(counts, dict):
        counts = {}
    row = _get_count_row(counts, week_id, group_id, user_id)
    if not row.get('first_used_at'):
        row['first_used_at'] = now_iso
    row['last_used_at'] = now_iso
    mids = row.get('message_ids') if isinstance(row.get('message_ids'), list) else []
    if message_id and message_id not in mids:
        mids.append(message_id)
    row['message_ids'] = mids[-50:]
    row['count'] = int(row.get('count', 0) or 0) + 1
    _save_json(COUNTS_PATH, counts)
    return int(row['count'])


def _warning_text(user_id: str, count: int) -> str:
    base = f'本周你已使用 @全体 {count} 次。'
    if count == 3:
        return f'{base}请谨慎使用 @全体，频繁提醒可能打扰群成员，降低重要通知的关注度喵。'
    if count == 6:
        return f'{base}请注意，过度使用 @全体 可能造成通知疲劳、成员屏蔽提醒，严重时会影响军团公告、紧急集合和活动组织效果喵。'
    if count > 6:
        return f'{base}你已经超过建议使用上限，请停止非必要 @全体，避免影响群内通知秩序喵。'
    return base


def _append_archive(entry: dict[str, Any]) -> None:
    _ensure_state()
    with ARCHIVE_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')


def _format_stats(group_id: str, user_id: str, is_leader: bool) -> str:
    week_id = _week_id()
    counts = _load_json(COUNTS_PATH, {})
    wk = counts.get(week_id) if isinstance(counts, dict) else None
    gp = (wk or {}).get(group_id) if isinstance(wk, dict) else None
    gp = gp if isinstance(gp, dict) else {}
    if not is_leader:
        row = gp.get(user_id) if isinstance(gp.get(user_id), dict) else {}
        cnt = int((row or {}).get('count', 0) or 0)
        return f'你本周已使用 @全体 {cnt} 次。'
    rows = sorted([(uid, int((r or {}).get('count', 0) or 0)) for uid, r in gp.items() if isinstance(r, dict)], key=lambda x: x[1], reverse=True)
    if not rows:
        return '本周 @全体 使用统计：\n暂无记录。'
    lines = ['本周 @全体 使用统计：']
    for i, (uid, cnt) in enumerate(rows[:20], 1):
        lines.append(f'{i}. {uid}：{cnt} 次')
    return '\n'.join(lines)


def _reset_week_group(group_id: str, operator_user_id: str) -> None:
    week_id = _week_id()
    counts = _load_json(COUNTS_PATH, {})
    gp = (((counts.get(week_id) if isinstance(counts, dict) else {}) or {}).get(group_id) or {})
    if not isinstance(gp, dict):
        gp = {}
    _append_archive({'week_id': week_id, 'group_id': group_id, 'reset_at': datetime.now(_tz()).isoformat(), 'operator_user_id': operator_user_id, 'data': gp})
    if isinstance(counts, dict):
        wk = counts.get(week_id)
        if isinstance(wk, dict):
            wk[group_id] = {}
            counts[week_id] = wk
    _save_json(COUNTS_PATH, counts)


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    ctx = context or {}
    if str(ctx.get('scene') or '') != 'group':
        return None
    group_id = str(ctx.get('group_id') or '').strip()
    user_id = str(ctx.get('user_id') or '').strip()
    if not group_id or not user_id or not _is_enabled(group_id):
        return None
    _framework()

    text = str(content or '').strip()
    raw_text = str(ctx.get('raw_text') or '')
    segs = ctx.get('message_segments') if isinstance(ctx.get('message_segments'), list) else []

    if _is_stats_command(text, segs):
        leader = _framework().is_leader_or_above(user_id)
        _log('all_members_stats_requested', {'group_id': group_id, 'user_id': user_id, 'week_id': _week_id(), 'leader': leader})
        return {'handled': True, 'reply': _format_stats(group_id, user_id, leader)}

    if _is_reset_command(text, segs):
        if not _framework().is_leader_or_above(user_id):
            return {'handled': True, 'reply': '该设置仅限团长及以上使用喵。'}
        _reset_week_group(group_id, user_id)
        _log('all_members_stats_reset', {'group_id': group_id, 'user_id': user_id, 'week_id': _week_id()})
        return {'handled': True, 'reply': '已重置本群本周 @全体 统计并完成归档喵。'}

    if not _contains_all_members_mention(text, raw_text, segs):
        return None

    sender_role = str(ctx.get('sender_role') or ctx.get('group_role') or '').strip()
    if not _is_group_admin_sender(ctx):
        _log('all_members_non_admin_skipped', {'group_id': group_id, 'user_id': user_id, 'week_id': _week_id(), 'message_id': str(ctx.get('message_id') or '').strip(), 'sender_role': sender_role})
        return None

    message_id = str(ctx.get('message_id') or '').strip()
    if message_id and _seen_has(group_id, message_id):
        _log('all_members_duplicate_message_skipped', {'group_id': group_id, 'user_id': user_id, 'week_id': _week_id(), 'message_id': message_id})
        return {'handled': True, 'reply': ''}

    _seen_put(group_id, message_id)
    _log('all_members_mention_detected', {'group_id': group_id, 'user_id': user_id, 'week_id': _week_id(), 'message_id': message_id})
    count = _increment(group_id, user_id, message_id)
    _log('all_members_count_incremented', {'group_id': group_id, 'user_id': user_id, 'week_id': _week_id(), 'count': count, 'message_id': message_id})

    warning_thresholds = _cfg().get('warning_thresholds') if isinstance(_cfg().get('warning_thresholds'), list) else [3, 6]
    severe_threshold = int(_cfg().get('severe_threshold', 6) or 6)
    threshold_hit = 0
    if count in {int(x) for x in warning_thresholds if isinstance(x, (int, float, str))}:
        threshold_hit = count
    elif count > severe_threshold:
        threshold_hit = severe_threshold + 1

    if _framework().is_system_master(user_id):
        _log('all_members_system_master_warning_suppressed', {'group_id': group_id, 'user_id': user_id, 'week_id': _week_id(), 'count': count, 'threshold_hit': threshold_hit, 'message_id': message_id})
        return {'handled': True, 'reply': ''}

    if threshold_hit:
        _log('all_members_warning_issued', {'group_id': group_id, 'user_id': user_id, 'week_id': _week_id(), 'count': count, 'threshold_hit': threshold_hit, 'message_id': message_id})

    reply = _warning_text(user_id, count)
    return {'handled': True, 'reply': reply}
