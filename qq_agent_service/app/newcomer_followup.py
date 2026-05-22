from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from qq_agent_service.app.group_memory_service import group_memory_path
from qq_agent_service.app.model_backend import generate_reply
from qq_agent_service.app.user_profile_service import get_affinity_context, load_user_profile, summarize_user_profile, user_profile_path
from qq_agent_service.app.user_recent_context_service import get_user_recent_context

SERVICE_ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = SERVICE_ROOT / 'state/join_request/newcomer_followups.json'
FOLLOWUP_TTL_SECONDS = 24 * 60 * 60


def _read_state() -> dict[str, Any]:
    try:
        if STATE_PATH.exists():
            data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}
    return {}


def _write_state(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(STATE_PATH)


def _key(group_id: str | int | None, user_id: str | int | None) -> str:
    return f'{str(group_id or "").strip()}:{str(user_id or "").strip()}'


def _prune(state: dict[str, Any], now_ts: float | None = None) -> dict[str, Any]:
    now = float(now_ts or time.time())
    out: dict[str, Any] = {}
    for key, item in state.items():
        if not isinstance(item, dict):
            continue
        expires_at = float(item.get('expires_at') or 0)
        if expires_at > now:
            out[str(key)] = item
    return out


def activate(group_id: str | int | None, user_id: str | int | None, *, welcome_sent_at: float | None = None) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if not gid or not uid:
        return {}
    now = float(welcome_sent_at or time.time())
    state = _prune(_read_state(), now)
    item = {
        'group_id': gid,
        'user_id': uid,
        'created_at': now,
        'expires_at': now + FOLLOWUP_TTL_SECONDS,
    }
    state[_key(gid, uid)] = item
    _write_state(state)
    return item


def active_item(group_id: str | int | None, user_id: str | int | None, *, now_ts: float | None = None) -> dict[str, Any] | None:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if not gid or not uid:
        return None
    now = float(now_ts or time.time())
    raw_state = _read_state()
    state = _prune(raw_state, now)
    if len(state) != len(raw_state):
        _write_state(state)
    item = state.get(_key(gid, uid))
    return item if isinstance(item, dict) else None


def _user_context(user_id: str) -> tuple[dict[str, Any], str, dict[str, Any], dict[str, Any]]:
    user_profile = load_user_profile(user_id)
    if not isinstance(user_profile, dict) or str(user_profile.get('user_id') or '') != user_id:
        user_profile = {'user_id': user_id}
    profile_summary = summarize_user_profile(user_profile, include_private=True)
    recent_ctx = get_user_recent_context(user_id, limit=8)
    affinity_ctx = get_affinity_context(user_profile)
    return user_profile, profile_summary, recent_ctx, affinity_ctx


def _payload_base(*, task_type: str, group_id: str, user_id: str, content: str, message_id: str = '', recent: list[dict] | None = None, current_speaker: dict[str, Any] | None = None) -> dict[str, Any]:
    user_profile, profile_summary, recent_ctx, affinity_ctx = _user_context(user_id)
    speaker = current_speaker if isinstance(current_speaker, dict) else {
        'user_id': user_id,
        'group_id': group_id,
        'display_name': user_id,
        'card': '',
        'nickname': '',
        'roles': ['user'],
    }
    return {
        'task_type': task_type,
        'content': content,
        'raw_content': content,
        'current_user_message': content,
        'message_id': str(message_id or ''),
        'conversation_context': {'recent': list(recent or [])[-3:], 'summary': ''},
        'recent': list(recent or [])[-3:],
        'user': {'user_id': user_id, 'role': 'user'},
        'group': {'group_id': group_id, 'allowed': True},
        'current_speaker': speaker,
        'user_profile_context': {
            'enabled': True,
            'user_id': user_id,
            'profile_path': str(user_profile_path(user_id)),
            'profile_summary': profile_summary[:800],
            'recent_context_path': str(recent_ctx.get('path') or ''),
            'recent_context_entries': list(recent_ctx.get('entries') or []),
            'recent_user_memory_count': int(((user_profile.get('consolidation') or {}) if isinstance(user_profile, dict) else {}).get('source_memory_count', 0) or 0),
            'groups_seen': list((user_profile.get('groups_seen') or {}).keys())[:3] if isinstance(user_profile.get('groups_seen'), dict) else [],
            'wotb': user_profile.get('wotb', {}) if isinstance(user_profile.get('wotb'), dict) else {},
            'roles': user_profile.get('roles', {}) if isinstance(user_profile.get('roles'), dict) else {},
            'affinity': affinity_ctx,
        },
        'user_recent_context': recent_ctx,
        'group_memory_context': {
            'enabled': True,
            'group_id': group_id,
            'path': str(group_memory_path(group_id)),
            'address': str(group_memory_path(group_id)),
            'status': 'available',
        },
        'newcomer_followup': {
            'enabled': True,
            'ttl_hours': 24,
            'route': 'bound_group_session',
        },
    }


def submit_join_notice(*, group_id: str, user_id: str, welcome_text: str = '', recent: list[dict] | None = None, timeout_seconds: int = 20) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if not gid or not uid:
        return {'submitted': False, 'reason': 'missing_group_or_user'}
    activate(gid, uid)
    content = (
        f'系统通知：新成员 @{uid} 刚加入群 {gid}。'
        '请 Alyx 在本群绑定的 QQMA session 里主动跟进新人入群，简短欢迎、提醒修改群名片为“x团+【个性名】+游戏昵称”，并邀请新人有问题直接说。'
    )
    if welcome_text:
        content += f'\nQQA已经发送的欢迎语：{welcome_text[:500]}'
    payload = _payload_base(task_type='newcomer_joined', group_id=gid, user_id=uid, content=content, recent=recent or [])
    result = generate_reply(payload, timeout_seconds)
    return {'submitted': True, 'result': result, 'session_key': str((result or {}).get('session_key') or '') if isinstance(result, dict) else ''}


def submit_newcomer_non_at_message(*, group_id: str, user_id: str, text: str, message_id: str = '', recent: list[dict] | None = None, current_speaker: dict[str, Any] | None = None, timeout_seconds: int = 20) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    clean = str(text or '').strip()
    item = active_item(gid, uid)
    if not item:
        return {'submitted': False, 'reason': 'not_active_newcomer'}
    if not clean:
        return {'submitted': False, 'reason': 'empty_text'}
    payload = _payload_base(task_type='newcomer_group_chat', group_id=gid, user_id=uid, content=clean, message_id=message_id, recent=recent or [], current_speaker=current_speaker)
    result = generate_reply(payload, timeout_seconds)
    return {'submitted': True, 'result': result, 'session_key': str((result or {}).get('session_key') or '') if isinstance(result, dict) else '', 'expires_at': item.get('expires_at')}
