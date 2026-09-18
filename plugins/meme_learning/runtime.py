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


def _signal_id(template: str, group_id: str, message_id: str) -> str:
    return hashlib.sha1(f'{group_id}\n{template}\n{message_id}'.encode('utf-8')).hexdigest()[:20]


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
        'group_id': _clean_text(raw.get('group_id') or base.get('group_id'), limit=160),
        'status': str(base.get('status') or raw.get('status') or 'candidate'),
        'updated_at': now,
    })
    if base['status'] not in CANDIDATE_STATUSES:
        base['status'] = 'candidate'
    base.setdefault('score', int(raw.get('score') or 0))
    base.setdefault('feedback_count', int(raw.get('feedback_count') or 0))
    base.setdefault('use_count', int(raw.get('use_count') or 0))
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
        'group_id': _clean_text(raw.get('group_id'), limit=160),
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
    """Run the owner-gated management surface.

    Signal capture is deliberately not part of this surface: only the plugin
    process path below may invoke ``capture_signal_from_plugin``.
    """
    if isinstance(payload, dict) and str(payload.get('action') or '').strip() == 'capture_signal':
        raise PermissionError('capture_signal_plugin_only')
    return _run_action(payload, state_dir=state_dir)


def capture_signal_from_plugin(payload: dict[str, Any], *, state_dir: str | Path | None = None) -> dict[str, Any]:
    """Capture a signal from the in-process plugin owner, never from HTTP input."""
    if not isinstance(payload, dict):
        raise ValueError('invalid_payload')
    if str(payload.get('action') or '').strip() != 'capture_signal':
        raise ValueError('capture_signal_action_required')
    return _run_action(payload, state_dir=state_dir, trusted_plugin=True)


def _run_action(
    payload: dict[str, Any], *, state_dir: str | Path | None = None, trusted_plugin: bool = False
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('invalid_payload')
    action = str(payload.get('action') or '').strip()
    if not action:
        raise ValueError('missing_action')
    if action not in {'list'} and not (action == 'capture_signal' and trusted_plugin):
        _require_owner(payload)

    if action == 'capture_signal':
        # Trusted plugin-side ingestion.  The public HTTP action surface remains
        # owner-gated; this action is only called by MemeLearningPlugin.
        template = _clean_text(payload.get('template'), limit=120)
        group_id = _clean_text(payload.get('group_id'), limit=160)
        message_id = _clean_text(payload.get('message_id'), limit=160)
        if not template or not group_id or not message_id:
            raise ValueError('incomplete_signal')
        pending = _load_pending(state_dir)
        retention_days = max(1, int(payload.get('pending_days') or 30))
        cutoff = _now() - retention_days * 86400
        pending = [item for item in pending if int(item.get('created_at') or 0) >= cutoff]
        sid = _signal_id(template, group_id, message_id)
        if any(str(item.get('id') or '') == sid for item in pending):
            return {'ok': True, 'action': action, 'duplicate': True, 'promoted': False}
        candidates = _load_candidates(state_dir)
        existing = next((item for item in candidates if item.get('template') == template and str(item.get('group_id') or '') == group_id), None)
        prior = next((item for item in pending if item.get('phrase') == template and str(item.get('group_id') or '') == group_id), None)
        created = False
        if existing is None and prior is not None:
            candidates.append(_normalize_candidate({
                'id': _candidate_id(f'{group_id}:{template}', 'group_meme'),
                'template': template, 'explanation': payload.get('explanation') or '群聊中重复使用的图片/表情梗',
                'group_id': group_id, 'source_message_ids': [prior.get('message_id'), message_id],
                'score': 2, 'use_count': 2, 'feedback_count': 2,
            }))
            pending = [item for item in pending if item is not prior]
            existing = candidates[-1]
            created = True
        if existing is None:
            pending.append(_normalize_pending({
                'id': sid, 'phrase': template, 'explanation_hint': payload.get('explanation'),
                'source_type': payload.get('source_type') or 'group_meme', 'source_ref': payload.get('source_ref'),
                'message_id': message_id, 'group_id': group_id, 'evidence_text': payload.get('evidence_text'),
                'confidence': 0.7, 'missing_fields': ['meaning'],
            }))
            _save_pending(pending, state_dir)
            return {'ok': True, 'action': action, 'captured': 'pending', 'duplicate': False, 'promoted': False}
        ids = set(existing.get('source_message_ids') or [])
        if not created and message_id in ids:
            return {'ok': True, 'action': action, 'duplicate': True, 'promoted': False}
        if not created:
            existing.setdefault('source_message_ids', []).append(message_id)
            existing['source_message_ids'] = _clean_list(existing['source_message_ids'], item_limit=160, max_items=50)
            existing['use_count'] = int(existing.get('use_count') or 0) + 1
            existing['score'] = int(existing.get('score') or 0) + 1
            existing['feedback_count'] = int(existing.get('feedback_count') or 0) + 1
            existing['updated_at'] = _now()
        # The first repeated use supplies the missing meaning conservatively;
        # promotion still requires the configured score threshold.
        if not existing.get('explanation'):
            existing['explanation'] = _clean_text(payload.get('explanation') or '群聊中重复使用的图片/表情梗', limit=240)
        threshold = max(1, int(payload.get('auto_promote_score') or 3))
        promoted = False
        if existing.get('status') == 'candidate' and int(existing.get('score') or 0) >= threshold:
            existing['status'] = 'promoted'
            existing['status_reason'] = 'repeated_group_use'
            promoted = True
        max_candidates = max(1, int(payload.get('max_candidates') or 500))
        if len(candidates) > max_candidates:
            candidates.sort(key=lambda item: (str(item.get('status') or '') in {'promoted', 'active'}, int(item.get('updated_at') or 0)), reverse=True)
            candidates = candidates[:max_candidates]
        _save_candidates(candidates, state_dir)
        _save_pending(pending, state_dir)
        render_persona_memes(state_dir)
        return {'ok': True, 'action': action, 'captured': 'candidate', 'duplicate': False, 'promoted': promoted, 'meme_id': existing.get('id'), 'score': existing.get('score')}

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
                threshold = max(1, int(payload.get('auto_promote_score') or 3))
                if item.get('status') == 'candidate' and int(item.get('score') or 0) >= threshold:
                    item['status'] = 'promoted'
                    item['status_reason'] = _clean_text(payload.get('reason') or 'feedback_threshold', limit=160)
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
