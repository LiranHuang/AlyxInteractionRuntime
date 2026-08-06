from __future__ import annotations

import json
import re
from typing import Any

from qq_agent_service.app.audit_logger import audit, preview_text
from qq_agent_service.app.cat_feeding import canonicalize_cat_store_terms, normalize_item_changes
from qq_agent_service.app.qqma_moderation_actions import normalize_moderation_actions

FALLBACK_TEXT = '我这边生成回复格式异常喵，请稍后再试。'
SILENCE_TOKENS = {'NO_REPLY', '__NO_REPLY__'}
MEDIA_PREFIX_RE = re.compile(r'^\s*MEDIA\s*:\s*', re.IGNORECASE)

DEFAULT_AFFINITY_META: dict[str, Any] = {
    'delta': 0,
    'delta_affinity': 0,
    'delta_trust': 0,
    'event_type': 'casual',
    'scene_id': '',
    'branch_flag': '',
    'chapter_progress_delta': None,
    'confidence': 0.5,
    'reason_tag': 'unclear',
    'reason': '',
    'key_memory': '',
    'key_memories': [],
}
DEFAULT_IMPRESSION_META: dict[str, Any] = {
    'profile_ops': [],
    'confidence': 0.5,
    'reason': '',
}
DEFAULT_MESSAGE_CONFIDENCE_META: dict[str, Any] = {
    'score': 0.5,
    'stance': 'uncertain',
    'reason': '',
}


def _default_affinity_meta() -> dict[str, Any]:
    out = dict(DEFAULT_AFFINITY_META)
    out['key_memories'] = []
    return out


def _default_impression_meta() -> dict[str, Any]:
    out = dict(DEFAULT_IMPRESSION_META)
    for key in ('profile_ops',):
        out[key] = []
    return out


def _default_message_confidence_meta() -> dict[str, Any]:
    return dict(DEFAULT_MESSAGE_CONFIDENCE_META)


