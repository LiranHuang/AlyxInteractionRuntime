"""Memory plugin assembly for incoming conversation prompts."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable

from qq_agent_service.app.config_service import QQMA_MEMORY_MODEL_ID, active_agent_session_key
from plugins.memory.build_l3_user_profile import user_profile_path, user_profile_root
from plugins.memory.build_l1_packet import build_l1_packet, resolve_user_qq_nickname
from plugins.memory.forward_incident_index import is_forward_incident_history_query, recall_forward_incidents
from qq_agent_service.app.alyx_session_cli import OPENCLAW_BIN, assert_session_model, openclaw_cli_env, pin_session_model
from plugins.memory.recall_l2_memory import recall_l2_memory
from plugins.memory.recall_l3_user_profile import recall_l3_group_profile, recall_l3_user_profile

MAX_RECALL_QUERY_CHARS = 600
SYSTEM_MASTER_USER_ID = '534612161'
LLM_QUERY_REWRITE_MODEL = QQMA_MEMORY_MODEL_ID
LLM_QUERY_REWRITE_MODEL_PROVIDER = 'openai'
LLM_QUERY_REWRITE_SESSION_KEY = active_agent_session_key('qqma-memory-v2-l2-query-rewrite-gpt-5-4-mini')
LLM_QUERY_REWRITE_TIMEOUT_SECONDS = 30
LLM_QUERY_REWRITE_CACHE_TTL_SECONDS = 600
LLM_QUERY_REWRITE_CACHE_LIMIT = 128
_SELF_REFERENCE_TERMS = ('我', '自己', '本人', '俺')
_OWNER_REFERENCE_TERMS = ('主人', '老大', 'leon', 'leonyellow')
_ADDRESSED_AGENT_REFERENCE_TERMS = ('你', '妳', '宝宝', 'alyx', '@alyx', '猫娘')
_CONCEPT_CLUSTERS = {
    'time': {
        'seeds': ('明天', '今天', '后天', '周五', '周末', '截止'),
        'terms': ('时间', '日程', '安排', '节日', '假期', '工作日', '计划', '休息'),
    },
    'work': {
        'seeds': ('上班', '工作', '打工', '职业', '岗位', '专业', '班表', '排班', '值班', '什么班', '做什么', '干什么', '干啥', '从事'),
        'terms': (
            '上班', '工作', '职业', '岗位', '专业', '工资', '打工', '工作日', '班表',
            '休息', '学历', '背景', '硕士', '博士', '毕业', '论文', '学校', '大学',
            '公司', '实习',
        ),
    },
    # Memory markers request retrieval; they are not semantic retrieval terms.
    # Expanding "还记得" into broad taxonomy words pollutes both FTS and vector
    # ranking with unrelated identity/preferences.
    'memory': {
        'seeds': ('记得', '还记得', '记住', '忘了'),
        'terms': (),
    },
    'identity': {
        'seeds': ('我是谁', '我是什么人', '我的身份', '身份是什么', '你认识我', '认得我'),
        'terms': ('身份', '用户身份', '称呼', '昵称', 'qq号', '绑定名', '主人', 'system master', 'wotb'),
    },
    'age_identity': {
        'seeds': ('几岁', '多少岁', '年龄', '年纪', '岁数', '多大', '未成年', '成年', '中考', '高考'),
        'terms': ('年龄', '年纪', '岁数', '几岁', '多少岁', '自称年龄', '自称', '中考', '高考', '未成年', '成年', '身份'),
    },
    'height_identity': {
        'seeds': ('多高', '身高', '多少厘米', '几厘米'),
        'terms': ('身高', '多高', '厘米', 'cm', '自称身高', '身份'),
    },
    'rule': {
        'seeds': ('规则', '权限', '触发', '禁言', '主动回复', '管理'),
        'terms': ('规则', '权限', '触发', '主动回复', '管理', '边界'),
    },
}
_QUERY_EXPANSIONS = {
    seed: tuple(term for term in cluster['terms'] if term != seed)
    for cluster in _CONCEPT_CLUSTERS.values()
    for seed in cluster['seeds']
}
_PROFILE_EXPANSION_TRIGGERS = {
    '上班', '工作', '打工', '职业', '岗位', '专业', '学历', '背景', '班表', '工资',
    '身份', '用户身份', '称呼', '昵称', 'qq号', '绑定名', 'system master', 'wotb',
    '年龄', '年纪', '岁数', '几岁', '多少岁', '自称年龄', '中考', '高考', '未成年', '成年',
}
_PROFILE_TERM_HINTS = {
    '工作', '职业', '岗位', '专业', '学历', '背景', '硕士', '博士', '毕业', '学校',
    '大学', '公司', '实习', 'bosch', '博世', 'kit', '机械', '汽车', '机器人',
    '身份', '用户身份', '称呼', '昵称', 'qq号', '绑定名', 'leonyellow', 'system', 'master',
    'wotb', '绑定', '年龄', '年纪', '岁数', '几岁', '多少岁', '自称年龄', '自称', '中考', '高考', '未成年', '成年',
}
OLD_FRONT_MEMORY_TITLES = ('【临时记忆】', '【稳定记忆】', '【长期记忆】')
PROMPT_MEMORY_MIN_SCORE = 0.40
L2_RECALL_BACKEND_LOCAL = 'hybrid_local_rerank'
RECALL_COMBINED_TOP_K = 6
_LLM_QUERY_REWRITE_CACHE: dict[str, tuple[float, str]] = {}
_ALIAS_GLOBAL_GROUP = '__global__'


def assemble_front_prompt(
    *,
    user_id: str | None,
    group_id: str | None,
    current_text: str = '',
    subject_context_text: str = '',
    recalled_l2: Iterable[dict[str, Any]] | None = None,
    recalled_l3: Iterable[dict[str, Any]] | None = None,
    l1_packet: dict[str, Any] | None = None,
    use_llm_query_rewrite: bool | None = None,
    current_speaker: dict[str, Any] | None = None,
    user_profile_context: dict[str, Any] | None = None,
    assistant_user_id: str = '',
) -> dict[str, Any]:
    l1_packet = l1_packet if isinstance(l1_packet, dict) else build_l1_packet(user_id=user_id, group_id=group_id, current_text=current_text)
    recall_plan = build_memory_recall_query_plan(
        user_id=user_id,
        group_id=group_id,
        current_text=current_text,
        subject_context_text=subject_context_text,
        l1_packet=l1_packet,
        use_llm_query_rewrite=use_llm_query_rewrite,
        current_speaker=current_speaker,
        user_profile_context=user_profile_context,
        assistant_user_id=assistant_user_id,
    )
    recall_query = str(recall_plan.get('query') or '')
    relevance_query = str(recall_plan.get('relevance_query') or recall_plan.get('raw_text') or recall_query)
    if recalled_l2 is not None:
        stable = list(recalled_l2)
        l2_backend = {'mode': 'provided', 'prompt_source': 'provided', 'enabled': False}
    else:
        l2_result = recall_l2_for_front_prompt(user_id=user_id, group_id=group_id, query=recall_query, query_plan=recall_plan)
        stable = l2_result['items']
        l2_backend = l2_result['backend']
    if recalled_l3 is not None:
        long_term = list(recalled_l3)
        l3_subject_user_ids = _l3_subject_user_ids(recall_plan, current_user_id=user_id)
    else:
        l3_subject_user_ids = _l3_subject_user_ids(recall_plan, current_user_id=user_id)
        long_term = [
            *_recall_l3_subject_profiles(
                subject_user_ids=l3_subject_user_ids,
                query=relevance_query,
                seed_l2_items=stable,
            ),
            *recall_l3_group_profile(group_id=group_id, query=relevance_query, top_k=3, prompt_budget_chars=500, seed_l2_items=stable, current_user_id=user_id, resolved_subject_user_ids=list(recall_plan.get('resolved_subject_user_ids') or [])),
        ]
    # L1 prompt_messages have already passed the canonical TTL/relevance/role
    # selector. Do not apply the L2/L3 semantic threshold a second time here.
    l1_candidates = _l1_prompt_candidates(l1_packet)
    if is_forward_incident_history_query(current_text):
        for subject_user_id in list(recall_plan.get('resolved_subject_user_ids') or [])[:4]:
            l1_candidates.extend(recall_forward_incidents(
                user_id=subject_user_id,
                group_id=group_id,
                query=current_text,
                limit=8,
            ))
    l1_injected_message_ids = _l1_prompt_message_ids(l1_candidates)
    l1_injected_message_refs = _l1_prompt_message_refs(l1_candidates)
    l1_image_source_facts = _l1_prompt_image_source_facts(l1_candidates)
    stable_prompt_candidates = _filter_prompt_section_items(stable)
    long_term_prompt_candidates = _filter_prompt_section_items(long_term)
    l1_candidates, stable_prompt_candidates, long_term_prompt_candidates = dedupe_front_memory_layers(
        l1_candidates=l1_candidates,
        l2_candidates=stable_prompt_candidates,
        l3_candidates=long_term_prompt_candidates,
    )
    stable_prompt_candidates, long_term_prompt_candidates = _fair_allocate_recall_candidates(
        stable_prompt_candidates, long_term_prompt_candidates, total=RECALL_COMBINED_TOP_K,
    )
    prompt_text = render_front_memory_sections(
        l1_candidates=l1_candidates,
        l2_candidates=stable_prompt_candidates,
        l3_candidates=long_term_prompt_candidates,
        current_user_id=user_id,
        current_group_id=group_id,
    )
    return {
        'schema_version': 'qqma_memory_v2_front_prompt_v1',
        'user_id': _safe_id(user_id),
        'group_id': _safe_id(group_id),
        'recall_query': recall_query,
        'l2_query_rewrite': {'enabled': True, 'query': recall_query, 'query_plan': _public_query_plan(recall_plan)},
        'l2_recall_backend': l2_backend,
        'front_prompt': {
            'owner': 'assemble_front_prompt',
            'sections': {
                'temporary_memory': {'title': '【临时记忆】', 'items': len(l1_candidates)},
                'stable_memory': {'title': '【稳定记忆】', 'items': len(stable_prompt_candidates)},
                'long_term_memory': {'title': '【长期记忆】', 'items': len(long_term_prompt_candidates)},
            },
            'front_title_counts': {title: prompt_text.count(title) for title in OLD_FRONT_MEMORY_TITLES},
            'l1_injected_message_ids': l1_injected_message_ids,
            'l1_injected_message_refs': l1_injected_message_refs,
            'l1_image_source_facts': l1_image_source_facts,
        },
        'candidate_counts': {
            'l1': len(l1_candidates),
            'l2': len(stable_prompt_candidates),
            'l3': len(long_term_prompt_candidates),
        },
        'l3_subject_user_ids': l3_subject_user_ids,
        'prompt_text': prompt_text,
    }


def assemble_unread_instruction_temporary_memory_prompt(*, user_id: str | None) -> dict[str, Any]:
    """Render unread instruction interactions through the canonical L1 owner."""
    uid = _safe_id(user_id)
    if not uid:
        return {'prompt_text': '', 'front_prompt': {'owner': 'assemble_front_prompt', 'l1_injected_message_refs': {}}}
    from plugins.memory.build_l1_packet import build_l1_packet_from_contexts
    from plugins.memory.user_recent_context import get_user_recent_context

    user_context = get_user_recent_context(uid, limit=80)
    instruction_entries = [
        dict(item)
        for item in list(user_context.get('entries') or [])
        if isinstance(item, dict)
        and item.get('instruction_interaction') is True
        and not item.get('qqma_prompt_injected_at')
    ]
    if not instruction_entries:
        return {'prompt_text': '', 'front_prompt': {'owner': 'assemble_front_prompt', 'l1_injected_message_refs': {}}}
    filtered_context = {**user_context, 'entries': instruction_entries}
    l1_packet = build_l1_packet_from_contexts(
        user_id=uid,
        group_id='',
        current_text='军火库代充指令交互',
        user_recent_context=filtered_context,
        group_recent_context={'enabled': False, 'group_id': '', 'path': '', 'entries': []},
        possible_scene=[],
    )
    candidates = _l1_prompt_candidates(l1_packet)
    if not candidates:
        return {'prompt_text': '', 'front_prompt': {'owner': 'assemble_front_prompt', 'l1_injected_message_refs': {}}}
    return {
        'prompt_text': _render_section('【临时记忆】', candidates, current_user_id=uid, current_group_id=''),
        'front_prompt': {
            'owner': 'assemble_front_prompt',
            'sections': {'temporary_memory': {'title': '【临时记忆】', 'items': len(candidates)}},
            'l1_injected_message_ids': _l1_prompt_message_ids(candidates),
            'l1_injected_message_refs': _l1_prompt_message_refs(candidates),
        },
    }


def _l3_subject_user_ids(recall_plan: dict[str, Any], *, current_user_id: str | None) -> list[str]:
    resolved = [_safe_id(value) for value in list(recall_plan.get('resolved_subject_user_ids') or [])]
    resolved = [value for value in resolved if value]
    if resolved:
        return list(dict.fromkeys(resolved))[:4]
    current = _safe_id(current_user_id)
    return [current] if current else []


def _recall_l3_subject_profiles(
    *,
    subject_user_ids: list[str],
    query: str,
    seed_l2_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    subjects = [_safe_id(value) for value in subject_user_ids if _safe_id(value)][:4]
    if not subjects:
        return []
    per_subject_top_k = max(1, 6 // len(subjects))
    per_subject_budget = max(250, 1000 // len(subjects))
    out: list[dict[str, Any]] = []
    for subject_user_id in subjects:
        out.extend(recall_l3_user_profile(
            user_id=subject_user_id,
            query=query,
            top_k=per_subject_top_k,
            prompt_budget_chars=per_subject_budget,
            seed_l2_items=seed_l2_items,
        ))
    return out


def _l1_prompt_message_ids(items: list[dict[str, Any]]) -> dict[str, list[str]]:
    out = {'user_recent_context': [], 'group_recent_context': []}
    for item in items:
        if not isinstance(item, dict):
            continue
        source = str(item.get('source') or '')
        if source not in out:
            continue
        mid = str(item.get('message_id') or '').strip()
        if mid and mid not in out[source]:
            out[source].append(mid)
    return out


def _l1_prompt_message_refs(items: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    out: dict[str, list[dict[str, str]]] = {'user_recent_context': [], 'group_recent_context': []}
    seen: set[tuple[str, str, str, str, str, str, str]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        source = str(item.get('source') or '')
        if source not in out:
            continue
        ref = {
            'message_id': str(item.get('message_id') or '').strip(),
            'ts': str(item.get('ts') or '').strip(),
            'role': str(item.get('role') or '').strip(),
            'user_id': str(item.get('user_id') or '').strip(),
            'group_id': str(item.get('group_id') or '').strip(),
            'text': str(item.get('text') or item.get('content') or '').strip(),
        }
        key = (source, ref['message_id'], ref['ts'], ref['role'], ref['user_id'], ref['group_id'], ref['text'])
        if key in seen:
            continue
        seen.add(key)
        out[source].append(ref)
    return out


def _l1_prompt_image_source_facts(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        facts = item.get('source_facts') if isinstance(item.get('source_facts'), list) else []
        for raw in facts:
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
            if len(out) >= 4:
                return out
    return out


def recall_l2_for_front_prompt(
    *,
    user_id: str | None,
    group_id: str | None,
    query: str,
    query_plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The prompt path shares AIR's scoped hybrid recall policy."""
    items = recall_l2_memory(user_id=user_id, group_id=group_id, query=query, query_plan=query_plan)
    return {
        'items': items,
        'backend': {
            'mode': L2_RECALL_BACKEND_LOCAL,
            'prompt_source': L2_RECALL_BACKEND_LOCAL,
            'embedding_backend': 'same_as_l2_index',
            'enabled': True,
            'returned_count': len(items),
        },
    }

