"""Recall today's group observations for the Memory plugin."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from qq_agent_service.app.qqma_memory_v2.build_l2_memory import embed_texts
from plugins.memory.group_memory import group_memory_path, parse_group_memory_entries
from qq_agent_service.app.time_service import BEIJING_TZ

SOURCE = 'group_memory_today_nomic'
MAX_CANDIDATES = 40
TOP_K = 4
MAX_TEXT_CHARS = 220
MAX_PROMPT_CHARS = 900
MIN_NOMIC_SIMILARITY = 0.55
L1_NOMIC_TIMEOUT_SECONDS = 1.2


def recall_today_group_memory(
    *, group_id: str, current_text: str, existing_entries: list[dict[str, Any]] | None = None,
    now: datetime | None = None, top_k: int = TOP_K, max_candidates: int = MAX_CANDIDATES,
    prompt_budget_chars: int = MAX_PROMPT_CHARS,
) -> dict[str, Any]:
    """Best-effort Nomic recall from exactly this group's local-today file."""
    gid = str(group_id or '').strip()
    local_now = (now or datetime.now(BEIJING_TZ)).astimezone(BEIJING_TZ)
    day = local_now.strftime('%Y-%m-%d')
    path = group_memory_path(gid, day) if gid else None
    audit = {'source': SOURCE, 'group_id': gid, 'day': day, 'path': str(path or ''), 'candidate_count': 0, 'top_k': max(0, int(top_k or TOP_K)), 'prompt_budget_chars': max(0, int(prompt_budget_chars or MAX_PROMPT_CHARS)), 'min_similarity': MIN_NOMIC_SIMILARITY, 'nomic_timeout_seconds': L1_NOMIC_TIMEOUT_SECONDS, 'below_threshold_count': 0, 'status': 'disabled'}
    if not gid or not str(current_text or '').strip() or path is None or not path.exists():
        audit['status'] = 'missing_or_disabled'
        return {'items': [], 'audit': audit}
    try:
        parsed = parse_group_memory_entries(path.read_text(encoding='utf-8', errors='ignore'), default_group_id=gid)
    except Exception as exc:
        audit.update(status='parse_failed', error_type=exc.__class__.__name__)
        return {'items': [], 'audit': audit}
    current = _norm(current_text)
    existing_keys = {_entry_key(row) for row in (existing_entries or []) if isinstance(row, dict)}
    existing_texts = {_norm(row.get('text') or row.get('content')) for row in (existing_entries or []) if isinstance(row, dict)}
    candidates = []
    for entry in parsed:
        # The filename is the scope gate; the entry date is an additional
        # guard against stale content left in a rolled-over file.
        if not str(entry.timestamp or '').startswith(day):
            continue
        if str(entry.group_id or '') != gid or _norm(entry.text) == current or not entry.text:
            continue
        key = (str(entry.message_id or ''), _norm(entry.text))
        if key in existing_keys or _norm(entry.text) in existing_texts:
            continue
        candidates.append(entry)
    candidates = candidates[-max(0, int(max_candidates or MAX_CANDIDATES)):]
    audit['candidate_count'] = len(candidates)
    if not candidates:
        audit['status'] = 'no_candidates'
        return {'items': [], 'audit': audit}
    try:
        vectors = embed_texts([str(current_text)] + [entry.text[:MAX_TEXT_CHARS] for entry in candidates], timeout_seconds=L1_NOMIC_TIMEOUT_SECONDS)
        query = vectors[0]
        scored = [(entry, _dot(query, vector)) for entry, vector in zip(candidates, vectors[1:])]
    except Exception as exc:
        audit.update(status='nomic_unavailable', error_type=exc.__class__.__name__)
        return {'items': [], 'audit': audit}
    scored.sort(key=lambda pair: (pair[1], pair[0].timestamp, pair[0].message_id), reverse=True)
    below_threshold = [pair for pair in scored if pair[1] < MIN_NOMIC_SIMILARITY]
    audit['below_threshold_count'] = len(below_threshold)
    scored = [pair for pair in scored if pair[1] >= MIN_NOMIC_SIMILARITY]
    out = []
    budget = max(0, int(prompt_budget_chars or MAX_PROMPT_CHARS))
    used = 0
    for entry, score in scored[:max(0, int(top_k or TOP_K))]:
        text = ' '.join(str(entry.text or '').split())[:MAX_TEXT_CHARS]
        if not text or used + len(text) > budget:
            continue
        used += len(text)
        out.append({
            'source': SOURCE, 'candidate_source': SOURCE, 'text': text,
            'content': text, 'role': 'user', 'user_id': entry.user_id,
            'group_id': gid, 'message_id': entry.message_id, 'ts': entry.timestamp,
            'day': day, 'score': round(float(score), 6), 'nomic_score': round(float(score), 6),
            'recall_path': 'group_memory_today_nomic',
        })
    audit.update(status='ok', selected_count=len(out), prompt_chars=used)
    return {'items': out, 'audit': audit}


def _dot(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        raise ValueError('nomic_embedding_shape_mismatch')
    left_norm = math.sqrt(sum(float(value) ** 2 for value in left))
    right_norm = math.sqrt(sum(float(value) ** 2 for value in right))
    if left_norm <= 0 or right_norm <= 0:
        raise ValueError('nomic_embedding_zero_vector')
    return sum(float(a) * float(b) for a, b in zip(left, right)) / (left_norm * right_norm)


def _norm(value: Any) -> str:
    return ' '.join(str(value or '').split()).strip().casefold()


def _entry_key(item: dict[str, Any]) -> tuple[str, str]:
    return str(item.get('message_id') or ''), _norm(item.get('text') or item.get('content'))
