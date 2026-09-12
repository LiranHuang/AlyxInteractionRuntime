from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'qq_agent_service'
DEFAULT_STATE_DIR = SERVICE_ROOT / 'state' / 'plugins' / 'meme_learning'
OWNER_USER_ID = '534612161'

CANDIDATE_STATUSES = {'candidate', 'active', 'promoted', 'retired', 'quarantined'}


def _now() -> int:
    return int(time.time())


def _clean_text(value: Any, *, limit: int = 500) -> str:
    return ' '.join(str(value or '').strip().split())[:limit]


def _clean_list(value: Any, *, item_limit: int = 300, max_items: int = 20) -> list[str]:
    if not isinstance(value, list):
        return []
    items: list[str] = []
    seen: set[str] = set()
    for raw in value[:max_items]:
        item = _clean_text(raw, limit=item_limit)
        if item and item not in seen:
            seen.add(item)
            items.append(item)
    return items


def _candidate_id(template: str, explanation: str = '') -> str:
    digest = hashlib.sha1(f'{template}\n{explanation}'.encode('utf-8')).hexdigest()[:12]
    return f'meme_{digest}'


def _state_paths(state_dir: str | Path | None = None) -> dict[str, Path]:
    root = Path(state_dir) if state_dir else DEFAULT_STATE_DIR
    return {
        'root': root,
        'candidates': root / 'candidates.json',
        'pending': root / 'pending_evidence.json',
        'feedback': root / 'feedback.jsonl',
        'persona': root / 'PERSONA_MEMES.md',
    }


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default
    except Exception:
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(path)


def _append_jsonl(path: Path, item: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(item, ensure_ascii=False, sort_keys=True) + '\n')


def _load_candidates(state_dir: str | Path | None = None) -> list[dict[str, Any]]:
    raw = _read_json(_state_paths(state_dir)['candidates'], [])
    return raw if isinstance(raw, list) else []


def _save_candidates(candidates: list[dict[str, Any]], state_dir: str | Path | None = None) -> None:
    _write_json(_state_paths(state_dir)['candidates'], candidates)


def _load_pending(state_dir: str | Path | None = None) -> list[dict[str, Any]]:
    raw = _read_json(_state_paths(state_dir)['pending'], [])
    return raw if isinstance(raw, list) else []


def _save_pending(pending: list[dict[str, Any]], state_dir: str | Path | None = None) -> None:
    _write_json(_state_paths(state_dir)['pending'], pending)


def _normalize_candidate(raw: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any] | None:
    template = _clean_text(raw.get('template'), limit=120)
    explanation = _clean_text(raw.get('explanation'), limit=240)
    if not template or not explanation:
        return None
    now = _now()
    base = dict(existing or {})
    base.update({
        'id': str(raw.get('id') or base.get('id') or _candidate_id(template, explanation)),
        'template': template,
        'explanation': explanation,
        'good_contexts': _clean_list(raw.get('good_contexts'), item_limit=240, max_items=12),
        'forbidden_contexts': _clean_list(raw.get('forbidden_contexts'), item_limit=240, max_items=12),
        'source_urls': _clean_list(raw.get('source_urls'), item_limit=500, max_items=8),
        'source_message_ids': _clean_list(raw.get('source_message_ids'), item_limit=160, max_items=12),
        'status': str(base.get('status') or raw.get('status') or 'candidate'),
        'updated_at': now,
    })
    if base['status'] not in CANDIDATE_STATUSES:
        base['status'] = 'candidate'
    base.setdefault('score', 0)
    base.setdefault('feedback_count', 0)
    base.setdefault('created_at', now)
    return base


def _normalize_pending(raw: dict[str, Any]) -> dict[str, Any] | None:
    phrase = _clean_text(raw.get('phrase'), limit=160)
    source_type = _clean_text(raw.get('source_type'), limit=48)
    if not phrase or not source_type:
        return None
    now = _now()
    return {
        'id': str(raw.get('id') or _candidate_id(phrase, source_type)),
        'phrase': phrase,
        'explanation_hint': _clean_text(raw.get('explanation_hint'), limit=240),
        'source_type': source_type,
        'source_ref': _clean_text(raw.get('source_ref'), limit=500),
        'source_url': _clean_text(raw.get('source_url'), limit=500),
        'message_id': _clean_text(raw.get('message_id'), limit=160),
        'source_platform': _clean_text(raw.get('source_platform'), limit=32),
        'evidence_text': _clean_text(raw.get('evidence_text'), limit=500),
        'confidence': float(raw.get('confidence') or 0.0),
        'missing_fields': _clean_list(raw.get('missing_fields'), item_limit=80, max_items=12),
        'created_at': now,
    }


def _require_owner(payload: dict[str, Any]) -> None:
    actor = str(payload.get('actor_user_id') or '').strip()
    if actor != OWNER_USER_ID:
        raise PermissionError('leon_meme_owner_required')


def render_persona_memes(state_dir: str | Path | None = None, *, limit: int = 12) -> str:
    candidates = _load_candidates(state_dir)
    visible = [item for item in candidates if str(item.get('status') or '') in {'active', 'promoted'}]
    visible.sort(key=lambda item: (int(item.get('score') or 0), int(item.get('updated_at') or 0)), reverse=True)
    lines = [
        '# PERSONA_MEMES',
        '',
        'This file is generated by QQA meme_learning. It contains approved meme usage hints only.',
        '',
    ]
    for item in visible[:limit]:
        lines.extend([
            f"## {item.get('template')}",
            '',
            f"- Meaning: {item.get('explanation')}",
            f"- Good contexts: {'; '.join(item.get('good_contexts') or [])}",
            f"- Avoid when: {'; '.join(item.get('forbidden_contexts') or [])}",
            f"- Status: {item.get('status')} | score={int(item.get('score') or 0)}",
            '',
        ])
    text = '\n'.join(lines).rstrip() + '\n'
    paths = _state_paths(state_dir)
    paths['persona'].parent.mkdir(parents=True, exist_ok=True)
    paths['persona'].write_text(text, encoding='utf-8')
    return text


