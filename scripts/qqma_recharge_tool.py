#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import arsenal_orders
from qq_agent_service.app.qqma_recharge_runner import (
    RECHARGE_FLOW_CATEGORY_LABELS,
    RECHARGE_FLOW_SCREEN_MACROS,
    RUNNER_LOCAL_FIRST_UNKNOWN_TOOLS,
    validate_runner_command,
)
from qq_agent_service.app.qqma_recharge_login_worker import (
    PAYMENT_AUTHORIZE_REVEAL_MAX_ATTEMPTS,
    _artifact_paths,
    _execute_command,
    _capture_payload,
    _json_from_stdout,
    _load_dispatch_override,
    _local_artifact_path,
    _logout_completed,
    _payment_authorization_click_skipped,
    _run_windows_capture_current_page,
    _top_left_close_point,
    _write_terminal_intervention_report,
)


STORE_ACTIONS = {
    'retry_login',
    'continue_to_shop',
    'scroll_store',
    'adjust_view',
    'return_to_shop',
    'reveal_payment_authorize',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'confirm_payment',
    'logout_account',
    'pause_for_master',
}
SAFE_ACTIONS = {
    'dismiss_popup',
    'retry_server_connect',
}
TERMINAL_ACTIONS = {'abort_with_report', 'finalize_purchase_success'}


def _load_json_stdin() -> dict[str, Any]:
    import sys

    try:
        payload = json.loads(sys.stdin.read() or '{}')
    except Exception as exc:
        raise SystemExit(f'invalid JSON stdin: {exc}') from exc
    return payload if isinstance(payload, dict) else {}


def _summary_from_capture(capture: dict[str, Any]) -> dict[str, Any]:
    return {
        'screen_id': str(capture.get('screen_id') or 'unknown'),
        'screenshot_path': str(capture.get('image_path') or capture.get('screenshot_path') or ''),
        'metadata_path': str(capture.get('metadata_path') or ''),
        'blockers': capture.get('blockers') if isinstance(capture.get('blockers'), list) else [],
        'matched_product_name': '',
        'matched_price_usd': None,
        'next_command': '',
    }


def _latest_summary(result: dict[str, Any]) -> dict[str, Any]:
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    return {
        'screen_id': str(capture.get('screen_id') or store_action.get('screen_id') or 'unknown'),
        'screenshot_path': str(capture.get('screenshot_path') or store_action.get('screenshot_path') or ''),
        'metadata_path': str(capture.get('metadata_path') or ''),
        'blockers': result.get('blockers') if isinstance(result.get('blockers'), list) else [],
        'matched_product_name': '',
        'matched_price_usd': None,
        'next_command': '',
    }


def _latest_screen_id(result: dict[str, Any]) -> str:
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    purchase_plan = result.get('purchase_plan') if isinstance(result.get('purchase_plan'), dict) else {}
    post_buy_reveal = store_action.get('post_buy_payment_reveal') if isinstance(store_action.get('post_buy_payment_reveal'), dict) else {}
    post_variant_reveal = store_action.get('post_variant_payment_reveal') if isinstance(store_action.get('post_variant_payment_reveal'), dict) else {}
    plan_buy_reveal = purchase_plan.get('post_buy_payment_reveal') if isinstance(purchase_plan.get('post_buy_payment_reveal'), dict) else {}
    plan_variant_reveal = purchase_plan.get('post_variant_payment_reveal') if isinstance(purchase_plan.get('post_variant_payment_reveal'), dict) else {}
    for value in (
        capture.get('screen_id')
        ,
        post_variant_reveal.get('screen_id'),
        post_buy_reveal.get('screen_id'),
        plan_variant_reveal.get('screen_id'),
        plan_buy_reveal.get('screen_id'),
        store_action.get('screen_id'),
    ):
        screen_id = str(value or '').strip()
        if screen_id and screen_id != 'unknown':
            return screen_id
    return 'unknown'


def _payment_reveal_attempt_count(paths: dict[str, Path]) -> int:
    history_dir = paths.get('command_history')
    if not history_dir or not history_dir.exists():
        return 0
    count = 0
    for path in history_dir.glob('*.json'):
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            continue
        if isinstance(payload, dict) and str(payload.get('action') or '') == 'reveal_payment_authorize':
            count += 1
    return count


def _latest_screenshot_path(result: dict[str, Any]) -> str:
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    purchase_plan = result.get('purchase_plan') if isinstance(result.get('purchase_plan'), dict) else {}
    for container in (
        capture,
        store_action,
        store_action.get('post_variant_payment_reveal') if isinstance(store_action.get('post_variant_payment_reveal'), dict) else {},
        store_action.get('post_buy_payment_reveal') if isinstance(store_action.get('post_buy_payment_reveal'), dict) else {},
        purchase_plan.get('post_variant_payment_reveal') if isinstance(purchase_plan.get('post_variant_payment_reveal'), dict) else {},
        purchase_plan.get('post_buy_payment_reveal') if isinstance(purchase_plan.get('post_buy_payment_reveal'), dict) else {},
    ):
        path = str(container.get('screenshot_path') or container.get('image_path') or '').strip()
        if path:
            return path
    return ''


