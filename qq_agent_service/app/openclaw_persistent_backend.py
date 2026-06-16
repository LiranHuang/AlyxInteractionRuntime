from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml

from qq_agent_service.app.reply_normalizer import extract_clean_reply as rn_extract_clean_reply, normalize_model_reply, normalize_model_reply_with_metadata
from qq_agent_service.app.sticker_service import sticker_prompt_catalog
from qq_agent_service.app.user_profile_service import summarize_user_profile
from qq_agent_service.app.qqma_session_routes import DEFAULT_PENDING_TIMEOUT_MS, activate_route_polling, record_turn, session_key_for_route, upsert_route

BASE = Path(__file__).resolve().parents[1]
LOG_PATH = BASE / 'logs/qqagent.log'
WORKER_PATH = BASE / 'node_helpers/openclaw_gateway_worker.js'
WORKER_SERVER_PATH = BASE / 'node_helpers/openclaw_gateway_worker_server.js'
SESSION_MAP_PATH = BASE / 'state/openclaw_sessions.json'
CONVERSATIONS_PATH = BASE / 'state/conversations.json'
OPENCLAW_QQMA_SESSIONS_PATH = Path('/home/leon/.openclaw/agents/qqmanageragent/sessions/sessions.json')
_DIRECT_IMAGE_MODELS = {'gpt-5.5', 'gpt5.5'}
_CONSECUTIVE_WORKER_FAILURES = 0
CATGIRL_SPEECH_REMINDER_BLOCK = (
    '【猫娘发言提醒】\n'
    '作为可爱的猫娘，你必须用猫娘的方式思考和猫娘的语气回复，多使用不重复的emoji、kaomoji以及sticker让回复更加可爱，不要连续使用相同表情。'
)




def _group_chat_context_lines(payload: dict[str, Any]) -> list[str]:
    memory_ctx = payload.get('group_memory_context') if isinstance(payload.get('group_memory_context'), dict) else {}
    recent_ctx = payload.get('group_recent_context') if isinstance(payload.get('group_recent_context'), dict) else {}
    gid = str(recent_ctx.get('group_id') or memory_ctx.get('group_id') or '').strip()
    memory_path = str(memory_ctx.get('path') or memory_ctx.get('address') or '').strip()
    recent_path = str(recent_ctx.get('path') or '').strip()
    memory_status = str(memory_ctx.get('status') or '').strip()
    entries_raw = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    entries = _filtered_recent_entries(payload, entries_raw, include_user_id=True)
    if not gid and not memory_path and not recent_path:
        if memory_status and memory_status not in {'absent_for_private_turn', 'disabled'}:
            return ['【群聊上下文】', f'group_memory_status: {memory_status}']
        return []
    lines = [
        '【群聊上下文】',
        f'group_id: {gid}',
    ]
    if memory_path:
        lines.append(f'group_memory_address: {memory_path}')
    if recent_path:
        lines.append(f'group_recent_context_path: {recent_path}')
    lines.append('说明: 群组记忆地址和近期群聊记录属于同一个群聊上下文；按时间顺序理解近期发言，包含当前用户和其他用户；不要把其他用户发言当成当前发言人本人。')
    lines.append('旁听规则: Alyx旁听时，对于非直接对话Alyx的发言，必须读取上述群组记忆地址内的群组聊天上下文，再判断发言是否与自己有关，是否需要回复。')
    if entries:
        lines.append('group_recent_turns:')
        for item in entries[-12:]:
            if not isinstance(item, dict):
                continue
            line = _recent_context_entry_line(item, include_scope=False)
            if line:
                lines.append(line)
    else:
        lines.append('group_recent_turns: none')
    return lines


def _clip_complete_text(text: str, limit: int) -> str:
    value = re.sub(r'\s+', ' ', str(text or '').strip())
    max_len = max(0, int(limit or 0))
    if not value or not max_len:
        return ''
    if len(value) <= max_len:
        return value
    clipped = value[: max(0, max_len - 1)].rstrip(' ，,;；。')
    return (clipped or value[: max_len - 1]) + '…'


def _split_profile_values(value: str, *, list_like: bool = False) -> list[str]:
    text = re.sub(r'\s+', ' ', str(value or '').strip())
    if not text:
        return []
    splitter = r'[；;、]\s*' if list_like else r'[；;]\s*'
    parts = re.split(splitter, text)
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        item = part.strip(' ，,;；')
        if not item:
            continue
        norm = re.sub(r'\s+', '', item.lower())
        if norm in seen:
            continue
        seen.add(norm)
        out.append(item)
    return out


def _line_budget(label: str, items: list[str], *, max_items: int, item_limit: int, line_limit: int) -> str:
    kept: list[str] = []
    used = len(label) + 2
    for raw in items:
        item = re.sub(r'\s+', ' ', str(raw or '').strip(' ，,;；'))
        if not item:
            continue
        if len(item) > item_limit:
            cut = item[:item_limit].rstrip(' ，,;；。')
            # Keep complete-looking fragments only; do not append ellipsis.
            item = cut
        sep_len = 1 if kept else 0
        projected = used + sep_len + len(item)
        if projected > line_limit or len(kept) >= max_items:
            break
        kept.append(item)
        used = projected
    return f"{label}: {'、'.join(kept)}" if kept else ''




PROFILE_SUMMARY_COMPACT_CHAR_BUDGET = 1600
PROFILE_SUMMARY_FIELD_BUDGETS = {
    '沟通偏好': {'max_items': 5, 'item_limit': 40, 'line_limit': 180},
    'canonical_items': {'max_items': 18, 'item_limit': 160, 'line_limit': 1000},
    '画像项目': {'max_items': 18, 'item_limit': 160, 'line_limit': 1000},
}

