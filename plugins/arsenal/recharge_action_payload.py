from __future__ import annotations

from typing import Any
from alyx_interaction_runtime.app.qqma_desktop_action_contract import PUBLIC_ACTION_FIELDS, validate_public_action

# This is deliberately the only public movement contract. Geometry, identity and routing
# are backend/runner-owned and never accepted from the model.
PUBLIC_DECISION_FIELDS = frozenset({'page_type', 'grid_cell', 'wheel_delta', 'precise_scroll', 'reason'})
PUBLIC_ABORT_FIELDS = frozenset({'report', 'terminal_status', 'reason'})


def _nonempty(value: Any) -> bool:
    return value not in (None, '', [], {})


def normalize_public_recharge_action_payload(payload: dict[str, Any]) -> dict[str, Any]:
    payload = payload if isinstance(payload, dict) else {}
    source = payload.get('payload') if isinstance(payload.get('payload'), dict) else payload
    action = str(payload.get('action') or source.get('action') or '').strip()
    if action in PUBLIC_ACTION_FIELDS:
        return validate_public_action(action, source, payment_scroll=True)
    allowed = PUBLIC_ABORT_FIELDS if action == 'abort_with_report' else PUBLIC_DECISION_FIELDS
    unknown = sorted(str(k) for k, value in source.items() if k not in allowed and k != 'action' and _nonempty(value))
    if unknown:
        raise ValueError(f"invalid QQMA recharge public payload: unsupported fields: {', '.join(unknown)}")
    return {k: source[k] for k in allowed if _nonempty(source.get(k))}


def recharge_action_payload_from_request_body(body: dict[str, Any]) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    merged = {k: v for k, v in body.items() if k not in {'action', 'payload', 'input', 'arguments'}}
    for envelope in ('payload', 'input', 'arguments'):
        value = body.get(envelope)
        if isinstance(value, dict):
            merged.update(value)
    return normalize_public_recharge_action_payload({**merged, 'action': body.get('action') or merged.get('action')})


def recharge_action_tool_payload_from_action_output(action_payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(action_payload.get('action') or '').strip()
    if action in PUBLIC_ACTION_FIELDS:
        return action, validate_public_action(action, action_payload, payment_scroll=True)
    allowed = PUBLIC_ABORT_FIELDS if action == 'abort_with_report' else PUBLIC_DECISION_FIELDS
    unknown = sorted(str(k) for k, value in action_payload.items() if k not in allowed and k != 'action' and _nonempty(value))
    if unknown:
        raise ValueError(f"invalid QQMA recharge public payload: unsupported fields: {', '.join(unknown)}")
    payload = {k: action_payload[k] for k in allowed if _nonempty(action_payload.get(k))}
    if action == 'waiting':
        payload.pop('grid_cell', None)
        payload.pop('wheel_delta', None)
    return action, payload


def recharge_action_decision_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return normalize_public_recharge_action_payload(payload)
