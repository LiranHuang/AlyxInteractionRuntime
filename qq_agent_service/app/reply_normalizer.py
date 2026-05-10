from __future__ import annotations

import json
from typing import Any

from qq_agent_service.app.audit_logger import audit, preview_text

FALLBACK_TEXT = '我这边生成回复格式异常喵，请稍后再试。'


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


def _extract_affinity_from_any(value: Any, max_depth: int = 4) -> dict[str, Any] | None:
    current = value
    depth = 0
    while depth < max_depth:
        if isinstance(current, dict):
            if isinstance(current.get('affinity'), dict):
                return _normalize_affinity_meta(current.get('affinity'))
            if isinstance(current.get('result'), (dict, str)):
                current = current.get('result')
                depth += 1
                continue
            if isinstance(current.get('reply'), (dict, str)):
                current = current.get('reply')
                depth += 1
                continue
            return None
        if isinstance(current, str):
            s = current.strip()
            if not s:
                return None
            if s.startswith('{') or s.startswith('['):
                try:
                    current = json.loads(s)
                    depth += 1
                    continue
                except Exception:
                    return None
            return None
        return None
    return None


def detect_json_shell(text: str) -> bool:
    s = str(text or '').strip()
    if not s:
        return False
    return s.startswith('{') and any(k in s for k in ['"reply"', '"safety"', '"reason"', '"ok"'])


def _try_decode_leading_json_shell(text: str) -> tuple[Any, str] | None:
    s = str(text or '').strip()
    if not s or s[0] not in '{[':
        return None
    try:
        value, end = json.JSONDecoder().raw_decode(s)
    except Exception:
        return None
    suffix = s[end:].strip()
    return value, suffix


def _merge_unwrapped_with_suffix(unwrapped: str, suffix: str) -> str:
    left = str(unwrapped or '').strip()
    right = str(suffix or '').strip()
    if left and right:
        return f'{left}\n\n{right}'
    return left or right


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
            if s.startswith('{') or s.startswith('['):
                try:
                    current = json.loads(s)
                    detected = True
                    depth += 1
                    continue
                except Exception:
                    leading = _try_decode_leading_json_shell(s)
                    if leading is not None:
                        decoded, suffix = leading
                        if isinstance(decoded, dict) and any(k in decoded for k in ['reply', 'result', 'text']):
                            remaining_depth = max(1, max_depth - depth - 1)
                            unwrapped, _, blocked, _ = extract_clean_reply(decoded, max_depth=remaining_depth)
                            if blocked:
                                return unwrapped, True, True, depth
                            suffix_text = suffix
                            if suffix_text.startswith('{') or suffix_text.startswith('['):
                                suffix_unwrapped, suffix_detected, suffix_blocked, _ = extract_clean_reply(suffix_text, max_depth=remaining_depth)
                                if suffix_detected and not suffix_blocked:
                                    suffix_text = suffix_unwrapped
                            return _merge_unwrapped_with_suffix(unwrapped, suffix_text), True, False, depth + 1
                    if detect_json_shell(s):
                        audit('reply_json_shell_blocked', preview=preview_text(s, 120))
                        return FALLBACK_TEXT, True, True, depth
                    return s, detected, False, depth
            return s, detected, False, depth
        if current is None:
            return '', detected, True, depth
        return str(current).strip(), detected, False, depth
    out = str(current or '').strip()
    if detect_json_shell(out):
        audit('reply_json_shell_blocked', preview=preview_text(out, 120))
        return FALLBACK_TEXT, True, True, depth
    return out, detected, False, depth


def normalize_model_reply(value: Any) -> str:
    text, detected, blocked, depth = extract_clean_reply(value)
    if detected:
        audit('reply_json_shell_detected', blocked=bool(blocked), nested_depth=depth, preview=preview_text(text, 120))
    if blocked or not str(text or '').strip():
        if not blocked:
            audit('reply_extract_failed', preview=preview_text(str(value), 120), nested_depth=depth)
        return FALLBACK_TEXT
    if detected:
        audit('reply_json_shell_unwrapped', nested_depth=depth, preview=preview_text(text, 120))
    return str(text).strip()


def normalize_model_reply_with_metadata(value: Any) -> dict[str, Any]:
    text, detected, blocked, depth = extract_clean_reply(value)
    affinity = _extract_affinity_from_any(value)
    if detected:
        audit('reply_json_shell_detected', blocked=bool(blocked), nested_depth=depth, preview=preview_text(text, 120))
    if blocked or not str(text or '').strip():
        if not blocked:
            audit('reply_extract_failed', preview=preview_text(str(value), 120), nested_depth=depth)
        return {'reply': FALLBACK_TEXT, 'metadata': {'affinity': affinity}}
    if detected:
        audit('reply_json_shell_unwrapped', nested_depth=depth, preview=preview_text(text, 120))
    return {'reply': str(text).strip(), 'metadata': {'affinity': affinity}}


def final_outbound_text_guard(text: str) -> str:
    value = str(text or '').strip()
    if not value:
        return FALLBACK_TEXT
    if detect_json_shell(value):
        audit('reply_json_shell_blocked', preview=preview_text(value, 120))
        return FALLBACK_TEXT
    return value