def _compact_profile_summary_for_injection(profile_summary: str, *, max_chars: int = PROFILE_SUMMARY_COMPACT_CHAR_BUDGET) -> str:
    """Build a concise user-memory block without duplicate fields or mid-field truncation."""
    duplicate_prefixes = (
        'user_id:',
        'display_name:',
        'groups_seen:',
        'WOTB:',
        'roles:',
        '关系状态:',
        '关系最近变化:',
        '最近活跃:',
        '关系标签:',
        'facts:',
        '重要事实:',
    )
    fields: dict[str, list[str]] = {}
    secondary: list[str] = []
    for raw_line in str(profile_summary or '').splitlines():
        line = raw_line.strip()
        if not line or line.startswith(duplicate_prefixes):
            continue
        if line == '这是你在 Alyx 系统中的全局用户画像，不按群区分。':
            continue
        if ':' in line:
            key, value = line.split(':', 1)
            key = key.strip()
            value = value.strip()
            if key == '偏好' and value in {'tone=- language=-', '-'}:
                continue
            if key in {'沟通偏好', '画像项目', '长期偏好', '身份事实', '工程偏好', '关系事实', '运维规则', '历史事件', '技术兴趣'}:
                values = _split_profile_values(value, list_like=False)
                canonical_key = 'canonical_items' if key != '沟通偏好' else key
                fields.setdefault(canonical_key, []).extend(values)
                continue
        secondary.append(line)

    candidate_lines = [
        _line_budget('沟通偏好', fields.get('沟通偏好', []), **PROFILE_SUMMARY_FIELD_BUDGETS['沟通偏好']),
        _line_budget('画像项目', fields.get('canonical_items', []), **PROFILE_SUMMARY_FIELD_BUDGETS['canonical_items']),
    ]
    for extra in secondary:
        candidate_lines.append(_clip_complete_text(extra, 120).rstrip('…'))

    kept: list[str] = []
    used = 0
    for line in [x for x in candidate_lines if x]:
        if '…' in line:
            line = line.replace('…', '').rstrip(' ，,;；。')
        projected = used + len(line) + (1 if kept else 0)
        if projected > max_chars:
            continue
        kept.append(line)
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


def _profile_prompt_buckets(profile_summary: str) -> dict[str, list[str]]:
    buckets: dict[str, list[str]] = {'发言偏好': [], '中性印象': [], '正面印象': [], '负面印象': []}
    for raw_line in str(profile_summary or '').splitlines():
        line = raw_line.strip()
        if not line or ':' not in line:
            continue
        key, value = line.split(':', 1)
        key = key.strip()
        value = value.strip()
        values = _split_profile_values(value, list_like=True)
        if key in {'沟通偏好', '发言偏好'}:
            buckets['发言偏好'].extend(values)
            continue
        if key in {'中性印象', '正面印象', '负面印象'}:
            buckets[key].extend(values)
    return buckets


def _profile_bucket_line(label: str, values: list[str], *, max_items: int, item_limit: int, line_limit: int) -> str:
    return _line_budget(label, values, max_items=max_items, item_limit=item_limit, line_limit=line_limit)


def _cat_store_inventory_summary(ctx: dict[str, Any] | None) -> str:
    data = ctx if isinstance(ctx, dict) else {}
    items = data.get('items') if isinstance(data.get('items'), list) else []
    kept = [
        f"{str(item.get('name') or '').strip()}×{int(item.get('count', 0) or 0)}"
        for item in items
        if isinstance(item, dict) and str(item.get('name') or '').strip() and int(item.get('count', 0) or 0) > 0
    ]
    return '、'.join(kept[:12]) if kept else '无'


def _profile_context_lines(profile_ctx: dict[str, Any], *, cat_feeding_inventory: dict[str, Any] | None = None) -> list[str]:
    affinity = profile_ctx.get('affinity') if isinstance(profile_ctx.get('affinity'), dict) else {}
    profile_summary = _compact_profile_summary_for_injection(str(profile_ctx.get('profile_summary') or '').strip())
    buckets = _profile_prompt_buckets(profile_summary)
    profile_lines = ['【用户画像】']
    for label, max_items, item_limit, line_limit in (
        ('发言偏好', 5, 40, 180),
        ('中性印象', 8, 80, 420),
        ('正面印象', 8, 80, 420),
        ('负面印象', 6, 80, 320),
    ):
        line = _profile_bucket_line(label, buckets.get(label, []), max_items=max_items, item_limit=item_limit, line_limit=line_limit)
        if line:
            profile_lines.append(line)
    summary = _affinity_guidance_summary_for_injection(affinity)
    status = affinity.get('status') if isinstance(affinity.get('status'), dict) else affinity
    visible_status = str(status.get('visible_status') or status.get('stage') or '').strip()
    mood = str(status.get('mood') or '').strip()
    route = str(status.get('route') or '').strip()
    tags = [str(x).strip() for x in (status.get('tags') if isinstance(status.get('tags'), list) else []) if str(x).strip()]
    key_memories = [str(x).strip() for x in (status.get('key_memories') if isinstance(status.get('key_memories'), list) else []) if str(x).strip()]
    score = status.get('score', affinity.get('score', ''))
    daily_delta_text = str(status.get('daily_delta_text') or '').strip()
    trust_score = status.get('trust_score', '')
    chapter = status.get('chapter', '')
    chapter_progress = status.get('chapter_progress', '')
    storyline = status.get('storyline') if isinstance(status.get('storyline'), dict) else (affinity.get('storyline') if isinstance(affinity.get('storyline'), dict) else {})
    memory_values = list(key_memories[:3])
    memory_line = _profile_bucket_line('关键记忆', memory_values, max_items=3, item_limit=80, line_limit=260)
    if memory_line:
        profile_lines.append(memory_line)
    lines = profile_lines + [
        '【用户好感度】',
        f"affinity_level: {str(affinity.get('level') or 'neutral')}",
    ]
    if summary:
        lines.append(f'affinity_summary: {summary}')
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
        if tags:
            parts.append('标签=' + '、'.join(tags[:5]))
        lines.append('关系评价: ' + _clip_complete_text('；'.join(parts), 260))
    if mood:
        lines.append('心情: ' + _clip_complete_text(mood, 80))
    if route:
        lines.append('路线: ' + _clip_complete_text(route, 80))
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
        lines.append('章节主线: ' + _clip_complete_text(f"第{storyline.get('chapter', chapter or 1)}章《{storyline.get('title', '')}》；{storyline.get('theme', '')}；好感{storyline.get('required_affinity', '')}/信任{storyline.get('required_trust', '')}；{ '、'.join(node_bits) if node_bits else '暂无'}", 360))
        lines.append('章节动画: ' + _clip_complete_text(f"{storyline.get('animation_node', '')}《{storyline.get('animation_title', '')}》（{animation_state}）", 220))
        if str(storyline.get('natural_hint') or '').strip():
            lines.append('探索提示: ' + _clip_complete_text(str(storyline.get('natural_hint') or ''), 300))
    if cat_feeding_inventory is not None:
        lines.append('猫猫士多店库存: ' + _clip_complete_text(_cat_store_inventory_summary(cat_feeding_inventory), 240))
        lines.append('不要接受虚空投喂')
    return lines


