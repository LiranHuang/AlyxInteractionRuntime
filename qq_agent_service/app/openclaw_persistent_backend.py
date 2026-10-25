from __future__ import annotations

import base64
import hashlib
import io
import json
import mimetypes
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from qq_agent_service.app import cat_feeding
from qq_agent_service.app.config_service import active_agent_session_key, get_active_agent_sessions_path, get_active_chat_agent_id, normalize_model_id, session_key_matches_active_agent, session_model_override
from qq_agent_service.app.reply_normalizer import extract_clean_reply as rn_extract_clean_reply, normalize_model_reply, normalize_model_reply_with_metadata
from qq_agent_service.app.qqma_session_routes import DEFAULT_PENDING_TIMEOUT_MS, PROACTIVE_TOPIC_REPLY_TTL_MS, activate_route_polling, ensure_bound_group_session_observed, record_turn, replace_route_session, route_session_binding_matches, session_key_for_route
from qq_agent_service.app.qqma_recharge_main_control_rules import (
    qqma_main_control_shop_category_rulebook_lines,
    qqma_main_control_system_prompt,
)
from qq_agent_service.app.plugin_service_adapters import MemoryServiceAdapter as MemoryService
from qq_agent_service.app.qqma_memory_v2.alyx_wardrobe import get_wardrobe_state
from qq_agent_service.app.qqma_memory_v2.build_l1_packet import get_possible_scenes
from qq_agent_service.app.qqma_memory_v2.openclaw_cli import reset_session

BASE = Path(__file__).resolve().parents[1]
LOG_PATH = BASE / 'logs/qqagent.log'
WORKER_PATH = BASE / 'node_helpers/openclaw_gateway_worker.js'
WORKER_SERVER_PATH = BASE / 'node_helpers/openclaw_gateway_worker_server.js'
SESSION_MAP_PATH = BASE / 'state/openclaw_sessions.json'
CONVERSATIONS_PATH = BASE / 'state/conversations.json'
OPENCLAW_QQMA_SESSIONS_PATH = get_active_agent_sessions_path()
QQMA_RECHARGE_MAIN_CONTROL_AGENT_ID = get_active_chat_agent_id()
_DIRECT_IMAGE_MODELS = {'gpt-5.5', 'gpt5.5'}
_DIRECT_IMAGE_INLINE_MAX_BYTES = 1_900_000
# Regular QQ image-tool sources may reach QQMA as local paths.  Direct model
# attachments use a separate, deliberately smaller payload budget below.
QQMA_IMAGE_TOOL_SOURCE_LIMIT = 10
QQMA_DIRECT_MODEL_IMAGE_ATTACHMENT_LIMIT = 4
_CONSECUTIVE_WORKER_FAILURES = 0
_SESSION_MAPPING_LOCK = threading.RLock()
_CONFIG_LOCK = threading.RLock()
_CONFIG_CACHE: tuple[tuple[int, int], dict[str, Any]] | None = None
QQMA_GROUP_MODERATION_CONTEXT_BLOCK = (
    '【QQMA群管上下文】\n'
    'AGENTS「QQMA Group Moderation Policy」；仅看当前+近期明确证据，不足/普通争执不动作。\n'
    '`moderation_actions`仅请求，执行层校验；无动作省略；@/tick同规，禁关键词/计数预判。'
)
QQMA_MEMORY_PROMPT_CONTRACT_VERSION = 'memory-v2-l1-with-alyx-presence-v3'
QQMA_OPENCLAW_IDENTITY_CONTRACT_VERSION = 'openclaw-native-identity-v1'
QQMA_REPLY_MODE_THRESHOLD = 0.2
QQMA_REPLY_MODE_ROLL_SALT = 'qqma-reply-modality-roll-v1'
QQMA_SESSION_CONTRACT_GENERATION = hashlib.sha256(
    f'{QQMA_MEMORY_PROMPT_CONTRACT_VERSION}\n{QQMA_OPENCLAW_IDENTITY_CONTRACT_VERSION}\nagent:{get_active_chat_agent_id()}'.encode('utf-8')
).hexdigest()[:12]


@dataclass(frozen=True)
class PromptBlock:
    block_id: str
    content: str
    source: str
    priority: int = 100
    selected_reason: str = 'scene_contract'
    budget_chars: int = 0


@dataclass
class PromptPlan:
    scene: str
    blocks: list[PromptBlock] = field(default_factory=list)

    def add(
        self,
        block_id: str,
        lines: list[str] | tuple[str, ...],
        *,
        source: str,
        priority: int = 100,
        selected_reason: str = 'scene_contract',
        budget_chars: int = 0,
    ) -> None:
        content = '\n'.join(str(line) for line in lines if str(line).strip()).strip()
        if not content:
            return
        if any(block.block_id == block_id for block in self.blocks):
            raise ValueError(f'duplicate prompt block: {block_id}')
        self.blocks.append(PromptBlock(
            block_id=block_id,
            content=content,
            source=source,
            priority=priority,
            selected_reason=selected_reason,
            budget_chars=max(0, int(budget_chars or 0)),
        ))

    def render(self) -> str:
        return '\n'.join(block.content for block in sorted(self.blocks, key=lambda item: item.priority))

    def audit(self) -> dict[str, Any]:
        ordered = sorted(self.blocks, key=lambda item: item.priority)
        return {
            'scene': self.scene,
            'total_chars': len('\n'.join(block.content for block in ordered)),
            'blocks': [
                {
                    'block_id': block.block_id,
                    'source': block.source,
                    'priority': block.priority,
                    'selected_reason': block.selected_reason,
                    'budget_chars': block.budget_chars,
                    'chars': len(block.content),
                    'sha256': hashlib.sha256(block.content.encode('utf-8')).hexdigest()[:12],
                }
                for block in ordered
            ],
        }


def _canonical_group_id(group_id: Any) -> str:
    value = str(group_id or '').strip()
    return '' if value.lower() == 'private' else value



def _group_moderation_context_lines(payload: dict[str, Any]) -> list[str]:
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    group_obj = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    recent_ctx = payload.get('group_recent_context') if isinstance(payload.get('group_recent_context'), dict) else {}
    group_id = _canonical_group_id(
        speaker.get('group_id')
        or group_obj.get('group_id')
        or recent_ctx.get('group_id')
        or ''
    ).strip()
    return [QQMA_GROUP_MODERATION_CONTEXT_BLOCK] if group_id else []


def _observed_group_chat_context_lines(payload: dict[str, Any]) -> list[str]:
    if str(payload.get('task_type') or '').strip() != 'observed_group_chat':
        return []
    ctx = payload.get('observed_group_chat') if isinstance(payload.get('observed_group_chat'), dict) else {}
    lines = [
        '【旁听路径上下文】',
        'route: observed_non_at_in_group_session',
        f"source: {str(ctx.get('source') or 'qqa_observed_non_at_special')}",
        f"decision_mode: {str(ctx.get('decision_mode') or 'autonomous_reply_or_silent')}",
        'session_scope: current_group',
        '说明: 这是注入当前群长期会话的非@旁听消息，用于判断是否需要稀有回复；不要把旁听消息误判为用户主动找 Alyx。',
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


def _current_user_id_from_payload(payload: dict[str, Any]) -> str:
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    profile_ctx = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    return str(speaker.get('user_id') or profile_ctx.get('user_id') or '').strip()


def _mentioned_user_context_lines(payload: dict[str, Any]) -> list[str]:
    mentioned = payload.get('mentioned_users') if isinstance(payload.get('mentioned_users'), list) else []
    current_uid = _current_user_id_from_payload(payload)
    rows: list[str] = []
    for raw in mentioned[:8]:
        if not isinstance(raw, dict):
            continue
        uid = str(raw.get('user_id') or '').strip()
        if not uid or uid == current_uid:
            continue
        display = str(raw.get('display') or uid).strip()
        source = str(raw.get('source') or 'explicit_at').strip()
        matched_alias = str(raw.get('matched_alias') or '').strip()
        confidence = str(raw.get('confidence') or '').strip()
        parts = [f"user_id={uid}", f"display={display[:80]}", f"source={source[:80]}"]
        if matched_alias:
            parts.append(f"matched_alias={matched_alias[:80]}")
        if confidence:
            parts.append(f"confidence={confidence[:16]}")
        rows.append('- ' + '; '.join(parts))
    if not rows:
        return []
    return [
        '【可引用用户】',
        '用途: 仅用于识别当前消息明确指向的用户及生成准确回复/@；不得据此直接写画像或 L3。稳定事实只能通过当前回合提供的 memory_build_evidence 合同提交 L2 候选证据。',
        *rows,
    ]


_MEMORY_BUILD_ONLY_MARKERS = (
    '记住', '记一下', '帮我记', '加入记忆', '写入记忆', '保存记忆', '保存为记忆',
    '抽取记忆', '提炼记忆', '提炼成记忆', '提炼成长期记忆', '抽象成记忆', '整理成记忆',
    '形成长期记忆', '更新记忆', '删除记忆', '忘记这条', '忘掉这条',
)
_MEMORY_RECALL_QUERY_MARKERS = ('还记得', '记得我', '你记得', '记忆召回', '查看记忆')


def _is_memory_build_only_request(text: str) -> bool:
    value = str(text or '').strip().lower()
    if not value:
        return False
    if any(marker in value for marker in _MEMORY_RECALL_QUERY_MARKERS):
        return False
    return any(marker in value for marker in _MEMORY_BUILD_ONLY_MARKERS)


def _qqma_memory_v2_context_lines(payload: dict[str, Any], *, current_text: str) -> list[str]:
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    group_obj = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    profile_ctx = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    uid = str(speaker.get('user_id') or profile_ctx.get('user_id') or '').strip()
    recent_ctx = payload.get('group_recent_context') if isinstance(payload.get('group_recent_context'), dict) else {}
    gid = _canonical_group_id(speaker.get('group_id') or group_obj.get('group_id') or recent_ctx.get('group_id') or '').strip()
    if not uid:
        return []
    # Direct mentions and private messages are the canonical user-memory
    # injection path. Even an explicit memory-build request must receive all
    # three layers so the model can reconcile the new fact with existing state.
    _log('memory_front_prompt_start', {'user_id': uid[:64], 'group_id': gid[:64]})
    try:
        packet = MemoryService().assemble_front_prompt(
            user_id=uid,
            group_id=gid,
            current_text=current_text,
            subject_context_text=str((payload.get('quoted_context') or {}).get('text') or payload.get('quoted_context_text') or '') if isinstance(payload.get('quoted_context'), dict) else str(payload.get('quoted_context_text') or ''),
            current_speaker=speaker,
            user_profile_context=profile_ctx,
            recalled_l2=payload.get('recalled_l2_memory') if isinstance(payload.get('recalled_l2_memory'), list) else None,
            recalled_l3=payload.get('recalled_l3_user_profile') if isinstance(payload.get('recalled_l3_user_profile'), list) else None,
        )
        _log('memory_front_prompt_end', {
            'user_id': uid[:64],
            'group_id': gid[:64],
            'timings_ms': packet.get('timings_ms') if isinstance(packet.get('timings_ms'), dict) else {},
        })
        rewrite = packet.get('l2_query_rewrite') if isinstance(packet.get('l2_query_rewrite'), dict) else {}
        payload['_qqma_memory_v2_query_plan'] = rewrite.get('query_plan') if isinstance(rewrite.get('query_plan'), dict) else {}
        payload['_qqma_memory_v2_sections'] = packet.get('front_prompt') if isinstance(packet.get('front_prompt'), dict) else {}
        front_prompt = packet.get('front_prompt') if isinstance(packet.get('front_prompt'), dict) else {}
        injected_ids = front_prompt.get('l1_injected_message_refs') if isinstance(front_prompt.get('l1_injected_message_refs'), dict) else {}
        if not injected_ids:
            injected_ids = front_prompt.get('l1_injected_message_ids') if isinstance(front_prompt.get('l1_injected_message_ids'), dict) else {}
        _mark_qqma_l1_prompt_injected(user_id=uid, group_id=gid, injected_ids=injected_ids, source='front_prompt')
        l1_image_facts = front_prompt.get('l1_image_source_facts') if isinstance(front_prompt.get('l1_image_source_facts'), list) else []
        if l1_image_facts:
            existing_facts = payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else []
            payload['source_facts'] = _dedupe_image_source_facts([*existing_facts, *l1_image_facts])
        prompt_text = str(packet.get('prompt_text') or '').strip()
    except Exception as exc:
        _log('qqma_memory_v2_prompt_build_failed', {
            'user_id': uid[:64],
            'group_id': gid[:64],
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:200],
        })
        return []
    return prompt_text.splitlines() if prompt_text else []


