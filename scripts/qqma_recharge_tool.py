#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import arsenal_orders
from qq_agent_service.app import qqma_recharge_main_control_planner as _main_control_planner_module
from qq_agent_service.app.qqma_recharge_main_control_planner import (
    _advance_runner_for_main_control as _core_advance_runner_for_main_control,
    _current_category_label as _core_current_category_label,
    _main_control_page_analysis as _core_main_control_page_analysis,
    _main_control_page_targets as _core_main_control_page_targets,
    _main_control_suggested_next_tools as _core_main_control_suggested_next_tools,
    _mark_main_control_payment_boundary_started as _core_mark_main_control_payment_boundary_started,
    _points_near as _core_points_near,
    _purchase_plan_context as _core_purchase_plan_context,
)
from qq_agent_service.app.qqma_recharge_runner import (
    RECHARGE_FLOW_CATEGORY_LABELS,
    RECHARGE_FLOW_SCREEN_MACROS,
    RUNNER_LOCAL_FIRST_UNKNOWN_TOOLS,
    validate_runner_command,
)
from qq_agent_service.app.qqma_recharge_login_worker import (
    _artifact_paths,
    _autonomous_buy_command,
    _autonomous_confirm_payment_command,
    _autonomous_logout_command,
    _autonomous_select_command,
    _autonomous_variant_command,
    _build_autonomous_next_command,
    _execute_command,
    _center_green_confirm_popup_point,
    _current_purchase_plan,
    _detail_purchase_page_switch_command,
    _json_from_stdout,
    _latest_observation,
    _looks_like_wotb_logged_out_start_page,
    _looks_like_wotb_login_page,
    _load_observation_metadata,
    _observe_current_page,
    _load_purchase_plan,
    _load_dispatch_override,
    _load_store_page_runner,
    _local_artifact_path,
    _logout_completed,
    _payment_authorize_reveal_command,
    _payment_authorization_completed,
    _payment_authorization_click_skipped,
    _top_left_close_point,
    _visual_grid_for_screenshot,
    _write_current_purchase_plan,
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
    'return_to_shop',
    'reveal_payment_authorize',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'confirm_payment',
    'logout_account',
    'coordinate_click',
}
SAFE_ACTIONS = {
    'dismiss_popup',
    'retry_server_connect',
    'coordinate_click',
}
TERMINAL_ACTIONS = {'finalize_purchase_success'}
TERMINAL_ACTIONS.add('abort_with_report')
LOGIN_TOOL_ACTIONS = {'start_login_runner', 'retry_login'}
MAX_CATEGORY_PASSES = 2
QQMA_MAIN_CONTROL_FLOW_MODE = 'qqma_intervention_recharge_flow'
QQMA_MAIN_CONTROL_PROMPT_MODE = 'qqma_main_control_runner_ocr_v1'
QQMA_MAIN_CONTROL_TOOLS = {
    'advance_runner',
    'retry_server_connect',
    'scroll_store',
    'logout_account',
    'finalize_purchase_success',
    'abort_with_report',
    'coordinate_click',
}
QQMA_MAIN_CONTROL_REMOVED_TOOLS = {
    'dismiss_popup',
    'continue_to_shop',
    'return_to_shop',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'reveal_payment_authorize',
    'confirm_payment',
}
QQMA_MAIN_CONTROL_AUTO_OBSERVE_TOOLS = {
    'coordinate_click',
    'scroll_store',
    'retry_server_connect',
    'logout_account',
    'finalize_purchase_success',
}

CATEGORY_KEY_TO_LABEL = {
    'hot': '当红爆款',
    'discount': '优惠',
    'single_discount': '单人优惠',
    'resource': '资源',
    'tank': '坦克',
    'gold': '金币',
    'premium': '高级账号',
    'container': '集装箱',
}
CATEGORY_LABEL_TO_KEY = {label: key for key, label in CATEGORY_KEY_TO_LABEL.items()}


def _normalized_price_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return f"${float(text):.2f} USD"
    except Exception:
        return text


def _normalize_select_product_variant_decision(
    tool: str,
    decision: dict[str, Any],
    dispatch: dict[str, Any],
) -> dict[str, Any]:
    if tool != "select_product_variant" or not isinstance(decision, dict):
        return decision
    normalized = dict(decision)
    product_name = str(
        normalized.get("product_name")
        or normalized.get("target_product_name")
        or dispatch.get("target_product_name")
        or ""
    )
    variant_label = str(
        normalized.get("variant_label")
        or normalized.get("variant")
        or dispatch.get("target_product_name")
        or ""
    )
    price_text = _normalized_price_text(
        normalized.get("price_text")
        or normalized.get("price_usd")
        or normalized.get("usd_price")
        or dispatch.get("expected_usd_price")
        or dispatch.get("max_usd_price")
        or ""
    )
    normalized["screen_id"] = str(normalized.get("screen_id") or "product_detail_page")
    normalized["product_name"] = product_name
    normalized["variant_label"] = variant_label
    normalized["price_text"] = price_text
    if "variant" in normalized and "variant_label" in normalized:
        normalized.pop("variant", None)
    return normalized


def _detail_purchase_runner_handoff_required(
    decision: dict[str, Any],
    matched_candidate: dict[str, Any],
    metadata: dict[str, Any],
    dispatch: dict[str, Any],
    payload: dict[str, Any] | None = None,
) -> bool:
    target_type = str(decision.get('target_type') or '').strip().lower()
    if target_type in {'purchase_option', 'buy_button'}:
        return True
    if bool(
        matched_candidate.get('variant_label')
        or matched_candidate.get('quantity') is not None
    ):
        return True
    screen_id = str(decision.get('screen_id') or metadata.get('screen_id') or '').strip()
    if screen_id != 'product_detail_page':
        return False
    reason_text = ' '.join(
        str(text or '')
        for text in (
            (payload or {}).get('reason'),
            decision.get('reason'),
        )
    )
    lowered_reason = reason_text.casefold()
    if (
        'purchase-boundary' in lowered_reason
        or 'buy button' in lowered_reason
        or 'ocr-visible buy button' in lowered_reason
        or '购买' in reason_text
    ):
        return True
    ocr_text = str(metadata.get('ocr_text') or '')
    expected_price = str(
        matched_candidate.get('price_text')
        or dispatch.get('expected_usd_price')
        or dispatch.get('max_usd_price')
        or ''
    ).strip()
    if expected_price and not expected_price.startswith('$'):
        expected_price = f'${expected_price}'
    return bool(('购买' in ocr_text or 'buy' in ocr_text.casefold()) and expected_price and expected_price in ocr_text)


