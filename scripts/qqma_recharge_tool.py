#!/usr/bin/env python3
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Ensure standalone execution resolves the canonical repository package entry.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qq_agent_service.app import arsenal_orders
from qq_agent_service.app import qqma_recharge_session_lifecycle
from qq_agent_service.app import qqma_recharge_login_worker as worker
from qq_agent_service.app import qqma_session_routes
from qq_agent_service.app.qqma_recharge_action_payload import recharge_action_decision_from_payload
from qq_agent_service.app.openclaw_tool_bridge_paths import openclaw_readable_path, windows_native_path
from qq_agent_service.app.qqma_recharge_main_control_rules import (
    QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE,
    QQMA_MAIN_CONTROL_SHOP_CATEGORY_TITLE_GATE_LINE,
    QQMA_MAIN_CONTROL_SHOP_SCROLL_CONTRACT_LINE,
    QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA,
    QQMA_MAIN_CONTROL_TARGET_TYPE_ENUM_LINE,
    qqma_main_control_store_entry_line,
)
from qq_agent_service.app.qqma_recharge_tool_runtime import (
    build_tool_result_bridge,
    desktop_page_for_model,
    compact_tool_result_text_payload as _runtime_tool_result_text_payload,
)
from qq_agent_service.app.qqma_desktop_action_contract import COMMON_ACTIONS, PUBLIC_ACTION_FIELDS, normalize_action, normalize_result, validate_public_action
from qq_agent_service.app import qqma_desktop_action_runtime as desktop_runtime
from qq_agent_service.app.qqma_recharge_runner import (
    QQMA_WRITABLE_PAGE_TYPES,
    RECHARGE_FLOW_CATEGORY_LABELS,
    RECHARGE_FLOW_SCREEN_MACROS,
    RUN_ARTIFACT_ROOT,
    RUNNER_LOCAL_FIRST_UNKNOWN_TOOLS,
    validate_runner_command,
)

OPENCLAW_INLINE_IMAGE_MAX_BYTES = 1_900_000
from qq_agent_service.app.qqma_recharge_login_worker import (
    _artifact_paths,
    _autonomous_logout_command,
    _autonomous_select_command,
    _autonomous_variant_command,
    _build_autonomous_next_command,
    _execute_command,
    _center_green_confirm_popup_point,
    _current_flow_state,
    _dispatch_skip_final_authorization_click,
    _detail_purchase_page_switch_command,
    _json_from_stdout,
    _latest_observation,
    _looks_like_wotb_logged_out_start_page,
    _looks_like_wotb_login_page,
    _load_observation_metadata,
    _load_page_fact,
    _load_flow_state,
    _observe_current_page,
    _load_dispatch_override,
    _load_store_page_runner,
    _local_artifact_path,
    _logout_completed,
    _payment_authorization_completed,
    _payment_authorization_click_skipped,
    _payment_authorization_marker_path,
    _top_left_close_point,
    _visual_grid_for_screenshot,
    _write_flow_state,
    _write_terminal_intervention_report as _worker_write_terminal_intervention_report,
    run as _run_login_runner,
)

QQMA_VISIBLE_TOOLS = {
    'waiting',
    'select_product',
    'select_product_variant',
}


def _write_terminal_intervention_report(
    dispatch: dict[str, Any], paths: dict[str, Path], result: dict[str, Any], *, commands_processed: int,
) -> None:
    """Persist terminal business evidence before the cleanup-only coordinator sees it."""
    _worker_write_terminal_intervention_report(
        dispatch, paths, result, commands_processed=commands_processed,
    )
    try:
        lifecycle = qqma_recharge_session_lifecycle.mark_terminal(dispatch, paths, result)
    except Exception as exc:
        lifecycle = {'ok': False, 'reason': f'{exc.__class__.__name__}:{str(exc)[:180]}'}
    report_path = paths.get('intervention_report')
    if isinstance(report_path, Path) and report_path.exists():
        try:
            report = json.loads(report_path.read_text(encoding='utf-8'))
            if isinstance(report, dict):
                report['session_lifecycle'] = lifecycle
                report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        except Exception:
            pass
RUNNER_OWNED_TOOLS = {
    'scroll_store',
    'return_to_shop',
    'switch_purchase_page',
    'logout_account',
    'dismiss_popup',
    'retry_server_connect',
}
VISUAL_HANDOFF_TOOLS = {'select_product', 'select_product_variant'}

STORE_ACTIONS = {
    'scroll_store',
    'return_to_shop',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'logout_account',
    'coordinate_click',
}
SAFE_ACTIONS = {
    'dismiss_popup',
    'retry_server_connect',
}
TERMINAL_ACTIONS = {'abort_with_report'}
LOGIN_TOOL_ACTIONS = {'start_login_runner', 'retry_login'}
MAX_CATEGORY_PASSES = 2
QQMA_MAIN_CONTROL_FLOW_MODE = 'qqma_intervention_recharge_flow'
QQMA_MAIN_CONTROL_PROMPT_MODE = 'qqma_main_control_runner_vision_v1'
QQMA_MAIN_CONTROL_TOOLS = {
    'waiting',
    'scroll_store',
    'logout_account',
    'abort_with_report',
    'coordinate_click',
}
QQMA_MAIN_CONTROL_REMOVED_TOOLS = {
    'advance_runner',
    'dismiss_popup',
    'return_to_shop',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'retry_server_connect',
}
QQMA_MAIN_CONTROL_AUTO_OBSERVE_TOOLS = {
    'waiting',
    'coordinate_click',
    'scroll_store',
    'logout_account',
}
QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE = 'waiting_for_judgment'
LOBBY_SHOP_CART_RELATIVE_POINT = [0.937, 0.066]
_LAST_OBSERVE_PAGE_TYPE = ''

CATEGORY_KEY_TO_LABEL = {
    'hot': '当红爆款',
    'discount': '优惠',
    'single_discount': '单人优惠',
    'resource': '资源',
    'tank': '坦克',
    'gold': '金币',
    'esports': '电竞',
    'premium': '高级账号',
    'container': '集装箱',
    'paint': '涂装',
}
CATEGORY_LABEL_TO_KEY = {label: key for key, label in CATEGORY_KEY_TO_LABEL.items()}
QQMA_WRITABLE_PAGE_TYPE_SET = set(QQMA_WRITABLE_PAGE_TYPES)

SHOP_CATEGORY_RAIL_GUIDE = QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE


def _page_type_value(payload: dict[str, Any] | None, default: str = 'unknown') -> str:
    if not isinstance(payload, dict):
        return default
    page_type = str(payload.get('page_type') or '').strip()
    return page_type or default


def _qqma_visible_page_type(page_type: Any) -> str:
    normalized = str(page_type or '').strip()
    if normalized in {'', 'unknown'}:
        return QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE
    return normalized


def _normalized_price_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return f"${float(text):.2f} USD"
    except Exception:
        return text


def _normalize_qqma_writable_page_type(value: Any) -> str:
    page_type = str(value or '').strip()
    return page_type if page_type in QQMA_WRITABLE_PAGE_TYPE_SET else ''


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
    normalized["page_type"] = _normalize_qqma_writable_page_type(
        normalized.get("page_type") or "product_detail_page"
    ) or "product_detail_page"
    normalized["product_name"] = product_name
    normalized["variant_label"] = variant_label
    normalized["price_text"] = price_text
    if "variant" in normalized:
        normalized.pop("variant", None)
    return normalized


def _coerce_relative_point(value: Any) -> list[float | int] | None:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            x = float(value[0])
            y = float(value[1])
        except Exception:
            return None
        if 0 < x <= 1 and 0 < y <= 1:
            return [x, y]
        return [int(x), int(y)]
    if isinstance(value, dict):
        x = value.get('x')
        y = value.get('y')
        if x is None or y is None:
            return None
        try:
            xf = float(x)
            yf = float(y)
        except Exception:
            return None
        if 0 < xf <= 1 and 0 < yf <= 1:
            return [xf, yf]
        return [int(xf), int(yf)]
    if isinstance(value, str):
        parts = [part.strip() for part in value.split(',')]
        if len(parts) != 2:
            return None
        try:
            x = float(parts[0])
            y = float(parts[1])
        except Exception:
            return None
        if 0 < x <= 1 and 0 < y <= 1:
            return [x, y]
        return [int(x), int(y)]
    return None


def _price_text_matches(left: Any, right: Any) -> bool:
    return str(left or '').strip() == str(right or '').strip()


