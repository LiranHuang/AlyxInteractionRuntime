from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from plugins.arsenal import arsenal_catalog_update_runner, recharge_watchdog
from alyx_interaction_runtime.app.config_service import get_state_root


ALYX_ROOT = Path(__file__).resolve().parents[2]
STATE_PATH = get_state_root() / 'plugins' / 'arsenal' / 'maintenance.json'
LEGACY_STATE_PATH = get_state_root() / 'qqma_proactive_scheduler.json'
CATALOG_UPDATE_HOUR = 15
CATALOG_UPDATE_MINUTE = 10
CATALOG_UPDATE_WEEKDAYS = frozenset(range(7))
CATALOG_UPDATE_RETRY_SECONDS = 300
BEIJING_TZ = ZoneInfo('Asia/Shanghai')
_LOCK = threading.RLock()
_RUNNER: Any = arsenal_catalog_update_runner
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
    legacy = _read_json(LEGACY_STATE_PATH)
    catalog = legacy.get('arsenal_catalog_update')
    return {'catalog_update': dict(catalog)} if isinstance(catalog, dict) else {}


def _write_state(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(STATE_PATH)


def _catalog_marker_still_blocks_today(
    state: dict[str, Any],
    *,
    run_key: str,
    runner: Any,
) -> bool:
    last_started_run_key = str(state.get('last_started_run_key') or '')
    last_start_result = state.get('last_start_result')
    marker_matches = last_started_run_key == run_key or last_started_run_key.startswith(f'{run_key}T')
    run_id = str(last_start_result.get('run_id') or '').strip() if isinstance(last_start_result, dict) else ''
    if marker_matches and isinstance(last_start_result, dict) and bool(last_start_result.get('started')) and run_id:
        try:
            if runner.active_run_id() == run_id:
                return True
            if runner.catalog_run_retry_suppressed(run_id):
                state['last_retry_suppressed_result'] = {
                    **last_start_result,
                    'reason': 'catalog_run_explicitly_aborted_by_operator',
                }
                state.pop('retry_needed', None)
                state.pop('last_incomplete_result', None)
                return True
            marker_finalized = runner.catalog_run_finalized(run_id)
        except Exception as exc:
            state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
            return True
        if marker_finalized and (
            run_key.startswith('force:')
            or last_start_result.get('schedule_window_qualified') is True
        ):
            return True
    else:
        marker_finalized = False
    try:
        adopted_run_id = (
            '' if run_key.startswith('force:') else
            runner.successful_catalog_run_for_beijing_date(
                run_key,
                not_before_hour=CATALOG_UPDATE_HOUR,
                not_before_minute=CATALOG_UPDATE_MINUTE,
            )
        )
    except Exception as exc:
        state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        return True
    if adopted_run_id:
        state['last_start_result'] = {
            'run_id': adopted_run_id,
            'started': True,
            'submitted': True,
            'reason': 'adopted_same_day_post_schedule_successful_run',
            'schedule_window_qualified': True,
        }
        state['last_started_run_key'] = run_key
        state.pop('last_failure_result', None)
        state.pop('last_incomplete_result', None)
        state.pop('retry_needed', None)
        state.pop('last_error', None)
        return True
    if marker_matches and marker_finalized:
        state['last_ignored_pre_schedule_success'] = {
            'run_id': run_id,
            'reason': 'successful_run_began_before_schedule_window',
        }
        state.pop('last_started_run_key', None)
        return False
    if not marker_matches:
        return False
    if not isinstance(last_start_result, dict) or not bool(last_start_result.get('started')):
        state['last_failure_result'] = dict(last_start_result) if isinstance(last_start_result, dict) else {}
        state['retry_needed'] = True
        state.pop('last_started_run_key', None)
        return False
    if not run_id:
        return True
    state['last_incomplete_result'] = {
        **last_start_result,
        'reason': 'catalog_run_not_finalized_and_not_active_retry_due',
    }
    state['retry_needed'] = True
    state.pop('last_started_run_key', None)
    return False


def _process_catalog_update(
    data: dict[str, Any],
    now: float,
    *,
    runner: Any | None = None,
    audit: Callable[..., None] | None = None,
) -> dict[str, Any]:
    state = data.setdefault('arsenal_catalog_update', {})
    if not isinstance(state, dict):
        state = {}
        data['arsenal_catalog_update'] = state
    runner = _RUNNER if runner is None else runner
    dt = datetime.fromtimestamp(now, BEIJING_TZ)
    force_request_id = str(state.get('force_request_id') or '').strip()
    forced = bool(force_request_id)
    if not forced and (
        dt.weekday() not in CATALOG_UPDATE_WEEKDAYS
        or (dt.hour, dt.minute) < (CATALOG_UPDATE_HOUR, CATALOG_UPDATE_MINUTE)
    ):
        return data
    run_key = f'force:{force_request_id}' if forced else dt.strftime('%Y-%m-%d')
    if not forced:
        try:
            aborted_run_id = runner.operator_aborted_catalog_run_for_beijing_date(run_key)
        except Exception as exc:
            state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
            return data
        if aborted_run_id:
            state['last_retry_suppressed_result'] = {
                'run_id': aborted_run_id,
                'reason': 'catalog_run_explicitly_aborted_by_operator',
            }
            state['last_started_run_key'] = run_key
            state.pop('retry_needed', None)
            state.pop('last_incomplete_result', None)
            return data
    if _catalog_marker_still_blocks_today(state, run_key=run_key, runner=runner):
        return data
    last_attempt_run_key = str(state.get('last_attempt_run_key') or '')
    last_attempt_at = float(state.get('last_attempt_at') or 0)
    if last_attempt_run_key == run_key and now - last_attempt_at < CATALOG_UPDATE_RETRY_SECONDS:
        return data
    state['last_attempt_run_key'] = run_key
    state['last_attempt_at'] = now
    try:
        result = runner.start_catalog_update()
    except Exception as exc:
        state['last_error'] = f'{exc.__class__.__name__}: {str(exc)[:180]}'
        state['last_failure_result'] = {'reason': state['last_error'], 'started': False, 'submitted': False}
        _emit(audit, 'arsenal_catalog_update_schedule_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        return data
    start_result = {
        'run_id': str(result.get('run_id') or ''),
        'task_id': str(result.get('task_id') or ''),
        'started': bool(result.get('started')),
        'submitted': bool(result.get('submitted')),
        'reason': str(result.get('reason') or ''),
        'schedule_window_qualified': not forced,
    }
    if not start_result['started']:
        state['last_failure_result'] = start_result
        state['last_error'] = start_result['reason'] or 'catalog_update_start_rejected'
        state['retry_needed'] = True
        if forced:
            state.pop('force_request_id', None)
            state.pop('force_requested_at', None)
        _emit(audit, 'arsenal_catalog_update_schedule_failed', **start_result)
        return data
    state['last_started_run_key'] = run_key
    state['last_start_result'] = start_result
    if forced:
        state.pop('force_request_id', None)
        state.pop('force_requested_at', None)
    state.pop('last_error', None)
    state.pop('retry_needed', None)
    state.pop('last_failure_result', None)
    _emit(audit, 'arsenal_catalog_update_schedule_started', **start_result)
    return data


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
        wrapper = {'arsenal_catalog_update': dict(state.get('catalog_update') or {})}
        _process_catalog_update(wrapper, current, audit=audit)
        state['catalog_update'] = wrapper['arsenal_catalog_update']
        state['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(current))
        _write_state(state)
    return {'recharge_watchdog': watchdog, 'catalog_update': dict(state['catalog_update'])}