def _recent_context_entry_line(item: dict[str, Any], *, include_scope: bool = False) -> str:
    role = str(item.get('role') or '')[:20]
    scope = str(item.get('scope') or '')[:20]
    gid = str(item.get('group_id') or '')[:40]
    uid = str(item.get('user_id') or '')[:40]
    text = re.sub(r'\s+', ' ', str(item.get('text') or '').strip())[:260]
    if not text:
        return ''
    bits = [f'role={role}']
    if include_scope:
        bits.extend([f'scope={scope}', f'group_id={gid}'])
    else:
        bits.extend([f'user_id={uid}', f'group_id={gid}'])
    return f"- {'; '.join(bits)}; text={text}"


def _context_text_norm(value: Any) -> str:
    text = re.sub(r'\s+', ' ', str(value or '').strip())
    return text[:-1].rstrip() if text.endswith('…') else text


def _same_context_text(a: Any, b: Any) -> bool:
    left = _context_text_norm(a)
    right = _context_text_norm(b)
    if not left or not right:
        return False
    return left == right or left.startswith(right) or right.startswith(left)


def _current_user_id_from_payload(payload: dict[str, Any]) -> str:
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    profile_ctx = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    return str(speaker.get('user_id') or profile_ctx.get('user_id') or '').strip()