def _normalize_coordinate_click_decision(
    tool: str,
    decision: dict[str, Any],
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if tool != 'coordinate_click' or not isinstance(decision, dict):
        return decision
    normalized = dict(decision)
    _payload, plan, metadata = _purchase_plan_context(paths)
    screen_id = str(normalized.get('screen_id') or metadata.get('screen_id') or '').strip()
    if screen_id:
        normalized['screen_id'] = screen_id
    matched_candidate = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    target_type = str(normalized.get('target_type') or '').strip().lower()
    if target_type:
        normalized['target_type'] = target_type
    if target_type == 'purchase_option':
        normalized.setdefault('variant_label', str(
            normalized.get('variant_label')
            or matched_candidate.get('variant_label')
            or dispatch.get('target_product_name')
            or ''
        ))
        normalized.setdefault('price_text', _normalized_price_text(
            normalized.get('price_text')
            or matched_candidate.get('price_text')
            or dispatch.get('expected_usd_price')
            or dispatch.get('max_usd_price')
            or ''
        ))
    metadata_path = _path_value(
        normalized.get('metadata_json')
        or normalized.get('sample_metadata')
        or metadata.get('metadata_path')
    )
    if metadata_path:
        normalized.setdefault('metadata_json', metadata_path)
    grid_json = _path_value(normalized.get('grid_json') or normalized.get('visual_grid_json'))
    if not grid_json:
        visual_grid = _visual_grid_for_screenshot(
            str(metadata.get('image_path') or metadata.get('screenshot_path') or '')
        )
        if isinstance(visual_grid, dict) and visual_grid.get('ok'):
            grid_json = _path_value(visual_grid.get('grid_json'))
    if grid_json:
        normalized.setdefault('grid_json', grid_json)
    normalized.setdefault('safe_action_label', 'coordinate_click')
    if _detail_purchase_runner_handoff_required(normalized, matched_candidate, metadata, dispatch, payload):
        normalized.setdefault('runner_post_click_flow', 'steam_authorization')
    return normalized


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


PENDING_FEEDBACK_ACTIONS = {
    'coordinate_click',
    'continue_to_shop',
    'scroll_store',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'dismiss_popup',
    'confirm_payment',
    'logout_account',
    'return_to_shop',
    'retry_server_connect',
}


def _latest_recorded_command(paths: dict[str, Path]) -> dict[str, Any] | None:
    actions = _command_history_actions(paths)
    return actions[-1] if actions else None


def _latest_feedback_mtime(paths: dict[str, Path]) -> float:
    latest = 0.0
    purchase_plan_path = paths.get('purchase_plan')
    if isinstance(purchase_plan_path, Path) and purchase_plan_path.exists():
        latest = max(latest, purchase_plan_path.stat().st_mtime)
    payload, _plan, metadata = _purchase_plan_context(paths)
    for value in (
        payload.get('metadata_path') if isinstance(payload, dict) else '',
        payload.get('screenshot_path') if isinstance(payload, dict) else '',
        metadata.get('metadata_path') if isinstance(metadata, dict) else '',
        metadata.get('image_path') if isinstance(metadata, dict) else '',
        metadata.get('screenshot_path') if isinstance(metadata, dict) else '',
    ):
        path = _local_artifact_path(str(value or ''))
        if path and path.exists():
            latest = max(latest, path.stat().st_mtime)
    store_scan_dir = purchase_plan_path.parent / 'store_scans' if isinstance(purchase_plan_path, Path) else None
    if store_scan_dir and store_scan_dir.exists():
        for path in store_scan_dir.glob('raw_observation_*.json'):
            try:
                latest = max(latest, path.stat().st_mtime)
            except OSError:
                continue
    return latest


def _payment_authorization_marker_payload(paths: dict[str, Path]) -> dict[str, Any]:
    marker_path = paths.get('payment_authorization_marker')
    if not isinstance(marker_path, Path) or not marker_path.exists():
        return {}
    try:
        payload = json.loads(marker_path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _payment_authorization_logout_ready(paths: dict[str, Path]) -> bool:
    payload = _payment_authorization_marker_payload(paths)
    return (
        str(payload.get('status') or '') == 'store_page_action_executed'
        and str(payload.get('action') or '') == 'confirm_payment'
        and (
            bool(payload.get('executed'))
            or (
                str(payload.get('authorization_channel') or '') == 'live_final_purchase_execution'
                and bool(payload.get('skip_click_execution'))
            )
        )
    )


def _pending_feedback_action_block(tool: str, paths: dict[str, Path]) -> dict[str, Any] | None:
    if tool == 'advance_runner':
        return None
    if tool == 'logout_account' and _payment_authorization_logout_ready(paths):
        return None
    latest_command = _latest_recorded_command(paths)
    if not isinstance(latest_command, dict):
        return None
    last_action = str(latest_command.get('action') or '').strip()
    if last_action not in PENDING_FEEDBACK_ACTIONS:
        return None
    command_path = latest_command.get('_history_path')
    if not command_path:
        return None
    try:
        command_mtime = Path(str(command_path)).stat().st_mtime
    except Exception:
        return None
    if _latest_feedback_mtime(paths) > command_mtime:
        return None
    return {
        'status': 'state_transition_blocked',
        'action': tool,
        'required_next_action': 'advance_runner',
        'suggested_next_tools': ['advance_runner'],
        'reason': f'previous runner action {last_action} is still pending fresh feedback; do not submit another visual/macro action before advance_runner returns a newer capture',
    }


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


def _normalize_category_key(value: Any) -> str:
    text = str(value or '').strip()
    if not text:
        return ''
    if text in CATEGORY_KEY_TO_LABEL:
        return text
    return CATEGORY_LABEL_TO_KEY.get(text, '')


def _current_shop_category(paths: dict[str, Path]) -> str:
    _payload, _plan, metadata = _purchase_plan_context(paths)
    return _normalize_category_key(metadata.get('shop_column') or metadata.get('selected_column'))


def _active_category_scan_gate(dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any] | None:
    current_category = _current_shop_category(paths)
    if not current_category:
        return None
    candidates = [_normalize_category_key(item) for item in dispatch.get('shop_category_candidates') or []]
    candidates = [item for item in candidates if item]
    if current_category not in candidates:
        return None
    return {
        'current_category': current_category,
        'current_category_label': CATEGORY_KEY_TO_LABEL.get(current_category, current_category),
    }


def _coordinate_click_category_switch_blocked(
    command: dict[str, Any],
    dispatch: dict[str, Any],
    paths: dict[str, Path],
) -> dict[str, Any] | None:
    decision = command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {}
    if str(command.get('action') or '') != 'coordinate_click':
        return None
    if str(decision.get('target_type') or '').strip() != 'category':
        return None
    target_category = _normalize_category_key(
        decision.get('category') or decision.get('target_category') or decision.get('label')
    )
    if not target_category:
        return None
    gate = _active_category_scan_gate(dispatch, paths)
    if not gate:
        return None
    current_category = str(gate.get('current_category') or '')
    if current_category == target_category:
        return None
    candidates = [_normalize_category_key(item) for item in dispatch.get('shop_category_candidates') or []]
    candidates = [item for item in candidates if item]
    if target_category not in candidates:
        return None
    current_label = str(gate.get('current_category_label') or current_category)
    target_label = CATEGORY_KEY_TO_LABEL.get(target_category, target_category)
    return {
        'status': 'state_transition_blocked',
        'action': 'coordinate_click',
        'required_next_action': 'scroll_store',
        'suggested_next_tools': ['scroll_store', 'advance_runner'],
        'reason': f'current category {current_label} is still active on the page and no other category title has been observed yet; continue scrolling instead of switching early to fallback category {target_label}',
    }


def _abort_before_category_scan_complete_blocked(
    command: dict[str, Any],
    dispatch: dict[str, Any],
    paths: dict[str, Path],
) -> dict[str, Any] | None:
    if str(command.get('action') or '') != 'abort_with_report':
        return None
    gate = _active_category_scan_gate(dispatch, paths)
    if not gate:
        return None
    current_label = str(gate.get('current_category_label') or gate.get('current_category') or '')
    return {
        'status': 'state_transition_blocked',
        'action': 'abort_with_report',
        'required_next_action': 'scroll_store',
        'suggested_next_tools': ['scroll_store', 'advance_runner'],
        'reason': f'current category {current_label} is still active on the page and no other category title has been observed yet; do not abort early before finishing this category visit',
    }


def _detail_purchase_runner_handoff_blocked(
    command: dict[str, Any],
    dispatch: dict[str, Any],
    paths: dict[str, Path],
) -> dict[str, Any] | None:
    if str(command.get('action') or '') != 'coordinate_click':
        return None
    decision = command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {}
    _payload, plan, metadata = _purchase_plan_context(paths)
    matched_candidate = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    if not _detail_purchase_runner_handoff_required(decision, matched_candidate, metadata, dispatch, command):
        return None
    requested_flow = str(
        command.get('runner_post_click_flow')
        or decision.get('runner_post_click_flow')
        or ''
    ).strip().lower()
    if requested_flow == 'steam_authorization':
        return None
    return {
        'status': 'detail_purchase_handoff_required',
        'action': 'coordinate_click',
        'required_next_action': 'coordinate_click',
        'required_field': 'runner_post_click_flow',
        'required_value': 'steam_authorization',
        'reason': (
            'detail purchase confirmation must explicitly hand off to the runner Steam authorization flow; '
            'QQMA must resend coordinate_click with runner_post_click_flow=steam_authorization'
        ),
        'blockers': ['missing_runner_post_click_flow_for_detail_purchase_confirmation'],
        'suggested_payload_patch': {'runner_post_click_flow': 'steam_authorization'},
    }


def _state_transition_blocked(tool: str, paths: dict[str, Path]) -> dict[str, Any] | None:
    last_action = _last_recorded_action(paths)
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
    crop = image.crop((round(width * 0.72), round(height * 0.40), round(width * 0.97), round(height * 0.82)))
    green_pixels = 0
    for red, green, blue in crop.getdata():
        if green >= 100 and red >= 80 and blue <= 60 and green > red + 8:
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
    close_point = _center_green_confirm_popup_point(screenshot_path) if screen_id == 'task_popup' else None
    if close_point is None:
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


def _flow_mode(dispatch: dict[str, Any], payload: dict[str, Any] | None = None) -> str:
    if isinstance(payload, dict):
        prompt_mode = str(payload.get('recharge_prompt_mode') or '').strip()
        if prompt_mode == QQMA_MAIN_CONTROL_PROMPT_MODE:
            return QQMA_MAIN_CONTROL_FLOW_MODE
    return str(dispatch.get('recharge_flow_mode') or '').strip()


def _is_main_control_flow(dispatch: dict[str, Any], payload: dict[str, Any] | None = None) -> bool:
    return _flow_mode(dispatch, payload) == QQMA_MAIN_CONTROL_FLOW_MODE


_purchase_plan_context = _core_purchase_plan_context
_current_category_label = _core_current_category_label
_points_near = _core_points_near
_mark_main_control_payment_boundary_started = _core_mark_main_control_payment_boundary_started
_main_control_suggested_next_tools = _core_main_control_suggested_next_tools


def _main_control_page_targets(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    plan: dict[str, Any],
    paths: dict[str, Path] | None = None,
) -> list[dict[str, Any]]:
    original_loader = _main_control_planner_module.worker._load_store_page_runner
    _main_control_planner_module.worker._load_store_page_runner = _load_store_page_runner
    try:
        return _core_main_control_page_targets(dispatch, metadata, plan, paths or {})
    finally:
        _main_control_planner_module.worker._load_store_page_runner = original_loader


def _main_control_page_analysis(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    plan: dict[str, Any],
    paths: dict[str, Path] | None = None,
    *,
    page_targets: list[dict[str, Any]] | None = None,
    visual_grid: dict[str, Any] | None = None,
) -> dict[str, Any]:
    original_loader = _main_control_planner_module.worker._load_store_page_runner
    _main_control_planner_module.worker._load_store_page_runner = _load_store_page_runner
    try:
        return _core_main_control_page_analysis(
            dispatch,
            metadata,
            plan,
            paths or {},
            page_targets=page_targets,
            visual_grid=visual_grid,
        )
    finally:
        _main_control_planner_module.worker._load_store_page_runner = original_loader


def _advance_runner_for_main_control(dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    original_capture = _main_control_planner_module._capture_result
    original_targets = _main_control_planner_module._main_control_page_targets
    original_analysis = _main_control_planner_module._main_control_page_analysis
    original_runner_loader = _main_control_planner_module.worker._load_store_page_runner
    original_current_plan = _main_control_planner_module.worker._current_purchase_plan
    original_visual_grid = _main_control_planner_module.worker._visual_grid_for_screenshot
    original_write_plan = _main_control_planner_module.worker._write_current_purchase_plan

    def prefer_tool_override(tool_impl: Any, tool_default: Any, planner_impl: Any) -> Any:
        return tool_impl if tool_impl is not tool_default else planner_impl

    capture_impl = prefer_tool_override(_capture_result, _DEFAULT_MAIN_CONTROL_CAPTURE_RESULT, original_capture)
    targets_impl = prefer_tool_override(_main_control_page_targets, _DEFAULT_MAIN_CONTROL_PAGE_TARGETS, original_targets)
    analysis_impl = prefer_tool_override(_main_control_page_analysis, _DEFAULT_MAIN_CONTROL_PAGE_ANALYSIS, original_analysis)
    runner_loader_impl = prefer_tool_override(_load_store_page_runner, _DEFAULT_MAIN_CONTROL_RUNNER_LOADER, original_runner_loader)
    visual_grid_impl = prefer_tool_override(_visual_grid_for_screenshot, _DEFAULT_MAIN_CONTROL_VISUAL_GRID, original_visual_grid)
    write_plan_impl = prefer_tool_override(_write_current_purchase_plan, _DEFAULT_MAIN_CONTROL_WRITE_PLAN, original_write_plan)
    current_plan_impl = prefer_tool_override(_current_purchase_plan, _DEFAULT_MAIN_CONTROL_CURRENT_PLAN, original_current_plan)

    def current_plan_shim(dispatch_arg: dict[str, Any], metadata_arg: dict[str, Any], paths_arg: dict[str, Path] | None = None) -> dict[str, Any]:
        try:
            return current_plan_impl(dispatch_arg, metadata_arg, paths_arg)
        except TypeError:
            return current_plan_impl(dispatch_arg, metadata_arg)

    _main_control_planner_module._capture_result = capture_impl
    _main_control_planner_module._main_control_page_targets = targets_impl
    _main_control_planner_module._main_control_page_analysis = analysis_impl
    _main_control_planner_module.worker._load_store_page_runner = runner_loader_impl
    _main_control_planner_module.worker._current_purchase_plan = current_plan_shim
    _main_control_planner_module.worker._visual_grid_for_screenshot = visual_grid_impl
    _main_control_planner_module.worker._write_current_purchase_plan = write_plan_impl
    try:
        return _core_advance_runner_for_main_control(dispatch, paths)
    finally:
        _main_control_planner_module._capture_result = original_capture
        _main_control_planner_module._main_control_page_targets = original_targets
        _main_control_planner_module._main_control_page_analysis = original_analysis
        _main_control_planner_module.worker._load_store_page_runner = original_runner_loader
        _main_control_planner_module.worker._current_purchase_plan = original_current_plan
        _main_control_planner_module.worker._visual_grid_for_screenshot = original_visual_grid
        _main_control_planner_module.worker._write_current_purchase_plan = original_write_plan


_DEFAULT_MAIN_CONTROL_CAPTURE_RESULT = None
_DEFAULT_MAIN_CONTROL_PAGE_TARGETS = _main_control_page_targets
_DEFAULT_MAIN_CONTROL_PAGE_ANALYSIS = _main_control_page_analysis
_DEFAULT_MAIN_CONTROL_RUNNER_LOADER = _load_store_page_runner
_DEFAULT_MAIN_CONTROL_CURRENT_PLAN = _current_purchase_plan
_DEFAULT_MAIN_CONTROL_VISUAL_GRID = _visual_grid_for_screenshot
_DEFAULT_MAIN_CONTROL_WRITE_PLAN = _write_current_purchase_plan


def _skip_click_logout_pending(paths: dict[str, Path]) -> bool:
    return _payment_authorization_click_skipped(paths) and not _logout_completed(paths)


def _skip_click_logout_required_result(tool: str) -> dict[str, Any]:
    return {
        'status': 'skip_click_logout_required',
        'action': tool,
        'required_next_action': 'advance_runner',
        'reason': 'skip-click authorization boundary is recorded; advance_runner must verify logout before terminal action',
    }


def _autofill_main_control_decision(
    tool: str,
    payload: dict[str, Any],
    dispatch: dict[str, Any],
    paths: dict[str, Path],
) -> dict[str, Any]:
    if isinstance(payload.get('agent_decision'), dict) and payload.get('agent_decision'):
        return dict(payload.get('agent_decision') or {})
    _purchase_plan_payload, plan, metadata = _purchase_plan_context(paths)
    if not metadata:
        return {}
    if tool == 'scroll_store':
        runner = _load_store_page_runner()
        return runner.default_store_scroll_decision(metadata)
    if tool == 'logout_account':
        command = _autonomous_logout_command(dispatch, metadata, 'QQMA main-control requested verified logout')
        return dict(command.get('agent_decision') or {}) if isinstance(command.get('agent_decision'), dict) else {}
    if tool == 'coordinate_click':
        screen_id = str(metadata.get('screen_id') or 'unknown')
        decision = {
            'screen_id': screen_id,
            'reason': 'QQMA OCR-driven coordinate click on a current pre-payment target; runner only executes the supplied safe point',
        }
        if isinstance(payload.get('relative_point'), list):
            decision['relative_point'] = payload.get('relative_point')
        return decision
    return {}


def _suggested_next_tools(result: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path]) -> list[str]:
    status = str(result.get('status') or '')
    action = str(result.get('action') or '')
    if status in {
        'qqma_main_control_observed',
        'runner_bootstrap_in_progress',
        'runner_owned_steam_authorization_chain_running',
        'runner_owned_steam_authorization_chain_complete',
        'runner_owned_steam_authorization_chain_failed',
    } and _is_main_control_flow(dispatch):
        return _main_control_suggested_next_tools(dispatch, result, paths)
    if status == 'runner_visual_handoff_required':
        required = str(result.get('required_next_action') or '')
        return [required, 'advance_runner'] if required in VISUAL_HANDOFF_TOOLS else ['advance_runner']
    if status == 'runner_advance_complete':
        return ['advance_runner']
    if status == 'runner_owned_tool_not_exposed_to_qqma':
        return ['advance_runner']
    if status == 'tool_removed_from_main_control_flow':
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
    if action in {'reveal_payment_authorize'}:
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
        for key in ('ok', 'returncode', 'screenshot_path', 'metadata_path')
        if key in capture and capture.get(key) not in ('', None)
    }


def _compact_purchase_plan(plan: dict[str, Any]) -> dict[str, Any]:
    compact = {
        key: plan.get(key)
        for key in ('ok', 'next_command', 'blockers', 'payment_gate_policy', 'skip_click_execution')
        if key in plan and plan.get(key) not in ('', None, [])
    }
    next_command = str(plan.get('next_command') or '')
    if next_command in VISUAL_HANDOFF_TOOLS:
        compact['reason'] = 'QQMA visual handoff required; runner local visual candidates are intentionally not supplied'
    elif plan.get('reason') not in ('', None):
        compact['reason'] = plan.get('reason')
    matched = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    if matched:
        compact['matched_candidate'] = {
            key: matched.get(key)
            for key in ('product_name', 'price_text', 'price_usd', 'usd_price', 'relative_center', 'variant_label')
            if key in matched and matched.get(key) not in ('', None, [])
        }
    for key in ('post_variant_payment_reveal', 'post_buy_payment_reveal'):
        reveal = plan.get(key) if isinstance(plan.get(key), dict) else {}
        if reveal:
            compact[key] = {
                item_key: reveal.get(item_key)
                for item_key in ('screenshot_path', 'wheel_delta', 'executed', 'reason')
                if item_key in reveal and reveal.get(item_key) not in ('', None)
            }
    return compact


def _strip_screen_id_fields(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_screen_id_fields(item)
            for key, item in value.items()
            if key != 'screen_id'
        }
    if isinstance(value, list):
        return [_strip_screen_id_fields(item) for item in value]
    return value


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
            'tool_execution_status',
            'tool_execution_reason',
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
            for key in ('screenshot_path', 'scroll_method', 'executed', 'requires_post_action_screenshot')
            if key in store_action and store_action.get(key) not in ('', None)
        }
        for key in ('post_variant_payment_reveal', 'post_buy_payment_reveal'):
            reveal = store_action.get(key) if isinstance(store_action.get(key), dict) else {}
            if reveal:
                compact['store_action'][key] = {
                    item_key: reveal.get(item_key)
                    for item_key in ('screenshot_path', 'wheel_delta', 'executed', 'reason')
                    if item_key in reveal and reveal.get(item_key) not in ('', None)
                }
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    if capture:
        compact['post_action_capture'] = _compact_capture(capture)
    purchase_plan = result.get('purchase_plan') if isinstance(result.get('purchase_plan'), dict) else {}
    if purchase_plan:
        compact['purchase_plan'] = _compact_purchase_plan(purchase_plan)
    page_summary = result.get('ocr_page_summary') if isinstance(result.get('ocr_page_summary'), dict) else {}
    if page_summary:
        compact['ocr_page_summary'] = page_summary
    page_analysis = result.get('page_analysis') if isinstance(result.get('page_analysis'), dict) else {}
    if page_analysis:
        compact['page_analysis'] = page_analysis
    click_targets = result.get('ocr_click_targets') if isinstance(result.get('ocr_click_targets'), list) else []
    if click_targets:
        if str(result.get('required_next_action') or '') == 'coordinate_click':
            compact['ocr_click_targets'] = click_targets[:1]
        else:
            compact['ocr_click_targets'] = click_targets[:12]
    if result.get('decision_prompt') not in ('', None):
        prompt = str(result.get('decision_prompt') or '')
        sanitized_parts = []
        for part in prompt.split(' | '):
            stripped = part.strip()
            if stripped.startswith('screen_id=') or stripped.startswith('raw_screen_id=') or stripped.startswith('page_contract='):
                continue
            sanitized_parts.append(stripped)
        compact['decision_prompt'] = ' | '.join(item for item in sanitized_parts if item)
    visual_grid = result.get('visual_grid') if isinstance(result.get('visual_grid'), dict) else {}
    if visual_grid and str(result.get('required_next_action') or '') != 'coordinate_click':
        compact['visual_grid'] = {
            key: visual_grid.get(key)
            for key in ('ok', 'grid_json', 'overlay_image', 'rows', 'cols', 'blockers')
            if key in visual_grid and visual_grid.get(key) not in ('', None, [])
        }
    auto_terminal = result.get('auto_terminal_result') if isinstance(result.get('auto_terminal_result'), dict) else {}
    if auto_terminal:
        compact['auto_terminal_result'] = {
            key: auto_terminal.get(key)
            for key in ('status', 'action', 'order_status')
            if key in auto_terminal and auto_terminal.get(key) not in ('', None)
        }
    for key in ('required_field', 'required_value', 'suggested_payload_patch'):
        if key in result and result.get(key) not in ('', None, [], {}):
            compact[key] = result.get(key)
    return compact


