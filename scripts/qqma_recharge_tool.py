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
    _build_autonomous_next_command,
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
    run as _run_login_runner,
)

QQMA_VISIBLE_TOOLS = {
    'advance_runner',
    'select_product',
    'select_product_variant',
}
RUNNER_OWNED_TOOLS = {
    'continue_to_shop',
    'scroll_store',
    'adjust_view',
    'return_to_shop',
    'reveal_payment_authorize',
    'switch_purchase_page',
    'click_product_buy',
    'confirm_payment',
    'logout_account',
    'finalize_purchase_success',
    'dismiss_popup',
    'retry_server_connect',
}
VISUAL_HANDOFF_TOOLS = {'select_product', 'select_product_variant'}

STORE_ACTIONS = {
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
}
SAFE_ACTIONS = {
    'dismiss_popup',
    'retry_server_connect',
}
TERMINAL_ACTIONS = {'finalize_purchase_success'}
TERMINAL_ACTIONS.add('abort_with_report')
LOGIN_TOOL_ACTIONS = {'start_login_runner', 'retry_login'}
MAX_SCROLLS_PER_CATEGORY_VISIT = 2
MAX_CATEGORY_PASSES = 2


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


def _command_history_actions(paths: dict[str, Path]) -> list[dict[str, Any]]:
    history_dir = paths.get('command_history')
    if not history_dir or not history_dir.exists():
        return []
    actions: list[dict[str, Any]] = []
    for path in sorted(history_dir.glob('*.json')):
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            continue
        if isinstance(payload, dict):
            payload['_history_path'] = str(path)
            actions.append(payload)
    return actions


def _last_recorded_action(paths: dict[str, Path]) -> str:
    actions = _command_history_actions(paths)
    if not actions:
        return ''
    return str(actions[-1].get('action') or '').strip()


def _scrolls_since_category_entry(paths: dict[str, Path]) -> int:
    count = 0
    for command in reversed(_command_history_actions(paths)):
        action = str(command.get('action') or '').strip()
        if action == 'scroll_store':
            count += 1
            continue
        if action == 'continue_to_shop':
            break
        if action in {'select_product', 'select_product_variant', 'click_product_buy', 'confirm_payment', 'logout_account'}:
            break
    return count


def _state_transition_blocked(tool: str, paths: dict[str, Path]) -> dict[str, Any] | None:
    last_action = _last_recorded_action(paths)
    if tool == 'scroll_store' and _scrolls_since_category_entry(paths) >= MAX_SCROLLS_PER_CATEGORY_VISIT:
        return {
            'status': 'state_transition_blocked',
            'action': tool,
            'required_next_action': 'advance_runner',
            'suggested_next_tools': ['advance_runner'],
            'reason': 'current category already used two runner-owned scroll actions; continue through advance_runner',
        }
    if tool == 'select_product' and last_action == 'select_product':
        return {
            'status': 'state_transition_blocked',
            'action': tool,
            'required_next_action': 'advance_runner',
            'suggested_next_tools': ['advance_runner'],
            'reason': 'select_product already executed; advance the runner-owned state machine instead of selecting the same product again',
        }
    if tool == 'select_product_variant' and last_action == 'select_product_variant':
        return {
            'status': 'state_transition_blocked',
            'action': tool,
            'required_next_action': 'advance_runner',
            'suggested_next_tools': ['advance_runner'],
            'reason': 'select_product_variant already executed; advance the runner-owned payment/logout state machine instead of clicking the variant again',
        }
    return None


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
        return ['advance_runner']
    if _latest_screen_id(result) != 'payment_page':
        return None
    return ['advance_runner']


def _observed_next_tools(screen_id: str, paths: dict[str, Path] | None = None) -> list[str]:
    normalized = str(screen_id or 'unknown')
    if normalized in {'shop_page', 'product_page'} and paths is not None:
        return ['select_product', 'advance_runner']
    return list(RECHARGE_FLOW_SCREEN_MACROS.get(normalized, RUNNER_LOCAL_FIRST_UNKNOWN_TOOLS))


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
        'required_next_action': 'advance_runner',
        'reason': 'skip-click authorization boundary is recorded; advance_runner must verify logout before terminal action',
    }


