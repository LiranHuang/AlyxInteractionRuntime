from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from qq_agent_service.app import arsenal_orders, qqma_recharge_dispatcher
from qq_agent_service.app.audit_logger import audit


QQAGENT_ROOT = Path(__file__).resolve().parents[2]
RUN_ARTIFACT_ROOT = QQAGENT_ROOT / 'artifacts' / 'qqma_recharge_runs'
STATE_PATH = QQAGENT_ROOT / 'qq_agent_service' / 'state' / 'qqma_recharge_watchdog.json'
IDLE_SLA_SECONDS = 45
FIRST_ACTION_IDLE_SLA_SECONDS = 15
REPOKE_SECONDS = 45
MAX_TASK_AGE_SECONDS = 7200
ACTIVE_RUNNER_STATUSES = {'qqma_tool_loop_submitted'}
TERMINAL_ORDER_STATUSES = {'cancelled', 'completed'}
TERMINAL_REPORT_STATUSES = {
    'purchase_completed',
    'authorization_click_skipped_no_purchase',
    'authorization_test_completed_no_purchase',
    'aborted_by_qqma',
    'product_out_of_stock',
    'order_cancelled_by_operator',
}
WATCHDOG_ENABLED = False


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _write_state(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    tmp.replace(STATE_PATH)


def _read_state() -> dict[str, Any]:
    return _read_json(STATE_PATH) if STATE_PATH.exists() else {}


def _safe_task_id_from_dispatch(path: Path, dispatch: dict[str, Any]) -> str:
    task_id = str(dispatch.get('task_id') or '').strip()
    if task_id:
        return ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '_' for ch in task_id)
    name = path.name
    return name[:-len('_dispatch.json')] if name.endswith('_dispatch.json') else path.stem


def _latest_action(history_dir: Path) -> tuple[str, float, str]:
    newest: Path | None = None
    for path in history_dir.glob('*.json') if history_dir.exists() else []:
        if newest is None or path.stat().st_mtime > newest.stat().st_mtime:
            newest = path
    if newest is None:
        return '', 0.0, 'none'
    action = newest.name.split('_', 1)[-1].removesuffix('_tool.json').removesuffix('.json')
    source = 'qqma_tool' if newest.name.endswith('_tool.json') else 'runner_bootstrap'
    return action, newest.stat().st_mtime, source


def _idle_sla_seconds(dispatch: dict[str, Any], *, last_action_source: str) -> float:
    control = dispatch.get('qqma_runner_control') if isinstance(dispatch.get('qqma_runner_control'), dict) else {}
    try:
        sla = float(control.get('decision_sla_seconds') or dispatch.get('decision_sla_seconds') or IDLE_SLA_SECONDS)
    except (TypeError, ValueError):
        sla = float(IDLE_SLA_SECONDS)
    if last_action_source != 'qqma_tool':
        return min(sla, float(FIRST_ACTION_IDLE_SLA_SECONDS))
    return sla


def _is_terminal(task_safe_id: str, dispatch: dict[str, Any]) -> bool:
    order_id = str(dispatch.get('source_order_id') or '').strip()
    order = arsenal_orders.get_order(order_id) if order_id else {}
    if isinstance(order, dict) and str(order.get('status') or '') in TERMINAL_ORDER_STATUSES:
        return True
    report = _read_json(RUN_ARTIFACT_ROOT / f'{task_safe_id}_intervention_report.json')
    if str(report.get('status') or '') in TERMINAL_REPORT_STATUSES:
        return True
    return False


def _candidate_idle_task(path: Path, *, now: float) -> dict[str, Any] | None:
    dispatch = _read_json(path)
    if not dispatch:
        return None
    task_safe_id = _safe_task_id_from_dispatch(path, dispatch)
    status = _read_json(RUN_ARTIFACT_ROOT / f'{task_safe_id}_runner_status.json')
    if str(status.get('status') or '') not in ACTIVE_RUNNER_STATUSES:
        return None
    if _is_terminal(task_safe_id, dispatch):
        return None
    started_at = path.stat().st_mtime
    if now - started_at > MAX_TASK_AGE_SECONDS:
        return None
    history_dir = RUN_ARTIFACT_ROOT / f'{task_safe_id}_command_history'
    last_action, last_action_at, last_action_source = _latest_action(history_dir)
    last_activity = max(last_action_at, started_at)
    idle_seconds = now - last_activity
    idle_sla = _idle_sla_seconds(dispatch, last_action_source=last_action_source)
    if idle_seconds < idle_sla:
        return None
    return {
        'dispatch': dispatch,
        'task_safe_id': task_safe_id,
        'idle_seconds': idle_seconds,
        'idle_sla_seconds': idle_sla,
        'last_action': last_action,
        'last_action_source': last_action_source,
    }


def run_once(*, now: float | None = None) -> dict[str, Any]:
    current = time.time() if now is None else float(now)
    state = _read_state()
    if not WATCHDOG_ENABLED:
        state['disabled'] = True
        state['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(current))
        _write_state(state)
        return {'checked': 0, 'watchdog_pokes_submitted': 0, 'watchdog_disabled': True}
    pokes = state.setdefault('pokes', {})
    submitted = 0
    checked = 0
    for path in sorted(RUN_ARTIFACT_ROOT.glob('qqma-recharge-*_dispatch.json')):
        checked += 1
        candidate = _candidate_idle_task(path, now=current)
        if not candidate:
            continue
        task_safe_id = str(candidate.get('task_safe_id') or '')
        last_poke = float((pokes.get(task_safe_id) or {}).get('submitted_at') or 0)
        if current - last_poke < REPOKE_SECONDS:
            continue
        dispatch = candidate.get('dispatch') if isinstance(candidate.get('dispatch'), dict) else {}
        result = qqma_recharge_dispatcher.submit_recharge_watchdog_poke(
            dispatch,
            operator_user_id=str(dispatch.get('operator_user_id') or '534612161'),
            idle_seconds=float(candidate.get('idle_seconds') or 0),
            idle_sla_seconds=float(candidate.get('idle_sla_seconds') or 0),
            last_action=str(candidate.get('last_action') or ''),
            last_action_source=str(candidate.get('last_action_source') or ''),
        )
        pokes[task_safe_id] = {
            'submitted_at': current,
            'submitted': bool(result.get('submitted')),
            'reason': str(result.get('reason') or ''),
            'idle_seconds': round(float(candidate.get('idle_seconds') or 0), 3),
            'idle_sla_seconds': round(float(candidate.get('idle_sla_seconds') or 0), 3),
            'last_action': str(candidate.get('last_action') or ''),
            'last_action_source': str(candidate.get('last_action_source') or ''),
        }
        submitted += 1 if result.get('submitted') else 0
        audit(
            'qqma_recharge_watchdog_poke',
            task_id=task_safe_id,
            submitted=bool(result.get('submitted')),
            idle_seconds=round(float(candidate.get('idle_seconds') or 0), 3),
            idle_sla_seconds=round(float(candidate.get('idle_sla_seconds') or 0), 3),
            last_action=str(candidate.get('last_action') or ''),
            last_action_source=str(candidate.get('last_action_source') or ''),
            reason=str(result.get('reason') or ''),
        )
    state['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(current))
    _write_state(state)
    return {'checked': checked, 'watchdog_pokes_submitted': submitted}
