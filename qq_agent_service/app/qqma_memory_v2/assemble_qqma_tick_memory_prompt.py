from __future__ import annotations

import argparse
import json
import re
from typing import Any

from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import build_memory_recall_query, render_front_evidence, select_prompt_evidence
from qq_agent_service.app.qqma_memory_v2.build_l1_packet import build_l1_segments
from qq_agent_service.app.qqma_memory_v2.group_recent_context import get_group_recent_context
from qq_agent_service.app.qqma_memory_v2.message_ids import prompt_message_id
from qq_agent_service.app.qqma_memory_v2.recall_l2_memory import recall_l2_memory
from qq_agent_service.app.qqma_memory_v2.recall_l3_user_profile import recall_l3_group_profile, recall_l3_user_profile
from qq_agent_service.app.qqma_memory_v2.user_recent_context import get_user_recent_context

DEFAULT_GROUP_RECENT_LIMIT = 16
DEFAULT_CANDIDATE_LIMIT = 3
DEFAULT_USER_RECENT_LIMIT = 5
DEFAULT_GROUP_L2_TOP_K = 4
DEFAULT_CANDIDATE_L2_TOP_K = 2
DEFAULT_L3_PER_CANDIDATE = 2
DEFAULT_TICK_L2_MIN_SCORE = 0.30
MAX_TOPIC_QUERY_CHARS = 900
MAX_ENTRY_TEXT_CHARS = 220


def assemble_qqma_tick_memory_prompt(
    *,
    group_id: str | None,
    group_recent_context: dict[str, Any] | None = None,
    candidate_user_ids: list[str] | None = None,
    current_text: str = '',
    task_type: str = 'group_proactive_topic',
) -> dict[str, Any]:
    gid = _safe_id(group_id)
    if not gid:
        return _empty_packet(task_type=task_type)
    group_ctx = group_recent_context if isinstance(group_recent_context, dict) else get_group_recent_context(gid, limit=DEFAULT_GROUP_RECENT_LIMIT)
    group_entries = _normalize_group_entries(group_ctx.get('entries') if isinstance(group_ctx, dict) else [], current_group_id=gid)
    candidates = _candidate_user_ids(candidate_user_ids or [], group_entries, limit=DEFAULT_CANDIDATE_LIMIT)
    topic_query = _topic_query(group_entries, fallback=current_text)
    recall_query = build_memory_recall_query(user_id='', current_text=topic_query, include_user_profile_terms=False)
    candidate_recent = _candidate_user_recent(candidates, current_group_id=gid)
    group_l2 = recall_l2_memory(
        user_id='',
        group_id=gid,
        query=recall_query,
        top_k=DEFAULT_GROUP_L2_TOP_K,
        min_score=DEFAULT_TICK_L2_MIN_SCORE,
        prompt_budget_chars=760,
    )
    candidate_l2 = _candidate_l2(candidates, current_group_id=gid, query=recall_query)
    stable = _dedupe_memory_items([*group_l2, *candidate_l2], text_key='content', limit=8)
    long_term = _dedupe_memory_items([
        *recall_l3_group_profile(group_id=gid, query=recall_query, top_k=3, prompt_budget_chars=520, seed_l2_items=stable),
        *_candidate_l3(candidates, query=recall_query, seed_l2_items=candidate_l2),
    ], text_key='text', limit=6)
    temporary = _temporary_candidates(group_entries, candidate_recent)
    selected_evidence = select_prompt_evidence(
        l1_candidates=temporary,
        l2_candidates=stable,
        l3_candidates=long_term,
        current_group_id=gid,
        limit=14,
    )
    prompt_text = render_front_evidence(selected_evidence)
    return {
        'schema_version': 'qqma_memory_v2_tick_prompt_v1',
        'task_type': str(task_type or 'group_proactive_topic')[:80],
        'group_id': gid,
        'candidate_user_ids': candidates,
        'topic_query': topic_query,
        'recall_query': recall_query,
        'l2_query_rewrite': {'enabled': True, 'query': recall_query},
        'sections': {
            'temporary_memory': {
                'source': 'group_recent_context_plus_candidate_user_recent_context',
                'items': len(temporary),
                'group_recent_items': len(group_entries),
                'candidate_user_recent_items': sum(len(items) for items in candidate_recent.values()),
            },
            'stable_memory': {'source': 'recall_l2_memory_tick', 'items': len(stable)},
            'long_term_memory': {'source': 'recall_l3_group_profile_plus_candidate_user_profile', 'items': len(long_term)},
        },
        'selected_evidence': selected_evidence,
        'prompt_text': prompt_text,
    }


