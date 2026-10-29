"""Memory plugin assembly for proactive tick prompts."""
from __future__ import annotations

import argparse
import json
import re
from typing import Any

from plugins.memory.assemble_qqma_memory_prompt import _fair_allocate_recall_candidates, build_memory_recall_query, build_memory_recall_query_plan, recall_l2_for_front_prompt, render_front_memory_sections
from plugins.memory.build_l1_packet import clean_recent_context_prompt_text, resolve_user_qq_nickname, select_l1_prompt_messages
from plugins.memory.group_recent_context import get_group_recent_context
from qq_agent_service.app.message_ids import prompt_message_id
from plugins.memory.recall_l3_user_profile import recall_l3_group_profile, recall_l3_user_profile

DEFAULT_GROUP_RECENT_LIMIT = 16
DEFAULT_CANDIDATE_LIMIT = 3
DEFAULT_USER_RECENT_LIMIT = 5
DEFAULT_GROUP_L2_TOP_K = 4
DEFAULT_CANDIDATE_L2_TOP_K = 2
DEFAULT_L3_PER_CANDIDATE = 2
DEFAULT_TICK_L2_MIN_SCORE = 0.45
MAX_TOPIC_QUERY_CHARS = 900
MAX_ENTRY_TEXT_CHARS = 220
RECENT_CONTEXT_IMAGE_DISPLAY_RE = re.compile(r'\[图片 media_ref=[^\]]+\]')


def assemble_qqma_tick_memory_prompt(
    *,
    group_id: str | None,
    group_recent_context: dict[str, Any] | None = None,
    candidate_user_ids: list[str] | None = None,
    current_text: str = '',
    task_type: str = 'group_proactive_topic',
    batch_message_ids: list[str] | None = None,
) -> dict[str, Any]:
    gid = _safe_id(group_id)
    if not gid:
        return _empty_packet(task_type=task_type)
    explicit_ids = [prompt_message_id(mid) for mid in (batch_message_ids or []) if prompt_message_id(mid)]
    explicit_batch = len(explicit_ids) > 0
    group_ctx = group_recent_context if isinstance(group_recent_context, dict) else get_group_recent_context(gid, limit=(max(DEFAULT_GROUP_RECENT_LIMIT, len(explicit_ids)) if explicit_batch else DEFAULT_GROUP_RECENT_LIMIT))
    group_entries = _normalize_group_entries(group_ctx.get('entries') if isinstance(group_ctx, dict) else [], current_group_id=gid, explicit_message_ids=explicit_ids)
    # Reuse the canonical L1 selector before building the tick topic. Otherwise
    # stale rows can disappear from 【临时记忆】 yet still contaminate the L2/L3
    # recall query assembled from the same group window.
    selected_group_entries = (group_entries if explicit_batch else _select_group_prompt_entries(group_entries, topic_query='', current_group_id=gid))
    if explicit_batch:
        by_id = {str(item.get('message_id') or ''): item for item in selected_group_entries}
        selected_group_entries = [by_id[mid] for mid in explicit_ids if mid in by_id]
    topic_query = _topic_query(selected_group_entries, fallback=current_text)
    candidates = _candidate_user_ids(candidate_user_ids or [], selected_group_entries, limit=DEFAULT_CANDIDATE_LIMIT)
    recall_query = build_memory_recall_query(user_id='', current_text=topic_query, include_user_profile_terms=False)
    identity_plan = build_memory_recall_query_plan(user_id='', group_id=gid, current_text=topic_query, include_user_profile_terms=False, use_llm_query_rewrite=False)
    batch_subjects = list(dict.fromkeys([*candidates, *(identity_plan.get('resolved_subject_user_ids') or [])]))[:6]
    batch_plan = {'raw_text': topic_query, 'resolved_subject_user_ids': batch_subjects, 'subject_match_mode': 'tick_batch'}
    # Keep the original topic for the shared semantic relevance decision.
    group_l2_packet = recall_l2_for_front_prompt(user_id='', group_id=gid, query=topic_query, query_plan=batch_plan)
    group_l2 = group_l2_packet.get('items') if isinstance(group_l2_packet.get('items'), list) else []
    candidate_l2 = _candidate_l2(candidates, current_group_id=gid, query=topic_query)
    stable = _dedupe_memory_items([*group_l2, *candidate_l2], text_key='content', limit=8)
    long_term = _dedupe_memory_items([
        *recall_l3_group_profile(group_id=gid, query=topic_query, top_k=3, prompt_budget_chars=520, seed_l2_items=stable, resolved_subject_user_ids=batch_subjects, subject_match_mode='tick_batch'),
        *_candidate_l3(candidates, query=topic_query, seed_l2_items=candidate_l2),
    ], text_key='text', limit=6)
    stable, long_term = _fair_allocate_recall_candidates(stable, long_term, total=6)
    temporary = _temporary_candidates_from_selected_l1(selected_group_entries, current_group_id=gid, limit=(len(explicit_ids) if explicit_batch else 4))
    prompt_text = render_front_memory_sections(
        l1_candidates=temporary,
        l2_candidates=stable,
        l3_candidates=long_term,
        current_group_id=gid,
    )
    recall_prompt_text = render_front_memory_sections(
        l2_candidates=stable,
        l3_candidates=long_term,
        current_group_id=gid,
        include_temporary=False,
    )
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
                'source': 'group_recent_context',
                'items': len(temporary),
                'group_recent_items': len(selected_group_entries),
            },
            'stable_memory': {
                'source': 'recall_l2_front_rollout',
                'items': len(stable),
                'rollout_mode': str((group_l2_packet.get('backend') or {}).get('mode') or ''),
            },
            'long_term_memory': {'source': 'recall_l3_group_profile_plus_candidate_user_profile', 'items': len(long_term)},
        },
        'batch_message_ids': explicit_ids,
        'l1_injected_message_ids': [str(item.get('message_id') or '') for item in temporary if str(item.get('message_id') or '')],
        'l1_injected_message_refs': [
            {
                'message_id': str(item.get('message_id') or '').strip(),
                'ts': str(item.get('ts') or '').strip(),
                'role': str(item.get('role') or '').strip(),
                'user_id': str(item.get('user_id') or '').strip(),
                'group_id': str(item.get('group_id') or '').strip(),
                'text': str(item.get('text') or '').strip(),
            }
            for item in temporary
            if isinstance(item, dict)
        ],
        'l1_image_source_facts': _l1_image_source_facts(temporary),
        'prompt_text': prompt_text,
        'recall_prompt_text': recall_prompt_text,
    }