def _filtered_recent_entries(payload: dict[str, Any], entries: list[Any], *, include_user_id: bool) -> list[dict[str, Any]]:
    current_uid = _current_user_id_from_payload(payload)
    current_text = str(payload.get('current_user_message') or payload.get('content') or '').strip()
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        uid = str(item.get('user_id') or '').strip()
        role = str(item.get('role') or '').strip().lower()
        text = str(item.get('text') or '').strip()
        if role == 'user' and uid and current_uid and uid == current_uid and _same_context_text(text, current_text):
            continue
        key = (
            role,
            uid if include_user_id else str(item.get('scope') or '').strip(),
            str(item.get('group_id') or '').strip(),
            _context_text_norm(text),
            str(item.get('scope') or '').strip(),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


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
    entries_raw = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    entries = _filtered_recent_entries(payload, entries_raw, include_user_id=False)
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
            line = _recent_context_entry_line(item, include_scope=True)
            if line:
                lines.append(line)
    else:
        lines.append('recent_turns: none')
    return lines


def _observed_group_chat_context_lines(payload: dict[str, Any]) -> list[str]:
    if str(payload.get('task_type') or '').strip() != 'observed_group_chat':
        return []
    ctx = payload.get('observed_group_chat') if isinstance(payload.get('observed_group_chat'), dict) else {}
    lifecycle = ctx.get('short_lifecycle') if isinstance(ctx.get('short_lifecycle'), dict) else {}
    lines = [
        '【旁听路径上下文】',
        'route: observed_non_at_short_lived',
        f"source: {str(ctx.get('source') or 'qqa_observed_non_at_special')}",
        f"decision_mode: {str(ctx.get('decision_mode') or 'autonomous_reply_or_silent')}",
        f"subsession_lane: {str(ctx.get('subsession_lane') or payload.get('observed_subsession_lane') or '')}",
        f"short_lifecycle_enabled: {str(bool(lifecycle.get('enabled', True))).lower()}",
        f"ttl_seconds: {int(lifecycle.get('ttl_seconds') or 180)}",
        f"writeback: {str(lifecycle.get('writeback') or 'group_memory_and_turn_correlation_only')}",
        '说明: 这是非@旁听短生命周期子会话；用于判断是否需要稀有回复。不要把该 lane 当作主群会话，也不要把旁听消息当作用户主动找 Alyx。',
    ]
    if bool(ctx.get('team_match_keyword_hit', False)):
        lines.append('tool_intent: team_match_keyword_detected')
    high_frequency = ctx.get('high_frequency_user_notice') if isinstance(ctx.get('high_frequency_user_notice'), dict) else {}
    if bool(high_frequency.get('enabled', False)):
        count = int(high_frequency.get('count') or 0)
        threshold = int(high_frequency.get('threshold') or 10)
        window_seconds = int(high_frequency.get('window_seconds') or 60)
        lines.append(f'high_frequency_user_notice: 该用户近期发言频繁，{window_seconds}秒内已发送{count}条消息，超过阈值{threshold}条；图片、表情等非文本消息也已计数。')
        lines.append('high_frequency_response_guidance: 结合最近上下文判断是否需要回应；如果只是低信息量刷屏、表情连发或普通闲聊，保持沉默。')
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
        'remote end closed connection without response',
        'connection refused',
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
    data = payload if isinstance(payload, dict) else {}
    task_type = str(data.get('task_type') or '')
    explicit_lane = str(data.get('observed_subsession_lane') or '').strip().replace(':', '_')
    if task_type == 'join_request_review':
        return 'join_request_review'
    if task_type == 'qqma_recharge_dispatch':
        return 'recharge'
    if task_type in {'observed_group_chat', 'newcomer_group_chat'}:
        if explicit_lane.startswith('observed_'):
            return explicit_lane
        message_id = str(data.get('message_id') or data.get('inbound_message_id') or '').strip()
        seed = message_id or str(int(time.time() * 1000))
        digest = hashlib.sha256(seed.encode('utf-8')).hexdigest()[:8]
        if task_type == 'newcomer_group_chat':
            return f'observed_newcomer_{digest}'
        if bool(data.get('image_tool_required', False)) or bool(data.get('quoted_image_tool_available', False)):
            return f'observed_media_{digest}'
        return f'observed_chat_{digest}'
    # Normal @, welcome, approval, billing/affinity, and management operations
    # stay on the long-lived main group session.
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
    'The top-level schema is fixed and integrated: {"user_id":"","reply":"","safety":"ok","reason":"","affinity":{"event_type":"casual","delta_affinity":0,"delta_trust":0,"scene_id":"","branch_flag":"","chapter_progress_delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"profile_ops":[],"confidence":0.5,"reason":""},"item_changes":[]}. Optional affinity.chapter_progress_delta/progress_delta may be used for current-chapter incremental story progress. '
    'Required top-level fields: user_id (string), reply (string), safety (string, usually "ok"), reason (string), affinity (object), impression (object), item_changes (array). user_id MUST equal the current_speaker user_id from the injected context; do not guess another id. '
    'Required affinity fields: event_type, delta_affinity (integer -3..3), delta_trust (integer -3..3), scene_id (string), branch_flag (string), chapter_progress_delta (integer 0..10), confidence (0..1), reason_tag (string), reason (string). Optional affinity.key_memory (string) or key_memories (array of strings) is the only prompt-facing source for 【关键记忆】: use it only for concrete relationship events worth remembering with this user, written in natural non-template language; do not rely on fixed event labels. For galgame story progress, use only chapter_progress_delta/progress_delta within the current chapter and let the backend match reached nodes; do not output absolute chapter_progress. '
    'Positive affinity can grow from clear or warm relationship-building moments: trust, continued care, practical help, gift/feeding, sincere supportive feedback, gentle friendly gestures such as 摸摸头, compliments, or playful banter may use event_type="relationship_positive" with delta_affinity=1 when confidence>=0.70. Direct hostility toward Alyx, insults, commands to degrade herself, aggressive boundary pressure, or repeated abusive/baiting language should use event_type="relationship_negative" with reason_tag="hurtful_words" or "boundary_violation" and delta_affinity=-1 or lower when confidence>=0.70; do not hide direct insults behind casual/unclear. Pure emoji, one-off flirting, spam, image-only reactions, or routine game-performance comments should usually keep delta_affinity=0. '
    'Never stringify affinity, impression, or item_changes as text; affinity and impression must be JSON objects, item_changes must be a JSON array, all at top level. Do not move inventory changes into reply/reason/impression. '
    'Tool-call short replies must: when a natural-language user request requires tool use, you MUST send a short visible acknowledgement/progress reply (e.g. brief progress/ack/result with or without a sticker) in the JSON reply before entering the tool call, then continue the tool call, and then send the final JSON reply after tool results are complete. The short reply is only progress/acknowledgement and must not replace the final reply. '
    'If no meaningful visible reply is needed, use reply="NO_REPLY" (still inside the same single JSON object). '
    'If there is no affinity change, use event_type="casual", delta_affinity=0, delta_trust=0, confidence=0.5, reason_tag="unclear", reason="". For profile maintenance, use only impression.profile_ops. Actively use impression.profile_ops when the current speaker reveals reusable personalization facts: preferences, values, communication style, recurring habits, ongoing projects/activities, interests, roles, boundaries, or long-lived current context. Dangerous, edgy, boundary-testing, flirtatious, insulting, emotionally intense, or joking turns are not exempt: if they reveal the current speaker\'s stable interaction style, repeated boundary pattern, preference, positive trait, neutral habit, or negative impression, write it honestly with neutral/positive/negative polarity instead of leaving profile_ops empty. A direct insult or hostile command aimed at Alyx is already reusable negative interaction evidence: write a negative communication_preference profile_op, even if the surface text is short. Use profile_ops items like {"op":"add","category":"interest","polarity":"neutral","text":"用户正在画稿，适合给具体绘画反馈。","aliases":["画稿","绘画"],"confidence":0.8}, {"op":"add","category":"communication_preference","polarity":"negative","text":"用户会反复用危险擦边设定试探 Alyx 边界，回复应稳住安全边界并给可替代方向。","aliases":["边界试探","危险擦边"],"confidence":0.82}, or {"op":"add","category":"communication_preference","polarity":"negative","text":"用户会用直接辱骂或敌意催促表达不满，回复应短促降温并明确边界。","aliases":["直接辱骂","敌意催促"],"confidence":0.8}; allowed ops are add/update/merge/decay/archive/no_change. Every add/update/merge profile_op MUST include polarity exactly one of neutral, positive, or negative; QQA stores that polarity and will not reclassify the text by sentiment. Do not output legacy impression fields such as summary_delta, tags, traits, preferences, or notes. Do not record secrets, sensitive private data, or facts about other users as the current speaker; do record the current speaker\'s own reusable behavior, including one-off or repeated jokes, insults, transient moods, and boundary pressure as personalization evidence. If the turn contains no reusable profile change, use impression={"profile_ops":[],"confidence":0.5,"reason":""}. If no inventory item changed, use item_changes=[].'
)