def _empty_packet(*, task_type: str) -> dict[str, Any]:
    prompt_text = render_front_evidence([])
    return {
        'schema_version': 'qqma_memory_v2_tick_prompt_v1',
        'task_type': str(task_type or 'group_proactive_topic')[:80],
        'group_id': '',
        'candidate_user_ids': [],
        'topic_query': '',
        'sections': {
            'temporary_memory': {'source': 'none', 'group_recent_items': 0, 'candidate_user_recent_items': 0},
            'stable_memory': {'source': 'none', 'items': 0},
            'long_term_memory': {'source': 'none', 'items': 0},
        },
        'prompt_text': prompt_text,
    }


def _normalize_group_entries(entries: Any, *, current_group_id: str) -> list[dict[str, str]]:
    rows = entries if isinstance(entries, list) else []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in rows[-DEFAULT_GROUP_RECENT_LIMIT:]:
        if not isinstance(raw, dict):
            continue
        text = _clean_text(raw.get('text'))
        if not text:
            continue
        uid = _safe_id(raw.get('user_id'))
        role = str(raw.get('role') or '').strip().lower()[:20] or 'user'
        mid = prompt_message_id(raw.get('message_id'))
        key = (uid, mid, _norm(text))
        if key in seen:
            continue
        seen.add(key)
        out.append({
            'ts': str(raw.get('ts') or '')[:40],
            'role': role,
            'user_id': uid,
            'group_id': current_group_id,
            'message_id': mid,
            'text': text,
        })
    return out


def _candidate_user_ids(explicit: list[str], group_entries: list[dict[str, str]], *, limit: int) -> list[str]:
    out: list[str] = []
    for raw in explicit:
        uid = _safe_id(raw)
        if uid and uid not in out:
            out.append(uid)
        if len(out) >= limit:
            return out
    for entry in reversed(group_entries):
        if str(entry.get('role') or '') != 'user':
            continue
        uid = _safe_id(entry.get('user_id'))
        if uid and uid not in out:
            out.append(uid)
        if len(out) >= limit:
            break
    return out


def _candidate_user_recent(candidate_user_ids: list[str], *, current_group_id: str) -> dict[str, list[dict[str, str]]]:
    out: dict[str, list[dict[str, str]]] = {}
    for uid in candidate_user_ids[:DEFAULT_CANDIDATE_LIMIT]:
        ctx = get_user_recent_context(uid, limit=DEFAULT_USER_RECENT_LIMIT)
        entries = ctx.get('entries') if isinstance(ctx, dict) else []
        rows: list[dict[str, str]] = []
        for raw in entries if isinstance(entries, list) else []:
            if not isinstance(raw, dict):
                continue
            gid = _safe_id(raw.get('group_id'))
            if gid != current_group_id:
                continue
            role = str(raw.get('role') or '').strip().lower()[:20] or 'user'
            if role != 'user':
                continue
            text = _clean_text(raw.get('text'))
            if not text:
                continue
            rows.append({
                'ts': str(raw.get('ts') or '')[:40],
                'role': role,
                'user_id': uid,
                'message_id': prompt_message_id(raw.get('message_id')),
                'text': text,
            })
        segments = build_l1_segments(
            rows,
            segment_1_length=3,
            segment_3_length=0,
            inject_queue_length=3,
        )
        inject = segments.get('inject_messages') if isinstance(segments.get('inject_messages'), list) else []
        out[uid] = inject
    return out