def _jsonish_to_value(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in '{[':
        return value
    try:
        return json.loads(text)
    except Exception:
        return value


def _peel_leading_media_directives(text: str) -> tuple[str, list[str]]:
    """Move leading MEDIA directives aside so a following QQMA JSON shell can parse.

    OpenClaw image/tool outputs may prepend a MEDIA line before the assistant's
    required JSON object. The outbound layer only understands MEDIA as separate
    lines after normalization, while the mirror still needs the JSON body for
    reply + affinity extraction.
    """
    remaining = str(text or '').lstrip()
    media: list[str] = []
    while True:
        match = MEDIA_PREFIX_RE.match(remaining)
        if not match:
            return remaining.strip(), media
        rest = remaining[match.end():]
        newline_index = rest.find('\n')
        line = rest if newline_index < 0 else rest[:newline_index]
        tail = '' if newline_index < 0 else rest[newline_index + 1:]
        json_positions = [idx for idx in (line.find('{'), line.find('[')) if idx >= 0]
        if json_positions:
            idx = min(json_positions)
            value = line[:idx].strip().strip('"\'')
            if value:
                media.append(value)
            body = f'{line[idx:].strip()}\n{tail}'.strip()
            return body, media
        value = line.strip().strip('"\'')
        if value:
            media.append(value)
        remaining = tail.lstrip()
        if not remaining:
            return '', media


def _append_media_directives_to_reply(reply: str, media_paths: list[str]) -> str:
    body = str(reply or '').strip()
    unique: list[str] = []
    seen: set[str] = set()
    for raw in media_paths:
        value = str(raw or '').strip()
        if not value or value in seen:
            continue
        seen.add(value)
        unique.append(value)
    if not unique:
        return body
    media_text = '\n'.join(f'MEDIA:{path}' for path in unique)
    return f'{body}\n{media_text}'.strip() if body else media_text


def _normalize_reply_user_id(value: Any) -> str:
    uid = str(value or '').strip()
    return uid if re.fullmatch(r'\d{5,20}', uid) else ''


def _normalize_reply_message_id(value: Any) -> str:
    mid = str(value or '').strip()
    return mid[:80] if re.fullmatch(r'[A-Za-z0-9_.:-]{1,120}', mid) else ''


def _normalize_string_list(value: Any, *, limit: int = 8, item_limit: int = 48) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in value:
        text = str(raw or '').strip()[:item_limit]
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def _normalize_profile_ops(value: Any, *, confidence: float) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for raw in value:
        if not isinstance(raw, dict):
            continue
        op = str(raw.get('op') or 'add').strip()[:24] or 'add'
        if op not in {'add', 'update', 'merge', 'decay', 'archive', 'no_change'}:
            continue
        text = str(raw.get('text') or raw.get('value') or '').strip()[:160]
        category = str(raw.get('category') or raw.get('type') or 'general').strip()[:40] or 'general'
        polarity = str(raw.get('polarity') or 'neutral').strip().lower()[:16] or 'neutral'
        if polarity not in {'neutral', 'positive', 'negative'}:
            polarity = 'neutral'
        aliases = _normalize_string_list(raw.get('aliases'), limit=6, item_limit=60)
        target_id = str(raw.get('target_id') or raw.get('id') or raw.get('item_id') or '').strip()[:96]
        target_user_id = str(raw.get('target_user_id') or raw.get('user_id') or '').strip()[:64]
        merge_ids = _normalize_string_list(raw.get('supersedes') or raw.get('merge_ids') or raw.get('target_ids'), limit=8, item_limit=96)
        try:
            op_conf = float(raw.get('confidence', confidence) or confidence)
        except Exception:
            op_conf = confidence
        try:
            importance = int(raw.get('importance')) if raw.get('importance') is not None else None
        except Exception:
            importance = None
        stability = str(raw.get('stability') or '').strip()[:32]
        if op == 'no_change' or text or target_id or merge_ids:
            item = {'op': op, 'category': category, 'text': text, 'polarity': polarity, 'aliases': aliases, 'confidence': max(0.0, min(1.0, op_conf))}
            if target_id:
                item['target_id'] = target_id
            if target_user_id:
                item['target_user_id'] = target_user_id
            if merge_ids:
                item['supersedes'] = merge_ids
            if importance is not None:
                item['importance'] = max(0, min(100, importance))
            if stability:
                item['stability'] = stability
            out.append(item)
        if len(out) >= 8:
            break
    return out


def _normalize_impression_meta(value: Any) -> dict[str, Any] | None:
    value = _jsonish_to_value(value)
    if not isinstance(value, dict):
        return None
    raw_conf = value.get('confidence', 0.5)
    try:
        confidence = float(raw_conf)
    except Exception:
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))
    summary_delta = str(
        value.get('summary_delta')
        or value.get('impression_delta')
        or value.get('summary')
        or ''
    ).strip()[:180]
    tags = _normalize_string_list(value.get('tags'), limit=8, item_limit=32)
    traits = _normalize_string_list(value.get('traits') or value.get('trait_notes'), limit=6, item_limit=60)
    preferences = _normalize_string_list(value.get('preferences') or value.get('preference_notes'), limit=6, item_limit=60)
    notes: list[dict[str, Any]] = []
    raw_notes = value.get('notes')
    if isinstance(raw_notes, list):
        for raw in raw_notes:
            if isinstance(raw, dict):
                text = str(raw.get('text') or raw.get('value') or '').strip()[:120]
                category = str(raw.get('category') or raw.get('type') or 'general').strip()[:32] or 'general'
                try:
                    note_conf = float(raw.get('confidence', confidence) or confidence)
                except Exception:
                    note_conf = confidence
            else:
                text = str(raw or '').strip()[:120]
                category = 'general'
                note_conf = confidence
            if text:
                notes.append({'category': category, 'text': text, 'confidence': max(0.0, min(1.0, note_conf))})
            if len(notes) >= 8:
                break
    profile_ops = _normalize_profile_ops(value.get('profile_ops') or value.get('ops'), confidence=confidence)
    for text in tags:
        profile_ops.append({'op': 'add', 'category': 'tag_index', 'polarity': 'neutral', 'text': text, 'aliases': [], 'confidence': confidence})
    for text in traits:
        profile_ops.append({'op': 'add', 'category': 'identity', 'polarity': 'neutral', 'text': text, 'aliases': [], 'confidence': confidence})
    for text in preferences:
        profile_ops.append({'op': 'add', 'category': 'long_term_preference', 'polarity': 'neutral', 'text': text, 'aliases': [], 'confidence': confidence})
    for note in notes:
        profile_ops.append({'op': 'add', 'category': note.get('category') or 'general', 'polarity': 'neutral', 'text': note.get('text') or '', 'aliases': [], 'confidence': float(note.get('confidence', confidence) or confidence)})
    if summary_delta:
        profile_ops.append({'op': 'add', 'category': 'general', 'polarity': 'neutral', 'text': summary_delta, 'aliases': [], 'confidence': confidence})
    profile_ops = profile_ops[:8]
    reason = str(value.get('reason') or '').strip()[:120]
    if not any([profile_ops, reason]):
        return _default_impression_meta()
    return {
        'profile_ops': profile_ops,
        'confidence': confidence,
        'reason': reason,
    }


