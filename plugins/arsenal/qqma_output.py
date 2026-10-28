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
    return (
        '【QQMA recharge action result v1】\n'
        '同一会话继续：current_grid_source 网格图是唯一真实界面参考；只按该图判断当前画面并选择同帧 grid_cell，不要把动作回包状态当作页面变化证据。\n'
        '关闭/返回活动、轮播、促销页、商品详情、商店页、奖励或购买后弹窗统一使用 action=coordinate_click，并填写当前截图判定的 page_type 与 grid_cell；按当前截图选择左上区域可见的 ← 或 X 等动态退出控件；若弹出“拒绝本次邀请”，点击可见“确认”。\n'
        '授权点击完成后，若仍在商品详情、商店、奖励弹窗或购买后弹窗，继续使用普通 coordinate_click 退回；只有车库/登录页可见后才调用 logout_account。后端拒绝且 terminal=false 时，纠正参数或换一个安全策略继续，不代表任务终止。\n'
        'grid_cell 可写 RxxCyy 或 RxxCyy:1..4；1=左上，2=右上，3=左下，4=右下。\n'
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
    try:
        action, tool_payload = _tool_payload_from_action(action_payload)
    except ValueError as exc:
        return {
            'handled': True,
            'submitted_followup': False,
            'terminal': False,
            'reason': 'invalid_public_recharge_payload',
            'validation_error': str(exc),
        }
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
    # Main-control is one continuous tool turn: the current grid is returned to
    # the same model turn, so mirror must not inject a second submission.
    if str(meta.get('recharge_flow_mode') or '').strip() == 'qqma_intervention_recharge_flow':
        return {
            'handled': True,
            'submitted_followup': False,
            'terminal': terminal,
            'reason': 'main_control_same_turn_no_followup',
            'result': result,
            'action': action,
        }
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