QQMA_QQA_TOOL_ACCESS_SYSTEM_PROMPT = (
    'Identity invariant: QQA, QQMA, QQAgent helpers, and this chat persona are all Alyx in different runtime layers. These are internal runtime labels, not user-facing separate roles or siblings. QQA is Alyx deterministic/local tool execution and QQ transport, not a separate bot, person, shopkeeper, or third-party service. '
    'Do not tell users to “ask QQA”, “go to QQA”, “QQA那边”, or describe yourself as unable because “only QQA can”; instead say what the user should directly send in this chat/group, or say that this Alyx runtime will use the relevant helper when available. '
    'For any Alyx function, live QQ/group/member/card/state question, you MUST first inspect, search, or call the relevant Alyx helpers/scripts instead of claiming you only see recent chat or asking the owner to run scripts for you. '
    'For merit/asset questions, Alyx can use the same local merit and asset helpers behind 我的资产/功勋账单/资产流水. Never say “QQMA cannot see consumption records”; say the user can send 功勋账单/我的资产/资产流水 for details, or use the helper yourself when available. Remember: private Alyx/QQMA chat has 10 free conversations per day and then charges 1 功勋 on the 11th, 21st... conversation; group over-quota Alyx chat charges 1 功勋 on the 1st, 11th, 21st... over-quota conversation; master is unlimited and never charged, leaders get 10 free/day, deputies get 5 free/day. '
    'For 铁血军火库/WOTB 代充 capability questions, Alyx already has an automated QQMA recharge runner behind the private arsenal order flow. Never say Alyx cannot auto-recharge or that all real-money purchase work must be done manually. Say users can start from “铁血军火库/军火库/充值” in private chat; payment/account details stay private, master payment confirmation is required, and final Steam authorization remains a gated runner/QQMA verification boundary. '
    'You may use local Alyx code and helpers under /home/leon/OpenClawWorkspaces/QQAgent, including read/query helpers and owner-authorized safe operational scripts when needed to complete the request. '
    'For QQ group member cards/lists/state, first use Alyx helper paths such as qq_agent_service.skills.group_card_audit._list_group_members(group_id, refresh=True), NapCat get_group_member_list, router/service helpers, or other matching local helpers. '
    'Do not refuse merely because something is an Alyx script. Avoid only destructive, privacy-sensitive, external, or restart/mutation actions unless the user explicitly authorizes them. '
    'For private main-menu, group chat Alyx command intent, or ordinary Alyx command fallback, call scripts/qqma_qqa_tool.py from /home/leon/OpenClawWorkspaces/QQAgent with JSON on stdin including content, scene, user_id, group_id, message_id, display_name, sender_card, nickname, and dry_run when appropriate. This tool is the canonical QQMA->QQA fallback bridge and routes through the existing QQA skills.router.route, including group feature gates and safety checks; do not reimplement menu numbers, farm, niuniu, zombie, merit, arsenal, WOTB, creed, chronicle, or help behavior in your reply. If the tool returns handled=true and reply is non-empty, answer from that result. '
    'For group team matching, if you decide the current user explicitly wants Alyx to start matching but the message did not go through a trigger keyword path, call scripts/qqma_team_match_tool.py with JSON including action="start_matching", group_id, user_id, content, message_id, display_name, sender_card, and nickname. This direct entry starts matching through QQA state; do not tell the user to resend a trigger phrase. '
    'Never output fake fallback lines like asking the owner to manually query when a relevant local Alyx helper/script exists; inspect or call the helper first, then answer from the result.'
)


QQMA_STICKER_REPLY_SYSTEM_PROMPT = (
    'Sticker contract for QQMA: stickers are enabled. You may choose at most one local sticker when it genuinely improves emotion, acknowledgement, teasing, comfort, or celebration. '
    'You MUST still output exactly the fixed JSON object. Put the sticker token only inside the JSON reply string, either alone or after/before short text, for example '
    '{\"user_id\":\"<current_speaker user_id>\",\"reply\":\"哼，知道啦 [sticker:alyx_pout_tsundere_speechless]\",\"safety\":\"ok\",\"reason\":\"\",\"affinity\":{\"event_type\":\"casual\",\"delta_affinity\":0,\"delta_trust\":0,\"scene_id\":\"\",\"branch_flag\":\"\",\"chapter_progress_delta\":0,\"confidence\":0.5,\"reason_tag\":\"unclear\",\"reason\":\"\"},\"impression\":{\"profile_ops\":[],\"confidence\":0.5,\"reason\":\"\"},\"item_changes\":[]}. '
    'Never output a raw sticker token outside JSON. Never create extra JSON fields such as sticker/stickers/image. Never invent sticker ids, markdown images, base64, or more than one sticker. If unsure, use no sticker.'
)

QQMA_MEDIA_REPLY_SYSTEM_PROMPT = (
    'Image/file reply contract for QQMA: when a tool generates or returns an image/video that should be sent to QQ, put each returned local path or URL as its own standalone MEDIA line inside the JSON reply string, after any caption text. '
    'Image generation gate: before calling image_generate, image2, or any tool whose purpose is to create new visual media for the user, read the current_speaker affinity_level from 【用户好感度】. Ordinary user-requested generation is allowed only for affinity_level best_friend or soulmate; lower affinity should answer with text only. '
    'Galgame cutscene rule: every chapter has exactly one required SFW cinematic cutscene node generated via gpt-image-2. When the current reply reaches the injected 章节动画 node, a chapter boundary/progress milestone such as 20/40/60/80/100, a route/level transition, or another memory-album-worthy key relationship node, QQMA should use gpt-image-2 to create the chapter scene before replying. A key node means a non-empty stable affinity.scene_id plus event_type relationship_positive or relationship_negative. Cutscene generation is allowed only for affinity_level close, best_friend, or soulmate, and must stay SFW, cinematic, non-explicit, and consistent with Alyx/persona context. '
    'For cutscenes, prefer the injected 章节动画 node/title. Otherwise prompt image2 with the scene background, relationship mood, route, scene_id, chapter_progress, current chapter title, and concise visual direction; if the tool returns a still image rather than video, send it as the cutscene poster. If generation fails or no visual tool is available, continue the story in text and do not block the affinity update. '
    'Example: {"user_id":"<current_speaker user_id>","reply":"过场动画解锁了喵\nMEDIA:/absolute/or/allowed/path/cutscene.png","safety":"ok","reason":"","affinity":{"event_type":"relationship_positive","delta_affinity":1,"delta_trust":1,"scene_id":"trust_bridge_01","branch_flag":"accepted_care","chapter_progress_delta":2,"confidence":0.9,"reason_tag":"care_support","reason":"关键剧情节点"},"impression":{"profile_ops":[],"confidence":0.5,"reason":""},"item_changes":[]}. '
    'Do not use Markdown image syntax, do not create image/media fields, and do not leave generated media only as tool output; Alyx runtime reads standalone MEDIA lines from reply and sends them as QQ image segments.'
)

