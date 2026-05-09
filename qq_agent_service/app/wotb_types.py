from __future__ import annotations

from typing import Any, TypedDict


class WotbCandidate(TypedDict, total=False):
    account_id: int
    nickname: str
    canonical_nickname: str
    server: str
    region: str
    score: float
    source: str
    profile: dict[str, Any]
