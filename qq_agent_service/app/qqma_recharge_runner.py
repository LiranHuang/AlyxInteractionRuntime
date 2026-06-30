from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from qq_agent_service.app.audit_logger import audit


REPO_ROOT = Path(__file__).resolve().parents[2]
RUNNER_MODULE = 'qq_agent_service.app.qqma_recharge_login_worker'
DISPATCH_OVERRIDE_ENV = 'QQMA_RECHARGE_DISPATCH_OVERRIDE_PATH'
QQAGENT_ROOT = REPO_ROOT
RUN_ARTIFACT_ROOT = QQAGENT_ROOT / 'artifacts/qqma_recharge_runs'
ALLOWED_QQMA_COMMANDS = (
    'dismiss_popup',
    'retry_login',
    'submit_login_controls',
    'submit_human_verification',
    'retry_server_connect',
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
    'finalize_purchase_success',
    'pause_for_master',
    'abort_with_report',
)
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
QQMA_TOOL_DRIVEN_CONTROLLER_MODE = 'qqma_tool_driven'
AGENT_DECISION_REQUIRED_COMMANDS = {
    'submit_login_controls',
    'submit_human_verification',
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
}
GEOMETRY_REQUIRED_COMMANDS = {
    'continue_to_shop',
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'confirm_payment',
}
WHEEL_DELTA_REQUIRED_COMMANDS = {
    'scroll_store',
    'adjust_view',
    'reveal_payment_authorize',
}
PAYMENT_PAGE_SCREEN_REQUIRED_COMMANDS = {
    'reveal_payment_authorize',
    'confirm_payment',
}
TARGET_REQUIRED_COMMANDS = {
    'select_product',
    'select_product_variant',
    'switch_purchase_page',
    'click_product_buy',
    'confirm_payment',
}


def _has_agent_geometry(decision: dict[str, Any]) -> bool:
    point = decision.get('relative_point')
    if isinstance(point, list) and len(point) == 2:
        return True
    return bool(
        (decision.get('grid_json') or decision.get('visual_grid_json'))
        and (decision.get('grid_cell') or decision.get('grid_cell_id') or decision.get('cell_id'))
    )


def _append_agent_decision_contract_blockers(action: str, decision: dict[str, Any], blockers: list[str]) -> None:
    if action in GEOMETRY_REQUIRED_COMMANDS and not _has_agent_geometry(decision):
        blockers.append(f'agent_decision.relative_point or grid_json+grid_cell is required for {action}')
    if action in WHEEL_DELTA_REQUIRED_COMMANDS:
        wheel_delta = decision.get('wheel_delta')
        if not isinstance(wheel_delta, int) or int(wheel_delta) == 0:
            blockers.append(f'agent_decision.wheel_delta is required for {action}')
    if action in PAYMENT_PAGE_SCREEN_REQUIRED_COMMANDS and str(decision.get('screen_id') or '') != 'payment_page':
        blockers.append(f'{action} requires agent_decision.screen_id=payment_page')
SUCCESS_EVIDENCE_REQUIRED_COMMANDS = {
    'finalize_purchase_success',
}


def safe_task_id(task_id: str) -> str:
    return ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '_' for ch in str(task_id or ''))