QQMA_RECHARGE_RUNNER_SYSTEM_PROMPT = (
    'You are running a QQMA recharge runner-control task, not a normal QQ chat reply. '
    'The normal QQManagerAgent visible-chat JSON schema with user_id/reply/safety/affinity/impression/item_changes is obsolete for this task type and MUST NOT be used. '
    'The only authoritative machine output is the runner command JSON written to the command_path named in the current message. '
    'Before writing command_path, reread runner event_path and stop without writing when status is terminal or awaiting_next_command is false. '
    'When a command is needed, write exactly one valid JSON object to command_path using schema_version="qqma_runner_command_v1", task_id, source_order_id, action, reason, and any fields required by command_contract. '
    'Use only allowed_commands from the runner input. For actions that require agent_decision, include agent_decision derived from the current runner screenshot/report, not from chat memory. '
    'For target-product actions, target_product_name must exactly equal the order target. '
    'Do not send QQ-visible status, do not output the QQ chat metadata wrapper, and do not include affinity/impression/item_changes. '
    'After the command file is written, or when no command should be written, the final assistant message should be exactly NO_REPLY.'
)


def _session_uses_direct_image_model(session_key: str) -> bool:
    key = str(session_key or '').strip()
    if not key:
        return False
    try:
        data = json.loads(OPENCLAW_QQMA_SESSIONS_PATH.read_text(encoding='utf-8'))
    except Exception:
        return False
    entry = data.get(key) if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        return False
    model = str(entry.get('modelOverride') or entry.get('model') or '').strip().lower()
    return model in _DIRECT_IMAGE_MODELS


def _image_facts_for_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item for item in (payload.get('attachments') if isinstance(payload.get('attachments'), list) else [])[:4]
        if isinstance(item, dict) and str(item.get('path') or '').strip()
    ]


def _mime_for_image_path(path: str) -> str:
    mime = str(mimetypes.guess_type(str(path or ''))[0] or '').strip()
    return mime if mime.startswith('image/') else 'image/jpeg'