def _qqma_tick_memory_v2_context_lines(payload: dict[str, Any], *, current_text: str) -> list[str]:
    task_type = str(payload.get('task_type') or '').strip()
    if task_type != 'group_proactive_topic':
        return []
    group_obj = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    recent_ctx = payload.get('group_recent_context') if isinstance(payload.get('group_recent_context'), dict) else {}
    gid = _canonical_group_id(group_obj.get('group_id') or recent_ctx.get('group_id') or '').strip()
    if not gid:
        return []
    try:
        packet = MemoryService().assemble_tick_prompt(
            group_id=gid,
            group_recent_context=recent_ctx,
            current_text=current_text,
            task_type=task_type,
            batch_message_ids=(payload.get('batch_message_ids') if isinstance(payload.get('batch_message_ids'), list) else None),
        )
        _mark_qqma_l1_prompt_injected(
            user_id='',
            group_id=gid,
            injected_ids={
                'group_recent_context': (
                    packet.get('l1_injected_message_refs')
                    if isinstance(packet.get('l1_injected_message_refs'), list)
                    else (packet.get('l1_injected_message_ids') if isinstance(packet.get('l1_injected_message_ids'), list) else [])
                )
            },
            source='tick_prompt',
        )
        l1_image_facts = packet.get('l1_image_source_facts') if isinstance(packet.get('l1_image_source_facts'), list) else []
        if l1_image_facts:
            existing_facts = payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else []
            payload['source_facts'] = _dedupe_image_source_facts([*existing_facts, *l1_image_facts])
        prompt_text = str(packet.get('prompt_text') or '').strip()
    except Exception as exc:
        _log('qqma_memory_v2_tick_prompt_build_failed', {
            'group_id': gid[:64],
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:200],
        })
        raise RuntimeError('QQMA tick memory prompt assembly failed; refusing incomplete prompt') from exc
    return prompt_text.splitlines() if prompt_text else []


def _mark_qqma_l1_prompt_injected(*, user_id: str, group_id: str, injected_ids: dict[str, Any], source: str) -> None:
    if not isinstance(injected_ids, dict):
        return
    if not any(isinstance(injected_ids.get(key), list) and injected_ids.get(key) for key in ('user_recent_context', 'group_recent_context')):
        return
    try:
        marked = MemoryService().mark_l1_prompt_injected(
            user_id=user_id,
            group_id=group_id,
            injected_refs=injected_ids,
        )
        _log('qqma_memory_v2_l1_prompt_injected_marked', {
            'source': str(source or '')[:40],
            'user_id': str(user_id or '')[:64],
            'group_id': str(group_id or '')[:64],
            'user_recent_marked': int(marked.get('user') or 0),
            'group_recent_marked': int(marked.get('group') or 0),
        })
    except Exception as exc:
        _log('qqma_memory_v2_l1_prompt_injected_mark_failed', {
            'source': str(source or '')[:40],
            'user_id': str(user_id or '')[:64],
            'group_id': str(group_id or '')[:64],
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:200],
        })


def _dedupe_image_source_facts(items: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in items:
        if not isinstance(raw, dict):
            continue
        path = str(raw.get('path') or '').strip()
        media_ref = str(raw.get('media_ref') or '').strip()
        if not path:
            continue
        key = (path, media_ref)
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(raw))
        # This combines current-turn and recalled L1 image facts before the
        # worker request is built.  It must share the regular image-tool
        # source budget, otherwise a recalled image silently lowers a current
        # QQ turn back to four readable images.
        if len(out) >= QQMA_IMAGE_TOOL_SOURCE_LIMIT:
            break
    return out


def _memory_build_evidence_contract_lines(payload: dict[str, Any]) -> list[str]:
    task_type = str(payload.get('task_type') or '').strip()
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    group_obj = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    delivery = payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {}
    if task_type == 'group_proactive_topic':
        return []
    uid = str(speaker.get('user_id') or '').strip()
    gid = _canonical_group_id(speaker.get('group_id') or group_obj.get('group_id') or '').strip()
    if gid:
        return []
    message_id = str(payload.get('message_id') or payload.get('inbound_message_id') or '').strip()
    if not uid or not message_id.isdigit():
        return []
    return [
        '【记忆构建】',
        f'仅私聊实际回复；有稳定可复用信息且confidence>=0.78才输出'
        f'`memory_build_evidence={{subject_user_id:"{uid}",group_id:"{gid}",evidence_message_ids:["{message_id}"],'
        'confidence:0.78-1,reason:"长期价值"}`；证据限本条数字message_id；闲聊/表情/一次性情绪/不确定/NO_REPLY省略。',
    ]


def _cat_feeding_inventory_lines(payload: dict[str, Any]) -> list[str]:
    if str(payload.get('task_type') or '').strip() == 'observed_group_chat':
        return []
    inventory = payload.get('cat_feeding_inventory') if isinstance(payload.get('cat_feeding_inventory'), dict) else {}
    if not bool(inventory.get('enabled')):
        return ['【猫娘道具库存】', '库存状态不可用；禁止推断、虚构、投喂或消耗任何道具。']
    raw_lines = cat_feeding.injection_lines(inventory)
    if not raw_lines:
        return ['【猫娘道具库存】', '库存为空；禁止虚构或投喂不存在的道具。']
    return ['【猫娘道具库存】', *raw_lines]


_AFFINITY_DETAIL_MARKERS = (
    '剧情', '章节', '解锁', '印象画', '图片', '照片', '画', '投喂', '喂', '礼物',
    '好感', '信任', '关系', '亲密', '成人', '色图', '涩图',
)
_WARDROBE_DETAIL_MARKERS = (
    '换装', '换衣', '衣服', '衣柜', '服饰', '穿什么', '穿上', '换成',
    '裙', '上衣', '毛衣', '制服', '睡衣', '泳装', '比基尼', 'outfit',
)


def _user_affinity_prompt_lines(payload: dict[str, Any], *, current_text: str = '') -> list[str]:
    profile_ctx = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    affinity = profile_ctx.get('affinity') if isinstance(profile_ctx.get('affinity'), dict) else {}
    if not affinity:
        return []
    status = affinity.get('status') if isinstance(affinity.get('status'), dict) else {}
    relation_level = str(status.get('level') or affinity.get('level') or '').strip()
    affinity_score_raw = status.get('score') if status.get('score') not in (None, '') else affinity.get('score')
    affinity_score = str(affinity_score_raw if affinity_score_raw not in (None, '') else status.get('score_display') or '').strip()
    trust_score_raw = status.get('trust_score') if status.get('trust_score') not in (None, '') else affinity.get('trust_score')
    trust_score = str(trust_score_raw if trust_score_raw not in (None, '') else '').strip()
    relationship_stage = str(status.get('stage') or affinity.get('stage') or '').strip()
    tone_rule = str(status.get('tone_rule') or affinity.get('tone_rule') or '').strip()
    lines = ['【用户好感度】']
    relationship_parts: list[str] = []
    if relation_level:
        relationship_parts.append(relation_level)
    if relationship_stage:
        relationship_parts.append(relationship_stage)
    relationship_line = ''
    if relationship_parts:
        relationship_line = '关系=' + '/'.join(relationship_parts)
    if affinity_score:
        relationship_line += f'；好感={affinity_score}'
    if trust_score:
        relationship_line += f'；信任={trust_score}'
    if relationship_line:
        if tone_rule:
            relationship_line += f'；语气={tone_rule[:120]}'
        lines.append(relationship_line)
    elif tone_rule:
        lines.append(f'语气={tone_rule[:120]}')
    include_details = any(marker in str(current_text or '') for marker in _AFFINITY_DETAIL_MARKERS)
    storyline = status.get('storyline') if isinstance(status.get('storyline'), dict) else (affinity.get('storyline') if isinstance(affinity.get('storyline'), dict) else {})
    chapter = storyline.get('chapter') if storyline.get('chapter') not in (None, '') else status.get('chapter')
    chapter_progress = status.get('chapter_progress') if status.get('chapter_progress') not in (None, '') else affinity.get('chapter_progress')
    if chapter_progress in (None, ''):
        chapter_progress = storyline.get('chapter_progress')
    if chapter_progress in (None, ''):
        chapter_progress = storyline.get('chapter_progress')
    chapter_title = str(storyline.get('title') or '').strip()
    # Story state is model input, not optional display detail.  A key dialogue,
    # promise, or shared activity can satisfy the chapter-unlock event without
    # mentioning "剧情" or "好感" explicitly.  Hiding this block on ordinary
    # turns prevents Alyx from recognizing the event and emitting the unlock
    # signal, even though the persistence layer still enforces the lock.
    if str(chapter or '').strip() or str(chapter_progress or '').strip() or chapter_title:
        title_part = f'《{chapter_title[:40]}》' if chapter_title else ''
        lines.append(f'剧情=C{chapter or 1}{title_part}@{chapter_progress}%' if str(chapter_progress or '').strip() else f'剧情=C{chapter or 1}{title_part}')
    unlock = storyline.get('chapter_unlock_interaction') if isinstance(storyline.get('chapter_unlock_interaction'), dict) else {}
    target_chapter = unlock.get('target_chapter') if unlock.get('target_chapter') not in (None, '') else storyline.get('target_chapter')
    target_chapter_no = int(target_chapter or 0) if str(target_chapter or '').isdigit() else 0
    if unlock and target_chapter_no:
        target_chapter_data = {}
        try:
            from qq_agent_service.app.user_profile_service import CHAPTER_STORYLINE
            target_chapter_data = next(
                (dict(ch) for ch in CHAPTER_STORYLINE if int(ch.get('chapter', 0) or 0) == target_chapter_no),
                {},
            )
        except Exception:
            target_chapter_data = {}
        target_affinity = target_chapter_data.get('required_affinity', storyline.get('next_required_affinity', storyline.get('target_required_affinity', storyline.get('required_affinity', 'xx'))))
        target_trust = target_chapter_data.get('required_trust', storyline.get('next_required_trust', storyline.get('target_required_trust', storyline.get('required_trust', 'xx'))))
        try:
            required_affinity = max(0, int(target_affinity) - 1)
        except Exception:
            required_affinity = target_affinity
        try:
            required_trust = max(0, int(target_trust) - 1)
        except Exception:
            required_trust = target_trust
        chapter_boundary = storyline.get('chapter_boundary_progress', storyline.get('chapter_progress_required', 'xx'))
        if chapter_boundary in (None, '', 'xx'):
            chapter_boundary = '当前章末'
        requirement = str(unlock.get('requirement') or '完成一次符合当前关系阶段的门槛互动').strip()
        event_id = str(unlock.get('event_id') or '').strip()
        event_title = str(unlock.get('title') or '').strip()
        unlock_field = str(unlock.get('field') or '').strip()
        try:
            relationship_ready = int(affinity_score) >= int(required_affinity) and int(trust_score) >= int(required_trust)
            relationship_state = '关系数值已达' if relationship_ready else '关系数值未达'
        except (TypeError, ValueError):
            relationship_state = '关系数值未知'
        try:
            boundary_ready = int(chapter_progress) >= int(chapter_boundary)
            boundary_state = '章节边界已达' if boundary_ready else '章节边界未达'
        except (TypeError, ValueError):
            boundary_state = '章节边界未知'
        lines.append(f'下一章=C{target_chapter_no}；解锁状态={relationship_state}/{boundary_state}')
        lines.append(f'门槛={requirement[:180]}')
        if event_id or event_title or unlock_field:
            label = event_id or event_title
            if event_id and event_title:
                label += f'《{event_title[:32]}》'
            lines.append(f'印象画={label}')
        lines.append(
            f'解锁事件=target_chapter={target_chapter_no},field={unlock_field},event_id={event_id}'
        )
    key_memories = affinity.get('key_memories') if isinstance(affinity.get('key_memories'), list) else []
    clean_key_memories = [str(item or '').strip() for item in key_memories if str(item or '').strip()]
    if include_details and clean_key_memories:
        lines.append('关键记忆=' + '；'.join(clean_key_memories[:3])[:220])
    inventory = payload.get('cat_feeding_inventory') if isinstance(payload.get('cat_feeding_inventory'), dict) else {}
    if str(payload.get('task_type') or '').strip() != 'observed_group_chat' and bool(inventory.get('enabled')):
        inventory_lines = cat_feeding.injection_lines(inventory)
        if inventory_lines:
            if inventory_lines[0].startswith('猫猫士多店库存:'):
                lines.append(inventory_lines[0])
            policy = next((line for line in inventory_lines if line.startswith('猫猫士多店道具:')), '')
            if policy:
                lines.append('道具规则: item_changes仅可消耗真实库存；禁止虚空投喂。')
    if len(lines) == 1:
        lines.append('- 无')
    return lines