def _coordinate_click_product_relative_point(
    decision: dict[str, Any],
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
) -> list[int] | None:
    product_name = str(decision.get('product_name') or dispatch.get('target_product_name') or '').strip()
    if not product_name:
        return None
    price_text = str(
        decision.get('price_text')
        or decision.get('price_usd')
        or dispatch.get('expected_usd_price')
        or dispatch.get('max_usd_price')
        or ''
    ).strip()
    runner = _load_store_page_runner()
    labels_match = getattr(runner, 'labels_match', None)
    candidate_relative_point = getattr(runner, 'candidate_relative_point', None)
    if not callable(labels_match) or not callable(candidate_relative_point):
        return None
    candidates = metadata.get('products') if isinstance(metadata.get('products'), list) else []
    same_title: list[dict[str, Any]] = []
    priced_same_title: list[dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        candidate_name = candidate.get('product_name') or candidate.get('name')
        if not labels_match(product_name, candidate_name):
            continue
        point = candidate_relative_point(candidate)
        if not point:
            continue
        same_title.append(candidate)
        candidate_price = str(
            candidate.get('price_text')
            or candidate.get('price_usd')
            or candidate.get('usd_price')
            or ''
        ).strip()
        if price_text and _price_text_matches(candidate_price, price_text):
            priced_same_title.append(candidate)
    preferred = priced_same_title[0] if len(priced_same_title) == 1 else None
    if preferred is None and len(same_title) == 1:
        preferred = same_title[0]
    return candidate_relative_point(preferred) if isinstance(preferred, dict) else None


def _resolve_canonical_target_type(decision: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    """Resolve internal routing from page fact + same-frame cell + reason only."""
    resolved = dict(decision)
    page = str(resolved.get('page_type') or metadata.get('page_type') or '').strip().lower()
    cell = str(resolved.get('grid_cell') or '').strip().upper()
    reason = str(resolved.get('reason') or '').strip().lower()
    if page in {'lobby_page', 'garage_page'} and any(x in reason for x in ('shop', '商店', '商城', 'entry', '入口')):
        target = 'shop_entry'
    elif page == 'shop_page' and re.fullmatch(r'R\d{1,2}C0?[1-3](?::[1-4])?', cell):
        target = 'shop_category'
    elif page == 'shop_page':
        target = 'target_product'
    elif page == 'product_detail_page':
        target = 'buy_button' if any(x in reason for x in ('buy', 'purchase', '购买', '购买按钮', '购买商品')) else ('page_exit' if any(x in reason for x in ('back', 'close', 'return', '返回', '关闭', '退出')) else 'target_product')
    elif page == 'payment_page':
        target = 'page_exit' if any(x in reason for x in ('back', 'close', 'return', 'cancel', '返回', '关闭', '退出', '取消')) else ('authorize_button' if any(x in reason for x in ('authoriz', '授权', '确认付款', '支付')) else 'page_exit')
    else:
        target = 'page_exit' if any(x in reason for x in ('back', 'close', 'return', '返回', '关闭', '退出')) else ''
    if target:
        resolved['target_type'] = target
    return resolved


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
    target_type = str(normalized.get('target_type') or '').strip().lower()
    if target_type == 'close_button':
        normalized['target_type'] = 'page_exit'
    payload_dict = payload if isinstance(payload, dict) else {}
    point = _coerce_relative_point(normalized.get('relative_point'))
    if point is None:
        point = _coerce_relative_point(payload_dict.get('relative_point'))
    if point is None:
        point = _coerce_relative_point(payload_dict.get('agent_decision.relative_point'))
    if point is None and payload_dict.get('x') is not None and payload_dict.get('y') is not None:
        point = _coerce_relative_point([payload_dict.get('x'), payload_dict.get('y')])
    _, metadata = _flow_state_context(paths)
    normalized = _resolve_canonical_target_type(normalized, metadata)
    if point is None:
        point = _coordinate_click_product_relative_point(normalized, dispatch, metadata)
    if point is not None:
        normalized['relative_point'] = point
    requested_page_type = (
        normalized.get('page_type')
        or payload_dict.get('page_type')
        or payload_dict.get('agent_decision.page_type')
    )
    if not _is_main_control_flow(dispatch, payload_dict) and not requested_page_type:
        requested_page_type = _page_type_value(metadata, default='')
    page_type = _normalize_qqma_writable_page_type(requested_page_type)
    if page_type:
        normalized['page_type'] = page_type
    else:
        normalized.pop('page_type', None)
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
        normalized['grid_json'] = windows_native_path(grid_json)
    for path_key in ('visual_grid_json', 'metadata_json', 'sample_metadata'):
        if normalized.get(path_key):
            normalized[path_key] = windows_native_path(normalized.get(path_key))
    return normalized


def _load_json_stdin() -> dict[str, Any]:
    import sys

    try:
        payload = json.loads(sys.stdin.read() or '{}')
    except Exception as exc:
        raise SystemExit(f'invalid JSON stdin: {exc}') from exc
    return payload if isinstance(payload, dict) else {}


def _order_id_from_task_id(task_id: str) -> str:
    text = str(task_id or '').strip()
    prefix = 'qqma-recharge-'
    if not text.startswith(prefix):
        return ''
    return text[len(prefix):].strip()


def _load_dispatch_from_path(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _dispatch_for_task_id(task_id: str) -> dict[str, Any]:
    text = str(task_id or '').strip()
    if not text:
        return {}
    dispatch_path = _artifact_paths(text).get('dispatch')
    if not isinstance(dispatch_path, Path) or not dispatch_path.exists():
        return {}
    return _load_dispatch_from_path(dispatch_path)


def _order_id_from_session_id(session_id: str) -> str:
    text = str(session_id or '').strip()
    marker = ':recharge:'
    if marker not in text:
        return ''
    return text.split(marker, 1)[1].strip()


def _dispatch_candidate_for_order_id(order_id: str) -> dict[str, Any]:
    text = str(order_id or '').strip()
    if not text:
        return {}
    task_id = f'qqma-recharge-{text}'
    dispatch = _dispatch_for_task_id(task_id)
    if not dispatch:
        return {}
    dispatch_order_id = str(dispatch.get('source_order_id') or dispatch.get('order_id') or '').strip()
    if dispatch_order_id and dispatch_order_id != text:
        return {}
    dispatch_path = _artifact_paths(task_id).get('dispatch')
    mtime = 0.0
    if isinstance(dispatch_path, Path) and dispatch_path.exists():
        try:
            mtime = dispatch_path.stat().st_mtime
        except Exception:
            mtime = 0.0
    return {
        'dispatch': dispatch,
        'task_id': task_id,
        'source_order_id': text,
        'path': dispatch_path,
        'mtime': mtime,
    }


def _active_route_order_ids() -> list[str]:
    seen: set[str] = set()
    order_ids: list[str] = []
    try:
        routes = qqma_session_routes.active_routes()
    except Exception:
        routes = []
    for route in routes:
        if not isinstance(route, dict):
            continue
        if str(route.get('lane') or '').strip() != 'recharge':
            continue
        order_id = _order_id_from_session_id(str(route.get('session_id') or '').strip())
        if not order_id or order_id in seen:
            continue
        seen.add(order_id)
        order_ids.append(order_id)
    return order_ids


def _active_dispatch_candidates() -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for order_id in _active_route_order_ids():
        candidate = _dispatch_candidate_for_order_id(order_id)
        if not candidate:
            continue
        seen.add(order_id)
        candidates.append(candidate)
    active_order = arsenal_orders.active_qqma_recharge_order()
    active_order_id = str((active_order or {}).get('order_id') or '').strip()
    if active_order_id and active_order_id not in seen:
        candidate = _dispatch_candidate_for_order_id(active_order_id)
        if candidate:
            candidates.append(candidate)
    candidates.sort(key=lambda item: float(item.get('mtime') or 0.0), reverse=True)
    return candidates


def _recent_dispatch_candidates() -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    try:
        dispatch_paths = sorted(
            RUN_ARTIFACT_ROOT.glob('qqma-recharge-*_dispatch.json'),
            key=lambda path: path.stat().st_mtime if path.exists() else 0.0,
            reverse=True,
        )
    except Exception:
        return candidates
    for path in dispatch_paths:
        dispatch = _load_dispatch_from_path(path)
        if not dispatch:
            continue
        task_id = str(dispatch.get('task_id') or path.name.removesuffix('_dispatch.json')).strip()
        order_id = str(dispatch.get('source_order_id') or dispatch.get('order_id') or _order_id_from_task_id(task_id)).strip()
        if not task_id or not order_id:
            continue
        try:
            mtime = path.stat().st_mtime
        except Exception:
            mtime = 0.0
        candidates.append({
            'dispatch': dispatch,
            'task_id': task_id,
            'source_order_id': order_id,
            'path': path,
            'mtime': mtime,
        })
    return candidates


def _resolve_order_and_task_id(payload: dict[str, Any]) -> tuple[str, str]:
    order_id = str(payload.get('source_order_id') or payload.get('order_id') or '').strip()
    task_id = str(payload.get('task_id') or '').strip()
    if order_id and not task_id:
        task_id = f'qqma-recharge-{order_id}'
    if task_id and not order_id:
        dispatch = _dispatch_for_task_id(task_id)
        if dispatch:
            order_id = str(dispatch.get('source_order_id') or dispatch.get('order_id') or '').strip()
        if not order_id:
            order_id = _order_id_from_task_id(task_id)
    if not task_id and not order_id:
        candidates = _active_dispatch_candidates()
        if not candidates:
            candidates = _recent_dispatch_candidates()
        if candidates:
            candidate = candidates[0]
            task_id = str(candidate.get('task_id') or '').strip()
            order_id = str(candidate.get('source_order_id') or '').strip()
    return order_id, task_id


def _summary_from_capture(capture: dict[str, Any]) -> dict[str, Any]:
    return {
        'page_type': _page_type_value(capture),
        'screenshot_path': str(capture.get('image_path') or capture.get('screenshot_path') or ''),
        'metadata_path': str(capture.get('metadata_path') or ''),
        'blockers': capture.get('blockers') if isinstance(capture.get('blockers'), list) else [],
        'matched_product_name': '',
        'matched_price_usd': None,
    }


def _capture_with_visual_grid(capture: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(capture, dict) or not capture:
        return {}
    enriched = dict(capture)
    visual_grid = enriched.get('visual_grid') if isinstance(enriched.get('visual_grid'), dict) else {}
    if not visual_grid:
        screenshot_path = str(enriched.get('screenshot_path') or enriched.get('image_path') or '').strip()
        if screenshot_path:
            generated = _visual_grid_for_screenshot(screenshot_path)
            if isinstance(generated, dict) and generated.get('ok'):
                visual_grid = generated
    if visual_grid:
        enriched['visual_grid'] = visual_grid
    return enriched


def _latest_summary(result: dict[str, Any]) -> dict[str, Any]:
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    return {
        'page_type': _page_type_value(capture, default=_page_type_value(store_action)),
        'screenshot_path': str(capture.get('screenshot_path') or store_action.get('screenshot_path') or ''),
        'metadata_path': str(capture.get('metadata_path') or ''),
        'blockers': result.get('blockers') if isinstance(result.get('blockers'), list) else [],
        'matched_product_name': '',
        'matched_price_usd': None,
    }


def _sanitize_page_summary(summary: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(summary, dict):
        return {}
    sanitized = _strip_legacy_screen_id_fields(summary)
    legacy_matched = sanitized.pop('matched_candidate', None)
    if isinstance(legacy_matched, dict) and not isinstance(sanitized.get('matched_target'), dict):
        sanitized['matched_target'] = legacy_matched
    sanitized.pop('next_command', None)
    return sanitized


def _latest_page_type(result: dict[str, Any]) -> str:
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    flow_state = result.get('flow_state') if isinstance(result.get('flow_state'), dict) else {}
    post_buy_reveal = store_action.get('post_buy_payment_reveal') if isinstance(store_action.get('post_buy_payment_reveal'), dict) else {}
    post_variant_reveal = store_action.get('post_variant_payment_reveal') if isinstance(store_action.get('post_variant_payment_reveal'), dict) else {}
    plan_buy_reveal = flow_state.get('post_buy_payment_reveal') if isinstance(flow_state.get('post_buy_payment_reveal'), dict) else {}
    plan_variant_reveal = flow_state.get('post_variant_payment_reveal') if isinstance(flow_state.get('post_variant_payment_reveal'), dict) else {}
    for value in (
        _page_type_value(capture, default=''),
        _page_type_value(post_variant_reveal, default=''),
        _page_type_value(post_buy_reveal, default=''),
        _page_type_value(plan_variant_reveal, default=''),
        _page_type_value(plan_buy_reveal, default=''),
        _page_type_value(store_action, default=''),
    ):
        page_type = str(value or '').strip()
        if page_type and page_type != 'unknown':
            return page_type
    return QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE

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
    'scroll_store',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'dismiss_popup',
    'logout_account',
    'return_to_shop',
    'retry_server_connect',
}


def _latest_recorded_command(paths: dict[str, Path]) -> dict[str, Any] | None:
    actions = _command_history_actions(paths)
    return actions[-1] if actions else None


def _latest_recorded_agent_decision(paths: dict[str, Path]) -> dict[str, Any]:
    command = _latest_recorded_command(paths)
    if not isinstance(command, dict):
        return {}
    decision = command.get('agent_decision')
    return dict(decision) if isinstance(decision, dict) else {}


def _latest_feedback_mtime(paths: dict[str, Path]) -> float:
    latest = 0.0
    for state_key in ('flow_state', 'page_fact'):
        state_path = paths.get(state_key)
        if isinstance(state_path, Path) and state_path.exists():
            latest = max(latest, state_path.stat().st_mtime)
    _flow_state, metadata = _flow_state_context(paths)
    for value in (
        metadata.get('metadata_path') if isinstance(metadata, dict) else '',
        metadata.get('image_path') if isinstance(metadata, dict) else '',
        metadata.get('screenshot_path') if isinstance(metadata, dict) else '',
    ):
        path = _local_artifact_path(str(value or ''))
        if path and path.exists():
            latest = max(latest, path.stat().st_mtime)
    store_scan_dirs: list[Path] = []
    direct_store_scan_dir = paths.get('store_scans')
    if isinstance(direct_store_scan_dir, Path):
        store_scan_dirs.append(direct_store_scan_dir)
    page_fact_path = paths.get('page_fact')
    if isinstance(page_fact_path, Path):
        store_scan_dirs.append(page_fact_path.parent / 'store_scans')
    for store_scan_dir in store_scan_dirs:
        if not store_scan_dir.exists():
            continue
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
    return _payment_authorization_completed(paths) or _payment_authorization_click_skipped(paths)


def _pending_feedback_action_block(tool: str, paths: dict[str, Path]) -> dict[str, Any] | None:
    # Terminal reporting performs no desktop action and must remain possible
    # even when the last action has no usable post-action frame.
    if tool == 'waiting' or tool in TERMINAL_ACTIONS:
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
        'preferred_tool': 'waiting',
        'reason': f'previous runner action {last_action} is still pending fresh feedback; do not submit another visual/macro action before waiting returns a newer capture',
        'decision_prompt': f'previous runner action {last_action} is still pending fresh feedback; use waiting with current page_type and reason to obtain a newer grid, then continue in this turn',
    }


def _scrolls_since_category_entry(paths: dict[str, Path]) -> int:
    count = 0
    for command in reversed(_command_history_actions(paths)):
        action = str(command.get('action') or '').strip()
        if action == 'scroll_store':
            count += 1
            continue
        if action in {'select_product', 'select_product_variant', 'coordinate_click', 'logout_account'}:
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
    _flow_state, metadata = _flow_state_context(paths)
    if isinstance(metadata, dict) and metadata:
        try:
            runner = _load_store_page_runner()
            observed = worker._observed_shop_category(metadata, runner=runner)
        except Exception:
            observed = ''
        normalized = _normalize_category_key(observed)
        if normalized:
            return normalized
    return ''


def _priority_shop_category(dispatch: dict[str, Any]) -> str:
    return _normalize_category_key(
        dispatch.get('ingame_shop_category_hint')
        or ((dispatch.get('shop_category_candidates') or [None])[0] if isinstance(dispatch.get('shop_category_candidates'), list) else '')
        or dispatch.get('product_category')
        or dispatch.get('category')
    )


def _started_category_visits(state: dict[str, Any], category: str) -> int:
    started = state.get('started_category_visits')
    if isinstance(started, dict):
        try:
            value = int(started.get(category) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    return 0


def _priority_category_scan_gate(dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any] | None:
    priority_category = _priority_shop_category(dispatch)
    current_category = _current_shop_category(paths)
    if not priority_category:
        return None
    state = _load_autonomous_state(paths)
    completed_visits = _completed_category_visits(state, priority_category)
    started_visits = _started_category_visits(state, priority_category)
    return {
        'priority_category': priority_category,
        'priority_category_label': CATEGORY_KEY_TO_LABEL.get(priority_category, priority_category),
        'current_category': current_category,
        'current_category_label': CATEGORY_KEY_TO_LABEL.get(current_category, current_category) if current_category else '未确认',
        'completed_visits': completed_visits,
        'started_visits': started_visits,
        'next_pass_index': completed_visits + 1,
    }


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


def _abort_before_category_scan_complete_blocked(
    command: dict[str, Any],
    dispatch: dict[str, Any],
    paths: dict[str, Path],
) -> dict[str, Any] | None:
    if _is_main_control_flow(dispatch, {}):
        return None
    if str(command.get('action') or '') != 'abort_with_report':
        return None
    gate = _active_category_scan_gate(dispatch, paths)
    if not gate:
        return None
    current_label = str(gate.get('current_category_label') or gate.get('current_category') or '')
    return {
        'status': 'state_transition_blocked',
        'action': 'abort_with_report',
        'preferred_tool': 'scroll_store',
        'reason': f'current category {current_label} is still active on the page and no other category title has been observed yet; do not abort early before finishing this category visit',
        'decision_prompt': f'current category {current_label} is still active on the page and no other category title has been observed yet; do not abort early before finishing this category visit | continue with scroll_store or coordinate_click from the current screenshot',
    }


def _priority_category_scan_incomplete_blocked(
    tool: str,
    command: dict[str, Any],
    dispatch: dict[str, Any],
    paths: dict[str, Path],
) -> dict[str, Any] | None:
    # This gate belongs to the legacy autonomous planner. In model control,
    # category identity is judged from the returned image, not absent OCR state.
    # Generic scrolling/abort must not depend on that planner's visit ledger.
    if _is_main_control_flow(dispatch, {}):
        return None
    decision = command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {}
    requested_page_type = _page_type_value(decision, default='').strip()
    if requested_page_type and requested_page_type != 'shop_page':
        return None
    if not requested_page_type:
        _flow_state, metadata = _flow_state_context(paths)
        if _page_type_value(metadata, default='').strip() != 'shop_page':
            return None
    gate = _priority_category_scan_gate(dispatch, paths)
    if not gate:
        return None
    priority_category = str(gate.get('priority_category') or '')
    current_category = str(gate.get('current_category') or '')
    if not priority_category:
        return None
    if current_category == priority_category:
        return None
    target_type = str(decision.get('target_type') or '').strip().lower()
    if tool == 'coordinate_click' and target_type == 'shop_category':
        return None
    if tool == 'scroll_store':
        return {
            'status': 'state_transition_blocked',
            'action': tool,
            'preferred_tool': 'coordinate_click',
            'reason': (
                f'priority category {gate["priority_category_label"]} has only completed {gate["completed_visits"]}/2 passes. '
                f'The current top category title is {gate["current_category_label"]}; it does not confirm the target category {gate["priority_category_label"]}. '
                f'Click the left {gate["priority_category_label"]} category button, then verify the fresh screenshot top title matches before any product scan or scroll.'
            ),
            'decision_prompt': (
                f'shop category title gate blocked scroll | current top title={gate["current_category_label"]} | '
                f'target category title={gate["priority_category_label"]} | click the matching left-rail category using page_type=shop_page and the same-frame grid_cell, then verify the returned fresh screenshot title before scanning or scrolling'
            ),
        }
    return None


def _state_transition_blocked(tool: str, paths: dict[str, Path]) -> dict[str, Any] | None:
    last_action = _last_recorded_action(paths)
    if tool == 'select_product' and last_action == 'select_product':
        return {
            'status': 'state_transition_blocked',
            'action': tool,
            'preferred_tool': 'advance_runner',
            'reason': 'select_product already executed; advance_runner must return the fresh screenshot before any further product choice',
            'decision_prompt': 'select_product already executed; advance_runner must return the fresh screenshot before any further product choice',
        }
    if tool == 'select_product_variant' and last_action == 'select_product_variant':
        return {
            'status': 'state_transition_blocked',
            'action': tool,
            'preferred_tool': 'advance_runner',
            'reason': 'select_product_variant already executed; advance_runner must return the fresh screenshot before any further variant or payment action',
            'decision_prompt': 'select_product_variant already executed; advance_runner must return the fresh screenshot before any further variant or payment action',
        }
    return None


def _latest_screenshot_path(result: dict[str, Any]) -> str:
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    flow_state = result.get('flow_state') if isinstance(result.get('flow_state'), dict) else {}
    for container in (
        capture,
        store_action,
        store_action.get('post_variant_payment_reveal') if isinstance(store_action.get('post_variant_payment_reveal'), dict) else {},
        store_action.get('post_buy_payment_reveal') if isinstance(store_action.get('post_buy_payment_reveal'), dict) else {},
        flow_state.get('post_variant_payment_reveal') if isinstance(flow_state.get('post_variant_payment_reveal'), dict) else {},
        flow_state.get('post_buy_payment_reveal') if isinstance(flow_state.get('post_buy_payment_reveal'), dict) else {},
    ):
        path = str(container.get('screenshot_path') or container.get('image_path') or '').strip()
        if path:
            return path
    return ''

def _payment_page_next_tools(result: dict[str, Any], paths: dict[str, Path]) -> list[str] | None:
    if _skip_click_logout_pending(paths):
        return ['logout_account']
    if _latest_page_type(result) != 'payment_page':
        return None
    return ['coordinate_click', 'scroll_store', 'logout_account', 'abort_with_report']


def _observed_next_tools(page_type: str, paths: dict[str, Path] | None = None) -> list[str]:
    normalized = str(page_type or 'unknown')
    if paths and _payment_authorization_completed(paths) and not _logout_completed(paths):
        if normalized in POST_AUTHORIZATION_LOGOUT_READY_TYPES:
            return ['logout_account']
        return ['coordinate_click', 'abort_with_report']
    if normalized in {'news_popup', 'task_popup', 'product_popup'}:
        return ['coordinate_click', 'abort_with_report']
    if normalized == 'shop_page':
        return ['select_product']
    if normalized == 'product_detail_page':
        return ['select_product_variant', 'advance_runner']
    return ['advance_runner']


def _auto_popup_safe_action(tool: str, payload: dict[str, Any], decision: dict[str, Any]) -> dict[str, str]:
    page_type = _page_type_value(decision, default=_page_type_value(payload, default='')).strip()
    if tool != 'dismiss_popup' or page_type not in {'news_popup', 'task_popup', 'product_popup'}:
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
    close_point = _center_green_confirm_popup_point(screenshot_path) if page_type == 'task_popup' else None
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


def _flow_state_context(paths: dict[str, Path]) -> tuple[dict[str, Any], dict[str, Any]]:
    state = _load_flow_state(paths)
    metadata = _load_page_fact(paths)
    if not isinstance(metadata, dict) or not metadata:
        metadata_path = _local_artifact_path(str((state if isinstance(state, dict) else {}).get('metadata_path') or ''))
        if metadata_path and metadata_path.exists():
            try:
                payload = json.loads(metadata_path.read_text(encoding='utf-8'))
            except Exception:
                payload = {}
            if isinstance(payload, dict):
                metadata = payload
    return state if isinstance(state, dict) else {}, metadata if isinstance(metadata, dict) else {}


def _current_category_label(dispatch: dict[str, Any], metadata: dict[str, Any]) -> str:
    current = ''
    if isinstance(metadata, dict) and metadata:
        try:
            runner = _load_store_page_runner()
            current = str(worker._observed_shop_category(metadata, runner=runner) or '').strip()
        except Exception:
            current = ''
    page_type = _page_type_value(metadata, default='').strip()
    if current and page_type == 'shop_page':
        return current
    return ''


def _main_control_capture_enrich_with_ocr(paths: dict[str, Path]) -> bool:
    logout_marker_path = paths.get('logout_marker')
    return bool(isinstance(logout_marker_path, Path) and logout_marker_path.exists())


def _main_control_detail_buy_click(decision: dict[str, Any]) -> bool:
    return (
        str(decision.get('page_type') or '').strip() == 'product_detail_page'
        and str(decision.get('target_type') or '').strip().lower() == 'buy_button'
    )


def _mark_main_control_payment_boundary_started(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    relative_point: list[int] | None,
    result: dict[str, Any] | None = None,
) -> None:
    if not isinstance(relative_point, list) or len(relative_point) != 2:
        return
    state = _load_autonomous_state(paths)
    state['main_control_steam_authorization_in_flight'] = {
        'started_at': datetime.now(timezone.utc).isoformat(),
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'entry_point': [int(relative_point[0]), int(relative_point[1])],
    }
    store_action = result.get('store_action') if isinstance(result, dict) and isinstance(result.get('store_action'), dict) else {}
    for key in ('post_variant_payment_reveal', 'post_buy_payment_reveal', 'post_switch_payment_reveal'):
        reveal = store_action.get(key) if isinstance(store_action.get(key), dict) else {}
        if reveal.get('executed') is True:
            state['main_control_post_checkout_reveal'] = {
                'source': key,
                'page_type': _page_type_value(reveal, default=''),
                'screenshot_path': str(reveal.get('screenshot_path') or ''),
                'movement_verified': reveal.get('movement_verified') is True,
                'attempt_count': int(reveal.get('attempt_index') or 0) + 1,
                'movement_signal': str(reveal.get('movement_signal') or ''),
            }
            break
    _save_autonomous_state(paths, state)


def _main_control_page_analysis(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    plan: dict[str, Any],
    paths: dict[str, Path] | None = None,
    *,
    runner_owned_points: list[dict[str, Any]] | None = None,
    visual_grid: dict[str, Any] | None = None,
) -> dict[str, Any]:
    analysis = {
        'page_type': _qqma_visible_page_type(_page_type_value(metadata, default=_page_type_value(plan, default='unknown'))),
        'current_screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
    }
    if isinstance(visual_grid, dict) and visual_grid:
        analysis['visual_grid'] = {
            key: visual_grid.get(key)
            for key in ('ok', 'grid_json', 'overlay_image', 'rows', 'cols', 'blockers')
            if key in visual_grid and visual_grid.get(key) not in ('', None, [])
        }
    return {
        key: value for key, value in analysis.items()
        if value not in ('', None, [], {})
    }


def _strip_main_control_planner_guidance(metadata: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    page_type = _page_type_value(metadata, default=_page_type_value(plan, default='')).strip()
    if page_type not in {'shop_page', 'push_product_page', 'product_detail_page'}:
        return plan
    if not isinstance(plan, dict):
        return {}
    updated = dict(plan)
    updated.pop('next_command', None)
    updated.pop('reason', None)
    if page_type == 'shop_page':
        updated.pop('candidates', None)
        updated.pop('matched_candidate', None)
        updated.pop('matched_target', None)
    return updated


def _main_control_payment_plan(metadata: dict[str, Any], flow_state: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    raw_page_type = _page_type_value(metadata, default=_page_type_value(flow_state, default=''))
    if raw_page_type != 'payment_page' and not _skip_click_logout_pending(paths):
        return flow_state
    matched = flow_state.get('matched_target') if isinstance(flow_state.get('matched_target'), dict) else {}
    if not matched:
        return flow_state
    updated = dict(flow_state)
    updated['page_type'] = 'payment_page'
    if _skip_click_logout_pending(paths):
        updated['authorization_boundary_recorded'] = True
    return updated


def _skip_click_logout_pending(paths: dict[str, Path]) -> bool:
    return _payment_authorization_click_skipped(paths) and not _logout_completed(paths)


def _skip_click_logout_required_result(tool: str) -> dict[str, Any]:
    return {
        'status': 'skip_click_logout_required',
        'action': tool,
        'preferred_tool': 'logout_account',
        'reason': 'skip-click authorization boundary is already recorded; dispatch logout_account now so runner can finish verified logout',
        'decision_prompt': 'skip-click authorization boundary is already recorded; dispatch logout_account now so runner can finish verified logout',
    }


POST_AUTHORIZATION_PAGE_EXIT_TYPES = {
    'product_detail_page',
    'shop_page',
    'news_popup',
    'task_popup',
    'product_popup',
    'unknown',
}
POST_AUTHORIZATION_LOGOUT_READY_TYPES = {
    'lobby_page',
    'login_page',
}


def _post_authorization_page_type(metadata: dict[str, Any], flow_state: dict[str, Any]) -> str:
    return str(
        metadata.get('page_type')
        or flow_state.get('page_type')
        or 'unknown'
    ).strip() or 'unknown'


def _post_authorization_requires_page_exit(page_type: str) -> bool:
    return page_type in POST_AUTHORIZATION_PAGE_EXIT_TYPES


def _steam_authorization_chain_result(
    *,
    status: str,
    reason: str,
    signal: str,
    preferred_tool: str | None = None,
    authorization_result: str = '',
    runner_actions: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
    flow_state: dict[str, Any] | None = None,
    page_analysis: dict[str, Any] | None = None,
    decision_prompt: str = '',
) -> dict[str, Any]:
    flow_state_for_model = dict(flow_state) if isinstance(flow_state, dict) else {}
    result: dict[str, Any] = {
        'status': status,
        'action': 'advance_runner',
        'reason': reason,
        'page_observation': {
            'runner_signal': signal,
            'page_type': _page_type_value(metadata or {}, default=''),
            'current_screenshot_path': str((metadata or {}).get('image_path') or (metadata or {}).get('screenshot_path') or ''),
        },
        'flow_state': flow_state_for_model,
        'observed_metadata': metadata if isinstance(metadata, dict) else {},
    }
    if isinstance(page_analysis, dict) and page_analysis:
        result['page_analysis'] = page_analysis
    if decision_prompt:
        result['decision_prompt'] = decision_prompt
    if preferred_tool:
        result['preferred_tool'] = preferred_tool
        if decision_prompt:
            result['decision_prompt'] = decision_prompt
        elif preferred_tool == 'coordinate_click':
            result['decision_prompt'] = 'steam_authorization_chain=qqma_visual_authorization_boundary | read the current Steam screenshot directly | verify target product name, expected USD price, and final green authorize button from the current screenshot before acting | if all three match, issue coordinate_click with page_type=payment_page, the same-frame grid_cell and reason describing the verified authorization on the authorize button | if target product and expected USD price match but the authorize button is still not visible after the runner-owned first reveal, QQMA may issue one bounded scroll_store follow-up from the current payment page before observing again | scroll_store public contract on payment_page: include page_type=payment_page and wheel_delta=-480; use only bounded payment-page scroll distances with abs(wheel_delta)<=480, default -480, and add precise_scroll=true only when a short bounded reveal scroll is intended'
        elif preferred_tool == 'scroll_store':
            result['decision_prompt'] = 'steam_authorization_chain=qqma_visual_authorization_boundary_followup_scroll | runner-owned first reveal is already complete | read the current Steam screenshot directly | only if target product name and expected USD price already match but the final authorize button is still not visible, issue one bounded scroll_store on payment_page and then re-observe the returned fresh screenshot before any click | scroll_store public contract on payment_page: include page_type=payment_page and wheel_delta=-480; use only bounded payment-page scroll distances with abs(wheel_delta)<=480, default -480, and add precise_scroll=true only when a short bounded reveal scroll is intended'
        elif preferred_tool == 'logout_account':
            result['decision_prompt'] = 'steam_authorization_chain=authorization_boundary_complete | the Steam authorization boundary is already recorded | lobby/login is visible, so QQMA must dispatch logout_account next'
        elif preferred_tool == 'abort_with_report':
            result['decision_prompt'] = 'steam_authorization_chain=visual_authorization_failed | the current Steam authorization screenshot cannot be safely closed into a verified authorize-button click | abort_with_report now for manual handoff; do not logout and do not invent another reveal step'
    if authorization_result:
        result['authorization_result'] = authorization_result
        result['page_observation']['authorization_result'] = authorization_result
    if isinstance(runner_actions, list) and runner_actions:
        result['runner_actions'] = runner_actions
    return result


def _write_skip_click_authorization_boundary_marker(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    metadata: dict[str, Any],
    flow_state: dict[str, Any],
) -> None:
    marker_path = _payment_authorization_marker_path(paths)
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    marker_path.write_text(
        json.dumps(
            {
                'status': 'store_page_action_executed',
                'action': 'coordinate_click',
                'executed': False,
                'authorization_channel': 'qqma_visual_authorization_click',
                'authorization_result': 'skip_click_completed',
                'skip_click_execution': True,
                'authorization_button_visible': True,
                'source_order_id': dispatch.get('source_order_id'),
                'target_product_name': dispatch.get('target_product_name'),
                'expected_usd_price': dispatch.get('expected_usd_price') or dispatch.get('max_usd_price'),
                'screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
                'metadata_path': str(metadata.get('metadata_path') or ''),
                'flow_state': {
                    **flow_state,
                    'authorization_button_visible': True,
                    'authorization_result': 'skip_click_completed',
                    'skip_click_execution': True,
                },
                'recorded_at': datetime.now(timezone.utc).isoformat(),
                'reason': 'skip-click validation reached the Steam authorization boundary with the final authorize button visible; the final click was intentionally skipped',
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + '\n',
        encoding='utf-8',
    )


def _advance_runner_for_main_control_steam_authorization(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    metadata: dict[str, Any],
    flow_state: dict[str, Any],
) -> dict[str, Any] | None:
    state = _load_autonomous_state(paths)
    in_flight = isinstance(state.get('main_control_steam_authorization_in_flight'), dict)
    flow_state = _main_control_payment_plan(metadata, flow_state, paths)
    logout_pending = _payment_authorization_click_skipped(paths) and not _logout_completed(paths)
    observed_page_type = str(
        metadata.get('page_type')
        or flow_state.get('page_type')
        or ''
    ).strip()
    payment_page_observed = observed_page_type == 'payment_page'
    authorization_completed = _payment_authorization_completed(paths)
    if not in_flight and not logout_pending and not payment_page_observed and not authorization_completed:
        return None
    last_reveal = state.get('main_control_post_checkout_reveal') if isinstance(state.get('main_control_post_checkout_reveal'), dict) else {}
    authorize_visible = bool(flow_state.get('authorization_button_visible')) if payment_page_observed else False
    if _payment_authorization_click_skipped(paths) and authorize_visible:
        return _steam_authorization_chain_result(status='qqma_main_control_observed', reason='Steam authorization boundary is already recorded under skip-click policy and the authorize button is visible on the current screenshot; QQMA must dispatch logout_account next', signal='steam_authorization_chain_complete', preferred_tool='logout_account', authorization_result='skip_click_completed', metadata=metadata, flow_state=flow_state, page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths))
    if authorization_completed:
        post_auth_page_type = _post_authorization_page_type(metadata, flow_state)
        if _post_authorization_requires_page_exit(post_auth_page_type):
            return _steam_authorization_chain_result(
                status='qqma_main_control_observed',
                reason='Steam authorization click is already recorded; QQMA must close/return the current in-game post-purchase page until lobby is visible before logout_account',
                signal='steam_authorization_chain_return_to_lobby_required',
                preferred_tool='coordinate_click',
                authorization_result='confirm_payment_executed',
                metadata=metadata,
                flow_state=flow_state,
                page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths),
                decision_prompt='steam_authorization_chain=return_to_lobby_required | authorization click is recorded | inspect only current_grid_source | use coordinate_click with page_type, grid_cell and reason on the visible upper-left X or back arrow style dynamic exit control to close product detail, shop page, reward popup, or purchase popup | repeat ordinary coordinate_click from each returned fresh screenshot until lobby/login is visible | do not call logout_account before lobby/login and never call finalize_purchase_success',
            )
        if post_auth_page_type in POST_AUTHORIZATION_LOGOUT_READY_TYPES:
            return _steam_authorization_chain_result(status='qqma_main_control_observed', reason='Steam authorization click is already recorded and lobby/login is visible; QQMA must dispatch logout_account next', signal='steam_authorization_chain_complete', preferred_tool='logout_account', authorization_result='confirm_payment_executed', metadata=metadata, flow_state=flow_state, page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths))
        return _steam_authorization_chain_result(
            status='qqma_main_control_observed',
            reason=f'Steam authorization click is recorded but current page_type={post_auth_page_type} is not a logout-ready lobby/login page; inspect current screenshot and use page_exit if an in-game page or popup must be closed',
            signal='steam_authorization_chain_return_to_lobby_required',
            preferred_tool='coordinate_click',
            authorization_result='confirm_payment_executed',
            metadata=metadata,
            flow_state=flow_state,
            page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths),
            decision_prompt='steam_authorization_chain=return_to_lobby_required | authorization click is recorded | inspect only current_grid_source | close/return visible in-game pages with coordinate_click with page_type, grid_cell and reason until lobby/login is visible | do not call logout_account early and never call finalize_purchase_success',
        )
    if in_flight and not last_reveal:
        return _steam_authorization_chain_result(status='qqma_main_control_observed', reason='runner is still waiting for the Steam authorization page to stabilize after the buy click; main-control runtime must keep the wait internal until the payment screenshot is ready', signal='steam_authorization_chain_running', metadata=metadata, flow_state=flow_state, page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths), decision_prompt='steam_authorization_chain=runner_internal_wait | runner is still stabilizing the Steam authorization page after the buy click | do not issue another tool yet; wait for the returned fresh screenshot that exits the internal authorization wait')
    if payment_page_observed:
        skip_click_execution = _dispatch_skip_final_authorization_click(dispatch)
        if authorize_visible and skip_click_execution:
            _write_skip_click_authorization_boundary_marker(dispatch, paths, metadata, flow_state)
        preferred_tool = (
            'logout_account'
            if authorize_visible and skip_click_execution
            else 'coordinate_click' if authorize_visible else 'scroll_store'
        )
        reason = (
            'runner has already completed the 3s plus downward reveal; this is a verification/skip-click order, so after QQMA verifies target product, USD price, and the final authorize button from the current Steam screenshot, it must skip the authorization click and dispatch logout_account immediately'
            if authorize_visible and skip_click_execution
            else
            'runner has already completed the 3s plus downward reveal; QQMA must now use the current Steam screenshot as primary evidence, verify product name, USD price, and authorize button, then issue coordinate_click on the authorize button'
            if authorize_visible
            else 'the current Steam screenshot still does not show the final authorize button; the authorize button is still not visible, so QQMA must read the current Steam screenshot directly and issue one bounded payment-page scroll_store follow-up before observing again. If the runner-owned first reveal failed to prove movement, treat this as a handoff to QQMA bounded scroll rather than a reason to logout. Output the canonical payment_page scroll agent_decision with page_type=payment_page and wheel_delta=-480; use only bounded payment-page scroll distances with abs(wheel_delta)<=480, default -480, and precise_scroll=true only when a short bounded reveal scroll is intended'
        )
        authorization_result = 'skip_click_completed' if authorize_visible and skip_click_execution else ''
        return _steam_authorization_chain_result(status='qqma_main_control_observed', reason=reason, signal='steam_authorization_visual_handoff_ready', preferred_tool=preferred_tool, authorization_result=authorization_result, metadata=metadata, flow_state=flow_state, page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths))
    movement_verified = last_reveal.get('movement_verified') if isinstance(last_reveal, dict) else None
    if movement_verified is False:
        reason = 'runner-owned post-buy Steam checkout reveal failed to prove viewport movement; require QQMA intervention immediately and do not continue logout'
    elif isinstance(last_reveal, dict) and last_reveal:
        reason = 'runner recorded a post-buy Steam checkout reveal but did not hand back a usable payment_page screenshot; require QQMA intervention instead of adding another standalone scroll or logging out'
    else:
        reason = 'payment_page was reached without a recorded post-buy Steam checkout reveal result; require QQMA intervention instead of inventing logout or blind scrolls'
    return _steam_authorization_chain_result(status='qqma_main_control_observed', reason=reason, signal='steam_authorization_chain_failed', preferred_tool='abort_with_report', authorization_result='authorization_button_not_revealed', metadata=metadata, flow_state=flow_state, page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths))


def _main_control_decision_prompt(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    plan: dict[str, Any],
    paths: dict[str, Path],
    *,
    decision_context: dict[str, Any] | None = None,
) -> str:
    current_category = _current_category_label(dispatch, metadata)
    blockers = plan.get('blockers') if isinstance(plan.get('blockers'), list) else []
    decision_context = decision_context if isinstance(decision_context, dict) else {}
    qqma_page_type = _normalize_qqma_writable_page_type(decision_context.get('page_type'))
    decision_target_type = str(decision_context.get('target_type') or '').strip().lower()
    observed_page_type = _qqma_visible_page_type(_page_type_value(metadata, default=str(plan.get('page_type') or ''))).strip()
    shop_contract_enabled = (
        qqma_page_type == 'shop_page'
        and decision_target_type not in {'target_product', 'buy_button'}
    ) or decision_target_type in {'shop_entry', 'shop_category'}
    parts = [
        f'target={str(dispatch.get("target_product_name") or "")}',
        f'expected_usd={str(dispatch.get("expected_usd_price") or dispatch.get("max_usd_price") or "")}',
        QQMA_MAIN_CONTROL_TARGET_TYPE_ENUM_LINE,
        'grid_cell_quadrants=Use RxxCyy for the full cell center, or RxxCyy:1..4 for a quarter-cell center: 1=top-left, 2=top-right, 3=bottom-left, 4=bottom-right.',
        qqma_main_control_store_entry_line(dispatch),
    ]
    # Previous page/category metadata is backend state, not evidence for the
    # returned image. Use the same image-only page contract as Arsenal.
    if blockers:
        parts.append('blockers=' + '; '.join(str(item)[:120] for item in blockers[:3]))
    if shop_contract_enabled:
        categories = _dispatch_category_candidates(dispatch)
        category_labels = [
            CATEGORY_KEY_TO_LABEL.get(_normalize_category_key(category), str(category))
            for category in categories
            if str(category or '').strip()
        ]
        if category_labels:
            parts.append('shop_search_categories=' + ', '.join(category_labels))
        family = dispatch.get('product_family') if isinstance(dispatch.get('product_family'), dict) else {}
        family_members = [
            str(item or '').strip()
            for item in (family.get('members') if isinstance(family.get('members'), list) else [])
            if str(item or '').strip()
        ]
        family_line = ''
        if len(family_members) >= 2:
            family_label = str(family.get('label') or family.get('key') or '').strip() or 'product_family'
            family_line = (
                f'target product belongs to family {family_label}; members: {", ".join(family_members)}; '
                'if a visible shop card is any same-family member, click the card body to inspect details, then verify the exact target variant and expected USD before buy_button; '
            )
        parts.append(
            'shop_search_contract=on shop_page use only coordinate_click and scroll_store for category/product search; if a promo/activity overlay appears, close it with coordinate_click with page_type, grid_cell and reason using the same-frame visible upper-left X/back-arrow style exit control; if “拒绝本次邀请” appears, click “确认” with coordinate_click: '
            'read the current grid image and order search categories; '
            'before scrolling or clicking products, identify the orange-highlighted current category on the left rail; '
            f'{SHOP_CATEGORY_RAIL_GUIDE}; '
            'click a visible left-rail category with coordinate_click using the grid overlay same-frame grid_cell; '
            f'{family_line}'
            f'scan visible cards for exact product name, same-family member when product_family is present, quantity/variant, and expected USD; if not visible, use scroll_store with wheel_delta={QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA} and inspect the returned fresh screenshot; '
            'when the exact product/card or allowed same-family card is visible, click it with coordinate_click; product-card clicks must choose a grid_cell inside the card body, not on the price text'
        )
        parts.append(QQMA_MAIN_CONTROL_SHOP_CATEGORY_TITLE_GATE_LINE)
        parts.append(QQMA_MAIN_CONTROL_SHOP_SCROLL_CONTRACT_LINE)
    if _payment_authorization_click_skipped(paths) and not _logout_completed(paths):
        parts.append('logout_rule=skip-click authorization boundary is already recorded; issue logout_account now')
    elif _payment_authorization_completed(paths) and not _logout_completed(paths):
        parts.append('post_authorization_return_rule=authorization click recorded; keep using coordinate_click with page_type, grid_cell and reason to close/return any product detail, shop page, reward popup, or purchase popup until lobby/login is visible; choose the visible upper-left X or back arrow freely from the current screenshot; only then issue logout_account; never call finalize_purchase_success')
    return ' | '.join(parts)


def _advance_runner_for_main_control(dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    bootstrap_wait = _runner_bootstrap_in_progress(paths)
    if bootstrap_wait:
        return bootstrap_wait
    capture = _capture_result(paths)
    return _resolve_main_control_internal_waits(
        dispatch,
        paths,
        _main_control_followup_from_capture(
            dispatch,
            paths,
            capture,
            action='advance_runner',
        ),
    )


def _resolve_main_control_internal_waits(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    result: dict[str, Any],
    *,
    max_wait_turns: int = 6,
) -> dict[str, Any]:
    current = dict(result)
    for _ in range(max_wait_turns):
        if str(current.get('status') or '') != 'qqma_main_control_observed':
            return current
        if str(current.get('preferred_tool') or '').strip() != 'advance_runner':
            return current
        time.sleep(1.0)
        capture = _capture_result(paths)
        current = _main_control_followup_from_capture(
            dispatch,
            paths,
            capture,
            action='advance_runner',
        )
    current = dict(current)
    current['preferred_tool'] = 'abort_with_report'
    current['reason'] = 'runner-owned payment-boundary wait did not yield a usable screenshot within the internal wait budget; abort for manual handoff instead of exposing a standalone observe tool'
    current['decision_prompt'] = 'steam_authorization_chain=runner_wait_timeout | internal wait budget exhausted; decide the next action from the latest returned screenshot and stage goal'
    return current


def _main_control_followup_from_capture(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    capture: dict[str, Any],
    *,
    action: str,
) -> dict[str, Any]:
    capture = _capture_with_visual_grid(capture)
    capture = dict(capture)
    capture['page_type'] = _qqma_visible_page_type(capture.get('page_type'))
    observation = _latest_observation(capture)
    metadata = worker._load_observation_metadata_raw(observation)
    if not metadata:
        return {
            **capture,
            'status': 'qqma_main_control_observed',
            'action': action,
            'flow_state': {},
            'observed_metadata': {},
            'decision_prompt': 'runner capture exists but metadata is unavailable; decide directly from the attached screenshot instead of relying on metadata.',
            'visual_grid': {},
        }
    flow_state, _ = _flow_state_context(paths)
    flow_state = _main_control_payment_plan(metadata, flow_state, paths)
    payment_boundary_result = _advance_runner_for_main_control_steam_authorization(dispatch, paths, metadata, flow_state)
    if payment_boundary_result:
        payment_boundary_result = dict(payment_boundary_result)
        payment_boundary_result['post_action_capture'] = capture.get('post_action_capture') if isinstance(capture.get('post_action_capture'), dict) else capture
        return payment_boundary_result
    flow_state = _strip_main_control_planner_guidance(metadata, flow_state)
    decision_context = _latest_recorded_agent_decision(paths)
    result = dict(capture)
    result.update({
        'status': 'qqma_main_control_observed',
        'action': action,
        'flow_state': flow_state,
        'observed_metadata': metadata,
        'decision_prompt': _main_control_decision_prompt(dispatch, metadata, flow_state, paths, decision_context=decision_context),
    })
    if _payment_authorization_click_skipped(paths) and not _logout_completed(paths):
        result['preferred_tool'] = 'logout_account'
    return result


def _requested_waiting_page_type(payload: dict[str, Any] | None) -> str:
    if not isinstance(payload, dict):
        return ''
    decision_source = payload.get('agent_decision') if isinstance(payload.get('agent_decision'), dict) else payload
    decision = recharge_action_decision_from_payload(decision_source)
    return _page_type_value({
        'page_type': decision.get('page_type') or payload.get('page_type'),
    }, default='')


def _waiting_for_main_control_loading_page(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    bootstrap_wait = _runner_bootstrap_in_progress(paths)
    # Arsenal waiting is a fresh observation. The shared capture owner already
    # waits for stabilization; do not add recharge's separate five-second delay.
    result = {
        'status': str(bootstrap_wait.get('status') or 'observation_requested') if bootstrap_wait else 'observation_requested',
        'action': 'waiting',
        'reason': str(bootstrap_wait.get('reason') or 'waiting completed; return one fresh screenshot for the next same-session visual decision') if bootstrap_wait else 'waiting completed; return one fresh screenshot for the next same-session visual decision',
    }
    if bootstrap_wait:
        for key in ('runner_status', 'manual_handoff_required'):
            if bootstrap_wait.get(key) not in ('', None, [], {}):
                result[key] = bootstrap_wait.get(key)
    return result


def _autofill_main_control_decision(
    tool: str,
    payload: dict[str, Any],
    dispatch: dict[str, Any],
    paths: dict[str, Path],
) -> dict[str, Any]:
    if isinstance(payload.get('agent_decision'), dict) and payload.get('agent_decision'):
        return dict(payload.get('agent_decision') or {})
    _flow_state, metadata = _flow_state_context(paths)
    if not metadata:
        return {}
    if tool == 'scroll_store':
        runner = _load_store_page_runner()
        if _page_type_value(metadata, default='').strip() == 'payment_page':
            decision = runner.default_payment_page_scroll_decision(metadata, wheel_delta=-480, precise_scroll=True, reason=(
                'runner-owned first Steam reveal has completed; QQMA may use one bounded payment-page follow-up scroll '
                'only when target product/price are verified but the authorize button is still not in view'
            ))
            return decision
        decision = runner.default_store_scroll_decision(metadata, wheel_delta=QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA)
        return decision
    if tool == 'logout_account':
        command = _autonomous_logout_command(dispatch, metadata, 'QQMA main-control requested verified logout')
        return dict(command.get('agent_decision') or {}) if isinstance(command.get('agent_decision'), dict) else {}
    if tool == 'coordinate_click':
        decision = {
            'reason': 'QQMA native-visual coordinate click on the current screenshot target; runner only executes the supplied point on the current page',
        }
        if isinstance(payload.get('relative_point'), list):
            decision['relative_point'] = payload.get('relative_point')
        return decision
    return {}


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


def _fresh_capture_from_result(result: dict[str, Any]) -> dict[str, Any]:
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    return dict(capture or {})


def _capture_has_feedback(capture: dict[str, Any]) -> bool:
    if not isinstance(capture, dict) or not capture:
        return False
    return any(
        capture.get(key) not in ('', None)
        for key in ('metadata_path', 'screenshot_path', 'page_type', 'ok')
    )


def _capture_result_from_feedback(capture: dict[str, Any]) -> dict[str, Any]:
    capture = _capture_with_visual_grid(capture)
    return {
        'status': 'observed' if bool(capture.get('ok', True)) else 'observe_failed',
        'action': 'observe_page',
        'returncode': int(capture.get('returncode') or 0),
        'post_action_capture': dict(capture),
    }


def _compact_capture(capture: dict[str, Any]) -> dict[str, Any]:
    capture = _capture_with_visual_grid(capture)
    compact = {
        key: capture.get(key)
        for key in (
            'ok',
            'returncode',
            'page_type',
            'qqma_visual_page_type',
            'last_page_type',
            'screen_class',
            'screen_type',
            'page_type_source',
            'screenshot_path',
            'metadata_path',
        )
        if key in capture and capture.get(key) not in ('', None)
    }
    visual_grid = capture.get('visual_grid') if isinstance(capture.get('visual_grid'), dict) else {}
    if not visual_grid:
        screenshot_path = str(capture.get('screenshot_path') or '').strip()
        if screenshot_path:
            generated = _visual_grid_for_screenshot(screenshot_path)
            if isinstance(generated, dict) and generated.get('ok'):
                visual_grid = generated
    if visual_grid:
        compact['visual_grid'] = {
            key: visual_grid.get(key)
            for key in ('ok', 'grid_json', 'overlay_image', 'rows', 'cols', 'blockers')
            if key in visual_grid and visual_grid.get(key) not in ('', None, [], {})
        }
    return compact


def _image_source_for_path(path: Path, *, source: str, role: str) -> dict[str, Any]:
    mime_type = 'image/png' if path.suffix.lower() == '.png' else 'image/jpeg'
    return {
        'type': 'qq_chat_image_path',
        'path': openclaw_readable_path(path),
        'name': path.name,
        'mimeType': mime_type,
        'mime_type': mime_type,
        'source': source,
        'image_context': 'current_user_message',
        'role': role,
    }


def _inline_grid_image_path(path: Path) -> Path:
    try:
        if path.stat().st_size <= OPENCLAW_INLINE_IMAGE_MAX_BYTES:
            return path
    except OSError:
        return path
    inline_path = path.with_name(f'{path.stem}.inline.jpg')
    try:
        if inline_path.exists() and inline_path.stat().st_size <= OPENCLAW_INLINE_IMAGE_MAX_BYTES:
            return inline_path
    except OSError:
        pass
    try:
        from PIL import Image
        with Image.open(path) as image:
            rgb = image.convert('RGB')
            best: bytes | None = None
            for quality in (85, 80, 75, 70):
                buffer = io.BytesIO()
                rgb.save(buffer, format='JPEG', quality=quality, optimize=True)
                candidate = buffer.getvalue()
                if best is None or len(candidate) < len(best):
                    best = candidate
                if len(candidate) <= OPENCLAW_INLINE_IMAGE_MAX_BYTES:
                    inline_path.write_bytes(candidate)
                    return inline_path
            if best:
                inline_path.write_bytes(best)
                return inline_path
    except Exception:
        return path
    return path


def _overlay_screenshot_source_from_capture(capture: dict[str, Any]) -> dict[str, Any]:
    visual_grid = capture.get('visual_grid') if isinstance(capture.get('visual_grid'), dict) else {}
    if not visual_grid:
        screenshot_path = str(capture.get('screenshot_path') or '').strip()
        if screenshot_path:
            generated = _visual_grid_for_screenshot(screenshot_path)
            if isinstance(generated, dict) and generated.get('ok'):
                visual_grid = generated
    overlay_path = _local_artifact_path(str(visual_grid.get('overlay_image') or ''))
    if not overlay_path or not overlay_path.exists() or not overlay_path.is_file():
        return {}
    return _image_source_for_path(overlay_path, source='qqma_recharge_tool_current_screenshot_grid', role='grid_cell_selection')


def _bridge_overlay_screenshot_source(page: dict[str, Any]) -> dict[str, Any]:
    grid_source = page.get('current_grid_source') if isinstance(page, dict) else {}
    grid_path = _local_artifact_path(str(grid_source.get('path') or '')) if isinstance(grid_source, dict) else None
    if not grid_path or not grid_path.exists() or not grid_path.is_file():
        return {}
    inline_path = _inline_grid_image_path(grid_path)
    return _image_source_for_path(
        inline_path,
        source='qqma_recharge_tool_current_screenshot_grid',
        role='visual_judgment_and_grid_cell_selection',
    )


def _compact_flow_state(flow_state: dict[str, Any]) -> dict[str, Any]:
    compact = {
        key: value
        for key, value in {
            'ok': flow_state.get('ok'),
            'page_type': flow_state.get('page_type'),
            'qqma_visual_page_type': flow_state.get('qqma_visual_page_type'),
            'last_page_type': flow_state.get('last_page_type'),
            'screen_class': flow_state.get('screen_class'),
            'screen_type': flow_state.get('screen_type'),
            'page_type_source': flow_state.get('page_type_source'),
            'blockers': flow_state.get('blockers'),
            'payment_gate_policy': flow_state.get('payment_gate_policy'),
            'skip_click_execution': flow_state.get('skip_click_execution'),
        }.items()
        if value not in ('', None, [])
    }
    for key in ('post_variant_payment_reveal', 'post_buy_payment_reveal', 'post_switch_payment_reveal'):
        reveal = flow_state.get(key) if isinstance(flow_state.get(key), dict) else {}
        if reveal:
            compact[key] = {
                item_key: reveal.get(item_key)
                for item_key in ('screenshot_path', 'wheel_delta', 'executed', 'reason')
                if item_key in reveal and reveal.get(item_key) not in ('', None)
            }
    return compact


def _strip_legacy_screen_id_fields(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_legacy_screen_id_fields(item)
            for key, item in value.items()
            if key != 'screen_id'
        }
    if isinstance(value, list):
        return [_strip_legacy_screen_id_fields(item) for item in value]
    return value


def _strip_qqma_visible_page_fields(value: Any) -> Any:
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if key in {'screen_id', 'raw_page_type', 'raw_screen_type', 'raw_screen_class'}:
                continue
            normalized[key] = _strip_qqma_visible_page_fields(item)
        page_type = _page_type_value(normalized, default='').strip()
        if page_type:
            page_type = _qqma_visible_page_type(page_type)
            normalized['page_type'] = page_type
            for alias in ('last_page_type', 'qqma_visual_page_type', 'screen_class', 'screen_type'):
                if alias in normalized:
                    normalized[alias] = page_type
            if 'page_type_source' in normalized:
                normalized['page_type_source'] = 'qqma_canonical_page_type'
        return normalized
    if isinstance(value, list):
        return [_strip_qqma_visible_page_fields(item) for item in value]
    return value


def _visual_handoff_command_for_model(command: dict[str, Any], dispatch: dict[str, Any]) -> dict[str, Any]:
    action = str(command.get('action') or '')
    handoff = {
        'action': action,
        'target_product_name': str(command.get('target_product_name') or dispatch.get('target_product_name') or ''),
    }
    if action == 'select_product':
        handoff['reason'] = 'Select only an exact visible target product card; if the target is not exact/currently visible, do not guess another tool'
    elif action == 'select_product_variant':
        handoff['reason'] = 'Select only the exact visible xN + USD variant button; if the target is not exact/currently visible, do not guess another tool'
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
            'preferred_tool',
            'manual_handoff_required',
            'order_status',
            'verified_logout',
            'authorization_channel',
            'skip_click_execution',
            'visual_handoff_command',
            'tool_guidance',
        )
        if key in result and result.get(key) not in ('', None, [], {})
    }
    if compact.get('tool_guidance') in ('', None, [], {}):
        decision_prompt = str(result.get('decision_prompt') or '').strip()
        if decision_prompt:
            compact['tool_guidance'] = decision_prompt
    blockers = result.get('blockers') if isinstance(result.get('blockers'), list) else []
    if blockers:
        compact['blockers'] = blockers
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    if store_action:
        compact['store_action'] = {
            key: store_action.get(key)
            for key in ('page_type', 'screenshot_path', 'scroll_method', 'executed', 'requires_post_action_screenshot')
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
    flow_state = result.get('flow_state') if isinstance(result.get('flow_state'), dict) else {}
    if flow_state:
        compact['flow_state'] = _compact_flow_state(flow_state)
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
        'recharge_flow_mode': str(dispatch.get('recharge_flow_mode') or ''),
    }


def _current_grid_source(result: dict[str, Any]) -> dict[str, Any]:
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    capture = _capture_with_visual_grid(capture)
    overlay_source = _overlay_screenshot_source_from_capture(capture)
    return {
        key: value for key, value in {
            'current_grid_source': overlay_source,
        }.items() if value not in ('', None, [], {})
    }


def _direct_logout_handoff(result: dict[str, Any], *, terminal: bool) -> bool:
    compact = _compact_result_for_model(result)
    return not terminal and str(compact.get('preferred_tool') or '') == 'logout_account'


def _response_page(result: dict[str, Any]) -> dict[str, Any]:
    screenshot_sources: dict[str, Any] = {}
    if not _direct_logout_handoff(result, terminal=False):
        screenshot_sources = _current_grid_source(result)
    raw_capture = _capture_with_visual_grid(result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {})
    grid = raw_capture.get('visual_grid') if isinstance(raw_capture.get('visual_grid'), dict) else {}
    return {**desktop_page_for_model(grid), **screenshot_sources}


def _response_decision(result: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path], terminal: bool) -> dict[str, Any]:
    compact = _compact_result_for_model(result)
    return {
        key: value for key, value in {
            'tool_guidance': compact.get('tool_guidance'),
            'required_field': compact.get('required_field'),
            'required_value': compact.get('required_value'),
            'suggested_payload_patch': compact.get('suggested_payload_patch'),
            'visual_handoff': compact.get('visual_handoff_command') or {},
            'blockers': compact.get('blockers') or [],
        }.items() if value not in ('', None, [], {})
    }


