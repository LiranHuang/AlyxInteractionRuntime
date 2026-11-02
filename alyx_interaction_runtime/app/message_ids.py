from __future__ import annotations

import hashlib
import re
from typing import Any


def normalize_decimal_identifier(value: Any) -> str:
    """Return a bounded decimal identifier or an empty string."""
    text = str(value or '').strip()
    return text if text.isdigit() and len(text) <= 20 else ''


def prompt_message_id(value: Any) -> str:
    """Return a stable transport message ID suitable for AIR context payloads."""
    raw = str(value or '').strip()
    if not raw:
        return ''
    # Snowluma/OneBot message IDs are signed 32-bit integers. Negative values
    # are transport IDs, not internal placeholders; preserve the sign so
    # provenance survives capture, batching, and recall.
    if re.fullmatch(r'-?\d+', raw):
        return raw
    if re.fullmatch(r'qqbot:[0-9a-f]{24}', raw):
        return raw
    if raw.startswith('ROBOT1.0_'):
        digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]
        return f'qqbot:{digest}'
    for prefix in ('alyx-in-', 'snowluma-in-'):
        if raw.startswith(prefix):
            suffix = raw.removeprefix(prefix).strip()
            return suffix if re.fullmatch(r'-?\d+', suffix) else ''
    return ''


def bad_prompt_message_id(value: Any) -> bool:
    raw = str(value or '').strip()
    return bool(raw and not prompt_message_id(raw))
