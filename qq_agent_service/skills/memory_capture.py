from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from qq_agent_service.app.acl import is_leader_or_above, is_system_master
from qq_agent_service.app.time_service import BEIJING_TZ
from qq_agent_service.app.user_memory_service import append_user_memory, build_user_memory_context, clear_user_memory
from qq_agent_service.app.user_profile_service import add_user_fact, clear_user_profile, load_user_profile, summarize_user_profile

BASE = Path('/home/leon/OpenClawWorkspaces')
LOG_PATH = BASE / 'QQAgent/qq_agent_service/logs/qqagent.log'
MEMORY_DIR = BASE / 'QQManagerAgent/memory'
TZ = BEIJING_TZ
TRIGGERS = ('记忆', '记住')
RESERVED_COMMANDS = {
    '记忆清理预览',
    '执行记忆清理',
    '查看记忆清理报告',
    '恢复上次记忆清理',
    '查看记忆',
    '更新记忆',
    '重建知识库索引',
}


def _log(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _today_memory_path() -> Path:
    day = datetime.now(TZ).strftime('%Y-%m-%d')
    return MEMORY_DIR / f'{day}.md'


def _now_text() -> str:
    return datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S %Z')


def _extract_memory_text(content: str) -> str:
    text = str(content or '').strip()
    if text in RESERVED_COMMANDS or any(text.startswith(cmd) for cmd in RESERVED_COMMANDS):
        return ''
    for prefix in TRIGGERS:
        if text.startswith(prefix):
            return text[len(prefix):].strip('：: \n\t')
    return ''


def _extract_target_user_id(context: dict | None, content: str) -> str:
    actor = str((context or {}).get('user_id', '') or '')
    mentions = [m for m in list((context or {}).get('message_segments', []) or []) if isinstance(m, dict) and str(m.get('type') or '') == 'at']
    for seg in mentions:
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        uid = str(data.get('qq') or data.get('user_id') or '').strip()
        if uid and uid != '2267236706':
            return uid
    m = re.search(r'(?<!\d)(\d{5,12})(?!\d)', str(content or ''))
    if m:
        return m.group(1)
    return actor


def _handle_profile_commands(content: str, context: dict | None) -> str | None:
    text = str(content or '').strip()
    group_id = str((context or {}).get('group_id', '') or '')
    actor = str((context or {}).get('user_id', '') or '')
    if text in {'查看我的画像', '我的画像'}:
        profile = load_user_profile(actor)
        return summarize_user_profile(profile, include_private=True)
    if text in {'查看我的记忆', '我的记忆'}:
        rows = build_user_memory_context(actor, limit=5)
        if not rows:
            return '你目前还没有独立用户记忆喵。'
        return '你的最近记忆：\n' + '\n'.join(f'- {x}' for x in rows[:5])
    if text == '清除我的画像':
        clear_user_profile(actor)
        return '已归档并重置你的用户画像喵。'
    if text == '清除我的记忆':
        ok = clear_user_memory(actor)
        return '已归档并清除你的用户记忆喵。' if ok else '你还没有可清除的用户记忆喵。'
    if text.startswith('查看') and '画像' in text and '@' in text:
        target = _extract_target_user_id(context, text)
        if target != actor and not is_leader_or_above(actor) and not is_system_master(actor):
            _log('user_profile_permission_denied', {'group_id': group_id, 'user_id': actor, 'target_user_id': target, 'operation': 'read'})
            return '你只能查看自己的画像喵。'
        profile = load_user_profile(target)
        return summarize_user_profile(profile, include_private=bool(is_system_master(actor)))
    if text.startswith('查看') and '记忆' in text and '@' in text:
        target = _extract_target_user_id(context, text)
        if target != actor and not is_leader_or_above(actor) and not is_system_master(actor):
            _log('user_profile_permission_denied', {'group_id': group_id, 'user_id': actor, 'target_user_id': target, 'operation': 'read_memory'})
            return '你只能查看自己的记忆喵。'
        rows = build_user_memory_context(target, limit=5)
        if not rows:
            return '该用户目前没有可显示的记忆摘要喵。'
        return '记忆摘要：\n' + '\n'.join(f'- {x}' for x in rows[:5])
    return None


def try_handle(content: str, context: dict | None = None) -> str | dict | None:
    profile_cmd = _handle_profile_commands(content, context)
    if profile_cmd:
        return profile_cmd

    text = str(content or '').strip()
    scene = str((context or {}).get('scene', '') or '')
    group_id = str((context or {}).get('group_id', '') or '')
    user_id = str((context or {}).get('user_id', '') or '')
    memory_text = _extract_memory_text(text)
    if not memory_text:
        return None
    path = _today_memory_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    display_name = str((context or {}).get('display_name', '') or '').strip()
    speaker = display_name or user_id or 'unknown'
    group_label = group_id or 'private'
    timestamp_text = _now_text()
    with path.open('a', encoding='utf-8') as f:
        f.write(f'- QQ记忆指令 [{timestamp_text}] [speaker:{speaker}] [user_id:{user_id or "unknown"}] [group_id:{group_label}]：{memory_text}\n')

    append_user_memory(user_id, memory_text, group_id=group_id, source='explicit_remember', confidence=0.95, message_id=str((context or {}).get('message_id','') or ''))
    lowered = str(memory_text).lower()
    if any(k in lowered for k in ['简短', '直接', '结论', '不要长篇']):
        add_user_fact(user_id, 'reply_preference', 'prefers_concise_reply', 0.9, 'manual', group_id=group_id)

    _log('qq_memory_written', {'scene': scene, 'group_id': group_id, 'user_id': user_id, 'speaker': speaker, 'timestamp': timestamp_text, 'memory_path': path.name, 'text_preview': memory_text[:160]})
    return '记住了，我会把这条写进用户记忆和 memory。'
