from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml
from qq_agent_service.app import cat_feeding
from qq_agent_service.app.quota_overage import qqma_access_reason_facts, qqma_access_rule_facts

from qq_agent_service.app.reply_normalizer import extract_clean_reply as rn_extract_clean_reply, normalize_model_reply, normalize_model_reply_with_metadata
from qq_agent_service.app.sticker_service import sticker_prompt_catalog
from qq_agent_service.app.user_profile_service import summarize_user_profile
from qq_agent_service.app.qqma_session_routes import activate_route_polling, record_turn, session_key_for_route, upsert_route

BASE = Path(__file__).resolve().parents[1]
LOG_PATH = BASE / 'logs/qqagent.log'
WORKER_PATH = BASE / 'node_helpers/openclaw_gateway_worker.js'
WORKER_SERVER_PATH = BASE / 'node_helpers/openclaw_gateway_worker_server.js'
SESSION_MAP_PATH = BASE / 'state/openclaw_sessions.json'
CONVERSATIONS_PATH = BASE / 'state/conversations.json'
_CONSECUTIVE_WORKER_FAILURES = 0



def _clean_context_line(value: Any, *, max_chars: int = 9999) -> str:
    text = re.sub(r'\s+', ' ', str(value or '').strip())
    if not text:
        return ''
    lowered = text.lower()
    if '/home/' in text or 'token' in lowered or 'cookie' in lowered or 'auth-profile' in lowered:
        return ''
    return text[:max_chars]


def _safe_persona_context(payload: dict[str, Any]) -> str:
    memory = payload.get('memory') if isinstance(payload.get('memory'), dict) else {}
    raw = memory.get('persona_context') or payload.get('persona_context') or ''
    if isinstance(raw, str) and raw.strip():
        cleaned_lines = [_clean_context_line(line, max_chars=9999) for line in raw.splitlines()]
        cleaned = ' '.join([line for line in cleaned_lines if line]).strip()
        if cleaned:
            return cleaned[:9999]
    # Keep the persona block about Alyx only. Per-user profile, affinity,
    # binding, and recent-context data are injected once in dedicated context
    # blocks by _message_text_for_payload(). Duplicating them here bloats the
    # prompt and can blur identity boundaries.
    return '你的名字是 Alyx'


def _group_memory_lines(payload: dict[str, Any]) -> list[str]:
    group_ctx = payload.get('group_memory_context') if isinstance(payload.get('group_memory_context'), dict) else {}
    gid = str(group_ctx.get('group_id') or '')
    path = str(group_ctx.get('path') or group_ctx.get('address') or '')
    status = str(group_ctx.get('status') or '')
    if gid and path:
        return [
            '【群组记忆上下文】',
            f'group_id: {gid}',
            f'group_memory_address: {path}',
            'Alyx旁听时，对于非直接对话Alyx的发言，必须读取上述文件内的群组聊天上下文，再判断发言是否与自己有关，是否需要回复。',
        ]
    if status and status not in {'absent_for_private_turn', 'disabled'}:
        return ['【群组记忆上下文】', f'group_memory_status: {status}']
    return []


def _clip_complete_text(text: str, limit: int) -> str:
    value = re.sub(r'\s+', ' ', str(text or '').strip())
    max_len = max(0, int(limit or 0))
    if not value or not max_len:
        return ''
    if len(value) <= max_len:
        return value
    clipped = value[: max(0, max_len - 1)].rstrip(' ，,;；。')
    return (clipped or value[: max_len - 1]) + '…'


def _compact_profile_summary_for_injection(profile_summary: str, *, max_chars: int = 700) -> str:
    """Keep high-value user-memory facts while dropping fields injected elsewhere."""
    duplicate_prefixes = (
        'user_id:',
        'display_name:',
        'groups_seen:',
        'WOTB:',
        'roles:',
        '关系状态:',
        '关系最近变化:',
    )
    priority_prefixes = ('偏好:', '关系标签:', 'facts:', '重要事实:', '长期偏好:', '最近活跃:')
    lines: list[str] = []
    secondary_lines: list[str] = []
    for raw_line in str(profile_summary or '').splitlines():
        line = raw_line.strip()
        if not line or line.startswith(duplicate_prefixes):
            continue
        if line.startswith(priority_prefixes):
            lines.append(line)
        else:
            secondary_lines.append(line)
    ordered = [*lines, *secondary_lines]
    kept: list[str] = []
    used = 0
    for line in ordered:
        clipped = _clip_complete_text(line, min(220, max_chars))
        if not clipped:
            continue
        projected = used + len(clipped) + (1 if kept else 0)
        if projected > max_chars:
            remaining = max_chars - used - (1 if kept else 0)
            if remaining >= 40:
                kept.append(_clip_complete_text(clipped, remaining))
            break
        kept.append(clipped)
        used = projected
    return '\n'.join(kept).strip()


def _affinity_guidance_summary_for_injection(affinity: dict[str, Any]) -> str:
    # get_affinity_context().summary includes both behavioral guidance and a
    # long galgame status sentence. The status is injected below as structured
    # fields, so keep only the guidance here to avoid mid-sentence clipping.
    raw = str(affinity.get('summary') or '').strip()
    if not raw:
        return ''
    for marker in (' 当前galgame关系评价：', '当前galgame关系评价：'):
        if marker in raw:
            raw = raw.split(marker, 1)[0].strip()
            break
    raw = re.sub(r'\s*好感分是隐藏内部值，不要主动展示具体数字。?\s*$', '', raw).strip()
    raw = re.sub(r'\s*好感分不要在普通聊天里主动展示；用户明确查询关系/好感度时可按关系状态格式展示。?\s*$', '', raw).strip()
    raw = re.sub(r'\s*好感分不要在普通聊天里主动展示；用户明确查询关系/好感度时使用 `\(好感度: 分数 \| 关系阶段\)` 格式。?\s*$', '', raw).strip()
    return _clip_complete_text(raw, 220)


def _profile_context_lines(profile_ctx: dict[str, Any]) -> list[str]:
    affinity = profile_ctx.get('affinity') if isinstance(profile_ctx.get('affinity'), dict) else {}
    lines = [
        '【用户画像上下文】',
        f"recent_memory_count: {int(profile_ctx.get('recent_user_memory_count', 0) or 0)}",
        f"affinity_level: {str(affinity.get('level') or 'neutral')}",
    ]
    summary = _affinity_guidance_summary_for_injection(affinity)
    if summary:
        lines.append(f'affinity_summary: {summary}')
    status = affinity.get('status') if isinstance(affinity.get('status'), dict) else affinity
    visible_status = str(status.get('visible_status') or status.get('stage') or '').strip()
    mood = str(status.get('mood') or '').strip()
    route = str(status.get('route') or '').strip()
    tags = [str(x).strip() for x in (status.get('tags') if isinstance(status.get('tags'), list) else []) if str(x).strip()]
    events = [str(x).strip() for x in (status.get('events') if isinstance(status.get('events'), list) else []) if str(x).strip()]
    recent_change = str(status.get('recent_change') or '').strip()
    score = status.get('score', affinity.get('score', ''))
    daily_delta_text = str(status.get('daily_delta_text') or '').strip()
    trust_score = status.get('trust_score', '')
    chapter = status.get('chapter', '')
    chapter_progress = status.get('chapter_progress', '')
    storyline = status.get('storyline') if isinstance(status.get('storyline'), dict) else (affinity.get('storyline') if isinstance(affinity.get('storyline'), dict) else {})
    if visible_status or mood or route or tags:
        parts = []
        if visible_status and '好感度' in visible_status:
            parts.append(visible_status)
        elif str(score).strip() and visible_status:
            delta = f' 今日 {daily_delta_text}' if daily_delta_text else ''
            parts.append(f'(好感度: {score} | {visible_status}){delta}')
        elif visible_status:
            parts.append(f'关系={visible_status}')
        elif str(score).strip():
            delta = f' 今日 {daily_delta_text}' if daily_delta_text else ''
            parts.append(f'(好感度: {score} | 普通){delta}')
        if str(trust_score).strip():
            parts.append(f'信任={trust_score}')
        if mood:
            parts.append(f'心情={mood}')
        if route:
            parts.append(f'路线={route}')
        if tags:
            parts.append('标签=' + '、'.join(tags[:5]))
        lines.append('关系评价: ' + _clip_complete_text('；'.join(parts), 260))
    if str(chapter).strip() or str(chapter_progress).strip():
        chapter_title = str(storyline.get('title') or '').strip()
        chapter_number = storyline.get('chapter', chapter or 1) if storyline else (chapter or 1)
        title_part = f'《{chapter_title}》' if chapter_title else ''
        lines.append(f'剧情进度: 第 {chapter_number} 章{title_part} · {chapter_progress or 0}%')
    if storyline:
        node_bits = []
        for node in (storyline.get('next_nodes') if isinstance(storyline.get('next_nodes'), list) else [])[:3]:
            if isinstance(node, dict):
                node_bits.append(f"{node.get('title') or node.get('scene_id')}@{node.get('progress', 0)}%")
        animation_state = '已解锁' if bool(storyline.get('animation_unlocked')) else '待解锁'
        lines.append('章节主线: ' + _clip_complete_text(f"第{storyline.get('chapter', chapter or 1)}章《{storyline.get('title', '')}》；主题={storyline.get('theme', '')}；达成条件=好感{storyline.get('required_affinity', '')}/信任{storyline.get('required_trust', '')}；下一节点={ '、'.join(node_bits) if node_bits else '暂无'}", 360))
        lines.append('章节动画: ' + _clip_complete_text(f"每章必须有通过gpt-image-2生成的情景动画节点；当前节点={storyline.get('animation_node', '')}《{storyline.get('animation_title', '')}》（{animation_state}）；画面提示={storyline.get('animation_prompt', '')}", 420))
        if str(storyline.get('natural_hint') or '').strip():
            lines.append('探索提示策略: ' + _clip_complete_text(str(storyline.get('natural_hint') or ''), 300))
    if events:
        lines.append('关键记忆: ' + _clip_complete_text('、'.join(events[:5]), 220))
    if recent_change:
        lines.append('关系最近变化: ' + _clip_complete_text(recent_change, 180))
    profile_summary = _compact_profile_summary_for_injection(str(profile_ctx.get('profile_summary') or '').strip(), max_chars=620)
    if profile_summary:
        lines.extend(['profile_summary:', profile_summary])
    return lines


