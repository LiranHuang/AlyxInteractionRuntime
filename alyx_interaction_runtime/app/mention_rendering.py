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
        if kind not in {'at', 'reply', 'poke'}:
            continue
        data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
        keys = {'id'} if kind == 'reply' else {'qq'}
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
) -> str:
    """Return the provider's original text without rewriting mention identity.

    ``message_segments`` and ``self_id`` remain separate structured facts used
    for trigger detection.  They must never be projected back into the user's
    text with a fixed bot label: one AIR image can serve accounts with different
    identities, and the SnowLuma field is the canonical representation.
    """
    del message_segments, self_id
    return str(text or '')


def render_group_observation_text(
    text: str,
    message_segments: list[dict],
    self_id: str,
    image_sources: list[dict],
    *,
    include_stickers: bool,
    message_id: str,
) -> str:
    """Render one normalized observation shared by memory and interaction plugins."""
    clean = render_text_preserving_context_mentions(text, message_segments, self_id)
    if clean in {'[图片]', '[CQ:image]', '【图片】', '图片'}:
        clean = ''
    if include_stickers and any(
        isinstance(segment, dict)
        and str(segment.get('type') or '').strip().lower() in {'face', 'mface', 'marketface', 'market_face'}
        for segment in message_segments
    ):
        clean = (clean + ' {sticker}').strip()
    facts = [
        item
        for item in image_sources
        if isinstance(item, dict) and str(item.get('path') or '').strip()
    ]
    for index, item in enumerate(facts, start=1):
        label = '图片' if len(facts) == 1 else f'图片{index}'
        image_index = int(item.get('index') or (index - 1) or 0)
        ref = f'qq_image:{message_id}:{image_index}' if message_id else f'qq_image:{image_index}'
        clean = (clean + f' {label}:[media_ref={ref}]').strip()
    return re.sub(r'\s+', ' ', clean).strip()


def group_observation_contains_sensitive_text(text: str) -> bool:
    value = str(text or '').lower()
    return any(
        word in value
        for word in ('token', 'password', '密码', 'cookie', 'auth-profile', '登录码', '2fa', '私钥')
    ) or bool(re.search(r'[A-Za-z0-9+/]{80,}={0,2}', str(text or '')))
