from __future__ import annotations

import json
import re
from typing import Any

from qq_agent_service.app.audit_logger import audit, preview_text
FALLBACK_TEXT = '我这边生成回复格式异常喵，请稍后再试。'
SILENCE_TOKENS = {'NO_REPLY', '__NO_REPLY__'}
MEDIA_PREFIX_RE = re.compile(r'^\s*MEDIA\s*:\s*', re.IGNORECASE)
MEDIA_DIRECTIVE_RE = re.compile(r'^\s*MEDIA\s*:\s*(.+?)\s*$', re.IGNORECASE)
AUDIO_DIRECTIVE_RE = re.compile(r'^\s*AUDIO\s*:\s*(.+?)\s*$', re.IGNORECASE)
CORRUPTED_SILENCE_PREFIX_RE = re.compile(r'^(?:NO_REPLY|__NO_REPLY__)\s*(?P<suffix>.+)$', re.IGNORECASE | re.DOTALL)
CONTRACT_FIELD_AFTER_SILENCE_RE = re.compile(
    r'''^[\s"'`,;:{}\[\]\\]*["']?(?:'''
    r'user_id|message_id|message_confidence|safety|reason|scene|affinity|impression|'
    r'item_changes|moderation_actions|memory_build_evidence|meme_learning|metadata'
    r''')["']?\s*[:：]''',
    re.IGNORECASE | re.DOTALL,
)

DEFAULT_MESSAGE_CONFIDENCE_META: dict[str, Any] = {
    'score': 0.5,
    'stance': 'uncertain',
}
def _default_message_confidence_meta() -> dict[str, Any]:
    return dict(DEFAULT_MESSAGE_CONFIDENCE_META)


def _metadata_action_list(value: Any) -> list[dict[str, Any]]:
    """Keep model action objects intact; moderation validates them at execution."""
    return [dict(item) for item in value if isinstance(item, dict)][:8] if isinstance(value, list) else []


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


def _bounded_opaque_metadata(value: Any, *, max_bytes: int = 8_000) -> Any | None:
    """Carry bounded model metadata without interpreting a plugin's schema.

    Reply extraction is framework work.  The schema and aliases of output
    fields such as ``scene``, ``affinity`` and ``item_changes`` belong to their
    respective plugins, so this helper deliberately performs no domain
    normalization beyond JSON serializability and a size bound.
    """
    candidate = _jsonish_to_value(value)
    try:
        encoded = json.dumps(candidate, ensure_ascii=False, separators=(',', ':'))
    except (TypeError, ValueError):
        return None
    if len(encoded.encode('utf-8')) > max_bytes:
        return None
    try:
        return json.loads(encoded)
    except Exception:
        return None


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


def _audio_only_reply(text: str) -> str:
    """Keep ordered standalone media directives when a reply contains audio."""
    body = str(text or '').strip()
    directives: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    has_audio = False
    for line in body.splitlines():
        media_match = MEDIA_DIRECTIVE_RE.match(line)
        audio_match = AUDIO_DIRECTIVE_RE.match(line)
        if not media_match and not audio_match:
            continue
        prefix = 'MEDIA' if media_match else 'AUDIO'
        match = media_match or audio_match
        value = str(match.group(1) or '').strip().strip('"\'')
        key = (prefix, value)
        if not value or key in seen:
            continue
        seen.add(key)
        directives.append(key)
        has_audio = has_audio or prefix == 'AUDIO'
    if not has_audio:
        return body
    return '\n'.join(f'{prefix}:{path}' for prefix, path in directives)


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


