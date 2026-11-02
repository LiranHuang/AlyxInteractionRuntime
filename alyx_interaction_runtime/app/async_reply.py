from __future__ import annotations

import threading
from collections import defaultdict

from alyx_interaction_runtime.app.config_service import load_runtime_config
from alyx_interaction_runtime.app.manager_client import classify_task_type
from alyx_interaction_runtime.app.state import model_conversation_key

_LOCK = threading.Lock()
_RUNNING: dict[str, int] = defaultdict(int)


def load_config() -> dict:
    return load_runtime_config()


def should_async(scene: str, content: str, user_id: str | None, group_id: str | None, skip_cache: bool = False) -> tuple[bool, str, str, bool]:
    # Legacy deferred replies bypassed QQMA's canonical prompt and delivery path.
    return False, classify_task_type(content), model_conversation_key(user_id, group_id), False


def try_acquire(conversation_id: str) -> bool:
    max_running = int((load_config().get('async_reply', {}) or {}).get('max_concurrent_per_conversation', 1) or 1)
    if max_running < 1:
        max_running = 1
    with _LOCK:
        current = int(_RUNNING.get(conversation_id, 0) or 0)
        if current >= max_running:
            return False
        _RUNNING[conversation_id] = current + 1
        return True


def release(conversation_id: str) -> None:
    with _LOCK:
        current = int(_RUNNING.get(conversation_id, 0) or 0)
        if current <= 1:
            _RUNNING.pop(conversation_id, None)
        else:
            _RUNNING[conversation_id] = current - 1