def _suggested_next_tools(result: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path]) -> list[str]:
    status = str(result.get('status') or '')
    action = str(result.get('action') or '')
    if status == 'runner_visual_handoff_required':
        required = str(result.get('required_next_action') or '')
        return [required, 'advance_runner'] if required in VISUAL_HANDOFF_TOOLS else ['advance_runner']
    if status == 'runner_advance_complete':
        return ['advance_runner']
    if status == 'runner_owned_tool_not_exposed_to_qqma':
        return ['advance_runner']
    if status == 'state_transition_blocked':
        suggested = result.get('suggested_next_tools')
        if isinstance(suggested, list):
            filtered = [str(item) for item in suggested if str(item) != 'observe_page']
            return filtered or ['advance_runner']
        return ['advance_runner']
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
        return ['advance_runner']
    if _skip_click_logout_pending(paths):
        return ['advance_runner']
    if action == 'confirm_payment' and status == 'store_page_action_executed':
        return ['advance_runner']
    if action == 'logout_account' and status == 'store_page_action_executed':
        if _payment_authorization_click_skipped(paths):
            return ['advance_runner']
        if not _logout_completed(paths):
            return ['advance_runner']
        return ['advance_runner']
    payment_tools = _payment_page_next_tools(result, paths)
    if payment_tools:
        return payment_tools
    if action == 'observe_page':
        observed = _observed_next_tools(_latest_screen_id(result), paths)
        visual = [tool for tool in observed if tool in VISUAL_HANDOFF_TOOLS]
        return visual + ['advance_runner'] if visual else ['advance_runner']
    if action in LOGIN_TOOL_ACTIONS:
        return ['advance_runner']
    if action == 'click_product_buy':
        if status != 'store_page_action_executed' and _latest_screen_id(result) == 'product_popup':
            return ['advance_runner']
        return ['advance_runner']
    if action in {'reveal_payment_authorize', 'adjust_view'}:
        return ['advance_runner']
    if action in {'select_product', 'select_product_variant'}:
        next_from_capture = _observed_next_tools(_latest_screen_id(result), paths)
        visual = [tool for tool in next_from_capture if tool in VISUAL_HANDOFF_TOOLS]
        return visual + ['advance_runner'] if visual else ['advance_runner']
    if action == 'dismiss_popup':
        return ['advance_runner']
    if action in {'continue_to_shop', 'scroll_store', 'switch_purchase_page', 'return_to_shop'}:
        next_from_capture = _observed_next_tools(_latest_screen_id(result), paths)
        visual = [tool for tool in next_from_capture if tool in VISUAL_HANDOFF_TOOLS]
        return visual + ['advance_runner'] if visual else ['advance_runner']
    return ['advance_runner']


def _terminal(result: dict[str, Any]) -> bool:
    status = str(result.get('status') or '')
    return status in {
        'purchase_completed',
        'order_already_completed',
        'authorization_test_completed_no_purchase',
        'authorization_click_skipped_no_purchase',
        'aborted_by_qqma',
        'product_out_of_stock',
        'product_not_found',
        'order_cancelled_by_operator',
    }


def _compact_capture(capture: dict[str, Any]) -> dict[str, Any]:
    return {
        key: capture.get(key)
        for key in ('ok', 'returncode', 'screen_id', 'screen_id_inference', 'screenshot_path', 'metadata_path')
        if key in capture and capture.get(key) not in ('', None)
    }


def _compact_purchase_plan(plan: dict[str, Any]) -> dict[str, Any]:
    compact = {
        key: plan.get(key)
        for key in ('ok', 'screen_id', 'next_command', 'blockers', 'payment_gate_policy', 'skip_click_execution')
        if key in plan and plan.get(key) not in ('', None, [])
    }
    next_command = str(plan.get('next_command') or '')
    if next_command in VISUAL_HANDOFF_TOOLS:
        compact['reason'] = 'QQMA visual handoff required; runner local visual candidates are intentionally not supplied'
    elif plan.get('reason') not in ('', None):
        compact['reason'] = plan.get('reason')
    for key in ('post_variant_payment_reveal', 'post_buy_payment_reveal'):
        reveal = plan.get(key) if isinstance(plan.get(key), dict) else {}
        if reveal:
            compact[key] = {
                item_key: reveal.get(item_key)
                for item_key in ('screen_id', 'screenshot_path', 'wheel_delta', 'executed', 'reason')
                if item_key in reveal and reveal.get(item_key) not in ('', None)
            }
    return compact