def _normalize_message_confidence_meta(value: Any) -> dict[str, Any] | None:
    value = _jsonish_to_value(value)
    if isinstance(value, (int, float, str)):
        try:
            score = float(value)
        except Exception:
            return None
        return {'score': max(0.0, min(1.0, score)), 'stance': 'uncertain'}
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
    return {'score': score, 'stance': stance}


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
            nested_metadata = current.get('metadata') if isinstance(current.get('metadata'), dict) else {}
            for candidate in (current, nested_metadata):
                if not candidate:
                    continue
                if 'reason' in candidate and 'reason' not in found:
                    found['reason'] = str(candidate.get('reason') or '').strip()[:160]
                for safety_key in ('canonical_safety_verdict', 'safety_verdict', 'moderation_verdict', 'canonical_moderation'):
                    if safety_key in candidate and 'canonical_safety_verdict' not in found:
                        found['canonical_safety_verdict'] = candidate.get(safety_key)
                if 'user_id' in candidate and not found.get('user_id'):
                    uid = _normalize_reply_user_id(candidate.get('user_id'))
                    if uid:
                        found['user_id'] = uid
                if 'message_id' in candidate and not found.get('message_id'):
                    mid = _normalize_reply_message_id(candidate.get('message_id'))
                    if mid:
                        found['message_id'] = mid
                if 'message_confidence' in candidate and not isinstance(found.get('message_confidence'), dict):
                    message_confidence = _normalize_message_confidence_meta(candidate.get('message_confidence'))
                    if message_confidence:
                        found['message_confidence'] = message_confidence
                # These three values are opaque at the AIR boundary.  Their
                # schema, aliases, defaults and mutation policy are owned by
                # the opted-in output plugins.
                for plugin_key in ('scene', 'affinity', 'item_changes'):
                    if plugin_key in candidate and plugin_key not in found:
                        opaque = _bounded_opaque_metadata(candidate.get(plugin_key))
                        if opaque is not None:
                            found[plugin_key] = opaque
                if 'moderation_actions' in candidate and not isinstance(found.get('moderation_actions'), list):
                    raw_actions = _jsonish_to_value(candidate.get('moderation_actions'))
                    moderation_actions = _metadata_action_list(raw_actions)
                    found['moderation_actions'] = moderation_actions
                if 'memory_build_evidence' in candidate and 'memory_build_evidence' not in found:
                    memory_build_evidence = _normalize_memory_build_evidence_meta(candidate.get('memory_build_evidence'))
                    if memory_build_evidence:
                        found['memory_build_evidence'] = memory_build_evidence
                if 'meme_learning' in candidate and 'meme_learning' not in found and isinstance(candidate.get('meme_learning'), dict):
                    found['meme_learning'] = candidate.get('meme_learning')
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


def _looks_like_corrupted_silence_output(text: str) -> bool:
    """Recognize a truncated QQMA contract that starts with a silence token.

    A partially emitted JSON object can lose its opening ``{"reply":"`` and
    leave text such as ``NO_REPLY\"\"\"message_confidence\": {...}``.  It is not
    a user-facing answer: delivering it leaks contract metadata and defeats the
    silence token.  Only suppress a suffix that starts like a known contract
    field so legitimate prose mentioning NO_REPLY still passes through.
    """
    match = CORRUPTED_SILENCE_PREFIX_RE.match(str(text or '').strip())
    return bool(match and CONTRACT_FIELD_AFTER_SILENCE_RE.match(match.group('suffix')))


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
    for name, opening, closing in (
        ('message_confidence', r'\{', r'\}'),
        ('scene', r'\{', r'\}'),
        ('affinity', r'\{', r'\}'),
        ('item_changes', r'\[', r'\]'),
    ):
        # Recovery for a malformed but still bounded JSON shell.  This only
        # restores JSON structure; domain plugins own field normalization.
        for pattern in (
            rf'(?is)["\']{name}["\']\s*[:：]\s*(["\'])({opening}.*?{closing})\1\s*(?:[,}}]|$)',
            rf'(?is)["\']{name}["\']\s*[:：]\s*({opening}.*?{closing})\s*(?:[,}}]|$)',
        ):
            match = re.search(pattern, s)
            if not match:
                continue
            raw = match.group(2) if match.lastindex == 2 else match.group(1)
            try:
                parsed = json.loads(raw)
            except Exception:
                continue
            opaque = _bounded_opaque_metadata(parsed)
            if opaque is not None:
                if name == 'message_confidence':
                    normalized = _normalize_message_confidence_meta(opaque)
                    if normalized:
                        found[name] = normalized
                else:
                    found[name] = opaque
            break
    m = re.search(r'(?is)["\']moderation_actions["\']\s*[:：]\s*(["\'])(\[.*?\])\1\s*(?:[,}]|$)', s)
    if m:
        try:
            moderation_actions = _metadata_action_list(json.loads(m.group(2)))
        except Exception:
            moderation_actions = []
        found['moderation_actions'] = moderation_actions
    m = re.search(r'(?is)["\']moderation_actions["\']\s*[:：]\s*(\[.*?\])\s*(?:[,}]|$)', s)
    if m:
        try:
            moderation_actions = _metadata_action_list(json.loads(m.group(1)))
        except Exception:
            moderation_actions = []
        if moderation_actions:
            found['moderation_actions'] = moderation_actions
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
            if _looks_like_corrupted_silence_output(s):
                audit('reply_corrupted_silence_fragment_suppressed', preview=preview_text(s, 120))
                return 'NO_REPLY', True, False, depth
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
    return _audio_only_reply(str(text))