def _steam_authorize_button_visible(result: dict[str, Any]) -> bool:
    path = _local_artifact_path(_latest_screenshot_path(result))
    if not path or not path.exists():
        return False
    try:
        from PIL import Image

        image = Image.open(path).convert('RGB')
    except Exception:
        return False
    width, height = image.size
    crop = image.crop((round(width * 0.68), round(height * 0.58), round(width * 0.88), round(height * 0.88)))
    green_pixels = 0
    for red, green, blue in crop.getdata():
        if 65 <= green <= 175 and green > red + 20 and red >= 45 and blue < 45:
            green_pixels += 1
    return green_pixels >= 900


def _payment_page_next_tools(result: dict[str, Any], paths: dict[str, Path]) -> list[str] | None:
    if _skip_click_logout_pending(paths):
        return ['logout_account']
    if _latest_screen_id(result) != 'payment_page':
        return None
    if _steam_authorize_button_visible(result):
        return ['observe_page', 'confirm_payment', 'logout_account']
    if _payment_reveal_attempt_count(paths) < PAYMENT_AUTHORIZE_REVEAL_MAX_ATTEMPTS:
        return ['reveal_payment_authorize', 'observe_page', 'logout_account']
    return ['observe_page', 'confirm_payment', 'logout_account']


def _observed_next_tools(screen_id: str) -> list[str]:
    return list(RECHARGE_FLOW_SCREEN_MACROS.get(str(screen_id or 'unknown'), RUNNER_LOCAL_FIRST_UNKNOWN_TOOLS))


def _auto_popup_safe_action(tool: str, payload: dict[str, Any], decision: dict[str, Any]) -> dict[str, str]:
    screen_id = str(decision.get('screen_id') or payload.get('screen_id') or '').strip()
    if tool != 'dismiss_popup' or screen_id not in {'news_popup', 'task_popup'}:
        return {}
    metadata_json = _path_value(
        decision.get('metadata_json')
        or decision.get('sample_metadata')
        or payload.get('metadata_json')
        or payload.get('metadata_path')
    )
    if not metadata_json:
        return {}
    local_metadata = _local_artifact_path(metadata_json)
    if not local_metadata or not local_metadata.exists():
        return {}
    try:
        metadata = json.loads(local_metadata.read_text(encoding='utf-8'))
    except Exception:
        return {}
    screenshot_path = str(metadata.get('image_path') or metadata.get('screenshot_path') or payload.get('screenshot_path') or '').strip()
    close_point = _top_left_close_point(screenshot_path)
    grid_json = local_metadata.with_suffix('.auto_dismiss_grid.json')
    grid_json.write_text(
        json.dumps({'cells': [{'id': 'auto_popup_close', 'center': close_point}]}, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8',
    )
    return {
        'grid_json': str(grid_json),
        'metadata_json': str(local_metadata),
        'action': 'dismiss_popup',
        'relative_point': f'{int(close_point[0])},{int(close_point[1])}',
    }


def _path_value(value: Any) -> str:
    if isinstance(value, dict):
        for key in ('metadata_path', 'path', 'sample_metadata', 'metadata_json', 'grid_json', 'visual_grid_json'):
            path = str(value.get(key) or '').strip()
            if path:
                return path
        return ''
    return str(value or '').strip()


def _skip_click_logout_pending(paths: dict[str, Path]) -> bool:
    return _payment_authorization_click_skipped(paths) and not _logout_completed(paths)


def _skip_click_logout_required_result(tool: str) -> dict[str, Any]:
    return {
        'status': 'skip_click_logout_required',
        'action': tool,
        'required_next_action': 'logout_account',
        'reason': 'skip-click authorization boundary is recorded; logout_account must verify logout before any other tool or terminal action',
    }


def _suggested_next_tools(result: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path]) -> list[str]:
    status = str(result.get('status') or '')
    action = str(result.get('action') or '')
    if status in {
        'purchase_completed',
        'order_already_completed',
        'authorization_test_completed_no_purchase',
        'authorization_click_skipped_no_purchase',
        'aborted_by_qqma',
        'product_out_of_stock',
    }:
        return []
    if status == 'order_cancelled_by_operator':
        return []
    if status == 'logout_required_before_terminal':
        return ['logout_account']
    if _skip_click_logout_pending(paths):
        return ['logout_account']
    if action == 'confirm_payment' and status == 'store_page_action_executed':
        return ['logout_account']
    if action == 'logout_account' and status == 'store_page_action_executed':
        if _payment_authorization_click_skipped(paths):
            return ['finalize_purchase_success'] if _logout_completed(paths) else ['logout_account']
        if not _logout_completed(paths):
            return ['observe_page', 'logout_account']
        return ['finalize_purchase_success', 'abort_with_report']
    payment_tools = _payment_page_next_tools(result, paths)
    if payment_tools:
        return payment_tools
    if action == 'observe_page':
        return _observed_next_tools(_latest_screen_id(result))
    if action == 'click_product_buy':
        if status != 'store_page_action_executed' and _latest_screen_id(result) == 'product_popup':
            return ['click_product_buy', 'dismiss_popup', 'pause_for_master']
        return _payment_page_next_tools(result, paths) or ['observe_page', 'logout_account']
    if action in {'reveal_payment_authorize', 'adjust_view'}:
        return _payment_page_next_tools(result, paths) or ['observe_page', 'logout_account']
    if action in {'select_product', 'select_product_variant'}:
        return _payment_page_next_tools(result, paths) or ['observe_page']
    if action == 'dismiss_popup':
        return ['observe_page']
    if action in {'continue_to_shop', 'scroll_store', 'switch_purchase_page', 'return_to_shop'}:
        return ['observe_page']
    if action == 'pause_for_master':
        return ['observe_page', 'pause_for_master']
    return RUNNER_LOCAL_FIRST_UNKNOWN_TOOLS


