from __future__ import annotations

from typing import Any

QQMA_RECHARGE_ACTION_DECISION_FIELDS = (
    'page_type',
    'relative_point',
    'grid_json',
    'visual_grid_json',
    'grid_cell',
    'wheel_delta',
    'product_name',
    'variant_label',
    'price_text',
    'target_type',
    'metadata_json',
    'sample_metadata',
    'precise_scroll',
)
GRID_CELL_ALIAS_FIELDS = ('grid_cell_id', 'cell_id')


def _nonempty(value: Any) -> bool:
    return value not in (None, '', [], {})


def normalize_public_recharge_action_payload(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = {
        key: value
        for key, value in (payload or {}).items()
        if key != 'agent_decision' and _nonempty(value)
    }
    legacy_decision = payload.get('agent_decision') if isinstance(payload.get('agent_decision'), dict) else {}
    for key in QQMA_RECHARGE_ACTION_DECISION_FIELDS:
        if key not in normalized and _nonempty(legacy_decision.get(key)):
            normalized[key] = legacy_decision.get(key)
    if 'grid_cell' not in normalized:
        for key in GRID_CELL_ALIAS_FIELDS:
            value = normalized.get(key)
            if _nonempty(value):
                normalized['grid_cell'] = value
                break
            value = legacy_decision.get(key)
            if _nonempty(value):
                normalized['grid_cell'] = value
                break
    for key in GRID_CELL_ALIAS_FIELDS:
        normalized.pop(key, None)
    return normalized


def recharge_action_payload_from_request_body(body: dict[str, Any]) -> dict[str, Any]:
    merged_payload = {
        key: value
        for key, value in body.items()
        if key not in {'action', 'payload', 'input', 'arguments'} and _nonempty(value)
    }
    for envelope_key in ('payload', 'input', 'arguments'):
        payload = body.get(envelope_key) if isinstance(body.get(envelope_key), dict) else {}
        if payload:
            merged_payload.update(payload)
    return normalize_public_recharge_action_payload(merged_payload)


def recharge_action_tool_payload_from_action_output(action_payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = str(action_payload.get('action') or '').strip()
    normalized = normalize_public_recharge_action_payload(action_payload)
    payload: dict[str, Any] = {}
    reason = str(action_payload.get('reason') or f'QQMA recharge action wrapper: {action}').strip()
    if reason:
        payload['reason'] = reason
    if action == 'waiting':
        payload['waiting'] = True
    for key in ('target_product_name', 'terminal_status'):
        value = action_payload.get(key)
        if _nonempty(value):
            payload[key] = value
    for key in ('report', 'purchase_success_evidence'):
        value = action_payload.get(key)
        if isinstance(value, dict) and value:
            payload[key] = value
    for key in QQMA_RECHARGE_ACTION_DECISION_FIELDS:
        value = normalized.get(key)
        if _nonempty(value):
            payload[key] = value
    return action, payload


def recharge_action_decision_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = normalize_public_recharge_action_payload(payload)
    return {
        key: normalized.get(key)
        for key in QQMA_RECHARGE_ACTION_DECISION_FIELDS
        if _nonempty(normalized.get(key))
    }
