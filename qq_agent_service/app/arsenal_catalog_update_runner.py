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
from qq_agent_service.app.qqma_recharge_dispatcher import (
    MAIN_CONTROL_PROMPT_MODE,
    _pin_recharge_session_direct_image_model,
)
from qq_agent_service.app.qqma_recharge_main_control_rules import (
    canonicalize_shop_scroll_decision,
    qqma_main_control_pre_shop_rulebook_lines,
    qqma_main_control_shop_category_rulebook_lines,
)
from qq_agent_service.app.qqma_recharge_login_worker import (
    _capture_main_control_first_post_login_frame,
    _observe_current_page,
    _persist_capture_metadata_enrichment,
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
# Stable direct QQManagerAgent main-control lane.  Per-run isolation lives
# only in dispatch/state/artifact records and prompts; run_id must never enter
# this session key or its conversation lane.
CATALOG_SESSION_KEY_PREFIX = 'agent:qqmanageragent:arsenal-catalog-update'
CATALOG_SESSION_SUBMIT_TIMEOUT_SECONDS = 12
CATALOG_SESSION_PERSISTENT_UNAVAILABLE_RETRY_COUNT = 2
CATALOG_SESSION_PERSISTENT_UNAVAILABLE_RETRY_DELAY_SECONDS = 1.0
GRID_JSON_VISIBILITY_RETRY_COUNT = 4
GRID_JSON_VISIBILITY_RETRY_DELAY_SECONDS = 0.15
# The canonical shop layout is a 16x24 QQMA grid.  The fixed left rail occupies
# columns C01-C03; product cards begin at C04.  Keep this geometry backend-owned
# so a same-frame rail cell cannot be misrouted as a product-card click.
SHOP_CATEGORY_RAIL_GRID_COLUMNS = frozenset({1, 2, 3})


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
    visual_grid = _visual_grid_for_screenshot(native_screenshot_path)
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
        {
            'sku': str(item.get('sku') or '').strip(),
            'category': _category_key(str(item.get('category') or '')),
            'observed_source_category': _category_key(str(item.get('observed_source_category') or item.get('category') or '')),
            'name': str(item.get('name') or '').strip(),
            'usd_price': item.get('usd_price'),
        }
        for item in (state.get('observed_existing_products') or [])
        if isinstance(item, dict) and str(item.get('sku') or '').strip()
    ]
    pending_product_clicks = [
        {
            'source_category': _category_key(str(item.get('source_category') or '')),
            'product_title': str(item.get('product_title') or '').strip(),
            'price_text': str(item.get('price_text') or '').strip(),
            'reason': str(item.get('reason') or '').strip(),
        }
        for item in (state.get('pending_product_clicks') or [])
        if isinstance(item, dict) and str(item.get('product_title') or '').strip()
    ]
    awaiting = _awaiting_product_recording(state)
    family = _family_traversal(state)
    required_family = state.get('required_family_recording') if isinstance(state.get('required_family_recording'), dict) else {}
    return {
        'current_category': current_category,
        'current_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(current_category, current_category),
        'completed_categories': completed,
        'completed_category_labels': [TARGET_CATEGORY_LABEL_BY_KEY.get(key, key) for key in completed],
        'observed_existing_products': observed_existing[-12:],
        'pending_product_clicks': pending_product_clicks[-8:],
        'awaiting_product_recording': {
            'source_category': _category_key(str(awaiting.get('source_category') or '')),
            'product_title': str(awaiting.get('product_title') or '').strip(),
            'price_text': str(awaiting.get('price_text') or '').strip(),
            'reason': str(awaiting.get('reason') or '').strip(),
        } if awaiting else {},
        'family_traversal': family or {},
        'required_family_recording': required_family,
        'required_recovery_action': str(state.get('required_recovery_action') or ''),
        'category_start_status': {
            key: dict(value)
            for key, value in (state.get('category_start_status') or {}).items()
            if key in TARGET_CATEGORIES and isinstance(value, dict)
        },
        'next_target_category': next_category,
        'next_target_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(next_category, next_category),
        'last_action': str(last_action or ''),
        'last_completed_category': source_key if str(last_action or '') == 'category_complete' else '',
        'last_completed_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(source_key, source_key) if str(last_action or '') == 'category_complete' else '',
    }


_TURN_VISUAL_CONTRACT = (
    'After every tool result, the next action MUST use only the newest type=image grid screenshot in that same result as visual evidence. '
    'First reclassify the current page from that frame, then choose a control that is actually visible in that frame. '
    'Never carry forward an expected next page, historical screenshot, remembered coordinate, or plan-only continuation. '
    'If the action leaves the page unchanged, treat the newest frame as authoritative and re-judge; never assume success.'
)