def _terminal(result: dict[str, Any]) -> bool:
    status = str(result.get('status') or '')
    return status in {
        'purchase_completed',
        'order_already_completed',
        'authorization_test_completed_no_purchase',
        'authorization_click_skipped_no_purchase',
        'aborted_by_qqma',
        'product_out_of_stock',
        'order_cancelled_by_operator',
    }


def _annotate(tool: str, result: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    terminal = _terminal(result)
    return {
        'ok': bool(result.get('status')),
        'tool_action': tool,
        'task_id': str(dispatch.get('task_id') or ''),
        'order_id': str(dispatch.get('source_order_id') or ''),
        'status': str(result.get('status') or ''),
        'result': result,
        'terminal': terminal,
        'terminal_reason': str(result.get('status') or '') if terminal else '',
        'suggested_next_tools': [] if terminal else _suggested_next_tools(result, dispatch, paths),
        'current_screen_summary': _latest_summary(result),
        'qqma_loop_instruction': (
            'terminal=true: stop the recharge tool loop and finish with NO_REPLY.'
            if terminal
            else 'terminal=false: continue in this same assistant run by calling one of suggested_next_tools; do not finish with NO_REPLY yet.'
        ),
    }


def _cancelled_result(order_id: str) -> dict[str, Any] | None:
    order = arsenal_orders.get_order(order_id)
    if isinstance(order, dict):
        status = str(order.get('status') or '')
        if status == 'cancelled':
            return {
                'status': 'order_cancelled_by_operator',
                'action': '',
                'order_status': 'cancelled',
            }
        if status == 'completed':
            return {
                'status': 'order_already_completed',
                'action': '',
                'order_status': 'completed',
            }
    return None


def _command_for(tool: str, payload: dict[str, Any], dispatch: dict[str, Any]) -> dict[str, Any]:
    decision = payload.get('agent_decision') if isinstance(payload.get('agent_decision'), dict) else {}
    command = {
        'schema_version': 'qqma_runner_command_v1',
        'task_id': str(dispatch.get('task_id') or ''),
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'action': tool,
        'reason': str(payload.get('reason') or decision.get('reason') or 'QQMA recharge tool-loop action'),
    }
    if decision:
        command['agent_decision'] = decision
    if tool in SAFE_ACTIONS:
        safe_action = payload.get('safe_action') if isinstance(payload.get('safe_action'), dict) else {}
        if not safe_action:
            safe_action = _auto_popup_safe_action(tool, payload, decision)
        if not safe_action:
            point = decision.get('relative_point')
            relative_point = ''
            if isinstance(point, list) and len(point) == 2:
                relative_point = f'{int(point[0])},{int(point[1])}'
            safe_action = {
                'grid_json': _path_value(decision.get('grid_json') or decision.get('visual_grid_json') or payload.get('grid_json')),
                'metadata_json': _path_value(decision.get('metadata_json') or decision.get('sample_metadata') or payload.get('metadata_json')),
                'action': str(decision.get('safe_action_label') or tool),
                'relative_point': relative_point,
                'cell': str(decision.get('grid_cell') or decision.get('grid_cell_id') or decision.get('cell_id') or ''),
            }
        command['safe_action'] = {key: value for key, value in safe_action.items() if value}
    for key in ('target_product_name', 'purchase_success_evidence', 'report', 'terminal_status'):
        if key in payload:
            command[key] = payload[key]
    if tool in {'select_product', 'select_product_variant', 'switch_purchase_page', 'click_product_buy', 'confirm_payment'}:
        command.setdefault('target_product_name', str(dispatch.get('target_product_name') or ''))
    return command


def run(tool: str, payload: dict[str, Any]) -> dict[str, Any]:
    order_id = str(payload.get('source_order_id') or payload.get('order_id') or '').strip()
    task_id = str(payload.get('task_id') or (f'qqma-recharge-{order_id}' if order_id else '')).strip()
    if not order_id or not task_id:
        return {'ok': False, 'status': 'missing_order_or_task_id', 'terminal': True, 'suggested_next_tools': []}
    paths = _artifact_paths(task_id)
    cancelled = _cancelled_result(order_id)
    dispatch = _load_dispatch_override(order_id, str(payload.get('operator_user_id') or '534612161'))
    if not dispatch and paths['dispatch'].exists():
        try:
            loaded = json.loads(paths['dispatch'].read_text(encoding='utf-8'))
            dispatch = loaded if isinstance(loaded, dict) else {}
        except Exception:
            dispatch = {}
    if not dispatch:
        dispatch = {'task_id': task_id, 'source_order_id': order_id}
    if cancelled:
        return _annotate(tool, cancelled, dispatch, paths)
    if not dispatch.get('target_product_name'):
        dispatch = arsenal_orders.create_qqma_recharge_dispatch(order_id, str(payload.get('operator_user_id') or '534612161'))
    if _skip_click_logout_pending(paths) and tool != 'logout_account':
        return _annotate(tool, _skip_click_logout_required_result(tool), dispatch, paths)
    if tool == 'observe_page':
        capture = _run_windows_capture_current_page(paths)
        capture_payload = _capture_payload(capture)
        result = {
            'status': 'observed' if capture.returncode == 0 else 'observe_failed',
            'action': 'observe_page',
            'returncode': capture.returncode,
            'post_action_capture': {
                'ok': bool(capture_payload.get('ok')),
                'returncode': int(capture_payload.get('returncode') or capture.returncode),
                'metadata_path': str(capture_payload.get('metadata_path') or ''),
                'screenshot_path': str(capture_payload.get('screenshot_path') or capture_payload.get('image_path') or ''),
                'screen_id': str(capture_payload.get('screen_id') or 'unknown'),
                'stdout_tail': capture.stdout[-1000:],
                'stderr_tail': capture.stderr[-1000:],
            },
        }
        if capture_payload.get('screen_id_inference'):
            result['post_action_capture']['screen_id_inference'] = str(capture_payload.get('screen_id_inference') or '')
        annotated = _annotate(tool, result, dispatch, paths)
        annotated['current_screen_summary'] = _summary_from_capture(capture_payload)
        return annotated
    if tool in STORE_ACTIONS or tool in SAFE_ACTIONS or tool in TERMINAL_ACTIONS:
        command = _command_for(tool, payload, dispatch)
        ok, blockers, normalized = validate_runner_command(command, dispatch)
    else:
        command = {}
        ok, blockers, normalized = False, [f'unknown_tool:{tool}'], {}
    if not ok:
        return {
            'ok': False,
            'tool_action': tool,
            'task_id': str(dispatch.get('task_id') or ''),
            'order_id': str(dispatch.get('source_order_id') or ''),
            'status': 'command_input_invalid',
            'blockers': blockers,
            'terminal': False,
            'terminal_reason': '',
            'suggested_next_tools': ['observe_page'],
            'current_screen_summary': {'screen_id': 'unknown', 'screenshot_path': '', 'metadata_path': '', 'blockers': blockers},
            'qqma_loop_instruction': 'terminal=false: call observe_page, then retry the action only with current screenshot geometry.',
        }
    if tool in STORE_ACTIONS or tool in SAFE_ACTIONS or tool in TERMINAL_ACTIONS:
        paths['command_history'].mkdir(parents=True, exist_ok=True)
        command_path = paths['command_history'] / f'{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")}_{tool}_tool.json'
        command_path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        result = _execute_command(dispatch, paths, normalized, command_path=command_path)
        if _terminal(result):
            _write_terminal_intervention_report(dispatch, paths, result, commands_processed=0)
        return _annotate(tool, result, dispatch, paths)
    return {'ok': False, 'status': f'unknown_tool:{tool}', 'terminal': True, 'suggested_next_tools': []}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--tool', required=True)
    args = parser.parse_args()
    payload = _load_json_stdin()
    print(json.dumps(run(args.tool, payload), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