def _user_profile_and_affinity_prompt_lines(payload: dict[str, Any], *, current_text: str = '') -> list[str]:
    return _user_affinity_prompt_lines(payload, current_text=current_text)


def _alyx_presence_prompt_lines(payload: dict[str, Any], *, current_text: str = '') -> list[str]:
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    profile_ctx = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    group_obj = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    uid = str(speaker.get('user_id') or profile_ctx.get('user_id') or '').strip()
    gid = _canonical_group_id(speaker.get('group_id') or group_obj.get('group_id') or '').strip()

    try:
        wardrobe = get_wardrobe_state()
    except Exception:
        wardrobe = {'current_outfit': None, 'outfits': []}
    current_outfit = wardrobe.get('current_outfit') if isinstance(wardrobe.get('current_outfit'), dict) else None
    outfits = wardrobe.get('outfits') if isinstance(wardrobe.get('outfits'), list) else []

    try:
        scenes = get_possible_scenes(user_id=uid, group_id=gid) if uid or gid else []
    except Exception:
        scenes = []

    if not uid and not current_outfit and not outfits and not scenes:
        return []
    lines = ['【Alyx服饰与场景】']
    if current_outfit:
        lines.append(
            f"当前服饰: {str(current_outfit.get('id') or '')}「{str(current_outfit.get('name') or '')}」: "
            f"{str(current_outfit.get('prompt') or '')}"
        )
    else:
        lines.append('当前服饰: 未设置')
    current_id = str(wardrobe.get('current_outfit_id') or '')
    alternative_outfits = [outfit for outfit in outfits if str(outfit.get('id') or '') != current_id]
    show_wardrobe = any(marker in str(current_text or '').lower() for marker in _WARDROBE_DETAIL_MARKERS)
    if alternative_outfits and show_wardrobe:
        lines.append('衣柜可选:')
        for outfit in alternative_outfits[:11]:
            lines.append(
                f"- {str(outfit.get('id') or '')}「{str(outfit.get('name') or '')}」: "
                f"{str(outfit.get('prompt') or '')}"
            )
    elif alternative_outfits:
        lines.append(f'衣柜可选: {len(alternative_outfits)}套（用户明确换装时提供详情）')
    else:
        lines.append('衣柜可选: 无')

    current_scene = scenes[0] if scenes else None
    potential_scenes = scenes[1:3] if len(scenes) > 1 else []
    if current_scene:
        lines.append(
            f"当前场景: {str(current_scene.get('text') or '')} "
            f"(confidence={float(current_scene.get('confidence') or 0.0):.2f})"
        )
    else:
        lines.append('当前场景: 未记录')
    if potential_scenes:
        lines.append('潜在场景:')
        for scene in potential_scenes:
            lines.append(
                f"- #{int(scene.get('number') or 0)} {str(scene.get('text') or '')} "
                f"(confidence={float(scene.get('confidence') or 0.0):.2f})"
            )
    else:
        lines.append('潜在场景: 无')
    lines.append(
        '规则:服饰仅明确换装且非用户记忆；scene群共享/私聊隔离；#1事实/#2-3时序待验；'
        '细化/纠正原槽，新增写下一连续空槽，空text清除；满3无替换或confidence<0.75不写。'
    )
    return lines


def _enqueue_memory_build_from_metadata(metadata: dict[str, Any], payload: dict[str, Any], *, reply_text: str) -> None:
    evidence = metadata.get('memory_build_evidence') if isinstance(metadata, dict) else None
    if not evidence:
        return
    delivery = payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {}
    task_type = str(payload.get('task_type') or '').strip()
    if task_type == 'group_proactive_topic':
        return
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    group_obj = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    gid = _canonical_group_id(speaker.get('group_id') or group_obj.get('group_id') or '').strip()
    source = ''
    if not gid:
        source = 'active_mention_reply' if bool(delivery.get('direct_bot_mention')) else 'private_direct_reply'
    if not source:
        return
    try:
        from qq_agent_service.app.router import _request_plugin_decision
        signal = {
            'source_kind': 'model_final',
            'subtype': source,
            'evidence': evidence,
            'reply_text': reply_text,
            'task_type': task_type,
            'route_scene': 'private' if not gid else 'group',
            'group_id': gid,
        }
        decision = _request_plugin_decision(
            'proactive', 'proactive.memory_build_trigger.v1', {'signal': signal},
        )
        if not isinstance(decision, dict):
            return
        error = decision.get('error')
        if isinstance(error, str) and error:
            raise RuntimeError(error)
    except Exception as exc:
        _log('qqma_memory_build_enqueue_failed', {
            'task_type': task_type,
            'source': source,
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:200],
        })


_TRANSIENT_ERROR_TYPES = {'transport_error', 'upstream_unavailable'}
_ERROR_TYPE_ALIASES = {
    'transport': 'transport_error',
    'connection': 'transport_error',
    'connection_error': 'transport_error',
    'connection_refused': 'transport_error',
    'econnrefused': 'transport_error',
    'network_error': 'transport_error',
    'upstream': 'upstream_unavailable',
    'upstream_error': 'upstream_unavailable',
}


def _explicit_error_type(exc: Exception) -> str:
    """Return a server-provided error type, normalized for retry policy."""
    pending: list[Any] = [exc]
    seen: set[int] = set()
    while pending:
        candidate = pending.pop(0)
        if not isinstance(candidate, Exception) or id(candidate) in seen:
            continue
        seen.add(id(candidate))
        raw_type = str(getattr(candidate, 'error_type', '') or '').strip().lower()
        if raw_type:
            normalized = re.sub(r'[^a-z0-9]+', '_', raw_type).strip('_')
            return _ERROR_TYPE_ALIASES.get(normalized, normalized)
        for related in (
            getattr(candidate, '__cause__', None),
            getattr(candidate, '__context__', None),
            getattr(candidate, 'reason', None),
        ):
            if isinstance(related, Exception) and id(related) not in seen:
                pending.append(related)
    return ''


def _is_transient_connection_error(exc: Exception) -> tuple[bool, str]:
    """Recognize transport failures without treating business text as transport.

    The server seam can surface the same refused connection as a Python
    ``ConnectionRefusedError``, a wrapped ``URLError``, or a Node-style
    ``connect ECONNREFUSED host:port`` message. Inspect the exception chain
    and errno first; only accept textual refusal markers when they carry a
    transport-shaped endpoint/class marker.
    """
    explicit_error_type = _explicit_error_type(exc)
    if explicit_error_type:
        return (
            explicit_error_type in _TRANSIENT_ERROR_TYPES,
            explicit_error_type if explicit_error_type in _TRANSIENT_ERROR_TYPES else '',
        )

    candidates: list[Exception] = []
    pending: list[Any] = [exc]
    seen: set[int] = set()
    while pending:
        candidate = pending.pop(0)
        if not isinstance(candidate, Exception) or id(candidate) in seen:
            continue
        seen.add(id(candidate))
        candidates.append(candidate)
        for related in (
            getattr(candidate, '__cause__', None),
            getattr(candidate, '__context__', None),
            getattr(candidate, 'reason', None),
        ):
            if isinstance(related, Exception) and id(related) not in seen:
                pending.append(related)

    transient_signals = (
        'remotedisconnected',
        'connectionreseterror',
        'econnreset',
        'socket hang up',
        'gateway_closed',
        'fetch failed',
        'websocket closed',
        'connection reset by peer',
        'remote end closed connection without response',
        'worker_not_ready',
    )
    transport_exception_names = {
        'connectionerror',
        'connectionrefusederror',
        'connectionreseterror',
        'brokenpipeerror',
        'remotedisconnected',
        'urlerror',
    }
    for candidate in candidates:
        class_name = candidate.__class__.__name__.lower()
        text = f"{candidate.__class__.__name__}: {str(candidate or '')}".lower()
        errno_value = getattr(candidate, 'errno', None)
        if errno_value == 111:
            return True, 'errno_111'
        if class_name == 'connectionrefusederror':
            return True, 'connectionrefusederror'
        if 'connectionrefusederror' in text and (
            class_name in transport_exception_names
            or 'connect' in text
            or 'errno' in text
            or re.search(r'\b(?:127\.0\.0\.1|localhost|\[?[0-9a-f:]+\]?)(?::\d+)?\b', text)
        ):
            return True, 'connectionrefusederror'
        if 'econnrefused' in text and (
            'connect' in text
            or re.search(r'\b(?:127\.0\.0\.1|localhost|\[?[0-9a-f:]+\]?)(?::\d+)?\b', text)
        ):
            return True, 'econnrefused'
        if ('[errno 111]' in text or 'errno 111' in text or 'errno=111' in text) and (
            'connect' in text or 'refus' in text or class_name in transport_exception_names
        ):
            return True, 'errno_111'
        if 'connection refused' in text and (
            class_name in transport_exception_names
            or re.search(r'\b(?:127\.0\.0\.1|localhost)\b.*:\d+', text)
        ):
            return True, 'connection_refused'
        for signal in transient_signals:
            if signal in text:
                return True, signal
    return False, ''


