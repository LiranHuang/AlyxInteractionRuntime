from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

from qq_agent_service.app.qqma_recharge_action_payload import recharge_action_tool_payload_from_action_output
from qq_agent_service.app.qqma_recharge_dispatcher import MAIN_CONTROL_PROMPT_MODE, _submit_to_recharge_session
from qq_agent_service.app.qqma_recharge_tool_runtime import load_recharge_tool_module

QQAGENT_ROOT = Path(__file__).resolve().parents[2]
RECHARGE_TOOL_PATH = QQAGENT_ROOT / 'scripts' / 'qqma_recharge_tool.py'
RECHARGE_ACTIONS = {
    'waiting',
    'coordinate_click',
    'scroll_store',
    'logout_account',
    'finalize_purchase_success',
    'abort_with_report',
}


def _jsonish_object(text: str) -> dict[str, Any] | None:
    value = str(text or '').strip()
    if not (value.startswith('{') and value.endswith('}')):
        return None
    try:
        parsed = json.loads(value)
    except Exception:
        try:
            parsed = ast.literal_eval(value)
        except Exception:
            return None
    return parsed if isinstance(parsed, dict) else None


def parse_recharge_action_output(text: str) -> dict[str, Any] | None:
    payload = _jsonish_object(text)
    if not isinstance(payload, dict):
        return None
    action = str(payload.get('action') or '').strip()
    if not action and bool(payload.get('waiting')):
        action = 'waiting'
    if action not in RECHARGE_ACTIONS:
        return None
    out = dict(payload)
    out['action'] = action
    return out


def _load_tool_module() -> Any:
    return load_recharge_tool_module()


def _tool_payload_from_action(action_payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return recharge_action_tool_payload_from_action_output(action_payload)


def _followup_content_from_bridge(bridge: dict[str, Any]) -> str:
    text_payload = bridge.get('text_payload') if isinstance(bridge.get('text_payload'), dict) else {}
    if not text_payload:
        return ''
    payload = json.loads(json.dumps(text_payload, ensure_ascii=False))
    page = payload.get('page') if isinstance(payload.get('page'), dict) else {}
    screenshot_source = page.get('current_screenshot_source') if isinstance(page, dict) else {}
    image_facts = bridge.get('images') if isinstance(bridge.get('images'), list) else []
    first_image = image_facts[0] if image_facts and isinstance(image_facts[0], dict) else {}
    if isinstance(page, dict) and not isinstance(screenshot_source, dict) and first_image:
        page = dict(page)
        page['current_screenshot_source'] = {
            key: first_image.get(key)
            for key in ('type', 'path', 'name', 'mimeType', 'mime_type', 'source', 'image_context')
            if first_image.get(key) not in ('', None, [], {})
        }
        payload['page'] = page
    return (
        '【QQMA recharge action result v1】\n'
        '同一会话继续：先依据本次动作结果决策；本条 source_facts/附件里的 current_grid_source 网格图用于判断并选择同帧 grid_cell。\n'
        + json.dumps(payload, ensure_ascii=False, indent=2)
        + '\n'
    )


def handle_recharge_action_output(
    text: str,
    *,
    route: dict[str, Any],
    turn_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    action_payload = parse_recharge_action_output(text)
    if not isinstance(action_payload, dict):
        return {'handled': False, 'reason': 'not_recharge_action_envelope'}
    action, tool_payload = _tool_payload_from_action(action_payload)
    tool_module = _load_tool_module()
    result = tool_module.run(action, tool_payload)
    if not isinstance(result, dict):
        return {'handled': True, 'submitted_followup': False, 'terminal': True, 'reason': 'tool_result_not_dict'}
    meta = result.get('meta') if isinstance(result.get('meta'), dict) else {}
    order_id = str(meta.get('order_id') or '').strip()
    operator_user_id = str(
        (turn_context or {}).get('user_id')
        or (turn_context or {}).get('speaker_user_id')
        or route.get('user_id')
        or ''
    ).strip()
    terminal = bool(result.get('terminal', False))
    bridge = result.get('_openclaw_tool_result_bridge') if isinstance(result.get('_openclaw_tool_result_bridge'), dict) else {}
    if terminal or not order_id or not operator_user_id:
        return {
            'handled': True,
            'submitted_followup': False,
            'terminal': terminal,
            'reason': 'terminal_or_missing_followup_identity',
            'result': result,
        }
    followup_content = _followup_content_from_bridge(bridge)
    image_facts = bridge.get('images') if isinstance(bridge.get('images'), list) else []
    submit = _submit_to_recharge_session(
        followup_content,
        operator_user_id=operator_user_id,
        source_order_id=order_id,
        recharge_prompt_mode=MAIN_CONTROL_PROMPT_MODE,
        source_facts=[item for item in image_facts if isinstance(item, dict)],
    )
    return {
        'handled': True,
        'submitted_followup': bool(submit.get('submitted')),
        'terminal': terminal,
        'submit': submit,
        'result': result,
        'action': action,
    }
