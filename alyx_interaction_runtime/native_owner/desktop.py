from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Mapping

from plugins.arsenal import arsenal_catalog_update_recording
from plugins.arsenal.arsenal_catalog_update_runner import (
    _clear_runtime_credentials,
    _credentials_for_run,
    _post_login_observation_capture,
    _run_windows_login,
    _save_catalog_capture,
    _capture_main_control_first_post_login_frame,
    active_run_id,
    artifact_paths,
    bridge_for_capture,
    recording_product_tool_result,
    run_catalog_action,
    validate_recording_product_against_current_detail,
)
from plugins.arsenal.qqma_recharge_tool_runtime import run_recharge_tool_action

CATALOG_ACTIONS = frozenset({
    "initialize", "waiting", "coordinate_click", "scroll_store",
    "category_complete", "category_unavailable", "discover_category", "recording_product",
    "logout_account", "abort_scan",
})
RECHARGE_ACTIONS = frozenset({
    "initialize", "waiting", "coordinate_click", "scroll_store", "logout_account", "abort_with_report",
})
RECHARGE_FIRST_CAPTURE_POLL_SECONDS = 60.0


def run_catalog_native_action(arguments: Mapping[str, Any]) -> dict[str, Any]:
    payload = dict(arguments)
    action = str(payload.pop("action", "")).strip()
    if action not in CATALOG_ACTIONS:
        raise ValueError(f"unsupported_catalog_native_action:{action}")
    task_id = str(payload.pop("_native_task_id", "")).strip()
    business_id = str(payload.pop("_native_business_id", "")).strip()
    run_id = str(payload.pop("_native_run_id", "")).strip()
    if not run_id or task_id != run_id or business_id != run_id:
        raise RuntimeError("catalog_native_task_identity_mismatch")
    if active_run_id() != run_id:
        raise RuntimeError("catalog_active_run_mismatch")
    paths = artifact_paths(run_id)
    page_ready = paths['page_fact'].is_file()
    if not page_ready and action != "initialize":
        raise RuntimeError("catalog_initialize_required")
    if not page_ready:
        try:
            state = json.loads(paths['native_bootstrap_state'].read_text(encoding='utf-8'))
        except FileNotFoundError:
            state = {}
        except Exception as exc:
            raise RuntimeError("catalog_native_bootstrap_state_invalid") from exc
        if state and str(state.get("run_id") or "").strip() != run_id:
            raise RuntimeError("catalog_native_bootstrap_identity_mismatch")
        login_succeeded = bool(state.get("login_succeeded"))
        if state.get("login_started") and not login_succeeded:
            raise RuntimeError("catalog_native_login_outcome_ambiguous")
        if not login_succeeded:
            username, password, server = _credentials_for_run(run_id)
            if not username or not password:
                raise RuntimeError('missing_arsenal_catalog_update_credentials')
            dispatch = json.loads(paths['dispatch'].read_text(encoding='utf-8'))
            expected_hash = str((dispatch.get('credential_resolution') or {}).get('login_account_sha256_16') or '').strip()
            actual_hash = hashlib.sha256(username.encode('utf-8')).hexdigest()[:16]
            if not expected_hash or actual_hash != expected_hash:
                raise RuntimeError('catalog_login_account_identity_mismatch')
            state = {"run_id": run_id, "login_started": True, "login_succeeded": False,
                     "updated_at": datetime.now(timezone.utc).isoformat()}
            paths['native_bootstrap_state'].parent.mkdir(parents=True, exist_ok=True)
            paths['native_bootstrap_state'].write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            login = _run_windows_login(
                username=username, password=password, target_server=server,
                timing_path=paths['timing'], wait_launch_seconds=90, wait_login_exit_seconds=180,
                agent_review_path=paths['login_agent_review'], launch_game=True,
            )
            if login.returncode != 0:
                try:
                    timing = json.loads(paths['timing'].read_bytes())
                except (OSError, ValueError):
                    timing = {}
                submitted = timing.get('submitted') if isinstance(timing, dict) else None
                if submitted is True:
                    reason = '登录已提交，未在等待期间确认进入游戏。'
                elif submitted is False:
                    reason = '初始化在提交登录前结束。'
                else:
                    reason = '初始化结束时没有可核对的登录回执。'
                _clear_runtime_credentials(run_id)
                return {
                    'ok': False, 'action': 'lifecycle_hold', 'status': 'catalog_login_not_verified',
                    'terminal': True, 'executed': True, 'run_id': run_id, 'login_submitted': submitted,
                    'reason': reason, 'recovery_hint': '结束会话，交由生命周期接口核对当前游戏状态。',
                }
            state.update(login_succeeded=True, updated_at=datetime.now(timezone.utc).isoformat())
            paths['native_bootstrap_state'].write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        dispatch = json.loads(paths['dispatch'].read_text(encoding='utf-8'))
        post_login = _capture_main_control_first_post_login_frame(dispatch, paths)
        capture = _post_login_observation_capture(post_login)
        if not (capture.get('screenshot_path') or capture.get('metadata_path')):
            raise RuntimeError('arsenal_catalog_first_capture_not_ready')
        _save_catalog_capture(paths, capture)
        _clear_runtime_credentials(run_id)
        state.update(capture_committed=True, updated_at=datetime.now(timezone.utc).isoformat())
        paths['native_bootstrap_state'].write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if action == "initialize":
        capture = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
        return {
            "ok": True, "status": "initialized", "run_id": run_id,
            "action": "initialize", "executed": True, "terminal": False,
            "_openclaw_tool_result_bridge": bridge_for_capture(capture, last_action="initialize"),
        }
    payload["run_id"] = run_id
    if action != "recording_product":
        return run_catalog_action(action, payload)
    bound = arsenal_catalog_update_recording.bind_catalog_run(payload, active_run_id=run_id)
    gate = validate_recording_product_against_current_detail(run_id, bound)
    result = gate if not gate.get("ok") or gate.get("recording_pending") else arsenal_catalog_update_recording.record_product(bound)
    result.setdefault("run_id", run_id)
    return recording_product_tool_result(result)