def load_config() -> dict:
    global _CONFIG_CACHE
    path = BASE / 'config/config.yaml'
    stat = path.stat()
    fingerprint = (int(stat.st_mtime_ns), int(stat.st_size))
    with _CONFIG_LOCK:
        if _CONFIG_CACHE and _CONFIG_CACHE[0] == fingerprint:
            return _CONFIG_CACHE[1]
        loaded = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
        if not isinstance(loaded, dict):
            loaded = {}
        _CONFIG_CACHE = (fingerprint, loaded)
        return loaded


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
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode('utf-8', errors='replace'))
        except Exception:
            payload = {}
        return {
            'reachable': True,
            'status': str(payload.get('status', '') or f'http_{exc.code}'),
            'gateway_client_ready': bool(payload.get('gateway_client_ready', False)),
            'last_error': str(payload.get('last_error', '') or str(exc))[:300],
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
    if task_type == 'join_request_review':
        return 'join_request_review'
    if task_type == 'qqma_recharge_dispatch':
        return 'recharge'
    if task_type == 'arsenal_catalog_update_dispatch':
        # Run identity belongs to dispatch/state/artifacts and prompt content;
        # never derive the persistent conversation lane from run_id.
        return 'arsenal_catalog_update'
    # Normal @, observed/non-@, newcomer, proactive, welcome, billing/affinity,
    # and management operations all stay on the one long-lived group session.
    return ''


def build_conversation_id(group_id: str | None, user_id: str | None, lane: str = '') -> str:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    clean_lane = str(lane or '').strip().replace(':', '_')
    suffix = f':{clean_lane}' if clean_lane else ''
    conversation_id = f'group:{gid}{suffix}' if gid else f'private:{uid or "unknown"}{suffix}'
    _log('conversation_id_built', {'conversation_id': conversation_id, 'conversation_scope': 'group' if gid else 'private', 'lane': clean_lane})
    return conversation_id


def _conversation_owns_delivery_route(group_id: str | None, lane: str = '') -> bool:
    """Only the normal group conversation owns its shared delivery route."""
    return not (str(group_id or '').strip() and str(lane or '').strip())


def _session_key_for_conversation(conversation_id: str, group_id: str | None, user_id: str | None, lane: str = '') -> str:
    with _SESSION_MAPPING_LOCK:
        return _session_key_for_conversation_locked(conversation_id, group_id, user_id, lane)


def _session_key_for_conversation_locked(conversation_id: str, group_id: str | None, user_id: str | None, lane: str = '') -> str:
    data = _read_json(SESSION_MAP_PATH)
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    existing = data.get(conversation_id)
    if isinstance(existing, dict) and str(existing.get('session_key') or '').strip():
        previous_session_key = str(existing.get('session_key') or '').strip()
        existing_generation = str(existing.get('qqma_session_contract_generation') or '').strip()
        owner_changed = not session_key_matches_active_agent(previous_session_key)
        if owner_changed or existing_generation != QQMA_SESSION_CONTRACT_GENERATION:
            active_agent_id = get_active_chat_agent_id()
            reset_generation = f'active-agent-{active_agent_id}-contract-{QQMA_SESSION_CONTRACT_GENERATION}'
            session_key = session_key_for_route(conversation_id, reset_generation)
            reset_reason = 'active_agent_changed' if owner_changed else 'qqma_session_contract_generation_changed'
            existing.update({
                'session_key': session_key,
                'active_agent_id': active_agent_id,
                'updated_at': now,
                'reset_at': now,
                'reset_generation': reset_generation,
                'previous_session_key': previous_session_key,
                'reset_reason': reset_reason,
                'qqma_session_contract_generation': QQMA_SESSION_CONTRACT_GENERATION,
            })
            data[conversation_id] = existing
            _write_json(SESSION_MAP_PATH, data)
            if _conversation_owns_delivery_route(group_id, lane):
                replace_route_session(
                    scene='group' if str(group_id or '').strip() else 'private',
                    group_id=group_id,
                    user_id=user_id,
                    session_id=session_key,
                    lane=lane,
                    reset_reason=reset_reason,
                )
            _log('openclaw_session_key_rotated', {
                'conversation_id': conversation_id,
                'previous_session_key': previous_session_key,
                'session_key': session_key,
                'reset_generation': reset_generation,
                'reset_reason': reset_reason,
                'active_agent_id': active_agent_id,
                'qqma_session_contract_generation': QQMA_SESSION_CONTRACT_GENERATION,
                'lane': str(lane or ''),
            })
            return session_key
        session_key = str(existing.get('session_key') or '')
        if _conversation_owns_delivery_route(group_id, lane) and not route_session_binding_matches(
            scene='group' if str(group_id or '').strip() else 'private',
            group_id=group_id,
            user_id=user_id,
            session_id=session_key,
            lane=lane,
        ):
            replace_route_session(
                scene='group' if str(group_id or '').strip() else 'private',
                group_id=group_id,
                user_id=user_id,
                session_id=session_key,
                lane=lane,
                reset_reason='session_mapping_route_reconciliation',
            )
        _log('openclaw_session_key_reused', {'conversation_id': conversation_id, 'session_key': session_key, 'lane': str(lane or '')})
        return session_key

    reset_generation = str(existing.get('reset_generation') or '') if isinstance(existing, dict) else ''
    key = session_key_for_route(conversation_id, reset_generation)
    data[conversation_id] = {
        'session_key': key,
        'active_agent_id': get_active_chat_agent_id(),
        'scope': 'group' if str(group_id or '').strip() else 'private',
        'group_id': str(group_id or ''),
        'user_id': '' if str(group_id or '').strip() else str(user_id or ''),
        'created_at': now,
        'updated_at': now,
        'reset_generation': reset_generation,
        'qqma_session_contract_generation': QQMA_SESSION_CONTRACT_GENERATION,
    }
    _write_json(SESSION_MAP_PATH, data)
    if _conversation_owns_delivery_route(group_id, lane):
        replace_route_session(
            scene='group' if str(group_id or '').strip() else 'private',
            group_id=group_id,
            user_id=user_id,
            session_id=key,
            lane=lane,
            reset_reason='session_mapping_created',
        )
    _log('openclaw_session_key_created', {'conversation_id': conversation_id, 'session_key': key, 'reset_generation': reset_generation, 'lane': str(lane or '')})
    return key


def rotate_conversation_session(
    scene: str,
    user_id: str | None,
    group_id: str | None,
    lane: str = '',
    *,
    reset_reason: str = 'qqma_slash_new',
) -> tuple[str, str]:
    """Rotate one QQMA conversation through the canonical map-and-route owner."""
    conversation_id = build_conversation_id(group_id, user_id, lane)
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    with _SESSION_MAPPING_LOCK:
        data = _read_json(SESSION_MAP_PATH)
        previous = data.get(conversation_id) if isinstance(data.get(conversation_id), dict) else {}
        previous_key = str(previous.get('session_key') or '').strip()
        reset_generation = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + f'-{int(time.time() * 1000) % 1000000:06d}'
        session_key = session_key_for_route(conversation_id, reset_generation)
        data[conversation_id] = {
            **previous,
            'session_key': session_key,
            'active_agent_id': get_active_chat_agent_id(),
            'scope': 'group' if str(group_id or '').strip() else 'private',
            'group_id': str(group_id or ''),
            'user_id': '' if str(group_id or '').strip() else str(user_id or ''),
            'created_at': str(previous.get('created_at') or now),
            'updated_at': now,
            'reset_generation': reset_generation,
            'previous_session_key': previous_key,
            'reset_at': now,
            'reset_reason': str(reset_reason or 'qqma_session_rotation'),
            'qqma_session_contract_generation': QQMA_SESSION_CONTRACT_GENERATION,
        }
        _write_json(SESSION_MAP_PATH, data)
        if _conversation_owns_delivery_route(group_id, lane):
            replace_route_session(
                scene='group' if str(group_id or '').strip() else 'private',
                group_id=group_id,
                user_id=user_id,
                session_id=session_key,
                lane=lane,
                reset_reason=str(reset_reason or 'qqma_session_rotation'),
            )
    _log('openclaw_session_key_rotated', {
        'conversation_id': conversation_id,
        'previous_session_key': previous_key,
        'session_key': session_key,
        'reset_generation': reset_generation,
        'reset_reason': str(reset_reason or 'qqma_session_rotation'),
        'active_agent_id': get_active_chat_agent_id(),
        'qqma_session_contract_generation': QQMA_SESSION_CONTRACT_GENERATION,
        'lane': str(lane or ''),
    })
    return previous_key, session_key


def _is_unavailable_bound_session_error(exc: Exception) -> tuple[bool, str]:
    text = f"{exc.__class__.__name__}: {str(exc or '')}".lower()
    signals = {
        'archived': ('session is archived', 'session "', 'restore it before starting new work'),
        'missing': ('session not found', 'session_not_found', 'session does not exist', 'unknown session'),
    }
    if signals['archived'][0] in text or (
        signals['archived'][1] in text and signals['archived'][2] in text
    ):
        return True, 'archived'
    if any(signal in text for signal in signals['missing']):
        return True, 'missing'
    return False, ''


def _replace_unavailable_conversation_session(
    conversation_id: str,
    group_id: str | None,
    user_id: str | None,
    lane: str,
    expected_session_key: str,
    reason: str,
) -> tuple[str, bool]:
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    with _SESSION_MAPPING_LOCK:
        data = _read_json(SESSION_MAP_PATH)
        existing = data.get(conversation_id) if isinstance(data.get(conversation_id), dict) else {}
        current_session_key = str(existing.get('session_key') or '').strip()
        if current_session_key and current_session_key != str(expected_session_key or '').strip():
            return current_session_key, False
        reset_generation = f'unavailable-{time.time_ns()}'
        session_key = session_key_for_route(conversation_id, reset_generation)
        replacement = dict(existing)
        replacement.update({
            'session_key': session_key,
            'active_agent_id': get_active_chat_agent_id(),
            'scope': 'group' if str(group_id or '').strip() else 'private',
            'group_id': str(group_id or ''),
            'user_id': '' if str(group_id or '').strip() else str(user_id or ''),
            'created_at': str(existing.get('created_at') or now),
            'updated_at': now,
            'reset_at': now,
            'reset_generation': reset_generation,
            'previous_session_key': str(expected_session_key or '').strip(),
            'reset_reason': f'bound_session_{reason}',
            'qqma_session_contract_generation': QQMA_SESSION_CONTRACT_GENERATION,
        })
        data[conversation_id] = replacement
        _write_json(SESSION_MAP_PATH, data)
        if _conversation_owns_delivery_route(group_id, lane):
            replace_route_session(
                scene='group' if str(group_id or '').strip() else 'private',
                group_id=group_id,
                user_id=user_id,
                session_id=session_key,
                lane=lane,
                reset_reason=f'bound_session_{reason}',
            )
        _log('openclaw_unavailable_session_rebound', {
            'conversation_id': conversation_id,
            'previous_session_key': str(expected_session_key or '').strip(),
            'session_key': session_key,
            'reason': reason,
            'lane': str(lane or ''),
        })
        return session_key, True


def _pin_configured_group_session_model(
    session_key: str,
    group_id: str | None,
    lane: str = '',
    cfg: dict[str, Any] | None = None,
) -> bool:
    key = str(session_key or '').strip()
    gid = _canonical_group_id(group_id).strip()
    clean_lane = str(lane or '').strip()
    if not key or not gid or clean_lane in {'recharge', 'arsenal_catalog_update'}:
        return False
    backend_cfg = cfg if isinstance(cfg, dict) else _cfg()
    overrides = backend_cfg.get('group_session_model_overrides')
    if not isinstance(overrides, dict):
        return False
    override = overrides.get(gid)
    if not isinstance(override, dict):
        return False
    provider = str(override.get('provider') or '').strip()
    model = str(override.get('model') or '').strip()
    if not provider or not model:
        return False
    sessions = _read_json(OPENCLAW_QQMA_SESSIONS_PATH)
    entry = sessions.get(key) if isinstance(sessions.get(key), dict) else {'label': key}
    entry = dict(entry)
    entry['label'] = str(entry.get('label') or key)
    canonical = normalize_model_id(model, provider)
    entry['model'] = model
    entry['modelProvider'] = provider
    entry['modelOverride'] = canonical
    entry['providerOverride'] = provider
    entry['modelOverrideSource'] = 'user'
    entry['updatedAt'] = int(time.time() * 1000)
    sessions[key] = entry
    OPENCLAW_QQMA_SESSIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OPENCLAW_QQMA_SESSIONS_PATH.with_suffix(OPENCLAW_QQMA_SESSIONS_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps(sessions, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(OPENCLAW_QQMA_SESSIONS_PATH)
    _log('openclaw_group_session_model_pinned', {
        'group_id': gid,
        'session_key': key,
        'lane': clean_lane,
        'provider': provider,
        'model': model,
    })
    return True


def _reset_current_conversation(
    conversation_id: str,
    group_id: str | None,
    user_id: str | None,
    lane: str = '',
) -> dict[str, Any]:
    """Reset the current Gateway session without changing its conversation key."""
    session_key = _session_key_for_conversation(conversation_id, group_id, user_id, lane)
    try:
        reset_session(session_key, agent_id=get_active_chat_agent_id())
    except Exception as exc:
        _log('conversation_reset_failed', {
            'conversation_id': conversation_id,
            'session_key': session_key,
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:300],
        })
        return {
            'ok': False,
            'local_conversation_deleted': False,
            'remote_session_reset': False,
            'session_key': session_key,
            'error_type': exc.__class__.__name__,
        }

    deleted_conversation = False
    conv = _read_json(CONVERSATIONS_PATH)
    if conversation_id in conv:
        del conv[conversation_id]
        _write_json(CONVERSATIONS_PATH, conv)
        deleted_conversation = True
    return {
        'ok': True,
        'local_conversation_deleted': deleted_conversation,
        'remote_session_reset': True,
        'session_key': session_key,
    }


def maybe_handle_reset_command(content: str, group_id: str | None, user_id: str | None, actor_user_id: str | None) -> tuple[bool, str]:
    text = str(content or '').strip()
    if text not in {'重置本群上下文', '重置我的私聊上下文'}:
        return False, ''
    if str(actor_user_id or '') != '534612161':
        return True, '这个重置指令暂时只给主人开放喵。'
    conversation_id = build_conversation_id(group_id if text == '重置本群上下文' else '', user_id)
    _log('conversation_reset_requested', {'conversation_id': conversation_id, 'command': text})
    reset_state = _reset_current_conversation(
        conversation_id,
        group_id if text == '重置本群上下文' else '',
        user_id,
    )
    if not bool(reset_state.get('ok')):
        return True, '重置失败，当前会话未改动喵。'
    _log('conversation_reset_done', {
        'conversation_id': conversation_id,
        **reset_state,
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
    qqma_main_control_system_prompt()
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
    catalog_dispatch = str(payload.get('task_type') or '').strip() == 'arsenal_catalog_update_dispatch'
    facts: list[dict[str, Any]] = []
    for item in [*source_facts, *attachment_facts]:
        if not isinstance(item, dict) or not str(item.get('path') or '').strip():
            continue
        fact_type = str(item.get('type') or '').strip()
        if fact_type and fact_type != 'qq_chat_image_path':
            continue
        facts.append(item)
        if not catalog_dispatch and len(facts) >= QQMA_IMAGE_TOOL_SOURCE_LIMIT:
            break
    if catalog_dispatch:
        # The runner owns the visual contract: exactly its newest grid overlay
        # reaches the model, never the raw or clean evidence capture.
        return [item for item in facts if str(item.get('role') or '') == 'grid_cell_selection'][-1:]
    return facts


def _should_force_direct_image_read(payload: dict[str, Any]) -> bool:
    if str(payload.get('task_type') or '').strip() not in {'qqma_recharge_dispatch', 'arsenal_catalog_update_dispatch'}:
        return False
    return bool(payload.get('source_facts'))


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
    for item in image_facts[:QQMA_DIRECT_MODEL_IMAGE_ATTACHMENT_LIMIT]:
        path = Path(str(item.get('path') or '').strip())
        mime_type = str(item.get('mimeType') or item.get('mime_type') or _mime_for_image_path(path.name))
        try:
            image_bytes, attachment_mime, file_name = _model_direct_image_bytes(path, mime_type)
            content = base64.b64encode(image_bytes).decode('ascii')
        except Exception as exc:
            _log('image_direct_attachment_read_failed', {'path_name': path.name[:120], 'error_type': exc.__class__.__name__})
            continue
        attachments.append({
            'type': 'image',
            'mimeType': attachment_mime,
            'fileName': file_name,
            'content': content,
        })
    return attachments


def _model_direct_image_bytes(path: Path, mime_type: str) -> tuple[bytes, str, str]:
    raw = path.read_bytes()
    if len(raw) <= _DIRECT_IMAGE_INLINE_MAX_BYTES:
        return raw, mime_type, path.name
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as image:
            rgb = image.convert('RGB')
            best: bytes | None = None
            for quality in (85, 80, 75, 70):
                buffer = io.BytesIO()
                rgb.save(buffer, format='JPEG', quality=quality, optimize=True)
                candidate = buffer.getvalue()
                if best is None or len(candidate) < len(best):
                    best = candidate
                if len(candidate) <= _DIRECT_IMAGE_INLINE_MAX_BYTES:
                    return candidate, 'image/jpeg', f'{path.stem}.inline.jpg'
            if best:
                return best, 'image/jpeg', f'{path.stem}.inline.jpg'
    except Exception as exc:
        _log('image_direct_attachment_compress_failed', {'path_name': path.name[:120], 'error_type': exc.__class__.__name__})
    return raw, mime_type, path.name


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
        if mode == 'qqma_main_control_runner_vision_v1':
            return QQMA_RECHARGE_MAIN_CONTROL_SYSTEM_PROMPT
        return QQMA_RECHARGE_RUNNER_SYSTEM_PROMPT
    if task_type == 'arsenal_catalog_update_dispatch':
        shop_category_contract = 'Arsenal action contract: every arsenal_catalog_action variant requires a non-empty reason explaining current screenshot evidence. Follow each tool variant schema for its fields; coordinate_click is for non-product controls including the model-selected rail, open_product_detail is the only shop product-card action, and neither declares an inventory. scroll_store preserves the model-selected nonzero integer wheel_delta within [-1800,1800]. page_type is the actual QQMA page class classified from the newest image; waiting_for_judgment is backend-only and must not be sent. Backend binds the latest capture/grid, maintains its private ledger and owns canonical scan order.'
        return (
            'Arsenal catalog update loop only. The single attached newest same-frame grid image is the only visual input: read visible product text, quantities, page state, and coordinates from it. Call tools directly. '
            'Allowed tool: arsenal_catalog_action. recording_product is an action inside that tool, never a top-level tool. '
            'Follow the task/tool-result Click recovery contract: a missed click or nonterminal backend rejection does not end the task; try a different safe strategy in this same turn. '
            'Use arsenal_catalog_action for coordinate_click, open_product_detail, scroll_store, category_complete, category_unavailable, recording_product, waiting, logout_account, and abort_scan; movement actions expose no routing or frame fields, and all calls remain inside this one continuous turn. Tool-result text intentionally omits page_type: classify only the attached newest image; waiting observes loading/blank transitions or refreshes a frame required by rejection recovery, without clicking. '
            'On each shop frame inspect every USD card. Skip catalog-known or already recorded products; open unknown products with open_product_detail and record their details. Its schema owns same-card title, price and coordinate binding, including clipped cards. The backend independently maintains and audits its private OCR ledger from screenshots. QQMA never submits an inventory or waits for ledger registration before scrolling. coordinate_click cannot open products. Family facts remain inside recording_product; follow its recording schema for family collection. Closing X and clicking family controls use the same ordinary coordinate_click fields, never product facts or family direction. '
            'For catalog-listed products already represented in canonical scan state, the backend skips opening detail, except 当红爆款的优选礼包、独家特供、必备礼包：these three require an actual detail open and recording on every run. '
            'Every action reason must state the visible evidence and intended outcome. Follow the tool schema grid_cell grounding contract for each current-frame control; it is the sole coordinate-reading rule. A reason is not a substitute for recording_product. '
            f'{shop_category_contract} '
            'Follow the task-provided target category order starting with 活动优惠, but a pending target is not proof that its rail exists. Confirm the orange-selected rail icon and central category title using icon semantics. If dynamic 活动优惠 has no parachute-box icon and another central title is visible, use category_unavailable with both same-frame facts; never click or bind a substitute category. Otherwise scan forward with wheel_delta=-1800 after checking current USD cards. Use small negative steps to reveal clipped prices or small positive steps (e.g. +240) to recover titles clipped above, then re-read that frame. Reverse recovery remains available while the ledger is unresolved. A newly visible bottom heading outside this category is its boundary; product-card titles never count. Follow category_complete schema for actual boundary evidence; after reverse recovery resume forward scanning. Required products recorded or an empty ledger does not establish an end, and a clipped last card means further scanning is needed. '
            'Record pre-shop USD popup details before closing; follow the task popup refusal contract. After all target categories are complete, return using coordinate_click on the newest-frame visible exit control; only call logout_account after garage/login is visible. '
            'Use the scan contract only; enumerate visible catalog items, not single-product order search.'
        )
    # QQAgent's session mirror is the only QQ outbound owner. Never opt this
    # internal gateway turn into OpenClaw's generic message-tool delivery path;
    # that path also exposes Control UI capability recommendations (ClawHub),
    # which are not a QQMA capability.
    return ''


def _join_request_review_context_lines(payload: dict) -> list[str]:
    review_payload = payload.get('join_request_review_payload') if isinstance(payload.get('join_request_review_payload'), dict) else {}
    if not review_payload:
        return []
    return [
        '【入群审核上下文】',
        json.dumps(review_payload, ensure_ascii=False, indent=2, sort_keys=True)[:5000],
    ]


def _arsenal_qqa_tool_context_lines(payload: dict) -> list[str]:
    tool_ctx = payload.get('arsenal_qqa_tool') if isinstance(payload.get('arsenal_qqa_tool'), dict) else {}
    mode = str(tool_ctx.get('mode') or '').strip()
    if not tool_ctx:
        return []
    if mode == 'activation_guidance':
        return [
            '【铁血军火库路由上下文】',
            'mode: activation_guidance',
            '规则: 当前消息只有泛代充/充值/购买意图，没有明确匹配到在售商品名。只提示用户发送“军火库”激活 QQA 标准代充流程。',
            '禁止: 不得调用 qqma_recharge_action，不得调用商品购买工具，不得让用户直接回复商品名，不得手写商品或价格。',
            '边界: 群聊只引导私聊发送“军火库”；付款、登录邮箱、密码、下单细节不得在群里收集。',
        ]
    if mode != 'explicit_product_selection' or not bool(tool_ctx.get('enabled', False)):
        return []
    return [
        '【铁血军火库工具上下文】',
        'tool_intent: explicit_arsenal_product_selection',
        f"tool_script: {str(tool_ctx.get('tool_script') or '/home/leon/OpenClawWorkspaces/QQAgent/scripts/qqma_qqa_tool.py')}",
        f"recommended_command: {str(tool_ctx.get('recommended_command') or '')}",
        f"matched_product_names: {json.dumps(tool_ctx.get('matched_product_names') or [], ensure_ascii=False)}",
        f"scene: {str(tool_ctx.get('scene') or '')}",
        f"user_id: {str(tool_ctx.get('user_id') or '')}",
        f"group_id: {str(tool_ctx.get('group_id') or '')}",
        f"message_id: {str(tool_ctx.get('message_id') or '')}",
        '规则: 当前私聊消息明确匹配到在售商品名。必须调用上述 QQA 本地工具，把当前商品原文交给军火库私聊购买状态机并拉起对应商品选择页。',
        '调用方式: 用工具执行该脚本，stdin JSON 至少包含 content=recommended_command、scene=private、user_id、message_id；脚本 handled=true 且 reply 非空时，把脚本 reply 作为最终回复主体。',
        '禁止: 不得调用 qqma_recharge_action；该 action 只属于已付款订单后的执行 runner。不得手写确认页、价格或口头宣称已经切换商品。',
    ]


def _reply_strategy_prompt_lines(payload: dict) -> list[str]:
    task_type = str(payload.get('task_type') or '').strip()
    reply_delivery = payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {}
    group_obj = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    group_id = _canonical_group_id(group_obj.get('group_id') or speaker.get('group_id') or '')
    is_topic_tick = task_type == 'group_proactive_topic'
    is_direct_group_mention = bool(group_id and reply_delivery.get('direct_bot_mention'))
    is_private_direct = bool(str(speaker.get('user_id') or '').strip() and not group_id)
    if not (is_topic_tick or is_direct_group_mention or is_private_direct):
        return []

    batch_id = str(payload.get('batch_id') or '').strip()
    message_id = str(payload.get('message_id') or '').strip()
    batch_message_ids = [str(value).strip() for value in (payload.get('batch_message_ids') or []) if str(value).strip()]
    current = str(payload.get('current_user_message') or payload.get('content') or '').strip()
    if is_topic_tick and batch_id:
        roll_key_source, roll_key = 'batch_id', batch_id
    elif message_id:
        roll_key_source, roll_key = 'message_id', message_id
    elif batch_message_ids:
        roll_key_source, roll_key = 'batch_message_ids', '|'.join(batch_message_ids)
    else:
        roll_key_source = 'content_fallback'
        roll_key = hashlib.sha256(current.encode()).hexdigest()
    roll_hex = hashlib.sha256(
        f'{QQMA_REPLY_MODE_ROLL_SALT}|{task_type}|{group_id}|{roll_key}'.encode()
    ).hexdigest()[:13]
    reply_mode_roll = int(roll_hex, 16) / float((16 ** 13) - 1)
    reply_mode = 'text' if reply_mode_roll > QQMA_REPLY_MODE_THRESHOLD else 'voice'
    payload['_reply_strategy'] = {
        'general_reply_mode_roll': round(reply_mode_roll, 6),
        'threshold': QQMA_REPLY_MODE_THRESHOLD,
        'reply_mode': reply_mode,
        'roll_key_source': roll_key_source,
        'independent_from_topic_reply_roll': True,
    }
    return [
        '【本轮回复策略】',
        f'roll={reply_mode_roll:.6f}；>0.2文本，≤0.2用Alyx语音技能；仅实际回复，NO_REPLY/POKE不变。',
    ]


def _message_text_for_payload(payload: dict) -> str:
    current = str(payload.get('current_user_message', '') or '').strip()
    if current:
        base = current
    else:
        base = str(payload.get('user_input_with_ids', '') or payload.get('user_input_with_user_id', '') or payload.get('content', '') or '')

    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    quoted = payload.get('quoted_context') if isinstance(payload.get('quoted_context'), dict) else {}
    quoted_text = str(quoted.get('text') or payload.get('quoted_context_text') or '').strip()
    quoted_author = str(quoted.get('author') or quoted.get('sender') or quoted.get('nickname') or quoted.get('user_id') or '').strip()
    quoted_present = bool(quoted.get('present')) or bool(quoted_text)

    proactive_task = str(payload.get('task_type') or '').strip() in {'group_proactive_topic', 'group_user_followup'}
    if proactive_task and not (isinstance(speaker, dict) and str(speaker.get('user_id') or '').strip()):
        plan = PromptPlan(scene='group_tick')
        plan.add('tick_contract', [
            '【QQA主动协作任务】',
            f"task_type: {str(payload.get('task_type') or '')}",
        ], source='proactive_payload', priority=10)
        plan.add('reply_strategy', _reply_strategy_prompt_lines(payload), source='stable_turn_reply_modality_roll', priority=15, selected_reason='proactive_topic_tick_reply_mode')
        plan.add('group_moderation', _group_moderation_context_lines(payload), source='shared_group_moderation_contract', priority=20, selected_reason='tick_requires_moderation')
        plan.add('tick_memory', _qqma_tick_memory_v2_context_lines(payload, current_text=base), source='MemoryService.assemble_tick_prompt', priority=30, selected_reason='tick_group_memory_required')
        plan.add('current_task', ['【当前任务消息】', base], source='payload.current_user_message', priority=90)
        payload['_prompt_plan'] = plan.audit()
        base = plan.render()
    elif isinstance(speaker, dict) and str(speaker.get('user_id') or '').strip():
        bind = speaker.get('wotb_binding') if isinstance(speaker.get('wotb_binding'), dict) else {}
        roles = speaker.get('roles') if isinstance(speaker.get('roles'), list) else []
        role_text = '/'.join([str(x) for x in roles if str(x).strip()][:3]) or 'normal'
        bind_text = '未绑定'
        if bind and str(bind.get('nickname') or '').strip():
            bind_text = f"{str(bind.get('nickname') or '')} / {str(bind.get('server') or '').upper()} / {str(bind.get('clan_tag') or '')}"
        group_id = _canonical_group_id(speaker.get('group_id') or '')
        is_group = bool(group_id)
        is_observed = str(payload.get('task_type') or '').strip() == 'observed_group_chat'
        plan = PromptPlan(scene='group_chat' if is_group else 'private_chat')
        if is_group:
            plan.add('group_moderation', _group_moderation_context_lines(payload), source='shared_group_moderation_contract', priority=10, selected_reason='group_scene_requires_moderation')
        plan.add('reply_strategy', _reply_strategy_prompt_lines(payload), source='stable_turn_reply_modality_roll', priority=15, selected_reason='direct_bot_mention_reply_mode')
        plan.add('memory_l1_l2_l3', _qqma_memory_v2_context_lines(payload, current_text=base), source='MemoryService.assemble_front_prompt', priority=20, selected_reason='direct_user_memory_channel_required')
        plan.add('alyx_presence', _alyx_presence_prompt_lines(payload, current_text=base), source='alyx_wardrobe+possible_scene', priority=25, selected_reason='outfit_and_scene_continuity_required')
        plan.add('observed_context', _observed_group_chat_context_lines(payload), source='payload.observed_group_chat', priority=30)
        plan.add('mentioned_users', _mentioned_user_context_lines(payload), source='payload.mentioned_users', priority=40)
        if quoted_present:
            quote_lines = ['【被引用内容】']
            if quoted_author:
                quote_lines.append(f'发送人: {quoted_author}')
            else:
                quote_lines.append('发送人: 未知')
            if quoted.get('quoted_message_id'):
                quote_lines.append(f'message_id: {str(quoted.get("quoted_message_id") or "")}')
            if quoted.get('user_id'):
                quote_lines.append(f'user_id: {str(quoted.get("user_id") or "")}')
            if quoted.get('image_count'):
                quote_lines.append(f'图片数: {int(quoted.get("image_count") or 0)}')
            if quoted_text:
                quote_lines.append(f'内容: {quoted_text}')
            plan.add('quoted_context', quote_lines, source='payload.quoted_context', priority=50, selected_reason='quoted_context_present')
        speaker_fields = [f"uid={str(speaker.get('user_id') or '')}"]
        if is_group:
            speaker_fields.append(f"gid={group_id}")
            for label, value in (
                ('card', speaker.get('card')),
                ('title', speaker.get('title') or speaker.get('special_title')),
                ('grole', speaker.get('group_role')),
            ):
                if str(value or '').strip():
                    speaker_fields.append(f'{label}={str(value).strip()}')
        if str(speaker.get('nickname') or '').strip():
            speaker_fields.append(f"qq={str(speaker.get('nickname') or '').strip()}")
        speaker_fields.extend([f"wotb={bind_text}", f"role={role_text}"])
        speaker_lines = ['【当前发言人】' + ';'.join(speaker_fields)]
        plan.add('speaker_identity', speaker_lines, source='payload.current_speaker', priority=60)
        plan.add('relationship', _user_profile_and_affinity_prompt_lines(payload, current_text=base), source='payload.user_profile_context.affinity', priority=65)
        plan.add('join_review', _join_request_review_context_lines(payload), source='payload.join_request_review_payload', priority=70)
        plan.add('arsenal_tool', _arsenal_qqa_tool_context_lines(payload), source='payload.arsenal_qqa_tool', priority=72)
        meme_context = str(payload.get('meme_learning_prompt_context') or '').strip()
        if meme_context:
            plan.add('meme_learning', meme_context.splitlines(), source='meme_learning.promoted_context', priority=74, selected_reason='single_thresholded_injection')
        plan.add('memory_build', _memory_build_evidence_contract_lines(payload), source='memory_build_evidence_contract', priority=75)
        plan.add('current_message', ['【当前用户消息】', base], source='payload.current_user_message', priority=90)
        payload['_prompt_plan'] = plan.audit()
        base = plan.render()

    return base


def _memory_prompt_audit(message_text: str, payload: dict[str, Any]) -> dict[str, Any]:
    text = str(message_text or '')
    context_text = text.split('【当前用户消息】', 1)[0] if '【当前用户消息】' in text else text
    retired_markers = (
        '【记忆包】',
        'short_term.user_recent_context:',
        'short_term.group_recent_context:',
        'short_term.group_topic_chain:',
        'mid_term.topic_memory:',
        'long_term.profile:',
        'long_term.relevant_profile:',
    )
    marker_counts = {marker: context_text.count(marker) for marker in retired_markers}
    front_markers = ('【临时记忆】', '【稳定记忆】', '【长期记忆】')
    front_marker_counts = {marker: context_text.count(marker) for marker in front_markers}
    query_plan = payload.get('_qqma_memory_v2_query_plan') if isinstance(payload.get('_qqma_memory_v2_query_plan'), dict) else {}
    llm_rewrite = query_plan.get('llm_query_rewrite') if isinstance(query_plan.get('llm_query_rewrite'), dict) else {}
    audit = {
        'owner': 'retired_memory_prompt_contract',
        'memory_prompt_retired': True,
        'memory_prompt_v2_owner': 'MemoryService',
        'memory_prompt_v2_active': all(count == 1 for count in front_marker_counts.values()),
        'front_marker_counts': front_marker_counts,
        'has_retired_memory_prompt_artifacts': any(count > 0 for count in marker_counts.values()),
        'retired_memory_prompt_artifact_count': sum(marker_counts.values()),
        'retired_marker_counts': marker_counts,
    }
    if query_plan:
        audit['rewrite_backend'] = str(query_plan.get('rewrite_backend') or '')
        audit['llm_query_rewrite'] = {
            'enabled': bool(llm_rewrite.get('enabled', False)),
            'ok': llm_rewrite.get('ok') if llm_rewrite.get('ok') is None else bool(llm_rewrite.get('ok')),
            'model': str(llm_rewrite.get('model') or ''),
            'error_type': str(llm_rewrite.get('error_type') or '')[:80],
            'terms_added': int(llm_rewrite.get('terms_added') or 0),
        }
        audit['subject_identity_rewrite'] = bool(query_plan.get('subject_identity_rewrite'))
        audit['addressed_agent_identity_rewrite'] = bool(query_plan.get('addressed_agent_identity_rewrite'))
        audit['subject_user_ids'] = [str(item)[:32] for item in (query_plan.get('subject_user_ids') or [])[:6]]
    sections = payload.get('_qqma_memory_v2_sections') if isinstance(payload.get('_qqma_memory_v2_sections'), dict) else {}
    if sections:
        audit['memory_sections'] = sections
    return audit


def _prompt_block_text(message_text: str, heading: str) -> str:
    marker = f'【{heading}】'
    text = str(message_text or '')
    if marker not in text:
        return ''
    tail = text.split(marker, 1)[1]
    return tail.split('\n【', 1)[0].strip()


def _prompt_current_user_message(message_text: str) -> str:
    return _prompt_block_text(message_text, '当前用户消息')


def _latency_category_for_payload(payload: dict[str, Any]) -> str:
    explicit = str(payload.get('_latency_category') or '').strip().lower()
    if explicit in {'casual', 'memory', 'group', 'tool'}:
        return explicit
    task_type = str(payload.get('task_type') or 'chat').strip()
    current = str(payload.get('current_user_message') or payload.get('content') or '').strip()
    if task_type not in {'chat', 'chat_long', 'observed_group_chat', 'newcomer_group_chat'} or payload.get('source_facts'):
        return 'tool'
    if re.search(r'(还记得|记不记得|之前|上次|以前|我说过|你说过|记忆|回忆)', current):
        return 'memory'
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    group_obj = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    if _canonical_group_id(speaker.get('group_id') or group_obj.get('group_id') or ''):
        return 'group'
    return 'casual'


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


def _agent_id_for_payload(payload: dict[str, Any]) -> str:
    if str(payload.get('task_type', '') or '') not in {'qqma_recharge_dispatch', 'arsenal_catalog_update_dispatch'}:
        return ''
    # Both direct lanes are explicitly owned by QQManagerAgent, including the
    # autonomous recharge monitor, so tool/plugin injection uses one identity.
    return 'qqmanageragent'


def _bounded_idempotency_key(value: Any) -> str:
    raw = str(value or '').strip()
    if not raw:
        return ''
    return re.sub(r'[^A-Za-z0-9._:-]', '-', raw)[:160].strip('-')


def _openclaw_identity_for_payload(payload: dict[str, Any]) -> dict[str, str]:
    """Translate a trusted QQA ingress identity into OpenClaw agent fields."""

    ingress = payload.get('_openclaw_ingress')
    if not isinstance(ingress, dict) or not bool(ingress.get('user_trigger')):
        return {}
    group_id = str((payload.get('group') or {}).get('group_id') or ingress.get('group_id') or '').strip()
    user_id = str((payload.get('user') or {}).get('user_id') or ingress.get('user_id') or '').strip()
    chat_type = 'group' if group_id else 'direct'
    peer_id = group_id or user_id
    if not peer_id or not user_id:
        return {}
    identity = {
        # QQA reaches the generic Agent RPC as an interactive client, which
        # OpenClaw models as its built-in webchat surface. The original QQ
        # provider and direct/group scope remain explicit in the session key
        # and source metadata below.
        'channel': 'webchat',
        'source_channel': 'qqbot',
        'source_transport': str(ingress.get('transport') or '').strip().lower(),
        'chat_type': chat_type,
        'to': peer_id,
        'peer_id': peer_id,
        'sender_id': user_id,
    }
    # Preserve QQBot account ownership as source metadata. It must not be sent
    # as webchat.accountId because that belongs to a different provider scope.
    transport = str(ingress.get('transport') or '').strip().lower()
    account_id = str(ingress.get('account_id') or '').strip() if transport == 'qqbot' else ''
    if account_id:
        identity['source_account_id'] = account_id
    if group_id:
        identity['group_id'] = group_id
    return identity


def _build_worker_request(payload: dict, timeout_seconds: int, session_key: str, system_presence_enabled: bool, system_presence_reason: str, cfg: dict) -> dict[str, Any]:
    initial_image_facts = _image_facts_for_payload(payload)
    direct_image_read = bool(initial_image_facts) and (
        str(payload.get('task_type', '') or '') in {'qqma_recharge_dispatch', 'arsenal_catalog_update_dispatch'}
        or _session_uses_direct_image_model(session_key)
        or _should_force_direct_image_read(payload)
    )
    prompt_payload = _direct_image_payload(payload) if direct_image_read else payload
    if str(prompt_payload.get('task_type', '') or '') in {'qqma_recharge_dispatch', 'arsenal_catalog_update_dispatch'}:
        message_text = str(prompt_payload.get('current_user_message') or prompt_payload.get('content') or '')
    else:
        message_text = _message_text_for_payload(prompt_payload)
    image_facts = _image_facts_for_payload(prompt_payload)
    memory_prompt_audit = _memory_prompt_audit(message_text, prompt_payload)
    req: dict[str, Any] = {
        'request_id': f"qqagent-{int(time.time() * 1000)}",
        'method': 'agent',
        'session_key': session_key,
        'message': message_text,
        'content': message_text,
        'task_type': str(payload.get('task_type', '') or 'chat'),
        'knowledge_context': payload.get('knowledge_context') if isinstance(payload.get('knowledge_context'), list) else [],
        'source_facts': image_facts if str(prompt_payload.get('task_type') or '').strip() == 'arsenal_catalog_update_dispatch' else (prompt_payload.get('source_facts') if isinstance(prompt_payload.get('source_facts'), list) else []),
        'timeout_seconds': int(cfg.get('timeout_seconds', timeout_seconds) or timeout_seconds),
        'system_presence_enabled': system_presence_enabled,
        'system_presence_reason': system_presence_reason,
        'skip_session_precheck_if_recent': bool(cfg.get('skip_session_precheck_if_recent', True)),
        'session_precheck_ttl_seconds': int(cfg.get('session_precheck_ttl_seconds', 60) or 60),
        'memory_prompt_audit': memory_prompt_audit,
        'prompt_plan_audit': prompt_payload.get('_prompt_plan') if isinstance(prompt_payload.get('_prompt_plan'), dict) else {},
        'trace_id': str(prompt_payload.get('_trace_id') or payload.get('_trace_id') or ''),
        'latency_category': _latency_category_for_payload(prompt_payload),
    }
    openclaw_identity = _openclaw_identity_for_payload(payload)
    if openclaw_identity:
        req['openclaw_identity'] = openclaw_identity
    explicit_idempotency_key = _bounded_idempotency_key(payload.get('idempotency_key'))
    if explicit_idempotency_key:
        req['idempotency_key'] = explicit_idempotency_key
    requested_model = str(payload.get('model') or '').strip()
    if requested_model:
        req['model'] = requested_model
    extra_system_prompt = _extra_system_prompt_for_payload(prompt_payload)
    if extra_system_prompt:
        req['extra_system_prompt'] = extra_system_prompt
    agent_id = _agent_id_for_payload(payload)
    if agent_id:
        req['agent_id'] = agent_id
    req['current_speaker'] = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    req['user_profile_context'] = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    req['cat_feeding_inventory'] = payload.get('cat_feeding_inventory') if isinstance(payload.get('cat_feeding_inventory'), dict) else {}
    req['qqma_access_context'] = payload.get('qqma_access_context') if isinstance(payload.get('qqma_access_context'), dict) else {}
    quoted_context = payload.get('quoted_context')
    if isinstance(quoted_context, dict) and quoted_context.get('present'):
        req['quoted_context'] = quoted_context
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
    headers = {'Content-Type': 'application/json; charset=utf-8'}
    trace_id = str(request_payload.get('trace_id') or '').strip()
    if trace_id:
        headers['X-QQAgent-Trace-Id'] = trace_id[:120]
    req = urllib.request.Request(url, data=body, headers=headers, method='POST')
    request_timeout_seconds = int(request_payload.get('timeout_seconds', 0) or 0) + 10
    with urllib.request.urlopen(req, timeout=request_timeout_seconds) as resp:
        payload = json.loads(resp.read().decode('utf-8'))
    if not payload.get('ok'):
        error_type = str(payload.get('error_type', '') or '')
        error_message = str(payload.get('error_message', 'persistent_worker_server_failed'))[:300]
        error = RuntimeError(error_message)
        setattr(error, 'error_type', error_type or 'upstream_unavailable')
        setattr(error, 'error_message', error_message)
        raise error
    return payload


def generate_reply_via_persistent_session(payload: dict, timeout_seconds: int) -> dict:
    global _CONSECUTIVE_WORKER_FAILURES
    started = time.time()
    ingress_started_at = float(payload.get('_ingress_started_at') or 0.0)
    inbound_message_id = str(payload.get('message_id') or payload.get('inbound_message_id') or '')

    def _perf(stage: str, stage_started: float, **extra: Any) -> None:
        marker = {
            'stage': stage,
            'message_id': inbound_message_id,
            'duration_ms': round((time.perf_counter() - stage_started) * 1000, 3),
        }
        if ingress_started_at > 0:
            marker['elapsed_ms'] = int((time.time() - ingress_started_at) * 1000)
        marker.update(extra)
        _log('perf_marker', marker)

    _log('persistent_attempted', {'timeout_seconds': timeout_seconds})
    if ingress_started_at > 0:
        _log('perf_marker', {'stage': 'persistent_start', 'message_id': inbound_message_id, 'elapsed_ms': int((time.time() - ingress_started_at) * 1000)})
    lane = _conversation_lane_for_payload(payload)
    group_id = (payload.get('group') or {}).get('group_id')
    user_id = (payload.get('user') or {}).get('user_id')
    conversation_id = build_conversation_id(group_id, user_id, lane)
    cfg = _cfg()
    session_key = active_agent_session_key('main')
    used_custom = False
    session_key_override = str(payload.get('persistent_session_key') or '').strip()
    if session_key_override:
        session_key = session_key_override
        used_custom = True
        _log('openclaw_session_key_overridden', {'conversation_id': conversation_id, 'session_key': session_key})
    elif bool(cfg.get('per_conversation_session', False)) or bool(lane):
        try:
            session_key = _session_key_for_conversation(conversation_id, group_id, user_id, lane)
            used_custom = True
            _log('openclaw_custom_session_supported', {'conversation_id': conversation_id, 'session_key': session_key, 'lane': lane})
        except Exception as exc:
            _log('openclaw_session_key_failed', {'conversation_id': conversation_id, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:300]})
    _pin_configured_group_session_model(session_key, group_id, lane, cfg)
    system_presence_cfg = cfg.get('system_presence', {}) or {}
    failure_threshold = int(system_presence_cfg.get('failure_threshold', 2) or 2)
    system_presence_enabled = bool(system_presence_cfg.get('enabled', False)) or bool(payload.get('debug_health_check', False)) or (_CONSECUTIVE_WORKER_FAILURES >= failure_threshold)
    system_presence_reason = 'enabled_by_config' if bool(system_presence_cfg.get('enabled', False)) else ('debug_health_check' if bool(payload.get('debug_health_check', False)) else ('failure_threshold_reached' if _CONSECUTIVE_WORKER_FAILURES >= failure_threshold else 'disabled_for_normal_request'))
    worker_mode = str(cfg.get('worker_mode', 'subprocess') or 'subprocess').strip().lower()
    worker_url = str(cfg.get('worker_url', 'http://127.0.0.1:18916') or 'http://127.0.0.1:18916').strip()
    allow_server_fallback = bool(cfg.get('fallback_to_subprocess_worker', False)) and not bool(
        payload.get('disable_subprocess_worker_fallback', False)
    )
    retry_on_transient = bool(cfg.get('retry_on_transient_error', True))
    transient_retry_count = int(cfg.get('transient_retry_count', 1) or 1)
    retry_delay_ms = int(cfg.get('retry_delay_ms', 300) or 300)
    if str(group_id or '').strip() and not bool(payload.get('disable_route_polling', False)):
        # Start durable observation before asking Gateway for a submit receipt.
        # A submit RPC timeout is ambiguous: the run can still complete in the
        # bound QQMA session, and must then be forwarded by the mirror.
        ensure_bound_group_session_observed(
            group_id=str(group_id),
            session_id=session_key,
            lane=lane,
        )
        _log('group_session_observation_armed_before_submit', {
            'conversation_id': conversation_id,
            'session_key': session_key,
            'group_id': str(group_id),
            'lane': lane,
        })
    req = _build_worker_request(payload, timeout_seconds, session_key, system_presence_enabled, system_presence_reason, cfg)
    req['submit_only'] = bool(payload.get('persistent_submit_only', True))
    req['inbound_message_id'] = inbound_message_id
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
                original_transient, _ = _is_transient_connection_error(exc)
                explicit_error_type = _explicit_error_type(exc)
                # A server-declared non-transport error is already terminal;
                # do not even probe health before returning it to the model
                # backend. Transport/upstream errors retain health-based
                # classification and recovery below.
                health = (
                    {}
                    if explicit_error_type and explicit_error_type not in _TRANSIENT_ERROR_TYPES
                    else _probe_worker_health(worker_url, timeout_seconds=5)
                )
                if explicit_error_type:
                    error_type = explicit_error_type
                elif not bool(health.get('reachable')):
                    error_type = 'transport_error'
                elif not bool(health.get('gateway_client_ready')):
                    error_type = 'upstream_unavailable'
                else:
                    error_type = _classify_persistent_error(exc)
                if error_type in {'transport', 'connection'}:
                    error_type = 'transport_error'
                _log('worker_server_failed', {
                    'request_id': str(request_payload.get('request_id', '') or ''),
                    'conversation_id': conversation_id,
                    'worker_url': worker_url,
                    'session_key': request_payload.get('session_key', ''),
                    'error_type': error_type,
                    'error_category': 'transport' if error_type == 'transport_error' else ('upstream_unavailable' if error_type == 'upstream_unavailable' else _classify_persistent_error(exc)),
                    'error_message': str(getattr(exc, 'error_message', '') or str(exc))[:300],
                    'worker_health': health,
                    'fallback_to_subprocess_worker_enabled': allow_server_fallback,
                })
                if explicit_error_type and explicit_error_type not in _TRANSIENT_ERROR_TYPES:
                    # Server-declared contract/business/validation failures are
                    # terminal model-backend results, even when their message
                    # happens to contain transport-looking text such as
                    # ECONNREFUSED. Never hide them behind subprocess fallback
                    # or any of the connection-recovery paths below.
                    setattr(exc, 'error_type', explicit_error_type)
                    setattr(exc, 'error_message', str(getattr(exc, 'error_message', '') or str(exc))[:300])
                    raise
                if not allow_server_fallback:
                    if not explicit_error_type:
                        setattr(exc, '_qqagent_derived_error_type', True)
                    if original_transient:
                        setattr(exc, '_qqagent_original_transient_connection_error', True)
                    setattr(exc, 'error_type', error_type)
                    setattr(exc, 'error_message', str(getattr(exc, 'error_message', '') or str(exc))[:300])
                    raise
                _log('fallback_to_subprocess_worker', {'conversation_id': conversation_id, 'worker_url': worker_url, 'session_key': request_payload.get('session_key', ''), 'fallback_to_cli': False})
                return _run_subprocess_worker(request_payload), True
        return _run_subprocess_worker(request_payload), False

    def _run_with_unavailable_session_rebind(
        request_payload: dict[str, Any],
    ) -> tuple[dict[str, Any], bool, dict[str, Any]]:
        nonlocal session_key
        try:
            parsed_result, fell_back = _run(request_payload)
            return parsed_result, fell_back, request_payload
        except Exception as first_exc:
            explicit_error_type = _explicit_error_type(first_exc)
            if explicit_error_type and explicit_error_type not in _TRANSIENT_ERROR_TYPES:
                raise
            unavailable, unavailable_reason = _is_unavailable_bound_session_error(first_exc)
            # A failed health probe can annotate an archived/missing bound
            # session as transport_error. Prefer the explicit session text in
            # that narrow derived case, while preserving the no-rebind rule
            # for genuine server-declared transport errors.
            derived_transient = bool(getattr(first_exc, '_qqagent_derived_error_type', False))
            original_transient = bool(getattr(first_exc, '_qqagent_original_transient_connection_error', False))
            first_transient, _ = _is_transient_connection_error(first_exc)
            if first_transient and not (unavailable and derived_transient and not original_transient):
                raise
            if not unavailable or not used_custom or bool(session_key_override):
                raise
            previous_session_key = session_key
            replacement_key, replaced = _replace_unavailable_conversation_session(
                conversation_id,
                group_id,
                user_id,
                lane,
                previous_session_key,
                unavailable_reason,
            )
            session_key = replacement_key
            retry_payload = dict(request_payload)
            retry_payload['session_key'] = replacement_key
            _pin_configured_group_session_model(replacement_key, group_id, lane, cfg)
            _log('openclaw_unavailable_session_retry_started', {
                'request_id': str(request_payload.get('request_id') or ''),
                'conversation_id': conversation_id,
                'previous_session_key': previous_session_key,
                'session_key': replacement_key,
                'reason': unavailable_reason,
                'mapping_replaced': replaced,
            })
            try:
                parsed_result, fell_back = _run(retry_payload)
            except Exception as retry_exc:
                _log('openclaw_unavailable_session_retry_failed', {
                    'request_id': str(request_payload.get('request_id') or ''),
                    'conversation_id': conversation_id,
                    'previous_session_key': previous_session_key,
                    'session_key': replacement_key,
                    'reason': unavailable_reason,
                    'error_type': retry_exc.__class__.__name__,
                    'error_message': str(retry_exc)[:300],
                })
                raise retry_exc from first_exc
            _log('openclaw_unavailable_session_retry_succeeded', {
                'request_id': str(request_payload.get('request_id') or ''),
                'conversation_id': conversation_id,
                'previous_session_key': previous_session_key,
                'session_key': replacement_key,
                'reason': unavailable_reason,
                'mapping_replaced': replaced,
            })
            return parsed_result, fell_back, retry_payload

    worker_http_started = time.perf_counter()
    try:
        parsed, fell_back_to_subprocess, req = _run_with_unavailable_session_rebind(req)
        _perf('worker_http_end', worker_http_started, run_id=str(parsed.get('run_id') or ''))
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
        transient_failure = transient
        if transient and retry_on_transient and worker_mode == 'server' and transient_retry_count > 0:
            _log('persistent_retry_started', {
                'request_id': str(req.get('request_id', '') or ''),
                'error_type': exc.__class__.__name__,
                'retry_count': transient_retry_count,
                'backend_used': 'persistent_worker_server',
                'fallback_to_cli': False,
            })
            _log('transient_error_retry_started', {'request_id': str(req.get('request_id', '') or ''), 'backend_used': 'persistent_worker_server'})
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

        if transient_failure and not retried_transient:
            _CONSECUTIVE_WORKER_FAILURES += 1
            error_type = (
                '' if bool(getattr(exc, '_qqagent_derived_error_type', False)) else _explicit_error_type(exc)
            ) or 'transport_error'
            setattr(exc, 'error_type', error_type)
            setattr(exc, 'error_message', str(getattr(exc, 'error_message', '') or str(exc))[:300])
            raise

        explicit_error_type = _explicit_error_type(exc)
        if (
            explicit_error_type
            and not bool(getattr(exc, '_qqagent_derived_error_type', False))
            and explicit_error_type not in _TRANSIENT_ERROR_TYPES
        ):
            _CONSECUTIVE_WORKER_FAILURES += 1
            setattr(exc, 'error_type', explicit_error_type)
            setattr(exc, 'error_message', str(getattr(exc, 'error_message', '') or str(exc))[:300])
            raise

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
                    fallback_req['session_key'] = active_agent_session_key('main')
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
        if str(payload.get('task_type') or '').strip() == 'arsenal_catalog_update_dispatch':
            try:
                from qq_agent_service.app import arsenal_session_lifecycle
                arsenal_session_lifecycle.mark_turn_submitted(
                    str(payload.get('run_id') or '').strip(),
                    run_id_for_turn,
                )
            except Exception as exc:
                # The turn is already accepted. Keep route observation alive so
                # recovery evidence is not lost, while the lifecycle lease stays
                # fail-closed for operator repair.
                _log('arsenal_session_lifecycle_turn_bind_failed', {
                    'session_key': session_key,
                    'run_id': run_id_for_turn,
                    'arsenal_run_id': str(payload.get('run_id') or '').strip(),
                    'error_type': exc.__class__.__name__,
                    'error_message': str(exc)[:240],
                })
        reply_delivery = payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {}
        if _requires_final_reply_only(payload):
            reply_delivery = dict(reply_delivery)
            reply_delivery['final_reply_only'] = True
        try:
            record_turn_started = time.perf_counter()
            record_turn(
                run_id=run_id_for_turn,
                session_id=session_key,
                scene='group' if str((payload.get('group') or {}).get('group_id') or '').strip() else 'private',
                group_id=(payload.get('group') or {}).get('group_id'),
                user_id=(payload.get('user') or {}).get('user_id'),
                inbound_message_id=str(payload.get('message_id') or payload.get('inbound_message_id') or ''),
                trace_id=str(payload.get('_trace_id') or req.get('trace_id') or ''),
                ingress_started_at=float(payload.get('_ingress_started_at') or 0.0),
                task_type=str(payload.get('task_type') or ''),
                lane=lane,
                billing_note=str(payload.get('billing_note') or ''),
                access_context=payload.get('qqma_access_context') if isinstance(payload.get('qqma_access_context'), dict) else {},
                reply_delivery=reply_delivery,
            )
            _perf('record_turn_end', record_turn_started, run_id=run_id_for_turn)
        except Exception as exc:
            if not bool(payload.get('disable_route_polling', False)):
                raise
            _log('qqma_turn_correlation_record_failed_nonfatal', {
                'conversation_id': conversation_id,
                'session_key': session_key,
                'run_id': run_id_for_turn,
                'task_type': str(payload.get('task_type') or ''),
                'reason': exc.__class__.__name__,
                'error': str(exc)[:300],
            })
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
            reply_delivery = payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {}
            freshness_ttl_seconds = int(reply_delivery.get('freshness_ttl_seconds') or 0) if isinstance(reply_delivery, dict) else 0
            freshness_timeout_ms = freshness_ttl_seconds * 1000 if freshness_ttl_seconds > 0 else (PROACTIVE_TOPIC_REPLY_TTL_MS if str(payload.get('task_type') or '').strip() == 'group_proactive_topic' else 0)
            route_timeout_ms = freshness_timeout_ms if freshness_timeout_ms > 0 else DEFAULT_PENDING_TIMEOUT_MS
            activate_route_started = time.perf_counter()
            activate_route_polling(
                scene='group' if str((payload.get('group') or {}).get('group_id') or '').strip() else 'private',
                group_id=(payload.get('group') or {}).get('group_id'),
                user_id=(payload.get('user') or {}).get('user_id'),
                session_id=session_key,
                lane=lane,
                run_id=run_id_for_turn,
                timeout_ms=route_timeout_ms if route_timeout_ms > 0 else DEFAULT_PENDING_TIMEOUT_MS,
            )
            _perf('activate_route_end', activate_route_started, run_id=run_id_for_turn)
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
    _enqueue_memory_build_from_metadata(metadata, payload, reply_text=reply)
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
        'metadata': {
            k: v for k, v in {
                'user_id': reply_user_id or None,
                'message_id': str(metadata.get('message_id') or '').strip() or None,
                'message_confidence': metadata.get('message_confidence') if isinstance(metadata.get('message_confidence'), dict) else None,
                'scene': metadata.get('scene') if isinstance(metadata.get('scene'), dict) else None,
                'reason': str(metadata.get('reason') or '').strip() or None,
                'affinity': affinity_meta if isinstance(affinity_meta, dict) else None,
                'item_changes': metadata.get('item_changes') if isinstance(metadata.get('item_changes'), list) else None,
                'moderation_actions': metadata.get('moderation_actions') if isinstance(metadata.get('moderation_actions'), list) else None,
                'memory_build_evidence': metadata.get('memory_build_evidence') if metadata.get('memory_build_evidence') else None,
                # Extended QQMA output contract: proposal only; persistence remains plugin-owned.
                'meme_learning': metadata.get('meme_learning') if isinstance(metadata.get('meme_learning'), dict) else None,
            }.items() if v is not None
        },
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