def _l1_prompt_candidates(l1_packet: dict[str, Any]) -> list[dict[str, Any]]:
    entries = l1_packet.get('prompt_messages') if isinstance(l1_packet.get('prompt_messages'), list) else []
    out: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        text = _clean_text(entry.get('text'))
        if not text:
            continue
        out.append({
            'layer': 'L1',
            'source': entry.get('source') or 'build_l1_packet',
            'content': text,
            'role': entry.get('role'),
            'user_id': entry.get('user_id'),
            'user_name': _display_name(entry),
            'group_id': entry.get('group_id'),
            'message_id': entry.get('message_id'),
            'ts': entry.get('ts'),
            'age_minutes': entry.get('age_minutes'),
            'l1_bucket': entry.get('l1_bucket'),
            'confidence': 0.55,
            'score': entry.get('l1_score') or 0.55,
            'source_facts': entry.get('source_facts') if isinstance(entry.get('source_facts'), list) else [],
        })
    return out


def _front_candidate(item: dict[str, Any], *, layer: str, current_user_id: str, current_group_id: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    text = _clean_text(item.get('content') or item.get('text') or item.get('summary') or '')
    if not text:
        return {}
    rank_by_layer = {'L3': 3, 'L2': 2, 'L1': 1}
    normalized = {
        'layer': layer,
        'source': str(item.get('source') or '').strip()[:80],
        'content': text,
        'metadata': _metadata(item, current_user_id=current_user_id, current_group_id=current_group_id),
        'confidence': _safe_float(item.get('confidence'), default=0.0),
        'score': _safe_float(item.get('score'), default=0.0),
        'scope_score': _safe_float(item.get('scope_score'), default=0.0) if item.get('scope_score') not in (None, '') else None,
        'rank': rank_by_layer.get(layer, 0),
    }
    for key in ('subject_type', 'type', 'subject_user_id', 'user_id', 'group_id', 'message_id', 'ts', 'recall_path', 'candidate_source'):
        if item.get(key) not in (None, ''):
            normalized[key] = str(item.get(key))[:120]
    return normalized


def dedupe_front_memory_layers(
    *,
    l1_candidates: Iterable[dict[str, Any]],
    l2_candidates: Iterable[dict[str, Any]],
    l3_candidates: Iterable[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    l1_items = list(l1_candidates)
    l2_items = list(l2_candidates)
    l3_items = _dedupe_section_items(list(l3_candidates))
    l3_evidence_ids = {
        str(l2_id)
        for item in l3_items
        if not _is_conflict_memory_item(item)
        for l2_id in (item.get('evidence_l2_ids') if isinstance(item.get('evidence_l2_ids'), list) else [])
        if str(l2_id)
    }
    l2_by_id = {str(item.get('id') or ''): item for item in l2_items}
    covered_l1_message_ids = {
        str(source_id)
        for l2_id in l3_evidence_ids
        for source_id in (
            l2_by_id.get(l2_id, {}).get('source_ids')
            if isinstance(l2_by_id.get(l2_id, {}).get('source_ids'), list)
            else []
        )
        if str(source_id)
    }
    retained_l2: list[dict[str, Any]] = []
    for item in l2_items:
        if _is_conflict_memory_item(item):
            retained_l2.append(item)
            continue
        fact_id = str(item.get('id') or '')
        if fact_id and fact_id in l3_evidence_ids:
            covered_l1_message_ids.update(str(value) for value in item.get('source_ids') or [] if str(value))
            continue
        if any(_cross_layer_same_fact(item, higher) for higher in l3_items if not _is_conflict_memory_item(higher)):
            covered_l1_message_ids.update(str(value) for value in item.get('source_ids') or [] if str(value))
            continue
        retained_l2.append(item)
    for item in retained_l2:
        covered_l1_message_ids.update(str(value) for value in item.get('source_ids') or [] if str(value))
    retained_l1 = [
        item
        for item in l1_items
        if _is_conflict_memory_item(item)
        or str(item.get('message_id') or '') not in covered_l1_message_ids
        and not any(_cross_layer_same_fact(item, higher) for higher in [*retained_l2, *l3_items] if not _is_conflict_memory_item(higher))
    ]
    return _dedupe_section_items(retained_l1), _dedupe_section_items(retained_l2), l3_items


def _is_conflict_memory_item(item: dict[str, Any]) -> bool:
    return str(item.get('status') or '').lower() == 'conflict_pending' or 'conflict' in str(item.get('type') or '').lower()


def _cross_layer_same_fact(lower: dict[str, Any], higher: dict[str, Any]) -> bool:
    lower_subject = str(lower.get('subject_user_id') or lower.get('user_id') or '')
    higher_subject = str(higher.get('subject_user_id') or higher.get('profile_user_id') or higher.get('user_id') or '')
    if lower_subject and higher_subject and lower_subject != higher_subject:
        return False
    lower_group = str(lower.get('group_id') or '')
    higher_group = str(higher.get('group_id') or '')
    if lower_group and higher_group and lower_group != higher_group:
        return False
    lower_subjects = {str(value) for value in lower.get('subject_user_ids') or [] if value}
    higher_subjects = {str(value) for value in higher.get('subject_user_ids') or [] if value}
    if lower_subjects or higher_subjects:
        if lower_subjects != higher_subjects:
            return False
    if lower_subject and not higher_subject and str(higher.get('subject_type') or '') == 'group':
        return False
    if higher_subject and not lower_subject and str(lower.get('subject_type') or '') == 'group':
        return False
    left = _clean_text(lower.get('content') or lower.get('text') or lower.get('summary') or '')
    right = _clean_text(higher.get('content') or higher.get('text') or higher.get('summary') or '')
    if not left or not right:
        return False
    left_norm = re.sub(r'\s+', '', left).strip().lower()
    right_norm = re.sub(r'\s+', '', right).strip().lower()
    if left_norm in right_norm or right_norm in left_norm:
        return min(len(left_norm), len(right_norm)) >= 8
    left_terms = set(re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]', left_norm))
    right_terms = set(re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]', right_norm))
    if not left_terms or not right_terms:
        return False
    return len(left_terms & right_terms) / max(1, min(len(left_terms), len(right_terms))) >= 0.8


def render_front_memory_sections(
    *,
    l1_candidates: Iterable[dict[str, Any]] | None = None,
    l2_candidates: Iterable[dict[str, Any]] | None = None,
    l3_candidates: Iterable[dict[str, Any]] | None = None,
    current_user_id: str | None = None,
    current_group_id: str | None = None,
    include_temporary: bool = True,
) -> str:
    # L1 candidates are the selector's final prompt-facing output. The shared
    # L1 selector results do not use the L2/L3 relevance threshold.
    l1_items = list(l1_candidates or [])
    l2_items = _filter_prompt_section_items(list(l2_candidates or []))
    l3_items = _filter_prompt_section_items(list(l3_candidates or []))
    l1_items, l2_items, l3_items = dedupe_front_memory_layers(
        l1_candidates=l1_items,
        l2_candidates=l2_items,
        l3_candidates=l3_items,
    )
    sections = [
        _render_section('【稳定记忆】', _dedupe_section_items(l2_items), current_user_id=current_user_id, current_group_id=current_group_id),
        _render_section('【长期记忆】', _dedupe_section_items(l3_items), current_user_id=current_user_id, current_group_id=current_group_id),
    ]
    if include_temporary:
        sections.insert(0, _render_section('【临时记忆】', _dedupe_section_items(l1_items), current_user_id=current_user_id, current_group_id=current_group_id))
    return '\n'.join(sections)


def _fair_allocate_recall_candidates(
    l2_items: list[dict[str, Any]],
    l3_items: list[dict[str, Any]],
    *,
    total: int = RECALL_COMBINED_TOP_K,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Allocate only admitted items by relevance, without layer quotas."""
    # Both layers use the same final relevance score after admission.
    rank = lambda x: float(x.get('rank_score') or x.get('score') or 0.0)
    l2 = sorted(l2_items, key=rank, reverse=True)
    l3 = sorted(l3_items, key=rank, reverse=True)
    budget = max(0, int(total))
    if not l2 or not l3:
        return l2[:budget], l3[:budget]
    selected_l2: list[dict[str, Any]] = []
    selected_l3: list[dict[str, Any]] = []
    remaining_l2, remaining_l3 = l2, l3
    while len(selected_l2) + len(selected_l3) < budget and (remaining_l2 or remaining_l3):
        if not remaining_l3 or (remaining_l2 and rank(remaining_l2[0]) >= rank(remaining_l3[0])):
            selected_l2.append(remaining_l2.pop(0))
        else:
            selected_l3.append(remaining_l3.pop(0))
    return selected_l2, selected_l3


def _filter_prompt_section_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in items if _passes_prompt_relevance_threshold(item)]


def _passes_prompt_relevance_threshold(item: dict[str, Any]) -> bool:
    score = _prompt_relevance_score(item)
    if item.get('relevance_path') == 'local_cross_encoder_margin':
        return score is not None and score >= 0.015
    minimum = 0.20 if item.get('relevance_path') in {'local_cross_encoder', 'lexical_fallback'} else PROMPT_MEMORY_MIN_SCORE
    return score is None or score >= minimum


def _prompt_relevance_score(item: dict[str, Any]) -> float | None:
    # Modern L2/L3 recall uses ``score`` for semantic admission. ``scope_score``
    # is only a small ranking bonus, so it must never mask a valid semantic
    # score. Keep it as a fallback for legacy provided candidates that do not
    # carry the modern score field.
    for key in ('score', 'scope_score', 'l1_score'):
        if key not in item or item.get(key) in (None, ''):
            continue
        return _safe_float(item.get(key), default=0.0)
    return None


def _dedupe_section_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str, tuple[str, ...]]] = set()
    for item in items:
        text = _clean_text(item.get('content') or item.get('text') or item.get('summary') or '')
        # Group lexicon profiles frequently contain wording variants of the
        # same explicit term-to-meaning relation. Keep the strongest result.
        relation = re.search(r'[“"「]([^”"」]{1,24})[”"」].{0,24}?(?:指代|指|意思是)[“"「]([^”"」]{1,24})[”"」]', text)
        identity_text = f'lexicon:{relation.group(1)}:{relation.group(2)}' if relation and str(item.get('subject_type') or '') == 'group' else text
        subjects = tuple(sorted(str(value) for value in item.get('subject_user_ids') or [] if value))
        key = (identity_text, str(item.get('subject_user_id') or item.get('user_id') or ''), str(item.get('group_id') or ''), str(item.get('subject_type') or ''), subjects)
        if not text or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def build_memory_recall_query(
    *,
    user_id: str | None,
    group_id: str | None = None,
    current_text: str,
    subject_context_text: str = '',
    l1_packet: dict[str, Any] | None = None,
    include_user_profile_terms: bool = True,
    profile_root: Path | None = None,
    use_llm_query_rewrite: bool | None = None,
    current_speaker: dict[str, Any] | None = None,
    user_profile_context: dict[str, Any] | None = None,
) -> str:
    return str(build_memory_recall_query_plan(
        user_id=user_id,
        group_id=group_id,
        current_text=current_text,
        subject_context_text=subject_context_text,
        l1_packet=l1_packet,
        include_user_profile_terms=include_user_profile_terms,
        profile_root=profile_root,
        use_llm_query_rewrite=use_llm_query_rewrite,
        current_speaker=current_speaker,
        user_profile_context=user_profile_context,
    ).get('query') or '')


def build_memory_recall_query_plan(
    *,
    user_id: str | None,
    group_id: str | None = None,
    current_text: str,
    subject_context_text: str = '',
    l1_packet: dict[str, Any] | None = None,
    include_user_profile_terms: bool = True,
    profile_root: Path | None = None,
    alias_index_path: Path | None = None,
    use_llm_query_rewrite: bool | None = None,
    llm_timeout_seconds: int = LLM_QUERY_REWRITE_TIMEOUT_SECONDS,
    current_speaker: dict[str, Any] | None = None,
    user_profile_context: dict[str, Any] | None = None,
    assistant_user_id: str = '',
) -> dict[str, Any]:
    raw = ' '.join(str(current_text or '').split())
    parts = [raw] if raw else []
    raw_terms = _query_terms(raw)
    intent_terms = _concept_terms(raw)
    context_terms = _context_terms(l1_packet, intent_terms=intent_terms)
    expanded = context_terms if context_terms else [*raw_terms, *intent_terms]
    subject_resolution_text = ' '.join(
        part for part in (raw, ' '.join(str(subject_context_text or '').split())) if part
    )[:MAX_RECALL_QUERY_CHARS]
    resolved_subject_user_ids, subject_reasons = _resolve_subject_user_ids(
        subject_resolution_text,
        current_user_id=_safe_id(user_id),
        group_id=_safe_id(group_id),
        profile_root=profile_root,
        alias_index_path=alias_index_path,
    )
    subject_user_ids = resolved_subject_user_ids or ([_safe_id(user_id)] if _safe_id(user_id) else [])
    subject_identity_rewrite = bool(
        include_user_profile_terms
        and subject_user_ids
        and _needs_subject_identity_rewrite(raw, raw_terms=raw_terms, intent_terms=intent_terms, context_terms=context_terms)
    )
    subject_identity_packets = _subject_identity_packets(
        subject_user_ids[:4],
        current_user_id=_safe_id(user_id),
        group_id=_safe_id(group_id),
        l1_packet=l1_packet,
        current_speaker=current_speaker,
        user_profile_context=user_profile_context,
        profile_root=profile_root,
    ) if include_user_profile_terms and subject_user_ids else []
    addressed_agent_identity_packet = _addressed_agent_identity_packet(raw, assistant_user_id=assistant_user_id)
    addressed_agent_identity_rewrite = bool(
        include_user_profile_terms
        and addressed_agent_identity_packet
        and _needs_addressed_agent_identity_rewrite(raw, raw_terms=raw_terms, intent_terms=intent_terms, context_terms=context_terms)
    )
    if subject_identity_rewrite:
        expanded.extend(_subject_identity_terms(subject_identity_packets))
    if addressed_agent_identity_rewrite:
        expanded.extend(_addressed_agent_identity_terms(addressed_agent_identity_packet))
    parts.extend(_unique_terms(expanded, limit=80))
    query = ' '.join(_dedupe_strings(parts))[:MAX_RECALL_QUERY_CHARS].strip()
    llm_rewrite_enabled = _llm_query_rewrite_enabled(use_llm_query_rewrite)
    plan = {
        'schema_version': 'qqma_recall_query_plan_v1',
        'query': query,
        'raw_text': raw,
        'relevance_query': ' '.join([raw, *_short_l1_hints(l1_packet)[-2:]])[:MAX_RECALL_QUERY_CHARS] if raw.startswith(('那', '这')) or any(term in raw for term in ('他', '她', '它', '那个', '这件', '刚才', '上次')) else raw,
        'current_user_id': _safe_id(user_id),
        'group_id': _safe_id(group_id),
        'raw_terms': raw_terms,
        'intent_terms': intent_terms,
        'context_terms': context_terms,
        'expanded_terms': _unique_terms(expanded, limit=80),
        'resolved_subject_user_ids': resolved_subject_user_ids,
        'subject_resolution_reasons': subject_reasons,
        'subject_user_ids': subject_user_ids[:4],
        'subject_identity_rewrite': subject_identity_rewrite,
        'subject_identity_packets': subject_identity_packets,
        'addressed_agent_identity_rewrite': addressed_agent_identity_rewrite,
        'addressed_agent_identity_packet': addressed_agent_identity_packet,
        'rewrite_backend': 'deterministic',
        'llm_query_rewrite': {
            'enabled': llm_rewrite_enabled,
            'ok': None,
            'model': LLM_QUERY_REWRITE_MODEL,
        },
    }
    llm_rewrite_selected = bool(llm_rewrite_enabled and raw and _should_use_llm_query_rewrite(plan))
    plan['llm_query_rewrite']['selected'] = llm_rewrite_selected
    if llm_rewrite_enabled and raw and not llm_rewrite_selected:
        plan['llm_query_rewrite']['ok'] = None
        plan['llm_query_rewrite']['skip_reason'] = 'deterministic_confident'
    if llm_rewrite_selected:
        plan = _apply_llm_query_rewrite(plan, l1_packet=l1_packet, timeout_seconds=llm_timeout_seconds)
    return plan


def _render_section(title: str, items: list[dict[str, Any]], *, current_user_id: str | None = None, current_group_id: str | None = None) -> str:
    lines = [title]
    uid = _safe_id(current_user_id)
    gid = _safe_id(current_group_id)
    if not items:
        lines.append('- 无')
        return '\n'.join(lines)
    for item in items:
        content = _clean_text(item.get('content') or item.get('text') or item.get('summary') or '')
        if not content:
            continue
        meta = _metadata(item, current_user_id=uid, current_group_id=gid)
        lines.append(f'- {meta}: {content}' if meta else f'- {content}')
    if len(lines) == 1:
        lines.append('- 无')
    return '\n'.join(lines)


def _metadata(item: dict[str, Any], *, current_user_id: str = '', current_group_id: str = '') -> str:
    """Render model-useful evidence metadata, excluding post-selection ranking internals."""
    parts: list[str] = []
    display_name = _display_name(item)
    subject_id = str(item.get('subject_user_id') or item.get('user_id') or '').strip()
    display_name_includes_subject_id = bool(display_name and subject_id)
    if display_name:
        if subject_id:
            parts.append(f'user_name={display_name}({subject_id[:32]})')
        else:
            parts.append(f'user_name={display_name}')
    for key in ('subject_type', 'type', 'scope', 'subject_user_id', 'subject_user_ids', 'user_id', 'group_id', 'message_id', 'observed_at', 'provenance_status', 'age_minutes', 'confidence'):
        value = item.get(key)
        if value in (None, '') or (isinstance(value, list) and not value):
            continue
        if key in {'subject_user_id', 'user_id'} and current_user_id and str(value) == current_user_id:
            continue
        if key in {'subject_user_id', 'user_id'} and display_name_includes_subject_id and str(value) == subject_id:
            continue
        if key == 'group_id' and current_group_id and str(value) == current_group_id:
            continue
        if isinstance(value, float):
            parts.append(f'{key}={value:.2f}')
        else:
            parts.append(f'{key}={str(value)[:80]}')
    return '; '.join(parts)


def _display_name(item: dict[str, Any]) -> str:
    metadata = item.get('metadata') if isinstance(item.get('metadata'), dict) else {}
    candidates: list[Any] = [
        item.get('display_name'),
        item.get('nickname'),
        item.get('user_name'),
        item.get('sender_card'),
        metadata.get('display_name'),
        metadata.get('nickname'),
        metadata.get('user_name'),
        metadata.get('sender_card'),
    ]
    aliases = item.get('aliases') if isinstance(item.get('aliases'), list) else metadata.get('aliases')
    if isinstance(aliases, list):
        candidates.extend(aliases)
    subject_id = str(item.get('subject_user_id') or item.get('user_id') or '').strip()
    for candidate in candidates:
        text = _clean_text(candidate)
        if text and text != subject_id:
            return text[:80]
    if subject_id:
        resolved = resolve_user_qq_nickname(subject_id, item.get('group_id'))
        if resolved:
            return resolved[:80]
    return ''


def _safe_id(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _safe_float(value: Any, *, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _query_terms(text: str) -> list[str]:
    terms: list[str] = []
    value = str(text or '').lower()
    for term in re.findall(r'[a-z0-9_]+', value):
        if len(term) >= 2:
            terms.append(term)
    for chunk in re.findall(r'[\u4e00-\u9fff]+', value):
        if len(chunk) <= 2:
            terms.append(chunk)
            continue
        for idx in range(len(chunk) - 1):
            terms.append(chunk[idx:idx + 2])
    for key in _QUERY_EXPANSIONS:
        if key in value:
            terms.append(key)
    return _unique_terms(terms, limit=80)


def _concept_terms(text: str) -> list[str]:
    value = str(text or '').lower()
    if not value:
        return []
    out: list[str] = []
    query_terms = set(_query_terms(value))
    for cluster in _CONCEPT_CLUSTERS.values():
        seeds = tuple(str(seed).lower() for seed in cluster['seeds'])
        if not any(seed in value or seed in query_terms for seed in seeds):
            continue
        out.extend(str(term).lower() for term in cluster['terms'])
    return _unique_terms(out, limit=60)


def _context_terms(l1_packet: dict[str, Any] | None, *, intent_terms: list[str]) -> list[str]:
    intent = set(intent_terms)
    if not intent:
        return []
    out: list[str] = []
    for text in _selected_l1_context_texts(l1_packet):
        out.extend(_matching_context_concept_terms(text, intent_terms=intent))
    return _unique_terms(out, limit=40)


def _matching_context_concept_terms(text: str, *, intent_terms: set[str]) -> list[str]:
    value = str(text or '').lower()
    if not value:
        return []
    query_terms = set(_query_terms(value))
    out: list[str] = []
    for cluster in _CONCEPT_CLUSTERS.values():
        seeds = tuple(str(seed).lower() for seed in cluster['seeds'])
        matched_seeds = [seed for seed in seeds if seed in value or seed in query_terms]
        if not matched_seeds:
            continue
        terms = [str(term).lower() for term in cluster['terms']]
        if intent_terms & set(terms):
            out.extend(terms)
    return _unique_terms(out, limit=40)


def _selected_l1_context_texts(l1_packet: dict[str, Any] | None) -> list[str]:
    if not isinstance(l1_packet, dict):
        return []
    out: list[str] = []
    for item in l1_packet.get('prompt_messages') or []:
        if not isinstance(item, dict) or str(item.get('role') or '') != 'user':
            continue
        text = ' '.join(str(item.get('text') or '').split())
        if text:
            out.append(text)
    return out


def _needs_subject_identity_rewrite(raw: str, *, raw_terms: list[str], intent_terms: list[str], context_terms: list[str]) -> bool:
    value = str(raw or '').lower()
    # Only the user's own words may request identity expansion. Intent/context
    # terms are inferred and can otherwise turn ordinary preference recall into
    # a whole-profile query.
    term_set = set(raw_terms)
    # Concept expansion is intentionally not an identity query: generic memory,
    # preference, or relationship language must bind scope only and never append
    # the subject's full profile (for example WOTB/group-management facts).
    identity_markers = {
        '身份', '用户身份', '称呼', '昵称', 'qq号', '绑定名', '绑定',
        'system', 'master', 'wotb', '职业', '工作', '背景', '学历', '专业',
    }
    if term_set & identity_markers:
        return True
    for phrase in ('我是谁', '我是什么人', '你认识我', '认得我', '我的身份', '什么身份', '做什么', '干什么', '干啥', '从事'):
        if phrase in value:
            return True
    return False


def _needs_addressed_agent_identity_rewrite(raw: str, *, raw_terms: list[str], intent_terms: list[str], context_terms: list[str]) -> bool:
    value = str(raw or '').lower()
    # Relationship language identifies the conversational role, not a request
    # to retrieve the assistant's whole profile. Expand agent identity only for
    # an explicit identity question.
    term_set = set(raw_terms)
    if not _mentions_addressed_agent(value, terms=term_set):
        return False
    identity_markers = {'身份', '名字', '昵称', '是谁', '什么人', '角色', 'bot', '助手'}
    if term_set & identity_markers:
        return True
    return any(phrase in value for phrase in ('你是谁', '你叫什么', '你的名字', '什么身份', '什么角色'))


def _mentions_addressed_agent(value: str, *, terms: set[str]) -> bool:
    if any(marker in value for marker in _ADDRESSED_AGENT_REFERENCE_TERMS):
        return True
    return bool(terms & set(_ADDRESSED_AGENT_REFERENCE_TERMS))


def _addressed_agent_identity_packet(raw: str, *, assistant_user_id: str = '') -> dict[str, Any]:
    value = str(raw or '').lower()
    raw_terms = set(_query_terms(value))
    if not _mentions_addressed_agent(value, terms=raw_terms):
        return {}
    return {
        'agent_id': _safe_id(assistant_user_id),
        'names': ['Alyx', 'ClawedBot00', '当前bot', '当前助手'],
        'aliases': ['宝宝', '猫娘', 'assistant'],
        'phrases': [
            '当前对话对象是 Alyx/当前 bot。',
            '第二人称“你”在私聊或对话中通常指 Alyx。',
        ],
        'profile_terms': ['alyx', '当前bot', '当前助手', '宝宝', '猫娘', '亲密', '亲密表达', '陪伴'],
    }


def _addressed_agent_identity_terms(packet: dict[str, Any]) -> list[str]:
    if not isinstance(packet, dict):
        return []
    terms: list[str] = []
    terms.extend(str(item) for item in packet.get('names') or [])
    terms.extend(str(item) for item in packet.get('aliases') or [])
    terms.extend(str(item) for item in packet.get('phrases') or [])
    terms.extend(str(item) for item in packet.get('profile_terms') or [])
    return _unique_terms(terms, limit=32)


def _subject_identity_packets(
    user_ids: list[str],
    *,
    current_user_id: str,
    group_id: str,
    l1_packet: dict[str, Any] | None,
    current_speaker: dict[str, Any] | None,
    user_profile_context: dict[str, Any] | None,
    profile_root: Path | None,
) -> list[dict[str, Any]]:
    packets: list[dict[str, Any]] = []
    for user_id in user_ids:
        uid = _safe_id(user_id)
        if not uid:
            continue
        names: list[str] = []
        bindings: list[str] = []
        profile_terms: list[str] = []
        if uid == current_user_id:
            names.extend(_speaker_identity_names(current_speaker))
            bindings.extend(_speaker_identity_bindings(current_speaker))
            names.extend(_profile_context_names(user_profile_context))
            bindings.extend(_profile_context_bindings(user_profile_context))
        names.extend(_l1_identity_names(l1_packet, uid))
        profile_data = _read_user_profile(uid, profile_root=profile_root)
        names.extend(_profile_identity_names(profile_data, uid))
        profile_terms.extend(_profile_identity_terms(profile_data, uid))
        packet = {
            'user_id': uid,
            'names': _clean_identity_values(names, limit=6, exclude={uid}),
            'bindings': _clean_identity_values(bindings, limit=8),
            'phrases': _profile_identity_phrases(profile_data),
            'profile_terms': _unique_terms(profile_terms, limit=24),
        }
        if packet['names'] or packet['bindings'] or packet['phrases'] or packet['profile_terms']:
            packets.append(packet)
    return packets[:4]


def _subject_identity_terms(packets: list[dict[str, Any]]) -> list[str]:
    terms: list[str] = []
    for packet in packets:
        uid = _safe_id(packet.get('user_id'))
        if uid:
            terms.append(uid)
        terms.extend(str(item) for item in packet.get('names') or [])
        terms.extend(str(item) for item in packet.get('bindings') or [])
        terms.extend(str(item) for item in packet.get('phrases') or [])
        terms.extend(str(item) for item in packet.get('profile_terms') or [])
    return _unique_terms(terms, limit=48)


def _read_user_profile(user_id: str, *, profile_root: Path | None) -> dict[str, Any]:
    try:
        data = json.loads(user_profile_path(user_id, root=profile_root or user_profile_root()).read_text(encoding='utf-8'))
    except Exception:
        return {}
    if not isinstance(data, dict) or str(data.get('user_id') or '') != user_id:
        return {}
    return data


def _speaker_identity_names(current_speaker: dict[str, Any] | None) -> list[str]:
    if not isinstance(current_speaker, dict):
        return []
    names = [
        current_speaker.get('display_name'),
        current_speaker.get('user_name'),
        current_speaker.get('card'),
        current_speaker.get('sender_card'),
        current_speaker.get('nickname'),
    ]
    names.extend(current_speaker.get('aliases') if isinstance(current_speaker.get('aliases'), list) else [])
    return [str(item) for item in names if str(item or '').strip()]


def _speaker_identity_bindings(current_speaker: dict[str, Any] | None) -> list[str]:
    if not isinstance(current_speaker, dict):
        return []
    out: list[str] = []
    binding = current_speaker.get('wotb_binding')
    if isinstance(binding, dict):
        nickname = str(binding.get('nickname') or '').strip()
        server = str(binding.get('server') or '').strip()
        account_id = str(binding.get('account_id') or '').strip()
        if nickname:
            out.append(nickname)
        if nickname or server:
            out.append('/'.join(item for item in (nickname, server) if item))
        if account_id:
            out.append(account_id)
    return out


def _profile_context_names(user_profile_context: dict[str, Any] | None) -> list[str]:
    if not isinstance(user_profile_context, dict):
        return []
    out = [
        user_profile_context.get('display_name'),
        user_profile_context.get('user_name'),
        user_profile_context.get('nickname'),
        user_profile_context.get('card'),
        user_profile_context.get('sender_card'),
    ]
    aliases = user_profile_context.get('aliases')
    if isinstance(aliases, list):
        out.extend(aliases)
    return [str(item) for item in out if str(item or '').strip()]


def _profile_context_bindings(user_profile_context: dict[str, Any] | None) -> list[str]:
    if not isinstance(user_profile_context, dict):
        return []
    out: list[str] = []
    for key in ('wotb_nickname', 'wotb_server', 'wotb_account_id'):
        value = str(user_profile_context.get(key) or '').strip()
        if value:
            out.append(value)
    binding = user_profile_context.get('wotb_binding')
    if isinstance(binding, dict):
        out.extend(str(binding.get(key) or '').strip() for key in ('nickname', 'server', 'account_id') if str(binding.get(key) or '').strip())
    return out


def _l1_identity_names(l1_packet: dict[str, Any] | None, user_id: str) -> list[str]:
    if not isinstance(l1_packet, dict):
        return []
    out: list[str] = []
    for item in l1_packet.get('prompt_messages') or []:
        if not isinstance(item, dict) or _safe_id(item.get('user_id')) != user_id:
            continue
        out.extend([
            str(item.get('user_name') or ''),
            str(item.get('display_name') or ''),
            str(item.get('sender_card') or ''),
            str(item.get('nickname') or ''),
        ])
        aliases = item.get('aliases')
        if isinstance(aliases, list):
            out.extend(str(alias) for alias in aliases)
    return out


def _profile_identity_names(profile_data: dict[str, Any], user_id: str) -> list[str]:
    out: list[str] = []
    for section in ('identity',):
        for raw in profile_data.get(section) or []:
            if not _is_prompt_safe_profile_item(raw):
                continue
            text = str(raw.get('text') or '')
            for token in re.findall(r'[A-Za-z][A-Za-z0-9_ -]{1,40}', text):
                cleaned = ' '.join(token.split())
                if cleaned and cleaned.lower() not in {'qq', 'id'}:
                    out.append(cleaned)
    return [item for item in out if item != user_id]


def _profile_identity_terms(profile_data: dict[str, Any], user_id: str) -> list[str]:
    if not profile_data:
        return []
    terms: list[str] = []
    for section in ('identity', 'stable_facts'):
        for raw in profile_data.get(section) or []:
            if not _is_prompt_safe_profile_item(raw):
                continue
            text = str(raw.get('text') or '')
            text_terms = _query_terms(text)
            if section == 'identity' or (set(text_terms) & _PROFILE_TERM_HINTS):
                terms.extend(text_terms)
    terms.append(user_id)
    return _unique_terms(terms, limit=32)


def _profile_identity_phrases(profile_data: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for section in ('identity',):
        for raw in profile_data.get(section) or []:
            if not _is_prompt_safe_profile_item(raw):
                continue
            text = ' '.join(str(raw.get('text') or '').split())
            if 2 <= len(text) <= 80:
                out.append(text)
    return _clean_identity_values(out, limit=3)


def _is_prompt_safe_profile_item(raw: Any) -> bool:
    if not isinstance(raw, dict) or str(raw.get('status') or 'active') != 'active':
        return False
    evidence_l2_ids = raw.get('evidence_l2_ids')
    return isinstance(evidence_l2_ids, list) and any(str(item or '').strip() for item in evidence_l2_ids)


def _clean_identity_values(values: Iterable[Any], *, limit: int, exclude: set[str] | None = None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    excluded = {str(item).lower() for item in (exclude or set())}
    for value in values:
        text = ' '.join(str(value or '').split())[:80]
        key = text.lower()
        if len(text) < 2 or key in seen or key in excluded:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def _llm_query_rewrite_enabled(explicit: bool | None) -> bool:
    if explicit is not None:
        return bool(explicit)
    raw = str(os.environ.get('QQMA_L2_LLM_QUERY_REWRITE') or '').strip().lower()
    return raw in {'1', 'true', 'yes', 'on', 'enabled'}


def _should_use_llm_query_rewrite(plan: dict[str, Any]) -> bool:
    raw = str(plan.get('raw_text') or '').strip().lower()
    if not raw:
        return False
    raw_terms = [str(term) for term in (plan.get('raw_terms') or []) if str(term or '').strip()]
    intent_terms = [str(term) for term in (plan.get('intent_terms') or []) if str(term or '').strip()]
    context_terms = [str(term) for term in (plan.get('context_terms') or []) if str(term or '').strip()]
    if bool(plan.get('subject_identity_rewrite')) or bool(plan.get('addressed_agent_identity_rewrite')):
        return True
    person_query_markers = ('谁', '哪个人', '哪位', '什么人')
    person_trait_markers = (
        '最', '性格', '脾气', '个性', '特点', '特征',
        '傲娇', '嘴硬', '心软', '口是心非', '高冷', '温柔',
        '毒舌', '热心', '关心', '照顾', '冷淡', '外冷内热',
    )
    if any(marker in raw for marker in person_query_markers) and any(marker in raw for marker in person_trait_markers):
        return True
    intimate_rewrite_markers = ('骚', '挑逗', '撩', '调情', '性欲', '情欲', '云雨', '亲热', '亲密互动')
    if any(marker in raw for marker in intimate_rewrite_markers) and any(term in raw for term in (*_OWNER_REFERENCE_TERMS, *_ADDRESSED_AGENT_REFERENCE_TERMS)):
        return True
    recall_markers = ('记得', '记忆', '还记得', '喜欢', '偏好', '关系', '身份', '规则', '边界', '做什么', '是谁')
    if any(marker in raw for marker in recall_markers):
        return True
    reference_markers = (*_SELF_REFERENCE_TERMS, *_OWNER_REFERENCE_TERMS, *_ADDRESSED_AGENT_REFERENCE_TERMS)
    reference_recall_markers = (
        '最近', '忙', '做什么', '干什么', '干啥', '从事', '上班', '工作', '职业', '岗位', '专业',
        '身份', '关系', '喜欢', '记得', '记忆', '规则', '边界', '几岁', '年龄', '年纪',
    )
    if (
        len(raw_terms) <= 4
        and any(term in raw for term in reference_markers)
        and (bool(context_terms) or any(marker in raw for marker in reference_recall_markers))
    ):
        return True
    if len(raw_terms) <= 3 and not intent_terms and bool(context_terms):
        return True
    return False


def _apply_llm_query_rewrite(plan: dict[str, Any], *, l1_packet: dict[str, Any] | None, timeout_seconds: int) -> dict[str, Any]:
    out = dict(plan)
    try:
        _pin_llm_query_rewrite_session_model()
        prompt = _llm_query_rewrite_prompt(plan, l1_packet=l1_packet)
        cache_key = _llm_query_rewrite_cache_key(plan, l1_packet=l1_packet)
        raw = _get_cached_llm_query_rewrite(cache_key)
        cache_hit = bool(raw)
        if not raw:
            raw = _call_llm_query_rewrite(prompt, timeout_seconds=timeout_seconds)
            _set_cached_llm_query_rewrite(cache_key, raw)
        data = _parse_json_object(raw)
        semantic_query = _clean_llm_query(data.get('semantic_query'))
        llm_intent_terms = _safe_llm_terms(data.get('intent_terms'), limit=16)
        llm_context_terms = _safe_llm_terms(data.get('context_terms'), limit=16)
        llm_recall_terms = _safe_llm_terms(data.get('recall_terms'), limit=32)
        llm_terms = _unique_terms([*llm_intent_terms, *llm_context_terms, *llm_recall_terms], limit=48)
        expanded_terms = _unique_terms([*(out.get('expanded_terms') or []), *llm_terms], limit=96)
        query_parts = [
            str(out.get('raw_text') or ''),
            semantic_query,
            *expanded_terms,
        ]
        out.update({
            'query': ' '.join(_dedupe_strings(query_parts))[:MAX_RECALL_QUERY_CHARS].strip(),
            'relevance_query': ' '.join(_dedupe_strings([str(out.get('relevance_query') or out.get('raw_text') or ''), semantic_query]))[:MAX_RECALL_QUERY_CHARS].strip(),
            'expanded_terms': expanded_terms,
            'llm_intent_terms': llm_intent_terms,
            'llm_context_terms': llm_context_terms,
            'llm_recall_terms': llm_recall_terms,
            'rewrite_backend': 'deterministic_plus_llm',
            'llm_query_rewrite': {
                'enabled': True,
                'selected': True,
                'ok': True,
                'model': LLM_QUERY_REWRITE_MODEL,
                'semantic_query': semantic_query,
                'terms_added': len(llm_terms),
                'cache_hit': cache_hit,
            },
        })
    except Exception as exc:
        out['llm_query_rewrite'] = {
            'enabled': True,
            'selected': True,
            'ok': False,
            'model': LLM_QUERY_REWRITE_MODEL,
            'error_type': exc.__class__.__name__,
        }
    return out


def _llm_query_rewrite_cache_key(plan: dict[str, Any], *, l1_packet: dict[str, Any] | None) -> str:
    payload = {
        'model': LLM_QUERY_REWRITE_MODEL,
        'call_impl_id': str(id(_call_llm_query_rewrite)),
        'raw_text': str(plan.get('raw_text') or '')[:240],
        'expanded_terms': list(plan.get('expanded_terms') or [])[:48],
        'resolved_subject_user_ids': list(plan.get('resolved_subject_user_ids') or [])[:4],
        'subject_identity_packets': _compact_identity_packets(plan.get('subject_identity_packets')),
        'addressed_agent_identity_packet': _compact_addressed_agent_packet(plan.get('addressed_agent_identity_packet')),
        'l1': _short_l1_hints(l1_packet),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _get_cached_llm_query_rewrite(cache_key: str) -> str:
    if not cache_key:
        return ''
    cached = _LLM_QUERY_REWRITE_CACHE.get(cache_key)
    if cached is None:
        return ''
    cached_at, raw = cached
    if time.time() - cached_at > LLM_QUERY_REWRITE_CACHE_TTL_SECONDS:
        _LLM_QUERY_REWRITE_CACHE.pop(cache_key, None)
        return ''
    return raw


def _set_cached_llm_query_rewrite(cache_key: str, raw: str) -> None:
    if not cache_key or not raw:
        return
    if len(_LLM_QUERY_REWRITE_CACHE) >= LLM_QUERY_REWRITE_CACHE_LIMIT:
        _LLM_QUERY_REWRITE_CACHE.pop(next(iter(_LLM_QUERY_REWRITE_CACHE)))
    _LLM_QUERY_REWRITE_CACHE[cache_key] = (time.time(), raw)


def _llm_query_rewrite_prompt(plan: dict[str, Any], *, l1_packet: dict[str, Any] | None) -> str:
    payload = {
        'q': str(plan.get('raw_text') or '')[:180],
        'terms': _unique_terms([
            *(plan.get('intent_terms') or []),
            *(plan.get('context_terms') or []),
            *(plan.get('expanded_terms') or []),
        ], limit=32),
        'subjects': list(plan.get('resolved_subject_user_ids') or [])[:4],
        'identities': _compact_identity_packets(plan.get('subject_identity_packets')),
        'addressee': _compact_addressed_agent_packet(plan.get('addressed_agent_identity_packet')),
        'l1': _short_l1_hints(l1_packet),
    }
    return (
        'QQMA L2 记忆检索改写。JSON only，只输出搜索关键词，不回答。\n'
        '从 q/terms/identities/addressee/l1 提取并扩展：实体、事件、偏好、习惯、身份、历史、关系、项目、规则、互动方式；保留原话强度词，去掉口语填充；用 identities 解析我/主人，用 addressee 解析你，不编造、不换主体/范围。\n'
        'Return {"semantic_query":"空格分隔扩展关键词","recall_terms":["8-16个原文词+概念词，2-40字"]}.\n'
        f'{json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}'
    )


def _short_l1_hints(l1_packet: dict[str, Any] | None) -> list[str]:
    return [text[:90] for text in _selected_l1_context_texts(l1_packet)[-3:] if text][:3]


def _compact_identity_packets(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for item in value[:4]:
        if not isinstance(item, dict):
            continue
        uid = _safe_id(item.get('user_id'))
        if not uid:
            continue
        out.append({
            'uid': uid,
            'names': [str(name)[:40] for name in (item.get('names') or [])[:4]],
            'bindings': [str(binding)[:40] for binding in (item.get('bindings') or [])[:4]],
            'phrases': [str(phrase)[:60] for phrase in (item.get('phrases') or [])[:2]],
            'terms': [str(term)[:24] for term in (item.get('profile_terms') or [])[:12]],
        })
    return out


def _compact_addressed_agent_packet(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    names = [str(name)[:40] for name in (value.get('names') or [])[:4]]
    aliases = [str(alias)[:40] for alias in (value.get('aliases') or [])[:4]]
    phrases = [str(phrase)[:60] for phrase in (value.get('phrases') or [])[:2]]
    terms = [str(term)[:24] for term in (value.get('profile_terms') or [])[:12]]
    if not names and not aliases and not phrases and not terms:
        return {}
    return {
        'agent_id': str(value.get('agent_id') or '')[:32],
        'names': names,
        'aliases': aliases,
        'phrases': phrases,
        'terms': terms,
    }


def _call_llm_query_rewrite(prompt: str, *, timeout_seconds: int) -> str:
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', delete=False, prefix='qqma_l2_query_rewrite_', suffix='.txt') as handle:
        handle.write(prompt)
        prompt_path = Path(handle.name)
    try:
        proc = subprocess.run(
            [
                OPENCLAW_BIN,
                'agent',
                '--json',
                '--model',
                LLM_QUERY_REWRITE_MODEL,
                '--session-key',
                LLM_QUERY_REWRITE_SESSION_KEY,
                '--message-file',
                str(prompt_path),
                '--timeout',
                str(int(timeout_seconds or LLM_QUERY_REWRITE_TIMEOUT_SECONDS)),
            ],
            env=openclaw_cli_env(),
            capture_output=True,
            text=True,
            timeout=int(timeout_seconds or LLM_QUERY_REWRITE_TIMEOUT_SECONDS) + 20,
            check=False,
        )
    finally:
        try:
            prompt_path.unlink()
        except Exception:
            pass
    # The embedded Codex harness can hit its terminal bookkeeping budget after
    # the model has already emitted a complete result. Prefer a parseable agent
    # payload over the process exit code; a non-zero exit remains an error only
    # when there is no usable rewrite result.
    try:
        data = _parse_json_object(proc.stdout)
        text = _extract_openclaw_agent_text(data)
    except Exception:
        text = ''
    if text:
        assert_session_model(LLM_QUERY_REWRITE_SESSION_KEY, LLM_QUERY_REWRITE_MODEL)
        return text
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or 'l2_query_rewrite_cli_failed')[:300])
    raise RuntimeError('l2_query_rewrite_cli_missing_text')


def _pin_llm_query_rewrite_session_model() -> bool:
    pin_session_model(LLM_QUERY_REWRITE_SESSION_KEY, LLM_QUERY_REWRITE_MODEL)
    return True


def _extract_openclaw_agent_text(data: dict[str, Any]) -> str:
    result = data.get('result') if isinstance(data, dict) else {}
    if isinstance(result, dict):
        payloads = result.get('payloads')
        if isinstance(payloads, list):
            texts = [str(item.get('text') or '').strip() for item in payloads if isinstance(item, dict) and str(item.get('text') or '').strip()]
            if texts:
                return '\n'.join(texts).strip()
        meta = result.get('meta')
        if isinstance(meta, dict):
            for key in ('finalAssistantVisibleText', 'finalAssistantRawText'):
                value = str(meta.get(key) or '').strip()
                if value:
                    return value
    for key in ('reply', 'text', 'finalAssistantVisibleText', 'finalAssistantRawText'):
        value = str(data.get(key) or '').strip() if isinstance(data, dict) else ''
        if value:
            return value
    return ''


def _parse_json_object(raw: str) -> dict[str, Any]:
    text = str(raw or '').strip()
    if not text:
        raise ValueError('empty_json')
    try:
        data = json.loads(text)
    except Exception:
        match = re.search(r'\{.*\}', text, flags=re.S)
        if not match:
            raise
        data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError('json_not_object')
    return data


def _clean_llm_query(value: Any) -> str:
    text = ' '.join(str(value or '').split())
    return text[:160]


def _safe_llm_terms(value: Any, *, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    terms: list[str] = []
    for item in value:
        text = ' '.join(str(item or '').split()).lower()
        if 2 <= len(text) <= 40:
            terms.append(text)
    return _unique_terms(terms, limit=limit)


def _resolve_subject_user_ids(
    text: str,
    *,
    current_user_id: str,
    group_id: str,
    profile_root: Path | None,
    alias_index_path: Path | None,
) -> tuple[list[str], list[str]]:
    value = str(text or '').lower()
    compact = re.sub(r'\s+', '', value)
    out: list[str] = []
    reasons: list[str] = []
    if current_user_id and any(term in value for term in _SELF_REFERENCE_TERMS):
        out.append(current_user_id)
        reasons.append('self_reference')
    if any(term in value for term in _OWNER_REFERENCE_TERMS):
        out.append(SYSTEM_MASTER_USER_ID)
        reasons.append('owner_reference')
    for uid in re.findall(r'(?<!\d)([1-9]\d{4,11})(?!\d)', value):
        out.append(uid)
        reasons.append('explicit_numeric_user_id')
    alias_matches = _alias_index_subject_user_ids(compact, group_id=group_id, profile_root=profile_root, alias_index_path=alias_index_path)
    if alias_matches:
        out.extend(alias_matches)
        reasons.append('alias_index')
    resolved = []
    seen = set()
    for uid in out:
        safe = _safe_id(uid)
        if not safe or safe in seen:
            continue
        seen.add(safe)
        resolved.append(safe)
    return resolved[:6], _dedupe_strings(reasons)


def _alias_index_subject_user_ids(compact_text: str, *, group_id: str, profile_root: Path | None, alias_index_path: Path | None) -> list[str]:
    if len(compact_text) < 2:
        return []
    path = alias_index_path
    if path is None:
        root = profile_root or user_profile_root()
        path = root.parent / 'indexes' / 'user_alias_index.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return []
    aliases_by_group = data.get('aliases') if isinstance(data, dict) else {}
    if not isinstance(aliases_by_group, dict):
        return []
    matches: list[str] = []
    group_maps: list[dict[str, Any]] = []
    if group_id and isinstance(aliases_by_group.get(group_id), dict):
        group_maps.append(aliases_by_group[group_id])
    if _ALIAS_GLOBAL_GROUP != group_id and isinstance(aliases_by_group.get(_ALIAS_GLOBAL_GROUP), dict):
        group_maps.append(aliases_by_group[_ALIAS_GLOBAL_GROUP])
    seen_aliases: set[str] = set()
    for alias_map in group_maps:
        for alias, entries in sorted(alias_map.items(), key=lambda item: len(str(item[0])), reverse=True):
            alias_key = re.sub(r'\s+', '', str(alias or '').lower())
            if len(alias_key) < 2 or alias_key in seen_aliases or alias_key not in compact_text:
                continue
            seen_aliases.add(alias_key)
            user_ids = {
                _safe_id(entry.get('user_id'))
                for entry in (entries if isinstance(entries, list) else [])
                if isinstance(entry, dict) and _safe_id(entry.get('user_id'))
            }
            if len(user_ids) == 1:
                matches.extend(user_ids)
            if len(matches) >= 6:
                return _unique_terms(matches, limit=6)
    return _unique_terms(matches, limit=6)


def _public_query_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        'schema_version': str(plan.get('schema_version') or ''),
        'rewrite_backend': str(plan.get('rewrite_backend') or ''),
        'llm_query_rewrite': dict(plan.get('llm_query_rewrite') or {}),
        'subject_identity_rewrite': bool(plan.get('subject_identity_rewrite')),
        'subject_identity_packets': _compact_identity_packets(plan.get('subject_identity_packets')),
        'addressed_agent_identity_rewrite': bool(plan.get('addressed_agent_identity_rewrite')),
        'addressed_agent_identity_packet': _compact_addressed_agent_packet(plan.get('addressed_agent_identity_packet')),
        'raw_terms': list(plan.get('raw_terms') or [])[:24],
        'intent_terms': list(plan.get('intent_terms') or [])[:24],
        'context_terms': list(plan.get('context_terms') or [])[:24],
        'llm_intent_terms': list(plan.get('llm_intent_terms') or [])[:16],
        'llm_context_terms': list(plan.get('llm_context_terms') or [])[:16],
        'llm_recall_terms': list(plan.get('llm_recall_terms') or [])[:24],
        'subject_user_ids': list(plan.get('subject_user_ids') or [])[:6],
        'resolved_subject_user_ids': list(plan.get('resolved_subject_user_ids') or [])[:6],
        'subject_resolution_reasons': list(plan.get('subject_resolution_reasons') or [])[:8],
    }


def _unique_terms(values: Iterable[str], *, limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        term = str(value or '').strip().lower()
        if len(term) < 2 or term in seen:
            continue
        seen.add(term)
        out.append(term)
        if len(out) >= limit:
            break
    return out


def _dedupe_strings(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = ' '.join(str(value or '').split())
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _clean_text(value: Any) -> str:
    return ' '.join(str(value or '').split())[:260]


def main() -> int:
    parser = argparse.ArgumentParser(description='Assemble the only QQMA memory v2 prompt block.')
    parser.add_argument('--user-id', required=True)
    parser.add_argument('--group-id', default='')
    parser.add_argument('--current-text', default='')
    parser.add_argument('--l2-json', default='')
    parser.add_argument('--l3-json', default='')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    l2 = _json_list(args.l2_json) if args.l2_json else None
    l3 = _json_list(args.l3_json) if args.l3_json else None
    result = assemble_front_prompt(user_id=args.user_id, group_id=args.group_id, current_text=args.current_text, recalled_l2=l2, recalled_l3=l3)
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else result['prompt_text'])
    return 0


def _json_list(value: str) -> list[dict[str, Any]]:
    try:
        raw = json.loads(value)
    except Exception:
        return []
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


if __name__ == '__main__':
    raise SystemExit(main())
