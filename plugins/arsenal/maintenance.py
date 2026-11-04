from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable

from plugins.arsenal import recharge_watchdog
from alyx_interaction_runtime.app.config_service import get_state_root


STATE_PATH = get_state_root() / 'plugins' / 'arsenal' / 'maintenance.json'
_LOCK = threading.RLock()
_WATCHDOG_RUN_ONCE: Callable[..., dict[str, Any]] = recharge_watchdog.run_once


def _emit(audit: Callable[..., None] | None, event: str, **payload: Any) -> None:
    if audit is not None:
        audit(event, **payload)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _read_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        return _read_json(STATE_PATH)
    return {}


def _write_state(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(STATE_PATH)


def run_once(
    *,
    now: float | None = None,
    audit: Callable[..., None] | None = None,
) -> dict[str, Any]:
    current = time.time() if now is None else float(now)
    try:
        watchdog = _WATCHDOG_RUN_ONCE(now=current)
    except Exception as exc:
        watchdog = {'ok': False, 'error': f'{exc.__class__.__name__}: {str(exc)[:180]}'}
        _emit(audit, 'arsenal_recharge_watchdog_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
    with _LOCK:
        state = _read_state()
        # This is a read-only retirement marker. The executable scheduler and
        # retries belong exclusively to Windows Task Scheduler.
        state['catalog_update'] = {
            'owner': 'windows_task_scheduler',
            'status': 'retired_from_air_maintenance',
        }
        state['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(current))
        _write_state(state)
    return {'recharge_watchdog': watchdog, 'catalog_update': dict(state['catalog_update'])}
