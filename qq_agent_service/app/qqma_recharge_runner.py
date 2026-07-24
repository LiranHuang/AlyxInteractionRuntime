from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from qq_agent_service.app.qqma_recharge_order_flow import (
    SCREEN_MACROS,
    SHOP_CATEGORY_LABELS,
    UNKNOWN_SCREEN_TOOLS,
    build_autonomous_full_recharge_flow,
    build_qqma_intervention_recharge_flow,
)
from qq_agent_service.app.qqma_recharge_main_control_rules import (
    QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA,
    QQMA_MAIN_CONTROL_TARGET_TYPES,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
DISPATCH_OVERRIDE_ENV = 'QQMA_RECHARGE_DISPATCH_OVERRIDE_PATH'
QQAGENT_ROOT = REPO_ROOT
RUN_ARTIFACT_ROOT = QQAGENT_ROOT / 'artifacts/qqma_recharge_runs'
QQMA_VISIBLE_COMMANDS = (
    'dismiss_popup',
    'retry_server_connect',
    'coordinate_click',
    'scroll_store',
    'return_to_shop',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'confirm_payment',
    'logout_account',
    'finalize_purchase_success',
    'abort_with_report',
)
ALLOWED_QQMA_COMMANDS = QQMA_VISIBLE_COMMANDS
FORBIDDEN_QQMA_COMMANDS = (
    'confirm_steam_payment',
    'click_payment_confirm',
    'submit_payment',
    'arbitrary_click',
    'shell_exec',
)
SAFE_ACTION_REQUIRED_COMMANDS = {
    'dismiss_popup',
    'retry_server_connect',
}
RUNNER_OBSERVED_STORE_COMMANDS = {
    'coordinate_click',
    'continue_to_shop',
    'scroll_store',
    'return_to_shop',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'confirm_payment',
    'logout_account',
}
QQMA_WRITABLE_PAGE_TYPES = (
    'lobby_page',
    'push_product_page',
    'shop_page',
    'product_detail_page',
    'payment_page',
    'news_popup',
    'task_popup',
    'product_popup',
    'login_page',
    'loading_page',
)
QQMA_TOOL_DRIVEN_CONTROLLER_MODE = 'qqma_runner_monitor'
AGENT_DECISION_REQUIRED_COMMANDS = {
    'coordinate_click',
    'scroll_store',
    'return_to_shop',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'confirm_payment',
}
GEOMETRY_REQUIRED_COMMANDS = {
    'coordinate_click',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'confirm_payment',
}
WHEEL_DELTA_REQUIRED_COMMANDS = {
    'scroll_store',
}
TARGET_REQUIRED_COMMANDS = {
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'confirm_payment',
}


def _page_type_value(payload: dict[str, Any] | None, default: str = 'unknown') -> str:
    if not isinstance(payload, dict):
        return default
    page_type = str(payload.get('page_type') or '').strip()
    return page_type or default


def _has_agent_geometry(decision: dict[str, Any]) -> bool:
    point = decision.get('relative_point')
    if isinstance(point, list) and len(point) == 2:
        return True
    return bool(
        (decision.get('grid_json') or decision.get('visual_grid_json'))
        and (decision.get('grid_cell') or decision.get('grid_cell_id') or decision.get('cell_id'))
    )


def _append_agent_decision_contract_blockers(
    dispatch: dict[str, Any],
    action: str,
    decision: dict[str, Any],
    blockers: list[str],
) -> None:
    main_control_coordinate_click = (
        str(dispatch.get('recharge_flow_mode') or '').strip() == 'qqma_intervention_recharge_flow'
        and action == 'coordinate_click'
    )
    main_control = str(dispatch.get('recharge_flow_mode') or '').strip() == 'qqma_intervention_recharge_flow'
    has_grid_geometry = bool(
        (decision.get('grid_json') or decision.get('visual_grid_json'))
        and (decision.get('grid_cell') or decision.get('grid_cell_id') or decision.get('cell_id'))
    )
    has_relative_point = isinstance(decision.get('relative_point'), list) and len(decision.get('relative_point')) == 2
    if main_control_coordinate_click:
        if not has_grid_geometry:
            blockers.append('main-control coordinate_click requires agent_decision.grid_json + agent_decision.grid_cell')
        if has_relative_point:
            blockers.append('main-control coordinate_click must not use agent_decision.relative_point')
    elif action in GEOMETRY_REQUIRED_COMMANDS and not _has_agent_geometry(decision):
        blockers.append(f'agent_decision.relative_point or grid_json+grid_cell is required for {action}')
    if action == 'select_product' and not (
        str(decision.get('product_name') or '').strip()
        or str(decision.get('variant_label') or '').strip()
    ):
        blockers.append('agent_decision.product_name or variant_label is required for select_product')
    target_type = str(decision.get('target_type') or '').strip()
    if main_control and target_type and target_type not in QQMA_MAIN_CONTROL_TARGET_TYPES:
        blockers.append(f'agent_decision.target_type must be one of {", ".join(QQMA_MAIN_CONTROL_TARGET_TYPES)}')
    if action == 'coordinate_click' and target_type == 'buy_button':
        if _page_type_value(decision, default='') != 'product_detail_page':
            blockers.append('buy_button coordinate_click requires agent_decision.page_type=product_detail_page')
    if action in WHEEL_DELTA_REQUIRED_COMMANDS:
        wheel_delta = decision.get('wheel_delta')
        if not isinstance(wheel_delta, int) or int(wheel_delta) == 0:
            blockers.append(f'agent_decision.wheel_delta is required for {action}')
        elif _page_type_value(decision, default='') == 'shop_page' and int(wheel_delta) != QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA:
            blockers.append(f'shop_page scroll_store requires agent_decision.wheel_delta={QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA}')
SUCCESS_EVIDENCE_REQUIRED_COMMANDS = {
    'finalize_purchase_success',
}
RECHARGE_FLOW_CATEGORY_LABELS = SHOP_CATEGORY_LABELS
RECHARGE_FLOW_SCREEN_MACROS = SCREEN_MACROS
RUNNER_LOCAL_FIRST_UNKNOWN_TOOLS = UNKNOWN_SCREEN_TOOLS


def safe_task_id(task_id: str) -> str:
    return ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '_' for ch in str(task_id or ''))