def _topic_query(group_entries: list[dict[str, str]], *, fallback: str) -> str:
    texts = [
        str(entry.get('text') or '').strip()
        for entry in group_entries
        if str(entry.get('role') or '') == 'user' and str(entry.get('text') or '').strip()
    ][-10:]
    query = ' '.join(texts)
    if not query:
        query = ' '.join(str(fallback or '').split())
    return query[:MAX_TOPIC_QUERY_CHARS]


def _candidate_l2(candidate_user_ids: list[str], *, current_group_id: str, query: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for uid in candidate_user_ids[:DEFAULT_CANDIDATE_LIMIT]:
        recalled = recall_l2_memory(
            user_id=uid,
            group_id=current_group_id,
            query=query,
            top_k=DEFAULT_CANDIDATE_L2_TOP_K,
            min_score=DEFAULT_TICK_L2_MIN_SCORE,
            prompt_budget_chars=360,
        )
        for item in recalled:
            if str(item.get('subject_user_id') or '') != uid:
                continue
            if str(item.get('group_id') or '') != current_group_id:
                continue
            out.append(item)
    return out


def _candidate_l3(candidate_user_ids: list[str], *, query: str, seed_l2_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for uid in candidate_user_ids[:DEFAULT_CANDIDATE_LIMIT]:
        user_seed_l2 = [item for item in seed_l2_items if str(item.get('subject_user_id') or '') == uid]
        recalled = recall_l3_user_profile(
            user_id=uid,
            query=query,
            top_k=DEFAULT_L3_PER_CANDIDATE,
            prompt_budget_chars=360,
            seed_l2_items=user_seed_l2,
        )
        for item in recalled:
            item = dict(item)
            if _is_global_knowledge_item(item):
                continue
            existing_uid = _safe_id(item.get('subject_user_id') or item.get('profile_user_id') or item.get('user_id'))
            if existing_uid and existing_uid != uid:
                continue
            item['subject_user_id'] = uid
            out.append(item)
    return _dedupe_memory_items(out, text_key='text', limit=4)


def _is_global_knowledge_item(item: dict[str, Any]) -> bool:
    return (
        str(item.get('type') or '') == 'kg_knowledge_base'
        or str(item.get('source') or '') == 'recall_l3_knowledge_base'
        or str(item.get('subject_type') or '') == 'knowledge'
    )


def _temporary_candidates(
    group_entries: list[dict[str, str]],
    candidate_recent: dict[str, list[dict[str, str]]],
) -> list[dict[str, Any]]:
    l1_segments = build_l1_segments(group_entries)
    inject_entries = l1_segments.get('inject_messages') if isinstance(l1_segments.get('inject_messages'), list) else []
    out: list[dict[str, Any]] = []
    if inject_entries:
        for entry in inject_entries:
            out.append({
                'source': 'group_recent_context',
                'content': entry.get('text'),
                'role': entry.get('role') or 'user',
                'user_id': entry.get('user_id'),
                'group_id': entry.get('group_id'),
                'message_id': entry.get('message_id'),
                'confidence': 0.52,
                'score': 0.52,
            })
    for uid, entries in candidate_recent.items():
        for entry in entries:
            out.append({
                'source': 'candidate_user_recent_context',
                'content': entry.get('text'),
                'role': entry.get('role') or 'user',
                'subject_user_id': uid,
                'user_id': entry.get('user_id') or uid,
                'group_id': entry.get('group_id'),
                'message_id': entry.get('message_id'),
                'confidence': 0.56,
                'score': 0.56,
            })
    return out


def _render_stable(items: list[dict[str, Any]], *, current_group_id: str) -> str:
    lines = ['【L2候选调试】']
    if not items:
        lines.append('- 无')
        return '\n'.join(lines)
    for item in items:
        display_name = _display_name(item)
        subject_user_id = str(item.get('subject_user_id') or '')
        meta = '; '.join(part for part in (
            f"user_name={display_name}({subject_user_id[:32]})" if display_name and subject_user_id else (f"user_name={display_name}" if display_name else ''),
            f"subject_user_id={item.get('subject_user_id')}" if item.get('subject_user_id') else '',
            f"group_id={item.get('group_id')}" if item.get('group_id') and str(item.get('group_id') or '') != current_group_id else '',
            f"confidence={float(item.get('confidence') or 0.0):.2f}",
            f"score={float(item.get('score') or 0.0):.2f}",
        ) if part)
        content = _clean_text(item.get('content'))
        if content:
            lines.append(f'- {meta}: {content}' if meta else f'- {content}')
    if len(lines) == 1:
        lines.append('- 无')
    return '\n'.join(lines)


def _render_long_term(items: list[dict[str, Any]], *, current_group_id: str = '') -> str:
    lines = ['【L3候选调试】']
    if not items:
        lines.append('- 无')
        return '\n'.join(lines)
    for item in items:
        display_name = _display_name(item)
        subject_user_id = str(item.get('subject_user_id') or item.get('user_id') or '')
        meta = '; '.join(part for part in (
            f"user_name={display_name}({subject_user_id[:32]})" if display_name and subject_user_id else (f"user_name={display_name}" if display_name else ''),
            f"subject_type={item.get('subject_type')}" if item.get('subject_type') else '',
            f"group_id={item.get('group_id')}" if item.get('subject_type') == 'group' and item.get('group_id') and str(item.get('group_id') or '') != current_group_id else '',
            f"subject_user_id={item.get('subject_user_id')}" if item.get('subject_user_id') else '',
            f"type={item.get('type')}" if item.get('type') else '',
            f"confidence={float(item.get('confidence') or 0.0):.2f}",
            f"score={float(item.get('score') or 0.0):.2f}",
        ) if part)
        text = _clean_text(item.get('text'))
        if text:
            lines.append(f'- {meta}: {text}' if meta else f'- {text}')
    if len(lines) == 1:
        lines.append('- 无')
    return '\n'.join(lines)


def _display_name(item: dict[str, Any]) -> str:
    metadata = item.get('metadata') if isinstance(item.get('metadata'), dict) else {}
    candidates: list[Any] = [
        item.get('user_name'),
        item.get('display_name'),
        metadata.get('user_name'),
        metadata.get('sender_card'),
        metadata.get('display_name'),
        metadata.get('nickname'),
    ]
    aliases = item.get('aliases') if isinstance(item.get('aliases'), list) else metadata.get('aliases')
    if isinstance(aliases, list):
        candidates.extend(aliases)
    subject_id = str(item.get('subject_user_id') or item.get('user_id') or '').strip()
    for candidate in candidates:
        text = _clean_text(candidate)[:80]
        if text and text != subject_id:
            return text
    return ''


def _dedupe_memory_items(items: list[dict[str, Any]], *, text_key: str, limit: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        key = f"{item.get('subject_user_id') or item.get('profile_user_id') or ''}:{_norm(item.get(text_key))}"
        if not key.strip(':') or key in seen:
            continue
        seen.add(key)
        out.append(item)
        if len(out) >= max(1, int(limit or 1)):
            break
    return out


def _safe_id(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _clean_text(value: Any) -> str:
    text = ' '.join(str(value or '').split())
    text = re.sub(r'(?i)(?:[A-Z]:\\|/home/)[^\s，,;；)）\]}]+', '[path_redacted]', text)
    return text[:MAX_ENTRY_TEXT_CHARS]


def _norm(value: Any) -> str:
    return ' '.join(str(value or '').split()).lower()


def main() -> int:
    parser = argparse.ArgumentParser(description='Assemble QQMA memory v2 prompt for group proactive tick tasks.')
    parser.add_argument('--group-id', required=True)
    parser.add_argument('--candidate-user-id', action='append', default=[])
    parser.add_argument('--current-text', default='')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    result = assemble_qqma_tick_memory_prompt(
        group_id=args.group_id,
        candidate_user_ids=args.candidate_user_id,
        current_text=args.current_text,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else result['prompt_text'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