def _empty_packet(*, task_type: str) -> dict[str, Any]:
    prompt_text = render_front_memory_sections()
    recall_prompt_text = render_front_memory_sections(include_temporary=False)
    return {
        'schema_version': 'qqma_memory_v2_tick_prompt_v1',
        'task_type': str(task_type or 'group_proactive_topic')[:80],
        'group_id': '',
        'candidate_user_ids': [],
        'topic_query': '',
        'sections': {
            'temporary_memory': {'source': 'none', 'group_recent_items': 0},
            'stable_memory': {'source': 'none', 'items': 0},
            'long_term_memory': {'source': 'none', 'items': 0},
        },
        'prompt_text': prompt_text,
        'recall_prompt_text': recall_prompt_text,
    }


def _normalize_group_entries(entries: Any, *, current_group_id: str, explicit_message_ids: list[str] | None = None) -> list[dict[str, Any]]:
    rows = entries if isinstance(entries, list) else []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    source_rows = rows if explicit_message_ids else rows[-DEFAULT_GROUP_RECENT_LIMIT:]
    for raw in source_rows:
        if not isinstance(raw, dict):
            continue
        if not explicit_message_ids and raw.get('qqma_prompt_injected_at'):
            continue
        if explicit_message_ids and prompt_message_id(raw.get('message_id')) not in set(explicit_message_ids):
            continue
        source_facts = _clean_image_source_facts(raw.get('source_facts'), message_id=prompt_message_id(raw.get('message_id')))
        text = clean_recent_context_prompt_text(raw.get('text'))
        image_refs = _image_refs_prompt_text(source_facts)
        if image_refs:
            text = RECENT_CONTEXT_IMAGE_DISPLAY_RE.sub(' ', text)
            text = f'{text} {image_refs}'.strip()
        else:
            text = ' '.join(RECENT_CONTEXT_IMAGE_DISPLAY_RE.sub(' ', text).split())
        if not text:
            continue
        uid = _safe_id(raw.get('user_id'))
        role = str(raw.get('role') or '').strip().lower()[:20] or 'user'
        mid = prompt_message_id(raw.get('message_id'))
        key = (uid, mid, _norm(text))
        if key in seen:
            continue
        seen.add(key)
        item: dict[str, Any] = {
            'source': 'group_recent_context',
            'ts': str(raw.get('ts') or '')[:40],
            'role': role,
            'user_id': uid,
            'group_id': current_group_id,
            'message_id': mid,
            'text': text,
        }
        if source_facts:
            item['source_facts'] = source_facts
        out.append(item)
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