def run_recharge_native_action(arguments: Mapping[str, Any]) -> dict[str, Any]:
    payload = dict(arguments)
    action = str(payload.pop("action", "")).strip()
    if action not in RECHARGE_ACTIONS:
        raise ValueError(f"unsupported_recharge_native_action:{action}")
    task_id = str(payload.pop('_native_task_id', '')).strip()
    business_id = str(payload.pop('_native_business_id', '')).strip()
    order_id = str(payload.pop('_native_order_id', '')).strip()
    operator_id = str(payload.pop('_native_operator_id', '')).strip()
    initialize_required = payload.pop('_native_initialize_required', False) is True
    if not task_id or not order_id or not operator_id or business_id != order_id:
        raise RuntimeError('recharge_native_task_identity_mismatch')
    # The model cannot supply routing fields. Bind the exact claimed order
    # rather than allowing the legacy helper to choose an active order globally.
    if task_id != f'qqma-recharge-{order_id}':
        raise RuntimeError('recharge_native_task_identity_mismatch')
    if initialize_required or action == 'initialize':
        from plugins.arsenal import qqma_recharge_runner
        bootstrap = qqma_recharge_runner.artifact_paths(task_id)['event'].with_name(f'{task_id}_native_bootstrap.json')
        try:
            state = json.loads(bootstrap.read_text(encoding='utf-8'))
        except FileNotFoundError:
            state = None
        except (OSError, ValueError) as exc:
            raise RuntimeError('recharge_native_bootstrap_state_invalid') from exc
        if state is not None:
            if state.get('task_id') != task_id or state.get('order_id') != order_id:
                raise RuntimeError('recharge_native_bootstrap_identity_mismatch')
            if state.get('state') != 'started':
                raise RuntimeError('recharge_native_bootstrap_outcome_ambiguous')
        if action != 'initialize' and not (state or {}).get('first_capture_delivered'):
            return {'ok': False, 'action': action, 'executed': False, 'terminal': False,
                    'status': 'recharge_native_initialize_required', 'required_action': 'initialize',
                    'reason': '调用 initialize 获取首帧网格后再操作。'}
    if action == 'initialize':
        if os.name != 'nt':
            raise RuntimeError('qqma_recharge_requires_native_windows_runtime')
        from plugins.arsenal import arsenal_orders, qqma_recharge_dispatcher, qqma_recharge_runner_launcher
        from plugins.arsenal.qqma_recharge_tool_runtime import build_tool_result_bridge
        if state is None:
            order = arsenal_orders.get_order(order_id) or {}
            dispatch = arsenal_orders.build_qqma_recharge_dispatch(
                order, operator_id,
                skip_final_authorization_click=arsenal_orders._is_validation_recharge_order(order),
                flow_mode='qqma_intervention_recharge_flow',
            )
            if dispatch.get('task_id') != task_id or dispatch.get('source_order_id') != order_id:
                raise RuntimeError('recharge_native_task_identity_mismatch')
            bootstrap.parent.mkdir(parents=True, exist_ok=True)
            state = {'task_id': task_id, 'order_id': order_id, 'state': 'starting'}
            bootstrap.write_text(json.dumps(state), encoding='utf-8')
            info = qqma_recharge_runner_launcher.start_autonomous_login_runner(dispatch, operator_user_id=operator_id)
            if not info.get('started'):
                raise RuntimeError('recharge_native_runner_start_failed')
            state.update(state='started', pid=info.get('pid'))
            bootstrap.write_text(json.dumps(state), encoding='utf-8')
        fact, failure = qqma_recharge_dispatcher._wait_for_main_control_initial_capture(
            {'task_id': task_id, 'source_order_id': order_id}, RECHARGE_FIRST_CAPTURE_POLL_SECONDS,
        )
        images = qqma_recharge_dispatcher._main_control_initial_source_facts(fact)
        if not images:
            if failure or fact:
                return {'ok': False, 'action': action, 'terminal': True,
                        'status': 'recharge_initialization_failed', 'reason': failure or 'first_grid_unavailable'}
            return {'ok': True, 'action': action, 'terminal': False,
                    'status': 'recharge_initializing', 'required_action': 'initialize',
                    'reason': 'Windows runner 正在准备首帧。继续调用 initialize 查询。'}
        if not state.get('first_capture_delivered'):
            state['first_capture_delivered'] = True
            bootstrap.write_text(json.dumps(state), encoding='utf-8')
        grid = fact.get('visual_grid') if isinstance(fact.get('visual_grid'), dict) else {}
        result = {'ok': True, 'status': 'initialized', 'action': 'initialize', 'terminal': False,
                  'reason': 'Windows runner started; inspect the attached current grid before acting',
                  'page': {'visual_grid': {k: grid.get(k) for k in ('grid_json', 'rows', 'cols') if grid.get(k)}}}
        result['_openclaw_tool_result_bridge'] = build_tool_result_bridge(result, images)
        return result
    payload['task_id'] = task_id
    payload['source_order_id'] = order_id
    payload['operator_user_id'] = operator_id
    result = run_recharge_tool_action(action, payload)
    # The native owner and DSH terminal fence both need the canonical action
    # identity even when the compact result keeps execution data nested.
    result.setdefault('action', action)
    return result