def _canonical_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    raw = metadata if isinstance(metadata, dict) else {}
    out: dict[str, Any] = {}
    if raw.get('user_id'):
        out['user_id'] = str(raw.get('user_id') or '')
    if raw.get('message_id'):
        out['message_id'] = str(raw.get('message_id') or '')
    out['reason'] = str(raw.get('reason') or '').strip()[:160]
    message_confidence = _normalize_message_confidence_meta(raw.get('message_confidence')) if 'message_confidence' in raw else None
    out['message_confidence'] = message_confidence if isinstance(message_confidence, dict) else _default_message_confidence_meta()
    for plugin_key in ('scene', 'affinity', 'item_changes'):
        if plugin_key not in raw:
            continue
        opaque = _bounded_opaque_metadata(raw.get(plugin_key))
        if opaque is not None:
            out[plugin_key] = opaque
    raw_moderation_actions = _jsonish_to_value(raw.get('moderation_actions')) if 'moderation_actions' in raw else []
    out['moderation_actions'] = _metadata_action_list(raw_moderation_actions)
    # Emit one bounded safety binding; never pass model-private safety fields.
    safety_value = next((raw.get(key) for key in ('canonical_safety_verdict', 'safety_verdict', 'moderation_verdict', 'canonical_moderation') if key in raw), None)
    if isinstance(safety_value, (str, int, float, bool)):
        out['canonical_safety_verdict'] = str(safety_value).strip()[:80]
    elif isinstance(safety_value, dict):
        verdict: dict[str, Any] = {}
        for name in ('decision', 'verdict', 'action', 'classification', 'category', 'risk', 'label', 'allowed', 'safe', 'is_safe'):
            if name not in safety_value:
                continue
            item = safety_value[name]
            if isinstance(item, (str, int, float, bool)):
                verdict[name] = str(item).strip()[:80] if isinstance(item, str) else item
            elif isinstance(item, list):
                verdict[name] = [str(x).strip()[:80] for x in item[:8] if isinstance(x, (str, int, float, bool))]
        if verdict:
            out['canonical_safety_verdict'] = verdict
    memory_build_evidence = _normalize_memory_build_evidence_meta(raw.get('memory_build_evidence')) if 'memory_build_evidence' in raw else None
    if memory_build_evidence:
        out['memory_build_evidence'] = memory_build_evidence
    # QQMA may explicitly propose reusable group speech style/meme candidates.
    # Keep this extension bounded and structured; persistence/safety decisions
    # remain owned by plugins.meme_learning.runtime.
    for key in ('meme_learning',):
        value = _jsonish_to_value(raw.get(key)) if key in raw else None
        if not isinstance(value, dict):
            continue
        proposals = value.get('proposals', value.get('candidates', []))
        clean: list[dict[str, Any]] = []
        if isinstance(proposals, list):
            for item in proposals[:8]:
                if not isinstance(item, dict):
                    continue
                row: dict[str, Any] = {}
                for name in ('kind', 'decision', 'expression_rule', 'usage_context', 'safety_classification'):
                    if name in item:
                        row[name] = str(item.get(name) or '').strip()[:500]
                if 'confidence' in item:
                    try:
                        row['confidence'] = max(0.0, min(1.0, float(item['confidence'])))
                    except (TypeError, ValueError):
                        pass
                for name in ('evidence', 'reason'):
                    if name in item and isinstance(item[name], str):
                        row[name] = item[name].strip()[:500]
                ids = item.get('evidence_message_ids')
                if isinstance(ids, list):
                    row['evidence_message_ids'] = [str(x).strip()[:80] for x in ids[:8] if re.fullmatch(r'\d{1,20}', str(x).strip())]
                for name in ('avoid_contexts', 'forbidden_contexts'):
                    values = _normalize_string_list(item.get(name), limit=8, item_limit=240)
                    if values:
                        row[name] = values
                if row.get('kind') and row.get('expression_rule'):
                    clean.append(row)
        out[key] = {'learn': bool(value.get('learn', True)), 'decision': str(value.get('decision') or '')[:24], 'proposals': clean}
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
    return {'reply': _audio_only_reply(str(text)), 'metadata': metadata}


def final_outbound_text_guard(text: str) -> str:
    value = str(text or '').strip()
    if not value:
        return FALLBACK_TEXT
    if detect_json_shell(value):
        loose = _extract_loose_reply_text(value)
        audit('reply_json_shell_loose_unwrapped', preview=preview_text(value, 120), output_preview=preview_text(loose, 120))
        return _audio_only_reply(loose or value)
    return _audio_only_reply(value)


def normalize_outbound_reply(value: Any) -> dict[str, Any]:
    """Fast outbound normalization without QQA output filtering.

    This is the runtime reply path for QQMA/skill output: unwrap JSON reply shells
    and honor silence tokens, but do not markdown-clean, safety-redact, truncate,
    segment, or otherwise rewrite QQMA's answer.
    """
    text, detected, blocked, depth = extract_clean_reply(value)
    if detected:
        audit('reply_json_shell_detected', blocked=bool(blocked), nested_depth=depth, preview=preview_text(text, 120))
    reply = _audio_only_reply(str(text or ''))
    if blocked or not reply or reply in SILENCE_TOKENS:
        return {'reply': '', 'segments': [], 'no_reply': True, 'json_shell_detected': bool(detected)}
    if detected:
        audit('reply_json_shell_unwrapped', nested_depth=depth, preview=preview_text(reply, 120))
    return {'reply': reply, 'segments': [reply], 'no_reply': False, 'json_shell_detected': bool(detected)}
