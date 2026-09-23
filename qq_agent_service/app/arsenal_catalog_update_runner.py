from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import arsenal_catalog, arsenal_catalog_update_recording, arsenal_orders
from qq_agent_service.app.arsenal_launch_notice_gate import prepare_preview
from qq_agent_service.app.audit_logger import audit
from qq_agent_service.app.openclaw_tool_bridge_paths import openclaw_readable_path, windows_native_path
from qq_agent_service.app.qqma_recharge_dispatcher import MAIN_CONTROL_PROMPT_MODE
from qq_agent_service.app.qqma_memory_v2.openclaw_cli import delete_session, reset_session, pin_memory_session_model
from qq_agent_service.app.qqma_recharge_main_control_rules import (
    QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE,
    QQMA_MAIN_CONTROL_SHOP_CATEGORY_START_GATE_LINE,
    canonicalize_shop_scroll_decision,
    qqma_main_control_pre_shop_rulebook_lines,
    qqma_main_control_shop_category_rulebook_lines,
)
from qq_agent_service.app.qqma_recharge_login_worker import (
    _capture_main_control_first_post_login_frame,
    _observe_current_page,
    _post_login_observation_capture,
    _run_windows_login,
    _run_windows_store_page_action,
    _visual_grid_for_screenshot,
)
from qq_agent_service.app.qqma_recharge_runner import QQAGENT_ROOT, safe_task_id, write_runner_status
from qq_agent_service.app.qqma_recharge_tool_runtime import build_tool_result_bridge
from qq_agent_service.app.qqma_desktop_action_contract import COMMON_ACTIONS, normalize_action


TASK_TYPE = 'arsenal_catalog_update_dispatch'
SCHEMA_VERSION = 'arsenal_catalog_update_task_v2'
RUN_ARTIFACT_ROOT = QQAGENT_ROOT / 'artifacts' / 'arsenal_catalog_update_runs'
ACTIVE_RUN_PATH = QQAGENT_ROOT / 'state' / 'merit' / 'arsenal_catalog_update' / 'active_run.json'
START_CLAIM_LOCK_PATH = QQAGENT_ROOT / 'state' / 'merit' / 'arsenal_catalog_update' / 'start_claim.lock'
CATALOG_CREDENTIAL_PATH = QQAGENT_ROOT / 'state' / 'merit' / 'arsenal_catalog_update' / 'credentials.json'
RUNTIME_CREDENTIAL_ROOT = QQAGENT_ROOT / 'state' / 'merit' / 'arsenal_catalog_update' / 'runtime_credentials'
FORCED_START_REQUEST_ROOT = QQAGENT_ROOT / 'state' / 'merit' / 'arsenal_catalog_update' / 'forced_start_requests'
FORCED_START_CONSUMED_ROOT = QQAGENT_ROOT / 'state' / 'merit' / 'arsenal_catalog_update' / 'forced_start_consumed'
MAINTENANCE_PAUSE_PATH = QQAGENT_ROOT / 'state' / 'merit' / 'arsenal_catalog_update' / 'maintenance_pause.json'
TARGET_CATEGORIES = ('hot', 'discount', 'tank', 'container')
TARGET_CATEGORY_LABELS = ('当红爆款', '优惠', '坦克', '集装箱')
TARGET_CATEGORY_LABEL_BY_KEY = dict(zip(TARGET_CATEGORIES, TARGET_CATEGORY_LABELS))
TARGET_CATEGORY_KEY_BY_LABEL = dict(zip(TARGET_CATEGORY_LABELS, TARGET_CATEGORIES))
DEFAULT_OPERATOR_USER_ID = '534612161'
DEFAULT_SERVER = 'asia'
LAUNCH_NOTICE_TARGET_GROUP_IDS = ('111840729', '1051881741', '572532390')
# Stable versioned direct QQManagerAgent main-control lane; reset before each run.
# The legacy unversioned key is permanently retained because its archive is too large to delete.
CATALOG_SESSION_KEY_PREFIX = 'agent:qqmanageragent:arsenal-catalog-update-v2'
CATALOG_MODEL_ID = 'openai/gpt-5.6-terra'
CATALOG_THINKING_LEVEL = 'medium'
CATALOG_SESSION_SUBMIT_TIMEOUT_SECONDS = 12
CATALOG_SESSION_PERSISTENT_UNAVAILABLE_RETRY_COUNT = 2
CATALOG_SESSION_PERSISTENT_UNAVAILABLE_RETRY_DELAY_SECONDS = 1.0
GRID_JSON_VISIBILITY_RETRY_COUNT = 4
GRID_JSON_VISIBILITY_RETRY_DELAY_SECONDS = 0.15
# The canonical shop layout is a 16x24 QQMA grid.  The fixed left rail occupies
# columns C01-C03; product cards begin at C04.  Keep this geometry backend-owned
# so a same-frame rail cell cannot be misrouted as a product-card click.
SHOP_CATEGORY_RAIL_GRID_COLUMNS = frozenset({1, 2, 3})
# These hot-category bundles are contractual detail checks, not ordinary exact-match skips.
HOT_REQUIRED_DETAIL_PRODUCTS = frozenset({'优选礼包', '独家特供', '必备礼包'})
NEXT_CANONICAL_CATEGORY_TITLE = {'hot': '优惠', 'discount': '坦克', 'tank': '集装箱', 'container': '涂装'}