def _response_meta(tool: str, dispatch: dict[str, Any]) -> dict[str, Any]:
    return {
        'schema_version': 'qqma_runner_response_v2',
        'tool': str(tool or ''),
        'task_id': str(dispatch.get('task_id') or ''),
        'order_id': str(dispatch.get('source_order_id') or ''),
    }


def _response_page(result: dict[str, Any]) -> dict[str, Any]:
    compact = _compact_result_for_model(result)
    summary = compact.get('ocr_page_summary') or _latest_summary(result)
    return {
        key: value for key, value in {
            'page_analysis': compact.get('page_analysis') or {},
            'summary': _strip_screen_id_fields(summary or {}),
            'capture': _strip_screen_id_fields(compact.get('post_action_capture') or {}),
            'plan': _strip_screen_id_fields(compact.get('purchase_plan') or {}),
            'targets': _strip_screen_id_fields(compact.get('ocr_click_targets') or []),
            'visual_grid': _strip_screen_id_fields(compact.get('visual_grid') or {}),
        }.items() if value not in ('', None, [], {})
    }


def _response_decision(result: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path], terminal: bool) -> dict[str, Any]:
    compact = _compact_result_for_model(result)
    suggested_next_tools = [] if terminal else _suggested_next_tools(result, dispatch, paths)
    return {
        key: value for key, value in {
            'suggested_next_tools': suggested_next_tools,
            'required_next_action': compact.get('required_next_action'),
            'required_field': compact.get('required_field'),
            'required_value': compact.get('required_value'),
            'suggested_payload_patch': compact.get('suggested_payload_patch'),
            'visual_handoff': compact.get('visual_handoff_command') or {},
            'decision_prompt': compact.get('decision_prompt'),
            'blockers': compact.get('blockers') or [],
        }.items() if value not in ('', None, [], {})
    }