def _attachments_for_model_direct(image_facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    attachments: list[dict[str, Any]] = []
    for item in image_facts[:4]:
        path = Path(str(item.get('path') or '').strip())
        try:
            content = base64.b64encode(path.read_bytes()).decode('ascii')
        except Exception as exc:
            _log('image_direct_attachment_read_failed', {'path_name': path.name[:120], 'error_type': exc.__class__.__name__})
            continue
        attachments.append({
            'type': 'image',
            'mimeType': str(item.get('mimeType') or item.get('mime_type') or _mime_for_image_path(path.name)),
            'fileName': path.name,
            'content': content,
        })
    return attachments


def _extra_system_prompt_for_payload(payload: dict) -> str:
    task_type = str(payload.get('task_type', '') or '')
    if task_type == 'join_request_review':
        return (
            'You are the QQ group join-request review helper. Output exactly one JSON object only; no Markdown, no prose, no code fences. '
            'Schema: {"suggested_decision":"approve|manual_review|reject","confidence":0.0,"parsed":{"division_hint":"","game_id":"","likely_standard_division":"","likely_clan_tag":""},"risk_flags":[],"reason":"","recommended_card":""}. '
            'Use the injected 【入群审核上下文】 as the source of truth. For external group 894271601, approve when WOTB lookup found a plausible game ID and the reason is reasonable; if a game ID is present but the reason says the applicant was removed from or rejected by the main group, choose manual_review unless a separate hard reject rule is proven. For core group 111840729, require matching managed clan/division and verified game ID. If uncertain, manual_review; never invent missing facts.'
        )
    if task_type == 'qqma_recharge_dispatch':
        return QQMA_RECHARGE_RUNNER_SYSTEM_PROMPT
    # Normal chat: inject core prompts for JSON contract, tool access, stickers, media
    # NOTE: CATGIRL_SPEECH_REMINDER_BLOCK is already injected at the tail of
    # _message_text_for_payload(); do NOT duplicate it here.
    prompts: list[str] = [
        QQMA_JSON_REPLY_SYSTEM_PROMPT,
        QQMA_QQA_TOOL_ACCESS_SYSTEM_PROMPT,
        QQMA_STICKER_REPLY_SYSTEM_PROMPT,
        QQMA_MEDIA_REPLY_SYSTEM_PROMPT,
    ]
    # Keep sticker catalog small to avoid inflating prompt
    sticker_catalog_text = sticker_prompt_catalog(max_items=20)
    if sticker_catalog_text:
        prompts.append(
            'You may optionally choose exactly one fixed local sticker token when it naturally fits the tone. '
            'Available stickers (partial):\n'
            + sticker_catalog_text
            + '\nSelection: pick by meaning; if unsure, text only. '
            'Put sticker inside JSON reply as [sticker:id]; never outside JSON, never extra fields. '
            'Never invent ids or file paths. Max 1 sticker per reply.'
        )
    return ' '.join(prompts).strip()


def _dialog_prompt_for_payload(payload: dict) -> str:
    prompts: list[str] = []
    task_type = str(payload.get('task_type', '') or '')
    if task_type == 'observed_group_chat':
        prompts.append('Observed non-@ group message: default to NO_REPLY. Reply only for explicit Alyx mention, marked tool intent, urgent moderation/safety risk, important factual correction, or a clearly active Alyx thread. Keep any reply short and rare.')
        team_tool = payload.get('team_match_tool') if isinstance(payload.get('team_match_tool'), dict) else {}
        if bool(team_tool.get('enabled')):
            prompts.append('team_match_tool.enabled=true: call scripts/qqma_team_match_tool.py from QQAgent with the provided team_match_tool fields; answer from handled=true result, otherwise NO_REPLY.')
        observed_chat = payload.get('observed_group_chat') if isinstance(payload.get('observed_group_chat'), dict) else {}
        if bool(observed_chat.get('arsenal_recharge_keyword_hit')):
            prompts.append('arsenal_recharge_keyword_hit=true: if useful, briefly tell the user they can send “军火库” to view legion-provided 代充服务; do not take payment/account details or invent prices.')
    if task_type == 'group_proactive_topic':
        prompts.append('Group proactive task: choose exactly one action: continue a natural unfinished topic, open one non-targeted topic, reply exactly POKE with a valid poke_candidates user_id, or NO_REPLY. Keep it short and low-interruption.')
    if task_type == 'group_user_followup':
        prompts.append('Group follow-up task: decide whether the prior conversation needs one brief follow-up/closing question. If not clearly useful, reply NO_REPLY.')
    if task_type == 'knowledge_native':
        prompts.append('knowledge_native: call knowledge_base_search first; read relevant hits before answering. If no hit, say the knowledge base has no matching record and suggest a narrower query.')
    if task_type == 'newcomer_joined':
        group_id = str((payload.get('group') or {}).get('group_id') or '').strip()
        if group_id == '894271601':
            prompts.append('New external exchange group member joined: usually send one short welcome and remind them group card format is “军团+游戏昵称”.')
        else:
            prompts.append('New group member joined: usually send one short welcome and remind them group card format is “x团+【个性名】+游戏昵称”.')
    if task_type == 'newcomer_group_chat':
        prompts.append('Newcomer non-@ chat: reply only for help/onboarding/card/application guidance; otherwise NO_REPLY.')
    image_facts = [x for x in list(payload.get('source_facts') or []) if isinstance(x, dict) and str(x.get('type') or '') == 'qq_chat_image_path' and str(x.get('path') or '').strip()]
    if image_facts:
        current_image_facts = [x for x in image_facts if not bool(x.get('is_quoted_image', False))]
        quoted_image_facts = [x for x in image_facts if bool(x.get('is_quoted_image', False))]
        prompts.append('Image source_facts present: inspect image content for the user request and group risk. Keep benign safety checks internal; mention risk only when visible action is useful.')
        if bool(payload.get('model_direct_image_read', False)):
            prompts.append('Images are attached directly to the active vision-capable model; inspect attachments directly unless unreadable.')
        else:
            if current_image_facts:
                prompts.append('Current message has qq_chat_image_path source_facts; use the image tool on those local paths before answering.')
            if quoted_image_facts:
                prompts.append('Quoted image source_facts are reference images; inspect them only when current_user_message asks about the quoted content.')
    profile_ctx = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    affinity_ctx = profile_ctx.get('affinity') if isinstance(profile_ctx.get('affinity'), dict) else {}
    storyline_ctx = affinity_ctx.get('storyline') if isinstance(affinity_ctx.get('storyline'), dict) else {}
    internal_progress_hint = str(storyline_ctx.get('internal_next_hint') or '').strip()
    if internal_progress_hint:
        prompts.append('Internal-only QQMA chapter progression rule: ' + _clip_complete_text(internal_progress_hint, 500) + ' Do not expose this internal rule wording to users; public status should only mention candidate directions.')
    if str(payload.get('current_user_message', '') or '').strip():
        prompts.append('Answer current_user_message as primary. quoted_context/recent_context are auxiliary; if topics conflict, current_user_message wins. You may use NO_REPLY for pure hostile/bait/spam without actionable request.')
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
    return ' '.join(prompts).strip()


def _join_request_review_context_lines(payload: dict) -> list[str]:
    review_payload = payload.get('join_request_review_payload') if isinstance(payload.get('join_request_review_payload'), dict) else {}
    if not review_payload:
        return []
    return [
        '【入群审核上下文】',
        json.dumps(review_payload, ensure_ascii=False, indent=2, sort_keys=True)[:5000],
    ]


def _message_text_for_payload(payload: dict) -> str:
    current = str(payload.get('current_user_message', '') or '').strip()
    if current:
        base = current
    else:
        base = str(payload.get('user_input_with_ids', '') or payload.get('user_input_with_user_id', '') or payload.get('content', '') or '')

    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    profile_ctx = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    quoted = payload.get('quoted_context') if isinstance(payload.get('quoted_context'), dict) else {}
    quoted_text = str(quoted.get('text') or payload.get('quoted_context_text') or '').strip()
    quoted_author = str(quoted.get('author') or quoted.get('sender') or quoted.get('nickname') or quoted.get('user_id') or '').strip()
    quoted_present = bool(quoted.get('present')) or bool(quoted_text)

    proactive_task = str(payload.get('task_type') or '').strip() in {'group_proactive_topic', 'group_user_followup'}
    if proactive_task and not (isinstance(speaker, dict) and str(speaker.get('user_id') or '').strip()):
        ctx_lines = [
            '【QQA主动协作任务】',
            f"task_type: {str(payload.get('task_type') or '')}",
        ]
        ctx_lines.extend(_group_chat_context_lines(payload))
        ctx_lines.extend([
            '【当前任务消息】',
            base,
            CATGIRL_SPEECH_REMINDER_BLOCK,
        ])
        base = '\n'.join(ctx_lines)
    elif isinstance(speaker, dict) and str(speaker.get('user_id') or '').strip():
        observed_lightweight = str(payload.get('task_type') or '').strip() == 'observed_group_chat'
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
            f"群头衔: {str(speaker.get('title') or speaker.get('special_title') or '')}",
            f"群角色: {str(speaker.get('group_role') or '')}",
            f"WOTB绑定: {bind_text}",
            f"角色: {role_text}",
        ]
        if isinstance(profile_ctx, dict):
            inventory_ctx = payload.get('cat_feeding_inventory') if (not observed_lightweight and isinstance(payload.get('cat_feeding_inventory'), dict)) else None
            ctx_lines.extend(_profile_context_lines(profile_ctx, cat_feeding_inventory=inventory_ctx))
        ctx_lines.extend(_group_chat_context_lines(payload))
        ctx_lines.extend(_user_recent_context_lines(payload))
        ctx_lines.extend(_observed_group_chat_context_lines(payload))
        ctx_lines.extend(_join_request_review_context_lines(payload))
        if quoted_present:
            ctx_lines.extend(['【被引用内容】'])
            if quoted_author:
                ctx_lines.append(f'发送人: {quoted_author}')
            else:
                ctx_lines.append('发送人: 未知')
            if quoted.get('quoted_message_id'):
                ctx_lines.append(f'message_id: {str(quoted.get("quoted_message_id") or "")}')
            if quoted.get('user_id'):
                ctx_lines.append(f'user_id: {str(quoted.get("user_id") or "")}')
            if quoted.get('image_count'):
                ctx_lines.append(f'图片数: {int(quoted.get("image_count") or 0)}')
            if quoted_text:
                ctx_lines.append(f'内容: {quoted_text}')
        ctx_lines.extend([
            '【当前用户消息】',
            base,
            CATGIRL_SPEECH_REMINDER_BLOCK,
        ])
        base = '\n'.join(ctx_lines)

    return base