def utc_run_id(now: float | None = None) -> str:
    stamp = datetime.fromtimestamp(now or time.time(), timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    return f'arsenal-catalog-update-{stamp}'


def artifact_paths(run_id: str) -> dict[str, Path]:
    safe = safe_task_id(run_id)
    task_root = RUN_ARTIFACT_ROOT / safe
    return {
        'task_root': task_root,
        'runner_host_dir': task_root / 'windows_runner_host',
        'runner_host_request': task_root / 'windows_runner_host' / 'request.json',
        'runner_host_response': task_root / 'windows_runner_host' / 'response.json',
        'runner_host_status': task_root / 'windows_runner_host' / 'status.json',
        'runner_host_stdout': task_root / 'windows_runner_host' / 'stdout.log',
        'runner_host_stderr': task_root / 'windows_runner_host' / 'stderr.log',
        'dispatch': task_root / 'dispatch.json',
        'timing': task_root / 'login_timing.json',
        'status': task_root / 'runner_status.json',
        'event': task_root / 'runner_event.json',
        'command': task_root / 'arsenal_catalog_command.json',
        'store_action_result': task_root / 'store_action_result.json',
        'command_history': task_root / 'command_history',
        'login_agent_review': task_root / 'login_agent_review.json',
        'page_fact': task_root / 'page_fact.json',
        'last_product_detail_capture': task_root / 'last_product_detail_capture.json',
        'flow_state': task_root / 'flow_state.json',
        'intervention_report': task_root / 'intervention_report.json',
        'store_scans': task_root / 'store_scans',
        'scan_state': task_root / 'scan_state.json',
        'final_apply': task_root / 'final_apply.json',
        'launch_notice': task_root / 'launch_notice.txt',
        'launch_notice_delivery': task_root / 'launch_notice_delivery.json',
    }


def build_dispatch(
    *,
    run_id: str,
    email: str,
    password: str,
    operator_user_id: str = DEFAULT_OPERATOR_USER_ID,
    server: str = DEFAULT_SERVER,
) -> dict[str, Any]:
    server_value = str(server or DEFAULT_SERVER).strip().lower() or DEFAULT_SERVER
    email_value = str(email or '').strip()
    account_hash = hashlib.sha256(email_value.encode('utf-8')).hexdigest()[:16] if email_value else ''
    return {
        'schema_version': SCHEMA_VERSION,
        'task_type': TASK_TYPE,
        'run_id': str(run_id),
        'task_id': str(run_id),
        'user_id': str(operator_user_id or ''),
        'operator_user_id': str(operator_user_id or ''),
        'account_label': f"{server_value.upper()} / catalog_update",
        'credential_resolution': {
            'owner': 'catalog_update_runner_encrypted',
            'credential_source': 'runtime_credentials_or_stored_catalog_credentials',
            'login_account_sha256_16': account_hash,
        },
        'username_secret_ref': f'arsenal_catalog_update:{run_id}:login_account',
        'password_secret_ref': f'arsenal_catalog_update:{run_id}:password',
        'wotb_account': {
            'server': server_value,
            'login_account_present': bool(email_value),
            'account_passwords_present': bool(str(password or '').strip()),
        },
        'catalog_update': {
            'run_id': str(run_id),
            'target_categories': list(TARGET_CATEGORIES),
            'target_category_labels': list(TARGET_CATEGORY_LABELS),
            'action_tool': 'arsenal_catalog_action',
            'recording_action': 'arsenal_catalog_action:recording_product',
            'updater': 'arsenal_catalog_update_recording.apply_recorded_run',
        },
    }


def _reset_paths(paths: dict[str, Path]) -> None:
    root = paths['task_root']
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _runtime_credential_path(run_id: str) -> Path:
    return RUNTIME_CREDENTIAL_ROOT / f'{safe_task_id(run_id)}.json'


def _write_runtime_credentials(run_id: str, *, email: str, password: str, server: str) -> None:
    payload = {
        'schema_version': 1,
        'run_id': str(run_id or '').strip(),
        'server': str(server or DEFAULT_SERVER).strip().lower() or DEFAULT_SERVER,
        'email_ciphertext': arsenal_orders.encrypt_secret(str(email or '').strip()),
        'password_ciphertext': arsenal_orders.encrypt_secret(str(password or '').strip()),
        'created_at': datetime.now(timezone.utc).isoformat(),
    }
    path = _runtime_credential_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f'{path.suffix}.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    try:
        temporary.chmod(0o600)
    except OSError:
        pass
    temporary.replace(path)


def _pop_runtime_credentials(run_id: str) -> tuple[str, str, str]:
    path = _runtime_credential_path(run_id)
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return '', '', ''
    except Exception:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return '', '', ''
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    if not isinstance(payload, dict) or str(payload.get('run_id') or '').strip() != str(run_id or '').strip():
        return '', '', ''
    email = arsenal_orders.decrypt_secret(str(payload.get('email_ciphertext') or '')).strip()
    password = arsenal_orders.decrypt_secret(str(payload.get('password_ciphertext') or '')).strip()
    server = str(payload.get('server') or DEFAULT_SERVER).strip().lower() or DEFAULT_SERVER
    return email, password, server


def _credentials_for_run(run_id: str, *, server: str = DEFAULT_SERVER) -> tuple[str, str, str]:
    runtime_email, runtime_password, runtime_server = _pop_runtime_credentials(run_id) if run_id else ('', '', '')
    if runtime_email and runtime_password:
        return runtime_email, runtime_password, runtime_server
    stored_email, stored_password = load_catalog_update_credentials()
    server_value = str(server or DEFAULT_SERVER).strip().lower() or DEFAULT_SERVER
    return stored_email, stored_password, server_value


def _start_claim_lock():
    """Serialize catalog-run creation across scheduler and manual entrypoints."""
    START_CLAIM_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    handle = START_CLAIM_LOCK_PATH.open("a+", encoding="utf-8")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def catalog_update_maintenance_pause() -> dict[str, Any]:
    try:
        payload = json.loads(MAINTENANCE_PAUSE_PATH.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except Exception as exc:
        return {'paused': True, 'reason': f'invalid_maintenance_pause:{exc.__class__.__name__}'}
    if not isinstance(payload, dict):
        return {'paused': True, 'reason': 'invalid_maintenance_pause'}
    if payload.get('paused') is False:
        return {}
    expires_at = float(payload.get('expires_at_epoch') or 0)
    if expires_at and expires_at < time.time():
        return {}
    reason = str(payload.get('reason') or 'catalog_update_maintenance_paused')[:200]
    return {'paused': True, 'reason': reason, 'expires_at_epoch': expires_at or None}


def store_catalog_update_credentials(email: str, password: str) -> dict[str, Any]:
    email_value = str(email or '').strip()
    password_value = str(password or '').strip()
    if not email_value or not password_value:
        return {'stored': False, 'reason': 'empty_credentials'}
    payload = {
        'version': 1,
        'email_ciphertext': arsenal_orders.encrypt_secret(email_value),
        'password_ciphertext': arsenal_orders.encrypt_secret(password_value),
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }
    path = CATALOG_CREDENTIAL_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f'{path.suffix}.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    try:
        temporary.chmod(0o600)
    except OSError:
        pass
    temporary.replace(path)
    return {'stored': True, 'path': str(path)}


def load_catalog_update_credentials() -> tuple[str, str]:
    try:
        payload = json.loads(CATALOG_CREDENTIAL_PATH.read_text(encoding='utf-8'))
        email = arsenal_orders.decrypt_secret(str(payload.get('email_ciphertext') or '')).strip()
        password = arsenal_orders.decrypt_secret(str(payload.get('password_ciphertext') or '')).strip()
    except Exception as exc:
        audit('arsenal_catalog_update_credentials_unavailable', reason=exc.__class__.__name__)
        return '', ''
    if not email or not password:
        return '', ''
    return email, password


def resolve_catalog_update_credentials(
    *,
    email: str | None = None,
    password: str | None = None,
) -> tuple[str, str]:
    if email is not None or password is not None:
        if email is None or password is None:
            return '', ''
        return str(email).strip(), str(password).strip()
    return load_catalog_update_credentials()


def issue_forced_start_request(run_id: str, *, ttl_seconds: int = 120) -> dict[str, Any]:
    requested_run_id = str(run_id or '').strip()
    if not requested_run_id:
        raise ValueError('missing_run_id')
    nonce = uuid.uuid4().hex
    now = time.time()
    request_path = FORCED_START_REQUEST_ROOT / f'{nonce}.json'
    _write_json(request_path, {
        'schema_version': 1,
        'action': 'start_arsenal_catalog_update',
        'nonce': nonce,
        'run_id': requested_run_id,
        'requested_at': datetime.now(timezone.utc).isoformat(),
        'expires_at_epoch': now + max(30, min(600, int(ttl_seconds))),
    })
    return {'nonce': nonce, 'run_id': requested_run_id, 'request_path': str(request_path)}


def start_catalog_update_from_forced_request(
    *,
    nonce: str,
    run_id: str,
    wait_launch_seconds: int = 90,
) -> dict[str, Any]:
    request_nonce = str(nonce or '').strip().lower()
    requested_run_id = str(run_id or '').strip()
    if not re.fullmatch(r'[0-9a-f]{32}', request_nonce):
        raise ValueError('invalid_forced_start_nonce')
    request_path = FORCED_START_REQUEST_ROOT / f'{request_nonce}.json'
    try:
        request = json.loads(request_path.read_text(encoding='utf-8'))
    except FileNotFoundError as exc:
        raise ValueError('forced_start_request_not_found') from exc
    except Exception as exc:
        raise ValueError('invalid_forced_start_request') from exc
    if not isinstance(request, dict):
        raise ValueError('invalid_forced_start_request')
    if (
        int(request.get('schema_version') or 0) != 1
        or str(request.get('action') or '') != 'start_arsenal_catalog_update'
        or str(request.get('nonce') or '').strip().lower() != request_nonce
        or str(request.get('run_id') or '').strip() != requested_run_id
    ):
        raise ValueError('forced_start_request_mismatch')
    if float(request.get('expires_at_epoch') or 0) < time.time():
        raise ValueError('forced_start_request_expired')
    result = start_catalog_update(
        run_id=requested_run_id,
        wait_launch_seconds=max(1, min(300, int(wait_launch_seconds))),
    )
    if not bool(result.get('started')):
        return {**result, 'forced_start_nonce': request_nonce, 'forced_start_request_consumed': False}
    FORCED_START_CONSUMED_ROOT.mkdir(parents=True, exist_ok=True)
    consumed_path = FORCED_START_CONSUMED_ROOT / request_path.name
    try:
        request_path.replace(consumed_path)
    except FileNotFoundError:
        return {**result, 'forced_start_nonce': request_nonce, 'forced_start_request_consumed': False}
    return {**result, 'forced_start_nonce': request_nonce, 'forced_start_request_consumed': True}


def _active_run_payload(run_id: str, paths: dict[str, Path]) -> dict[str, Any]:
    return {
        'run_id': run_id,
        'task_type': TASK_TYPE,
        'artifact_root': str(paths['task_root']),
        'dispatch_path': str(paths['dispatch']),
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }


def set_active_run(run_id: str, paths: dict[str, Path]) -> None:
    _write_json(ACTIVE_RUN_PATH, _active_run_payload(run_id, paths))


def clear_active_run(run_id: str) -> None:
    current = active_run_id()
    if current and current != str(run_id or '').strip():
        return
    try:
        ACTIVE_RUN_PATH.unlink()
    except FileNotFoundError:
        pass


def active_run_id() -> str:
    try:
        payload = json.loads(ACTIVE_RUN_PATH.read_text(encoding='utf-8'))
    except Exception:
        return ''
    if not isinstance(payload, dict):
        return ''
    return str(payload.get('run_id') or '').strip()


def catalog_run_finalized(run_id: str) -> bool:
    requested_run_id = str(run_id or '').strip()
    if not requested_run_id:
        return False
    final_apply_path = artifact_paths(requested_run_id)['final_apply']
    try:
        payload = json.loads(final_apply_path.read_text(encoding='utf-8'))
    except Exception:
        return False
    return isinstance(payload, dict) and payload.get('ok') is not False


def _source_fact(path: str, *, source: str, role: str) -> dict[str, Any]:
    path = openclaw_readable_path(path)
    name = Path(path).name
    return {
        'type': 'qq_chat_image_path',
        'path': path,
        'name': name,
        'mimeType': 'image/png',
        'mime_type': 'image/png',
        'source': source,
        'image_context': 'current_user_message',
        'role': role,
    }


def source_facts_for_capture(capture: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    native_screenshot_path = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not native_screenshot_path:
        return [], {}
    visual_grid = capture.get('visual_grid') if isinstance(capture.get('visual_grid'), dict) else {}
    if not visual_grid.get('ok'):
        visual_grid = _visual_grid_for_screenshot(native_screenshot_path)
        if isinstance(visual_grid, dict) and visual_grid.get('ok'):
            capture['visual_grid'] = visual_grid
    facts = [
        _source_fact(native_screenshot_path, source='arsenal_catalog_update_raw_screenshot', role='visual_judgment'),
    ]
    overlay = str(visual_grid.get('overlay_image') or '').strip() if isinstance(visual_grid, dict) else ''
    if overlay:
        facts.append(_source_fact(overlay, source='arsenal_catalog_update_grid_overlay', role='grid_cell_selection'))
    return facts, visual_grid if isinstance(visual_grid, dict) else {}


def _grid_image_facts(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in facts if str(item.get('role') or '') == 'grid_cell_selection']


def _scan_progress_payload(state: dict[str, Any] | None, *, last_action: str = '', source_category: str = '') -> dict[str, Any]:
    if not isinstance(state, dict):
        return {}
    completed = []
    for item in state.get('completed_categories') or []:
        key = _category_key(str(item))
        if key in TARGET_CATEGORIES and key not in completed:
            completed.append(key)
    next_category = next((key for key in TARGET_CATEGORIES if key not in set(completed)), '')
    current_category = _category_key(str(state.get('current_category') or ''))
    source_key = _category_key(source_category)
    observed_existing = [
        {'sku': str(item.get('sku') or '').strip(), 'category': _category_key(str(item.get('category') or '')), 'observed_source_category': _category_key(str(item.get('observed_source_category') or item.get('category') or '')), 'name': str(item.get('name') or '').strip(), 'usd_price': item.get('usd_price')}
        for item in (state.get('observed_existing_products') or []) if isinstance(item, dict) and str(item.get('sku') or '').strip()
    ]
    return {'current_category': current_category, 'current_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(current_category, current_category), 'completed_categories': completed, 'completed_category_labels': [TARGET_CATEGORY_LABEL_BY_KEY.get(key, key) for key in completed], 'observed_existing_products': observed_existing[-12:], 'required_recovery_action': str(state.get('required_recovery_action') or ''), 'next_target_category': next_category, 'next_target_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(next_category, next_category), 'last_action': str(last_action or ''), 'last_completed_category': source_key if str(last_action or '') == 'category_complete' else '', 'last_completed_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(source_key, source_key) if str(last_action or '') == 'category_complete' else ''}


_TURN_VISUAL_CONTRACT = (
    'After every tool result, the next action MUST use only the newest type=image grid screenshot in that same result as visual evidence. '
    'First reclassify the current page from that frame, then choose a control that is actually visible in that frame. '
    'Never carry forward an expected next page, historical screenshot, remembered coordinate, or plan-only continuation. '
    'If the action leaves the page unchanged, treat the newest frame as authoritative and re-judge; never assume success.'
)


def _bridge_tool_guidance(scan_progress: dict[str, Any]) -> str:
    guidance = (
        _TURN_VISUAL_CONTRACT + ' The grid overlay is the only visual frame. For coordinate_click, provide only a same-frame grid_cell; the backend binds the latest capture/grid. '
        + QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE + ' '
        + QQMA_MAIN_CONTROL_SHOP_CATEGORY_START_GATE_LINE + ' '
        'Only scan product cards inside the current target category: 当红爆款 / 优惠 / 坦克 / 集装箱. '
        'category_complete with boundary_status=end_of_results is allowed only when backend confirms the next canonical title in the newest screenshot (hot→优惠, discount→坦克, tank→集装箱, container→涂装); product names never count. Large heading required; do not open product details. '
    )
    if scan_progress.get('required_recovery_action') == 'page_exit':
        guidance += ' Recovery gate is active: call exactly one same-frame coordinate_click using only its grid_cell; every other action is blocked.'
    if scan_progress.get('last_action') == 'category_complete':
        completed_label = str(scan_progress.get('last_completed_category_label') or '').strip()
        next_label = str(scan_progress.get('next_target_category_label') or '').strip()
        if next_label:
            guidance += (
                f' Last result already marked {completed_label} complete; do not call category_complete for {completed_label} again. '
                f'Next action: reclassify the returned frame. If {next_label} is already orange-selected and its central title is visible, continue scanning it without another rail click; otherwise use coordinate_click with the current-frame category grid_cell for {next_label}.'
            )
        else:
            guidance += (
                f' Last result already marked {completed_label} complete and all target categories are complete; '
                'if the current frame is a lobby/room with a visible back arrow, use coordinate_click with its same-frame grid_cell (page exit); on a product detail, click the visible X using coordinate_click plus that same-frame grid_cell; never emit a legacy page-exit action. if it is garage, call logout_account; only verified login_page is terminal.'
            )
    if scan_progress.get('last_action') == 'logout_account' and not scan_progress.get('next_target_category'):
        guidance += (
            ' Last logout_account did not reach a verified login_page. '
            'If the current screenshot is still garage/lobby, call logout_account again; '
            'do not output terminal report until the tool returns terminal=true.'
        )
    if scan_progress.get('observed_existing_products'):
        guidance += (
            ' observed_existing_products lists catalog products already marked observed in this run, including cross-category same name/USD matches; '
            'do not call product_card for the same name/USD again on the unchanged screen.'
        )
    return guidance


def _logout_capture_verified(capture: dict[str, Any]) -> bool:
    if not isinstance(capture, dict):
        return False
    return str(capture.get('page_type') or '').strip() == 'login_page'


def _capture_after_runner_action(
    paths: dict[str, Path],
    *,
    action: str,
) -> dict[str, Any]:
    """Wait for the completed action to settle, then capture its tool-result frame."""
    capture = _observe_current_page(paths)
    capture['capture_source'] = 'runner_post_action'
    capture['source_action'] = str(action or '')
    return capture


def bridge_for_capture(capture: dict[str, Any], *, state: dict[str, Any] | None = None, last_action: str = '', source_category: str = '') -> dict[str, Any]:
    facts, visual_grid = source_facts_for_capture(capture)
    scan_progress = _scan_progress_payload(state, last_action=last_action, source_category=source_category)
    compact_visual_grid = {
        key: visual_grid.get(key)
        for key in ('ok', 'grid_json', 'rows', 'cols', 'blockers')
        if key in visual_grid and visual_grid.get(key) not in ('', None, [], {})
    }
    if compact_visual_grid.get('grid_json'):
        compact_visual_grid['grid_json'] = windows_native_path(compact_visual_grid['grid_json'])
    images = [
        {'path': item['path'], 'mimeType': item['mimeType'], 'role': item['role'], 'label': item['role']}
        for item in _grid_image_facts(facts)
    ]
    return build_tool_result_bridge(
        {
            'ok': True,
            'page': {
                'capture': {
                    'page_type': str(capture.get('page_type') or 'waiting_for_judgment'),
                    'visual_grid': compact_visual_grid,
                },
            },
            'decision': {
                'tool_guidance': _bridge_tool_guidance(scan_progress),
                'scan_progress': scan_progress,
            },
        },
        images,
    )


def dispatch_message(dispatch: dict[str, Any], capture: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    facts, visual_grid = source_facts_for_capture(capture)
    grid_json = windows_native_path(visual_grid.get('grid_json')) if isinstance(visual_grid, dict) else ''
    overlay = str(visual_grid.get('overlay_image') or '').strip() if isinstance(visual_grid, dict) else ''
    lines = [
        '【QQMA arsenal catalog update task v2】',
        '1) One QQMA turn: call arsenal_catalog_action until terminal=true; do not wait for an outer owner or resume in another turn.',
        '2) Use only the newest returned image/grid for page classification and same-frame grid_cell choices; never reuse an older frame.',
        '3) Classify the newest frame first. A task/news/product/push popup must be resolved before any shop action: if its offer price visibly contains the literal $ character, open/record that USD offer and then use coordinate_click on the newest-frame visible X; otherwise use coordinate_click on that visible X immediately. Until the popup is closed, never click or scroll the page behind it. From garage/lobby click only the currently visible shop cart; scan hot -> discount -> tank -> container. Switch only via the newest-frame visible left-rail target control, then reclassify and verify the central category title plus orange-highlighted current section. ' + QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE + ' Until verified, never scroll products or click cards; exit/reacquire if wrong section or resource page.',
        '4) Before each scroll/category action, use newest screenshot to confirm rail and visible central title; this is model judgment. Scan with scroll_store wheel_delta=-1800. Only the next canonical centered large heading (hot→优惠, discount→坦克, tank→集装箱, container→涂装) permits category_complete; 黄金选择 is not a boundary. Missing evidence means scroll_store.',
        '5) Inspect cards before scroll. Layout: title above content/price; only below-title status belongs to that title; price above belongs to the previous card. Complete = title plus own below-title status visible. Bottom-clipped/occluded => scroll_store; not uncertain currency, never open. Detail only for: (1) complete below-title $ card not recorded/exact ordinary match; (2) complete below-title area has no clear $/gold/free/non-cash; (3) unresolved family/multiple-spec ambiguity without clear non-cash. Else skip/mark observed. Mandatory refresh: after completeness and own below-title $ confirmation, hot 优选礼包/独家特供/必备礼包 each open+record once/run even on exact match; never override completeness, attribution, or non-cash exclusion.',
        '6) QQMA submits one complete recording schema from the detail page: ordinary uses title+USD with optional contents/labels/time; all_visible uses product_title="xx系列", empty parent price, and complete family_members; paged_next uses complete family_members. Never enter payment.',
        '7) After all categories apply, exit to the shop/garage as needed, then perform verified logout. Only terminal=true ends the turn; report exactly NO_REPLY.',
        f'run_id: {dispatch.get("run_id")}',
        f'target_categories: {", ".join(TARGET_CATEGORY_LABELS)}',
        f'first_grid_image: {overlay}',
        'coordinate_click uses the latest capture grid bound by the backend; never provide a grid path.',
    ]
    known_rows = arsenal_catalog_update_recording.known_product_summary(categories=TARGET_CATEGORIES)
    if known_rows:
        lines.append('Reference known USD products (exact category+title+USD may be marked observed; never use this to suppress family/ambiguous/partial/mismatched detail):')
        lines.extend(
            f"- {item.get('category')} | {item.get('name')} | ${float(item.get('usd_price')):.2f}"
            for item in known_rows
            if isinstance(item, dict) and item.get('name') and item.get('usd_price') is not None
        )
    return '\n'.join(lines) + '\n', _grid_image_facts(facts)


def submit_catalog_session(dispatch: dict[str, Any], capture: dict[str, Any], *, timeout_seconds: int = 12) -> dict[str, Any]:
    from qq_agent_service.app import model_backend

    run_id = str(dispatch.get('run_id') or '').strip()
    content, facts = dispatch_message(dispatch, capture)
    session_key = CATALOG_SESSION_KEY_PREFIX
    # Reset alone can retain historical turns; this daily lane must begin from
    # a genuinely empty fixed-key session before model pinning and submission.
    delete_session(session_key, agent_id='qqmanageragent')
    reset_session(session_key, agent_id='qqmanageragent')
    pin_memory_session_model(session_key, CATALOG_MODEL_ID, thinking_level=CATALOG_THINKING_LEVEL)
    payload = {
        'task_type': TASK_TYPE,
        'run_id': run_id,
        'recharge_prompt_mode': MAIN_CONTROL_PROMPT_MODE,
        'model': CATALOG_MODEL_ID,
        'content': content,
        'raw_content': content,
        'current_user_message': content,
        'persistent_submit_only': True,
        'persistent_session_key': session_key,
        'disable_route_polling': True,
        'source_facts': facts,
        'user': {'user_id': str(dispatch.get('operator_user_id') or '')},
        'current_speaker': {'user_id': str(dispatch.get('operator_user_id') or '')},
    }
    result = model_backend.generate_reply(payload, timeout_seconds=timeout_seconds)
    reason = str(result.get('reason') or '')
    run_id_for_turn = str(result.get('run_id') or '')
    submitted = bool(run_id_for_turn or reason == 'submitted_to_qqma_session' or (result.get('reply_suppressed') and reason != 'persistent_unavailable'))
    if reason == 'persistent_unavailable':
        submitted = False
    return {
        'submitted': submitted,
        'session_key': str(result.get('session_key') or session_key),
        'run_id': str(result.get('run_id') or ''),
        'reason': str(result.get('reason') or ''),
    }


def resume_catalog_session(run_id: str, *, timeout_seconds: int = 12) -> dict[str, Any]:
    """Reject second-turn continuation; a catalog run lives in one QQMA turn."""
    requested_run_id = str(run_id or '').strip()
    if not requested_run_id:
        raise ValueError('missing_run_id')
    return {
        'submitted': False,
        'run_id': requested_run_id,
        'session_key': CATALOG_SESSION_KEY_PREFIX,
        'reason': 'catalog_single_turn_only',
    }


def _bootstrap_failure(paths: dict[str, Path], run_id: str, *, stage: str, exc: Exception, login_succeeded: bool) -> dict[str, Any]:
    """Persist bootstrap failures and release only this run's active lock."""
    logout: dict[str, Any] = {'attempted': False, 'verified': False}
    if login_succeeded:
        logout['attempted'] = True
        try:
            command = _command_for_action('logout_account', {'reason': 'bootstrap_failure_cleanup'})
            _write_json(paths['command'], command)
            proc = _run_windows_store_page_action(paths, paths['command'])
            capture = _capture_after_runner_action(paths, action='logout_account')
            _write_json(paths['page_fact'], capture)
            logout.update(returncode=int(proc.returncode), verified=bool(proc.returncode == 0 and _logout_capture_verified(capture)))
        except Exception as logout_exc:
            logout['error'] = f'{logout_exc.__class__.__name__}: {str(logout_exc)[:240]}'
    status = {
        'run_id': run_id, 'task_type': TASK_TYPE, 'started': False, 'submitted': False,
        'terminal': True, 'reason': 'catalog_runner_bootstrap_failed', 'stage': stage,
        'error_type': exc.__class__.__name__, 'error_message': str(exc)[:240],
        'verified_logout': logout, 'updated_at': datetime.now(timezone.utc).isoformat(),
    }
    write_runner_status(paths['status'], status)
    clear_active_run(run_id)
    audit('arsenal_catalog_update_runner_bootstrap_failed', run_id=run_id, stage=stage,
          error_type=exc.__class__.__name__, verified_logout=bool(logout.get('verified')))
    return {'started': False, 'run_id': run_id, 'task_id': run_id, 'submitted': False,
            'reason': status['reason'], 'stage': stage}


def run_login_and_submit(dispatch: dict[str, Any], *, wait_launch_seconds: int = 90) -> dict[str, Any]:
    run_id = str(dispatch.get('run_id') or '').strip()
    paths = artifact_paths(run_id)
    paths['task_root'].mkdir(parents=True, exist_ok=True)
    try:
        account = dispatch.get('wotb_account') if isinstance(dispatch.get('wotb_account'), dict) else {}
        server_hint = str(account.get('server') or DEFAULT_SERVER).strip().lower() or DEFAULT_SERVER
        username, password, server = _credentials_for_run(run_id, server=server_hint)
        safe_dispatch = build_dispatch(run_id=run_id, email=username, password=password,
            operator_user_id=str(dispatch.get('operator_user_id') or dispatch.get('user_id') or DEFAULT_OPERATOR_USER_ID), server=server)
        _write_json(paths['dispatch'], safe_dispatch)
        set_active_run(run_id, paths)
    except Exception as exc:
        return _bootstrap_failure(paths, run_id, stage='bootstrap', exc=exc, login_succeeded=False)
    if not username or not password:
        return _bootstrap_failure(paths, run_id, stage='credentials', exc=RuntimeError('missing_arsenal_catalog_update_credentials'), login_succeeded=False)
    try:
        login = _run_windows_login(username=username, password=password, target_server=server,
            timing_path=paths['timing'], wait_launch_seconds=wait_launch_seconds,
            agent_review_path=paths['login_agent_review'], launch_game=True)
    except Exception as exc:
        return _bootstrap_failure(paths, run_id, stage='login', exc=exc, login_succeeded=False)
    if login.returncode != 0:
        status = {'run_id': run_id, 'task_type': TASK_TYPE, 'login_returncode': int(login.returncode),
            'login_stdout_tail': login.stdout[-1000:], 'login_stderr_tail': login.stderr[-1000:],
            'first_capture_ready': False, 'submitted': False, 'reason': 'login_failed',
            'updated_at': datetime.now(timezone.utc).isoformat()}
        write_runner_status(paths['status'], status)
        clear_active_run(run_id)
        audit('arsenal_catalog_update_runner_login_failed', run_id=run_id, login_returncode=int(login.returncode))
        return {'started': True, 'run_id': run_id, 'task_id': run_id, 'login_returncode': int(login.returncode), 'submitted': False, 'reason': 'login_failed'}
    try:
        post_login = _capture_main_control_first_post_login_frame(safe_dispatch, paths)
        capture = _post_login_observation_capture(post_login) or _observe_current_page(paths)
        _write_json(paths['page_fact'], capture)
        status = {'run_id': run_id, 'task_type': TASK_TYPE, 'login_returncode': int(login.returncode),
            'login_stdout_tail': login.stdout[-1000:], 'login_stderr_tail': login.stderr[-1000:],
            'first_capture_ready': bool(capture.get('screenshot_path') or capture.get('metadata_path')),
            'main_control_first_capture': post_login, 'updated_at': datetime.now(timezone.utc).isoformat()}
        if not status['first_capture_ready']:
            status.update(submitted=False, reason='first_capture_not_ready', terminal=True)
            write_runner_status(paths['status'], status)
            clear_active_run(run_id)
            audit('arsenal_catalog_update_runner_capture_missing', run_id=run_id)
            return {'started': True, 'run_id': run_id, 'task_id': run_id,
                    'login_returncode': int(login.returncode), 'submitted': False,
                    'reason': 'first_capture_not_ready'}
        submit = submit_catalog_session(safe_dispatch, capture)
        status['session'] = submit
        status['submitted'] = bool(submit.get('submitted'))
        write_runner_status(paths['status'], status)
        audit('arsenal_catalog_update_runner_submitted', run_id=run_id, submitted=status['submitted'], reason=str(submit.get('reason') or ''))
        if not status['submitted']:
            clear_active_run(run_id)
        return {'started': True, 'run_id': run_id, 'task_id': run_id, 'login_returncode': int(login.returncode), 'submitted': status['submitted'], 'session': submit}
    except Exception as exc:
        return _bootstrap_failure(paths, run_id, stage='session_bootstrap', exc=exc, login_succeeded=True)

def _start_catalog_update_unclaimed(
    *,
    run_id: str | None = None,
    operator_user_id: str = DEFAULT_OPERATOR_USER_ID,
    server: str = DEFAULT_SERVER,
    email: str | None = None,
    password: str | None = None,
    wait_launch_seconds: int = 90,
) -> dict[str, Any]:
    pause = catalog_update_maintenance_pause()
    if pause.get('paused'):
        return {'started': False, 'reason': 'catalog_update_maintenance_paused', 'pause': pause}
    email_value, password_value = resolve_catalog_update_credentials(email=email, password=password)
    if not email_value or not password_value:
        return {'started': False, 'reason': 'missing_arsenal_catalog_update_credentials'}
    current_run_id = active_run_id()
    if current_run_id:
        return {'started': False, 'reason': 'active_catalog_update_exists', 'active_run_id': current_run_id}
    update_run_id = run_id or utc_run_id()
    dispatch = build_dispatch(
        run_id=update_run_id,
        email=email_value,
        password=password_value,
        operator_user_id=operator_user_id,
        server=server,
    )
    paths = artifact_paths(update_run_id)
    _reset_paths(paths)
    _write_json(paths['dispatch'], dispatch)
    _write_runtime_credentials(update_run_id, email=email_value, password=password_value, server=server)

    safe = safe_task_id(update_run_id)
    stdout_path = paths['task_root'] / f'{safe}_runner_stdout.log'
    stderr_path = paths['task_root'] / f'{safe}_runner_stderr.log'
    env = os.environ.copy()
    env['PYTHONPATH'] = str(QQAGENT_ROOT)
    cmd = [
        sys.executable,
        'qq_agent_service/app/arsenal_catalog_update_runner.py',
        '--dispatch',
        str(paths['dispatch']),
        '--wait-launch-seconds',
        str(int(wait_launch_seconds)),
    ]
    # Claim ownership before spawning. The child may fail and clear this exact
    # marker before Popen returns; never recreate it after the child can run.
    set_active_run(update_run_id, paths)
    try:
        with stdout_path.open('wb') as stdout_file, stderr_path.open('wb') as stderr_file:
            proc = subprocess.Popen(
                cmd,
                cwd=str(QQAGENT_ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                start_new_session=True,
            )
    except Exception as exc:
        clear_active_run(update_run_id)
        status = {
            'run_id': update_run_id, 'task_type': TASK_TYPE, 'started': False,
            'submitted': False, 'terminal': True, 'reason': 'catalog_runner_spawn_failed',
            'error_type': exc.__class__.__name__, 'error_message': str(exc)[:240],
            'updated_at': datetime.now(timezone.utc).isoformat(),
        }
        write_runner_status(paths['status'], status)
        audit('arsenal_catalog_update_runner_spawn_failed', run_id=update_run_id, error_type=exc.__class__.__name__)
        return {'started': False, 'run_id': update_run_id, 'task_id': update_run_id,
                'submitted': False, 'reason': 'catalog_runner_spawn_failed'}
    audit('arsenal_catalog_update_runner_started', run_id=update_run_id, pid=proc.pid)
    return {
        'started': True,
        'run_id': update_run_id,
        'task_id': update_run_id,
        'pid': proc.pid,
        'mode': 'arsenal_catalog_update_runner',
        'dispatch_path': str(paths['dispatch']),
        'stdout_path': str(stdout_path),
        'stderr_path': str(stderr_path),
    }


def start_catalog_update(
    *,
    run_id: str | None = None,
    operator_user_id: str = DEFAULT_OPERATOR_USER_ID,
    server: str = DEFAULT_SERVER,
    email: str | None = None,
    password: str | None = None,
    wait_launch_seconds: int = 90,
) -> dict[str, Any]:
    with _start_claim_lock():
        return _start_catalog_update_unclaimed(
            run_id=run_id,
            operator_user_id=operator_user_id,
            server=server,
            email=email,
            password=password,
            wait_launch_seconds=wait_launch_seconds,
        )


def _category_key(value: str) -> str:
    text = str(value or '').strip()
    return TARGET_CATEGORY_KEY_BY_LABEL.get(text, text)


def _detail_frame_key(capture: dict[str, Any]) -> str:
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    grid = str(capture.get('grid_json') or capture.get('_bound_grid_json') or '').strip()
    return f'{screenshot}|{grid}' if screenshot else ''


def _bind_product_detail_candidate(
    paths: dict[str, Path], capture: dict[str, Any], payload: dict[str, Any],
) -> dict[str, Any]:
    """Bind the just-opened product-card frame and same-frame grid."""
    if not isinstance(capture, dict):
        return {}
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot:
        return {}
    candidate = dict(capture)
    candidate['page_type'] = 'product_detail_page'
    candidate['source_category'] = _category_key(str(payload.get('source_category') or ''))
    # Reuse the post-action grid when available. Building a second overlay for
    # the same screenshot adds latency and creates two owners for frame identity.
    visual_grid = capture.get('visual_grid') if isinstance(capture.get('visual_grid'), dict) else {}
    if not visual_grid.get('ok'):
        visual_grid = _visual_grid_for_screenshot(screenshot)
    grid_json = str(visual_grid.get('grid_json') or '').strip() if isinstance(visual_grid, dict) and visual_grid.get('ok') else ''
    if not grid_json:
        return {}
    candidate['grid_json'] = grid_json
    candidate['page_type'] = 'product_detail_page'
    return candidate


def _save_last_product_detail_capture(paths: dict[str, Path], payload: dict[str, Any], capture: dict[str, Any]) -> None:
    screenshot_path = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot_path:
        return
    bound = dict(capture)
    bound.update({
        'captured_at': datetime.now(timezone.utc).isoformat(),
        'product_title': str(capture.get('product_title') or payload.get('product_title') or payload.get('visible_product_title') or '').strip(),
        'price_text': str(capture.get('price_text') or payload.get('price_text') or '').strip(),
        'source_category': _category_key(str(capture.get('source_category') or payload.get('source_category') or '')),
        'screenshot_path': screenshot_path,
        'metadata_path': str(capture.get('metadata_path') or '').strip(),
        'page_type': str(capture.get('page_type') or 'product_detail_page').strip(),
    })
    _write_json(paths['last_product_detail_capture'], bound)


def _load_scan_state(paths: dict[str, Path]) -> dict[str, Any]:
    try:
        data = json.loads(paths['scan_state'].read_text(encoding='utf-8'))
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}


def _save_scan_state(paths: dict[str, Path], state: dict[str, Any]) -> None:
    state['updated_at'] = datetime.now(timezone.utc).isoformat()
    _write_json(paths['scan_state'], state)


def _current_detail_screenshot_path(paths: dict[str, Path]) -> str:
    try:
        capture = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
    except Exception:
        return ''
    if not isinstance(capture, dict):
        return ''
    return str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()


def _current_bound_detail_capture(paths: dict[str, Path]) -> dict[str, Any]:
    """Return a detail candidate only when its screenshot is the current frame."""
    try:
        current = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
    except Exception:
        return {}
    if not isinstance(current, dict):
        return {}
    current_path = str(current.get('screenshot_path') or current.get('image_path') or '').strip()
    if not current_path:
        return {}
    try:
        candidate = json.loads(paths['last_product_detail_capture'].read_text(encoding='utf-8'))
    except Exception:
        candidate = {}
    candidate_path = str(candidate.get('screenshot_path') or candidate.get('image_path') or '').strip() if isinstance(candidate, dict) else ''
    if (
        isinstance(candidate, dict)
        and str(candidate.get('page_type') or '').strip() == 'product_detail_page'
        and candidate_path == current_path
    ):
        return candidate
    return {}


def _direct_run_artifact_path(task_root: Path, candidate: Path) -> Path | None:
    """Resolve a direct regular artifact without traversing run-local links."""
    try:
        root = task_root.resolve()
        relative = candidate.relative_to(root)
        # Preserve lexical ownership: a syntactically in-root path that climbs
        # with ``..`` is not an artifact path owned by this run.
        if any(part in {'.', '..'} for part in relative.parts):
            return None
        current = root
        for part in relative.parts:
            current = current / part
            # is_symlink uses lstat; inspect every descendant, not only the
            # leaf, so a nested directory link cannot redirect the sidecar.
            if current.is_symlink():
                return None
        if not candidate.is_file():
            return None
        resolved = candidate.resolve()
        resolved.relative_to(root)
        return resolved if resolved.is_file() else None
    except (OSError, ValueError):
        return None


def _load_current_page_fact(paths: dict[str, Path]) -> dict[str, Any]:
    """Read the already-bound frame; result/error paths must not recapture."""
    try:
        value = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
    except Exception:
        return {}
    if not isinstance(value, dict):
        return {}
    # Boundary evidence may only come from a verified same-frame sidecar. Do
    # not let compact page_fact fields bypass that artifact binding on any
    # failure path. Keep all unrelated page semantics intact.
    sanitized = dict(value)
    for key in (
        'ocr_words', 'image_size', 'image_width', 'image_height',
        'screenshot_width', 'screenshot_height', 'frame_width', 'frame_height',
    ):
        sanitized.pop(key, None)
    # page_fact is deliberately compact.  Boundary OCR remains owned by this
    # exact frame's capture sidecar, not by a caller-provided metadata path or
    # a previous observation.  Derive the only eligible sidecar from the bound
    # screenshot and reject it unless both artifacts are inside this run.
    screenshot_path = str(value.get('screenshot_path') or value.get('image_path') or '').strip()
    screenshot = _bound_local_path(screenshot_path)
    task_root = paths.get('task_root')
    if not screenshot or not task_root:
        return sanitized
    # Direct files only: lexical ownership and every descendant component
    # must be link-free before either artifact is resolved or read.
    metadata_path = screenshot.with_suffix('.json')
    screenshot = _direct_run_artifact_path(task_root, screenshot)
    metadata_path = _direct_run_artifact_path(task_root, metadata_path)
    if not screenshot or not metadata_path:
        return sanitized
    try:
        metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
    except Exception:
        return sanitized
    metadata_screenshot = (
        str(metadata.get('image_path') or metadata.get('screenshot_path') or '').strip()
        if isinstance(metadata, dict) else ''
    )
    if not metadata_screenshot or not _same_artifact_identity(metadata_screenshot, screenshot_path):
        return sanitized
    # Only carry the boundary facts needed by this consumer.  The compact page
    # fact remains the current-frame owner for all other semantics.
    enriched = sanitized
    if isinstance(metadata.get('ocr_words'), list):
        enriched['ocr_words'] = metadata['ocr_words']
    if metadata.get('image_size') is not None:
        enriched['image_size'] = metadata['image_size']
    return enriched


def validate_recording_product_against_current_detail(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate schema and bind recording to the current backend-owned frame."""
    paths = artifact_paths(str(run_id or '').strip())
    capture = _current_bound_detail_capture(paths)
    if not capture:
        return {'ok': False, 'reason': 'current_detail_capture_required'}
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot or not _bound_grid_matches_screenshot(capture, screenshot):
        return {'ok': False, 'reason': 'current_detail_screenshot_grid_identity_mismatch'}
    source_category = _category_key(str(payload.get('source_category') or ''))
    if source_category not in TARGET_CATEGORIES and source_category != 'popup':
        return {'ok': False, 'reason': 'invalid_source_category'}
    schema_record, reason = arsenal_catalog_update_recording.validate_record(payload)
    if not schema_record:
        return {'ok': False, 'reason': reason or 'invalid_recording_schema'}
    if schema_record.get('detail_screenshot_path') and not _same_artifact_identity(schema_record['detail_screenshot_path'], screenshot):
        return {'ok': False, 'reason': 'recording_screenshot_must_match_current_detail'}
    payload['detail_screenshot_path'] = screenshot
    if schema_record.get('is_family_product') and schema_record.get('family_display_mode') == 'paged_next':
        state = _load_scan_state(paths)
        traversal = state.get('family_traversal') if isinstance(state.get('family_traversal'), dict) else {}
        if not traversal.get('complete'):
            return {'ok': False, 'reason': 'paged_next_family_traversal_incomplete'}
        observed = traversal.get('observed_members') if isinstance(traversal.get('observed_members'), list) else []
        members = schema_record.get('family_members') if isinstance(schema_record.get('family_members'), list) else []
        observed_keys = [arsenal_catalog_update_recording.family_member_key(item) for item in observed if isinstance(item, dict)]
        submitted_keys = [arsenal_catalog_update_recording.family_member_key(item) for item in members if isinstance(item, dict)]
        if submitted_keys != observed_keys:
            return {'ok': False, 'reason': 'paged_next_members_must_match_backend_ledger'}
        for member, observed_member in zip(members, observed):
            member['screenshot_path'] = str(observed_member.get('screenshot_path') or '').strip()
            if not member['screenshot_path']:
                return {'ok': False, 'reason': 'paged_next_member_screenshot_ledger_incomplete'}
    return {'ok': True}

def recording_product_tool_result(result: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(result) if isinstance(result, dict) else {}
    run_id = str(enriched.get('run_id') or '').strip()
    if not run_id:
        return enriched
    paths = artifact_paths(run_id)
    state = _load_scan_state(paths)
    capture = _load_current_page_fact(paths)
    enriched.setdefault('status', 'product_recorded' if enriched.get('recorded') else 'product_recording_rejected')
    enriched.setdefault('terminal', False)
    enriched['_openclaw_tool_result_bridge'] = bridge_for_capture(
        capture,
        state=state,
        last_action='recording_product',
        source_category=_category_key(str(enriched.get('source_category') or '')),
    )
    return enriched


def _latest_capture_grid_path(paths: dict[str, Path]) -> Path | None:
    grid_path = _current_capture_grid_path(paths)
    if grid_path is None or not grid_path.is_file():
        return None
    return grid_path


def _current_capture_grid_path(paths: dict[str, Path]) -> Path | None:
    try:
        capture = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
    except Exception:
        return None
    if not isinstance(capture, dict):
        return None
    screenshot_path = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot_path:
        return None
    screenshot = Path(openclaw_readable_path(screenshot_path))
    grid_path = screenshot.with_name(f'{screenshot.stem}_qqma_grid.json')
    try:
        grid_path.resolve().relative_to(paths['task_root'].resolve())
    except ValueError:
        return None
    return grid_path


def _coordinate_grid_blocker(paths: dict[str, Path], payload: dict[str, Any]) -> str:
    raw_grid = _normalize_coordinate_grid_path(paths, payload)
    if not raw_grid:
        return 'missing_grid_json'
    readable = Path(openclaw_readable_path(raw_grid))
    task_root = paths['task_root']
    if not readable.is_file():
        initial_frame_grid = _current_capture_grid_path(paths)
        if initial_frame_grid is None or readable != initial_frame_grid:
            return 'grid_json_not_found'
        for _ in range(GRID_JSON_VISIBILITY_RETRY_COUNT - 1):
            time.sleep(GRID_JSON_VISIBILITY_RETRY_DELAY_SECONDS)
            if _current_capture_grid_path(paths) != initial_frame_grid:
                return 'grid_json_frame_changed'
            if readable.is_file():
                break
        if not readable.is_file():
            return 'grid_json_visibility_timeout'
    try:
        readable.resolve().relative_to(task_root.resolve())
    except ValueError:
        return 'grid_json_not_in_current_run'
    latest_grid = _latest_capture_grid_path(paths)
    if latest_grid is None:
        return 'latest_capture_grid_unavailable'
    if readable.resolve() != latest_grid.resolve():
        return 'grid_json_not_latest_capture'
    return ''


def _normalize_coordinate_grid_path(paths: dict[str, Path], payload: dict[str, Any]) -> str:
    raw_grid = str(payload.get('grid_json') or payload.get('visual_grid_json') or '').strip()
    if not raw_grid:
        return ''
    readable = Path(openclaw_readable_path(raw_grid))
    if readable.is_file():
        return raw_grid
    path_text = str(readable).replace('\\', '/')
    task_root_text = str(paths['task_root']).replace('\\', '/')
    if not path_text.startswith(task_root_text.rstrip('/') + '/'):
        return raw_grid
    candidate = paths['store_scans'] / readable.name
    if not candidate.is_file():
        return raw_grid
    for key in ('grid_json', 'visual_grid_json'):
        if key in payload:
            payload[key] = str(candidate)
    return str(candidate)


def _invalid_coordinate_grid_result(
    paths: dict[str, Path],
    state: dict[str, Any],
    run_id: str,
    action: str,
    payload: dict[str, Any],
    blocker: str,
) -> dict[str, Any]:
    target_type = str(payload.get('target_type') or '').strip()
    capture = _load_current_page_fact(paths)
    result = {
        'ok': False,
        'status': 'capture_grid_unavailable',
        'run_id': run_id,
        'action': action,
        'returncode': 2,
        'terminal': False,
        'blocker': blocker,
        'reason': 'current capture grid/overlay is unavailable or stale; coordinate_click is not executable',
        'required_action': 'waiting',
    }
    _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
    write_runner_status(paths['status'], result)
    return result


def _backend_category_required_result(
    paths: dict[str, Path],
    state: dict[str, Any],
    run_id: str,
    action: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Reject product movement when the scan owner cannot bind a category."""
    capture = _load_current_page_fact(paths)
    result = {
        'ok': False,
        'status': 'product_card_requires_bound_current_category',
        'run_id': run_id,
        'action': action,
        'reason': 'product_card routing requires one canonical scan_state.current_category; caller source_category is ignored',
        '_openclaw_tool_result_bridge': bridge_for_capture(capture, state=state, last_action='product_card_category_binding_failed'),
    }
    _append_command_history(paths, {
        'action': action,
        'agent_decision': payload,
        'backend_routing': {'status': 'unbound', 'owner': 'scan_state.current_category'},
    }, result)
    write_runner_status(paths['status'], result)
    return result


def _append_command_history(paths: dict[str, Path], command: dict[str, Any], result: dict[str, Any] | None = None) -> None:
    paths['command_history'].mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    action = ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '_' for ch in str(command.get('action') or 'command'))
    payload = {'command': command}
    if isinstance(result, dict):
        payload['result'] = result
    _write_json(paths['command_history'] / f'{stamp}_{action}.json', payload)


def _terminal_result_from_history(paths: dict[str, Path]) -> dict[str, Any] | None:
    history_dir = paths.get('command_history')
    if not history_dir or not history_dir.exists():
        return None
    for path in sorted(history_dir.glob('*.json'), reverse=True):
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        result = payload.get('result')
        action = str(payload.get('command', {}).get('action') or payload.get('action') or '').strip()
        if isinstance(result, dict) and result.get('terminal') is True and (
            action == 'logout_account' or str(result.get('status') or '') == 'aborted_by_qqma'
        ):
            return result
    return None


def _terminal_run_rejected_result(run_id: str, terminal_result: dict[str, Any], action: str) -> dict[str, Any]:
    return {
        'ok': False,
        'status': 'terminal_run_rejected',
        'run_id': run_id,
        'terminal': True,
        'applied': bool(terminal_result.get('applied')),
        'terminal_status': str(terminal_result.get('status') or ''),
        'rejected_action': str(action or ''),
        'reason': 'run already reached terminal state; start a new run_id before sending more catalog actions',
        'next_action': 'NO_REPLY',
        'tool_guidance': 'Do not call another tool for this terminal run. Output exactly NO_REPLY.',
    }


def _grid_cell_column(value: object) -> int:
    match = re.match(r'^\s*R\d{1,2}C(\d{1,2})(?::\d)?\s*$', str(value or ''), re.I)
    return int(match.group(1)) if match else 0


def _is_shop_category_rail_cell(value: object) -> bool:
    """Classify only the fixed left-rail columns from the same-frame grid."""
    return _grid_cell_column(value) in SHOP_CATEGORY_RAIL_GRID_COLUMNS


def _canonical_pending_category(state: dict[str, Any]) -> str:
    """Return the sole category owner for a shop rail click, never caller data."""
    current = _category_key(str(state.get('current_category') or ''))
    completed = {_category_key(str(item)) for item in state.get('completed_categories') or []}
    if current in TARGET_CATEGORIES and current not in completed:
        return current
    return next((key for key in TARGET_CATEGORIES if key not in completed), '')


def _command_for_action(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    decision = {
        key: value
        for key, value in payload.items()
        if key in {'page_type', 'grid_json', 'grid_cell', 'window_rect', 'wheel_delta', 'target_type', 'source_category', 'family_navigation_direction', 'product_title', 'visible_product_title', 'price_text', 'labels', 'contents', 'remaining_delist_time', 'reason', 'waiting'}
    }
    bound_grid = str(payload.get('_bound_grid_json') or '').strip()
    if bound_grid:
        decision['grid_json'] = bound_grid
    if action == 'abort_scan':
        runner_action = 'abort_with_report'
    else:
        runner_action = action
    decision = canonicalize_shop_scroll_decision(
        runner_action,
        decision,
        assume_shop_page=True,
    )
    for grid_key in ('grid_json', 'visual_grid_json'):
        if grid_key in decision:
            decision[grid_key] = windows_native_path(decision.get(grid_key))
    command = {
        'action': runner_action,
        'agent_decision': decision,
        'reason': str(payload.get('reason') or ''),
        'source': 'arsenal_catalog_action',
    }
    routing = payload.get('_backend_routing')
    if isinstance(routing, dict):
        command['backend_routing'] = dict(routing)
    return command


def _family_member_from_payload(payload: dict[str, Any], capture: dict[str, Any]) -> dict[str, Any] | None:
    title = str(payload.get('product_title') or payload.get('visible_product_title') or '').strip()
    price = str(payload.get('price_text') or '').strip()
    if not title or not price or arsenal_catalog_update_recording._price_fact(price) is None:
        return None
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    return {
        'title': title,
        'price_text': price,
        'contents': [str(item).strip() for item in (payload.get('contents') or []) if str(item).strip()],
        'labels': [str(item).strip() for item in (payload.get('labels') or []) if str(item).strip()],
        'remaining_delist_time': str(payload.get('remaining_delist_time') or '').strip(),
        'screenshot_path': screenshot,
    }


def _family_traversal_result(paths: dict[str, Path], state: dict[str, Any], run_id: str, *, status: str, reason: str) -> dict[str, Any]:
    capture = _load_current_page_fact(paths)
    result = {'ok': False, 'status': status, 'run_id': run_id, 'terminal': False,
              'reason': reason, 'required_action': 'abort_scan' if status != 'family_traversal_complete' else 'recording_product'}
    if status == 'family_traversal_complete':
        result['ok'] = True
        result['required_action'] = 'recording_product'
        result['family_traversal_complete'] = True
    # Traversal blockers are actionable only through their structured status;
    # unlike capture-grid failures they may return the bound frame bridge.
    result['_openclaw_tool_result_bridge'] = bridge_for_capture(capture, state=state, last_action=status)
    _append_command_history(paths, {'action': 'coordinate_click', 'agent_decision': {'reason': reason}}, result)
    write_runner_status(paths['status'], result)
    return result


def _bind_family_traversal_before_navigation(paths: dict[str, Path], state: dict[str, Any], run_id: str,
                                              payload: dict[str, Any], capture: dict[str, Any], direction: str) -> dict[str, Any] | None:
    member = _family_member_from_payload(payload, capture)
    if not member:
        return _family_traversal_result(paths, state, run_id, status='family_member_facts_required',
                                        reason='family navigation requires current member product_title and USD price_text')
    key = arsenal_catalog_update_recording.family_member_key(member)
    traversal = state.get('family_traversal') if isinstance(state.get('family_traversal'), dict) else {}
    observed = traversal.get('observed_members') if isinstance(traversal.get('observed_members'), list) else []
    if not traversal:
        traversal = {'navigation_direction': direction, 'first_member_key': key,
                     'current_member_key': key, 'observed_members': [member],
                     'navigation_count': 1, 'complete': False,
                     'identity': {'source_category': str(payload.get('source_category') or state.get('current_category') or ''),
                                  'initial_title': member['title'],
                                  'initial_screenshot_path': member['screenshot_path'],
                                  'current_screenshot_path': member['screenshot_path']}}
        state['family_traversal'] = traversal
        _save_scan_state(paths, state)
        return None
    identity = traversal.get('identity') if isinstance(traversal.get('identity'), dict) else {}
    expected_frame = str(identity.get('current_screenshot_path') or identity.get('initial_screenshot_path') or '').strip()
    current_frame = str(member.get('screenshot_path') or '').strip()
    if not expected_frame or current_frame != expected_frame:
        return _family_traversal_result(
            paths, state, run_id, status='family_traversal_frame_mismatch',
            reason='current detail frame is not the controlled successor of the paged family traversal',
        )
    if bool(traversal.get('complete')):
        return _family_traversal_result(paths, state, run_id, status='family_traversal_complete',
                                        reason='family traversal already closed on the first member')
    if str(traversal.get('navigation_direction') or '') != direction:
        return _family_traversal_result(paths, state, run_id, status='family_traversal_direction_changed',
                                        reason='family traversal direction is fixed for this run')
    if key == str(traversal.get('first_member_key') or ''):
        traversal['complete'] = True
        state['family_traversal'] = traversal
        _save_scan_state(paths, state)
        return _family_traversal_result(paths, state, run_id, status='family_traversal_complete',
                                        reason='returned to first family member; no additional click executed')
    observed_keys = {arsenal_catalog_update_recording.family_member_key(item) for item in observed if isinstance(item, dict)}
    if key in observed_keys:
        return _family_traversal_result(paths, state, run_id, status='family_traversal_duplicate_member',
                                        reason='repeated non-first family member; traversal closed fail-closed')
    count = int(traversal.get('navigation_count') or 0)
    if count >= arsenal_catalog_update_recording.MAX_FAMILY_NAVIGATION_COUNT:
        return _family_traversal_result(paths, state, run_id, status='family_traversal_limit_exceeded',
                                        reason='family traversal exceeded the maximum of 24 navigation clicks')
    observed.append(member)
    traversal['observed_members'] = observed
    traversal['current_member_key'] = key
    traversal['navigation_count'] = count + 1
    state['family_traversal'] = traversal
    _save_scan_state(paths, state)
    return None


def _family_direction_from_bound_frame(capture: dict[str, Any], payload: dict[str, Any], direction: str) -> str:
    """Route family navigation from the caller's direction and bound grid cell."""
    if direction not in {'family_next', 'family_previous'}:
        return ''
    cell = str(payload.get('grid_cell') or '').strip()
    return direction if re.fullmatch(r'R\d{1,2}C\d{1,2}(?::\d)?', cell, re.I) else ''


def _resolve_catalog_semantics(
    action: str,
    payload: dict[str, Any],
    state: dict[str, Any],
    capture: dict[str, Any],
) -> dict[str, Any]:
    """Resolve runner-only routing from the canonical scan owner.

    ``source_category`` in a movement request (or in an enriched capture that
    originated from that request) is never routing evidence.  The scan state's
    current_category is the sole owner of the category currently being scanned.
    """
    resolved = dict(payload)
    current_category = _category_key(str(state.get('current_category') or ''))
    if current_category not in TARGET_CATEGORIES:
        current_category = ''
    # QQMA's page_type is the caller-owned semantic fact for movement. Only
    # fall back to generic capture.page_type when the caller omitted it.
    page_type = str(payload.get('page_type') or '').strip() or str(capture.get('page_type') or '').strip()
    if action == 'coordinate_click':
        # Movement is decided from QQMA's explicit reason and page semantics;
        reason_text = str(payload.get('reason') or '').casefold()
        if str(state.get('required_recovery_action') or '').strip() == 'page_exit':
            resolved['target_type'] = 'page_exit'
        elif page_type == 'product_detail_page':
            direction = str(payload.get('family_navigation_direction') or '').strip()
            # Detail movement is a control route only when the chosen same-frame
            # cell overlaps the exact next/previous label; otherwise it is exit.
            resolved['target_type'] = _family_direction_from_bound_frame(capture, payload, direction) if direction else 'page_exit'
            if direction and not resolved['target_type']:
                resolved['_family_control_blocker'] = 'same-frame family control does not overlap the selected grid_cell'
                resolved['target_type'] = 'page_exit'
        else:
            completed = {_category_key(str(item)) for item in state.get('completed_categories') or []}
            next_category = next((key for key in TARGET_CATEGORIES if key not in completed), '')
            if page_type in {'task_popup', 'news_popup', 'product_popup', 'push_product_page', 'payment_page'}:
                resolved['target_type'] = 'page_exit'
            elif page_type == 'lobby_page' and set(TARGET_CATEGORIES).issubset(completed):
                resolved['target_type'] = 'page_exit'
            elif page_type in {'garage_page', 'lobby_page', 'login_page'}:
                resolved['target_type'] = 'shop_entry'
            elif page_type == 'shop_page':
                if set(TARGET_CATEGORIES).issubset(completed):
                    resolved['target_type'], resolved['source_category'] = 'page_exit', ''
                elif _is_shop_category_rail_cell(payload.get('grid_cell')):
                    resolved['target_type'], resolved['source_category'] = 'shop_category', _canonical_pending_category(state)
                # A category transition is valid only for an explicit same-frame
                # left-rail click. Never reinterpret an arbitrary product-card
                # coordinate as the next category (the 2026-09-21 run clicked
                # R13C14 and the backend silently changed its route metadata).
                else:
                    resolved['target_type'], resolved['source_category'] = 'product_card', next_category if not current_category else current_category
            elif page_type in {'waiting_for_judgment', 'unknown', ''}:
                if _is_shop_category_rail_cell(payload.get('grid_cell')) and next_category:
                    resolved['target_type'], resolved['source_category'] = 'shop_category', next_category
                elif not current_category:
                    resolved['target_type'] = 'shop_entry'
                else:
                    resolved['target_type'], resolved['source_category'] = 'product_card', current_category
            else:
                resolved['target_type'], resolved['source_category'] = 'product_card', current_category
    elif action == 'scroll_store':
        completed = {_category_key(str(item)) for item in state.get('completed_categories') or []}
        next_category = next((key for key in TARGET_CATEGORIES if key not in completed), '')
        resolved['source_category'] = current_category or next_category
        resolved['wheel_delta'] = -1800
    return resolved


def _completion_ready(payload: dict[str, Any], paths: dict[str, Path], *, run_id: str | None = None) -> bool:
    _ = payload
    return not _completion_blocker(paths, run_id=run_id)


def _completed_categories(paths: dict[str, Path]) -> set[str]:
    state = _load_scan_state(paths)
    return {_category_key(str(item)) for item in state.get('completed_categories') or [] if str(item).strip()}


def _completion_blocker(paths: dict[str, Path], *, run_id: str | None = None) -> str:
    state = _load_scan_state(paths)
    completed = _completed_categories(paths)
    missing_categories = sorted(set(TARGET_CATEGORIES) - completed)
    if missing_categories:
        return 'scan_incomplete'
    recording_run_id = str(run_id or '').strip() or active_run_id()
    recorded = set(arsenal_catalog_update_recording.recorded_source_categories(recording_run_id))
    observed = {
        _category_key(str(item.get('category') or ''))
        for item in state.get('observed_existing_products') or []
        if isinstance(item, dict)
    }
    if not recorded and not observed:
        return 'no_recorded_products'
    if 'hot' in completed:
        required_hot = HOT_REQUIRED_DETAIL_PRODUCTS
        summaries = arsenal_catalog_update_recording.recorded_run_product_summaries(recording_run_id)
        recorded_hot_names = {name for row in summaries for name in required_hot if name in str(row.get('product_title') or '')}
        if recorded_hot_names != required_hot:
            return 'forced_hot_detail_unverified'
    return ''


def _launch_notice_already_sent(paths: dict[str, Path]) -> bool:
    try:
        data = json.loads(paths['launch_notice_delivery'].read_text(encoding='utf-8'))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    return str(data.get('status') or '') == 'sent' or (bool(data.get('sent')) and not data.get('failed_group_ids'))


def _publish_launch_notice_if_needed(paths: dict[str, Path], run_id: str, apply_result: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(apply_result, dict) or not bool(apply_result.get('ok')):
        return {'ok': True, 'sent': False, 'skipped': True, 'reason': 'apply_not_ok'}
    raw_added_skus = apply_result.get('added_skus') if isinstance(apply_result.get('added_skus'), list) else []
    added_skus = [str(sku or '').strip() for sku in raw_added_skus if str(sku or '').strip()]
    if not added_skus:
        return {'ok': True, 'sent': False, 'skipped': True, 'reason': 'no_added_skus'}
    if _launch_notice_already_sent(paths):
        return {'ok': True, 'sent': False, 'pending_approval': False, 'skipped': True, 'reason': 'already_sent'}
    groups = arsenal_catalog.launch_notice_groups_for_skus(added_skus)
    if not groups:
        return {'ok': True, 'sent': False, 'pending_approval': False, 'skipped': True, 'reason': 'no_notice_groups', 'added_skus': added_skus}
    notice = arsenal_catalog.format_launch_notice(groups, include_media=True)
    payload = prepare_preview(paths=paths, run_id=run_id, notice=notice, added_skus=added_skus, notice_groups=len(groups))
    payload.setdefault('notice_path', str(paths['launch_notice']))
    payload.setdefault('target_group_ids', list(LAUNCH_NOTICE_TARGET_GROUP_IDS))
    payload['pending_approval'] = bool(payload.get('pending_approval'))
    payload['sent'] = False
    payload['recorded_at'] = datetime.now(timezone.utc).isoformat()
    _write_json(paths['launch_notice_delivery'], payload)
    audit('arsenal_launch_notice_preview_prepared', run_id=run_id, pending_approval=payload['pending_approval'], sent=False, added_skus=added_skus)
    return payload


def _finalize_completed_catalog_run(paths: dict[str, Path], run_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply a completed scan exactly once; UI logout is not a data-integrity prerequisite."""
    blocker = _completion_blocker(paths, run_id=run_id)
    if blocker:
        return ({
            'ok': False,
            'applied': False,
            'reason': blocker,
            'completed_categories': sorted(_completed_categories(paths)),
            'recorded_categories': arsenal_catalog_update_recording.recorded_source_categories(run_id),
        }, {'ok': True, 'sent': False, 'skipped': True, 'reason': 'apply_blocked'})
    state = _load_scan_state(paths)
    observed_existing = [
        str(item.get('sku') or '').strip()
        for item in state.get('observed_existing_products') or []
        if isinstance(item, dict) and str(item.get('sku') or '').strip()
    ]
    apply_result = arsenal_catalog_update_recording.apply_recorded_run(
        run_id,
        scanned_categories=list(TARGET_CATEGORIES),
        observed_existing_skus=observed_existing,
    )
    _write_json(paths['final_apply'], apply_result)
    try:
        launch_notice_result = _publish_launch_notice_if_needed(paths, run_id, apply_result)
    except Exception as exc:
        launch_notice_result = {
            'ok': False,
            'sent': False,
            'run_id': run_id,
            'reason': 'launch_notice_delivery_failed',
            'error_type': type(exc).__name__,
        }
        _write_json(paths['launch_notice_delivery'], launch_notice_result)
        audit(
            'arsenal_launch_notice_delivery_failed',
            run_id=run_id,
            error_type=type(exc).__name__,
        )
    return apply_result, launch_notice_result


def _observe_existing_product(state: dict[str, Any], product: dict[str, Any], source_category: str) -> None:
    rows = state.get('observed_existing_products') if isinstance(state.get('observed_existing_products'), list) else []
    sku = str(product.get('sku') or '').strip()
    if not sku:
        return
    if not any(isinstance(row, dict) and str(row.get('sku') or '') == sku for row in rows):
        rows.append({'sku': sku, 'category': str(product.get('category') or source_category),
                     'observed_source_category': source_category,
                     'name': str(product.get('name') or '').strip(),
                     'usd_price': float(product.get('usd_price') or 0)})
    state['observed_existing_products'] = rows[-100:]


def _mark_category_visited(state: dict[str, Any], source_category: str) -> None:
    if source_category not in TARGET_CATEGORIES:
        return
    state['current_category'] = source_category
    visited = set(state.get('visited_categories') or [])
    visited.add(source_category)
    state['visited_categories'] = sorted(visited)


def _bound_local_path(value: object) -> Path | None:
    text = str(value or '').strip()
    return Path(openclaw_readable_path(text)) if text else None


def _same_artifact_identity(left: object, right: object) -> bool:
    left_path = _bound_local_path(left)
    right_path = _bound_local_path(right)
    if not left_path or not right_path:
        return False
    try:
        return left_path.resolve() == right_path.resolve()
    except OSError:
        return str(left_path) == str(right_path)


def _bound_grid_matches_screenshot(capture: dict[str, Any], screenshot_path: str) -> bool:
    grid_path = _bound_local_path(capture.get('grid_json') or capture.get('_bound_grid_json'))
    if not grid_path or not grid_path.exists():
        return False
    try:
        grid = json.loads(grid_path.read_text(encoding='utf-8'))
    except Exception:
        return False
    original = str(grid.get('original_source_image') or '').strip()
    source = str(grid.get('source_image') or '').strip()
    if not _same_artifact_identity(original, screenshot_path):
        return False
    screenshot = _bound_local_path(screenshot_path)
    crop = screenshot.with_name(f'{screenshot.stem}_qqma_client{screenshot.suffix}') if screenshot else None
    return _same_artifact_identity(source, screenshot_path) or (crop is not None and _same_artifact_identity(source, crop))


def _mark_successful_category_scroll(state: dict[str, Any], source_category: str) -> None:
    if source_category not in TARGET_CATEGORIES:
        return
    _mark_category_visited(state, source_category)
    counts = state.get('category_scroll_counts') if isinstance(state.get('category_scroll_counts'), dict) else {}
    counts[source_category] = int(counts.get(source_category) or 0) + 1
    state['category_scroll_counts'] = counts
    last_actions = state.get('category_last_actions') if isinstance(state.get('category_last_actions'), dict) else {}
    last_actions[source_category] = 'scroll_store'
    state['category_last_actions'] = last_actions


def _capture_contains_canonical_title(capture: dict[str, Any], title: str) -> bool:
    """Accept only a large, centered canonical heading from this bound frame."""
    if not isinstance(capture, dict) or not title or not isinstance(capture.get('ocr_words'), list):
        return False
    size = capture.get('image_size')
    if isinstance(size, (list, tuple)) and len(size) >= 2:
        frame_width, frame_height = float(size[0] or 0), float(size[1] or 0)
    elif isinstance(size, dict):
        frame_width = float(size.get('width') or size.get('w') or 0)
        frame_height = float(size.get('height') or size.get('h') or 0)
    else:
        frame_width = float(capture.get('image_width') or capture.get('screenshot_width') or capture.get('frame_width') or 0)
        frame_height = float(capture.get('image_height') or capture.get('screenshot_height') or capture.get('frame_height') or 0)
    if frame_width <= 0 or frame_height <= 0:
        return False
    for word in capture['ocr_words']:
        if not isinstance(word, dict) or str(word.get('text') or word.get('word') or '').strip() != title:
            continue
        x = float(word.get('x', word.get('left', 0)) or 0)
        y = float(word.get('y', word.get('top', 0)) or 0)
        width = float(word.get('width', word.get('w', 0)) or 0)
        height = float(word.get('height', word.get('h', 0)) or 0)
        center_x = (x + width / 2) / frame_width
        center_y = (y + height / 2) / frame_height
        if 0.40 <= center_x <= 0.65 and 0.65 <= center_y <= 0.98 and height / frame_height >= 0.04:
            return True
    return False


def _category_boundary_evidence(capture: dict[str, Any], category: str, boundary_status: str) -> bool:
    title = NEXT_CANONICAL_CATEGORY_TITLE.get(category, '')
    return bool(title and _capture_contains_canonical_title(capture, title))


def _category_boundary_result(paths: dict[str, Path], state: dict[str, Any], run_id: str, completed_category: str, boundary_status: str, command: dict[str, Any]) -> dict[str, Any]:
    _mark_category_visited(state, completed_category)
    completed = set(state.get('completed_categories') or [])
    completed.add(completed_category)
    state['completed_categories'] = sorted(completed)
    # Completion is a state transition, not a page action.  Do not retain a
    # stale category owner while QQMA verifies the next frame/category rail.
    state.pop('current_category', None)
    last_actions = state.get('category_last_actions') if isinstance(state.get('category_last_actions'), dict) else {}
    last_actions[completed_category] = 'category_complete'
    state['category_last_actions'] = last_actions
    state['last_boundary_status'] = boundary_status
    _save_scan_state(paths, state)
    capture = _load_current_page_fact(paths)
    completed_scan = not _completion_blocker(paths, run_id=run_id)
    apply_result: dict[str, Any] | None = None
    launch_notice_result: dict[str, Any] | None = None
    if completed_scan:
        apply_result, launch_notice_result = _finalize_completed_catalog_run(paths, run_id)
    result = {
        'ok': True,
        # Applying the catalog is deliberately not terminal: QQMA must still
        # return to the garage and perform the verified account logout.
        'status': 'catalog_applied_awaiting_logout' if completed_scan else 'category_completed',
        'run_id': run_id,
        'source_category': completed_category,
        'boundary_status': boundary_status,
        'terminal': False,
        'awaiting_logout': completed_scan,
        'apply_result': apply_result,
        'launch_notice_result': launch_notice_result,
        '_openclaw_tool_result_bridge': bridge_for_capture(
            capture,
            state=state,
            last_action='category_complete',
            source_category=completed_category,
        ),
    }
    _append_command_history(paths, command, result)
    write_runner_status(paths['status'], result)
    # Keep active_run.json until the logout action is verified.  This also
    # makes retrying a failed page exit/logout safe while apply remains
    # idempotent through final_apply.json.
    return result


def run_catalog_action(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    action = str(action or '').strip()
    if action not in {'waiting', 'coordinate_click', 'scroll_store', 'category_complete', 'logout_account', 'abort_scan'}:
        raise ValueError(f'unsupported arsenal_catalog_action: {action}')
    # Every catalog action must explain the screenshot evidence behind the
    # decision. Validate before any state/capture access so rejected calls do
    # not create misleading command history entries.
    payload = dict(payload or {})
    requested_target_type = str(payload.get('target_type') or '').strip()
    reason = str(payload.get('reason') or '').strip()
    if not reason:
        raise ValueError('arsenal_catalog_action requires non-empty reason')
    payload['reason'] = reason
    # The public catalog movement contract deliberately contains no routing or
    # frame fields. Bind those fields here, from the active run's latest
    # capture, before any validation or Windows command is constructed.
    page_type = str(payload.get('page_type') or '').strip()
    allowed_page_types = {
        'garage_page', 'lobby_page', 'login_page',
        'shop_page', 'product_detail_page', 'task_popup', 'news_popup',
        'product_popup', 'push_product_page', 'payment_page', 'loading_page',
    }
    if action in {'waiting', 'coordinate_click', 'scroll_store'} and page_type not in allowed_page_types:
        raise ValueError(f'{action} requires an actual QQMA page_type')
    if action == 'scroll_store' and page_type != 'shop_page':
        raise ValueError('scroll_store requires page_type=shop_page')
    if action == 'coordinate_click':
        if not str(payload.get('grid_cell') or '').strip():
            raise ValueError('coordinate_click requires grid_cell')
        # Movement routing and geometry are backend-owned. These fields may be
        # present in stale/legacy callers, but must never influence this action.
        payload.pop('target_type', None)
        payload.pop('source_category', None)
        payload.pop('grid_json', None)
        payload.pop('visual_grid_json', None)
        payload.pop('relative_point', None)
    elif action == 'scroll_store':
        if payload.get('wheel_delta') != -1800:
            raise ValueError('scroll_store requires wheel_delta=-1800')
        payload = {
            'action': action,
            'run_id': payload.get('run_id'),
            'page_type': payload.get('page_type'),
            'wheel_delta': -1800,
            'reason': reason,
        }
    elif action == 'waiting':
        payload = {
            'action': action,
            'run_id': payload.get('run_id'),
            'page_type': payload.get('page_type'),
            'reason': reason,
        }
    run_id = str(payload.get('run_id') or '').strip() or active_run_id()
    if not run_id:
        raise ValueError('missing_run_id')
    paths = artifact_paths(run_id)
    capture: dict[str, Any] = {}
    # Carry the latest capture geometry into the shared action context. This
    # prevents absolute-point execution from reaching the Windows runner without
    # its window_rect, while keeping capture freshness owned by the runner.
    if action in COMMON_ACTIONS and action == 'coordinate_click' and not payload.get('window_rect'):
        try:
            capture = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
        except Exception:
            capture = {}
    if action == 'coordinate_click':
        # Derive from the bound screenshot first. Capture-provided grid fields
        # are only metadata mirrors and must not override the same-frame owner.
        latest_path = _latest_capture_grid_path(paths)
        latest_grid = str(latest_path) if latest_path else ''
        if not latest_grid:
            visual_grid = capture.get('visual_grid') if isinstance(capture, dict) else None
            latest_grid = str(visual_grid.get('grid_json') or '').strip() if isinstance(visual_grid, dict) else ''
        if not latest_grid:
            latest_grid = str(capture.get('grid_json') or '').strip()
        if not latest_grid:
            raise ValueError('coordinate_click requires latest capture grid')
        # Bind geometry into the backend capture context, not the public action
        # payload. The Windows command is constructed from this bound value
        # after normalization, so caller-supplied grid paths cannot drift frames.
        capture['grid_json'] = latest_grid
        payload['_bound_grid_json'] = latest_grid
    # Normalize after loading the latest capture: an absolute point may omit
    # window_rect in the model decision when the same-frame page fact owns it.
    # This keeps the shared safety contract strict without regressing Arsenal's
    # capture-backed command path.
    if action in COMMON_ACTIONS:
        payload = normalize_action(action, payload, capture=capture if isinstance(capture, dict) else None)
    state = _load_scan_state(paths)
    payload = _resolve_catalog_semantics(action, payload, state, capture)
    if action == 'coordinate_click':
        payload['_backend_routing'] = {
            'owner': 'scan_state.current_category',
            'target_type': str(payload.get('target_type') or ''),
            'source_category': str(payload.get('source_category') or ''),
        }
    existing_apply_result: dict[str, Any] | None = None
    try:
        loaded_apply = json.loads(paths['final_apply'].read_text(encoding='utf-8'))
        if isinstance(loaded_apply, dict) and bool(loaded_apply.get('ok')):
            existing_apply_result = loaded_apply
    except Exception:
        existing_apply_result = None
    if existing_apply_result and action == 'coordinate_click' and requested_target_type == 'page_exit':
        payload['target_type'] = 'page_exit'
    terminal_result = _terminal_result_from_history(paths)
    if terminal_result:
        is_post_apply_page_exit = (
            action == 'coordinate_click'
            and str(payload.get('target_type') or '').strip() == 'page_exit'
        )
        if action != 'logout_account' and not is_post_apply_page_exit:
            return _terminal_run_rejected_result(run_id, terminal_result, action)
    elif existing_apply_result and action not in {'waiting', 'logout_account'} and not (
        action == 'coordinate_click' and str(payload.get('target_type') or '').strip() == 'page_exit'
    ):
        result = {
            'ok': False,
            'status': 'post_apply_logout_required',
            'run_id': run_id,
            'terminal': False,
            'applied': True,
            'awaiting_logout': True,
            'rejected_action': str(action or ''),
            'reason': 'catalog already applied; verify the current page and logout_account before ending the run',
            'next_action': 'waiting or logout_account',
            'tool_guidance': 'Do not reapply. If the current frame is a lobby/room with a visible back arrow, use coordinate_click page exit; if it is garage, call logout_account. Only verified logout is terminal.',
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    target_type = str(payload.get('target_type') or '').strip()
    family_control_blocker = str(payload.get('_family_control_blocker') or '').strip()
    if action == 'coordinate_click' and family_control_blocker:
        result = {
            'ok': False,
            'status': 'family_control_grid_mismatch',
            'run_id': run_id,
            'action': action,
            'terminal': False,
            'reason': family_control_blocker,
            '_openclaw_tool_result_bridge': bridge_for_capture(
                _load_current_page_fact(paths), state=state,
                last_action='family_control_grid_mismatch', source_category='',
            ),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    previous_category = _category_key(str(state.get('current_category') or ''))
    source_category = _category_key(str(payload.get('source_category') or ''))
    required_recovery_action = str(state.get('required_recovery_action') or '')
    traversal = state.get('family_traversal') if isinstance(state.get('family_traversal'), dict) else {}
    if action == 'coordinate_click' and target_type == 'page_exit' and traversal:
        traversal_complete = bool(traversal.get('complete'))
        result = {
            'ok': False,
            'status': 'family_traversal_recording_required' if traversal_complete else 'family_traversal_incomplete',
            'run_id': run_id,
            'terminal': False,
            'reason': (
                'record the completed paged family before leaving the detail page'
                if traversal_complete
                else 'paged family traversal must close on the first member before leaving the detail page'
            ),
            'required_action': 'recording_product' if traversal_complete else 'continue_family_traversal_or_abort_scan',
            '_openclaw_tool_result_bridge': bridge_for_capture(
                _load_current_page_fact(paths), state=state,
                last_action='family_traversal_exit_blocked', source_category=source_category,
            ),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    is_required_page_exit = action == 'coordinate_click' and target_type == required_recovery_action == 'page_exit'
    if required_recovery_action and not is_required_page_exit and action != 'abort_scan':
        capture = _load_current_page_fact(paths)
        result = {
            'ok': False,
            'status': 'recovery_action_required',
            'run_id': run_id,
            'required_recovery_action': required_recovery_action,
            'reason': 'complete the persisted recovery action before continuing the catalog scan',
            '_openclaw_tool_result_bridge': bridge_for_capture(
                capture,
                state=state,
                last_action='recovery_action_required',
                source_category=source_category,
            ),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    if action == 'category_complete':
        if source_category not in TARGET_CATEGORIES:
            raise ValueError('category_complete requires source_category')
        boundary_status = str(payload.get('boundary_status') or '').strip()
        if boundary_status not in {'bottom', 'end_of_results', 'duplicate_page', 'next_category_visible', 'bottom_or_repeated_screen', 'repeated_screen', 'no_new_products'}:
            raise ValueError('category_complete requires valid boundary_status')
        if not reason:
            raise ValueError('category_complete requires reason')
        expected_category = next((key for key in TARGET_CATEGORIES if key not in set(state.get('completed_categories') or [])), '')
        if source_category != expected_category:
            result = {'ok': False, 'status': 'category_complete_wrong_order', 'run_id': run_id,
                      'terminal': False, 'source_category': source_category,
                      'reason': 'category_complete requires the first unfinished canonical category'}
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            write_runner_status(paths['status'], result)
            return result
        if not _category_boundary_evidence(_load_current_page_fact(paths), source_category, boundary_status):
            result = {'ok': False, 'status': 'canonical_next_category_title_required', 'run_id': run_id, 'terminal': False,
                      'source_category': source_category, 'reason': f'current frame must visibly contain canonical next category title: {NEXT_CANONICAL_CATEGORY_TITLE.get(source_category, "")}',
                      'required_action': 'scroll_store'}
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            write_runner_status(paths['status'], result)
            return result
        if source_category == 'hot':
            required = HOT_REQUIRED_DETAIL_PRODUCTS
            summaries = arsenal_catalog_update_recording.recorded_run_product_summaries(run_id)
            recorded = {name for row in summaries for name in required if name in str(row.get('product_title') or '')}
            if recorded != required:
                result = {'ok': False, 'status': 'forced_hot_detail_unverified', 'run_id': run_id, 'terminal': False,
                          'reason': 'all three hot detail products must be recorded before category_complete',
                          'required_action': 'recording_product'}
                _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
                write_runner_status(paths['status'], result)
                return result
        return _category_boundary_result(
            paths, state, run_id, source_category, str(payload.get('boundary_status') or ''),
            {'action': action, 'agent_decision': payload},
        )

    if action == 'coordinate_click' and target_type == 'product_card':
        if source_category not in TARGET_CATEGORIES:
            return _backend_category_required_result(paths, state, run_id, action, payload)
        if source_category in { _category_key(str(item)) for item in state.get('completed_categories') or []}:
            return _backend_category_required_result(paths, state, run_id, action, payload)
        if previous_category in TARGET_CATEGORIES and source_category != previous_category:
            return _category_boundary_result(paths, state, run_id, previous_category,
                                             f'next_category_visible:{source_category}',
                                             {'action': action, 'agent_decision': payload})
        title = str(payload.get('product_title') or payload.get('visible_product_title') or '').strip()
        price_text = str(payload.get('price_text') or '').strip()
        forced_hot_detail = source_category == 'hot' and any(name in title for name in HOT_REQUIRED_DETAIL_PRODUCTS)
        if forced_hot_detail:
            # Forced hot products always proceed to the detail click, including exact matches.
            already_recorded = False
            existing = None
        elif title and arsenal_catalog_update_recording.usd_price_from_text(price_text) is not None:
            already_recorded = arsenal_catalog_update_recording.run_already_recorded_product(
                run_id, product_title=title, price_text=price_text)
            existing = arsenal_catalog_update_recording.find_existing_product(
                product_title=title, price_text=price_text, source_category=source_category)
            if already_recorded:
                if existing:
                    _observe_existing_product(state, existing, source_category)
                _mark_category_visited(state, source_category)
                _save_scan_state(paths, state)
                capture_now = _load_current_page_fact(paths)
                result = {'ok': True, 'status': 'existing_product_already_recorded', 'run_id': run_id,
                          'action': action, 'target_type': 'product_card', 'skipped_click': True,
                          '_openclaw_tool_result_bridge': bridge_for_capture(capture_now, state=state,
                                                                              last_action=action,
                                                                              source_category=source_category)}
                _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
                write_runner_status(paths['status'], result)
                return result
            if existing:
                sku = str(existing.get('sku') or '').strip()
                _observe_existing_product(state, existing, source_category)
                refreshed = set(str(item) for item in state.get('existing_detail_refresh_skus') or [])
                current_card_timer = str(payload.get('remaining_delist_time') or '').strip()
                has_timer = bool(current_card_timer or str(existing.get('remaining_delist_time') or '').strip() or
                                 str(existing.get('expires_at') or '').strip())
                if not has_timer or sku in refreshed:
                    _mark_category_visited(state, source_category)
                    _save_scan_state(paths, state)
                    capture_now = _load_current_page_fact(paths)
                    result = {'ok': True, 'status': 'existing_product_observed', 'run_id': run_id,
                              'action': action, 'target_type': 'product_card', 'skipped_click': True,
                              'observed_existing_product': existing,
                              '_openclaw_tool_result_bridge': bridge_for_capture(capture_now, state=state,
                                                                                  last_action=action,
                                                                                  source_category=source_category)}
                    _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
                    write_runner_status(paths['status'], result)
                    return result
                refreshed.add(sku)
                state['existing_detail_refresh_skus'] = sorted(refreshed)
                _save_scan_state(paths, state)

    if action == 'coordinate_click':
        if target_type == 'product_card':
            state.pop('family_traversal', None)
            _save_scan_state(paths, state)
        grid_blocker = _coordinate_grid_blocker(paths, payload)
        if grid_blocker:
            return _invalid_coordinate_grid_result(paths, state, run_id, action, payload, grid_blocker)
        if target_type in {'family_next', 'family_previous'}:
            traversal_result = _bind_family_traversal_before_navigation(
                paths, state, run_id, payload, _load_current_page_fact(paths), target_type,
            )
            if traversal_result is not None:
                return traversal_result

    if action == 'waiting':
        capture = _observe_current_page(paths)
        _write_json(paths['page_fact'], capture)
        result = {
            'ok': True, 'status': 'observed', 'run_id': run_id, 'terminal': False,
            '_openclaw_tool_result_bridge': bridge_for_capture(capture, state=state, last_action=action, source_category=source_category),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        return result

    if action == 'abort_scan':
        command = _command_for_action(action, payload)
        state.pop('family_traversal', None)
        state.pop('existing_detail_refresh_skus', None)
        _save_scan_state(paths, state)
        result = {'ok': True, 'status': 'aborted_by_qqma', 'run_id': run_id, 'terminal': True, 'applied': False, 'reason': str(payload.get('reason') or 'abort_scan')}
        _append_command_history(paths, command, result)
        write_runner_status(paths['status'], result)
        clear_active_run(run_id)
        return result

    command = _command_for_action(action, payload)
    _write_json(paths['command'], command)
    action_started = time.perf_counter()
    proc = _run_windows_store_page_action(paths, paths['command'])
    windows_action_elapsed_ms = round((time.perf_counter() - action_started) * 1000, 3)
    action_result = {}
    try:
        action_result = json.loads(paths['store_action_result'].read_text(encoding='utf-8'))
    except Exception:
        action_result = {}
    capture_started = time.perf_counter()
    capture = _capture_after_runner_action(paths, action=action)
    post_action_capture_elapsed_ms = round((time.perf_counter() - capture_started) * 1000, 3)
    grid_started = time.perf_counter()
    _, visual_grid = source_facts_for_capture(capture)
    grid_build_ms = round((time.perf_counter() - grid_started) * 1000, 3)
    if visual_grid.get('ok'):
        capture['visual_grid'] = visual_grid
    capture['grid_build_ms'] = grid_build_ms
    audit('arsenal_catalog_action_timing', run_id=run_id, action=action,
          windows_store_action_ms=windows_action_elapsed_ms,
          post_action_capture_ms=post_action_capture_elapsed_ms,
          grid_build_ms=grid_build_ms,
          grid_build_timing_available=grid_build_ms is not None,
          total_ms=round((time.perf_counter() - action_started) * 1000, 3))
    _write_json(paths['page_fact'], capture)
    if proc.returncode == 0 and is_required_page_exit:
        state.pop('required_recovery_action', None)
        state.pop('family_traversal', None)
        _save_scan_state(paths, state)
    if proc.returncode == 0 and action == 'coordinate_click' and target_type in {'product_card', 'family_next', 'family_previous'}:
        candidate = _bind_product_detail_candidate(paths, capture, payload)
        if candidate:
            _save_last_product_detail_capture(paths, payload, candidate)
        if target_type in {'family_next', 'family_previous'}:
            traversal_after = state.get('family_traversal') if isinstance(state.get('family_traversal'), dict) else {}
            identity = traversal_after.get('identity') if isinstance(traversal_after.get('identity'), dict) else {}
            successor_frame = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
            if identity and successor_frame:
                identity['current_screenshot_path'] = successor_frame
                traversal_after['identity'] = identity
                state['family_traversal'] = traversal_after
        _save_scan_state(paths, state)
    if proc.returncode == 0 and action == 'scroll_store':
        _mark_successful_category_scroll(state, source_category)
        _save_scan_state(paths, state)
    elif proc.returncode == 0 and action == 'coordinate_click' and target_type == 'shop_category':
        _mark_category_visited(state, source_category)
        _save_scan_state(paths, state)
    elif proc.returncode == 0 and action == 'coordinate_click' and target_type == 'product_card':
        _mark_category_visited(state, source_category)
        _save_scan_state(paths, state)
    logout_verified = action == 'logout_account' and proc.returncode == 0 and _logout_capture_verified(capture)
    terminal = logout_verified
    apply_result: dict[str, Any] | None = None
    launch_notice_result: dict[str, Any] | None = None
    if terminal:
        if existing_apply_result:
            apply_result = existing_apply_result
            launch_notice_result = {
                'ok': True,
                'sent': False,
                'skipped': True,
                'reason': 'catalog_already_applied',
            }
        else:
            apply_result, launch_notice_result = _finalize_completed_catalog_run(paths, run_id)
    result = {
        'ok': proc.returncode == 0,
        'status': (
            'store_page_logout_unverified'
            if action == 'logout_account' and proc.returncode == 0 and not logout_verified
            else (
                'store_page_action_executed' if proc.returncode == 0 else 'store_page_action_failed'
            )
        ),
        'run_id': run_id,
        'action': action,
        'runner_action': command.get('action'),
        'returncode': int(proc.returncode),
        'stdout_tail': proc.stdout[-1000:],
        'stderr_tail': proc.stderr[-1000:],
        'store_action_result': action_result if isinstance(action_result, dict) else {},
        'terminal': terminal,
        'apply_result': apply_result,
        'launch_notice_result': launch_notice_result,
        '_openclaw_tool_result_bridge': bridge_for_capture(
            capture,
            state=state,
            last_action=action,
            source_category=source_category,
        ),
    }
    _append_command_history(paths, command, result)
    write_runner_status(paths['status'], result)
    if terminal:
        clear_active_run(run_id)
    return result


def _main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--dispatch', required=True)
    parser.add_argument('--wait-launch-seconds', type=int, default=90)
    args = parser.parse_args()
    dispatch = json.loads(Path(args.dispatch).read_text(encoding='utf-8'))
    if not isinstance(dispatch, dict):
        raise SystemExit('dispatch must be a JSON object')
    result = run_login_and_submit(dispatch, wait_launch_seconds=args.wait_launch_seconds)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if bool(result.get('started')) and int(result.get('login_returncode') or 0) == 0 else 1


if __name__ == '__main__':
    raise SystemExit(_main())