def artifact_paths(task_id: str) -> dict[str, Path]:
    safe = safe_task_id(task_id)
    return {
        'dispatch': RUN_ARTIFACT_ROOT / f'{safe}_dispatch.json',
        'schema': RUN_ARTIFACT_ROOT / f'{safe}_schema.json',
        'timing': RUN_ARTIFACT_ROOT / f'{safe}_login_timing.json',
        'status': RUN_ARTIFACT_ROOT / f'{safe}_runner_status.json',
        'event': RUN_ARTIFACT_ROOT / f'{safe}_runner_event.json',
        'command': RUN_ARTIFACT_ROOT / f'{safe}_qqma_command.json',
        'command_history': RUN_ARTIFACT_ROOT / f'{safe}_command_history',
        'login_agent_review': RUN_ARTIFACT_ROOT / f'{safe}_login_agent_review.json',
        'purchase_plan': RUN_ARTIFACT_ROOT / f'{safe}_purchase_plan.json',
        'intervention_report': RUN_ARTIFACT_ROOT / f'{safe}_intervention_report.json',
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
        'legacy_command_path': str(paths['command']),
        'command_history_dir': str(paths['command_history']),
        'purchase_plan_path': str(paths['purchase_plan']),
        'intervention_report_path': str(paths['intervention_report']),
        'purchase_planner_script': str(QQAGENT_ROOT / 'scripts/steam_wotb_purchase_planner.py'),
        'allowed_commands': list(ALLOWED_QQMA_COMMANDS),
        'payment_gate_policy': 'qqma_verified_final_authorize',
        'decision_sla_seconds': 15,
            'scroll_policy': {
                'default_wheel_delta': -2400,
                'wheel_delta_required_for': sorted(WHEEL_DELTA_REQUIRED_COMMANDS),
                'payment_page_scrolling': 'runner_bounded_reveal_only',
                'payment_authorize_reveal_wheel_delta': -360,
                'manual_adjust_view_payment_wheel_delta_limit': 480,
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
            'schema_version': 'qqma_runner_command_v1',
            'required_fields': ['schema_version', 'task_id', 'source_order_id', 'action', 'reason'],
            'forbidden_actions': list(FORBIDDEN_QQMA_COMMANDS),
            'safe_action_required_for': sorted(SAFE_ACTION_REQUIRED_COMMANDS),
            'agent_decision_required_for': sorted(AGENT_DECISION_REQUIRED_COMMANDS),
            'geometry_required_for': sorted(GEOMETRY_REQUIRED_COMMANDS),
            'wheel_delta_required_for': sorted(WHEEL_DELTA_REQUIRED_COMMANDS),
            'payment_page_screen_required_for': sorted(PAYMENT_PAGE_SCREEN_REQUIRED_COMMANDS),
            'target_product_name_required_for': sorted(TARGET_REQUIRED_COMMANDS),
            'purchase_success_evidence_required_for': sorted(SUCCESS_EVIDENCE_REQUIRED_COMMANDS),
            'runner_observed_store_actions': sorted(RUNNER_OBSERVED_STORE_COMMANDS),
            'captcha_text_required_for': ['submit_human_verification'],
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
        _append_agent_decision_contract_blockers(action, decision, blockers)
    if action in TARGET_REQUIRED_COMMANDS:
        expected_target = str(dispatch.get('target_product_name') or '').strip()
        command_target = str(normalized.get('target_product_name') or '').strip()
        if not command_target:
            blockers.append(f'target_product_name is required for {action}')
        elif command_target != expected_target:
            blockers.append('target_product_name does not match dispatch')
    if action in SUCCESS_EVIDENCE_REQUIRED_COMMANDS and not isinstance(normalized.get('purchase_success_evidence'), dict):
        blockers.append(f'purchase_success_evidence is required for {action}')
    if action == 'submit_human_verification':
        captcha_text = str(normalized.get('captcha_text') or decision.get('captcha_text') or '').strip()
        if not captcha_text:
            blockers.append('captcha_text is required for submit_human_verification')
        has_input = isinstance(decision.get('captcha_input_point') or decision.get('input_point') or decision.get('text_input_point'), list)
        has_confirm = isinstance(decision.get('confirm_button_point') or decision.get('confirm_point') or decision.get('submit_button_point'), list)
        if not has_input:
            blockers.append('agent_decision.captcha_input_point is required for submit_human_verification')
        if not has_confirm:
            blockers.append('agent_decision.confirm_button_point is required for submit_human_verification')
    return not blockers, blockers, normalized


def start_login_runner(dispatch: dict[str, Any], *, operator_user_id: str) -> dict[str, Any]:
    """Start the canonical background runner for QQMA login preparation."""
    if not isinstance(dispatch, dict):
        return {'started': False, 'reason': 'dispatch_not_dict'}
    source_order_id = str(dispatch.get('source_order_id') or '').strip()
    task_id = str(dispatch.get('task_id') or '').strip()
    if not source_order_id or not task_id:
        return {'started': False, 'reason': 'missing_task_id_or_order_id'}

    paths = artifact_paths(task_id)
    paths['dispatch'].parent.mkdir(parents=True, exist_ok=True)
    paths['dispatch'].write_text(json.dumps(dispatch, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')

    env = dict(os.environ)
    service_root = str(REPO_ROOT)
    env['PYTHONPATH'] = service_root + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    env[DISPATCH_OVERRIDE_ENV] = str(paths['dispatch'])
    cmd = [
        sys.executable,
        '-m',
        RUNNER_MODULE,
        '--order-id',
        source_order_id,
        '--operator-user-id',
        str(operator_user_id or ''),
    ]
    process = subprocess.Popen(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    payload = {
        'started': True,
        'pid': process.pid,
        'task_id': task_id,
        'source_order_id': source_order_id,
    }
    audit('qqma_recharge_login_runner_started', **payload)
    return payload


def write_runner_status(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def write_runner_event(path: Path, payload: dict[str, Any]) -> None:
    write_runner_status(path, payload)