def _response_execution(result: dict[str, Any], terminal: bool) -> dict[str, Any]:
    compact = _compact_result_for_model(result)
    return {
        key: value for key, value in {
            'status': str(result.get('status') or ''),
            'action': compact.get('action'),
            'reason': compact.get('reason'),
            'tool_execution_status': compact.get('tool_execution_status'),
            'tool_execution_reason': compact.get('tool_execution_reason'),
            'terminal': terminal,
            'terminal_reason': str(result.get('status') or '') if terminal else '',
            'manual_handoff_required': compact.get('manual_handoff_required'),
            'order_status': compact.get('order_status'),
            'verified_logout': compact.get('verified_logout'),
            'authorization_channel': compact.get('authorization_channel'),
            'skip_click_execution': compact.get('skip_click_execution'),
            'auto_terminal_result': compact.get('auto_terminal_result') or {},
        }.items() if value not in ('', None, [], {})
    }


def _template_response(
    tool: str,
    result: dict[str, Any],
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    *,
    terminal_override: bool | None = None,
) -> dict[str, Any]:
    terminal = _terminal(result) if terminal_override is None else bool(terminal_override)
    return {
        'ok': bool(result.get('status')),
        'status': str(result.get('status') or ''),
        'meta': _response_meta(tool, dispatch),
        'page': _response_page(result),
        'decision': _response_decision(result, dispatch, paths, terminal),
        'execution': _response_execution(result, terminal),
        'terminal': terminal,
    }