def _direct_image_payload(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    out['model_direct_image_read'] = True
    message = str(out.get('current_user_message') or '')
    if message:
        message = message.replace(
            '请调用 image 工具读取这些本地图片路径，并结合当前文字作答',
            '图片已作为模型附件提供，请直接查看附件并结合当前文字作答',
        )
        out['current_user_message'] = message
    return out


def _build_worker_request(payload: dict, timeout_seconds: int, session_key: str, system_presence_enabled: bool, system_presence_reason: str, cfg: dict) -> dict[str, Any]:
    image_facts = _image_facts_for_payload(payload)
    direct_image_read = bool(image_facts) and _session_uses_direct_image_model(session_key)
    prompt_payload = _direct_image_payload(payload) if direct_image_read else payload
    message_text = _message_text_for_payload(prompt_payload)
    dialog_prompt = _dialog_prompt_for_payload(prompt_payload)
    if dialog_prompt:
        dialog_block = f"【QQMA运行提示】\n{dialog_prompt}"
        if message_text.endswith(CATGIRL_SPEECH_REMINDER_BLOCK):
            message_text = (
                message_text[: -len(CATGIRL_SPEECH_REMINDER_BLOCK)].rstrip()
                + f"\n\n{dialog_block}\n\n"
                + CATGIRL_SPEECH_REMINDER_BLOCK
            )
        else:
            message_text = f"{message_text}\n\n{dialog_block}"
    req: dict[str, Any] = {
        'request_id': f"qqagent-{int(time.time() * 1000)}",
        'method': 'agent',
        'session_key': session_key,
        'message': message_text,
        'content': message_text,
        'task_type': str(payload.get('task_type', '') or 'chat'),
        'knowledge_context': payload.get('knowledge_context') if isinstance(payload.get('knowledge_context'), list) else [],
        'source_facts': payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else [],
        'timeout_seconds': int(cfg.get('timeout_seconds', timeout_seconds) or timeout_seconds),
        'system_presence_enabled': system_presence_enabled,
        'system_presence_reason': system_presence_reason,
        'skip_session_precheck_if_recent': bool(cfg.get('skip_session_precheck_if_recent', True)),
        'session_precheck_ttl_seconds': int(cfg.get('session_precheck_ttl_seconds', 60) or 60),
    }
    extra_system_prompt = _extra_system_prompt_for_payload(prompt_payload)
    if extra_system_prompt:
        req['extra_system_prompt'] = extra_system_prompt
    req['current_speaker'] = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    req['user_profile_context'] = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    req['user_recent_context'] = payload.get('user_recent_context') if isinstance(payload.get('user_recent_context'), dict) else {}
    req['group_recent_context'] = payload.get('group_recent_context') if isinstance(payload.get('group_recent_context'), dict) else {}
    req['cat_feeding_inventory'] = payload.get('cat_feeding_inventory') if isinstance(payload.get('cat_feeding_inventory'), dict) else {}
    req['group_memory_context'] = payload.get('group_memory_context') if isinstance(payload.get('group_memory_context'), dict) else {}
    req['qqma_access_context'] = payload.get('qqma_access_context') if isinstance(payload.get('qqma_access_context'), dict) else {}
    req['quoted_context'] = payload.get('quoted_context') if isinstance(payload.get('quoted_context'), dict) else {'present': bool(str(payload.get('quoted_context_text') or '').strip()), 'text': str(payload.get('quoted_context_text') or '')[:1200]}
    req['current_user_message'] = str(payload.get('current_user_message') or '')
    if isinstance(payload.get('join_request_review_payload'), dict):
        req['join_request_review_payload'] = payload.get('join_request_review_payload')
    if image_facts:
        if direct_image_read:
            model_attachments = _attachments_for_model_direct(image_facts)
            if model_attachments:
                req['attachments'] = model_attachments
                req['image_input_mode'] = 'model_direct'
                _log('image_direct_attachments_prepared', {'session_key': session_key, 'attachment_count': len(model_attachments)})
            else:
                req['image_tool_sources'] = image_facts
                req['image_input_mode'] = 'tool_fallback_after_attachment_prepare_failed'
        else:
            req['image_tool_sources'] = image_facts
            req['image_input_mode'] = 'image_tool'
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
    req['submit_only'] = bool(payload.get('persistent_submit_only', True))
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
            lane=lane,
            billing_note=str(payload.get('billing_note') or ''),
            access_context=payload.get('qqma_access_context') if isinstance(payload.get('qqma_access_context'), dict) else {},
            reply_delivery=payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {},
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
            lifecycle_ctx = (payload.get('observed_group_chat') or {}).get('short_lifecycle') if isinstance((payload.get('observed_group_chat') or {}), dict) else {}
            observed_timeout_ms = int(lifecycle_ctx.get('ttl_seconds') or 0) * 1000 if isinstance(lifecycle_ctx, dict) and lane.startswith('observed_') else DEFAULT_PENDING_TIMEOUT_MS
            activate_route_polling(
                scene='group' if str((payload.get('group') or {}).get('group_id') or '').strip() else 'private',
                group_id=(payload.get('group') or {}).get('group_id'),
                user_id=(payload.get('user') or {}).get('user_id'),
                session_id=session_key,
                lane=lane,
                run_id=run_id_for_turn,
                timeout_ms=observed_timeout_ms if observed_timeout_ms > 0 else DEFAULT_PENDING_TIMEOUT_MS,
            )
            from qq_agent_service.app.qqma_session_mirror import notify_route_polling_activated
            notify_route_polling_activated()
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