def status_summary(state_dir: str | Path | None = None) -> dict[str, Any]:
    candidates = _load_candidates(state_dir)
    pending = _load_pending(state_dir)
    counts: dict[str, int] = {status: 0 for status in sorted(CANDIDATE_STATUSES)}
    for item in candidates:
        status = str(item.get('status') or 'candidate')
        counts[status] = counts.get(status, 0) + 1
    paths = _state_paths(state_dir)
    return {
        'candidate_count': len(candidates),
        'pending_count': len(pending),
        'status_counts': counts,
        'persona_path': str(paths['persona']),
        'state_dir': str(paths['root']),
    }


def run_action(payload: dict[str, Any], *, state_dir: str | Path | None = None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('invalid_payload')
    action = str(payload.get('action') or '').strip()
    if not action:
        raise ValueError('missing_action')
    if action not in {'list'}:
        _require_owner(payload)

    if action == 'upsert_candidates':
        candidates = _load_candidates(state_dir)
        by_id = {str(item.get('id') or ''): dict(item) for item in candidates if isinstance(item, dict)}
        by_template = {str(item.get('template') or ''): dict(item) for item in candidates if isinstance(item, dict)}
        upserted: list[dict[str, Any]] = []
        for raw in list(payload.get('candidates') or []):
            if not isinstance(raw, dict):
                continue
            existing = by_id.get(str(raw.get('id') or '')) or by_template.get(_clean_text(raw.get('template'), limit=120))
            normalized = _normalize_candidate(raw, existing)
            if normalized is None:
                continue
            by_id[str(normalized['id'])] = normalized
            by_template[str(normalized['template'])] = normalized
            upserted.append(normalized)
        merged = list(by_id.values())
        merged.sort(key=lambda item: (str(item.get('status') or ''), str(item.get('template') or '')))
        _save_candidates(merged, state_dir)
        render_persona_memes(state_dir)
        return {'ok': True, 'action': action, 'upserted': len(upserted), 'candidates': upserted}

    if action == 'record_pending_evidence':
        pending = _load_pending(state_dir)
        normalized = []
        seen = {str(item.get('id') or '') for item in pending if isinstance(item, dict)}
        for raw in list(payload.get('discoveries') or []):
            if not isinstance(raw, dict):
                continue
            item = _normalize_pending(raw)
            if item is None or item['id'] in seen:
                continue
            seen.add(item['id'])
            pending.append(item)
            normalized.append(item)
        _save_pending(pending, state_dir)
        return {'ok': True, 'action': action, 'recorded': len(normalized), 'discoveries': normalized}

    if action == 'list':
        limit = max(1, min(int(payload.get('limit') or 20), 50))
        return {
            'ok': True,
            'action': action,
            'summary': status_summary(state_dir),
            'candidates': _load_candidates(state_dir)[:limit],
            'pending': _load_pending(state_dir)[:limit],
        }

    if action in {'activate', 'promote', 'retire', 'quarantine'}:
        meme_id = str(payload.get('meme_id') or '').strip()
        if not meme_id:
            raise ValueError('missing_meme_id')
        candidates = _load_candidates(state_dir)
        changed = False
        new_status = 'active' if action == 'activate' else 'promoted' if action == 'promote' else 'retired' if action == 'retire' else 'quarantined'
        for item in candidates:
            if str(item.get('id') or '') == meme_id:
                item['status'] = new_status
                item['updated_at'] = _now()
                item['status_reason'] = _clean_text(payload.get('reason'), limit=160)
                changed = True
                break
        if not changed:
            raise ValueError('meme_not_found')
        _save_candidates(candidates, state_dir)
        persona = render_persona_memes(state_dir)
        return {'ok': True, 'action': action, 'meme_id': meme_id, 'status': new_status, 'persona_chars': len(persona)}

    if action == 'record_feedback':
        _require_owner(payload)
        meme_id = str(payload.get('meme_id') or '').strip()
        delta = int(payload.get('delta') or 0)
        if not meme_id or delta == 0:
            raise ValueError('missing_feedback')
        candidates = _load_candidates(state_dir)
        changed = False
        for item in candidates:
            if str(item.get('id') or '') == meme_id:
                item['score'] = int(item.get('score') or 0) + delta
                item['feedback_count'] = int(item.get('feedback_count') or 0) + 1
                item['updated_at'] = _now()
                changed = True
                break
        if not changed:
            raise ValueError('meme_not_found')
        _save_candidates(candidates, state_dir)
        _append_jsonl(_state_paths(state_dir)['feedback'], {
            'meme_id': meme_id,
            'delta': delta,
            'reason': _clean_text(payload.get('reason'), limit=160),
            'actor_user_id': str(payload.get('actor_user_id') or ''),
            'created_at': _now(),
        })
        render_persona_memes(state_dir)
        return {'ok': True, 'action': action, 'meme_id': meme_id, 'delta': delta}

    raise ValueError(f'unsupported_action:{action}')