def _annotate(tool: str, result: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    return _template_response(tool, result, dispatch, paths)


def _autofollow_main_control_observation(
    tool: str,
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    result: dict[str, Any],
) -> dict[str, Any]:
    if not _is_main_control_flow(dispatch):
        return result
    if tool not in QQMA_MAIN_CONTROL_AUTO_OBSERVE_TOOLS:
        return result
    if _terminal(result):
        return result
    followup = _advance_runner_for_main_control(dispatch, paths)
    merged = dict(followup)
    merged['action'] = tool
    merged['tool_execution_status'] = str(result.get('status') or '')
    if result.get('reason') not in ('', None):
        merged['tool_execution_reason'] = str(result.get('reason') or '')
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    if store_action:
        merged['store_action'] = store_action
    if 'post_action_capture' not in merged and isinstance(result.get('post_action_capture'), dict):
        merged['post_action_capture'] = dict(result.get('post_action_capture') or {})
    if 'purchase_plan' not in merged and isinstance(result.get('purchase_plan'), dict):
        merged['purchase_plan'] = dict(result.get('purchase_plan') or {})
    if str(merged.get('status') or '') == 'qqma_main_control_observed':
        merged['reason'] = f'{tool} executed; same-tool fresh OCR/page truth returned without requiring a separate advance_runner call'
    _append_advance_runner_timing_event(paths, {
        'event': 'main_control_tool_followup_observed',
        'tool': tool,
        'task_id': str(dispatch.get('task_id') or ''),
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'tool_execution_status': str(result.get('status') or ''),
        'followup_status': str(merged.get('status') or ''),
        'followup_observed_at': datetime.now(timezone.utc).isoformat(),
        'followup_observed_ms': int(time.time() * 1000),
    })
    return merged


def _append_advance_runner_timing_event(paths: dict[str, Path], event: dict[str, Any]) -> None:
    path = paths.get('advance_runner_timing')
    if not isinstance(path, Path):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(event)
    payload.setdefault('recorded_at', datetime.now(timezone.utc).isoformat())
    payload.setdefault('recorded_at_ms', int(time.time() * 1000))
    with path.open('a', encoding='utf-8') as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + '\n')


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
    newest_runner_context_mtime = 0.0
    if isinstance(status_path, Path) and status_path.exists():
        newest_runner_context_mtime = max(newest_runner_context_mtime, status_path.stat().st_mtime)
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
    for key in ('event', 'intervention_report'):
        state_path = paths.get(key)
        if not isinstance(state_path, Path) or not state_path.exists():
            continue
        newest_runner_context_mtime = max(newest_runner_context_mtime, state_path.stat().st_mtime)
        try:
            state_payload = json.loads(state_path.read_text(encoding='utf-8'))
        except Exception:
            continue
        if str(state_payload.get('status') or '').strip() == 'needs_qqma_intervention':
            return None
    purchase_plan_path = paths.get('purchase_plan')
    if isinstance(purchase_plan_path, Path) and purchase_plan_path.exists():
        purchase_plan_mtime = purchase_plan_path.stat().st_mtime
        purchase_plan_payload = _load_purchase_plan(paths)
        plan = purchase_plan_payload.get('purchase_plan') if isinstance(purchase_plan_payload.get('purchase_plan'), dict) else {}
        observed_screen_id = str(
            purchase_plan_payload.get('screen_id')
            or plan.get('screen_id')
            or ''
        ).strip()
        if (
            purchase_plan_mtime >= newest_runner_context_mtime
            and observed_screen_id not in {'', 'unknown', 'login_page', 'loading_page'}
        ):
            return None
    return {
        'status': 'runner_bootstrap_in_progress',
        'action': 'advance_runner',
        'runner_status': status or 'unknown',
        'reason': 'autonomous login/shop bootstrap is still runner-owned; advance_runner must not race it',
        'terminal': False,
    }