def _normalize_affinity_meta(value: Any) -> dict[str, Any] | None:
    value = _jsonish_to_value(value)
    if not isinstance(value, dict):
        return None
    raw_delta_aff = value.get('delta_affinity', value.get('delta', 0))
    raw_delta_trust = value.get('delta_trust', 0)
    try:
        delta_affinity = int(raw_delta_aff)
    except Exception:
        delta_affinity = 0
    try:
        delta_trust = int(raw_delta_trust)
    except Exception:
        delta_trust = 0
    delta_affinity = max(-3, min(3, delta_affinity))
    delta_trust = max(-3, min(3, delta_trust))
    raw_conf = value.get('confidence', 0.5)
    try:
        confidence = float(raw_conf)
    except Exception:
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))
    reason_tag = str(value.get('reason_tag', 'unclear') or 'unclear')[:40]
    reason = str(value.get('reason', '') or '')[:120]
    event_type = str(value.get('event_type', 'casual') or 'casual')[:40]
    scene_id = str(value.get('scene_id', '') or '')[:64]
    branch_flag = str(value.get('branch_flag', '') or '')[:64]
    key_memory = str(value.get('key_memory') or value.get('memory') or '').strip()[:120]
    key_memories = _normalize_string_list(value.get('key_memories') or value.get('memories'), limit=4, item_limit=120)
    cpd_raw = value.get('chapter_progress_delta', value.get('progress_delta', None))
    chapter_progress_delta = None
    if cpd_raw is not None:
        try:
            chapter_progress_delta = max(0, min(10, int(cpd_raw)))
        except Exception:
            chapter_progress_delta = None
    return {
        'delta': delta_affinity,
        'delta_affinity': delta_affinity,
        'delta_trust': delta_trust,
        'event_type': event_type,
        'scene_id': scene_id,
        'branch_flag': branch_flag,
        'chapter_progress_delta': chapter_progress_delta,
        'confidence': confidence,
        'reason_tag': reason_tag,
        'reason': reason,
        'key_memory': key_memory,
        'key_memories': key_memories,
    }


def _normalize_message_confidence_meta(value: Any) -> dict[str, Any] | None:
    value = _jsonish_to_value(value)
    if isinstance(value, (int, float, str)):
        try:
            score = float(value)
        except Exception:
            return None
        return {'score': max(0.0, min(1.0, score)), 'stance': 'uncertain', 'reason': ''}
    if not isinstance(value, dict):
        return None
    try:
        score = float(value.get('score', value.get('confidence', 0.5)) or 0.5)
    except Exception:
        score = 0.5
    score = max(0.0, min(1.0, score))
    stance = str(value.get('stance') or value.get('judgement') or 'uncertain').strip().lower()[:24] or 'uncertain'
    if stance not in {'believe', 'question', 'uncertain'}:
        stance = 'uncertain'
    reason = str(value.get('reason') or '').strip()[:120]
    return {'score': score, 'stance': stance, 'reason': reason}


def _normalize_memory_build_evidence_item(value: Any) -> dict[str, Any] | None:
    value = _jsonish_to_value(value)
    if not isinstance(value, dict):
        return None
    subject_user_id = _normalize_reply_user_id(
        value.get('subject_user_id')
        or value.get('candidate_user_id')
        or value.get('user_id')
    )
    group_id = _normalize_reply_user_id(value.get('group_id'))
    raw_ids = (
        value.get('evidence_message_ids')
        or value.get('message_ids')
        or value.get('evidence_ids')
        or []
    )
    if isinstance(raw_ids, (str, int)):
        raw_ids = [raw_ids]
    evidence_ids: list[str] = []
    seen: set[str] = set()
    if isinstance(raw_ids, list):
        for raw in raw_ids:
            mid = str(raw or '').strip()
            if not re.fullmatch(r'\d{1,20}', mid) or mid in seen:
                continue
            seen.add(mid)
            evidence_ids.append(mid)
            if len(evidence_ids) >= 8:
                break
    try:
        confidence = float(value.get('confidence', 0.0) or 0.0)
    except Exception:
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    reason = str(value.get('reason') or '').strip()[:160]
    if not subject_user_id or not group_id or not evidence_ids:
        return None
    return {
        'subject_user_id': subject_user_id,
        'group_id': group_id,
        'evidence_message_ids': evidence_ids,
        'confidence': confidence,
        'reason': reason,
    }