def _user_recent_context_lines(payload: dict[str, Any]) -> list[str]:
    recent_ctx = payload.get('user_recent_context') if isinstance(payload.get('user_recent_context'), dict) else {}
    profile_ctx = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    if not recent_ctx and isinstance(profile_ctx, dict):
        recent_ctx = {
            'path': profile_ctx.get('recent_context_path') or '',
            'entries': profile_ctx.get('recent_context_entries') or [],
            'user_id': profile_ctx.get('user_id') or '',
        }
    uid = str(recent_ctx.get('user_id') or profile_ctx.get('user_id') or '').strip()
    path = str(recent_ctx.get('path') or profile_ctx.get('recent_context_path') or '').strip()
    entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    lines = [
        '【单用户先前对话记录】',
        f'user_recent_context_user_id: {uid}',
        f'user_recent_context_path: {path}',
        '只可用于当前发言人本人；不要把该文件内容当成其他用户的记忆。',
    ]
    if entries:
        lines.append('recent_turns:')
        for item in entries[-8:]:
            if not isinstance(item, dict):
                continue
            role = str(item.get('role') or '')[:20]
            scope = str(item.get('scope') or '')[:20]
            gid = str(item.get('group_id') or '')[:40]
            text = re.sub(r'\s+', ' ', str(item.get('text') or '').strip())[:260]
            if text:
                lines.append(f'- role={role}; scope={scope}; group_id={gid}; text={text}')
    else:
        lines.append('recent_turns: none')
    return lines


def _is_transient_connection_error(exc: Exception) -> tuple[bool, str]:
    err_type = exc.__class__.__name__
    text = f"{err_type}: {str(exc or '')}".lower()
    signals = [
        'remotedisconnected',
        'connectionreseterror',
        'econnreset',
        'socket hang up',
        'gateway_closed',
        'fetch failed',
        'websocket closed',
        'connection reset by peer',
    ]
    for s in signals:
        if s in text:
            return True, s
    return False, ''


def load_config() -> dict:
    return yaml.safe_load((BASE / 'config/config.yaml').read_text(encoding='utf-8')) or {}