def artifact_paths(task_id: str) -> dict[str, Path]:
    safe = safe_task_id(task_id)
    task_root = RUN_ARTIFACT_ROOT / safe
    return {
        'task_root': task_root,
        'runner_host_dir': task_root / 'windows_runner_host',
        'runner_host_request': task_root / 'windows_runner_host' / 'request.json',
        'runner_host_response': task_root / 'windows_runner_host' / 'response.json',
        'runner_host_status': task_root / 'windows_runner_host' / 'status.json',
        'runner_host_stdout': task_root / 'windows_runner_host' / 'stdout.log',
        'runner_host_stderr': task_root / 'windows_runner_host' / 'stderr.log',
        'dispatch': RUN_ARTIFACT_ROOT / f'{safe}_dispatch.json',
        'dispatch_override': RUN_ARTIFACT_ROOT / f'{safe}_dispatch_override.json',
        'schema': RUN_ARTIFACT_ROOT / f'{safe}_schema.json',
        'timing': RUN_ARTIFACT_ROOT / f'{safe}_login_timing.json',
        'status': RUN_ARTIFACT_ROOT / f'{safe}_runner_status.json',
        'event': RUN_ARTIFACT_ROOT / f'{safe}_runner_event.json',
        'command': RUN_ARTIFACT_ROOT / f'{safe}_qqma_command.json',
        'store_action_result': RUN_ARTIFACT_ROOT / f'{safe}_store_action_result.json',
        'command_history': RUN_ARTIFACT_ROOT / f'{safe}_command_history',
        'login_agent_review': RUN_ARTIFACT_ROOT / f'{safe}_login_agent_review.json',
        'page_fact': RUN_ARTIFACT_ROOT / f'{safe}_page_fact.json',
        'flow_state': RUN_ARTIFACT_ROOT / f'{safe}_flow_state.json',
        'autonomous_state': RUN_ARTIFACT_ROOT / f'{safe}_autonomous_runner_state.json',
        'intervention_report': RUN_ARTIFACT_ROOT / f'{safe}_intervention_report.json',
        'store_scans': task_root / 'store_scans',
        'advance_runner_timing': RUN_ARTIFACT_ROOT / f'{safe}_advance_runner_timing.jsonl',
    }


