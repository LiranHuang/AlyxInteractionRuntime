"""AIR-owned completion pump from durable MCP results to canonical outbound."""
from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from typing import Any

from alyx_interaction_runtime.app.air_task_runtime import AirTaskRuntime, get_air_task_runtime
from alyx_interaction_runtime.app.audit_logger import audit
from alyx_interaction_runtime.app.snowluma_account_runtime import read_snowluma_account_state


DELIVERY_OWNER = 'air-outbound'
DEFAULT_MAX_DELIVERY_ATTEMPTS = 3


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
    wait_seconds: float = 20.0,
    retry_seconds: float = 1.0,
    max_attempts: int | None = None,
    lane: str = 'all',
    delivery_owner: str = DELIVERY_OWNER,
) -> None:
    """Drain completed results serially; restart recovers the stable claim."""
    # The first open performs SQLite recovery over a persistent bind mount.
    # Both delivery lanes share the singleton; its existing lock serializes
    # initialization while the event loop stays available to ingress and MCP.
    task_runtime = runtime or await asyncio.to_thread(get_air_task_runtime)
    attempt_limit = max(1, int(
        max_attempts
        if max_attempts is not None
        else os.environ.get('ALYX_DELIVERY_MAX_ATTEMPTS', DEFAULT_MAX_DELIVERY_ATTEMPTS)
    ))
    while not stop.is_set():
        account = str(account_provider() or '').strip()
        if not account:
            await _pause(stop, idle_seconds)
            continue
        claimed = await asyncio.to_thread(
            task_runtime.wait_and_claim_delivery, account, delivery_owner, lane=lane,
            wait_seconds=max(0.01, min(float(wait_seconds), 30.0)),
        )
        if claimed is None:
            continue
        task_id = str(claimed.get('task_id') or '')
        delivery_attempt = int(claimed.get('delivery_attempt') or 0)
        claimed['account_id'] = account
        claimed['delivery_owner'] = delivery_owner
        outcome: dict[str, Any] = {}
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
                    task_id, account, delivery_owner, receipt,
                )
                audit_event('air_task_delivery_completed', task_id=task_id, account_id=account, delivered=receipt['delivered'], reason=receipt['reason'])
                continue
            reason = str((outcome or {}).get('reason') if isinstance(outcome, dict) else '') or 'delivery_not_terminal'
        except Exception as exc:
            reason = f'{exc.__class__.__name__}:{str(exc)[:300]}'
            audit_event('air_task_delivery_failed', task_id=task_id, account_id=account, error_type=exc.__class__.__name__, error_preview=str(exc)[:300])
        if delivery_attempt >= attempt_limit:
            receipt = {
                'reason': 'retry_exhausted',
                'delivered': False,
                'transport': _json_safe(outcome.get('receipt') or {}),
                'last_error': reason,
                'attempts': delivery_attempt,
            }
            await asyncio.to_thread(
                task_runtime.mark_delivered,
                task_id, account, delivery_owner, receipt,
            )
            audit_event(
                'air_task_delivery_exhausted',
                task_id=task_id,
                account_id=account,
                attempts=delivery_attempt,
                last_error=reason,
            )
            continue
        try:
            await asyncio.to_thread(
                task_runtime.release_delivery,
                task_id, account, delivery_owner, reason,
            )
        except Exception as exc:
            audit_event('air_task_delivery_release_failed', task_id=task_id, account_id=account, error_type=exc.__class__.__name__)
        await _pause(stop, retry_seconds)