def _response_execution(result: dict[str, Any], terminal: bool) -> dict[str, Any]:
    compact = _compact_result_for_model(result)
    payload = {
        key: value for key, value in {
            'action': compact.get('action'),
            'status': result.get('status'),
            'reason': result.get('reason'),
            'executed': result.get('executed'),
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
    if terminal:
        payload['status'] = str(result.get('status') or '')
        if compact.get('reason') not in ('', None):
            payload['reason'] = compact.get('reason')
    return payload


def _runtime_tool_result_bridge(page: dict[str, Any]) -> dict[str, Any]:
    grid_source = _bridge_overlay_screenshot_source(page)
    images = [grid_source] if isinstance(grid_source, dict) and str(grid_source.get('path') or '').strip() else []
    if not images:
        return {}
    return {
        'images': images,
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
    if not result.get('post_action_capture') and paths.get('page_fact'):
        result = {**result, 'post_action_capture': _load_page_fact(paths)}
    page = _response_page(result)
    decision = _response_decision(result, dispatch, paths, terminal)
    response = {
        'ok': bool(result.get('ok', bool(result.get('status')))) and not bool(result.get('blockers')) and str(result.get('status') or '') not in {'command_input_invalid', 'store_page_action_failed'},
        'status': str(result.get('status') or ''),
        'meta': _response_meta(tool, dispatch),
        'page': page,
        'decision': decision,
        'execution': _response_execution(result, terminal),
        'terminal': terminal,
    }
    if decision.get('blockers'):
        response['blockers'] = list(decision.get('blockers') or [])
    image_bridge = _runtime_tool_result_bridge(page)
    images = image_bridge.get('images') if isinstance(image_bridge, dict) else []
    if images or _direct_logout_handoff(result, terminal=terminal):
        response['_openclaw_tool_result_bridge'] = build_tool_result_bridge(response, images or [])
    return response


def _annotate(tool: str, result: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    if tool in COMMON_ACTIONS:
        capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else None
        result = normalize_result(tool, result, capture=capture)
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
    if result.get('autofollow_main_control') is False:
        return result
    if _terminal(result):
        return result
    fresh_capture = _capture_with_visual_grid(_fresh_capture_from_result(result))
    override_capture = _capture_has_feedback(fresh_capture)
    if override_capture:
        capture_result = _capture_result_from_feedback(fresh_capture)
    else:
        capture_result = _capture_result(paths)
    followup = _main_control_followup_from_capture(
        dispatch,
        paths,
        capture_result,
        action=tool,
    )
    merged = dict(result)
    # Observation does not turn a rejected/failed action into a successful one.
    merged['status'] = str(result.get('status') or 'qqma_main_control_observed')
    merged['action'] = tool
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    if store_action:
        merged['store_action'] = store_action
    followup_capture = followup.get('post_action_capture') if isinstance(followup.get('post_action_capture'), dict) else {}
    if followup_capture:
        merged['post_action_capture'] = _capture_with_visual_grid(followup_capture)
    elif override_capture:
        merged['post_action_capture'] = dict(fresh_capture)
    current_capture = _capture_with_visual_grid(_fresh_capture_from_result(merged))
    if _capture_has_feedback(current_capture):
        merged['post_action_capture'] = current_capture
    elif _capture_has_feedback(fresh_capture):
        merged['post_action_capture'] = dict(fresh_capture)
    followup_flow_state = followup.get('flow_state') if isinstance(followup.get('flow_state'), dict) else {}
    if followup_flow_state:
        merged['flow_state'] = dict(followup_flow_state)
    elif 'flow_state' not in merged and isinstance(result.get('flow_state'), dict):
        merged['flow_state'] = dict(result.get('flow_state') or {})
    followup_prompt = str(followup.get('decision_prompt') or '').strip()
    followup_page_type = _page_type_value(merged.get('post_action_capture') if isinstance(merged.get('post_action_capture'), dict) else {}, default=_page_type_value(merged, default=''))
    if followup_prompt:
        merged['tool_guidance'] = followup_prompt
    if not _terminal(merged):
        merged['tool_guidance'] = str(merged.get('tool_guidance') or '') + ' A nonterminal rejection is not task completion. Inspect the returned grid, correct the action or try another visible safe route, and continue within this turn.'
    merged.pop('preferred_tool', None)
    merged.pop('decision_prompt', None)
    if str(merged.get('status') or '') == 'qqma_main_control_observed':
        merged['reason'] = f'{tool} returned a fresh grid screenshot for QQMA visual judgment; do not infer page change from the action result'
    merged_capture = merged.get('post_action_capture') if isinstance(merged.get('post_action_capture'), dict) else {}
    _append_advance_runner_timing_event(paths, {
        'event': 'main_control_tool_followup_observed',
        'tool': tool,
        'task_id': str(dispatch.get('task_id') or ''),
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'runner_command_status': str(result.get('status') or ''),
        'followup_status': str(merged.get('status') or ''),
        'page_type': _page_type_value(merged_capture, default=_page_type_value(merged, default='')),
        'metadata_path': str(merged_capture.get('metadata_path') or ''),
        'screenshot_path': str(merged_capture.get('screenshot_path') or ''),
        'capture_feedback_reused': override_capture,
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
    path = paths.get('autonomous_state')
    if isinstance(path, Path):
        return path
    return paths['flow_state'].with_name(paths['flow_state'].name.replace('_flow_state.json', '_autonomous_runner_state.json'))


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
            'action': 'waiting',
            'reason': 'runner status is not available yet; QQMA must wait for autonomous login/shop bootstrap to finish',
            'terminal': False,
            'decision_prompt': 'runner status is not available yet; wait for the next returned fresh screenshot before choosing another action',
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
    flow_state_path = paths.get('flow_state')
    if isinstance(flow_state_path, Path) and flow_state_path.exists():
        flow_state_mtime = flow_state_path.stat().st_mtime
        flow_state = _load_flow_state(paths)
        observed_page_type = str(
            flow_state.get('page_type')
            or ''
        ).strip()
        if (
            flow_state_mtime >= newest_runner_context_mtime
            and observed_page_type not in {'', 'unknown', 'login_page', 'loading_page'}
        ):
            return None
    return {
        'status': 'runner_bootstrap_in_progress',
        'action': 'waiting',
        'runner_status': status or 'unknown',
        'reason': 'autonomous login/shop bootstrap is still runner-owned; QQMA must not race it',
        'terminal': False,
        'decision_prompt': 'autonomous login/shop bootstrap is still runner-owned; wait for the next returned fresh screenshot before choosing another action',
    }


def _capture_result(paths: dict[str, Path]) -> dict[str, Any]:
    enrich_with_ocr = _main_control_capture_enrich_with_ocr(paths)
    capture_payload = _observe_current_page(
        paths,
        enrich_with_ocr=enrich_with_ocr,
    )
    if not enrich_with_ocr:
        capture_payload = {
            key: value for key, value in dict(capture_payload).items()
            if key not in {'page_type_inference', 'screen_inference', 'page_analysis'}
        }
    result = {
        'status': 'observed' if bool(capture_payload.get('ok')) else 'observe_failed',
        'action': 'observe_page',
        'returncode': int(capture_payload.get('returncode') or 0),
        'post_action_capture': dict(capture_payload),
    }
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
        result = dict(bootstrap_wait)
        result['action'] = 'advance_runner'
        return result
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
            result['preferred_tool'] = action
            result['visual_handoff_command'] = _visual_handoff_command_for_model(command, dispatch)
            result['runner_actions'] = executed
            return result
        result = _execute_autonomous_runner_command(dispatch, paths, command)
        executed.append({
            'action': action,
            'status': str(result.get('status') or ''),
            'page_type': _latest_page_type(result),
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
            'reason': 'this tool is removed from qqma main-control flow; use coordinate_click from current screenshot targets instead',
            'removed_from_main_control': True,
        }
    # The endpoint validates the flat public payload. This internal command builder
    # receives the route envelope too, so strip identity/envelope fields before the
    # canonical public decision parser; route identity remains dispatch-owned.
    decision_source = payload.get('agent_decision') if isinstance(payload.get('agent_decision'), dict) else payload
    if isinstance(payload.get('agent_decision'), dict):
        # Internal runner artifacts may already contain backend-owned geometry and
        # target_type. Public wrapper input never reaches this branch with those
        # fields because its strict payload validator rejects them.
        decision = dict(decision_source)
    else:
        decision = {key: decision_source.get(key) for key in ('page_type', 'grid_cell', 'wheel_delta', 'precise_scroll', 'reason') if decision_source.get(key) not in (None, '', [], {})}
    raw_decision = payload.get('agent_decision') if isinstance(payload.get('agent_decision'), dict) else {}
    if tool == 'select_product_variant' and raw_decision:
        for key in ('variant', 'variant_label', 'target_product_name', 'price_usd', 'usd_price', 'price_text', 'relative_point'):
            if key not in decision and raw_decision.get(key) not in ('', None, [], {}):
                decision[key] = raw_decision.get(key)
    if tool == 'coordinate_click' and not decision:
        decision = {}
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
    if tool == 'scroll_store' and 'wheel_delta' not in decision:
        raise ValueError('scroll_store requires wheel_delta')
    if tool == 'scroll_store':
        page = str(decision.get('page_type') or '').strip()
        if page == 'payment_page':
            delta = decision.get('wheel_delta')
            if type(delta) is not int or not 0 < abs(delta) <= 480:
                raise ValueError('payment_page scroll requires non-zero integer wheel_delta within [-480,480]')
        else:
            delta = decision.get('wheel_delta')
            if page != 'shop_page' or type(delta) is not int or not 0 < abs(delta) <= 1800:
                raise ValueError('shop scroll requires shop_page and non-zero integer wheel_delta within [-1800,1800]')
            decision.pop('precise_scroll', None)
    action = tool
    command = {
        'schema_version': 'qqma_runner_command_v1',
        'task_id': str(dispatch.get('task_id') or ''),
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'action': action,
        'reason': str(payload.get('reason') or decision.get('reason') or 'QQMA recharge tool-loop action'),
    }
    if decision:
        command['agent_decision'] = decision
    if action in SAFE_ACTIONS:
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
                'action': str(decision.get('safe_action_label') or ('coordinate_click' if action == 'coordinate_click' else action)),
                'relative_point': relative_point,
                'cell': str(decision.get('grid_cell') or ''),
            }
        command['safe_action'] = {key: value for key, value in safe_action.items() if value}
    for key in ('target_product_name', 'purchase_success_evidence', 'report', 'terminal_status'):
        if key in payload:
            command[key] = payload[key]
    if action in {'select_product', 'select_product_variant', 'switch_purchase_page'}:
        command.setdefault('target_product_name', str(dispatch.get('target_product_name') or ''))
    if action in COMMON_ACTIONS and decision:
        # Common geometry/wait/scroll semantics are normalized once here; the
        # runner still owns recharge authorization and transition gates. Use the
        # latest page fact as the same-frame geometry source for absolute points.
        capture = _load_page_fact(_artifact_paths(str(dispatch.get('task_id') or payload.get('task_id') or '')))
        command['agent_decision'] = normalize_action(action, decision, capture=capture)
        command['agent_decision'].pop('action', None)
    return command


def _shared_main_control_response(
    tool: str, result: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path],
) -> dict[str, Any]:
    """Image-only shared bridge; no legacy planner/navigation response layer."""
    capture = result.get('post_action_capture') or desktop_runtime.load_current_capture(paths)
    capture = capture if isinstance(capture, dict) else {}
    capture = _capture_with_visual_grid(capture)
    grid = capture.get('visual_grid') if isinstance(capture.get('visual_grid'), dict) else {}
    page = desktop_page_for_model(grid)
    overlay = str(grid.get('overlay_image') or '')
    images = []
    if overlay:
        image_source = {
            'path': openclaw_readable_path(overlay), 'mimeType': 'image/png',
            'role': 'grid_cell_selection', 'label': 'grid_cell_selection',
        }
        page['current_grid_source'] = image_source
        images.append(image_source)
    terminal = _terminal(result)
    guidance = str(result.get('decision_prompt') or (
        f'target={dispatch.get("target_product_name")} | expected_usd={dispatch.get("expected_usd_price")} | '
        'Read only the newest grid. Choose the next generic action and continue in this turn. '
        'A nonterminal rejection is not completion: correct the action or try another visible safe route. '
        'Use ordinary coordinate_click to close popups, enter the shop, switch categories or open a product. '
        'Verify the order product and USD before buying; never infer success from a click acknowledgement.'
    ))
    if _dispatch_skip_final_authorization_click(dispatch):
        guidance = (
            'TEST ORDER: skip_click_execution=true. NEVER request or click the final Steam authorize button. '
            'On the current Steam grid, visually verify the target product, USD amount and visible authorize button; '
            'then use ordinary coordinate_click on the visible checkout close control, reporting those three visual facts in reason. '
            'This close declaration records the no-purchase boundary. Inspect the returned frame and close any remaining dialogs/shop with ordinary coordinate_click. '
            'Only after reaching the unobstructed garage call logout_account, then verify the login screen. Logout does not close checkout. '
            'If the button is below the viewport, use bounded payment scroll first. '
            + guidance
        )
    response = {
        'ok': bool(result.get('ok', True)) and not bool(result.get('blockers')),
        'status': str(result.get('status') or ''),
        'meta': {
            'tool': tool,
            'task_id': str(dispatch.get('task_id') or ''),
            'order_id': str(dispatch.get('source_order_id') or ''),
            'recharge_flow_mode': str(dispatch.get('recharge_flow_mode') or ''),
        }, 'page': page,
        'decision': {'tool_guidance': guidance, 'blockers': list(result.get('blockers') or [])},
        'execution': {
            key: result.get(key)
            for key in ('action', 'status', 'executed', 'reason', 'verified_logout', 'terminal_blocker')
            if result.get(key) not in ('', None)
        },
        'terminal': terminal,
    }
    response['execution']['terminal'] = terminal
    response['_openclaw_tool_result_bridge'] = build_tool_result_bridge(response, images)
    return response


def _run_shared_main_control_action(
    tool: str, payload: dict[str, Any], dispatch: dict[str, Any], paths: dict[str, Path],
) -> dict[str, Any]:
    """Arsenal execution framework with recharge-only payment/terminal hooks."""
    # The test marker is evidence, not a navigation gate. The model must still
    # be able to close remaining dialogs and return to the garage normally.
    public = {key: payload[key] for key in (*PUBLIC_ACTION_FIELDS[tool], 'precise_scroll') if key in payload}
    try:
        validate_public_action(tool, public, payment_scroll=True)
        if public.get('page_type') == 'login_page' and tool in {'coordinate_click', 'logout_account'}:
            current_capture = desktop_runtime.load_current_capture(paths)
            if worker._logout_capture_verified({'post_action_capture': current_capture}):
                if tool == 'coordinate_click':
                    return _shared_main_control_response(tool, {
                        'ok': False,
                        'action': tool,
                        'status': 'verified_logout_page_click_rejected',
                        'executed': False,
                        'reason': 'The current account/password login page already proves logout; do not click its back arrow or any other control',
                        'verified_logout': True,
                        'decision_prompt': (
                            'logout_terminal_gate=verified_login_page | the account/password login page already proves logout | '
                            'do not use coordinate_click or move to an outer start page | call logout_account once to let the existing terminal hook close the order'
                        ),
                        'post_action_capture': current_capture,
                    }, dispatch, paths)
                result = {
                    'ok': True,
                    'action': tool,
                    'status': 'store_page_logout_verified',
                    'executed': False,
                    'reason': 'Current account/password login page already proves logout; no further desktop input was executed',
                    'verified_logout': True,
                    'post_action_capture': current_capture,
                }
                worker._write_logout_marker(paths, result)
                terminal_command = worker._auto_terminal_command_after_verified_logout(dispatch, paths)
                if terminal_command:
                    terminal_result = _execute_command(dispatch, paths, terminal_command)
                    result['auto_terminal_result'] = terminal_result
                    result['status'] = str(terminal_result.get('status') or result['status'])
                else:
                    result.update(
                        status='store_page_logout_verified_terminal_blocked',
                        terminal_blocker='payment_authorization_marker_missing',
                        decision_prompt=(
                            'logout_terminal_gate=verified_login_page | logout is complete and the login page is now frozen | '
                            'the remaining blocker is missing payment authorization evidence, not logout depth | '
                            'do not use coordinate_click or logout_account again; use abort_with_report for manual evidence review'
                        ),
                    )
                return _shared_main_control_response(tool, result, dispatch, paths)
        # Only payment semantics need internal routing. Ordinary navigation never
        # passes through the old category planner or OCR-selected coordinates.
        routing = {}
        if tool == 'coordinate_click' and public.get('page_type') in {'product_detail_page', 'payment_page'}:
            resolved = _resolve_canonical_target_type(public, {})
            routing = {'target_type': resolved['target_type']} if resolved.get('target_type') else {}
        if _dispatch_skip_final_authorization_click(dispatch) and public.get('page_type') == 'payment_page' and routing.get('target_type') == 'authorize_button':
            return _shared_main_control_response(tool, {
                'ok': False, 'action': tool, 'status': 'skip_click_authorization_forbidden',
                'executed': False, 'blockers': ['test_order_forbids_final_authorization'],
                'reason': 'This is a no-purchase validation. After verifying the target, USD and visible authorize button, close checkout with ordinary coordinate_click, return to the unobstructed garage, then use logout_account.',
            }, dispatch, paths)
        command = desktop_runtime.prepare_command(
            tool, public, paths, source='qqma_main_control_shared_desktop', backend_decision=routing,
        )
    except (TypeError, ValueError) as exc:
        return _shared_main_control_response(tool, {
            'ok': False, 'action': tool, 'status': 'command_input_invalid',
            'executed': False, 'reason': str(exc), 'blockers': [str(exc)],
        }, dispatch, paths)
    command.update(schema_version='qqma_runner_command_v1', task_id=dispatch['task_id'], source_order_id=dispatch['source_order_id'])
    if routing.get('target_type') == 'page_exit' and public.get('page_type') == 'payment_page':
        command['backend_routing'] = {'owner': 'recharge_payment_safety', 'target_type': 'page_exit'}
    history = paths['command_history']
    history.mkdir(parents=True, exist_ok=True)
    history_path = history / f'{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")}_{tool}_tool.json'
    history_path.write_text(json.dumps(command, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def checkpoint(_stage: str, _proc: Any) -> dict[str, Any] | None:
        return _existing_terminal_result(paths) or _cancelled_result(str(dispatch['source_order_id']))

    interrupted = checkpoint('before_action', None)
    if interrupted:
        return _shared_main_control_response(tool, interrupted, dispatch, paths)

    # Test-only payment-page close is the model's visual boundary declaration.
    # Bind it to the pre-close frame; never substitute backend OCR/pixel guesses
    # or use this declaration to authorize a real payment.
    skip_boundary_metadata = None
    if tool == 'coordinate_click' and public.get('page_type') == 'payment_page' and routing.get('target_type') == 'page_exit' and _dispatch_skip_final_authorization_click(dispatch) and not _payment_authorization_click_skipped(paths):
        current = desktop_runtime.load_current_capture(paths)
        metadata = worker._load_observation_metadata_raw(current)
        if metadata.get('image_path') or metadata.get('screenshot_path'):
            skip_boundary_metadata = metadata

    def observe(current_paths: dict[str, Path]) -> dict[str, Any]:
        # Retain only the pre-existing payment/logout evidence policy; the
        # framework itself does not classify pages or request OCR navigation.
        return _observe_current_page(
            current_paths, target_product_name=dispatch.get('target_product_name'),
            enrich_with_ocr=worker._main_control_capture_enrich_with_ocr(dispatch, action=tool, command=command),
        )

    step = desktop_runtime.execute_step(
        paths, command, execute=worker._run_windows_store_page_action,
        observe=observe, build_grid=_visual_grid_for_screenshot, checkpoint=checkpoint,
    )
    proc = step.get('process')
    # Keep the transport receipt before the host's next capture replaces its
    # response file. This is private execution evidence, never model guidance.
    command_record = dict(command)
    command_record['execution_receipt'] = {
        'returncode': getattr(proc, 'returncode', None),
        'stdout': str(getattr(proc, 'stdout', '') or '')[:12000],
        'stderr': str(getattr(proc, 'stderr', '') or '')[:2000],
        'action_result': step.get('action_result') or {},
        'timings': step.get('timings') or {},
    }
    history_path.write_text(json.dumps(command_record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if step.get('interruption'):
        return _shared_main_control_response(tool, step['interruption'], dispatch, paths)
    raw = step.get('action_result') or {}
    capture = step.get('capture') or {}
    acknowledged_skip = (
        tool == 'coordinate_click'
        and _dispatch_skip_final_authorization_click(dispatch)
        and raw.get('executed') is False
        and (raw.get('marker_report') or {}).get('skip_click_execution') is True
        and (raw.get('flow_state') or {}).get('skip_click_execution') is True
    )
    execution_confirmed = tool == 'waiting' or raw.get('executed') is True or acknowledged_skip
    ok = (proc is None or proc.returncode == 0) and raw.get('ok') is not False and not raw.get('blockers') and execution_confirmed
    capture_ok = capture.get('ok') is not False and bool((capture.get('visual_grid') or {}).get('ok'))
    result = {
        'ok': ok, 'action': tool,
        'status': 'observed' if tool == 'waiting' else ('store_page_action_executed' if ok else 'store_page_action_failed'),
        'executed': bool(raw.get('executed')), 'blockers': list(raw.get('blockers') or []),
        'reason': str(raw.get('reason') or '; '.join(str(item) for item in raw.get('blockers') or [])),
        'post_action_capture': capture, 'store_action': raw, 'timings': step.get('timings'),
    }
    if not execution_confirmed and not raw.get('blockers'):
        result.update(status='store_page_action_unconfirmed', executed=False,
                      reason='Backend did not confirm execution; inspect the fresh grid before retrying',
                      blockers=['store_page_action_unconfirmed'])
    if not capture_ok:
        result.update(ok=False, status='post_action_capture_unavailable', reason='No usable current grid was returned; use waiting to refresh before another action')
        ok = False
    decision = command['agent_decision']
    authorization_flow = raw.get('flow_state') if isinstance(raw.get('flow_state'), dict) else {}
    authorization_marker_recorded: bool | None = None
    if ok and tool == 'coordinate_click' and authorization_flow.get('authorization_channel') == 'qqma_visual_authorization_click':
        authorization_marker_recorded = worker._write_payment_authorization_marker(
            dispatch,
            paths,
            result,
            raw,
            post_action_capture=capture,
        )
    # Payment evidence and finalization remain business hooks, never generic
    # navigation gates. Do not replace a failed execution with observation success.
    if ok:
        metadata = worker._load_observation_metadata_raw(capture)
        flow_state = raw.get('flow_state') if isinstance(raw.get('flow_state'), dict) else {}
        payment = None if _dispatch_skip_final_authorization_click(dispatch) else _advance_runner_for_main_control_steam_authorization(dispatch, paths, metadata, flow_state)
        if payment:
            result['decision_prompt'] = str(payment.get('decision_prompt') or payment.get('reason') or '')
        if authorization_marker_recorded is False:
            result['authorization_result'] = 'authorization_click_unconfirmed'
            result['reason'] = 'Coordinate click was emitted, but the fresh screenshot does not prove that Steam accepted authorization; the authorization stage remains active'
            result['decision_prompt'] = (
                'steam_authorization_chain=authorization_click_unconfirmed | the previous coordinate_click was emitted but did not complete the authorization boundary | '
                'inspect the returned fresh grid, confirm the same product and USD price, then re-locate the still-visible authorize button and retry coordinate_click using a different current-frame grid quadrant when needed | '
                'backend rejection or an unconfirmed click is nonterminal; do not close the payment page, logout, or report completion'
            )
        if skip_boundary_metadata is not None:
            _write_skip_click_authorization_boundary_marker(
                dispatch, paths, skip_boundary_metadata,
                {'page_type': 'payment_page', 'authorization_button_visible': True,
                 'model_declaration': dict(public),
                 'evidence_owner': 'qqma_skip_validation_declaration'},
            )
        if tool == 'logout_account':
            worker._write_logout_marker(paths, result)
            terminal_command = worker._auto_terminal_command_after_verified_logout(dispatch, paths)
            if terminal_command:
                terminal_result = _execute_command(dispatch, paths, terminal_command)
                result['auto_terminal_result'] = terminal_result
                result['status'] = str(terminal_result.get('status') or result['status'])
            elif not _logout_completed(paths):
                result.update(ok=False, status='store_page_logout_unverified', executed=bool(raw.get('executed')))
    if _terminal(result):
        _write_terminal_intervention_report(dispatch, paths, result, commands_processed=1)
    return _shared_main_control_response(tool, result, dispatch, paths)


def run(tool: str, payload: dict[str, Any]) -> dict[str, Any]:
    order_id, task_id = _resolve_order_and_task_id(payload)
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
    if _is_main_control_flow(dispatch, payload) and tool in PUBLIC_ACTION_FIELDS:
        return _run_shared_main_control_action(tool, payload, dispatch, paths)
    if _skip_click_logout_pending(paths) and tool != 'logout_account' and tool not in TERMINAL_ACTIONS:
        return _annotate(tool, _skip_click_logout_required_result(tool), dispatch, paths)
    if tool == 'observe_page':
        return _annotate(tool, {
            'ok': False,
            'status': 'observe_page_not_exposed_to_qqma',
            'action': tool,
            'reason': 'QQMA must use the dispatch-injected first screenshot and the fresh screenshots returned by action tools; runner does not expose a separate observe loop',
            'blockers': ['qqma_observe_tool_removed'],
            'decision_prompt': 'QQMA must use the dispatch-injected first screenshot and the fresh screenshots returned by action tools; runner does not expose a separate observe loop | choose the next explicit action directly from the current screenshot',
        }, dispatch, paths)
    try:
        command = _command_for(tool, payload, dispatch) if tool in STORE_ACTIONS or tool in SAFE_ACTIONS or tool in TERMINAL_ACTIONS else {}
    except (TypeError, ValueError) as exc:
        return _template_response(
            tool,
            {
                'status': 'command_input_invalid',
                'action': tool,
                'reason': str(exc),
                'blockers': ['invalid_action_payload'],
                'decision_prompt': 'the previous action payload/decision contract is invalid; resubmit a canonical action',
            },
            dispatch,
            paths,
            terminal_override=False,
        )
    pending_feedback_block = _pending_feedback_action_block(tool, paths)
    if pending_feedback_block:
        return _annotate(tool, pending_feedback_block, dispatch, paths)
    priority_category_block = _priority_category_scan_incomplete_blocked(tool, command, dispatch, paths)
    if priority_category_block:
        return _annotate(tool, priority_category_block, dispatch, paths)
    transition_block = _state_transition_blocked(tool, paths)
    if transition_block:
        return _annotate(tool, transition_block, dispatch, paths)
    if tool in LOGIN_TOOL_ACTIONS:
        result = {
            'ok': False,
            'status': 'login_runner_tool_disabled',
            'action': tool,
            'reason': 'login runner is started autonomously at order dispatch; QQMA must wait for runner handoff instead of starting login tools',
            'blockers': ['login_tool_disabled_for_qqma_monitor_session'],
            'decision_prompt': 'login runner is started autonomously at order dispatch; QQMA must wait for runner handoff instead of starting login tools | when waiting is the right move, call waiting directly from the current screenshot; otherwise use the returned fresh screenshot from main-control actions',
        }
        return _annotate(tool, result, dispatch, paths)
    if tool == 'advance_runner':
        return _annotate(tool, {
            'status': 'tool_removed_from_main_control_flow',
            'action': tool,
            'reason': 'advance_runner is removed; QQMA must decide directly from the current screenshot whether to use waiting or another explicit action tool',
            'blockers': ['tool_removed_from_main_control_flow'],
            'decision_prompt': 'advance_runner is removed; decide directly from the current screenshot whether waiting, coordinate_click, scroll_store, logout_account, or abort_with_report is the right next action',
        }, dispatch, paths)
    if tool == 'waiting':
        if not _is_main_control_flow(dispatch, payload):
            return _annotate(tool, {
                'status': 'tool_removed_from_main_control_flow',
                'action': tool,
                'reason': 'waiting is only available in qqma main-control flow',
                'blockers': ['tool_removed_from_main_control_flow'],
                'decision_prompt': 'waiting is only available in qqma main-control flow | outside main-control choose the exposed action tool explicitly from the current screenshot',
            }, dispatch, paths)
        result = _waiting_for_main_control_loading_page(dispatch, paths, payload)
        result = _autofollow_main_control_observation(tool, dispatch, paths, result)
        if _terminal(result):
            _write_terminal_intervention_report(dispatch, paths, result, commands_processed=0)
        return _annotate(tool, result, dispatch, paths)
    if _is_main_control_flow(dispatch, payload) and tool in QQMA_MAIN_CONTROL_REMOVED_TOOLS:
        return _annotate(tool, {
            'status': 'tool_removed_from_main_control_flow',
            'action': tool,
            'reason': 'this tool is removed from qqma main-control flow; choose a remaining explicit action tool directly from the current screenshot',
            'blockers': ['tool_removed_from_main_control_flow'],
            'decision_prompt': 'this tool is removed from qqma main-control flow; choose a remaining explicit action tool directly from the current screenshot',
        }, dispatch, paths)
    if tool in STORE_ACTIONS or tool in SAFE_ACTIONS or tool in TERMINAL_ACTIONS:
        abort_scan_block = _abort_before_category_scan_complete_blocked(command, dispatch, paths)
        if abort_scan_block:
            return _annotate(tool, abort_scan_block, dispatch, paths)
        ok, blockers, normalized = validate_runner_command(command, dispatch)
    else:
        command = {}
        ok, blockers, normalized = False, [f'unknown_tool:{tool}'], {}
    if not ok:
        if command.get('removed_from_main_control'):
            blockers.append('tool removed from qqma main-control flow; use the remaining action tools directly on the current screenshot')
        return _template_response(
            tool,
            {
                'status': 'command_input_invalid',
                'action': tool,
                'reason': 'runner command validation failed',
                'blockers': blockers,
                'decision_prompt': 'the previous action payload/decision contract is invalid; fix the blocked fields and resubmit a valid main-control action',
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
            if _main_control_detail_buy_click(decision):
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
