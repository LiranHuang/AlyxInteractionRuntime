"""AIR-owned completion pump from durable MCP results to canonical outbound."""
from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from typing import Any

from qq_agent_service.app.air_task_runtime import AirTaskRuntime, get_air_task_runtime
from qq_agent_service.app.audit_logger import audit
from qq_agent_service.app.snowluma_account_runtime import read_snowluma_account_state


DELIVERY_OWNER = 'air-outbound'


def _active_account_id() -> str:
    state = read_snowluma_account_state()
    active = str(state.get('active_self_id') or '').strip()
    configured = os.environ.get('ALYX_ACCOUNT_ID', '').strip()
    if active and configured and active != configured:
        return ''
    return active or configured


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


async def _pause(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=max(0.01, float(seconds)))
    except TimeoutError:
        return


async def run_air_outbound_delivery(
    stop: asyncio.Event,
    deliver: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    runtime: AirTaskRuntime | None = None,
    account_provider: Callable[[], str] = _active_account_id,
    audit_event: Callable[..., Any] = audit,
    idle_seconds: float = 0.2,
    retry_seconds: float = 1.0,
) -> None:
    """Drain completed results serially; restart recovers the stable claim."""
    task_runtime = runtime or get_air_task_runtime()
    while not stop.is_set():
        account = str(account_provider() or '').strip()
        if not account:
            await _pause(stop, idle_seconds)
            continue
        claimed = await asyncio.to_thread(task_runtime.claim_delivery, account, DELIVERY_OWNER)
        if claimed is None:
            await _pause(stop, idle_seconds)
            continue
        task_id = str(claimed.get('task_id') or '')
        claimed['account_id'] = account
        claimed['delivery_owner'] = DELIVERY_OWNER
        try:
            outcome = await asyncio.to_thread(deliver, claimed)
            terminal = bool(isinstance(outcome, dict) and outcome.get('terminal'))
            if terminal:
                receipt = {
                    'reason': str(outcome.get('reason') or ''),
                    'delivered': bool(outcome.get('delivered')),
                    'transport': _json_safe(outcome.get('receipt') or {}),
                }
                await asyncio.to_thread(
                    task_runtime.mark_delivered,
                    task_id, account, DELIVERY_OWNER, receipt,
                )
                audit_event('air_task_delivery_completed', task_id=task_id, account_id=account, delivered=receipt['delivered'], reason=receipt['reason'])
                continue
            reason = str((outcome or {}).get('reason') if isinstance(outcome, dict) else '') or 'delivery_not_terminal'
        except Exception as exc:
            reason = f'{exc.__class__.__name__}:{str(exc)[:300]}'
            audit_event('air_task_delivery_failed', task_id=task_id, account_id=account, error_type=exc.__class__.__name__, error_preview=str(exc)[:300])
        try:
            await asyncio.to_thread(
                task_runtime.release_delivery,
                task_id, account, DELIVERY_OWNER, reason,
            )
        except Exception as exc:
            audit_event('air_task_delivery_release_failed', task_id=task_id, account_id=account, error_type=exc.__class__.__name__)
        await _pause(stop, retry_seconds)
