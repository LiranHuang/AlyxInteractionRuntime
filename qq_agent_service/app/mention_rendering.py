from __future__ import annotations

import re
from typing import Any


def trigger_message_segments(message_segments: list[dict] | None) -> list[dict[str, Any]]:
    """Project address facts without copying media or unrelated payloads."""
    result: list[dict[str, Any]] = []
    for segment in message_segments or []:
        if not isinstance(segment, dict):
            continue
        kind = str(segment.get('type') or '')
        if kind not in {'at', 'reply'}:
            continue
        data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
        keys = {'qq'} if kind == 'at' else {'id'}
        result.append({'type': kind, 'data': {key: str(data[key]) for key in keys if key in data and data[key] is not None}})
    return result


def trigger_text_sample(value: str) -> str:
    """Bound classifier input while retaining its prefix and suffix."""
    text = str(value or '')
    return text if len(text) <= 4096 else f'{text[:3072]}\n{text[-1024:]}'


def _segment_at_label(seg: dict[str, Any], *, user_id_labels: dict[str, str] | None = None) -> tuple[str, str]:
    data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
    qq = str(data.get('qq') or '').strip()
    labels = {str(k).strip(): str(v).strip() for k, v in (user_id_labels or {}).items() if str(k).strip() and str(v).strip()}
    name = str(data.get('name') or data.get('display') or '').strip()
    return qq, labels.get(qq) or name or qq


def render_text_with_at_mentions(
    text: str,
    message_segments: list[dict] | None,
    *,
    exclude_user_ids: set[str] | None = None,
    user_id_labels: dict[str, str] | None = None,
) -> str:
    excluded = {str(x).strip() for x in (exclude_user_ids or set()) if str(x).strip()}
    parts: list[str] = []
    for seg in message_segments or []:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get('type') or '')
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        if seg_type == 'text':
            parts.append(str(data.get('text') or ''))
        elif seg_type == 'at':
            qq, label = _segment_at_label(seg, user_id_labels=user_id_labels)
            if qq and qq in excluded:
                continue
            if label:
                parts.append(f' @{label} ')
    rendered = ''.join(parts).strip()
    return re.sub(r'\s+', ' ', rendered or str(text or '')).strip()


def render_text_preserving_context_mentions(
    text: str,
    message_segments: list[dict] | None,
    self_id: str,
    *,
    self_label: str = 'Alyx',
) -> str:
    sid = str(self_id or '').strip()
    labels = {sid: str(self_label or 'Alyx').strip() or 'Alyx'} if sid else {}
    rendered = render_text_with_at_mentions(
        text,
        message_segments,
        user_id_labels=labels,
    )
    if not rendered:
        return ''
    if sid:
        rendered = rendered.replace(f'@{sid}', f'@{labels[sid]}')
    return re.sub(r'\s+', ' ', rendered).strip()
