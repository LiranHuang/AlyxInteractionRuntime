from __future__ import annotations

import time
from typing import Any


def event_time_seconds(body: dict[str, Any]) -> float | None:
    value = body.get('time')
    if value is None or value == '':
        return None
    try:
        event_ts = float(value)
    except (TypeError, ValueError):
        return None
    return event_ts if event_ts > 0 else None


def stale_replay_age_seconds(body: dict[str, Any], *, now: float | None = None) -> float | None:
    if str(body.get('post_type') or '') != 'message':
        return None
    event_ts = event_time_seconds(body)
    if event_ts is None:
        return None
    return float(now if now is not None else time.time()) - event_ts


def is_stale_replay_message(
    body: dict[str, Any],
    *,
    now: float | None = None,
    max_age_seconds: int = 5 * 60,
) -> bool:
    age = stale_replay_age_seconds(body, now=now)
    return age is not None and age > max_age_seconds
