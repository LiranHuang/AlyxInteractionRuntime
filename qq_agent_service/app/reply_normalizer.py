from __future__ import annotations

import json
import re
from typing import Any

from qq_agent_service.app.audit_logger import audit, preview_text
from qq_agent_service.app.cat_feeding import canonicalize_cat_store_terms, normalize_item_changes

FALLBACK_TEXT = '我这边生成回复格式异常喵，请稍后再试。'
SILENCE_TOKENS = {'NO_REPLY', '__NO_REPLY__'}
MEDIA_PREFIX_RE = re.compile(r'^\s*MEDIA\s*:\s*', re.IGNORECASE)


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


def _normalize_affinity_meta(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    raw_delta = value.get('delta', 0)
    try:
        delta = int(raw_delta)
    except Exception:
        delta = 0
    if delta > 3:
        delta = 3
    if delta < -3:
        delta = -3
    raw_conf = value.get('confidence', 0.5)
    try:
        confidence = float(raw_conf)
    except Exception:
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))
    reason_tag = str(value.get('reason_tag', 'unclear') or 'unclear')[:40]
    reason = str(value.get('reason', '') or '')[:120]
    return {
        'delta': delta,
        'confidence': confidence,
        'reason_tag': reason_tag,
        'reason': reason,
    }


def _normalize_moderation_actions(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    actions: list[dict[str, Any]] = []
    for item in value[:3]:
        if not isinstance(item, dict):
            continue
        action = str(item.get('action') or '').strip().lower()
        if action != 'mute':
            continue
        user_id = _normalize_reply_user_id(item.get('user_id'))
        if not user_id:
            continue
        try:
            duration_seconds = int(item.get('duration_seconds') or item.get('duration') or 0)
        except Exception:
            duration_seconds = 0
        duration_seconds = max(60, min(600, duration_seconds))
        reason = str(item.get('reason') or '')[:120]
        actions.append({'action': 'mute', 'user_id': user_id, 'duration_seconds': duration_seconds, 'reason': reason})
    return actions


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
            if isinstance(current.get('affinity'), dict) and not isinstance(found.get('affinity'), dict):
                affinity = _normalize_affinity_meta(current.get('affinity'))
                if affinity:
                    found['affinity'] = affinity
            if isinstance(current.get('item_changes'), list) and not isinstance(found.get('item_changes'), list):
                item_changes = normalize_item_changes(current.get('item_changes'))
                if item_changes:
                    found['item_changes'] = item_changes
            if isinstance(current.get('moderation_actions'), list) and not isinstance(found.get('moderation_actions'), list):
                moderation_actions = _normalize_moderation_actions(current.get('moderation_actions'))
                if moderation_actions:
                    found['moderation_actions'] = moderation_actions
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
    m = re.search(r'(?is)["\']affinity["\']\s*[:：]\s*(\{.*?\})\s*(?:\}|$)', s)
    if m:
        try:
            affinity = _normalize_affinity_meta(json.loads(m.group(1)))
        except Exception:
            affinity = None
        if affinity:
            found['affinity'] = affinity
    m = re.search(r'(?is)["\']item_changes["\']\s*[:：]\s*(\[.*?\])\s*(?:[,}]|$)', s)
    if m:
        try:
            item_changes = normalize_item_changes(json.loads(m.group(1)))
        except Exception:
            item_changes = []
        if item_changes:
            found['item_changes'] = item_changes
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


def normalize_model_reply_with_metadata(value: Any) -> dict[str, Any]:
    text, detected, blocked, depth = extract_clean_reply(value)
    metadata = _extract_metadata_from_any(value)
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