def _capture_result(paths: dict[str, Path]) -> dict[str, Any]:
    capture_payload = _observe_current_page(paths)
    result = {
        'status': 'observed' if bool(capture_payload.get('ok')) else 'observe_failed',
        'action': 'observe_page',
        'returncode': int(capture_payload.get('returncode') or 0),
        'post_action_capture': dict(capture_payload),
    }
    if isinstance(capture_payload.get('page_analysis'), dict) and capture_payload.get('page_analysis'):
        result['page_analysis'] = dict(capture_payload.get('page_analysis') or {})
    return result


if _DEFAULT_MAIN_CONTROL_CAPTURE_RESULT is None:
    _DEFAULT_MAIN_CONTROL_CAPTURE_RESULT = _capture_result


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
    if _is_main_control_flow(dispatch, payload) and tool in QQMA_MAIN_CONTROL_REMOVED_TOOLS:
        return {
            'schema_version': 'qqma_runner_command_v1',
            'task_id': str(dispatch.get('task_id') or ''),
            'source_order_id': str(dispatch.get('source_order_id') or ''),
            'action': tool,
            'reason': 'this tool is removed from qqma main-control flow; use coordinate_click from current OCR page targets instead',
            'removed_from_main_control': True,
        }
    decision = payload.get('agent_decision') if isinstance(payload.get('agent_decision'), dict) else {}
    decision = _normalize_select_product_variant_decision(tool, decision, dispatch)
    if not decision and _is_main_control_flow(dispatch, payload):
        decision = _autofill_main_control_decision(tool, payload, dispatch, _artifact_paths(str(dispatch.get('task_id') or payload.get('task_id') or '')))
        decision = _normalize_select_product_variant_decision(tool, decision, dispatch)
    decision = _normalize_coordinate_click_decision(
        tool,
        decision,
        dispatch,
        _artifact_paths(str(dispatch.get('task_id') or payload.get('task_id') or '')),
        payload,
    )
    command = {
        'schema_version': 'qqma_runner_command_v1',
        'task_id': str(dispatch.get('task_id') or ''),
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'action': tool,
        'reason': str(payload.get('reason') or decision.get('reason') or 'QQMA recharge tool-loop action'),
    }
    payload_runner_post_click_flow = str(payload.get('runner_post_click_flow') or '').strip()
    if payload_runner_post_click_flow:
        command['runner_post_click_flow'] = payload_runner_post_click_flow
    if decision:
        command['agent_decision'] = decision
        runner_post_click_flow = str(decision.get('runner_post_click_flow') or '').strip()
        if runner_post_click_flow:
            command['runner_post_click_flow'] = runner_post_click_flow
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
                'action': str(decision.get('safe_action_label') or ('coordinate_click' if tool == 'coordinate_click' else tool)),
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
        dispatch = {'task_id': task_id, 'source_order_id': order_id}
        return _template_response(
            tool,
            {'status': 'missing_order_or_task_id', 'action': tool, 'reason': 'task_id or source_order_id is missing'},
            dispatch,
            {},
            terminal_override=True,
        )
    paths = _artifact_paths(task_id)
    request_received_at = datetime.now(timezone.utc).isoformat()
    request_received_ms = int(time.time() * 1000)
    _append_advance_runner_timing_event(paths, {
        'event': 'qqma_tool_request_received',
        'tool': tool,
        'task_id': task_id,
        'source_order_id': order_id,
        'request_received_at': request_received_at,
        'request_received_ms': request_received_ms,
    })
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
        dispatch = arsenal_orders.create_qqma_recharge_dispatch(
            order_id,
            str(payload.get('operator_user_id') or '534612161'),
            flow_mode=_flow_mode(dispatch, payload) or 'autonomous_full_recharge_flow',
        )
    if _skip_click_logout_pending(paths) and tool not in {'advance_runner', 'logout_account'}:
        return _annotate(tool, _skip_click_logout_required_result(tool), dispatch, paths)
    if tool == 'observe_page':
        return _annotate(tool, {
            'ok': False,
            'status': 'observe_page_not_exposed_to_qqma',
            'action': tool,
            'reason': 'QQMA must use advance_runner for fresh screenshots; runner returns current capture without exposing a separate observe loop',
            'blockers': ['qqma_observe_tool_removed'],
        }, dispatch, paths)
    pending_feedback_block = _pending_feedback_action_block(tool, paths)
    if pending_feedback_block:
        return _annotate(tool, pending_feedback_block, dispatch, paths)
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
        if _is_main_control_flow(dispatch, payload):
            raw_result = _advance_runner_for_main_control(dispatch, paths)
        else:
            raw_result = _advance_runner_until_visual_handoff(dispatch, paths)
        capture = raw_result.get('post_action_capture') if isinstance(raw_result.get('post_action_capture'), dict) else {}
        _append_advance_runner_timing_event(paths, {
            'event': 'advance_runner_response_ready',
            'tool': tool,
            'task_id': task_id,
            'source_order_id': order_id,
            'request_received_at': request_received_at,
            'request_received_ms': request_received_ms,
            'response_ready_at': datetime.now(timezone.utc).isoformat(),
            'response_ready_ms': int(time.time() * 1000),
            'status': str(raw_result.get('status') or ''),
            'screen_id': str(capture.get('screen_id') or raw_result.get('screen_id') or ''),
            'metadata_path': str(capture.get('metadata_path') or ''),
            'screenshot_path': str(capture.get('screenshot_path') or ''),
        })
        return _annotate(tool, raw_result, dispatch, paths)
    if _is_main_control_flow(dispatch, payload) and tool in QQMA_MAIN_CONTROL_REMOVED_TOOLS:
        return _annotate(tool, {
            'status': 'tool_removed_from_main_control_flow',
            'action': tool,
            'reason': 'this tool is removed from qqma main-control flow; use coordinate_click on current OCR targets before Steam, then advance_runner; after Steam starts, only advance_runner is allowed until runner reports the authorization-chain result',
            'blockers': ['tool_removed_from_main_control_flow'],
        }, dispatch, paths)
    if tool in STORE_ACTIONS or tool in SAFE_ACTIONS or tool in TERMINAL_ACTIONS:
        command = _command_for(tool, payload, dispatch)
        detail_purchase_handoff_block = _detail_purchase_runner_handoff_blocked(command, dispatch, paths)
        if detail_purchase_handoff_block:
            return _annotate(tool, detail_purchase_handoff_block, dispatch, paths)
        category_switch_block = _coordinate_click_category_switch_blocked(command, dispatch, paths)
        if category_switch_block:
            return _annotate(tool, category_switch_block, dispatch, paths)
        abort_scan_block = _abort_before_category_scan_complete_blocked(command, dispatch, paths)
        if abort_scan_block:
            return _annotate(tool, abort_scan_block, dispatch, paths)
        ok, blockers, normalized = validate_runner_command(command, dispatch)
    else:
        command = {}
        ok, blockers, normalized = False, [f'unknown_tool:{tool}'], {}
    if not ok:
        if command.get('removed_from_main_control'):
            blockers.append('tool removed from qqma main-control flow; use coordinate_click plus advance_runner OCR loop instead')
        return _template_response(
            tool,
            {
                'status': 'command_input_invalid',
                'action': tool,
                'reason': 'runner command validation failed',
                'blockers': blockers,
            },
            dispatch,
            paths,
            terminal_override=False,
        )
    if tool in STORE_ACTIONS or tool in SAFE_ACTIONS or tool in TERMINAL_ACTIONS:
        paths['command_history'].mkdir(parents=True, exist_ok=True)
        command_path = paths['command_history'] / f'{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")}_{tool}_tool.json'
        command_path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        _append_advance_runner_timing_event(paths, {
            'event': 'qqma_command_writeback',
            'tool': tool,
            'task_id': task_id,
            'source_order_id': order_id,
            'request_received_at': request_received_at,
            'request_received_ms': request_received_ms,
            'command_written_at': datetime.now(timezone.utc).isoformat(),
            'command_written_ms': int(time.time() * 1000),
            'command_path': str(command_path),
            'action': str(normalized.get('action') or tool),
        })
        result = _execute_command(dispatch, paths, normalized, command_path=command_path)
        if _is_main_control_flow(dispatch, payload) and tool == 'coordinate_click':
            decision = normalized.get('agent_decision') if isinstance(normalized.get('agent_decision'), dict) else {}
            _mark_main_control_payment_boundary_started(
                dispatch,
                paths,
                decision.get('relative_point') if isinstance(decision.get('relative_point'), list) else None,
                result,
            )
        result = _autofollow_main_control_observation(tool, dispatch, paths, result)
        if _terminal(result):
            _write_terminal_intervention_report(dispatch, paths, result, commands_processed=0)
        return _annotate(tool, result, dispatch, paths)
    return _template_response(
        tool,
        {'status': f'unknown_tool:{tool}', 'action': tool, 'reason': 'tool is not supported by qqma_recharge_tool'},
        dispatch,
        paths,
        terminal_override=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--tool', required=True)
    args = parser.parse_args()
    payload = _load_json_stdin()
    print(json.dumps(run(args.tool, payload), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
