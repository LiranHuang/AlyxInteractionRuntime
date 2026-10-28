from __future__ import annotations

# Arsenal business implementation; loaded only through the Arsenal plugin.

import time
from typing import Callable


POST_ACTION_STABILIZE_SECONDS = 2.0


def wait_post_action_stabilize(
    delay_seconds: float = POST_ACTION_STABILIZE_SECONDS,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    sleep_fn(max(0.0, float(delay_seconds)))


def wait_pre_capture_stabilize(
    delay_seconds: float = POST_ACTION_STABILIZE_SECONDS,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    sleep_fn(max(0.0, float(delay_seconds)))
