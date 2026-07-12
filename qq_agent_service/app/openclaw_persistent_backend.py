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
    '作为可爱的猫娘，你必须用猫娘的方式思考和猫娘的语气回复，多使用不重复的emoji、kaomoji以及sticker让回复更加可爱，不要连续使用相同表情；回复前评估当前发言可信度；不得附和编造任何架空、影射性内容。'
)
QQMA_AUTONOMOUS_TOOL_INTERIM_SYSTEM_PROMPT = (
    'QQMA dual-output contract for natural-language turns that use tools: '
    'before the first non-message tool call, send a short visible plain-text progress reply by calling message(action="send"). '
    'During one user turn, send at most two interim replies total: one key confirmation before work starts and, only when useful, one key progress/result report before a later major phase. '
    'Do not send an interim reply before every tool call or every small check. '
    'These interim replies must be generated for the current request, not fixed canned phrases, and must not be JSON. '
    'Do not send the final answer with the message tool. '
    'Only after all needed tool results are complete may the final assistant message be emitted, and that final message must be exactly one valid QQMA JSON object. '
    'Never claim an interim/progress reply was sent unless the corresponding message(action="send") tool call succeeded.'
)
QQMA_SESSION_CONTRACT_GENERATION = hashlib.sha256(
    QQMA_AUTONOMOUS_TOOL_INTERIM_SYSTEM_PROMPT.encode('utf-8')
).hexdigest()[:12]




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
    lines.append('旁听规则: Alyx旁听时，对于非直接对话Alyx的发言，必须判断发言是否与自己有关，并按qqma-ironblood-group-moderation审查并管理发言，若有图片消息则读取地址检查图片是否为敏感内容，非必要不回复。')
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
    lines.append('身份边界: 群聊上下文包含多个用户的发言；必须用每条记录的 user_id 区分不同用户，只能把 current_speaker.user_id 对应的发言当作当前用户本人。')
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
    profile_path = str(profile_ctx.get('profile_path') or '').strip()
    if profile_path:
        profile_lines.append(f'user_profile_path: {profile_path}')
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
    mid = str(item.get('message_id') or item.get('inbound_message_id') or '')[:80]
    text = re.sub(r'\s+', ' ', str(item.get('text') or '').strip())[:260]
    if not text:
        return ''
    bits = [f'role={role}']
    if include_scope:
        bits.extend([f'scope={scope}', f'group_id={gid}', f'message_id={mid}'])
    else:
        bits.extend([f'user_id={uid}', f'message_id={mid}'])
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
        existing_generation = str(existing.get('qqma_session_contract_generation') or '').strip()
        if existing_generation != QQMA_SESSION_CONTRACT_GENERATION:
            previous_session_key = str(existing.get('session_key') or '').strip()
            reset_generation = f'qqma-contract-{QQMA_SESSION_CONTRACT_GENERATION}'
            session_key = session_key_for_route(conversation_id, reset_generation)
            existing.update({
                'session_key': session_key,
                'updated_at': now,
                'reset_at': now,
                'reset_generation': reset_generation,
                'previous_session_key': previous_session_key,
                'reset_reason': 'qqma_session_contract_generation_changed',
                'qqma_session_contract_generation': QQMA_SESSION_CONTRACT_GENERATION,
            })
            data[conversation_id] = existing
            _write_json(SESSION_MAP_PATH, data)
            upsert_route(scene='group' if str(group_id or '').strip() else 'private', group_id=group_id, user_id=user_id, session_id=session_key, lane=lane)
            _log('openclaw_session_key_rotated_for_contract', {
                'conversation_id': conversation_id,
                'previous_session_key': previous_session_key,
                'session_key': session_key,
                'reset_generation': reset_generation,
                'qqma_session_contract_generation': QQMA_SESSION_CONTRACT_GENERATION,
                'lane': str(lane or ''),
            })
            return session_key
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
        'qqma_session_contract_generation': QQMA_SESSION_CONTRACT_GENERATION,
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

QQMA_RECHARGE_RUNNER_SYSTEM_PROMPT = (
    'Recharge tool-loop only: no chat JSON, no command_path. '
    'Runner local OCR/vision owns the normal purchase flow. '
    'Monitor runner_event/intervention_report from order start; use recharge tools only when status=needs_qqma_intervention. '
    'When a terminal report exists, output exactly NO_REPLY.'
)

