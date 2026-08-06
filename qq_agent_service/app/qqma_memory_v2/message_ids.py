from __future__ import annotations

from typing import Any


def prompt_message_id(value: Any) -> str:
    """Return the QQ/NapCat message id that is safe to show in QQMA prompts."""
    raw = str(value or '').strip()
    if not raw:
        return ''
    if raw.isdigit():
        return raw
    for prefix in ('qqa-in-', 'napcat-in-'):
        if raw.startswith(prefix):
            suffix = raw.removeprefix(prefix).strip()
            return suffix if suffix.isdigit() else ''
    return ''


def bad_prompt_message_id(value: Any) -> bool:
    raw = str(value or '').strip()
    return bool(raw and not prompt_message_id(raw))