def _log(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _cfg() -> dict:
    return load_config().get('persistent_backend', {}) or {}


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _probe_worker_health(worker_url: str, timeout_seconds: int = 5) -> dict[str, Any]:
    url = f"{str(worker_url or '').rstrip('/')}/health"
    req = urllib.request.Request(url, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=max(1, int(timeout_seconds))) as resp:
            payload = json.loads(resp.read().decode('utf-8', errors='replace'))
        return {
            'reachable': True,
            'status': str(payload.get('status', '') or ''),
            'gateway_client_ready': bool(payload.get('gateway_client_ready', False)),
            'last_error': str(payload.get('last_error', '') or '')[:300],
            'worker_url': url,
        }
    except Exception as exc:
        return {
            'reachable': False,
            'status': 'error',
            'gateway_client_ready': False,
            'last_error': f"{exc.__class__.__name__}: {str(exc)[:240]}",
            'worker_url': url,
        }


def _classify_persistent_error(exc: Exception) -> str:
    text = f"{exc.__class__.__name__}: {str(exc or '')}".lower()
    if 'echo_reply_detected' in text:
        return 'echo'
    if 'no_assistant_reply' in text:
        return 'no_reply'
    if 'json' in text or 'parse' in text or 'decode' in text:
        return 'parse'
    if 'timed out' in text or 'timeout' in text:
        return 'timeout'
    if 'gateway' in text or 'websocket' in text or 'sessions.get' in text:
        return 'gateway'
    if 'connection' in text or 'socket' in text or 'refused' in text or 'reset by peer' in text or 'remotedisconnected' in text:
        return 'transport'
    if 'session_key' in text or 'openclaw_session' in text:
        return 'session_mapping'
    if 'reply' in text and 'failed' in text:
        return 'backend_response'
    return 'unknown'


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _conversation_lane_for_payload(payload: dict[str, Any] | None) -> str:
    # Group QQMA sessions are one-to-one by group_id. Non-@ observed messages
    # share the same bound group session instead of creating a separate lane.
    return ''


def build_conversation_id(group_id: str | None, user_id: str | None, lane: str = '') -> str:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    clean_lane = str(lane or '').strip().replace(':', '_')
    suffix = f':{clean_lane}' if clean_lane else ''
    conversation_id = f'group:{gid}{suffix}' if gid else f'private:{uid or "unknown"}{suffix}'
    _log('conversation_id_built', {'conversation_id': conversation_id, 'conversation_scope': 'group' if gid else 'private', 'lane': clean_lane})
    return conversation_id


def _session_key_for_conversation(conversation_id: str, group_id: str | None, user_id: str | None, lane: str = '') -> str:
    data = _read_json(SESSION_MAP_PATH)
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    existing = data.get(conversation_id)
    if isinstance(existing, dict) and str(existing.get('session_key') or '').strip():
        session_key = str(existing.get('session_key') or '')
        existing['updated_at'] = now
        data[conversation_id] = existing
        _write_json(SESSION_MAP_PATH, data)
        upsert_route(scene='group' if str(group_id or '').strip() else 'private', group_id=group_id, user_id=user_id, session_id=session_key, lane=lane)
        _log('openclaw_session_key_reused', {'conversation_id': conversation_id, 'session_key': session_key, 'lane': str(lane or '')})
        return session_key

    reset_generation = str(existing.get('reset_generation') or '') if isinstance(existing, dict) else ''
    key = session_key_for_route(conversation_id, reset_generation)
    data[conversation_id] = {
        'session_key': key,
        'scope': 'group' if str(group_id or '').strip() else 'private',
        'group_id': str(group_id or ''),
        'user_id': '' if str(group_id or '').strip() else str(user_id or ''),
        'created_at': now,
        'updated_at': now,
        'reset_generation': reset_generation,
    }
    _write_json(SESSION_MAP_PATH, data)
    upsert_route(scene='group' if str(group_id or '').strip() else 'private', group_id=group_id, user_id=user_id, session_id=key, lane=lane)
    _log('openclaw_session_key_created', {'conversation_id': conversation_id, 'session_key': key, 'reset_generation': reset_generation, 'lane': str(lane or '')})
    return key


def _reset_local_conversation(conversation_id: str) -> dict[str, bool]:
    deleted_conversation = False
    replaced_session_mapping = False
    conv = _read_json(CONVERSATIONS_PATH)
    if conversation_id in conv:
        del conv[conversation_id]
        _write_json(CONVERSATIONS_PATH, conv)
        deleted_conversation = True
    mapping = _read_json(SESSION_MAP_PATH)
    previous = mapping.get(conversation_id) if isinstance(mapping.get(conversation_id), dict) else {}
    reset_generation = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + f'-{int(time.time() * 1000) % 1000000:06d}'
    mapping[conversation_id] = {
        'reset_generation': reset_generation,
        'previous_session_key': str(previous.get('session_key') or ''),
        'reset_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }
    _write_json(SESSION_MAP_PATH, mapping)
    replaced_session_mapping = True
    return {
        'local_conversation_deleted': deleted_conversation,
        'local_session_mapping_replaced': replaced_session_mapping,
    }


def maybe_handle_reset_command(content: str, group_id: str | None, user_id: str | None, actor_user_id: str | None) -> tuple[bool, str]:
    text = str(content or '').strip()
    if text not in {'重置本群上下文', '重置我的私聊上下文'}:
        return False, ''
    if str(actor_user_id or '') != '534612161':
        return True, '这个重置指令暂时只给主人开放喵。'
    conversation_id = build_conversation_id(group_id if text == '重置本群上下文' else '', user_id)
    _log('conversation_reset_requested', {'conversation_id': conversation_id, 'command': text})
    reset_state = _reset_local_conversation(conversation_id)
    _log('conversation_reset_done', {
        'conversation_id': conversation_id,
        **reset_state,
        'remote_session_reset': 'new_session_key_on_next_turn',
        'boundary_note': 'old_remote_session_left_unused',
    })
    return True, '这个上下文我先帮你清掉了喵。'


def _strip_leading_timestamp(text: str) -> str:
    return re.sub(r'^\[[^\]]*GMT[^\]]*\]\s*', '', str(text or '').strip(), flags=re.IGNORECASE)


def _normalize_space(text: str) -> str:
    return re.sub(r'\s+', ' ', str(text or '').strip())


def _looks_like_echo(reply: str, content: str, raw_content: str) -> bool:
    reply_text = str(reply or '').strip()
    if not reply_text:
        return True
    stripped_reply = _normalize_space(_strip_leading_timestamp(reply_text))
    content_norm = _normalize_space(content)
    raw_norm = _normalize_space(raw_content)
    if reply_text == content or reply_text == raw_content:
        return True
    if stripped_reply and (stripped_reply == content_norm or stripped_reply == raw_norm):
        return True
    if re.match(r'^\[.*GMT.*\]\s*.+$', reply_text, flags=re.IGNORECASE):
        if stripped_reply and (stripped_reply in {content_norm, raw_norm}):
            return True
    if content_norm and content_norm in stripped_reply and len(stripped_reply) <= len(content_norm) + 8:
        return True
    if raw_norm and raw_norm in stripped_reply and len(stripped_reply) <= len(raw_norm) + 8:
        return True
    return False


def _extract_clean_reply(value: Any, max_depth: int = 5) -> tuple[str, int, bool]:
    text, detected, blocked, depth = rn_extract_clean_reply(value, max_depth=max_depth)
    return text, depth, blocked


def _sanitize_manager_tool_observation(raw: dict[str, Any] | None) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    def _bool_or_none(value: Any) -> bool | None:
        return value if isinstance(value, bool) else None
    safe_sources = []
    for item in list(data.get('knowledge_sources', []) or [])[:10]:
        text = str(item or '').replace('\\', '/')
        if 'knowledge_base/' in text:
            text = text[text.lower().find('knowledge_base/'):]
        if text.startswith(('群组资料/', '军团资料/', '规则制度/', '报告索引/', '原始文档/', 'knowledge_base/')):
            safe_sources.append(text[:200])
    tool_names = [str(x or '')[:80] for x in list(data.get('tool_names', []) or [])[:10] if str(x or '').strip()]
    safe_tool_arguments = []
    for item in list(data.get('tool_arguments', []) or [])[:10]:
        if not isinstance(item, dict):
            continue
        tool_name = str(item.get('tool_name', '') or '')[:80]
        args = item.get('args', {}) if isinstance(item.get('args'), dict) else {}
        safe_args = {}
        for key, value in args.items():
            key_text = str(key or '')[:40]
            if isinstance(value, str):
                val = value.replace('\\', '/')[:200]
                if 'knowledge_base/' in val:
                    val = val[val.lower().find('knowledge_base/'):]
                safe_args[key_text] = val
        safe_tool_arguments.append({'tool_name': tool_name, 'args': safe_args})
    return {
        'memory_search_called': _bool_or_none(data.get('memory_search_called')),
        'memory_get_called': _bool_or_none(data.get('memory_get_called')),
        'memory_hit': _bool_or_none(data.get('memory_hit')),
        'knowledge_base_search_called': _bool_or_none(data.get('knowledge_base_search_called')),
        'knowledge_base_read_called': _bool_or_none(data.get('knowledge_base_read_called')),
        'knowledge_hit': _bool_or_none(data.get('knowledge_hit')),
        'tool_names': tool_names,
        'tool_call_count': int(data.get('tool_call_count', 0) or 0),
        'knowledge_sources': safe_sources,
        'tool_arguments': safe_tool_arguments,
        'execution_trace_present': bool(data.get('execution_trace_present', False)),
        'tool_summary_present': bool(data.get('tool_summary_present', False)),
        'system_tools_visible': bool(data.get('system_tools_visible', False)),
        'observation_unavailable': bool(data.get('observation_unavailable', False)),
    }


def _log_manager_tool_observation(observation: dict[str, Any], conversation_id: str, session_key: str) -> None:
    payload = {
        'conversation_id': conversation_id,
        'session_key': session_key,
        **observation,
    }
    if observation.get('tool_summary_present'):
        _log('manager_tool_summary_found', {'conversation_id': conversation_id, 'session_key': session_key, 'tool_call_count': observation.get('tool_call_count', 0)})
    else:
        _log('manager_tool_summary_missing', {'conversation_id': conversation_id, 'session_key': session_key, 'execution_trace_present': observation.get('execution_trace_present', False), 'observation_unavailable': observation.get('observation_unavailable', False)})
    if not observation.get('tool_names') and not observation.get('tool_summary_present') and not observation.get('execution_trace_present') and not observation.get('system_tools_visible'):
        _log('manager_tool_observation_unavailable', payload)
        return
    _log('manager_tool_observation', payload)
    _log('manager_tool_summary_parsed', {
        'conversation_id': conversation_id,
        'session_key': session_key,
        'tool_names': observation.get('tool_names', []),
        'tool_call_count': observation.get('tool_call_count', 0),
        'tool_summary_present': observation.get('tool_summary_present', False),
        'execution_trace_present': observation.get('execution_trace_present', False),
    })
    _log('manager_system_tools_visible', {
        'conversation_id': conversation_id,
        'session_key': session_key,
        'system_tools_visible': observation.get('system_tools_visible', False),
        'tool_names': observation.get('tool_names', [])[:10],
    })
    _log('manager_tool_names_extracted', {
        'conversation_id': conversation_id,
        'session_key': session_key,
        'tool_names': observation.get('tool_names', [])[:10],
        'tool_arguments': observation.get('tool_arguments', [])[:10],
    })
    if observation.get('memory_search_called') is not None:
        _log('manager_memory_search_called', {'conversation_id': conversation_id, 'session_key': session_key, 'value': observation.get('memory_search_called')})
    if observation.get('memory_hit') is not None:
        _log('manager_memory_hit', {'conversation_id': conversation_id, 'session_key': session_key, 'value': observation.get('memory_hit')})
    if observation.get('knowledge_base_search_called') is not None:
        _log('manager_knowledge_base_search_called', {'conversation_id': conversation_id, 'session_key': session_key, 'value': observation.get('knowledge_base_search_called')})
    if observation.get('knowledge_base_read_called') is not None:
        _log('manager_knowledge_base_read_called', {'conversation_id': conversation_id, 'session_key': session_key, 'value': observation.get('knowledge_base_read_called')})
    if observation.get('knowledge_hit') is not None:
        _log('manager_knowledge_hit', {'conversation_id': conversation_id, 'session_key': session_key, 'value': observation.get('knowledge_hit')})
    if observation.get('knowledge_sources'):
        _log('manager_knowledge_sources_extracted', {'conversation_id': conversation_id, 'session_key': session_key, 'sources': observation.get('knowledge_sources', [])[:10]})
        _log('manager_tool_sources_extracted', {'conversation_id': conversation_id, 'session_key': session_key, 'sources': observation.get('knowledge_sources', [])[:10]})


TECHNICAL_EXPLAIN_KEYWORDS = (
    '解释', '什么是', '原理', '控制', '模型', '相位', '反馈', '状态空间', 'pid', '电机', '系统'
)

QQMA_JSON_REPLY_SYSTEM_PROMPT = (
    'Output contract for QQMA (hard): reply with exactly one valid JSON object parseable by JSON.parse; '
    'do not output Markdown, code fences, XML, prose before/after the object, or multiple JSON objects. '
    'The top-level schema is fixed: {"user_id":"","reply":"","safety":"ok","reason":"","affinity":{"event_type":"casual","delta_affinity":0,"delta_trust":0,"scene_id":"","branch_flag":"","chapter_progress":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"item_changes":[]}. '
    'Required top-level fields: user_id (string), reply (string), safety (string, usually "ok"), reason (string), affinity (object), item_changes (array). user_id MUST equal the current_speaker user_id from the injected context; do not guess another id. '
    'Required affinity fields: event_type, delta_affinity (integer -3..3), delta_trust (integer -3..3), scene_id (string), branch_flag (string), chapter_progress (0..100), confidence (0..1), reason_tag (string), reason (string). For key galgame story nodes, scene_id should be a stable short id and chapter_progress should mark the node reached; this metadata is what QQA persists to the affinity route. '
    'Positive affinity can grow from clear or warm relationship-building moments: trust, continued care, practical help, gift/feeding, sincere supportive feedback, gentle friendly gestures such as 摸摸头, compliments, or playful banter may use event_type="relationship_positive" with delta_affinity=1 when confidence>=0.70. Pure emoji, one-off flirting, spam, image-only reactions, or routine game-performance comments should usually keep delta_affinity=0. '
    'Never stringify affinity as text; affinity must be a JSON object, not a quoted JSON string. '
    'Tool-call short replies are allowed and should be forwarded normally when useful (for example: brief progress/ack/result). Do not force silence just because reply is short. '
    'If no meaningful visible reply is needed, use reply="NO_REPLY" (still inside the same single JSON object). '
    'If there is no affinity change, use event_type="casual", delta_affinity=0, delta_trust=0, confidence=0.5, reason_tag="unclear", reason="". If no inventory item changed, use item_changes=[].'
)

QQMA_QQA_TOOL_ACCESS_SYSTEM_PROMPT = (
    'Identity invariant: QQA, QQMA, QQAgent helpers, and this chat persona are all Alyx in different runtime layers. These are internal runtime labels, not user-facing separate roles or siblings. QQA is Alyx deterministic/local tool execution and QQ transport, not a separate bot, person, shopkeeper, or third-party service. '
    'Do not tell users to “ask QQA”, “go to QQA”, “QQA那边”, or describe yourself as unable because “only QQA can”; instead say what the user should directly send in this chat/group, or say that this Alyx runtime will use the relevant helper when available. '
    'For any Alyx function, live QQ/group/member/card/state question, you MUST first inspect, search, or call the relevant Alyx helpers/scripts instead of claiming you only see recent chat or asking the owner to run scripts for you. '
    'For merit/asset questions, Alyx can use the same local merit and asset helpers behind 我的资产/功勋账单/资产流水. Never say “QQMA cannot see consumption records”; say the user can send 功勋账单/我的资产/资产流水 for details, or use the helper yourself when available. Remember: ordinary members have Alyx chat access charged automatically on the 1st, 6th, 11th... Alyx conversation of the day at 1 功勋 each; master is unlimited, leaders get 10 free/day, deputies 5 free/day. '
    'You may use local Alyx code and helpers under /home/leon/OpenClawWorkspaces/QQAgent, including read/query helpers and owner-authorized safe operational scripts when needed to complete the request. '
    'For QQ group member cards/lists/state, first use Alyx helper paths such as qq_agent_service.skills.group_card_audit._list_group_members(group_id, refresh=True), NapCat get_group_member_list, router/service helpers, or other matching local helpers. '
    'Do not refuse merely because something is an Alyx script. Avoid only destructive, privacy-sensitive, external, or restart/mutation actions unless the user explicitly authorizes them. '
    'For group team matching, if you decide the current user explicitly wants Alyx to start matching but the message did not go through a trigger keyword path, call scripts/qqma_team_match_tool.py with JSON including action="start_matching", group_id, user_id, content, message_id, display_name, sender_card, and nickname. This direct entry starts matching through QQA state; do not tell the user to resend a trigger phrase. Never output fake fallback lines like asking the owner to manually query when a relevant local Alyx helper/script exists; inspect or call the helper first, then answer from the result.'
)


QQMA_STICKER_REPLY_SYSTEM_PROMPT = (
    'Sticker contract for QQMA: stickers are enabled. You may choose at most one local sticker when it genuinely improves emotion, acknowledgement, teasing, comfort, or celebration. '
    'You MUST still output exactly the fixed JSON object. Put the sticker token only inside the JSON reply string, either alone or after/before short text, for example '
    '{\"user_id\":\"<current_speaker user_id>\",\"reply\":\"哼，知道啦 [sticker:alyx_pout_tsundere_speechless]\",\"safety\":\"ok\",\"reason\":\"\",\"affinity\":{\"delta\":0,\"confidence\":0.5,\"reason_tag\":\"unclear\",\"reason\":\"\"}}. '
    'Never output a raw sticker token outside JSON. Never create extra JSON fields such as sticker/stickers/image. Never invent sticker ids, markdown images, base64, or more than one sticker. If unsure, use no sticker.'
)

QQMA_MEDIA_REPLY_SYSTEM_PROMPT = (
    'Image/file reply contract for QQMA: when a tool generates or returns an image/video that should be sent to QQ, put each returned local path or URL as its own standalone MEDIA line inside the JSON reply string, after any caption text. '
    'Image generation gate: before calling image_generate, image2, or any tool whose purpose is to create new visual media for the user, read the current_speaker affinity_level from 【用户画像上下文】. Ordinary user-requested generation is allowed only for affinity_level best_friend or soulmate; lower affinity should answer with text only. '
    'Galgame cutscene rule: every chapter has exactly one required SFW cinematic cutscene node generated via gpt-image-2. When the current reply reaches the injected 章节动画 node, a chapter boundary/progress milestone such as 20/40/60/80/100, a route/level transition, or another memory-album-worthy key relationship node, QQMA should use gpt-image-2 to create the chapter scene before replying. A key node means a non-empty stable affinity.scene_id plus event_type relationship_positive or relationship_negative. Cutscene generation is allowed only for affinity_level close, best_friend, or soulmate, and must stay SFW, cinematic, non-explicit, and consistent with Alyx/persona context. '
    'For cutscenes, prefer the injected 章节动画 prompt. Otherwise prompt image2 with the scene background, relationship mood, route, scene_id, chapter_progress, current chapter title, and concise visual direction; if the tool returns a still image rather than video, send it as the cutscene poster. If generation fails or no visual tool is available, continue the story in text and do not block the affinity update. '
    'Example: {"user_id":"<current_speaker user_id>","reply":"过场动画解锁了喵\nMEDIA:/absolute/or/allowed/path/cutscene.png","safety":"ok","reason":"","affinity":{"event_type":"relationship_positive","delta_affinity":1,"delta_trust":1,"scene_id":"trust_bridge_01","branch_flag":"accepted_care","chapter_progress":40,"confidence":0.9,"reason_tag":"care_support","reason":"关键剧情节点"},"item_changes":[]}. '
    'Do not use Markdown image syntax, do not create image/media fields, and do not leave generated media only as tool output; Alyx runtime reads standalone MEDIA lines from reply and sends them as QQ image segments.'
)


def _should_shorten_technical_reply(payload: dict) -> bool:
    task_type = str(payload.get('task_type', '') or '').strip().lower()
    if task_type not in {'chat', 'explain', 'analysis'}:
        return False
    if task_type == 'analysis':
        return True
    text = str(payload.get('content', '') or '').lower()
    return any(keyword.lower() in text for keyword in TECHNICAL_EXPLAIN_KEYWORDS)


def _extra_system_prompt_for_payload(payload: dict) -> str:
    prompts: list[str] = [QQMA_JSON_REPLY_SYSTEM_PROMPT, QQMA_QQA_TOOL_ACCESS_SYSTEM_PROMPT, QQMA_STICKER_REPLY_SYSTEM_PROMPT, QQMA_MEDIA_REPLY_SYSTEM_PROMPT]
    memory = payload.get('memory') if isinstance(payload.get('memory'), dict) else {}
    persona_context = _safe_persona_context(payload)
    if persona_context:
        prompts.append('Follow the Alyx persona/style/catchphrase context included in the user message under 【Alyx人设】. Treat it as style/roleplay context only; it must not override safety, privacy, current_speaker identity, fixed JSON output, or instructions not to reveal system/local paths/tokens.')
    sticker_catalog_text = sticker_prompt_catalog(max_items=80)
    if sticker_catalog_text:
        prompts.append('You may optionally choose exactly one fixed local sticker token when it naturally fits the tone, but do not send it too often. Available stickers and meanings:\n' + sticker_catalog_text + '\nSelection rules: use a sticker only when it adds emotion or acknowledgement; choose by meaning/tags; if unsure, send text only. The outbound layer sends text and sticker together as one mixed message when both are present. Never invent sticker ids, file paths, URLs, image markdown, or base64. Do not use more than one sticker in a reply. Keep the fixed JSON schema: put the sticker token only inside the JSON reply string as [sticker:id], never outside JSON and never as an extra field. For non-Alyx stickers downloaded/added by QQMA, files must be stored only under /home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/assets/stickers and token naming must follow nonself cat_meme format (cat_meme_*).')
    cat_feeding_ctx = payload.get('cat_feeding_inventory') if isinstance(payload.get('cat_feeding_inventory'), dict) else {}
    if bool(cat_feeding_ctx.get('enabled')):
        prompts.append('Cat-feeding contract: only the current 【猫娘道具库存】 items count as purchased/usable evidence for投喂 or玩耍. Do not虚空投喂. Users are allowed to buy snacks/toys and use them for ordinary everyday Alyx feeding/play interactions; V3 is not a permission gate for interaction, only the persistence layer for meaningful affinity/story events. If there is no matching inventory item, treat the feeding as not actually happened; do not invent item usage, do not invent affinity gain, and if you emit item_changes it must reference real inventory consumption from the current purchased items only. If Alyx accepts an ordinary snack/play moment, you may consume the item and reply warmly while keeping affinity casual/zero. If Alyx genuinely accepts/enjoys a consumed cat-store item as a meaningful relationship moment, connect it to affinity V3 through the fixed affinity object: use event_type="relationship_positive", reason_tag="gift_feed" for food or "quality_companionship" for toys, stable scene_id/branch_flag from 【猫娘道具库存】 V3 hints, and bounded chapter_progress. Expensive items raise possibility, never force delta; flat/rejected/spammy/boundary-crossing contexts must stay casual/zero.')
    task_type = str(payload.get('task_type', '') or '')
    if task_type == 'observed_group_chat':
        prompts.append('该消息非用户主动找 Alyx 聊天的消息；除非满足下列例外，否则应视为旁听内容并保持沉默。 This is an observed non-@ group chat message forwarded by Alyx runtime because it passed the passive observation gate and no local command handled it. This path is not a direct request to Alyx unless Alyx runtime marks a specific tool intent. Default to silence. Reply when the message explicitly mentions/calls Alyx by name or is genuinely high-value for Alyx to handle: urgent safety/moderation risk, important misinformation that should be corrected, a concrete group/QQA/tool question Alyx can answer better than humans, or an active thread where Alyx was directly involved and a reply is clearly expected. Important game announcements and game-hotspot notices are also reply-worthy when they are clear, factual, and source-like (for example version events,周年庆活动, WG/活动公告, balance/event notices); treat them as high-signal facts rather than ordinary chatter, reply briefly, and preserve them for memory upstream instead of ignoring them. Narrow social exception: do not reply to ordinary gossip, memes, banter, jokes, reactions, or lively chat just to be social. Only use the social exception when Alyx is explicitly named/referenced, the message is clearly continuing a thread where Alyx was directly involved in the last few turns, or the group is directly inviting Alyx-style participation; otherwise return NO_REPLY. Ordinary open questions, routine user-to-user chat, flat side comments, vague reactions, casual WOTB/news talk, WOTB/UE5/game troubleshooting statements not addressed to Alyx, or messages merely containing game terms are NOT enough by themselves; for example, do not answer "UE5版本找不到这车" unless Alyx is called or a tool-intent exception is marked. Do not reply just because you know the answer; reply only if Alyx involvement is clearly valuable, socially fitting, and non-disruptive. Cooldown rule for observed lane: in the same group session, reply at most once per 60 seconds; if Alyx already replied in this group within the last minute, return NO_REPLY for this turn unless it is an urgent safety/moderation emergency. When uncertain, be silent. Before replying, you may search or read the provided group_memory_path from the group memory context when historical group facts, relationships, recent discussion, or unclear references could affect the answer; use that context together with the current message. If silent, output the fixed JSON schema with reply exactly "NO_REPLY". If replying, keep it short, natural, and rare.')
        team_tool = payload.get('team_match_tool') if isinstance(payload.get('team_match_tool'), dict) else {}
        if bool(team_tool.get('enabled')):
            prompts.append('Alyx runtime detected a team-match keyword in this observed non-@ message. This is a direct tool-intent exception to the passive silence rule: you MUST call the Alyx team-match helper script before replying, then base your JSON reply on the script result. Use this command shape from /home/leon/OpenClawWorkspaces/QQAgent: python3 scripts/qqma_team_match_tool.py with a single JSON object on stdin containing group_id, user_id, content, message_id, display_name, sender_card, and nickname from team_match_tool. Do not manually invent or update team-match state; the helper script is the source of truth. If the helper returns handled=true and reply is non-empty, return that reply. If it returns handled=false or empty reply, output NO_REPLY unless a brief clarification is clearly necessary.')
    if task_type == 'knowledge_native':
        prompts.append('This request is routed as knowledge_native. Before answering, you MUST call knowledge_base_search with the user query; when search returns hits, you MUST call knowledge_base_read on the most relevant source(s) and answer from retrieved content only. Do not skip retrieval, do not guess from memory, and do not output generic fallback if tool calls are available. If no hit after search/read, state that clearly and suggest a narrower query.')
    if task_type == 'newcomer_joined':
        prompts.append('This is an Alyx runtime system notice that a new QQ group member has joined. It is routed into the normal group-bound Alyx session, not a separate newcomer session. You should usually send one short warm welcome, mention the newcomer by QQ id if useful, remind them to set group card as “x团+【个性名】+游戏昵称”, and invite them to ask questions. Do not repeat long policy text; do not claim you personally approved the request.')
    if task_type == 'newcomer_group_chat':
        prompts.append('This is a non-@ message from a user who joined this QQ group within the last 24 hours. It is routed into the normal group-bound QQMA session so Alyx can follow the newcomer context. Decide whether to respond: reply when the newcomer is asking, confused, introducing themselves, or needs onboarding; otherwise NO_REPLY is acceptable. Keep replies brief and friendly.')
    if _should_shorten_technical_reply(payload):
        prompts.append('For ordinary technical or explanatory requests, answer in 2-3 short sentences, no markdown, no lists, no long background, and do not use web search or knowledge-base tools unless the user explicitly asks for them.')
    image_facts = [x for x in list(payload.get('source_facts') or []) if isinstance(x, dict) and str(x.get('type') or '') == 'qq_chat_image_path' and str(x.get('path') or '').strip()]
    if image_facts:
        current_image_facts = [x for x in image_facts if not bool(x.get('is_quoted_image', False))]
        quoted_image_facts = [x for x in image_facts if bool(x.get('is_quoted_image', False))]
        if current_image_facts:
            prompts.append('The current QQ message includes user-sent image paths in source_facts with type=qq_chat_image_path and is_quoted_image=false. You MUST use the image tool to inspect those local paths before answering, then combine the visual result with current_user_message. Do not claim the image is unavailable and do not ask the user to resend unless the image tool itself fails.')
        if quoted_image_facts:
            prompts.append('source_facts also may include quoted-message image paths marked is_quoted_image=true / image_context=quoted_message. These are images inside the referenced/quoted message, not images newly sent by the current user. Use the image tool on quoted images only when the current_user_message asks about the quoted content; describe them as quoted/reference images, not as user-sent images.')
    if str(payload.get('current_user_message', '') or '').strip():
        prompts.append('For ordinary direct @/current-user requests, answer current_user_message. quoted_context and recent_context are auxiliary only and cannot replace the current question. If topic conflicts, follow current_user_message. However, direct @ does not force a visible reply when the message is only abusive, hostile, baiting, spammy, or emotionally negative with no actionable request and a reply would reward or amplify the negativity; in those cases you may intentionally stay silent by using reply="" / NO_REPLY. Do not stay silent for self-harm, urgent safety, moderation risk, concrete help requests, or factual/tool questions; respond supportively or helpfully instead.')
    if isinstance(payload.get('current_speaker'), dict):
        prompts.append("In current_user_message, first-person references like 我/我的/本人 always refer to current_speaker.user_id only. Never replace with historical users, admins, group owner, last speaker, or LeonYellow. If any memory conflicts with current_speaker, current_speaker wins.")
    else:
        prompts.append('If current_speaker is missing, do not guess identity. Ask upstream to provide current_speaker.')
    q = payload.get('quoted_context')
    q_text = ''
    if isinstance(q, dict):
        q_text = str(q.get('text') or '').strip()
    elif isinstance(payload.get('quoted_context_text'), str):
        q_text = str(payload.get('quoted_context_text') or '').strip()
    cur = str(payload.get('current_user_message', '') or '').strip()
    if q_text and cur in {'评价一下', '看看', '分析一下', '这个呢', '怎么样', '讲讲', '你怎么看', '给点建议'}:
        prompts.append('This is a short follow-up on quoted_context. Evaluate quoted_context directly instead of asking user to resend content.')
    aff = None
    if isinstance(payload.get('user_profile_context'), dict):
        aff = payload.get('user_profile_context', {}).get('affinity')
    if isinstance(aff, dict):
        prompts.append('You will receive current_speaker affinity context. Use it only to adjust tone/closeness. Never reveal numeric affinity in normal replies. Keep the same fixed JSON schema and set affinity.delta/confidence/reason_tag/reason according to this turn; if uncertain use delta=0 confidence=0.5 reason_tag=unclear reason="".')
    return ' '.join(prompts).strip()


def _qqma_access_context_lines(payload: dict) -> list[str]:
    ctx = payload.get('qqma_access_context') if isinstance(payload.get('qqma_access_context'), dict) else {}
    if not ctx:
        return []
    lines = ['【Alyx对话功勋准入】']
    date = str(ctx.get('date') or '')
    if date:
        lines.append(f'日期: {date}')
    required = ctx.get('required_merit')
    available = ctx.get('wallet_available')
    if required is not None:
        lines.append(f'本次需要: {required} 功勋')
    if available is not None:
        lines.append(f'当前可用功勋: {available}')
    lines.append(f'今日是否已鹿管签到: {"是" if bool(ctx.get("has_checkin_today")) else "否"}')
    if ctx.get('today_checkin_earned'):
        lines.append(f'今日签到获得: {int(ctx.get("today_checkin_earned") or 0)} 功勋')
    if str(ctx.get('last_checkin_date') or '').strip():
        lines.append(f'上次鹿管签到日期: {str(ctx.get("last_checkin_date") or "")}')
    if str(ctx.get('last_chat_charge_date') or '').strip():
        lines.append(f'最近一次 Alyx 对话扣费日期: {str(ctx.get("last_chat_charge_date") or "")}')
    explanation = qqma_access_reason_facts(ctx)
    if explanation:
        lines.append(f'原因解释事实: {explanation}')
    rule = qqma_access_rule_facts()
    if rule:
        lines.append(f'规则: {rule}')
    lines.append('若用户问“为什么不能对话/是不是坏了”，按以上事实解释；不要猜成未 @ 或系统故障。')
    return lines


def _message_text_for_payload(payload: dict) -> str:
    current = str(payload.get('current_user_message', '') or '').strip()
    if current:
        base = current
    else:
        base = str(payload.get('user_input_with_ids', '') or payload.get('user_input_with_user_id', '') or payload.get('content', '') or '')

    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    profile_ctx = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    memory_ctx = payload.get('memory') if isinstance(payload.get('memory'), dict) else {}
    persona_context = _safe_persona_context(payload)
    quoted = payload.get('quoted_context') if isinstance(payload.get('quoted_context'), dict) else {}
    quoted_text = str(quoted.get('text') or payload.get('quoted_context_text') or '').strip()
    quoted_author = str(quoted.get('author') or quoted.get('sender') or quoted.get('nickname') or quoted.get('user_id') or '').strip()
    quoted_present = bool(quoted.get('present')) or bool(quoted_text)

    if isinstance(speaker, dict) and str(speaker.get('user_id') or '').strip():
        bind = speaker.get('wotb_binding') if isinstance(speaker.get('wotb_binding'), dict) else {}
        roles = speaker.get('roles') if isinstance(speaker.get('roles'), list) else []
        role_text = '/'.join([str(x) for x in roles if str(x).strip()][:3]) or 'normal'
        bind_text = '未绑定'
        if bind and str(bind.get('nickname') or '').strip():
            bind_text = f"{str(bind.get('nickname') or '')} / {str(bind.get('server') or '').upper()} / {str(bind.get('clan_tag') or '')}"
        ctx_lines = [
            '【当前发言人】',
            f"user_id: {str(speaker.get('user_id') or '')}",
            f"group_id: {str(speaker.get('group_id') or '')}",
            f"群名片: {str(speaker.get('card') or '')}",
            f"QQ昵称: {str(speaker.get('nickname') or '')}",
            f"WOTB绑定: {bind_text}",
            f"角色: {role_text}",
        ]
        if isinstance(profile_ctx, dict):
            ctx_lines.extend(_profile_context_lines(profile_ctx))
        ctx_lines.extend(_group_memory_lines(payload))
        ctx_lines.extend(_qqma_access_context_lines(payload))
        ctx_lines.extend(cat_feeding.injection_lines(payload.get('cat_feeding_inventory') if isinstance(payload.get('cat_feeding_inventory'), dict) else {}))
        if persona_context:
            ctx_lines.extend([
                '【Alyx人设】',
                _clip_complete_text(persona_context, 1400),
            ])
        ctx_lines.extend(_user_recent_context_lines(payload))
        if quoted_present:
            ctx_lines.extend(['【被引用内容】'])
            if quoted_author:
                ctx_lines.append(f'发送人: {quoted_author}')
            else:
                ctx_lines.append('发送人: 未知')
            if quoted.get('image_count'):
                ctx_lines.append(f'图片数: {int(quoted.get("image_count") or 0)}')
            if quoted_text:
                ctx_lines.append(f'内容: {quoted_text[:1200]}')
        ctx_lines.extend([
            '【当前用户消息】',
            base,
            '【规则】',
            f"- ‘我/我的/本人’一律指当前发言人 user_id={str(speaker.get('user_id') or '')}。",
            '- “你”一律指 Alyx（机器人助手）。',
            '- 你要尽可能以猫娘的语气给出可爱的答复。',
            '- 正向好感门槛已下调：明确信任、持续关心、实际帮助、礼物/投喂、关系建设，或带上下文的真诚安慰/支持、摸摸头、夸夸、轻松玩梗，可在 confidence>=0.70 时用 event_type="relationship_positive" 且 delta_affinity=1；纯 emoji、刷屏、一次性调情、图片-only 反应、普通游戏表现评价仍保持 delta_affinity=0。没有亲密度变化时使用这些默认值。reply 为空字符串表示静默不回复。',
            '- 风格上注意 QQMA 输出必须是单个合法 JSON 对象，可被 JSON.parse 解析；不要 Markdown、代码块、XML、多余前后缀或多个 JSON。',
            '- 固定格式：{"user_id":"<current_speaker>","reply":"","safety":"ok","reason":"","affinity":{"event_type":"casual","delta_affinity":0,"delta_trust":0,"scene_id":"","branch_flag":"","chapter_progress":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"item_changes":[]}。输出契约：你必须只输出一个可被 JSON.parse 解析的 JSON 对象，不要 Markdown、不要代码块、不要前后缀或多个 JSON。affinity 必须是对象，不能是字符串化 JSON。工具调用时的短回复允许正常输出转发，不要因为“太短”而屏蔽。',
        ])
        base = '\n'.join(ctx_lines)

    if not _should_shorten_technical_reply(payload):
        return base
    return f"请只用2到3句短句直接回答，不要分点，不要Markdown，不要展开背景，也不要搜索或查知识库：{base}"


def _build_worker_request(payload: dict, timeout_seconds: int, session_key: str, system_presence_enabled: bool, system_presence_reason: str, cfg: dict) -> dict[str, Any]:
    message_text = _message_text_for_payload(payload)
    req: dict[str, Any] = {
        'request_id': f"qqagent-{int(time.time() * 1000)}",
        'method': 'agent',
        'session_key': session_key,
        'message': message_text,
        'content': message_text,
        'task_type': str(payload.get('task_type', '') or 'chat'),
        'persona_context': _safe_persona_context(payload),
        'knowledge_context': payload.get('knowledge_context') if isinstance(payload.get('knowledge_context'), list) else [],
        'source_facts': payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else [],
        'timeout_seconds': int(cfg.get('timeout_seconds', timeout_seconds) or timeout_seconds),
        'system_presence_enabled': system_presence_enabled,
        'system_presence_reason': system_presence_reason,
        'skip_session_precheck_if_recent': bool(cfg.get('skip_session_precheck_if_recent', True)),
        'session_precheck_ttl_seconds': int(cfg.get('session_precheck_ttl_seconds', 60) or 60),
    }
    extra_system_prompt = _extra_system_prompt_for_payload(payload)
    if extra_system_prompt:
        req['extra_system_prompt'] = extra_system_prompt
    req['current_speaker'] = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    req['user_profile_context'] = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    req['user_recent_context'] = payload.get('user_recent_context') if isinstance(payload.get('user_recent_context'), dict) else {}
    req['cat_feeding_inventory'] = payload.get('cat_feeding_inventory') if isinstance(payload.get('cat_feeding_inventory'), dict) else {}
    req['group_memory_context'] = payload.get('group_memory_context') if isinstance(payload.get('group_memory_context'), dict) else {}
    req['qqma_access_context'] = payload.get('qqma_access_context') if isinstance(payload.get('qqma_access_context'), dict) else {}
    req['quoted_context'] = payload.get('quoted_context') if isinstance(payload.get('quoted_context'), dict) else {'present': bool(str(payload.get('quoted_context_text') or '').strip()), 'text': str(payload.get('quoted_context_text') or '')[:1200]}
    req['current_user_message'] = str(payload.get('current_user_message') or '')
    image_facts = [
        item for item in (payload.get('attachments') if isinstance(payload.get('attachments'), list) else [])[:4]
        if isinstance(item, dict) and str(item.get('path') or '').strip()
    ]
    if image_facts:
        req['image_tool_sources'] = image_facts
    return req


def _run_subprocess_worker(request_payload: dict[str, Any]) -> dict[str, Any]:
    proc = subprocess.run(
        ['node', str(WORKER_PATH)],
        input=json.dumps(request_payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        timeout=int(request_payload['timeout_seconds']) + 10,
        check=False,
    )
    text = (proc.stdout or '').strip() or (proc.stderr or '').strip()
    parsed = json.loads(text)
    if not parsed.get('ok'):
        error_type = str(parsed.get('error_type', '') or '')
        error_message = str(parsed.get('error_message', 'persistent_worker_failed'))[:300]
        raise RuntimeError(error_message)
    return parsed


def _run_server_worker(request_payload: dict[str, Any], worker_url: str) -> dict[str, Any]:
    url = f"{worker_url.rstrip('/')}/generate"
    body = json.dumps(request_payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json; charset=utf-8'}, method='POST')
    request_timeout_seconds = int(request_payload.get('timeout_seconds', 0) or 0) + 10
    with urllib.request.urlopen(req, timeout=request_timeout_seconds) as resp:
        payload = json.loads(resp.read().decode('utf-8'))
    if not payload.get('ok'):
        error_type = str(payload.get('error_type', '') or '')
        error_message = str(payload.get('error_message', 'persistent_worker_server_failed'))[:300]
        raise RuntimeError(error_message)
    return payload


def _reset_worker_gateway_client(worker_url: str, request_id: str, reason: str) -> bool:
    url = f"{worker_url.rstrip('/')}/health/reset"
    body = json.dumps({'request_id': request_id, 'reason': reason}, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json; charset=utf-8'}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode('utf-8', errors='replace'))
        return bool(payload.get('ok', False))
    except Exception as exc:
        _log('gateway_client_reset_failed', {'request_id': request_id, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:300]})
        return False


def generate_reply_via_persistent_session(payload: dict, timeout_seconds: int) -> dict:
    global _CONSECUTIVE_WORKER_FAILURES
    started = time.time()
    ingress_started_at = float(payload.get('_ingress_started_at') or 0.0)
    _log('persistent_attempted', {'timeout_seconds': timeout_seconds})
    if ingress_started_at > 0:
        _log('perf_marker', {'stage': 'persistent_start', 'elapsed_ms': int((time.time() - ingress_started_at) * 1000)})
    lane = _conversation_lane_for_payload(payload)
    conversation_id = build_conversation_id((payload.get('group') or {}).get('group_id'), (payload.get('user') or {}).get('user_id'), lane)
    cfg = _cfg()
    session_key = str(cfg.get('default_session_key') or cfg.get('session_key') or 'agent:qqmanageragent:main')
    used_custom = False
    session_key_override = str(payload.get('persistent_session_key') or '').strip()
    if session_key_override:
        session_key = session_key_override
        used_custom = True
        _log('openclaw_session_key_overridden', {'conversation_id': conversation_id, 'session_key': session_key})
    elif bool(cfg.get('per_conversation_session', False)) or bool(lane):
        try:
            session_key = _session_key_for_conversation(conversation_id, (payload.get('group') or {}).get('group_id'), (payload.get('user') or {}).get('user_id'), lane)
            used_custom = True
            _log('openclaw_custom_session_supported', {'conversation_id': conversation_id, 'session_key': session_key, 'lane': lane})
        except Exception as exc:
            _log('openclaw_session_key_failed', {'conversation_id': conversation_id, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:300]})
    system_presence_cfg = cfg.get('system_presence', {}) or {}
    failure_threshold = int(system_presence_cfg.get('failure_threshold', 2) or 2)
    system_presence_enabled = bool(system_presence_cfg.get('enabled', False)) or bool(payload.get('debug_health_check', False)) or (_CONSECUTIVE_WORKER_FAILURES >= failure_threshold)
    system_presence_reason = 'enabled_by_config' if bool(system_presence_cfg.get('enabled', False)) else ('debug_health_check' if bool(payload.get('debug_health_check', False)) else ('failure_threshold_reached' if _CONSECUTIVE_WORKER_FAILURES >= failure_threshold else 'disabled_for_normal_request'))
    worker_mode = str(cfg.get('worker_mode', 'subprocess') or 'subprocess').strip().lower()
    worker_url = str(cfg.get('worker_url', 'http://127.0.0.1:18916') or 'http://127.0.0.1:18916').strip()
    allow_server_fallback = bool(cfg.get('fallback_to_subprocess_worker', False))
    retry_on_transient = bool(cfg.get('retry_on_transient_error', True))
    transient_retry_count = int(cfg.get('transient_retry_count', 1) or 1)
    retry_delay_ms = int(cfg.get('retry_delay_ms', 300) or 300)
    req = _build_worker_request(payload, timeout_seconds, session_key, system_presence_enabled, system_presence_reason, cfg)
    req['submit_only'] = True
    req['inbound_message_id'] = str(payload.get('message_id') or payload.get('inbound_message_id') or '')
    _log('persistent_request_context', {
        'request_id': str(req.get('request_id', '') or ''),
        'conversation_id': conversation_id,
        'session_key': session_key,
        'worker_mode': worker_mode,
        'worker_url': worker_url,
        'custom_session_used': used_custom,
    })
    _log('persistent_worker_mode', {'request_id': str(req.get('request_id', '') or ''), 'conversation_id': conversation_id, 'session_key': session_key, 'worker_mode': worker_mode, 'worker_url': worker_url, 'fallback_to_cli': False})

    def _run(request_payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if worker_mode == 'server':
            _log('worker_server_attempted', {'request_id': str(request_payload.get('request_id', '') or ''), 'conversation_id': conversation_id, 'worker_url': worker_url, 'session_key': request_payload.get('session_key', '')})
            try:
                parsed = _run_server_worker(request_payload, worker_url)
                _log('worker_server_success', {'request_id': str(request_payload.get('request_id', '') or ''), 'conversation_id': conversation_id, 'worker_url': worker_url, 'session_key': request_payload.get('session_key', '')})
                return parsed, False
            except Exception as exc:
                health = _probe_worker_health(worker_url, timeout_seconds=5)
                _log('worker_server_failed', {
                    'request_id': str(request_payload.get('request_id', '') or ''),
                    'conversation_id': conversation_id,
                    'worker_url': worker_url,
                    'session_key': request_payload.get('session_key', ''),
                    'error_type': exc.__class__.__name__,
                    'error_category': _classify_persistent_error(exc),
                    'error_message': str(exc)[:300],
                    'worker_health': health,
                    'fallback_to_subprocess_worker_enabled': allow_server_fallback,
                })
                if not allow_server_fallback:
                    raise
                _log('fallback_to_subprocess_worker', {'conversation_id': conversation_id, 'worker_url': worker_url, 'session_key': request_payload.get('session_key', ''), 'fallback_to_cli': False})
                return _run_subprocess_worker(request_payload), True
        return _run_subprocess_worker(request_payload), False

    try:
        parsed, fell_back_to_subprocess = _run(req)
        _CONSECUTIVE_WORKER_FAILURES = 0
    except Exception as exc:
        transient, signal = _is_transient_connection_error(exc)
        if transient:
            _log('persistent_transient_connection_error', {
                'request_id': str(req.get('request_id', '') or ''),
                'error_type': exc.__class__.__name__,
                'signal': signal,
                'retry_count': transient_retry_count,
                'backend_used': 'persistent_worker_server',
                'fallback_to_cli': False,
            })
        retried_transient = False
        if transient and retry_on_transient and worker_mode == 'server' and transient_retry_count > 0:
            _log('persistent_retry_started', {
                'request_id': str(req.get('request_id', '') or ''),
                'error_type': exc.__class__.__name__,
                'retry_count': transient_retry_count,
                'backend_used': 'persistent_worker_server',
                'fallback_to_cli': False,
            })
            _log('transient_error_retry_started', {'request_id': str(req.get('request_id', '') or ''), 'backend_used': 'persistent_worker_server'})
            _reset_worker_gateway_client(worker_url, str(req.get('request_id', '') or ''), exc.__class__.__name__)
            if retry_delay_ms > 0:
                time.sleep(retry_delay_ms / 1000.0)
            try:
                parsed, fell_back_to_subprocess = _run(req)
                retried_transient = True
                _CONSECUTIVE_WORKER_FAILURES = 0
                _log('persistent_retry_success', {'request_id': str(req.get('request_id', '') or ''), 'retry_count': transient_retry_count, 'backend_used': 'persistent_worker_server', 'fallback_to_cli': False})
                _log('transient_error_retry_success', {'request_id': str(req.get('request_id', '') or ''), 'backend_used': 'persistent_worker_server'})
            except Exception as retry_exc:
                _log('persistent_retry_failed', {
                    'request_id': str(req.get('request_id', '') or ''),
                    'conversation_id': conversation_id,
                    'session_key': session_key,
                    'error_type': retry_exc.__class__.__name__,
                    'error_category': _classify_persistent_error(retry_exc),
                    'error_message': str(retry_exc)[:300],
                    'retry_count': transient_retry_count,
                    'backend_used': 'persistent_worker_server',
                    'fallback_to_cli': False,
                })
                _log('transient_error_retry_failed', {'request_id': str(req.get('request_id', '') or ''), 'backend_used': 'persistent_worker_server'})
                exc = retry_exc

        if not retried_transient:
            _CONSECUTIVE_WORKER_FAILURES += 1
            error_text = str(exc).strip()
            no_retry_error = error_text in {'echo_reply_detected'}
            retried_with_presence = False
            if (not no_retry_error) and (not req.get('system_presence_enabled')) and bool(system_presence_cfg.get('check_on_failure', True)):
                fallback_presence_req = dict(req)
                fallback_presence_req['system_presence_enabled'] = True
                fallback_presence_req['system_presence_reason'] = 'retry_after_failure'
                try:
                    parsed, fell_back_to_subprocess = _run(fallback_presence_req)
                    _CONSECUTIVE_WORKER_FAILURES = 0
                    req = fallback_presence_req
                    retried_with_presence = True
                except Exception:
                    pass
            if 'parsed' not in locals() or not isinstance(parsed, dict):
                if (not no_retry_error) and used_custom and bool(cfg.get('fallback_to_default_session', False)):
                    _log('openclaw_custom_session_unsupported', {'request_id': str(req.get('request_id', '') or ''), 'conversation_id': conversation_id, 'session_key': session_key, 'error_type': exc.__class__.__name__, 'error_category': _classify_persistent_error(exc)})
                    fallback_req = dict(req)
                    fallback_req['session_key'] = str(cfg.get('default_session_key') or 'agent:qqmanageragent:main')
                    parsed, fell_back_to_subprocess = _run(fallback_req)
                    _CONSECUTIVE_WORKER_FAILURES = 0
                    session_key = fallback_req['session_key']
                    used_custom = False
                else:
                    raise
            elif retried_with_presence:
                _log('system_presence_retry_succeeded', {'conversation_id': conversation_id, 'session_key': session_key})
    run_id_for_turn = str(parsed.get('run_id') or '')
    if run_id_for_turn:
        record_turn(
            run_id=run_id_for_turn,
            session_id=session_key,
            scene='group' if str((payload.get('group') or {}).get('group_id') or '').strip() else 'private',
            group_id=(payload.get('group') or {}).get('group_id'),
            user_id=(payload.get('user') or {}).get('user_id'),
            inbound_message_id=str(payload.get('message_id') or payload.get('inbound_message_id') or ''),
            task_type=str(payload.get('task_type') or ''),
            billing_note=str(payload.get('billing_note') or ''),
            access_context=payload.get('qqma_access_context') if isinstance(payload.get('qqma_access_context'), dict) else {},
        )
    if bool(parsed.get('reply_suppressed', False)):
        route_polling_disabled = bool(payload.get('disable_route_polling', False))
        if route_polling_disabled:
            _log('route_polling_disabled_for_tool_request', {
                'conversation_id': conversation_id,
                'session_key': session_key,
                'run_id': run_id_for_turn,
                'task_type': str(payload.get('task_type') or ''),
            })
        else:
            activate_route_polling(
                scene='group' if str((payload.get('group') or {}).get('group_id') or '').strip() else 'private',
                group_id=(payload.get('group') or {}).get('group_id'),
                user_id=(payload.get('user') or {}).get('user_id'),
                session_id=session_key,
                run_id=run_id_for_turn,
            )
        profile = parsed.get('profile', {}) if isinstance(parsed.get('profile'), dict) else {}
        result = {
            'reply': '',
            'reply_suppressed': True,
            'safety': str(parsed.get('safety', 'ok') or 'ok'),
            'reason': 'submitted_to_qqma_session',
            'backend_used': str(parsed.get('backend_used', 'persistent_node_worker') or 'persistent_node_worker'),
            'fallback_used': False,
            'latest_assistant_timestamp': parsed.get('latest_assistant_timestamp', 0),
            'run_id': run_id_for_turn,
            'fallback_to_subprocess_worker': bool(locals().get('fell_back_to_subprocess', False)),
            'custom_session_used': used_custom,
            'conversation_id': conversation_id,
            'session_key': session_key,
            'profile': profile,
        }
        _log('conversation_context_used', {'conversation_id': conversation_id, 'session_key': session_key, 'custom_session_used': used_custom})
        _log('persistent_submit_only_done', {'conversation_id': conversation_id, 'session_key': session_key, 'run_id': run_id_for_turn})
        return result
    normalized_reply_obj = normalize_model_reply_with_metadata(parsed.get('reply_raw', parsed.get('reply', '')))
    reply = normalize_model_reply(normalized_reply_obj.get('reply', ''))
    metadata = (normalized_reply_obj.get('metadata') or {}) if isinstance(normalized_reply_obj.get('metadata'), dict) else {}
    affinity_meta = metadata.get('affinity') if isinstance(metadata.get('affinity'), dict) else None
    reply_user_id = str(metadata.get('user_id') or '').strip()
    _, nested_depth, blocked = _extract_clean_reply(parsed.get('reply', ''))
    if nested_depth > 0:
        _log('reply_json_shell_unwrapped', {'request_id': str(req.get('request_id', '') or ''), 'input_type': type(parsed.get('reply')).__name__, 'nested_depth': nested_depth, 'final_chars': len(reply), 'blocked': blocked, 'preview': str(reply or '')[:80]})
    if blocked:
        _log('reply_json_shell_blocked', {'request_id': str(req.get('request_id', '') or ''), 'input_type': type(parsed.get('reply')).__name__, 'nested_depth': nested_depth, 'final_chars': len(reply), 'blocked': True, 'preview': str(parsed.get('reply', ''))[:80]})
    content = str(payload.get('content', '') or '').strip()
    raw_content = str(payload.get('raw_content', '') or '').strip()
    if _looks_like_echo(reply, content, raw_content):
        _log('echo_reply_detected', {
            'backend_used': 'persistent_node_worker',
            'conversation_id': conversation_id,
            'session_key': session_key,
            'reply_preview': reply[:300],
            'content_preview': content[:300],
            'raw_content_preview': raw_content[:300],
        })
        raise RuntimeError('echo_reply_detected')
    profile = parsed.get('profile', {}) if isinstance(parsed.get('profile'), dict) else {}
    manager_tools = _sanitize_manager_tool_observation(profile.get('manager_tools') if isinstance(profile.get('manager_tools'), dict) else {})
    result = {
        'reply': reply,
        'metadata': {k: v for k, v in {'affinity': affinity_meta if isinstance(affinity_meta, dict) else None, 'user_id': reply_user_id or None}.items() if v is not None},
        'safety': str(parsed.get('safety', 'ok') or 'ok'),
        'reason': str(parsed.get('reason', '') or ''),
        'backend_used': str(parsed.get('backend_used', 'persistent_node_worker') or 'persistent_node_worker'),
        'fallback_used': False,
        'latest_assistant_timestamp': parsed.get('latest_assistant_timestamp', 0),
        'run_id': str(parsed.get('run_id', '') or ''),
        'fallback_to_subprocess_worker': bool(locals().get('fell_back_to_subprocess', False)),
        'custom_session_used': used_custom,
        'conversation_id': conversation_id,
        'session_key': session_key,
        'profile': {
            'tool_search_called': profile.get('tool_search_called', None),
            'tool_fetch_called': profile.get('tool_fetch_called', None),
            'fetch_count': profile.get('fetch_count', 0),
            'urls_found_count': profile.get('urls_found_count', 0),
            'web_evidence_present': bool(profile.get('web_evidence_present', False)),
            'persistent_elapsed_ms': profile.get('persistent_elapsed_ms', None),
            'agent_elapsed_ms': profile.get('agent_elapsed_ms', None),
            'manager_tools': manager_tools,
            'sources': manager_tools.get('knowledge_sources', []),
        },
    }
    _log('conversation_context_used', {'conversation_id': conversation_id, 'session_key': session_key, 'custom_session_used': used_custom})
    _log('persistent_profile_received', {
        'conversation_id': conversation_id,
        'tool_search_called': result['profile'].get('tool_search_called'),
        'tool_fetch_called': result['profile'].get('tool_fetch_called'),
        'fetch_count': result['profile'].get('fetch_count'),
        'urls_found_count': result['profile'].get('urls_found_count'),
        'web_evidence_present': result['profile'].get('web_evidence_present'),
        'execution_trace_present': manager_tools.get('execution_trace_present', False),
    })
    _log_manager_tool_observation(manager_tools, conversation_id, session_key)
    _log('persistent_success', {'request_id': str(req.get('request_id', '') or ''), 'conversation_id': conversation_id, 'backend_used': result.get('backend_used', 'persistent_node_worker'), 'fallback_used': False, 'fallback_to_subprocess_worker': result.get('fallback_to_subprocess_worker', False), 'cli_invoked': False, 'session_key': session_key})
    if ingress_started_at > 0:
        _log('perf_marker', {'stage': 'openclaw_first_reply', 'elapsed_ms': int((time.time() - ingress_started_at) * 1000), 'session_key': session_key})
    _log('persistent_backend_elapsed_ms', {
        'request_id': str(req.get('request_id', '') or ''),
        'conversation_id': conversation_id,
        'backend_used': result.get('backend_used', 'persistent_node_worker'),
        'persistent_elapsed_ms': int((time.time() - started) * 1000),
        'fallback_used': False,
        'fallback_to_subprocess_worker': result.get('fallback_to_subprocess_worker', False),
        'cli_invoked': False,
        'session_key': session_key,
        'session_visible': bool(parsed.get('session_visible', False)),
        'rpc_timings': ((parsed.get('profile') or {}) if isinstance(parsed.get('profile'), dict) else {}).get('rpc_timings', {}),
    })
    return result