QQMA_RECHARGE_MAIN_CONTROL_SYSTEM_PROMPT = (
    'Recharge tool-loop only: no chat JSON, no command_path. '
    'QQMA is the main controller for this recharge flow inside one session. '
    'QQMA must not write or invent bash/python/shell code, and must not create for/while/sleep polling loops; it may only call the provided recharge tools. '
    'Do not use QQMA visual judgement or image interpretation. '
    'Use advance_runner first and whenever state is stale; treat its runner RapidOCR summary, purchase_plan, matched_candidate, and decision prompt as the only page truth. '
    'advance_runner is a single-return tool: one advance_runner call may fetch only one fresh OCR/page-truth turn, and QQMA must decide on that returned turn before issuing any next tool. '
    'Do not batch or pre-schedule multiple advance_runner calls inside one shell command, and do not submit advance_runner together with coordinate_click as the same step. '
    'Runner may execute fixed tools and produce OCR/plans, but runner does not choose the mainline action for you in this flow. '
    'Prefer the first suggested_next_tools item when it matches the OCR plan; if uncertain, call advance_runner again or abort_with_report. '
    'All pre-payment clicks must use coordinate_click on current OCR-visible targets; scroll_store is the only movement helper. When a coordinate_click explicitly targets a detail-page buy button or an exact detail-page xN/USD purchase option, runner must treat that same click as a purchase-boundary macro and immediately perform the built-in 5s wait, downward reveal scroll, and authorization OCR before returning control. '
    'coordinate_click, scroll_store, retry_server_connect, logout_account, and finalize_purchase_success must auto-return a fresh OCR/page-truth follow-up in the same tool response; do not immediately call a separate advance_runner after those tools unless the response explicitly lacks fresh page truth or explicitly requires advance_runner next. '
    'After any other non-terminal action, immediately continue the same tool loop; if no fresh OCR/current_screen_summary is returned, call advance_runner again before making the next decision. '
    'A macro execution acknowledgement is never a completion signal. '
    'Only finish with NO_REPLY after a tool result explicitly says terminal=true; terminal=false always means keep going in the same run. '
    'Clicking purchase is still a pre-payment click, but the Steam authorization / confirm / logout boundary after that remains runner-owned and must not be replaced with free coordinate guessing. '
    'When a terminal report exists, output exactly NO_REPLY.'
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
    source_facts = payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else []
    attachment_facts = payload.get('attachments') if isinstance(payload.get('attachments'), list) else []
    facts: list[dict[str, Any]] = []
    for item in [*source_facts, *attachment_facts]:
        if not isinstance(item, dict) or not str(item.get('path') or '').strip():
            continue
        fact_type = str(item.get('type') or '').strip()
        if fact_type and fact_type != 'qq_chat_image_path':
            continue
        facts.append(item)
        if len(facts) >= 4:
            break
    return facts


def _requires_final_reply_only(payload: dict[str, Any]) -> bool:
    task_type = str((payload or {}).get('task_type') or '').strip()
    if task_type == 'group_proactive_topic':
        return True
    return bool(_image_facts_for_payload(payload))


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
        mode = str(payload.get('recharge_prompt_mode') or '').strip()
        if mode == 'qqma_main_control_runner_ocr_v1':
            return QQMA_RECHARGE_MAIN_CONTROL_SYSTEM_PROMPT
        return QQMA_RECHARGE_RUNNER_SYSTEM_PROMPT
    if _requires_final_reply_only(payload):
        return ''
    # Normal QQMA chat rules live in QQManagerAgent/AGENTS.md plus the foreground
    # worker message context. Keep only the tool-call interim contract here
    # because OpenClaw treats extraSystemPrompt as the strongest place to shape
    # the assistant message that contains tool calls.
    return QQMA_AUTONOMOUS_TOOL_INTERIM_SYSTEM_PROMPT


def _uses_message_tool_interim_delivery(payload: dict[str, Any]) -> bool:
    return not _requires_final_reply_only(payload)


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
        ctx_lines.extend([
            '【当前任务消息】',
            base,
        ])
        ctx_lines.extend(_group_chat_context_lines(payload))
        ctx_lines.append(CATGIRL_SPEECH_REMINDER_BLOCK)
        base = '\n'.join(ctx_lines)
    elif isinstance(speaker, dict) and str(speaker.get('user_id') or '').strip():
        observed_lightweight = str(payload.get('task_type') or '').strip() == 'observed_group_chat'
        bind = speaker.get('wotb_binding') if isinstance(speaker.get('wotb_binding'), dict) else {}
        roles = speaker.get('roles') if isinstance(speaker.get('roles'), list) else []
        role_text = '/'.join([str(x) for x in roles if str(x).strip()][:3]) or 'normal'
        bind_text = '未绑定'
        if bind and str(bind.get('nickname') or '').strip():
            bind_text = f"{str(bind.get('nickname') or '')} / {str(bind.get('server') or '').upper()} / {str(bind.get('clan_tag') or '')}"
        ctx_lines = []
        ctx_lines.extend(_group_chat_context_lines(payload))
        ctx_lines.extend(_user_recent_context_lines(payload))
        ctx_lines.extend(_observed_group_chat_context_lines(payload))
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
            '【当前发言人】',
            f"user_id: {str(speaker.get('user_id') or '')}",
            f"group_id: {str(speaker.get('group_id') or '')}",
            f"群名片: {str(speaker.get('card') or '')}",
            f"QQ昵称: {str(speaker.get('nickname') or '')}",
            f"群头衔: {str(speaker.get('title') or speaker.get('special_title') or '')}",
            f"群角色: {str(speaker.get('group_role') or '')}",
            f"WOTB绑定: {bind_text}",
            f"角色: {role_text}",
        ])
        if isinstance(profile_ctx, dict):
            inventory_ctx = payload.get('cat_feeding_inventory') if (not observed_lightweight and isinstance(payload.get('cat_feeding_inventory'), dict)) else None
            ctx_lines.extend(_profile_context_lines(profile_ctx, cat_feeding_inventory=inventory_ctx))
        ctx_lines.extend(_join_request_review_context_lines(payload))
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
    if str(prompt_payload.get('task_type', '') or '') == 'qqma_recharge_dispatch':
        message_text = str(prompt_payload.get('current_user_message') or prompt_payload.get('content') or '')
    else:
        message_text = _message_text_for_payload(prompt_payload)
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
    if _uses_message_tool_interim_delivery(prompt_payload):
        req['source_reply_delivery_mode'] = 'message_tool_only'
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
        reply_delivery = payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {}
        if _requires_final_reply_only(payload):
            reply_delivery = dict(reply_delivery)
            reply_delivery['final_reply_only'] = True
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
            reply_delivery=reply_delivery,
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
