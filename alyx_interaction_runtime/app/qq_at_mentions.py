from __future__ import annotations

import re

QQ_AT_RE = re.compile(r'(?<![A-Za-z0-9_])@([1-9]\d{4,11})(?!\d)')


def has_qq_at(text: str) -> bool:
    return bool(QQ_AT_RE.search(str(text or '')))
