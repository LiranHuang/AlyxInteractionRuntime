"""Cross-workflow mutex for the one QQMA/WoT Blitz desktop resource."""
from __future__ import annotations

import contextlib
import threading
from pathlib import Path
from typing import Iterator
from alyx_interaction_runtime.app.config_service import get_state_root


ALYX_ROOT = Path(__file__).resolve().parents[2]
LOCK_PATH = get_state_root() / 'qqma_desktop_lane.lock'
_THREAD_LOCK = threading.RLock()


@contextlib.contextmanager
def locked() -> Iterator[None]:
    """Serialize catalog and recharge admission across AIR processes."""
    with _THREAD_LOCK:
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOCK_PATH.open('a+', encoding='utf-8') as handle:
            try:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            except ImportError:  # Windows unit tests retain thread safety.
                fcntl = None  # type: ignore[assignment]
            try:
                yield
            finally:
                if 'fcntl' in locals() and fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
