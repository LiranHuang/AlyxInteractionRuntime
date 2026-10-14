from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Iterable

from qq_agent_service.app import arsenal_orders
from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import assemble_unread_instruction_temporary_memory_prompt
from qq_agent_service.app.qqma_memory_v2.prompt_injection_consumption import mark_front_prompt_packet_injected

QQAGENT_ROOT = Path(__file__).resolve().parents[2]
RECHARGE_TOOL_PATH = QQAGENT_ROOT / 'scripts' / 'qqma_recharge_tool.py'
_TOOL_MODULE: Any = None
_EMPTY_VALUES = ('', None, [], {})


def _selected(source: dict[str, Any], keys: Iterable[str]) -> dict[str, Any]:
    return {
        key: source.get(key)
        for key in keys
        if source.get(key) not in _EMPTY_VALUES
    }


def desktop_page_for_model(visual_grid: dict[str, Any]) -> dict[str, Any]:
    """Arsenal's image-only page contract; workflow state stays backend-owned."""
    return {'capture': {
        'page_type_owner': 'qqma_current_image',
        'visual_grid': _selected(visual_grid, ('ok', 'grid_json', 'rows', 'cols', 'blockers')),
    }}


def compact_tool_result_text_payload(response: dict[str, Any]) -> dict[str, Any]:
    """Build the compact text contract shared by both QQMA desktop flows."""
    page = response.get('page') if isinstance(response.get('page'), dict) else {}
    decision = response.get('decision') if isinstance(response.get('decision'), dict) else {}
    execution = response.get('execution') if isinstance(response.get('execution'), dict) else {}
    meta = response.get('meta') if isinstance(response.get('meta'), dict) else {}
    payload = {
        'ok': response.get('ok'),
        'status': response.get('status'),
        'reason': response.get('reason'),
        'recovery_hint': response.get('recovery_hint'),
        'meta': _selected(meta, ('tool',)),
        'page': _selected(page, ('capture', 'flow_state', 'current_grid_source')),
        'decision': _selected(
            decision,
            ('tool_guidance', 'scan_progress', 'required_field', 'required_value', 'blockers'),
        ),
        'execution': _selected(
            execution,
            ('action', 'status', 'executed', 'reason', 'terminal', 'terminal_reason', 'authorization_channel', 'manual_handoff_required'),
        ),
        'terminal': response.get('terminal'),
    }
    return {key: value for key, value in payload.items() if value not in _EMPTY_VALUES}


def build_tool_result_bridge(response: dict[str, Any], images: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Attach compact text and current-frame images through one OpenClaw bridge."""
    return {
        'text_payload': compact_tool_result_text_payload(response),
        'images': [dict(image) for image in images if isinstance(image, dict) and image.get('path')],
    }


def load_recharge_tool_module() -> Any:
    global _TOOL_MODULE
    if _TOOL_MODULE is not None:
        return _TOOL_MODULE
    spec = importlib.util.spec_from_file_location('qqma_recharge_tool_runtime', RECHARGE_TOOL_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError('qqma_recharge_tool.py not found')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _TOOL_MODULE = module
    return module


def run_recharge_tool_action(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    module = load_recharge_tool_module()
    normalized_action = str(action or '').strip()
    normalized_payload = payload if isinstance(payload, dict) else {}
    result = module.run(normalized_action, normalized_payload)
    if not isinstance(result, dict):
        raise RuntimeError('qqma_recharge_tool returned non-dict result')
    _attach_unread_instruction_temporary_memory(result)
    return result


def _attach_unread_instruction_temporary_memory(result: dict[str, Any]) -> None:
    """Attach unread QQA command context to this same-turn tool response."""
    try:
        bridge = result.get('_openclaw_tool_result_bridge')
        if not isinstance(bridge, dict):
            return
        meta = result.get('meta') if isinstance(result.get('meta'), dict) else {}
        order_id = str(meta.get('order_id') or '').strip()
        order = arsenal_orders.get_order(order_id) if order_id else None
        user_id = str((order or {}).get('user_id') or '').strip()
        if not user_id:
            return
        packet = assemble_unread_instruction_temporary_memory_prompt(user_id=user_id)
        prompt_text = str(packet.get('prompt_text') or '').strip()
        if not prompt_text:
            return
        text_payload = bridge.get('text_payload') if isinstance(bridge.get('text_payload'), dict) else {}
        text_payload = dict(text_payload)
        text_payload['temporary_memory_prompt'] = prompt_text
        bridge['text_payload'] = text_payload
        mark_front_prompt_packet_injected(user_id=user_id, group_id='', packet=packet)
    except Exception:
        # Memory enrichment must never block the already-completed desktop action.
        return