def _select_group_prompt_entries(group_entries: list[dict[str, str]], *, topic_query: str, current_group_id: str) -> list[dict[str, Any]]:
    return select_l1_prompt_messages(
        group_entries,
        current_text=topic_query,
        current_user_id='',
        current_group_id=current_group_id,
    )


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
        packet = recall_l2_for_front_prompt(user_id=uid, group_id=current_group_id, query=query)
        recalled = packet.get('items') if isinstance(packet.get('items'), list) else []
        for item in recalled:
            if str(item.get('subject_user_id') or '') != uid:
                continue
            if str(item.get('group_id') or '') not in ('', current_group_id):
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


def _temporary_candidates_from_selected_l1(
    group_entries: list[dict[str, Any]],
    *,
    current_group_id: str,
    limit: int = 4,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in group_entries[:max(0, int(limit or 0))]:
        if not isinstance(entry, dict):
            continue
        out.append({
            'source': 'group_recent_context',
            'content': entry.get('text'),
            'role': entry.get('role') or 'user',
            'user_id': entry.get('user_id'),
            'group_id': entry.get('group_id') or current_group_id,
            'message_id': entry.get('message_id'),
            'age_minutes': entry.get('age_minutes'),
            'l1_bucket': entry.get('l1_bucket'),
            'confidence': 0.52,
            'score': entry.get('l1_score') or 0.52,
            'source_facts': entry.get('source_facts') if isinstance(entry.get('source_facts'), list) else [],
        })
    return out


def _l1_image_source_facts(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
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


def _clean_image_source_facts(value: Any, *, message_id: str = '') -> list[dict[str, Any]]:
    rows = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    mid = prompt_message_id(message_id)
    for raw in rows:
        if not isinstance(raw, dict) or str(raw.get('type') or '').strip() != 'qq_chat_image_path':
            continue
        path = str(raw.get('path') or '').strip()
        if not path:
            continue
        item = dict(raw)
        item['type'] = 'qq_chat_image_path'
        item['index'] = int(item.get('index') or 0)
        item['path'] = path
        source_mid = prompt_message_id(item.get('source_message_id')) or mid
        if source_mid:
            item['source_message_id'] = source_mid
            item['media_ref'] = str(item.get('media_ref') or f"qq_image:{source_mid}:{item['index']}")
        out.append(item)
        if len(out) >= 4:
            break
    return out


def _image_refs_prompt_text(source_facts: list[dict[str, Any]]) -> str:
    refs: list[str] = []
    for item in source_facts[:4]:
        media_ref = str(item.get('media_ref') or '').strip()
        source_message_id = prompt_message_id(item.get('source_message_id'))
        if not media_ref and source_message_id:
            media_ref = f"qq_image:{source_message_id}:{int(item.get('index') or 0)}"
        if not media_ref:
            continue
        suffix = f' source_message_id={source_message_id}' if source_message_id else ''
        refs.append(f'[图片 media_ref={media_ref}{suffix}]')
    return ' '.join(refs)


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
        text = _clean_text(candidate)[:80]
        if text and text != subject_id:
            return text
    if subject_id:
        resolved = resolve_user_qq_nickname(subject_id, item.get('group_id'))
        if resolved:
            return resolved[:80]
    return ''


def _dedupe_memory_items(items: list[dict[str, Any]], *, text_key: str, limit: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        key = f"{item.get('subject_user_id') or item.get('profile_user_id') or ''}:{item.get('group_id') or ''}:{item.get('scope') or ''}:{','.join(sorted(str(x) for x in item.get('subject_user_ids') or []))}:{_norm(item.get(text_key))}"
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