def build_runner_control_contract(task_id: str, source_order_id: str) -> dict[str, Any]:
    paths = artifact_paths(task_id)
    return {
        'owner': 'QQMA recharge skill',
        'controller': 'QQMA recharge session',
        'controller_mode': QQMA_TOOL_DRIVEN_CONTROLLER_MODE,
        'runner_role': 'login_preparer_and_tool_host',
        'source_order_id': str(source_order_id or ''),
        'event_path': str(paths['event']),
        'qqma_recharge_tool': str(QQAGENT_ROOT / 'scripts' / 'qqma_recharge_tool.py'),
        'command_history_dir': str(paths['command_history']),
        'page_fact_path': str(paths['page_fact']),
        'flow_state_path': str(paths['flow_state']),
        'store_action_result_path': str(paths['store_action_result']),
        'intervention_report_path': str(paths['intervention_report']),
        'purchase_planner_script': str(QQAGENT_ROOT / 'scripts/steam_wotb_purchase_planner.py'),
        'allowed_commands': list(QQMA_VISIBLE_COMMANDS),
        'payment_gate_policy': 'runner_local_first_with_qqma_intervention_payment_gate',
        'autonomous_full_recharge_flow': build_autonomous_full_recharge_flow(),
        'qqma_intervention_recharge_flow': build_qqma_intervention_recharge_flow(),
        'decision_sla_seconds': 15,
            'scroll_policy': {
                'shop_page_wheel_delta': QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA,
                'wheel_delta_required_for': sorted(WHEEL_DELTA_REQUIRED_COMMANDS),
                'payment_page_scrolling': 'runner_first_reveal_then_optional_qqma_bounded_followup_scroll',
                'precise_scroll_override': 'agent_decision.precise_scroll=true',
        },
        'terminal_requirements': [
            'steam_authorization_page_visible',
            'target_product_name_matches_order',
            'usd_price_matches_order',
            'steam_authorize_button_visible',
            'steam_authorize_button_clicked_only_after_qqma_dual_signal_confirmation',
            'verified_logout_after_purchase_attempt',
        ],
        'command_contract': {
            'schema_version': 'qqma_bottleneck_intervention_tool_contract_v1',
            'required_fields': ['schema_version', 'action', 'reason'],
            'dispatch_bound_identity': 'task_id/source_order_id are owned by the current dispatch and are auto-filled by the tool host; QQMA does not need to emit them explicitly.',
            'forbidden_actions': list(FORBIDDEN_QQMA_COMMANDS),
            'agent_decision_required_for': sorted(AGENT_DECISION_REQUIRED_COMMANDS),
            'geometry_required_for': sorted(GEOMETRY_REQUIRED_COMMANDS),
            'target_product_name_required_for': sorted(TARGET_REQUIRED_COMMANDS),
            'purchase_success_evidence_required_for': sorted(SUCCESS_EVIDENCE_REQUIRED_COMMANDS),
            'qqma_writable_page_types': list(QQMA_WRITABLE_PAGE_TYPES),
            'qqma_visible_commands': list(QQMA_VISIBLE_COMMANDS),
            'runner_internal_commands': [],
            'usage_boundary': 'Autonomous flow: QQMA should only use these tools after runner_event/intervention_report status=needs_qqma_intervention. QQMA intervention flow: QQMA must drive the order from the current screenshot returned by the latest bounded tool result; page_type fields are advisory/debug-only and must not gate tool legality.',
        },
    }


def validate_runner_command(command: Any, dispatch: dict[str, Any]) -> tuple[bool, list[str], dict[str, Any]]:
    """Validate a QQMA command before the desktop runner acts on it."""
    if not isinstance(command, dict):
        return False, ['command must be an object'], {}
    normalized = dict(command)
    blockers: list[str] = []
    if normalized.get('schema_version') != 'qqma_runner_command_v1':
        blockers.append('schema_version must be qqma_runner_command_v1')

    expected_task_id = str(dispatch.get('task_id') or '').strip()
    expected_order_id = str(dispatch.get('source_order_id') or '').strip()
    task_id = str(normalized.get('task_id') or '').strip()
    source_order_id = str(normalized.get('source_order_id') or '').strip()
    action = str(normalized.get('action') or '').strip()
    reason = str(normalized.get('reason') or '').strip()

    if not task_id:
        normalized['task_id'] = expected_task_id
        task_id = expected_task_id
    if not source_order_id:
        normalized['source_order_id'] = expected_order_id
        source_order_id = expected_order_id
    if task_id != expected_task_id:
        blockers.append('task_id does not match dispatch')
    if source_order_id != expected_order_id:
        blockers.append('source_order_id does not match dispatch')
    if not reason:
        blockers.append('reason is required')
    if action in FORBIDDEN_QQMA_COMMANDS:
        blockers.append(f'action is forbidden: {action}')
    if action not in ALLOWED_QQMA_COMMANDS:
        blockers.append(f'action is not allowed: {action}')
    if action in SAFE_ACTION_REQUIRED_COMMANDS and not isinstance(normalized.get('safe_action'), dict):
        blockers.append(f'safe_action is required for {action}')
    decision = normalized.get('agent_decision') if isinstance(normalized.get('agent_decision'), dict) else {}
    if action in AGENT_DECISION_REQUIRED_COMMANDS and not decision:
        blockers.append(f'agent_decision is required for {action}')
    if decision:
        _append_agent_decision_contract_blockers(dispatch, action, decision, blockers)
    if action in TARGET_REQUIRED_COMMANDS:
        expected_target = str(dispatch.get('target_product_name') or '').strip()
        command_target = str(normalized.get('target_product_name') or '').strip()
        if not command_target:
            blockers.append(f'target_product_name is required for {action}')
        elif command_target != expected_target:
            blockers.append('target_product_name does not match dispatch')
    if action in SUCCESS_EVIDENCE_REQUIRED_COMMANDS and not isinstance(normalized.get('purchase_success_evidence'), dict):
        blockers.append(f'purchase_success_evidence is required for {action}')
    return not blockers, blockers, normalized


def write_runner_status(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def write_runner_event(path: Path, payload: dict[str, Any]) -> None:
    write_runner_status(path, payload)