def _visual_handoff_command_for_model(command: dict[str, Any], dispatch: dict[str, Any]) -> dict[str, Any]:
    action = str(command.get('action') or '')
    handoff = {
        'action': action,
        'target_product_name': str(command.get('target_product_name') or dispatch.get('target_product_name') or ''),
    }
    if action == 'select_product':
        handoff['reason'] = 'Select only an exact visible target product card; if not exact/currently visible, call advance_runner immediately'
    elif action == 'select_product_variant':
        handoff['reason'] = 'Select only the exact visible xN + USD variant button; if not exact/currently visible, call advance_runner immediately'
    else:
        handoff['reason'] = 'QQMA visual handoff required'
    return {key: value for key, value in handoff.items() if value not in ('', None, [], {})}


def _compact_result_for_model(result: dict[str, Any]) -> dict[str, Any]:
    compact = {
        key: result.get(key)
        for key in (
            'status',
            'action',
            'returncode',
            'reason',
            'required_next_action',
            'manual_handoff_required',
            'order_status',
            'verified_logout',
            'authorization_channel',
            'skip_click_execution',
            'visual_handoff_command',
        )
        if key in result and result.get(key) not in ('', None, [], {})
    }
    blockers = result.get('blockers') if isinstance(result.get('blockers'), list) else []
    if blockers:
        compact['blockers'] = blockers
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    if store_action:
        compact['store_action'] = {
            key: store_action.get(key)
            for key in ('screen_id', 'screenshot_path', 'scroll_method', 'executed', 'requires_post_action_screenshot')
            if key in store_action and store_action.get(key) not in ('', None)
        }
        for key in ('post_variant_payment_reveal', 'post_buy_payment_reveal'):
            reveal = store_action.get(key) if isinstance(store_action.get(key), dict) else {}
            if reveal:
                compact['store_action'][key] = {
                    item_key: reveal.get(item_key)
                    for item_key in ('screen_id', 'screenshot_path', 'wheel_delta', 'executed', 'reason')
                    if item_key in reveal and reveal.get(item_key) not in ('', None)
                }
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    if capture:
        compact['post_action_capture'] = _compact_capture(capture)
    purchase_plan = result.get('purchase_plan') if isinstance(result.get('purchase_plan'), dict) else {}
    if purchase_plan:
        compact['purchase_plan'] = _compact_purchase_plan(purchase_plan)
    auto_terminal = result.get('auto_terminal_result') if isinstance(result.get('auto_terminal_result'), dict) else {}
    if auto_terminal:
        compact['auto_terminal_result'] = {
            key: auto_terminal.get(key)
            for key in ('status', 'action', 'order_status')
            if key in auto_terminal and auto_terminal.get(key) not in ('', None)
        }
    return compact