def _bridge_tool_guidance(scan_progress: dict[str, Any]) -> str:
    guidance = (
        _TURN_VISUAL_CONTRACT + ' The grid overlay is the only visual frame. For coordinate_click, provide only a same-frame grid_cell; the backend binds the latest capture/grid. '
        'Only scan product cards inside the current target category: 当红爆款 / 优惠 / 坦克 / 集装箱. '
        'At 资源/金币/高级账号/单人优惠 or another non-target section, category_complete the prior target category; do not open product details. '
        'Every target category must first reach category_start_verified from its visible central category title. '
        'First inspect the current stable frame: if the expected central title is visible, the backend verifies the start without scrolling; otherwise use scroll_store with wheel_delta=-1800. The backend rechecks the latest frame and protects the start gate.'
    )
    if scan_progress.get('required_recovery_action') == 'page_exit':
        guidance += ' Recovery gate is active: call exactly one same-frame coordinate_click using only its grid_cell; every other action is blocked.'
    if scan_progress.get('last_action') == 'family_member_invalid':
        guidance += (
            ' Retry the visible family control by clicking the same-frame grid_cell that contains the 下一个/上一个 label, and name that direction in reason (family_next or family_previous); '
            'do not attach recording facts or grid data to this movement call. Product facts belong only to recording_product; when recording, retain the visible USD/EUR cash offer price and put gold/resource amounts in contents.'
        )
    if scan_progress.get('last_action') == 'category_complete':
        completed_label = str(scan_progress.get('last_completed_category_label') or '').strip()
        next_label = str(scan_progress.get('next_target_category_label') or '').strip()
        if next_label:
            guidance += (
                f' Last result already marked {completed_label} complete; do not call category_complete for {completed_label} again. '
                f'Next action: if the shop left rail is not visible, use coordinate_click with the current-frame shop-entry grid_cell; then use coordinate_click with the current-frame category grid_cell for {next_label}.'
            )
        else:
            guidance += (
                f' Last result already marked {completed_label} complete and all target categories are complete; '
                'next action: if lobby/login is not visible, use coordinate_click with the grid_cell of the visible upper-left X/back-arrow control to return to garage; '
                'only call logout_account after lobby/login is visible.'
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
    if scan_progress.get('pending_product_clicks'):
        guidance += (
            ' pending_product_clicks contains new USD product_card attempts that failed before details opened; '
            'do not call category_complete until each pending product is retried with action=coordinate_click using only the current page_type and same-frame grid_cell, or recorded from its detail page.'
        )
    required_family = scan_progress.get('required_family_recording') if isinstance(scan_progress.get('required_family_recording'), dict) else {}
    family = scan_progress.get('family_traversal') if isinstance(scan_progress.get('family_traversal'), dict) else {}
    if required_family:
        mode = str(required_family.get('display_mode') or '').strip()
        if mode == 'all_visible':
            guidance += (
                ' Backend OCR found multiple visible USD-price/xN specification pairs on this same detail frame. '
                'The rejected normal-product recording must be retried now as is_family_product=true with family_display_mode=all_visible and every visible member copied once in screen order; do not click a specification or payment control.'
            )
        elif mode == 'paged_next':
            guidance += (
                ' Backend OCR found an independent 下一个/上一个 family control on this same detail frame. '
                'Do not retry as a normal product; start/continue paged_next traversal by clicking that current-frame labelled control with reason family_next or family_previous.'
            )
    elif family and family.get('family_complete'):
        guidance += (
            ' family_traversal is closed for paged_next; record once with family_display_mode=paged_next and family_members set to family_traversal.observed_members copied exactly. all_visible is the no-click path: record once from the current detail with family_display_mode=all_visible and do not navigate.'
        )
    elif family:
        guidance += (
            ' family_traversal is active only for paged_next; continue its recorded direction only by clicking a current-frame independent 下一个/上一个 label control until family_traversal_complete. Never use a specification, price, or purchase button as navigation. '
            'Use the visible USD/EUR cash offer as price_text; gold/resource numbers belong in contents and are not a member price. If all family members are already visible, do not traverse: record all_visible once.'
        )
    elif scan_progress.get('awaiting_product_recording'):
        guidance += (
            ' awaiting_product_recording means a new USD detail is open: submit recording_product with the current detail facts; do not navigate or scan until the backend closes the recording gate.'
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
    enrich_with_ocr: bool,
) -> dict[str, Any]:
    """Wait for the completed action to settle, then capture its tool-result frame."""
    capture = _observe_current_page(paths, enrich_with_ocr=enrich_with_ocr)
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


def _known_catalog_lines() -> list[str]:
    rows = arsenal_catalog_update_recording.known_product_summary(categories=TARGET_CATEGORIES)
    return [
        f"- {item['category']} | {item['name']} | ${float(item['usd_price']):.2f}"
        for item in rows
        if item.get('name')
    ]


def dispatch_message(dispatch: dict[str, Any], capture: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    facts, visual_grid = source_facts_for_capture(capture)
    grid_json = windows_native_path(visual_grid.get('grid_json')) if isinstance(visual_grid, dict) else ''
    overlay = str(visual_grid.get('overlay_image') or '').strip() if isinstance(visual_grid, dict) else ''
    lines = [
        '【QQMA arsenal catalog update task v2】',
        '唯一会话、单一 turn：QQMA 在当前 turn 内连续使用 arsenal_catalog_action，直到工具返回 terminal=true；不得等待外层 owner，也不得另开 turn 续跑。runner 对每次工具调用同步执行动作，等待界面稳定，重新截图，并把该截图直接作为本次工具结果返回。',
        'tool_names: arsenal_catalog_action',
        'Arsenal movement contract: every arsenal_catalog_action variant requires a non-empty reason explaining the current screenshot evidence and why QQMA chose it. waiting accepts action+page_type+reason; coordinate_click accepts action+page_type+grid_cell+reason; scroll_store accepts action+page_type+wheel_delta=-1800+reason. page_type is the actual QQMA page class classified from current_grid_source (garage/lobby/login, shop_page, product_detail_page, task/news/product_popup, push_product_page, payment_page, or loading_page; waiting_for_judgment is backend-only and must not be sent). The backend binds the latest capture/grid and resolves routing from this QQMA page fact before any generic capture page type. recording_product and category_complete retain only their genuinely required fact fields plus reason.',
        *qqma_main_control_pre_shop_rulebook_lines(),
        '军火库入店补充：车库/大厅可见时不要 waiting；shop_entry 只点当前帧右上绿色购物车主体内的 C23/C24 子格，避开右上红色礼物角标，禁止跨帧复用固定格子；若进入“经验/金币/资源兑换”页，page_exit 回车库并等待稳定帧后重新识别购物车主体，不要滚动资源页。',
        '家族商品唯一记录契约（canonical contract）：all_visible 仅在当前详情帧高置信识别出全部成员/规格/价格时使用；product_title 必须是“xxx系列”，顶层 price_text 可为空，family_members 非空且逐项填写可见 title/price，禁止点击任何规格、价格或支付控件，直接一次 recording_product。paged_next 仅在每页一个成员且当前帧明确有独立“下一个/上一个”标签控件时点击该控件闭环，规格/价格/支付控件永远不是导航，并按后端 observed traversal 提交 family_members。普通单品不带 mode/members 且必须提交当前详情 USD price；all_visible 成员截图由后端绑定当前详情，系统自动绑定各页截图，不要手填路径。所有记录带 source_category，contents 只写当前详情真实奖励行，未记录前禁止其他扫描动作。',
        '只做扫描记录；不要进入支付页；不要按单品目标检索。',
        '进入商店前若当前截图是登录后弹出的推送/活动/新闻商品弹窗，且能确认 USD，则先调用 arsenal_catalog_action(action=recording_product,source_category=推送) 记录；记录完成后再关闭弹窗。',
        '关闭弹窗使用 arsenal_catalog_action(action=coordinate_click,page_type=当前页面类型,grid_cell=当前截图可见关闭/返回控件)。',
        '扫描范围只限：当红爆款 / 优惠 / 坦克 / 集装箱；推送只在进入游戏后的弹出推送/活动/新闻商品弹窗中记录，不作为商店四栏目之后的第五个扫描栏目。',
        '四个栏目每次都必须从起点开始：切入栏目后先检查工具返回的当前稳定帧；若中央栏目标题已经出现，直接完成 category_start_verified；否则使用 scroll_store，且 wheel_delta 必须为 -1800。后端依据最新截图和扫描状态保护起点与边界。',
        _TURN_VISUAL_CONTRACT + ' 橙色高亮为当前商品栏；注入的最新 type=image grid 图同时用于页面重新分类与选择该帧真实可见的同帧 grid_cell。',
        '商品卡处理只有四类：1) 外层清晰 USD 且商品卡完整露出：点击详情页并按上述契约判断普通单品或家族；2) 外层清晰金币/免费/非现金标记：跳过；3) 商品卡在底部被裁切、价格未完整露出、或标题/价格下标被屏幕边缘遮挡：必须先 scroll_store 完整露出，不要点击进详情；4) 商品卡完整露出但无下标/无法确定 USD/金币/免费：点击详情页确认，不允许 category_complete。',
        '无下标/不确定但完整露出商品卡时，使用 arsenal_catalog_action(action=coordinate_click,page_type=shop_page,grid_cell=同帧格子)；详情页语义由后端根据最新截图和扫描状态推断。详情页若显示 USD，按 recording_product 规则处理。',
        '商品卡必须来自当前橙色高亮栏目；栏目与页面语义由后端从 canonical scan state 推断。若画面已进入非目标栏目，使用 category_complete 并提交其必要的栏目事实。',
        '已上架商品仍可点击并记录当前详情事实；扫描阶段不得凭不完整卡片标题/价格或模型判断跳过，最终化阶段统一按规范化记录与现有目录比对。',
        '优惠栏目下滑到“单人优惠”标题时，单人优惠不属于优惠栏目商品；视为优惠栏目结束，调用 arsenal_catalog_action(action=category_complete,source_category=优惠,boundary_status=next_section_single_offer)，不要点击单人优惠商品。',
        '每个栏目只有在中央栏目标题已触发 category_start_verified 后，才由 QQMA 从该起点向后扫描；到边界/重复屏/下个栏目标题后调用 arsenal_catalog_action(action=category_complete,source_category=...,boundary_status=...)，再切换下个栏目。未验证起点时后端拒绝完成栏目。',
        *qqma_main_control_shop_category_rulebook_lines(tool_name='arsenal_catalog_action', source_category_field='source_category'),
        '四个栏目都 category_complete 后，若当前页不是车库/登录页，先用 arsenal_catalog_action(action=coordinate_click,page_type=当前页面类型,grid_cell=当前截图左上区域可见←或X动态退出控件) 退回车库；系统自动绑定最新帧；只有车库/登录页可见后才调用 arsenal_catalog_action(action=logout_account)。',
        'terminal report => output exactly NO_REPLY。',
        f'run_id: {dispatch.get("run_id")}',
        f'target_categories: {", ".join(TARGET_CATEGORY_LABELS)}',
        f'first_grid_image: {overlay}',
        'coordinate_click uses the latest capture grid bound by the backend; never provide a grid path.',
    ]
    known_lines = _known_catalog_lines()
    if known_lines:
        lines.append('已上架 USD 商品清单；同栏目标题和价格同时匹配时跳过进详情，只标记 observed：')
        lines.extend(known_lines)
    return '\n'.join(lines) + '\n', _grid_image_facts(facts)


def submit_catalog_session(dispatch: dict[str, Any], capture: dict[str, Any], *, timeout_seconds: int = 12) -> dict[str, Any]:
    from qq_agent_service.app import model_backend

    run_id = str(dispatch.get('run_id') or '').strip()
    content, facts = dispatch_message(dispatch, capture)
    session_key = CATALOG_SESSION_KEY_PREFIX
    payload = {
        'task_type': TASK_TYPE,
        'run_id': run_id,
        'recharge_prompt_mode': MAIN_CONTROL_PROMPT_MODE,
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
    if submitted:
        _pin_recharge_session_direct_image_model(str(result.get('session_key') or session_key))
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
        'reason': 'catalog_single_turn_only',
    }

def run_login_and_submit(dispatch: dict[str, Any], *, wait_launch_seconds: int = 90) -> dict[str, Any]:
    run_id = str(dispatch.get('run_id') or '').strip()
    paths = artifact_paths(run_id)
    paths['task_root'].mkdir(parents=True, exist_ok=True)
    account = dispatch.get('wotb_account') if isinstance(dispatch.get('wotb_account'), dict) else {}
    server_hint = str(account.get('server') or DEFAULT_SERVER).strip().lower() or DEFAULT_SERVER
    username, password, server = _credentials_for_run(run_id, server=server_hint)
    safe_dispatch = build_dispatch(
        run_id=run_id,
        email=username,
        password=password,
        operator_user_id=str(dispatch.get('operator_user_id') or dispatch.get('user_id') or DEFAULT_OPERATOR_USER_ID),
        server=server,
    )
    _write_json(paths['dispatch'], safe_dispatch)
    set_active_run(run_id, paths)
    if not username or not password:
        status = {
            'run_id': run_id,
            'task_type': TASK_TYPE,
            'started': False,
            'submitted': False,
            'reason': 'missing_arsenal_catalog_update_credentials',
            'updated_at': datetime.now(timezone.utc).isoformat(),
        }
        write_runner_status(paths['status'], status)
        clear_active_run(run_id)
        audit('arsenal_catalog_update_runner_credentials_missing', run_id=run_id)
        return {'started': False, 'run_id': run_id, 'task_id': run_id, 'submitted': False, 'reason': 'missing_arsenal_catalog_update_credentials'}

    login = _run_windows_login(
        username=username,
        password=password,
        target_server=server,
        timing_path=paths['timing'],
        wait_launch_seconds=wait_launch_seconds,
        agent_review_path=paths['login_agent_review'],
        launch_game=True,
    )
    if login.returncode != 0:
        status = {
            'run_id': run_id,
            'task_type': TASK_TYPE,
            'login_returncode': int(login.returncode),
            'login_stdout_tail': login.stdout[-1000:],
            'login_stderr_tail': login.stderr[-1000:],
            'first_capture_ready': False,
            'submitted': False,
            'reason': 'login_failed',
            'updated_at': datetime.now(timezone.utc).isoformat(),
        }
        write_runner_status(paths['status'], status)
        clear_active_run(run_id)
        audit('arsenal_catalog_update_runner_login_failed', run_id=run_id, login_returncode=int(login.returncode))
        return {
            'started': True,
            'run_id': run_id,
            'task_id': run_id,
            'login_returncode': int(login.returncode),
            'submitted': False,
            'reason': 'login_failed',
        }

    post_login = _capture_main_control_first_post_login_frame(safe_dispatch, paths)
    capture = _post_login_observation_capture(post_login)
    if not capture:
        capture = _observe_current_page(paths, enrich_with_ocr=False)
    _write_json(paths['page_fact'], capture)
    status = {
        'run_id': run_id,
        'task_type': TASK_TYPE,
        'login_returncode': int(login.returncode),
        'login_stdout_tail': login.stdout[-1000:],
        'login_stderr_tail': login.stderr[-1000:],
        'first_capture_ready': bool(capture.get('screenshot_path') or capture.get('metadata_path')),
        'main_control_first_capture': post_login,
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }
    submit: dict[str, Any] = {'submitted': False, 'reason': 'first_capture_not_ready'}
    if status['first_capture_ready']:
        submit = submit_catalog_session(safe_dispatch, capture)
        status['session'] = submit
    write_runner_status(paths['status'], status)
    audit('arsenal_catalog_update_runner_submitted', run_id=run_id, submitted=bool(submit.get('submitted')), reason=str(submit.get('reason') or ''))
    return {'started': True, 'run_id': run_id, 'task_id': run_id, 'login_returncode': int(login.returncode), 'submitted': bool(submit.get('submitted')), 'session': submit}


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
    set_active_run(update_run_id, paths)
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
    """Promote the just-opened product-card frame through the canonical OCR path."""
    if not isinstance(capture, dict):
        return {}
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot:
        return {}
    candidate = dict(capture)
    candidate['page_type'] = 'product_detail_page'
    candidate['source_category'] = _category_key(str(payload.get('source_category') or ''))
    # Build the grid in this canonical bind step.  The later bridge also
    # builds one, but it runs after this helper and must not be our identity
    # source or timing dependency.
    visual_grid = _visual_grid_for_screenshot(screenshot)
    grid_json = str(visual_grid.get('grid_json') or '').strip() if isinstance(visual_grid, dict) and visual_grid.get('ok') else ''
    if not grid_json:
        return {}
    candidate['grid_json'] = grid_json
    enriched = _enrich_bound_detail_capture(paths, candidate)
    if not isinstance(enriched, dict) or enriched.get('_family_identity_blocker'):
        return {}
    if str(enriched.get('screenshot_path') or enriched.get('image_path') or '').strip() != screenshot:
        return {}
    enriched['page_type'] = 'product_detail_page'
    return enriched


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


def _pending_product_key(*, source_category: str, title: str, price_text: str) -> str:
    return '|'.join([
        _category_key(source_category),
        re.sub(r'\s+', ' ', str(title or '').strip()).casefold(),
        re.sub(r'\s+', '', str(price_text or '').strip()).casefold(),
    ])


def _pending_product_from_payload(payload: dict[str, Any], *, reason: str) -> dict[str, Any] | None:
    source_category = _category_key(str(payload.get('source_category') or ''))
    title = str(payload.get('product_title') or payload.get('visible_product_title') or '').strip()
    price_text = str(payload.get('price_text') or '').strip()
    if source_category not in TARGET_CATEGORIES or not title:
        return None
    return {
        'key': _pending_product_key(source_category=source_category, title=title, price_text=price_text),
        'source_category': source_category,
        'product_title': title,
        'price_text': price_text,
        'reason': reason,
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }


def _add_pending_product_click(state: dict[str, Any], pending: dict[str, Any] | None) -> None:
    if not pending:
        return
    items = [item for item in state.get('pending_product_clicks') or [] if isinstance(item, dict)]
    key = str(pending.get('key') or '')
    items = [item for item in items if str(item.get('key') or '') != key]
    items.append(pending)
    state['pending_product_clicks'] = items


def _clear_pending_product_click(state: dict[str, Any], payload: dict[str, Any]) -> None:
    pending = _pending_product_from_payload(payload, reason='')
    if not pending:
        return
    key = str(pending.get('key') or '')
    items = [
        item for item in state.get('pending_product_clicks') or []
        if isinstance(item, dict) and str(item.get('key') or '') != key
    ]
    if items:
        state['pending_product_clicks'] = items
    else:
        state.pop('pending_product_clicks', None)


def _set_awaiting_product_recording(state: dict[str, Any], payload: dict[str, Any]) -> None:
    pending = _pending_product_from_payload(payload, reason='recording_product_required_after_detail_open')
    if pending:
        state['awaiting_product_recording'] = pending


def _awaiting_product_recording(state: dict[str, Any]) -> dict[str, Any] | None:
    awaiting = state.get('awaiting_product_recording')
    if isinstance(awaiting, dict) and (
        str(awaiting.get('product_title') or '').strip()
        or str(awaiting.get('detail_frame_key') or '').strip()
    ):
        return awaiting
    return None


def _family_traversal(state: dict[str, Any]) -> dict[str, Any] | None:
    traversal = state.get('family_traversal')
    return traversal if isinstance(traversal, dict) and str(traversal.get('family_title') or '').strip() else None


def _current_detail_screenshot_path(paths: dict[str, Path]) -> str:
    try:
        capture = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
    except Exception:
        return ''
    if not isinstance(capture, dict):
        return ''
    return str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()


def _family_member_from_payload(paths: dict[str, Path], payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    member, reason = arsenal_catalog_update_recording.normalize_family_member({
        'title': payload.get('product_title') or payload.get('visible_product_title'),
        'price_text': payload.get('price_text'),
        'contents': payload.get('contents'),
        'labels': payload.get('labels'),
        'remaining_delist_time': payload.get('remaining_delist_time'),
        'screenshot_path': _current_detail_screenshot_path(paths),
    })
    return member, reason


FAMILY_NAVIGATION_REQUIRED_FIELDS = (
    'product_title',
    'price_text',
    'labels',
    'contents',
    'remaining_delist_time',
    'source_category',
)


def _missing_family_navigation_fields(payload: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    for field in FAMILY_NAVIGATION_REQUIRED_FIELDS:
        value = payload.get(field)
        if field in {'labels', 'contents'}:
            if not isinstance(value, list):
                missing.append(field)
        elif field == 'remaining_delist_time':
            if field not in payload or not isinstance(value, str):
                missing.append(field)
        elif not str(value or '').strip():
            missing.append(field)
    return missing


def _new_family_traversal(awaiting: dict[str, Any], target_type: str) -> dict[str, Any]:
    return {
        'family_title': str(awaiting.get('product_title') or '').strip(),
        'source_category': _category_key(str(awaiting.get('source_category') or '')),
        'entry_card_title': str(awaiting.get('product_title') or '').strip(),
        'entry_card_price': str(awaiting.get('price_text') or '').strip(),
        'navigation_direction': target_type,
        'current_member': {},
        'observed_members': [],
        'visited_member_keys': [],
        'start_member_key': '',
        'navigation_count': 0,
        'family_complete': False,
        'max_navigation_count': arsenal_catalog_update_recording.MAX_FAMILY_NAVIGATION_COUNT,
    }


def _family_navigation_preflight(
    paths: dict[str, Path],
    state: dict[str, Any],
    awaiting: dict[str, Any],
    payload: dict[str, Any],
    target_type: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    missing_fields = _missing_family_navigation_fields(payload)
    if missing_fields:
        return None, {
            'status': 'family_member_invalid',
            'reason': 'family_navigation_missing_required_fields',
            'missing_fields': missing_fields,
        }
    source_category = _category_key(str(payload.get('source_category') or ''))
    if source_category != _category_key(str(awaiting.get('source_category') or '')):
        return None, {'status': 'family_member_invalid', 'reason': 'family_source_category_mismatch'}
    member, reason = _family_member_from_payload(paths, payload)
    if not member:
        return None, {'status': 'family_member_invalid', 'reason': reason}
    existing_traversal = _family_traversal(state)
    if not existing_traversal and arsenal_catalog_update_recording.run_already_recorded_product(
        paths['task_root'].name,
        product_title=member.get('title'),
        price_text=member.get('price_text'),
    ):
        state.pop('awaiting_product_recording', None)
        state.pop('family_traversal', None)
        _save_scan_state(paths, state)
        return None, {
            'status': 'family_entry_reopened_recorded_product',
            'reason': 'current detail is already recorded in this run; the claimed product card did not open',
            'recovery_action': 'page_exit',
        }
    traversal = dict(existing_traversal or _new_family_traversal(awaiting, target_type))
    if str(traversal.get('navigation_direction') or '') != target_type:
        return None, {'status': 'family_navigation_direction_mismatch', 'reason': 'use one navigation direction for the complete family loop'}
    member_key = arsenal_catalog_update_recording.family_member_key(member)
    start_key = str(traversal.get('start_member_key') or '')
    visited = [str(item) for item in traversal.get('visited_member_keys') or []]
    if member_key in visited:
        if member_key != start_key:
            return None, {'status': 'family_navigation_cycle_invalid', 'reason': 'repeated_non_start_family_member'}
        traversal['current_member'] = member
        traversal['family_complete'] = True
        state['family_traversal'] = traversal
        _save_scan_state(paths, state)
        return traversal, {
            'status': 'family_traversal_complete',
            'family_complete': True,
            'family_members': traversal.get('observed_members') or [],
        }
    if len(visited) >= int(traversal.get('max_navigation_count') or arsenal_catalog_update_recording.MAX_FAMILY_NAVIGATION_COUNT):
        return None, {'status': 'family_navigation_limit_reached', 'reason': 'family_loop_did_not_close'}
    if not start_key:
        traversal['start_member_key'] = member_key
    traversal['current_member'] = member
    traversal['observed_members'] = [*list(traversal.get('observed_members') or []), member]
    traversal['visited_member_keys'] = [*visited, member_key]
    return traversal, None


_USD_DETAIL_PRICE_RE = re.compile(r'^\$[0-9]+(?:\.[0-9]{2})?$')
_DETAIL_QUANTITY_RE = re.compile(r'^[x×][0-9]+$', re.IGNORECASE)


def _family_visual_evidence(capture: dict[str, Any]) -> dict[str, Any] | None:
    """Detect only high-confidence repeated price/quantity pairs in one bound frame."""
    if not isinstance(capture, dict) or capture.get('_family_identity_blocker'):
        return None
    words = capture.get('ocr_words') if isinstance(capture.get('ocr_words'), list) else []
    if not words:
        return None
    image_size = capture.get('image_size') if isinstance(capture.get('image_size'), (list, tuple)) else []
    height = float(capture.get('image_height') or capture.get('height') or (image_size[1] if len(image_size) >= 2 else 0) or 0)
    parsed: list[tuple[str, tuple[float, float, float, float], dict[str, Any]]] = []
    for word in words:
        if not isinstance(word, dict):
            continue
        text = re.sub(r'\s+', '', str(word.get('text') or ''))
        rect = _ocr_word_rect(word)
        if not text or not rect:
            continue
        # Bottom detail offers only; when dimensions are absent use the lower
        # half of the observed OCR extent rather than guessing from body text.
        parsed.append((text, rect, word))
    if not parsed:
        return None
    max_bottom = max(rect[3] for _, rect, _ in parsed)
    bottom_y = height * .55 if height > 0 else min(rect[1] for _, rect, _ in parsed) + (max_bottom - min(rect[1] for _, rect, _ in parsed)) * .45
    prices = [(text, rect, word) for text, rect, word in parsed if _USD_DETAIL_PRICE_RE.fullmatch(text) and rect[1] >= bottom_y]
    quantities = [(text, rect, word) for text, rect, word in parsed if _DETAIL_QUANTITY_RE.fullmatch(text) and rect[1] >= bottom_y]
    # Pair by the same visual column, not merely by a small absolute y
    # distance.  The real detail frame places prices around y=1099 and
    # quantities around y=1195 (a 96px gap), while reward ranges are above and
    # intentionally excluded by the exact xN quantity grammar.
    pairs: list[dict[str, Any]] = []
    used_quantities: set[int] = set()
    for price, pr, _ in sorted(prices, key=lambda item: (item[1][0], item[1][1])):
        pcx, pcy = (pr[0] + pr[2]) / 2, (pr[1] + pr[3]) / 2
        candidates = []
        for quantity_index, (quantity, qr, _) in enumerate(quantities):
            if quantity_index in used_quantities:
                continue
            qcx, qcy = (qr[0] + qr[2]) / 2, (qr[1] + qr[3]) / 2
            vertical_gap = qcy - pcy
            horizontal_gap = abs(qcx - pcx)
            max_height = max(pr[3] - pr[1], qr[3] - qr[1])
            if 0 < vertical_gap <= max(140.0, max_height * 4.0) and horizontal_gap <= max(100.0, max_height * 2.0):
                candidates.append((horizontal_gap, vertical_gap, quantity_index, quantity, qr))
        if candidates:
            _, _, quantity_index, quantity, qr = min(candidates)
            used_quantities.add(quantity_index)
            pairs.append({'price': price, 'quantity': quantity, 'price_box': list(pr), 'quantity_box': list(qr), 'column': round(((pr[0] + pr[2]) / 2) / 100)})
    columns = {item['column'] for item in pairs}
    if len(pairs) < 2 or len(columns) < 2:
        return None
    return {'display_mode': 'all_visible', 'pairs': pairs, 'pair_count': len(pairs), 'distinct_columns': len(columns), 'source': 'bound_detail_ocr'}


def _family_members_from_visual_evidence(capture: dict[str, Any], evidence: dict[str, Any]) -> list[dict[str, str]]:
    title, _ = _detail_outer_facts(capture)
    base = re.sub(r'\s*(?:x|×)\s*\d+.*$', '', title, flags=re.I).strip()
    if not base:
        base = title
    if not base:
        return []
    return [
        {'title': f"{base} {str(pair['quantity']).lower()}", 'price_text': pair['price']}
        for pair in evidence.get('pairs') or []
    ]


def _family_paged_visual_evidence(capture: dict[str, Any]) -> dict[str, Any] | None:
    """Accept navigation only when an exact label is a separately boxed control."""
    controls = capture.get('click_targets') if isinstance(capture.get('click_targets'), list) else []
    for item in controls:
        if not isinstance(item, dict):
            continue
        text = re.sub(r'\s+', '', str(item.get('text') or item.get('label') or '')).casefold()
        if text not in {'下一个', '上一个', 'next', 'previous', 'prev'} or not _ocr_word_rect(item):
            continue
        return {'display_mode': 'paged_next', 'direction': text, 'control_box': list(_ocr_word_rect(item)), 'source': 'bound_detail_control_ocr'}
    # OCR engines do not always promote button labels into click_targets. On a
    # backend-bound product-detail frame, an exact high-confidence standalone
    # navigation label is still authoritative; substrings in prose do not
    # match this branch.
    words = capture.get('ocr_words') if isinstance(capture.get('ocr_words'), list) else []
    for item in words:
        if not isinstance(item, dict):
            continue
        text = re.sub(r'\s+', '', str(item.get('text') or '')).casefold()
        rect = _ocr_word_rect(item)
        try:
            confidence = float(item.get('confidence') or 0)
        except (TypeError, ValueError):
            confidence = 0
        if text in {'下一个', '上一个', 'next', 'previous', 'prev'} and rect and confidence >= 85:
            return {'display_mode': 'paged_next', 'direction': text, 'control_box': list(rect), 'source': 'bound_detail_exact_label_ocr'}
    return None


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


def validate_recording_product_against_awaiting(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    requested_run_id = str(run_id or '').strip()
    if not requested_run_id:
        return {'ok': True}
    state = _load_scan_state(artifact_paths(requested_run_id))
    awaiting = _awaiting_product_recording(state)
    traversal = _family_traversal(state)
    family_mode = str(payload.get('family_display_mode') or '').strip()
    if bool(payload.get('is_family_product')):
        if family_mode == 'all_visible':
            if not awaiting:
                return {'ok': False, 'reason': 'family_recording_requires_awaiting_product'}
            if traversal:
                return {'ok': False, 'reason': 'all_visible_must_not_use_family_traversal'}
            payload_category = _category_key(str(payload.get('source_category') or ''))
            if payload_category != _category_key(str(awaiting.get('source_category') or '')):
                return {'ok': False, 'reason': 'family_source_category_mismatch'}
            paths = artifact_paths(requested_run_id)
            bound_capture = _current_bound_detail_capture(paths)
            if not bound_capture:
                return {'ok': False, 'reason': 'family_current_detail_capture_required'}
            capture_category = _category_key(str(bound_capture.get('source_category') or bound_capture.get('product_source_category') or ''))
            if capture_category and capture_category != payload_category:
                return {'ok': False, 'reason': 'family_bound_detail_source_category_mismatch'}
            enriched = _enrich_bound_detail_capture(paths, bound_capture)
            evidence = _family_visual_evidence(enriched)
            if not evidence or evidence.get('display_mode') != 'all_visible':
                return {'ok': False, 'reason': 'family_high_confidence_all_visible_evidence_required'}
            expected_members = _family_members_from_visual_evidence(enriched, evidence)
            if not expected_members:
                return {'ok': False, 'reason': 'family_title_required_from_current_detail'}
            received_members = payload.get('family_members') if isinstance(payload.get('family_members'), list) else []
            normalized_received = [
                {
                    'title': re.sub(r'\s*[x×]\s*(\d+)\s*$', r' x\1', str(item.get('title') or item.get('product_title') or '').strip(), flags=re.I),
                    'price_text': str(item.get('price_text') or item.get('price') or '').strip(),
                }
                for item in received_members if isinstance(item, dict)
            ]
            if expected_members and normalized_received != expected_members:
                return {
                    'ok': False,
                    'reason': 'family_members_do_not_match_current_detail',
                    'expected_family_members': expected_members,
                }
            return {'ok': True, 'family_evidence': evidence}
        if not awaiting or not traversal or not bool(traversal.get('family_complete')):
            return {'ok': False, 'reason': 'family_traversal_not_complete'}
        parent_matches = (
            str(payload.get('product_title') or '').strip() == str(traversal.get('family_title') or '').strip()
            and _category_key(str(payload.get('source_category') or '')) == str(traversal.get('source_category') or '')
            and arsenal_catalog_update_recording._price_matches(payload.get('price_text'), traversal.get('entry_card_price'))
        )
        if not parent_matches:
            return {'ok': False, 'reason': 'family_parent_does_not_match_entry_card'}
        received_members = payload.get('family_members') if isinstance(payload.get('family_members'), list) else []
        observed_members = traversal.get('observed_members') if isinstance(traversal.get('observed_members'), list) else []
        if received_members != observed_members:
            return {
                'ok': False,
                'reason': 'family_members_do_not_match_observed',
                'expected_family_members': observed_members,
            }
        return {'ok': True}
    if not bool(payload.get('is_family_product')):
        paths = artifact_paths(requested_run_id)
        bound_capture = _current_bound_detail_capture(paths)
        if isinstance(bound_capture, dict):
            screenshot = str(bound_capture.get('screenshot_path') or bound_capture.get('image_path') or '').strip()
            # Enrichment is deliberately gated by screenshot/grid identity.
            enriched = _enrich_bound_detail_capture(paths, bound_capture) if screenshot else bound_capture
            evidence = _family_visual_evidence(enriched) or _family_paged_visual_evidence(enriched)
            if evidence:
                state['required_family_recording'] = {
                    'status': 'required_family_recording', 'evidence': evidence,
                    'display_mode': evidence.get('display_mode'), 'updated_at': datetime.now(timezone.utc).isoformat(),
                }
                _save_scan_state(paths, state)
                return {
                    'ok': False, 'recorded': False, 'status': 'family_recording_required',
                    'reason': 'family_visual_evidence_requires_family',
                    'required_family_display_mode': evidence.get('display_mode'),
                    'family_evidence': evidence,
                }
    if not awaiting:
        return {'ok': True}
    if traversal:
        return {'ok': False, 'reason': 'family_recording_required'}
    recorded = _pending_product_from_payload(payload, reason='')
    if recorded and str(awaiting.get('key') or '') == str(recorded.get('key') or ''):
        return {'ok': True}
    expected = {
        'product_title': str(awaiting.get('product_title') or '').strip(),
        'price_text': str(awaiting.get('price_text') or '').strip(),
        'source_category': _category_key(str(awaiting.get('source_category') or '')),
    }
    received = {
        'product_title': str(payload.get('product_title') or payload.get('visible_product_title') or '').strip(),
        'price_text': str(payload.get('price_text') or '').strip(),
        'source_category': _category_key(str(payload.get('source_category') or '')),
    }
    return {
        'ok': False,
        'reason': 'recording_product_must_match_latest_detail',
        'message': (
            'recording_product must use the latest opened detail page facts; '
            f"expected product_title={expected['product_title']!r}, price_text={expected['price_text']!r}, "
            f"source_category={expected['source_category']!r}; do not reuse a previous product payload"
        ),
        'expected_product': expected,
        'received_product': received,
    }


def _clear_awaiting_product_recording(state: dict[str, Any], payload: dict[str, Any]) -> None:
    awaiting = _awaiting_product_recording(state)
    if not awaiting:
        return
    if str(payload.get('family_display_mode') or '').strip() == 'all_visible' and bool(payload.get('is_family_product')):
        # all_visible intentionally has a series parent and empty top-level
        # price, so its key cannot match the single-product entry card key.
        state.pop('awaiting_product_recording', None)
        state.pop('family_traversal', None)
        state.pop('required_family_recording', None)
        return
    recorded = _pending_product_from_payload(payload, reason='')
    if not recorded:
        return
    if str(awaiting.get('key') or '') == str(recorded.get('key') or ''):
        state.pop('awaiting_product_recording', None)
        state.pop('family_traversal', None)
        state.pop('required_family_recording', None)


def clear_awaiting_product_recording(run_id: str, payload: dict[str, Any]) -> None:
    requested_run_id = str(run_id or '').strip()
    if not requested_run_id:
        return
    paths = artifact_paths(requested_run_id)
    state = _load_scan_state(paths)
    _clear_awaiting_product_recording(state, payload)
    _clear_pending_product_click(state, payload)
    _save_scan_state(paths, state)


def recording_product_tool_result(result: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(result) if isinstance(result, dict) else {}
    run_id = str(enriched.get('run_id') or '').strip()
    if not run_id:
        return enriched
    paths = artifact_paths(run_id)
    state = _load_scan_state(paths)
    capture = _observe_current_page(paths, enrich_with_ocr=False)
    _write_json(paths['page_fact'], capture)
    enriched.setdefault('status', 'product_recorded' if enriched.get('recorded') else 'product_recording_rejected')
    enriched.setdefault('terminal', False)
    enriched['_openclaw_tool_result_bridge'] = bridge_for_capture(
        capture,
        state=state,
        last_action='recording_product',
        source_category=_category_key(str(enriched.get('source_category') or '')),
    )
    return enriched


def _pending_product_clicks_for_category(state: dict[str, Any], source_category: str) -> list[dict[str, Any]]:
    category = _category_key(source_category)
    return [
        item for item in state.get('pending_product_clicks') or []
        if isinstance(item, dict) and _category_key(str(item.get('source_category') or '')) == category
    ]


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
    if target_type == 'product_card':
        _add_pending_product_click(
            state,
            _pending_product_from_payload(payload, reason=f'coordinate_click_failed:{blocker}'),
        )
        _save_scan_state(paths, state)
    capture = _observe_current_page(paths, enrich_with_ocr=False)
    _write_json(paths['page_fact'], capture)
    result = {
        'ok': False,
        'status': 'invalid_coordinate_grid_json',
        'run_id': run_id,
        'action': action,
        'returncode': 2,
        'blocker': blocker,
        'pending_product_clicks': _pending_product_clicks_for_category(state, _category_key(str(payload.get('source_category') or ''))),
        '_openclaw_tool_result_bridge': bridge_for_capture(
            capture,
            state=state,
            last_action=action,
            source_category=_category_key(str(payload.get('source_category') or '')),
        ),
    }
    _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
    write_runner_status(paths['status'], result)
    return result


def _pending_category_transition_result(
    paths: dict[str, Path],
    state: dict[str, Any],
    run_id: str,
    action: str,
    payload: dict[str, Any],
    pending_category: str,
) -> dict[str, Any]:
    capture = _observe_current_page(paths, enrich_with_ocr=False)
    _write_json(paths['page_fact'], capture)
    result = {
        'ok': False,
        'status': 'category_transition_blocked_pending_product_click',
        'run_id': run_id,
        'action': action,
        'blocked_category': pending_category,
        'pending_product_clicks': _pending_product_clicks_for_category(state, pending_category),
        '_openclaw_tool_result_bridge': bridge_for_capture(
            capture,
            state=state,
            last_action='pending_product_click_blocked',
            source_category=pending_category,
        ),
    }
    _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
    write_runner_status(paths['status'], result)
    return result


def _recording_required_result(
    paths: dict[str, Path],
    state: dict[str, Any],
    run_id: str,
    action: str,
    payload: dict[str, Any],
    awaiting: dict[str, Any],
) -> dict[str, Any]:
    capture = _observe_current_page(paths, enrich_with_ocr=False)
    _write_json(paths['page_fact'], capture)
    result = {
        'ok': False,
        'status': 'recording_product_required',
        'run_id': run_id,
        'action': action,
        'awaiting_product_recording': awaiting,
        'reason': 'recording_product must be called for the opened USD product detail before continuing the catalog scan',
        '_openclaw_tool_result_bridge': bridge_for_capture(
            capture,
            state=state,
            last_action='awaiting_product_recording',
            source_category=_category_key(str(awaiting.get('source_category') or payload.get('source_category') or '')),
        ),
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
    capture = _observe_current_page(paths, enrich_with_ocr=False)
    _write_json(paths['page_fact'], capture)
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
        if isinstance(result, dict) and result.get('terminal') is True:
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


def _grid_cell_row(value: object) -> int:
    match = re.match(r'^\s*R(\d{1,2})C\d{1,2}(?::\d)?\s*$', str(value or ''), re.I)
    return int(match.group(1)) if match else 0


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
        if key in {'page_type', 'grid_json', 'grid_cell', 'window_rect', 'wheel_delta', 'target_type', 'source_category', 'product_title', 'visible_product_title', 'price_text', 'reason', 'waiting'}
    }
    bound_grid = str(payload.get('_bound_grid_json') or '').strip()
    if bound_grid:
        decision['grid_json'] = bound_grid
    if action == 'back_to_shop':
        runner_action = 'return_to_shop'
    elif action == 'abort_scan':
        runner_action = 'abort_with_report'
    else:
        runner_action = action
    if runner_action == 'close_page':
        runner_action = 'coordinate_click'
    if (
        runner_action == 'coordinate_click'
        and str(decision.get('target_type') or '').strip() == 'product_card'
        and _grid_cell_row(decision.get('grid_cell')) >= 15
    ):
        runner_action = 'scroll_store'
        decision['target_type'] = 'scroll_area'
        decision['reason'] = '底部裁切商品卡必须先 scroll_store 完整露出，不执行 product_card 点击。'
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
        if str(state.get('required_recovery_action') or '').strip() == 'page_exit':
            resolved['target_type'] = 'page_exit'
        else:
            awaiting = _awaiting_product_recording(state)
            traversal = state.get('family_traversal') if isinstance(state.get('family_traversal'), dict) else {}
            direction = str(traversal.get('navigation_direction') or '').strip()
            family_intent = _family_intent_direction(payload.get('reason')) if page_type == 'product_detail_page' else ''
            family_direction = _family_direction_from_bound_frame(capture, payload) if family_intent else ''
            if family_intent and not family_direction:
                resolved['_family_entry_blocker'] = str(
                    capture.get('_family_identity_blocker')
                    or 'same-frame family intent evidence mismatch'
                )
            if awaiting and direction in {'family_next', 'family_previous'}:
                resolved['target_type'] = direction
                resolved['source_category'] = _category_key(str(awaiting.get('source_category') or current_category))
            elif family_direction:
                title, price = _detail_outer_facts(capture)
                if not title or not price:
                    resolved['_family_entry_blocker'] = 'family_entry_detail_facts_unavailable'
                else:
                    resolved['target_type'] = family_direction
                    resolved['source_category'] = _category_key(
                        str(capture.get('source_category') or capture.get('product_source_category') or current_category)
                    )
                    if not awaiting:
                        state['awaiting_product_recording'] = {
                            'key': _pending_product_key(
                                source_category=resolved['source_category'], title=title, price_text=price,
                            ),
                            'source_category': resolved['source_category'],
                            'product_title': title,
                            'price_text': price,
                        }
            else:
                observed = _category_title_observation(capture)
                observed_category = _category_key(str(observed.get('category') or ''))
                completed = {_category_key(str(item)) for item in state.get('completed_categories') or []}
                next_category = next((key for key in TARGET_CATEGORIES if key not in completed), '')
                if page_type in {'product_detail_page', 'task_popup', 'news_popup', 'product_popup', 'push_product_page', 'payment_page'}:
                    resolved['target_type'] = 'page_exit'
                elif page_type in {'garage_page', 'lobby_page', 'login_page'}:
                    resolved['target_type'] = 'shop_entry'
                elif page_type == 'shop_page':
                    # Rail geometry is authoritative for category navigation. A
                    # resource/non-target central title must not turn a visible
                    # left-rail click into product_card; bind its category only
                    # from the canonical pending/current scan order.
                    if set(TARGET_CATEGORIES).issubset(completed):
                        # Once the scan is complete, the same top-left grid
                        # cells may contain the visible shop exit control.
                        # Completion owns this final exit; never ask for a
                        # nonexistent next category target.
                        resolved['target_type'] = 'page_exit'
                        resolved['source_category'] = ''
                    elif _is_shop_category_rail_cell(payload.get('grid_cell')):
                        resolved['target_type'] = 'shop_category'
                        resolved['source_category'] = _canonical_pending_category(state)
                    elif current_category in completed and next_category:
                        resolved['target_type'] = 'shop_category'
                        resolved['source_category'] = next_category
                    elif observed_category in TARGET_CATEGORIES and observed_category != current_category:
                        resolved['target_type'] = 'shop_category'
                        resolved['source_category'] = observed_category
                    else:
                        # A shop entry has no scan category yet. Bind the first
                        # product attempt to backend order (or the observed
                        # central title), never to caller/capture echoes.
                        pending_category = observed_category or (next_category if not current_category else current_category)
                        resolved['target_type'] = 'product_card'
                        resolved['source_category'] = pending_category
                elif not current_category and page_type in {'waiting_for_judgment', 'unknown', ''}:
                    resolved['target_type'] = 'shop_entry'
                elif current_category in completed and next_category:
                    resolved['target_type'] = 'shop_category'
                    resolved['source_category'] = next_category
                elif observed_category in TARGET_CATEGORIES and observed_category != current_category:
                    resolved['target_type'] = 'shop_category'
                    resolved['source_category'] = observed_category
                else:
                    resolved['target_type'] = 'product_card'
                    resolved['source_category'] = current_category
                    for key in ('product_title', 'visible_product_title', 'price_text'):
                        if capture.get(key) not in (None, ''):
                            resolved[key] = capture[key]
    elif action == 'scroll_store':
        observed = _category_title_observation(capture)
        observed_category = _category_key(str(observed.get('category') or ''))
        completed = {_category_key(str(item)) for item in state.get('completed_categories') or []}
        next_category = next((key for key in TARGET_CATEGORIES if key not in completed), '')
        resolved['source_category'] = current_category or observed_category or next_category
        resolved['wheel_delta'] = -1800
        if resolved['source_category'] in TARGET_CATEGORIES and not _category_start_verified(state, resolved['source_category']):
            resolved['target_type'] = 'category_start_reset'
    return resolved


def _completion_ready(payload: dict[str, Any], paths: dict[str, Path], *, run_id: str | None = None) -> bool:
    _ = payload
    return not _completion_blocker(paths, run_id=run_id)


def _completed_categories(paths: dict[str, Path]) -> set[str]:
    state = _load_scan_state(paths)
    return {_category_key(str(item)) for item in state.get('completed_categories') or [] if str(item).strip()}


def _completion_blocker(paths: dict[str, Path], *, run_id: str | None = None) -> str:
    state = _load_scan_state(paths)
    if _awaiting_product_recording(state):
        return 'recording_product_required'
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


def _mark_category_visited(state: dict[str, Any], source_category: str) -> None:
    if source_category not in TARGET_CATEGORIES:
        return
    state['current_category'] = source_category
    visited = set(state.get('visited_categories') or [])
    visited.add(source_category)
    state['visited_categories'] = sorted(visited)


def _category_start_entries(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    entries = state.get('category_start_status')
    if not isinstance(entries, dict):
        entries = {}
        state['category_start_status'] = entries
    return entries


def _begin_category_start(state: dict[str, Any], source_category: str) -> None:
    if source_category not in TARGET_CATEGORIES:
        return
    _mark_category_visited(state, source_category)
    entries = _category_start_entries(state)
    previous = entries.get(source_category) if isinstance(entries.get(source_category), dict) else {}
    entries[source_category] = {
        'status': 'pending',
        'expected_title': TARGET_CATEGORY_LABEL_BY_KEY[source_category],
        'reset_scroll_count': int(previous.get('reset_scroll_count') or 0),
    }


def _category_start_verified(state: dict[str, Any], source_category: str) -> bool:
    entries = state.get('category_start_status')
    entry = entries.get(source_category) if isinstance(entries, dict) else None
    return isinstance(entry, dict) and str(entry.get('status') or '') == 'verified'


def _category_title_observation(capture: dict[str, Any]) -> dict[str, Any]:
    direct = capture.get('shop_category_title')
    if isinstance(direct, dict) and direct.get('category'):
        return dict(direct)
    metadata_path = openclaw_readable_path(str(capture.get('metadata_path') or '').strip())
    if not metadata_path:
        return {}
    try:
        metadata = json.loads(Path(metadata_path).read_text(encoding='utf-8'))
    except Exception:
        return {}
    selection = metadata.get('shop_category_selection') if isinstance(metadata, dict) else None
    if not isinstance(selection, dict):
        return {}
    if not str(selection.get('reason') or '').startswith('ocr shop title anchor:'):
        return {}
    category = _category_key(str(selection.get('category') or ''))
    if category not in TARGET_CATEGORIES:
        return {}
    return {
        'category': category,
        'label': str(selection.get('label') or TARGET_CATEGORY_LABEL_BY_KEY[category]),
        'reason': str(selection.get('reason') or ''),
        'bbox': selection.get('bbox'),
        'confidence': selection.get('confidence'),
    }


def _family_intent_direction(reason: object) -> str:
    """Read explicit QQMA intent; screenshot/grid evidence remains authoritative."""
    text = str(reason or '').strip().casefold()
    if any(token in text for token in ('page_exit', 'back arrow', '返回', '←')):
        return ''
    if 'family_previous' in text or '上一个' in text or 'previous' in text or 'prev' in text:
        return 'family_previous'
    if 'family_next' in text or '下一个' in text or 'next' in text:
        return 'family_next'
    return ''


def _grid_cell_rect(grid: dict[str, Any], cell: object) -> tuple[float, float, float, float] | None:
    match = re.match(r'^\s*R(\d+)C(\d+)(?::([1-4]))?\s*$', str(cell or ''), re.I)
    if not match:
        return None
    row, column, quarter = int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)
    cells = grid.get('cells') if isinstance(grid.get('cells'), list) else []
    selected = None
    for item in cells:
        if not isinstance(item, dict):
            continue
        token = str(item.get('id') or item.get('cell') or item.get('cell_id') or '')
        if token.casefold() in {f'r{row:02d}c{column:02d}', f'r{row}c{column}'}:
            selected = item
            break
        if int(item.get('row') or 0) == row and int(item.get('column') or item.get('col') or 0) == column:
            selected = item
            break
    rect = selected.get('rect') if isinstance(selected, dict) else None
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None
    left, top, width, height = [float(value) for value in rect]
    if quarter:
        half_w, half_h = width / 2.0, height / 2.0
        qx = 0 if quarter in {1, 3} else 1
        qy = 0 if quarter in {1, 2} else 1
        left, top, width, height = left + qx * half_w, top + qy * half_h, half_w, half_h
    return left, top, left + width, top + height


def _ocr_word_rect(word: dict[str, Any]) -> tuple[float, float, float, float] | None:
    raw = word.get('bbox') or word.get('rect')
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        left, top, a, b = [float(value) for value in raw]
        return (left, top, left + a, top + b) if a >= 0 and b >= 0 else None
    try:
        left, top = float(word.get('left')), float(word.get('top'))
        width, height = float(word.get('width') or word.get('w')), float(word.get('height') or word.get('h'))
    except (TypeError, ValueError):
        return None
    return left, top, left + width, top + height


def _rect_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def _normalize_detail_title(title: str) -> str:
    """Remove only a standalone Roman tier marker before a tank model."""
    # The game renders e.g. ``IX WZ-114``/``IXWZ-114``; tier markers are not
    # product names.  Require a model-like alpha-hyphen-digit suffix so titles
    # such as ``Brennos`` and ``黄金选择`` remain untouched.
    return re.sub(r'^(?:X|IX|VIII|VII|VI|V|IV|III|II|I)\s*(?=[A-Z]{1,6}-\d)', '', title.strip(), count=1)


def _detail_outer_facts(capture: dict[str, Any]) -> tuple[str, str]:
    """Return the detail header, never a button/content OCR row.

    ``products`` is a shop-card heuristic and can contain reward text or the
    ``打开`` button when a detail page is visible.  The detail header is the
    first high-confidence OCR line below the window chrome; its USD price is
    taken only from a card heuristic when it is unambiguous.
    """
    words = capture.get('ocr_words') if isinstance(capture.get('ocr_words'), list) else []
    image_size = capture.get('image_size') if isinstance(capture.get('image_size'), (list, tuple)) else []
    height = float(capture.get('image_height') or (image_size[1] if len(image_size) >= 2 else 0) or 0)
    header_candidates = []
    width = float(image_size[0] if len(image_size) >= 1 else 0)
    for word in words:
        if not isinstance(word, dict):
            continue
        text = re.sub(r'\s+', ' ', str(word.get('text') or '')).strip()
        rect = _ocr_word_rect(word)
        try:
            confidence = float(word.get('confidence') or 0)
        except (TypeError, ValueError):
            confidence = 0
        center_x = (rect[0] + rect[2]) / 2 if rect else 0
        box_height = rect[3] - rect[1] if rect else 0
        if not text or not rect or confidence < 80 or rect[1] < 80:
            continue
        if height and not height * .12 <= rect[1] <= height * .27:
            continue
        if width and not width * .35 <= center_x <= width * .65:
            continue
        if box_height < 34:
            continue
        if (text in {'保底奖励', '最实惠', '传奇', '最新', '热门', '礼物', '打开'}
                or re.search(r'(?:金币|银币|金幣|銀幣|折扣|剩余|剩餘)', text, re.I)
                or re.fullmatch(r'[x×]?\d+(?:\.\d+)?%?', text, re.I)
                or re.fullmatch(r'[$＄€]?\d+(?:[.,]\d+)?', text)):
            continue
        header_candidates.append((rect[1], -box_height, abs(center_x - width / 2 if width else 0), rect[0], text))
    title = min(header_candidates)[4] if header_candidates else ''
    products = capture.get('products') if isinstance(capture.get('products'), list) else []
    prices = [str(item.get('price_text') or '').strip() for item in products if isinstance(item, dict) and str(item.get('price_text') or '').strip()]
    price = prices[0] if len(set(prices)) == 1 else ''
    # Never fall back to shop-card rows: buttons, currency and reward content
    # are commonly represented there as product_name.
    return _normalize_detail_title(title), price


def _family_direction_from_bound_frame(capture: dict[str, Any], payload: dict[str, Any]) -> str:
    reason_direction = _family_intent_direction(payload.get('reason'))
    grid_path = str(payload.get('_bound_grid_json') or capture.get('grid_json') or '').strip()
    try:
        grid = json.loads(Path(openclaw_readable_path(grid_path)).read_text(encoding='utf-8')) if grid_path else {}
    except Exception:
        grid = {}
    cell_rect = _grid_cell_rect(grid, payload.get('grid_cell'))
    if not cell_rect or not reason_direction:
        return ''
    words = capture.get('ocr_words') if isinstance(capture.get('ocr_words'), list) else []
    wanted = {'family_next': {'下一个', 'next'}, 'family_previous': {'上一个', 'previous', 'prev'}}[reason_direction]
    for word in words:
        if not isinstance(word, dict) or str(word.get('text') or '').strip().casefold() not in wanted:
            continue
        rect = _ocr_word_rect(word)
        if rect and _rect_overlap(rect, cell_rect):
            return reason_direction
    return ''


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


def _enrich_bound_detail_capture(paths: dict[str, Path], capture: dict[str, Any]) -> dict[str, Any]:
    metadata_path = str(capture.get('metadata_path') or '').strip()
    screenshot_path = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not metadata_path or not screenshot_path or not _bound_grid_matches_screenshot(capture, screenshot_path):
        rejected = dict(capture)
        rejected['_family_identity_blocker'] = 'bound screenshot/grid identity mismatch'
        return rejected
    # Never let a sidecar whose image_path points at another capture feed OCR.
    metadata_file = _bound_local_path(metadata_path)
    enrichment_metadata_path = metadata_path
    try:
        stored = json.loads(metadata_file.read_text(encoding='utf-8')) if metadata_file and metadata_file.exists() else {}
    except Exception:
        stored = {}
    stored_image = stored.get('image_path') if isinstance(stored, dict) else ''
    if stored_image and not _same_artifact_identity(stored_image, screenshot_path):
        enrichment_metadata_path = ''
    enriched = _persist_capture_metadata_enrichment({
        'metadata_path': enrichment_metadata_path,
        'image_path': screenshot_path,
        'page_type': 'product_detail_page',
    })
    if not isinstance(enriched, dict) or not _same_artifact_identity(enriched.get('image_path'), screenshot_path):
        rejected = dict(capture)
        rejected['_family_identity_blocker'] = 'enriched screenshot identity mismatch'
        return rejected
    merged = dict(capture)
    merged.update(enriched)
    merged['screenshot_path'] = screenshot_path
    merged['metadata_path'] = metadata_path
    _write_json(paths['page_fact'], merged)
    return merged


def _verify_category_start_from_capture(state: dict[str, Any], source_category: str, capture: dict[str, Any]) -> bool:
    observed = _category_title_observation(capture)
    if _category_key(str(observed.get('category') or '')) != source_category:
        return False
    entries = _category_start_entries(state)
    previous = entries.get(source_category) if isinstance(entries.get(source_category), dict) else {}
    entries[source_category] = {
        'status': 'verified',
        'expected_title': TARGET_CATEGORY_LABEL_BY_KEY[source_category],
        'observed_title': str(observed.get('label') or TARGET_CATEGORY_LABEL_BY_KEY[source_category]),
        'title_evidence': observed,
        'reset_scroll_count': int(previous.get('reset_scroll_count') or 0),
        'verified_at': datetime.now(timezone.utc).isoformat(),
    }
    _mark_category_visited(state, source_category)
    return True


def _mark_category_start_reset_scroll(state: dict[str, Any], source_category: str) -> None:
    if source_category not in TARGET_CATEGORIES:
        return
    if _category_start_verified(state, source_category):
        return
    entries = _category_start_entries(state)
    entry = entries.get(source_category) if isinstance(entries.get(source_category), dict) else {}
    entries[source_category] = {
        'status': 'pending',
        'expected_title': TARGET_CATEGORY_LABEL_BY_KEY[source_category],
        'reset_scroll_count': int(entry.get('reset_scroll_count') or 0) + 1,
    }
    _mark_category_visited(state, source_category)


def _category_start_required_result(
    paths: dict[str, Path],
    state: dict[str, Any],
    run_id: str,
    action: str,
    payload: dict[str, Any],
    source_category: str,
) -> dict[str, Any]:
    if source_category not in TARGET_CATEGORIES:
        raise ValueError('category start gate requires target source_category')
    _begin_category_start(state, source_category)
    capture = _observe_current_page(paths, enrich_with_ocr=True)
    _write_json(paths['page_fact'], capture)
    verified = _verify_category_start_from_capture(state, source_category, capture)
    _save_scan_state(paths, state)
    status = 'category_start_verified_retry_action' if verified else 'category_start_required'
    result = {
        'ok': False,
        'status': status,
        'run_id': run_id,
        'source_category': source_category,
        'expected_category_title': TARGET_CATEGORY_LABEL_BY_KEY[source_category],
        'rejected_action': action,
        'next_action': 'retry_rejected_action' if verified else 'scroll_store:category_start_reset',
        '_openclaw_tool_result_bridge': bridge_for_capture(
            capture,
            state=state,
            last_action=status,
            source_category=source_category,
        ),
    }
    history_command = {'action': action, 'agent_decision': payload}
    routing = payload.get('_backend_routing')
    if isinstance(routing, dict):
        history_command['backend_routing'] = dict(routing)
    _append_command_history(paths, history_command, result)
    write_runner_status(paths['status'], result)
    return result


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


def _category_boundary_result(paths: dict[str, Path], state: dict[str, Any], run_id: str, completed_category: str, boundary_status: str, command: dict[str, Any]) -> dict[str, Any]:
    _mark_category_visited(state, completed_category)
    completed = set(state.get('completed_categories') or [])
    completed.add(completed_category)
    state['completed_categories'] = sorted(completed)
    last_actions = state.get('category_last_actions') if isinstance(state.get('category_last_actions'), dict) else {}
    last_actions[completed_category] = 'category_complete'
    state['category_last_actions'] = last_actions
    state['last_boundary_status'] = boundary_status
    _save_scan_state(paths, state)
    capture = _observe_current_page(paths, enrich_with_ocr=False)
    _write_json(paths['page_fact'], capture)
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
    if action not in {'waiting', 'close_page', 'coordinate_click', 'scroll_store', 'back_to_shop', 'category_complete', 'logout_account', 'abort_scan'}:
        raise ValueError(f'unsupported arsenal_catalog_action: {action}')
    # Every catalog action must explain the screenshot evidence behind the
    # decision. Validate before any state/capture access so rejected calls do
    # not create misleading command history entries.
    payload = dict(payload or {})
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
    if action == 'coordinate_click' and page_type == 'product_detail_page':
        capture = _enrich_bound_detail_capture(paths, capture)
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
    terminal_result = _terminal_result_from_history(paths)
    if terminal_result or existing_apply_result:
        is_post_apply_page_exit = (
            action == 'coordinate_click'
            and str(payload.get('target_type') or '').strip() == 'page_exit'
        )
        if action != 'logout_account' and not is_post_apply_page_exit:
            return _terminal_run_rejected_result(
                run_id,
                terminal_result or {'status': 'catalog_applied', 'applied': True},
                action,
            )
    if payload.get('_family_identity_blocker'):
        result = {
            'ok': False,
            'status': 'family_entry_blocked_screenshot_identity',
            'run_id': run_id,
            'reason': str(payload['_family_identity_blocker']),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    if payload.get('_family_entry_blocker'):
        result = {
            'ok': False,
            'status': 'family_entry_blocked_missing_detail_facts',
            'run_id': run_id,
            'reason': 'same-frame detail title and USD price are required before entering family traversal',
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    target_type = str(payload.get('target_type') or '').strip()
    previous_category = _category_key(str(state.get('current_category') or ''))
    source_category = _category_key(str(payload.get('source_category') or ''))
    awaiting_recording = _awaiting_product_recording(state)
    is_family_navigation = action == 'coordinate_click' and target_type in {'family_next', 'family_previous'}
    is_category_start_reset = action == 'scroll_store' and target_type == 'category_start_reset'
    required_recovery_action = str(state.get('required_recovery_action') or '')
    is_required_page_exit = action == 'coordinate_click' and target_type == required_recovery_action == 'page_exit'
    if required_recovery_action and not is_required_page_exit and action != 'abort_scan':
        capture = _observe_current_page(paths, enrich_with_ocr=False)
        _write_json(paths['page_fact'], capture)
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
    if awaiting_recording and action not in {'waiting', 'abort_scan'} and not is_family_navigation:
        return _recording_required_result(paths, state, run_id, action, payload, awaiting_recording)
    category_scan_action = (
        action == 'category_complete'
        or (action == 'scroll_store' and not is_category_start_reset)
        or (action == 'coordinate_click' and target_type == 'product_card')
    )
    gated_category = source_category
    if (
        action == 'coordinate_click'
        and target_type == 'product_card'
        and previous_category in TARGET_CATEGORIES
        and source_category != previous_category
    ):
        gated_category = previous_category
    if category_scan_action and gated_category in TARGET_CATEGORIES and not _category_start_verified(state, gated_category):
        return _category_start_required_result(paths, state, run_id, action, payload, gated_category)
    staged_family_traversal: dict[str, Any] | None = None
    if is_family_navigation:
        # The first click is allowed to enter traversal from a visible detail
        # control.  Its caller payload is intentionally minimal; child facts
        # are validated only on the next fresh frame.
        family_entry_click = not _family_traversal(state) and not str(payload.get('product_title') or payload.get('visible_product_title') or '').strip()
        if family_entry_click:
            staged_family_traversal = _new_family_traversal(awaiting_recording or {
                'product_title': str(capture.get('product_title') or capture.get('visible_product_title') or ''),
                'price_text': str(capture.get('price_text') or ''),
                'source_category': source_category,
            }, target_type)
        elif not awaiting_recording:
            if arsenal_catalog_update_recording.run_already_recorded_product(
                run_id,
                product_title=payload.get('product_title') or payload.get('visible_product_title'),
                price_text=payload.get('price_text'),
            ):
                state['required_recovery_action'] = 'page_exit'
                _save_scan_state(paths, state)
                capture = _observe_current_page(paths, enrich_with_ocr=False)
                _write_json(paths['page_fact'], capture)
                result = {
                    'ok': False,
                    'status': 'recovery_action_required',
                    'run_id': run_id,
                    'required_recovery_action': 'page_exit',
                    'reason': 'current detail is already recorded in this run',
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
            return _recording_required_result(paths, state, run_id, action, payload, {
                'product_title': '',
                'source_category': source_category,
            })
        grid_blocker = _coordinate_grid_blocker(paths, payload)
        if grid_blocker:
            return _invalid_coordinate_grid_result(paths, state, run_id, action, payload, grid_blocker)
        if not family_entry_click:
            staged_family_traversal, family_result = _family_navigation_preflight(
                paths,
                state,
                awaiting_recording,
                payload,
                target_type,
            )
        else:
            family_result = None
        if family_result:
            capture = _observe_current_page(paths, enrich_with_ocr=False)
            _write_json(paths['page_fact'], capture)
            result = {
                'ok': family_result.get('status') == 'family_traversal_complete',
                'run_id': run_id,
                'action': action,
                **family_result,
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    capture,
                    state=state,
                    last_action=str(family_result.get('status') or action),
                    source_category=source_category,
                ),
            }
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            write_runner_status(paths['status'], result)
            return result

    if action == 'category_complete':
        if source_category not in TARGET_CATEGORIES:
            raise ValueError('category_complete requires source_category')
        pending = _pending_product_clicks_for_category(state, source_category)
        if pending:
            capture = _observe_current_page(paths, enrich_with_ocr=False)
            _write_json(paths['page_fact'], capture)
            result = {
                'ok': False,
                'status': 'category_complete_blocked_pending_product_click',
                'run_id': run_id,
                'source_category': source_category,
                'pending_product_clicks': pending,
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    capture,
                    state=state,
                    last_action='pending_product_click_blocked',
                    source_category=source_category,
                ),
            }
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            write_runner_status(paths['status'], result)
            return result
        return _category_boundary_result(
            paths,
            state,
            run_id,
            source_category,
            str(payload.get('boundary_status') or ''),
            {'action': action, 'agent_decision': payload},
        )

    if action == 'coordinate_click' and target_type == 'product_card':
        if source_category not in TARGET_CATEGORIES:
            return _backend_category_required_result(paths, state, run_id, action, payload)
        if previous_category in TARGET_CATEGORIES and source_category != previous_category:
            return _category_boundary_result(
                paths,
                state,
                run_id,
                previous_category,
                f'next_category_visible:{source_category}',
                {'action': action, 'agent_decision': payload},
            )
        title = str(payload.get('product_title') or payload.get('visible_product_title') or '').strip()
        price_text = str(payload.get('price_text') or '').strip()

    if action == 'coordinate_click' and target_type == 'shop_category':
        pending_previous = _pending_product_clicks_for_category(state, previous_category)
        if previous_category in TARGET_CATEGORIES and source_category != previous_category and pending_previous:
            return _pending_category_transition_result(
                paths,
                state,
                run_id,
                action,
                payload,
                previous_category,
            )

    if action == 'coordinate_click':
        grid_blocker = _coordinate_grid_blocker(paths, payload)
        if grid_blocker:
            return _invalid_coordinate_grid_result(paths, state, run_id, action, payload, grid_blocker)

    if action == 'waiting':
        pending_category = source_category if source_category in TARGET_CATEGORIES else previous_category
        needs_start_verification = pending_category in TARGET_CATEGORIES and not _category_start_verified(state, pending_category)
        capture = _observe_current_page(paths, enrich_with_ocr=needs_start_verification)
        _write_json(paths['page_fact'], capture)
        start_verified = bool(
            needs_start_verification
            and _verify_category_start_from_capture(state, pending_category, capture)
        )
        if start_verified:
            _save_scan_state(paths, state)
        result = {
            'ok': True,
            'status': 'category_start_verified' if start_verified else 'observed',
            'run_id': run_id,
            '_openclaw_tool_result_bridge': bridge_for_capture(
                capture,
                state=state,
                last_action=action,
                source_category=source_category,
            ),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        return result

    if action == 'abort_scan':
        command = _command_for_action(action, payload)
        result = {'ok': True, 'status': 'aborted_by_qqma', 'run_id': run_id, 'terminal': True, 'applied': False, 'reason': str(payload.get('reason') or 'abort_scan')}
        _append_command_history(paths, command, result)
        write_runner_status(paths['status'], result)
        clear_active_run(run_id)
        return result

    if is_category_start_reset:
        capture = _observe_current_page(paths, enrich_with_ocr=True)
        _write_json(paths['page_fact'], capture)
        if _category_start_verified(state, source_category) or _verify_category_start_from_capture(state, source_category, capture):
            _save_scan_state(paths, state)
            result = {
                'ok': True,
                'status': 'category_start_verified',
                'run_id': run_id,
                'action': action,
                'runner_action': 'scroll_store',
                'source_category': source_category,
                'execution_skipped': True,
                'reason': 'current stable frame already shows the expected central category title',
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    capture,
                    state=state,
                    last_action='category_start_verified',
                    source_category=source_category,
                ),
            }
            _append_command_history(
                paths,
                {
                    'action': action,
                    'agent_decision': payload,
                    'execution_skipped': 'category_title_already_visible',
                },
                result,
            )
            return result
        _begin_category_start(state, source_category)
        _save_scan_state(paths, state)

    command = _command_for_action(action, payload)
    _write_json(paths['command'], command)
    proc = _run_windows_store_page_action(paths, paths['command'])
    action_result = {}
    try:
        action_result = json.loads(paths['store_action_result'].read_text(encoding='utf-8'))
    except Exception:
        action_result = {}
    needs_start_ocr = (
        action == 'logout_account'
        or is_category_start_reset
        or (action == 'coordinate_click' and target_type in {'shop_category', 'product_card'})
    )
    capture = _capture_after_runner_action(
        paths,
        action=action,
        enrich_with_ocr=needs_start_ocr,
    )
    _write_json(paths['page_fact'], capture)
    if proc.returncode == 0 and is_required_page_exit:
        state.pop('required_recovery_action', None)
        _save_scan_state(paths, state)
    if proc.returncode == 0 and action == 'coordinate_click' and target_type == 'product_card':
        _clear_pending_product_click(state, payload)
        candidate = _bind_product_detail_candidate(paths, capture, payload)
        if candidate:
            _save_last_product_detail_capture(paths, payload, candidate)
            detail_title, detail_price = _detail_outer_facts(candidate)
            evidence = _family_visual_evidence(candidate)
            if evidence and evidence.get('display_mode') == 'all_visible':
                state['awaiting_product_recording'] = {
                    'detail_frame_key': _detail_frame_key(candidate),
                    'source_category': source_category,
                    'product_title': '', 'price_text': '',
                    'reason': 'recording_product_required_after_family_detail_open',
                }
            elif detail_title and arsenal_catalog_update_recording.usd_price_from_text(detail_price) is not None:
                _set_awaiting_product_recording(state, {
                    'product_title': detail_title,
                    'price_text': detail_price,
                    'source_category': source_category,
                })
        _save_scan_state(paths, state)
    if proc.returncode == 0 and staged_family_traversal is not None:
        staged_family_traversal['navigation_count'] = int(staged_family_traversal.get('navigation_count') or 0) + 1
        state['family_traversal'] = staged_family_traversal
        _save_scan_state(paths, state)
    category_start_verified_now = False
    if proc.returncode == 0 and is_category_start_reset:
        _mark_category_start_reset_scroll(state, source_category)
        category_start_verified_now = _verify_category_start_from_capture(state, source_category, capture)
        _save_scan_state(paths, state)
    elif proc.returncode == 0 and action == 'scroll_store':
        _mark_successful_category_scroll(state, source_category)
        _save_scan_state(paths, state)
    elif proc.returncode == 0 and action == 'coordinate_click' and target_type == 'shop_category':
        _begin_category_start(state, source_category)
        category_start_verified_now = _verify_category_start_from_capture(state, source_category, capture)
        _save_scan_state(paths, state)
    elif proc.returncode == 0 and action == 'coordinate_click' and target_type == 'product_card':
        _mark_category_visited(state, source_category)
        _save_scan_state(paths, state)
    elif proc.returncode != 0 and action == 'coordinate_click' and target_type == 'product_card':
        _add_pending_product_click(
            state,
            _pending_product_from_payload(payload, reason='coordinate_click_failed:runner_returncode'),
        )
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
                'family_member_observed'
                if proc.returncode == 0 and staged_family_traversal is not None
                else (
                    'category_start_verified'
                    if proc.returncode == 0 and category_start_verified_now
                    else (
                        'category_start_reset_progress'
                        if proc.returncode == 0 and is_category_start_reset
                        else ('store_page_action_executed' if proc.returncode == 0 else 'store_page_action_failed')
                    )
                )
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