def _normalize_memory_build_evidence_meta(value: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
    value = _jsonish_to_value(value)
    if isinstance(value, dict) and isinstance(value.get('items'), list):
        value = value.get('items')
    if isinstance(value, list):
        out: list[dict[str, Any]] = []
        for raw in value:
            item = _normalize_memory_build_evidence_item(raw)
            if item:
                out.append(item)
            if len(out) >= 4:
                break
        return out if out else None
    item = _normalize_memory_build_evidence_item(value)
    return item if item else None


def _extract_metadata_from_any(value: Any, max_depth: int = 4) -> dict[str, Any]:
    current = value
    depth = 0
    found: dict[str, Any] = {}
    while depth < max_depth:
        if isinstance(current, dict):
            if 'user_id' in current and not found.get('user_id'):
                uid = _normalize_reply_user_id(current.get('user_id'))
                if uid:
                    found['user_id'] = uid
            if 'message_id' in current and not found.get('message_id'):
                mid = _normalize_reply_message_id(current.get('message_id'))
                if mid:
                    found['message_id'] = mid
            if 'message_confidence' in current and not isinstance(found.get('message_confidence'), dict):
                message_confidence = _normalize_message_confidence_meta(current.get('message_confidence'))
                if message_confidence:
                    found['message_confidence'] = message_confidence
            if 'affinity' in current and not isinstance(found.get('affinity'), dict):
                affinity = _normalize_affinity_meta(current.get('affinity'))
                if affinity:
                    found['affinity'] = affinity
            if 'item_changes' in current and not isinstance(found.get('item_changes'), list):
                raw_changes = _jsonish_to_value(current.get('item_changes'))
                item_changes = normalize_item_changes(raw_changes) if isinstance(raw_changes, list) else []
                found['item_changes'] = item_changes
            if 'moderation_actions' in current and not isinstance(found.get('moderation_actions'), list):
                raw_actions = _jsonish_to_value(current.get('moderation_actions'))
                moderation_actions = normalize_moderation_actions(raw_actions) if isinstance(raw_actions, list) else []
                found['moderation_actions'] = moderation_actions
            if 'impression' in current and not isinstance(found.get('impression'), dict):
                impression = _normalize_impression_meta(current.get('impression'))
                if impression:
                    found['impression'] = impression
            if 'impression_delta' in current and not isinstance(found.get('impression'), dict):
                impression = _normalize_impression_meta(current.get('impression_delta'))
                if impression:
                    found['impression'] = impression
            if 'memory_build_evidence' in current and 'memory_build_evidence' not in found:
                memory_build_evidence = _normalize_memory_build_evidence_meta(current.get('memory_build_evidence'))
                if memory_build_evidence:
                    found['memory_build_evidence'] = memory_build_evidence
            if isinstance(current.get('result'), (dict, str)):
                current = current.get('result')
                depth += 1
                continue
            if isinstance(current.get('reply'), (dict, str)):
                current = current.get('reply')
                depth += 1
                continue
            return found
        if isinstance(current, str):
            s = current.strip()
            if not s:
                return found
            peeled, _media = _peel_leading_media_directives(s)
            if peeled != s and (peeled.startswith('{') or peeled.startswith('[')):
                s = peeled
            shell = s if (s.startswith('{') or s.startswith('[')) else _find_embedded_json_shell(s)
            if shell.startswith('{') or shell.startswith('['):
                try:
                    current = json.loads(shell)
                    depth += 1
                    continue
                except Exception:
                    found.update({k: v for k, v in _extract_loose_metadata_from_text(shell).items() if k not in found})
                    return found
            return found
        return found
    return found


def detect_json_shell(text: str) -> bool:
    s = str(text or '').strip()
    if not s:
        return False
    return s.startswith('{') and any(k in s for k in ['"reply"', '"safety"', '"reason"', '"ok"'])


def _find_embedded_json_shell(text: str) -> str:
    s = str(text or '').strip()
    if not s:
        return ''
    for match in re.finditer(r'\{', s):
        candidate = s[match.start():].strip()
        if '"reply"' in candidate and any(k in candidate for k in ['"safety"', '"reason"', '"affinity"']):
            return candidate
    return ''


def _unescape_jsonish_string(value: str) -> str:
    raw = str(value or '').strip()
    if not raw:
        return ''
    try:
        return json.loads(f'"{raw}"')
    except Exception:
        return raw.replace('\\n', '\n').replace('\\r', '\r').replace('\\t', '\t').replace('\\"', '"').replace("\\'", "'").strip()


def _extract_loose_reply_text(text: str) -> str:
    s = str(text or '').strip()
    if not s:
        return ''
    # Main malformed-JSON repair path: QQMA sometimes emits a JSON shell whose
    # reply value contains unescaped human quotes, e.g. {"reply":"改成"干部群"了", "safety":"ok"}.
    # A naive quoted-string regex stops at the first inner quote and truncates
    # the visible reply. Instead, when a following top-level field exists, take
    # everything up to that field delimiter as the reply body.
    m = re.search(r'(?is)(?:^|[,{\n\r])\s*["\']?reply["\']?\s*[:：]\s*(["\'])(.*?)(?:\1\s*,\s*["\'](?:safety|reason|affinity|ok|message|metadata)["\']\s*[:：])', s)
    if m:
        return _unescape_jsonish_string(m.group(2)).strip()
    m = re.search(r'(?is)(?:^|[,{\n\r])\s*["\']?reply["\']?\s*[:：]\s*(["\'])(.*?)\1', s)
    if m:
        return _unescape_jsonish_string(m.group(2)).strip()
    m = re.search(r'(?is)(?:^|[,{\n\r])\s*["\']?reply["\']?\s*[:：]\s*([^,}\n\r]+)', s)
    if m:
        return m.group(1).strip().strip('"\'').strip()
    return s


def _extract_loose_metadata_from_text(text: str) -> dict[str, Any]:
    s = str(text or '')
    found: dict[str, Any] = {}
    m = re.search(r'(?is)["\']user_id["\']\s*[:：]\s*(["\'])(\d{5,20})\1', s)
    if m:
        uid = _normalize_reply_user_id(m.group(2))
        if uid:
            found['user_id'] = uid
    m = re.search(r'(?is)["\']message_id["\']\s*[:：]\s*(["\'])([A-Za-z0-9_.:-]{1,120})\1', s)
    if m:
        mid = _normalize_reply_message_id(m.group(2))
        if mid:
            found['message_id'] = mid
    m = re.search(r'(?is)["\']message_confidence["\']\s*[:：]\s*(["\'])(\{.*?\})\1\s*(?:[,}]|$)', s)
    if m:
        try:
            message_confidence = _normalize_message_confidence_meta(json.loads(m.group(2)))
        except Exception:
            message_confidence = None
        if message_confidence:
            found['message_confidence'] = message_confidence
    m = re.search(r'(?is)["\']message_confidence["\']\s*[:：]\s*(\{.*?\})\s*(?:[,}]|$)', s)
    if m:
        try:
            message_confidence = _normalize_message_confidence_meta(json.loads(m.group(1)))
        except Exception:
            message_confidence = None
        if message_confidence:
            found['message_confidence'] = message_confidence
    m = re.search(r'(?is)["\']affinity["\']\s*[:：]\s*(["\'])(\{.*?\})\1\s*(?:[,}]|$)', s)
    if m:
        try:
            affinity = _normalize_affinity_meta(json.loads(m.group(2)))
        except Exception:
            affinity = None
        if affinity:
            found['affinity'] = affinity
    m = re.search(r'(?is)["\']affinity["\']\s*[:：]\s*(\{.*?\})\s*(?:\}|$)', s)
    if m:
        try:
            affinity = _normalize_affinity_meta(json.loads(m.group(1)))
        except Exception:
            affinity = None
        if affinity:
            found['affinity'] = affinity
    m = re.search(r'(?is)["\']item_changes["\']\s*[:：]\s*(["\'])(\[.*?\])\1\s*(?:[,}]|$)', s)
    if m:
        try:
            item_changes = normalize_item_changes(json.loads(m.group(2)))
        except Exception:
            item_changes = []
        found['item_changes'] = item_changes
    m = re.search(r'(?is)["\']item_changes["\']\s*[:：]\s*(\[.*?\])\s*(?:[,}]|$)', s)
    if m:
        try:
            item_changes = normalize_item_changes(json.loads(m.group(1)))
        except Exception:
            item_changes = []
        if item_changes:
            found['item_changes'] = item_changes
    m = re.search(r'(?is)["\']moderation_actions["\']\s*[:：]\s*(["\'])(\[.*?\])\1\s*(?:[,}]|$)', s)
    if m:
        try:
            moderation_actions = normalize_moderation_actions(json.loads(m.group(2)))
        except Exception:
            moderation_actions = []
        found['moderation_actions'] = moderation_actions
    m = re.search(r'(?is)["\']moderation_actions["\']\s*[:：]\s*(\[.*?\])\s*(?:[,}]|$)', s)
    if m:
        try:
            moderation_actions = normalize_moderation_actions(json.loads(m.group(1)))
        except Exception:
            moderation_actions = []
        if moderation_actions:
            found['moderation_actions'] = moderation_actions
    m = re.search(r'(?is)["\'](?:impression|impression_delta)["\']\s*[:：]\s*(["\'])(\{.*?\})\1\s*(?:[,}]|$)', s)
    if m:
        try:
            impression = _normalize_impression_meta(json.loads(m.group(2)))
        except Exception:
            impression = None
        if impression:
            found['impression'] = impression
    m = re.search(r'(?is)["\'](?:impression|impression_delta)["\']\s*[:：]\s*(\{.*?\})\s*(?:[,}]|$)', s)
    if m:
        try:
            impression = _normalize_impression_meta(json.loads(m.group(1)))
        except Exception:
            impression = None
        if impression:
            found['impression'] = impression
    return found


def extract_clean_reply(value: Any, max_depth: int = 5) -> tuple[str, bool, bool, int]:
    current = value
    depth = 0
    detected = False
    while depth < max_depth:
        if isinstance(current, dict):
            detected = True
            if 'reply' in current:
                current = current.get('reply')
            elif 'result' in current:
                current = current.get('result')
            elif 'text' in current:
                current = current.get('text')
            elif 'ok' in current and 'message' in current:
                current = current.get('message')
            else:
                current = json.dumps(current, ensure_ascii=False)
            depth += 1
            continue
        if isinstance(current, str):
            s = current.strip()
            if not s:
                return '', detected, True, depth
            peeled, media_paths = _peel_leading_media_directives(s)
            if media_paths and (peeled.startswith('{') or peeled.startswith('[')):
                reply, nested_detected, blocked, nested_depth = extract_clean_reply(peeled, max_depth=max_depth - depth)
                return _append_media_directives_to_reply(reply, media_paths), True or nested_detected, blocked, depth + nested_depth
            shell = s if (s.startswith('{') or s.startswith('[')) else _find_embedded_json_shell(s)
            if shell.startswith('{') or shell.startswith('['):
                try:
                    current = json.loads(shell)
                    detected = True
                    depth += 1
                    continue
                except Exception:
                    loose = _extract_loose_reply_text(shell)
                    if detect_json_shell(shell):
                        audit('reply_json_shell_loose_unwrapped', preview=preview_text(shell, 120), output_preview=preview_text(loose, 120))
                        return loose, True, False, depth
                    return loose, detected, False, depth
            return s, detected, False, depth
        if current is None:
            return '', detected, True, depth
        return str(current).strip(), detected, False, depth
    out = str(current or '').strip()
    if detect_json_shell(out):
        loose = _extract_loose_reply_text(out)
        audit('reply_json_shell_loose_unwrapped', preview=preview_text(out, 120), output_preview=preview_text(loose, 120))
        return loose, True, False, depth
    return out, detected, False, depth


def normalize_model_reply(value: Any) -> str:
    text, detected, blocked, depth = extract_clean_reply(value)
    if detected:
        audit('reply_json_shell_detected', blocked=bool(blocked), nested_depth=depth, preview=preview_text(text, 120))
    if blocked or not str(text or '').strip():
        if not blocked:
            audit('reply_extract_failed', preview=preview_text(str(value), 120), nested_depth=depth)
        return 'NO_REPLY'
    if detected:
        audit('reply_json_shell_unwrapped', nested_depth=depth, preview=preview_text(text, 120))
    return canonicalize_cat_store_terms(str(text).strip())


def _canonical_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    raw = metadata if isinstance(metadata, dict) else {}
    out: dict[str, Any] = {}
    if raw.get('user_id'):
        out['user_id'] = str(raw.get('user_id') or '')
    if raw.get('message_id'):
        out['message_id'] = str(raw.get('message_id') or '')
    message_confidence = _normalize_message_confidence_meta(raw.get('message_confidence')) if 'message_confidence' in raw else None
    out['message_confidence'] = message_confidence if isinstance(message_confidence, dict) else _default_message_confidence_meta()
    affinity = _normalize_affinity_meta(raw.get('affinity')) if 'affinity' in raw else None
    out['affinity'] = affinity if isinstance(affinity, dict) else _default_affinity_meta()
    impression = _normalize_impression_meta(raw.get('impression')) if 'impression' in raw else None
    out['impression'] = impression if isinstance(impression, dict) else _default_impression_meta()
    raw_changes = _jsonish_to_value(raw.get('item_changes')) if 'item_changes' in raw else []
    out['item_changes'] = normalize_item_changes(raw_changes) if isinstance(raw_changes, list) else []
    raw_moderation_actions = _jsonish_to_value(raw.get('moderation_actions')) if 'moderation_actions' in raw else []
    out['moderation_actions'] = normalize_moderation_actions(raw_moderation_actions) if isinstance(raw_moderation_actions, list) else []
    memory_build_evidence = _normalize_memory_build_evidence_meta(raw.get('memory_build_evidence')) if 'memory_build_evidence' in raw else None
    if memory_build_evidence:
        out['memory_build_evidence'] = memory_build_evidence
    return out


def normalize_model_reply_with_metadata(value: Any) -> dict[str, Any]:
    text, detected, blocked, depth = extract_clean_reply(value)
    metadata = _canonical_metadata(_extract_metadata_from_any(value))
    if detected:
        audit('reply_json_shell_detected', blocked=bool(blocked), nested_depth=depth, preview=preview_text(text, 120))
    if blocked or not str(text or '').strip():
        if not blocked:
            audit('reply_extract_failed', preview=preview_text(str(value), 120), nested_depth=depth)
        return {'reply': 'NO_REPLY', 'metadata': metadata}
    if detected:
        audit('reply_json_shell_unwrapped', nested_depth=depth, preview=preview_text(text, 120))
    return {'reply': canonicalize_cat_store_terms(str(text).strip()), 'metadata': metadata}


def final_outbound_text_guard(text: str) -> str:
    value = str(text or '').strip()
    if not value:
        return FALLBACK_TEXT
    if detect_json_shell(value):
        loose = _extract_loose_reply_text(value)
        audit('reply_json_shell_loose_unwrapped', preview=preview_text(value, 120), output_preview=preview_text(loose, 120))
        return canonicalize_cat_store_terms(loose or value)
    return canonicalize_cat_store_terms(value)


def normalize_outbound_reply(value: Any) -> dict[str, Any]:
    """Fast outbound normalization without QQA output filtering.

    This is the runtime reply path for QQMA/skill output: unwrap JSON reply shells
    and honor silence tokens, but do not markdown-clean, safety-redact, truncate,
    segment, or otherwise rewrite QQMA's answer.
    """
    text, detected, blocked, depth = extract_clean_reply(value)
    if detected:
        audit('reply_json_shell_detected', blocked=bool(blocked), nested_depth=depth, preview=preview_text(text, 120))
    reply = canonicalize_cat_store_terms(str(text or '').strip())
    if blocked or not reply or reply in SILENCE_TOKENS:
        return {'reply': '', 'segments': [], 'no_reply': True, 'json_shell_detected': bool(detected)}
    if detected:
        audit('reply_json_shell_unwrapped', nested_depth=depth, preview=preview_text(reply, 120))
    return {'reply': reply, 'segments': [reply], 'no_reply': False, 'json_shell_detected': bool(detected)}