def _annotate(tool: str, result: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    terminal = _terminal(result)
    return {
        'ok': bool(result.get('status')),
        'tool_action': tool,
        'task_id': str(dispatch.get('task_id') or ''),
        'order_id': str(dispatch.get('source_order_id') or ''),
        'status': str(result.get('status') or ''),
        'result': _compact_result_for_model(result),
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


def _autonomous_state_path(paths: dict[str, Path]) -> Path:
    return paths['purchase_plan'].with_name(paths['purchase_plan'].name.replace('_purchase_plan.json', '_autonomous_runner_state.json'))


def _load_autonomous_state(paths: dict[str, Path]) -> dict[str, Any]:
    path = _autonomous_state_path(paths)
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _save_autonomous_state(paths: dict[str, Path], state: dict[str, Any]) -> None:
    path = _autonomous_state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _dispatch_category_candidates(dispatch: dict[str, Any]) -> list[str]:
    raw = dispatch.get('shop_category_candidates')
    candidates = [str(item or '').strip() for item in raw] if isinstance(raw, list) else []
    for fallback in (dispatch.get('ingame_shop_category_hint'), dispatch.get('product_category'), dispatch.get('category')):
        value = str(fallback or '').strip()
        if value:
            candidates.append(value)
    unique: list[str] = []
    seen: set[str] = set()
    for category in candidates:
        if category and category not in seen:
            seen.add(category)
            unique.append(category)
    return unique


def _completed_category_visits(state: dict[str, Any], category: str) -> int:
    completed = state.get('completed_category_visits')
    if isinstance(completed, dict):
        try:
            value = int(completed.get(category) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    entered = {str(item) for item in state.get('categories_entered') or []}
    scrolls = state.get('scrolls_by_category') if isinstance(state.get('scrolls_by_category'), dict) else {}
    if category in entered and int(scrolls.get(category) or 0) >= MAX_SCROLLS_PER_CATEGORY_VISIT:
        return 1
    return 0


def _product_search_exhausted(dispatch: dict[str, Any], state: dict[str, Any]) -> bool:
    candidates = _dispatch_category_candidates(dispatch)
    if not candidates:
        return False
    for category in candidates:
        if _completed_category_visits(state, category) < MAX_CATEGORY_PASSES:
            return False
    return True


def _runner_bootstrap_in_progress(paths: dict[str, Path]) -> dict[str, Any] | None:
    status_path = paths.get('status')
    if not isinstance(status_path, Path) or not status_path.exists():
        return {
            'status': 'runner_bootstrap_in_progress',
            'action': 'advance_runner',
            'reason': 'runner status is not available yet; advance_runner must wait for autonomous login/shop bootstrap to finish',
            'terminal': False,
        }
    try:
        payload = json.loads(status_path.read_text(encoding='utf-8'))
    except Exception:
        payload = {}
    status = str(payload.get('status') or '').strip()
    if status in {'login_runner_ready', 'needs_qqma_intervention'}:
        return None
    return {
        'status': 'runner_bootstrap_in_progress',
        'action': 'advance_runner',
        'runner_status': status or 'unknown',
        'reason': 'autonomous login/shop bootstrap is still runner-owned; advance_runner must not race it',
        'terminal': False,
    }


def _capture_result(paths: dict[str, Path]) -> dict[str, Any]:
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
    return result


def _execute_autonomous_runner_command(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    command: dict[str, Any],
) -> dict[str, Any]:
    ok, blockers, normalized = validate_runner_command(command, dispatch)
    if not ok:
        return {
            'status': 'runner_autonomous_command_rejected',
            'action': str(command.get('action') or ''),
            'blockers': blockers,
            'command': command,
        }
    paths['command_history'].mkdir(parents=True, exist_ok=True)
    action = str(normalized.get('action') or 'advance_runner')
    command_path = paths['command_history'] / f'{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")}_{action}_runner.json'
    command_path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    result = _execute_command(dispatch, paths, normalized, command_path=command_path)
    if _terminal(result):
        _write_terminal_intervention_report(dispatch, paths, result, commands_processed=0)
    return result


def _advance_runner_until_visual_handoff(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    *,
    max_actions: int = 8,
) -> dict[str, Any]:
    bootstrap_wait = _runner_bootstrap_in_progress(paths)
    if bootstrap_wait:
        return bootstrap_wait
    state = _load_autonomous_state(paths)
    last_result: dict[str, Any] = _capture_result(paths)
    executed: list[dict[str, Any]] = []
    for _ in range(max_actions):
        command = _build_autonomous_next_command(dispatch, paths, last_result, state)
        _save_autonomous_state(paths, state)
        if not command:
            if _product_search_exhausted(dispatch, state):
                result = dict(last_result)
                result['status'] = 'product_not_found'
                result['action'] = 'advance_runner'
                result['reason'] = 'runner exhausted ordered shop categories without QQMA selecting the target product'
                result['runner_actions'] = executed
                _write_terminal_intervention_report(dispatch, paths, result, commands_processed=0)
                return result
            result = dict(last_result)
            result['status'] = 'runner_advance_complete'
            result['action'] = 'advance_runner'
            result['runner_actions'] = executed
            return result
        action = str(command.get('action') or '')
        if action in VISUAL_HANDOFF_TOOLS:
            result = dict(last_result)
            result['status'] = 'runner_visual_handoff_required'
            result['action'] = 'advance_runner'
            result['required_next_action'] = action
            result['visual_handoff_command'] = _visual_handoff_command_for_model(command, dispatch)
            result['runner_actions'] = executed
            return result
        result = _execute_autonomous_runner_command(dispatch, paths, command)
        executed.append({
            'action': action,
            'status': str(result.get('status') or ''),
            'screen_id': _latest_screen_id(result),
        })
        last_result = result
        if _terminal(result):
            result['runner_actions'] = executed
            _save_autonomous_state(paths, state)
            return result
    result = dict(last_result)
    result['status'] = 'runner_advance_step_budget_exhausted'
    result['action'] = 'advance_runner'
    result['runner_actions'] = executed
    _save_autonomous_state(paths, state)
    return result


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


def _existing_terminal_result(paths: dict[str, Path]) -> dict[str, Any] | None:
    report_path = paths.get('intervention_report')
    if not report_path or not report_path.exists():
        return None
    try:
        report = json.loads(report_path.read_text(encoding='utf-8'))
    except Exception:
        return None
    status = str(report.get('status') or '')
    if status not in {
        'purchase_completed',
        'authorization_click_skipped_no_purchase',
        'authorization_test_completed_no_purchase',
        'aborted_by_qqma',
        'product_out_of_stock',
        'order_cancelled_by_operator',
    }:
        return None
    last_result = report.get('last_command_result') if isinstance(report.get('last_command_result'), dict) else {}
    return {
        'status': status,
        'action': str(last_result.get('action') or 'terminal_report'),
        'terminal_report_path': str(report_path),
        'terminal_report_status': status,
        'terminal_report_reused': True,
    }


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
    existing_terminal = _existing_terminal_result(paths)
    if existing_terminal:
        return _annotate(tool, existing_terminal, dispatch, paths)
    if cancelled:
        return _annotate(tool, cancelled, dispatch, paths)
    if not dispatch.get('target_product_name'):
        dispatch = arsenal_orders.create_qqma_recharge_dispatch(order_id, str(payload.get('operator_user_id') or '534612161'))
    if _skip_click_logout_pending(paths) and tool != 'advance_runner':
        return _annotate(tool, _skip_click_logout_required_result(tool), dispatch, paths)
    if tool == 'observe_page':
        return _annotate(tool, {
            'ok': False,
            'status': 'observe_page_not_exposed_to_qqma',
            'action': tool,
            'reason': 'QQMA must use advance_runner for fresh screenshots; runner returns current capture without exposing a separate observe loop',
            'blockers': ['qqma_observe_tool_removed'],
        }, dispatch, paths)
    transition_block = _state_transition_blocked(tool, paths)
    if transition_block:
        return _annotate(tool, transition_block, dispatch, paths)
    if tool in LOGIN_TOOL_ACTIONS:
        result = {
            'ok': False,
            'status': 'login_runner_tool_disabled',
            'action': tool,
            'reason': 'login runner is started autonomously at order dispatch; QQMA must monitor via advance_runner',
            'blockers': ['login_tool_disabled_for_qqma_monitor_session'],
        }
        return _annotate(tool, result, dispatch, paths)
    if tool == 'advance_runner':
        return _annotate(tool, _advance_runner_until_visual_handoff(dispatch, paths), dispatch, paths)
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
            'suggested_next_tools': ['advance_runner'],
            'current_screen_summary': {'screen_id': 'unknown', 'screenshot_path': '', 'metadata_path': '', 'blockers': blockers},
            'qqma_loop_instruction': 'terminal=false: call advance_runner, then retry only when it asks for current screenshot geometry.',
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
