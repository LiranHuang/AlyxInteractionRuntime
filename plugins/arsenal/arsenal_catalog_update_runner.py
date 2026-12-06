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
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from plugins.arsenal import arsenal_catalog, arsenal_catalog_update_recording, arsenal_orders, arsenal_session_lifecycle
from plugins.arsenal.launch_notice_gate import prepare_preview
from alyx_interaction_runtime.app.air_mcp_client import submit_model_task as submit_air_model_task_via_mcp
from alyx_interaction_runtime.app.audit_logger import audit
from alyx_interaction_runtime.app.config_service import get_artifact_root, get_state_root
from alyx_interaction_runtime.app.snowluma_account_runtime import active_snowluma_account_id
from alyx_interaction_runtime.app.openclaw_tool_bridge_paths import openclaw_readable_path, windows_native_path
from plugins.arsenal.qqma_recharge_dispatcher import MAIN_CONTROL_PROMPT_MODE
from plugins.arsenal.qqma_recharge_main_control_rules import (
    qqma_main_control_pre_shop_rulebook_lines,
    qqma_main_control_shop_category_rulebook_lines,
)
from plugins.arsenal.qqma_recharge_login_worker import (
    _capture_main_control_first_post_login_frame,
    _observe_current_page,
    _load_store_page_runner,
    _post_login_observation_capture,
    _run_windows_login,
    _run_windows_store_page_action,
    _visual_grid_for_screenshot,
)
from plugins.arsenal.qqma_recharge_runner import ALYX_ROOT, safe_task_id, write_runner_status as _write_runner_status
from plugins.arsenal.qqma_recharge_tool_runtime import build_tool_result_bridge, desktop_page_for_model
from alyx_interaction_runtime.app.qqma_desktop_action_contract import PUBLIC_ACTION_FIELDS, validate_public_action
from alyx_interaction_runtime.app.qqma_desktop_action_runtime import (
    current_capture_grid_path as _shared_current_capture_grid_path,
    execute_step as _execute_desktop_step,
    load_current_capture as _load_desktop_capture,
    persist_current_capture as _persist_desktop_capture,
    prepare_command as _prepare_desktop_command,
)


TASK_TYPE = 'arsenal_catalog_update_dispatch'
SCHEMA_VERSION = 'arsenal_catalog_update_task_v2'
RUN_ARTIFACT_ROOT = get_artifact_root() / 'arsenal_catalog_update_runs'
ACTIVE_RUN_PATH = arsenal_session_lifecycle.ACTIVE_RUN_PATH
START_CLAIM_LOCK_PATH = get_state_root() / 'merit' / 'arsenal_catalog_update' / 'start_claim.lock'
CATALOG_CREDENTIAL_PATH = get_state_root() / 'merit' / 'arsenal_catalog_update' / 'credentials.json'
RUNTIME_CREDENTIAL_ROOT = get_state_root() / 'merit' / 'arsenal_catalog_update' / 'runtime_credentials'
FORCED_START_REQUEST_ROOT = get_state_root() / 'merit' / 'arsenal_catalog_update' / 'forced_start_requests'
FORCED_START_CONSUMED_ROOT = get_state_root() / 'merit' / 'arsenal_catalog_update' / 'forced_start_consumed'
MAINTENANCE_PAUSE_PATH = get_state_root() / 'merit' / 'arsenal_catalog_update' / 'maintenance_pause.json'
TARGET_CATEGORIES = arsenal_catalog_update_recording.TARGET_SOURCE_CATEGORIES
TARGET_CATEGORY_LABELS = tuple(arsenal_catalog.category_label(key) for key in TARGET_CATEGORIES)
TARGET_CATEGORY_LABEL_BY_KEY = dict(zip(TARGET_CATEGORIES, TARGET_CATEGORY_LABELS))
TARGET_CATEGORY_KEY_BY_LABEL = dict(zip(TARGET_CATEGORY_LABELS, TARGET_CATEGORIES))
SKIPPED_DISCOVERED_CATEGORIES = {'shop:涂装'}
TARGET_CATEGORY_RAIL_SEMANTIC_HINT = {
    'activity_offer': '降落伞吊箱；不能用钻石、百分比便签、手套、坦克或立方盒子替代',
    'hot': '闪光切面钻石；不能用降落伞吊箱替代',
    'discount': '重叠百分比便签',
    'tank': '白色横向低矮坦克侧视剪影，炮管向右；竖立拳击手套及腕带轮廓是社区俱乐部，已被明确排除',
    'container': '立方盒子；不能用金币堆或礼物角标替代',
}
# OCR heading vocabulary only: these observations never select a rail control,
# classify the page, or replace scan_state.current_category.
CATALOG_LEDGER_CATEGORY_LABELS = frozenset((*TARGET_CATEGORY_LABELS,
    '活动优惠', '社区俱乐部', '单人优惠', '资源', '金币', '电竞', '高级账号', '涂装'))
DEFAULT_OPERATOR_USER_ID = '534612161'
DEFAULT_SERVER = 'asia'
LAUNCH_NOTICE_TARGET_GROUP_IDS = ('111840729', '1051881741', '572532390')
# Prefix for per-run business lanes. Every catalog scan gets a fresh DSH session.
CATALOG_SESSION_KEY_PREFIX = arsenal_session_lifecycle.SESSION_KEY
GRID_JSON_VISIBILITY_RETRY_COUNT = 4
GRID_JSON_VISIBILITY_RETRY_DELAY_SECONDS = 0.15
# The canonical shop layout is a 16x24 QQMA grid.  The fixed left rail occupies
# columns C01-C03; product cards begin at C04.  Keep this geometry backend-owned
# so a same-frame rail cell cannot be misrouted as a product-card click.
SHOP_CATEGORY_RAIL_GRID_COLUMNS = frozenset({1, 2, 3})
# These hot-category bundles bypass an exact-match skip only after QQMA has
# selected a same-card visible USD offer with a product-card coordinate_click. Their names
# alone never create a recording obligation: the storefront can present a
# gold-only card under the same title.
HOT_REQUIRED_DETAIL_PRODUCTS = frozenset({'优选礼包', '独家特供', '必备礼包'})


def utc_run_id(now: float | None = None) -> str:
    stamp = datetime.fromtimestamp(now or time.time(), timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    return f'arsenal-catalog-update-{stamp}'


def artifact_paths(run_id: str) -> dict[str, Path]:
    safe = safe_task_id(run_id)
    task_root = RUN_ARTIFACT_ROOT / safe
    return {
        # Raw and clean captures remain private evidence; QQMA receives only
        # the same-frame grid overlay. OCR never enriches that control frame.
        '_catalog_model_only_evidence': True,
        'task_root': task_root,
        'dispatch': task_root / 'dispatch.json',
        'timing': task_root / 'login_timing.json',
        'status': task_root / 'runner_status.json',
        'event': task_root / 'runner_event.json',
        'command': task_root / 'arsenal_catalog_command.json',
        'store_action_result': task_root / 'store_action_result.json',
        'command_history': task_root / 'command_history',
        'login_agent_review': task_root / 'login_agent_review.json',
        'native_bootstrap_state': task_root / 'native_bootstrap_state.json',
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
            'discover_rail': True,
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
    """Read run-scoped credentials without consuming them.

    Windows initialization removes this artifact only after the first frame is
    durably committed.  An invalid run artifact fails closed instead of falling
    back to a potentially different stored account.
    """
    path = _runtime_credential_path(run_id)
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return '', '', ''
    except Exception as exc:
        raise RuntimeError('runtime_credentials_invalid') from exc
    if not isinstance(payload, dict) or str(payload.get('run_id') or '').strip() != str(run_id or '').strip():
        raise RuntimeError('runtime_credentials_identity_mismatch')
    try:
        email = arsenal_orders.decrypt_secret(str(payload.get('email_ciphertext') or '')).strip()
        password = arsenal_orders.decrypt_secret(str(payload.get('password_ciphertext') or '')).strip()
    except Exception as exc:
        raise RuntimeError('runtime_credentials_decrypt_failed') from exc
    if not email or not password:
        raise RuntimeError('runtime_credentials_incomplete')
    server = str(payload.get('server') or DEFAULT_SERVER).strip().lower() or DEFAULT_SERVER
    return email, password, server


def _clear_runtime_credentials(run_id: str) -> None:
    _runtime_credential_path(run_id).unlink(missing_ok=True)


def _credentials_for_run(run_id: str, *, server: str = DEFAULT_SERVER) -> tuple[str, str, str]:
    runtime_path = _runtime_credential_path(run_id) if run_id else None
    if runtime_path is not None and runtime_path.exists():
        return _pop_runtime_credentials(run_id)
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
    record = arsenal_session_lifecycle.load_record(run_id)
    payload = {
        'run_id': run_id,
        'task_type': TASK_TYPE,
        'artifact_root': str(paths['task_root']),
        'dispatch_path': str(paths['dispatch']),
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }
    if record:
        payload['lifecycle_epoch'] = int(record.get('lifecycle_epoch') or 0)
    return payload


def set_active_run(run_id: str, paths: dict[str, Path]) -> None:
    payload = _active_run_payload(run_id, paths)
    try:
        current = json.loads(ACTIVE_RUN_PATH.read_text(encoding='utf-8'))
    except Exception:
        current = {}
    if isinstance(current, dict) and str(current.get('run_id') or '').strip() == run_id:
        if isinstance(current.get('runner_process'), dict):
            payload['runner_process'] = current['runner_process']
    _write_json(ACTIVE_RUN_PATH, payload)


def clear_active_run(run_id: str) -> None:
    current = active_run_id()
    if current and current != str(run_id or '').strip():
        return
    try:
        ACTIVE_RUN_PATH.unlink()
    except FileNotFoundError:
        pass


def _finish_pre_submit_lifecycle(run_id: str, *, reason: str) -> bool:
    """Release a run only when no model submission can have started."""
    record = arsenal_session_lifecycle.load_record(run_id)
    if not record:
        return True
    if record.get('openclaw_run_id') or record.get('expected_session_id'):
        arsenal_session_lifecycle.hold_run(run_id, reason=reason)
        return False
    arsenal_session_lifecycle.release_unsubmitted(run_id, reason=reason)
    return True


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


def catalog_run_retry_suppressed(run_id: str) -> bool:
    """Return whether an explicit operator abort must suppress daily retries."""
    requested_run_id = str(run_id or '').strip()
    if not requested_run_id:
        return False
    try:
        status = json.loads(artifact_paths(requested_run_id)['status'].read_text(encoding='utf-8'))
    except Exception:
        return False
    return (
        isinstance(status, dict)
        and str(status.get('run_id') or '').strip() == requested_run_id
        and status.get('terminal') is True
        and str(status.get('status') or '') == 'aborted_by_qqma'
    )


def operator_aborted_catalog_run_for_beijing_date(date_key: str) -> str:
    """Return the newest explicit operator-aborted run begun on a Beijing date."""
    requested_date = str(date_key or '').strip()
    try:
        requested_day = datetime.strptime(requested_date, '%Y-%m-%d').date()
    except ValueError:
        return ''
    beijing_tz = ZoneInfo('Asia/Shanghai')
    candidates: list[tuple[datetime, str]] = []
    for task_root in RUN_ARTIFACT_ROOT.glob('arsenal-catalog-update-*'):
        if not task_root.is_dir():
            continue
        run_id = task_root.name
        try:
            began_at = datetime.strptime(run_id.removeprefix('arsenal-catalog-update-'), '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if began_at.astimezone(beijing_tz).date() != requested_day:
            continue
        if catalog_run_retry_suppressed(run_id):
            candidates.append((began_at, run_id))
    return max(candidates)[1] if candidates else ''


def successful_catalog_run_for_beijing_date(
    date_key: str,
    *,
    not_before_hour: int = 0,
    not_before_minute: int = 0,
) -> str:
    """Return the newest successful run begun inside a Beijing-day window."""
    requested_date = str(date_key or '').strip()
    try:
        requested_day = datetime.strptime(requested_date, '%Y-%m-%d').date()
        cutoff_hour = int(not_before_hour)
        cutoff_minute = int(not_before_minute)
        if not 0 <= cutoff_hour <= 23 or not 0 <= cutoff_minute <= 59:
            return ''
    except (TypeError, ValueError):
        return ''

    beijing_tz = ZoneInfo('Asia/Shanghai')
    cutoff = datetime(
        requested_day.year, requested_day.month, requested_day.day,
        cutoff_hour, cutoff_minute, tzinfo=beijing_tz,
    )
    candidates: list[tuple[datetime, str]] = []
    for task_root in RUN_ARTIFACT_ROOT.glob('arsenal-catalog-update-*'):
        if not task_root.is_dir():
            continue
        run_id = task_root.name
        try:
            final_apply = json.loads((task_root / 'final_apply.json').read_text(encoding='utf-8'))
            status = json.loads((task_root / 'runner_status.json').read_text(encoding='utf-8'))
        except Exception:
            continue
        if not isinstance(final_apply, dict) or final_apply.get('ok') is not True:
            continue
        if str(final_apply.get('run_id') or '') != run_id:
            continue
        if not isinstance(status, dict):
            continue
        if status.get('terminal') is not True or status.get('ok') is not True:
            continue
        if str(status.get('action') or '') != 'logout_account':
            continue
        if str(status.get('run_id') or '') != run_id:
            continue
        try:
            run_stamp = run_id.rsplit('-', 1)[-1]
            started_at = datetime.strptime(run_stamp, '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        started_at_beijing = started_at.astimezone(beijing_tz)
        if started_at_beijing.date() == requested_day and started_at_beijing >= cutoff:
            candidates.append((started_at, run_id))
    return max(candidates, default=(datetime.min.replace(tzinfo=timezone.utc), ''))[1]


def _source_fact(path: str, *, source: str, role: str) -> dict[str, Any]:
    # AIR now reads model attachments in the same native Windows process. Keep
    # the owning artifact path native; WSL-readable translation makes the file
    # nonexistent to the canonical Windows task runtime.
    path = windows_native_path(path)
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
    # Native and clean captures remain private evidence in the run artifact.
    # The one model-facing image is the matching grid overlay for this capture.
    overlay = str(visual_grid.get('overlay_image') or '').strip() if isinstance(visual_grid, dict) else ''
    if not overlay:
        return [], visual_grid if isinstance(visual_grid, dict) else {}
    return [
        _source_fact(overlay, source='arsenal_catalog_update_grid_overlay', role='grid_cell_selection'),
    ], visual_grid if isinstance(visual_grid, dict) else {}


def _current_frame_image_facts(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in facts if str(item.get('role') or '') == 'grid_cell_selection'][-1:]


def _scan_progress_payload(state: dict[str, Any] | None, *, last_action: str = '', source_category: str = '') -> dict[str, Any]:
    if not isinstance(state, dict):
        return {}
    categories = _scan_categories(state)
    completed = []
    for item in state.get('completed_categories') or []:
        key = _category_key(str(item))
        if key in categories and key not in completed:
            completed.append(key)
    next_category = next((key for key in categories if key not in set(completed)), '')
    current_category = _category_key(str(state.get('current_category') or ''))
    source_key = _category_key(source_category)
    progress = {
        'current_category': current_category,
        'completed_categories': completed,
        'next_target_category': next_category,
        'required_next_category': str(state.get('required_next_category') or ''),
        'required_recovery_action': str(state.get('required_recovery_action') or ''),
        'required_next_action': str(state.get('required_next_action') or ''),
        'last_action': str(last_action or ''),
        'last_completed_category': source_key if str(last_action or '') == 'category_complete' else '',
        'last_unavailable_category': source_key if str(last_action or '') == 'category_unavailable' else '',
    }
    if state.get('pending_discovered_category'):
        progress['required_next_action'] = 'discover_category'
    if state.get('discovered_categories'):
        progress['named_rail_categories'] = list(state['discovered_categories'])
        skipped = [key for key in state['discovered_categories'] if key in SKIPPED_DISCOVERED_CATEGORIES]
        if skipped:
            progress['skipped_rail_categories'] = skipped
    if state.get('rail_discovery_required'):
        progress['rail_discovery_enabled'] = True
    if state.get('rail_discovery_required') and not state.get('rail_discovery_complete') and not next_category:
        progress['required_next_action'] = 'discover_category_finish'
    traversal = state.get('family_traversal')
    if isinstance(traversal, dict) and traversal.get('quantity_options'):
        progress['remaining_family_quantities'] = _remaining_family_quantities(traversal)
    return progress


def _bridge_tool_guidance(scan_progress: dict[str, Any]) -> str:
    """Return only phase-specific instructions; tool schema owns general rules."""
    current = str(scan_progress.get('current_category') or '')
    target = str(scan_progress.get('next_target_category') or '')
    action = str(scan_progress.get('last_action') or '')
    if 'remaining_family_quantities' in scan_progress:
        remaining = ', '.join(scan_progress['remaining_family_quantities'])
        if remaining:
            return f'未录规格：{remaining}。选中未录规格后立即 recording_product，再选下一档。'
        return '全部规格已采集。按当前规格重提 recording_product 完成提交。'
    if scan_progress.get('required_recovery_action') == 'page_exit':
        return '按当前画面关闭详情或弹窗；继续遵守非终态回执。'
    if scan_progress.get('required_next_action') == 'discover_category':
        return '确认所点图标已选中，读取中央栏目标题后调用 discover_category.name。加载时 waiting；标题被截断时只滚动商品区找标题。'
    if scan_progress.get('required_next_action') == 'discover_category_finish':
        return '核对左栏并跳过涂装（油漆刷/桶）。全部必扫图标核对完后调用 discover_category.finish。'
    if scan_progress.get('required_next_category'):
        category = str(scan_progress['required_next_category'])
        label = TARGET_CATEGORY_LABEL_BY_KEY.get(category, category)
        discovery = '先查左栏陌生图标，有则 discover_category.open；' if scan_progress.get('rail_discovery_enabled') else ''
        return f'{discovery}下一个栏目 {category}（{label}）：图标可见时用 coordinate_click；不可见时用 scroll_store.grid_cell 滚动左栏。'
    if action == 'category_complete':
        return (f'本栏目已完成；定位下一栏目 {target}，图标不在画面内时在左侧栏内滚动寻找。'
                if target else '所有栏目已完成；大厅使用可见返回按钮，车库调用 logout_account；仅 terminal=true 为终态。')
    if action == 'category_unavailable':
        category = current or target
        return f'已确认该栏目不可用；继续检查 {TARGET_CATEGORY_LABEL_BY_KEY.get(category, category)}。'
    if action == 'logout_account' and not target:
        return '仅 terminal=true 表示登出完成；否则按当前画面恢复并再次确认。'
    if current:
        rule = '逐卡核对并录入美元商品' if current == 'hot' else '对照已上架摘要，仅打开并录入未上架的美元商品'
        return f'当前栏目 {current}：{rule}；完成前不点击其他栏目标题下方。'
    if target:
        return f'先处理当前弹窗，再核对第一个未完成栏目 {target}。'
    return ''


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
        for item in _current_frame_image_facts(facts)
    ]
    category = scan_progress.get('current_category') or scan_progress.get('next_target_category')
    known = arsenal_catalog_update_recording.known_product_summary(categories=(category,)) if category else []
    run_id = active_run_id()
    recorded = arsenal_catalog_update_recording.recorded_run_product_summaries(run_id) if run_id else []
    recorded = [item for item in recorded if item.get('source_category') == category]
    decision = {'tool_guidance': _bridge_tool_guidance(scan_progress), 'scan_progress': scan_progress,
                'listed_products': {'category': category, 'products': known, 'recorded_this_run': recorded}}
    return build_tool_result_bridge(
        {
            'ok': True,
            'page': desktop_page_for_model(compact_visual_grid),
            'decision': decision,
        },
        images,
    )


def dispatch_message(dispatch: dict[str, Any], capture: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    facts, _ = source_facts_for_capture(capture)
    lines = [
        '军火库更新：先调用 arsenal_catalog_action.initialize；同一轮持续操作，直到工具返回 terminal=true。',
        '以最新网格图为准，先处理弹窗。推送仅录入有可见商品倒计时的美元商品，使用 push_product_page、source_category=push 并照录倒计时，随后关闭；无倒计时直接关闭，权益时长不算倒计时。左上关闭按钮先核对 R01C01，必要时用子格。',
        '进入商店先检查整个可见左栏。逐个 discover_category.open 核对陌生图标，再按中央标题 discover_category.name；在扫描范围内的栏目完成后才能换栏目。左栏滚动后重新核对。齿圈单个百分号与重叠百分比价签是两个入口；树形主题图标也要检查。跳过社区、资源、金币、赛事和涂装（油漆刷/桶）；误入涂装则报栏目标题后直接略过。',
        '已知栏目按活动优惠、当红爆款、优惠、坦克、集装箱顺序核对中央标题。看不到对应图标时在左侧栏内滚动，不能猜图标；仅活动优惠可判定不可用。当前栏目处理完再滚动商品区，完成前禁止切换或点击其他栏目标题下方。',
        '跳过金币和免费商品。listed_products 提供本栏目已上架及本轮录入摘要，本轮证据优先。当红爆款全部美元商品打开详情录入；其他栏目仅打开未上架或无法确认匹配的商品。coordinate_click 不带商品字段，商品信息由详情页 recording_product 录入。',
        '各档美元价同时可见才用 all_visible_family。翻页家族和只显示选中价的规格按钮用 paged_family，当前档读价后立即录入，再点下一页或未录规格。翻页遍历所有位置（含 1/x 总数），金币成员只计遍历。无家族控件的单品用 single_product。栏目无遗漏且边界可见时调用 category_complete。',
        '禁止购买付款。加载或要求刷新时使用 waiting；非终态拒绝按回执修正并继续。所有栏目完成且左栏无陌生遗漏后调用 discover_category.finish，再登出。登录画面用 logout_account 确认。',
        f'run_id: {dispatch.get("run_id")}',
    ]
    return '\n'.join(lines) + '\n', _current_frame_image_facts(facts)


def submit_catalog_session(dispatch: dict[str, Any], capture: dict[str, Any], *, timeout_seconds: int = 12) -> dict[str, Any]:
    run_id = str(dispatch.get('run_id') or '').strip()
    content, facts = dispatch_message(dispatch, capture)
    paths = artifact_paths(run_id)
    def require_unterminated_run() -> None:
        if _terminal_result_from_history(paths):
            raise RuntimeError('catalog_session_bootstrap_cancelled')

    require_unterminated_run()
    session_key = arsenal_session_lifecycle.session_key_for_run(run_id)
    arsenal_session_lifecycle.bind_session_identity(run_id, {'backend': 'air_mcp'})
    require_unterminated_run()
    idempotency_key = f'arsenal-catalog:{run_id}'
    operator_user_id = str(dispatch.get('operator_user_id') or DEFAULT_OPERATOR_USER_ID)
    payload = {
        **dispatch,
        'task_type': TASK_TYPE,
        'run_id': run_id,
        'operator_user_id': operator_user_id,
        'idempotency_key': idempotency_key,
        'recharge_prompt_mode': MAIN_CONTROL_PROMPT_MODE,
        'content': content,
        'raw_content': content,
        'current_user_message': content,
        'source_facts': facts,
        'first_capture': capture,
        'user': {'user_id': operator_user_id},
        'current_speaker': {'user_id': operator_user_id},
    }
    result = submit_air_model_task_via_mcp(
        payload,
        account_id=active_snowluma_account_id(require_ready=False),
        session_id=session_key,
        scene='private',
        user_id=operator_user_id,
        message_id=idempotency_key,
        timeout_seconds=timeout_seconds,
    )
    run_id_for_turn = str(result.get('task_id') or '')
    submitted = bool(run_id_for_turn)
    if submitted:
        arsenal_session_lifecycle.mark_turn_submitted(run_id, run_id_for_turn)
    return {
        'submitted': submitted,
        'submission_state': 'confirmed' if submitted else 'unconfirmed',
        'candidate_run_id': run_id_for_turn,
        'session_key': session_key,
        'run_id': run_id_for_turn,
        'reason': 'submitted_to_air_mcp' if submitted else 'air_task_submission_unconfirmed',
    }


def resume_catalog_session(run_id: str, *, timeout_seconds: int = 12) -> dict[str, Any]:
    """Reject second-turn continuation; a catalog run lives in one QQMA turn."""
    requested_run_id = str(run_id or '').strip()
    if not requested_run_id:
        raise ValueError('missing_run_id')
    lifecycle_record = arsenal_session_lifecycle.load_record(requested_run_id)
    session_key = str(lifecycle_record.get('session_key') or '').strip()
    if not session_key:
        raise RuntimeError('catalog_session_key_missing')
    return {
        'submitted': False,
        'run_id': requested_run_id,
        'session_key': session_key,
        'reason': 'catalog_single_turn_only',
    }


def _bootstrap_failure(paths: dict[str, Path], run_id: str, *, stage: str, exc: Exception, login_succeeded: bool) -> dict[str, Any]:
    """Persist bootstrap failures and release only this run's active lock."""
    terminal = _terminal_result_from_history(paths)
    if terminal:
        write_runner_status(paths['status'], terminal)
        return terminal
    logout: dict[str, Any] = {'attempted': False, 'verified': False}
    if login_succeeded:
        try:
            current = _observe_current_page(paths)
            _save_catalog_capture(paths, current)
            page_type = str(current.get('page_type') or '').strip()
            logout['precondition_page_type'] = page_type or 'unknown'
            if page_type not in {'garage_page', 'lobby_page'}:
                logout['skipped_reason'] = 'logout_requires_verified_stable_home_page'
            else:
                logout['attempted'] = True
                command = _command_for_action('logout_account', {'reason': 'bootstrap_failure_cleanup'})
                _write_json(paths['command'], command)
                proc = _run_windows_store_page_action(paths, paths['command'])
                capture = _capture_after_runner_action(paths, action='logout_account')
                _save_catalog_capture(paths, capture)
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
    if _finish_pre_submit_lifecycle(run_id, reason=f'{stage}:{exc.__class__.__name__}'):
        clear_active_run(run_id)
    audit('arsenal_catalog_update_runner_bootstrap_failed', run_id=run_id, stage=stage,
          error_type=exc.__class__.__name__, verified_logout=bool(logout.get('verified')))
    return {'started': False, 'run_id': run_id, 'task_id': run_id, 'submitted': False,
            'reason': status['reason'], 'stage': stage}


def run_login_and_submit(dispatch: dict[str, Any], *, wait_launch_seconds: int = 90) -> dict[str, Any]:
    """Bind the fresh DSH turn; Windows login starts on its first scoped action."""
    run_id = str(dispatch.get('run_id') or '').strip()
    paths = artifact_paths(run_id)
    paths['task_root'].mkdir(parents=True, exist_ok=True)
    try:
        lifecycle_record = arsenal_session_lifecycle.acquire_run(
            run_id,
            artifact_root=paths['task_root'],
            operator_user_id=str(dispatch.get('operator_user_id') or dispatch.get('user_id') or DEFAULT_OPERATOR_USER_ID),
        )
        _write_json(paths['dispatch'], dispatch)
        set_active_run(run_id, paths)
        if (
            lifecycle_record.get('state') == 'LEASED'
            and not lifecycle_record.get('expected_session_id')
            and not lifecycle_record.get('openclaw_run_id')
            and not lifecycle_record.get('bootstrap_process')
        ):
            arsenal_session_lifecycle.register_bootstrap_process(run_id, pid=os.getpid())
        submit = submit_catalog_session(dispatch, {})
        terminal = _terminal_result_from_history(paths)
        if terminal:
            write_runner_status(paths['status'], terminal)
            return terminal
        status = {
            'run_id': run_id, 'task_type': TASK_TYPE, 'desktop_bootstrap_owner': 'windows_native_owner',
            'first_capture_ready': False, 'session': submit, 'submitted': bool(submit.get('submitted')),
            'updated_at': datetime.now(timezone.utc).isoformat(),
        }
        write_runner_status(paths['status'], status)
        audit('arsenal_catalog_update_runner_submitted', run_id=run_id, submitted=status['submitted'], reason=str(submit.get('reason') or ''))
        if not status['submitted']:
            candidate_run_id = str(submit.get('candidate_run_id') or '').strip()
            if candidate_run_id:
                arsenal_session_lifecycle.mark_turn_submitted(run_id, candidate_run_id, submission_confirmed=False)
            else:
                arsenal_session_lifecycle.hold_run(
                    run_id, reason=f'submission_unconfirmed:{str(submit.get("reason") or "unknown")}',
                )
        return {'started': True, 'run_id': run_id, 'task_id': run_id,
                'submitted': status['submitted'], 'session': submit,
                'desktop_bootstrap_owner': 'windows_native_owner'}
    except Exception as exc:
        return _bootstrap_failure(paths, run_id, stage='session_bootstrap', exc=exc, login_succeeded=False)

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
    try:
        arsenal_session_lifecycle.acquire_run(
            update_run_id,
            artifact_root=paths['task_root'],
            operator_user_id=operator_user_id,
        )
    except arsenal_session_lifecycle.LifecycleConflict as exc:
        return {
            'started': False,
            'reason': 'arsenal_session_lifecycle_lease_held',
            'run_id': update_run_id,
            'error': str(exc),
        }
    try:
        _write_runtime_credentials(update_run_id, email=email_value, password=password_value, server=server)
    except Exception as exc:
        arsenal_session_lifecycle.release_unsubmitted(update_run_id, reason='runtime_credentials_write_failed')
        return {
            'started': False,
            'reason': 'runtime_credentials_write_failed',
            'run_id': update_run_id,
            'error_type': exc.__class__.__name__,
        }

    safe = safe_task_id(update_run_id)
    stdout_path = paths['task_root'] / f'{safe}_runner_stdout.log'
    stderr_path = paths['task_root'] / f'{safe}_runner_stderr.log'
    env = os.environ.copy()
    env['PYTHONPATH'] = str(ALYX_ROOT)
    cmd = [
        sys.executable,
        '-m',
        'plugins.arsenal.arsenal_catalog_update_runner',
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
                cwd=str(ALYX_ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                start_new_session=True,
            )
    except Exception as exc:
        clear_active_run(update_run_id)
        arsenal_session_lifecycle.release_unsubmitted(update_run_id, reason='catalog_runner_spawn_failed')
        _runtime_credential_path(update_run_id).unlink(missing_ok=True)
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
    try:
        arsenal_session_lifecycle.register_bootstrap_process(update_run_id, pid=proc.pid)
    except Exception as exc:
        audit(
            'arsenal_catalog_update_runner_identity_registration_deferred',
            run_id=update_run_id,
            pid=proc.pid,
            error_type=exc.__class__.__name__,
        )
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
    return arsenal_catalog_update_recording._source_category(text) or text


def _scan_categories(state: dict[str, Any]) -> tuple[str, ...]:
    categories = dict.fromkeys((*state.get('discovered_categories', {}), *TARGET_CATEGORIES))
    return tuple(category for category in categories if category not in SKIPPED_DISCOVERED_CATEGORIES)
















def _load_scan_state(paths: dict[str, Path]) -> dict[str, Any]:
    try:
        data = json.loads(paths['scan_state'].read_text(encoding='utf-8'))
    except Exception:
        data = {}
    state = data if isinstance(data, dict) else {}
    if 'rail_discovery_required' not in state and paths.get('dispatch') and paths['dispatch'].is_file():
        dispatch = json.loads(paths['dispatch'].read_text(encoding='utf-8'))
        if (dispatch.get('catalog_update') or {}).get('discover_rail') is True:
            state['rail_discovery_required'] = True
    for field in ('current_category', 'required_next_category'):
        if str(state.get(field) or '') in SKIPPED_DISCOVERED_CATEGORIES:
            state.pop(field)
    return state


def _save_scan_state(paths: dict[str, Path], state: dict[str, Any]) -> None:
    state['updated_at'] = datetime.now(timezone.utc).isoformat()
    _write_json(paths['scan_state'], state)


def _catalog_title_key(value: Any) -> str:
    text = str(value or '').casefold().replace('×', 'x')
    return re.sub(r'[^0-9a-z\u4e00-\u9fff]+', '', text)


def _purchase_marker_family_key(value: Any) -> str:
    """Normalize carousel quantities and bounded OCR numeral confusions.

    Roman ``II`` in model-like product names is commonly read as ``Il``,
    ``I1``, ``l1`` or ``11``.  Fold only a two-character confusable token that
    sits directly between a numeric model fragment and a Chinese name suffix;
    this keeps ordinary words and real numeric quantities distinct.  The key is
    private reconciliation state and never rewrites the catalog title.
    """
    key = re.sub(r'x\d+$', '', _catalog_title_key(value), flags=re.I)
    return re.sub(r'(?<=\d)[il1]{2}(?=[\u4e00-\u9fff])', 'ii', key)






_LEDGER_NON_PRODUCT_TITLE_KEYS = {
    _catalog_title_key(value) for value in (
        '可能包含', '可能包含以下物品', '包含', '包含以下内容', '内含',
        '可获得', '可能掉落', '以下奖励', 'may contain', 'contains', 'includes',
        '最佳价格', '最实惠', '最新', '热门',
    )
}


def _ledger_product_title_candidate(value: Any) -> bool:
    """Reject UI/body labels that cannot establish a product identity."""
    key = _catalog_title_key(value)
    # Prices, gold amounts and icon debris can be OCR'd as strings such as
    # ``1063 750 ≥``.  They are useful raw frame evidence, but they cannot
    # name a product or bind a neighbouring USD price to a card.  Require at
    # least one real letter (Unicode-aware, including Chinese) before a token
    # may participate in the private title-to-price association.
    return bool(key) and key not in _LEDGER_NON_PRODUCT_TITLE_KEYS and any(
        character.isalpha() for character in key
    )




def _current_capture_path(paths: dict[str, Path]) -> str:
    capture = _load_current_page_fact(paths)
    return str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()


_CATALOG_SCREEN_OCR = None


def _ocr_frame_path(paths: dict[str, Path], screenshot: str) -> Path:
    return paths['task_root'] / 'ocr_frames' / (hashlib.sha256(screenshot.encode()).hexdigest() + '.json')


def _augment_purchase_marker_ocr(image_path: str, words: list[dict[str, Any]],
                                 image_size: list[int]) -> list[dict[str, Any]]:
    """Recover fraction badges that full-frame OCR reduced to one digit.

    This is OCR evidence only.  It neither identifies a category nor decides a
    product outcome; the ledger still requires model-selected detail entry.
    """
    if len(image_size) != 2 or _CATALOG_SCREEN_OCR is None:
        return words
    width, height = image_size
    existing = [word for word in words
                if re.fullmatch(r'\s*\d+\s*[/／]\s*\d+\s*', str(word.get('text') or ''))]
    from PIL import Image, ImageEnhance, ImageOps
    import cv2
    import numpy as np
    augmented = list(words)
    with Image.open(image_path) as source:
        source = source.convert('RGB')
        pixels = np.asarray(source)
        red, green, blue = (pixels[:, :, index].astype(np.int16) for index in range(3))
        teal_mask = (
            (red < 120) & (green >= 70) & (green <= 230)
            & (blue >= 70) & (blue <= 230)
            & (np.abs(green - blue) <= 100) & ((green - red) >= 20)
        )
        _, _, component_stats, _ = cv2.connectedComponentsWithStats(
            teal_mask.astype(np.uint8), 8,
        )
        marker_boxes: list[tuple[int, int, int, int]] = []
        for left, top, marker_width, marker_height, area in component_stats[1:]:
            fill_ratio = float(area) / max(int(marker_width) * int(marker_height), 1)
            if not (
                .011 * width <= marker_width <= .030 * width
                and .025 * height <= marker_height <= .065 * height
                and area >= .0002 * width * height and fill_ratio >= .65
                and .10 * width <= left <= .82 * width
            ):
                continue
            if any(
                abs(float(item.get('left') or 0) - float(left)) < width * .05
                and abs(float(item.get('top') or 0) - float(top)) < height * .06
                for item in existing
            ):
                continue
            marker_boxes.append((int(left), int(top), int(marker_width), int(marker_height)))
        # A store page exposes at most a few card columns.  Bounding secondary
        # OCR prevents decorative teal artwork from multiplying OCR work.
        candidates = sorted(marker_boxes, key=lambda box: (box[1], box[0]))[:4]
        for marker_left, marker_top, marker_width, marker_height in candidates:
            crop_left = max(marker_left - int(width * .012), 0)
            crop_top = max(marker_top - int(height * .015), 0)
            crop_right = min(marker_left + int(width * .07), width)
            crop_bottom = min(marker_top + marker_height + int(height * .025), height)
            crop = source.crop((crop_left, crop_top, crop_right, crop_bottom))
            crop = ImageEnhance.Contrast(ImageOps.grayscale(crop)).enhance(2.5)
            crop = crop.resize((max(crop.width * 4, 1), max(crop.height * 4, 1))).convert('RGB')
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as handle:
                    temporary = handle.name
                crop.save(temporary)
                recovered = _CATALOG_SCREEN_OCR.ocr_words_from_image(temporary)
            finally:
                if temporary:
                    Path(temporary).unlink(missing_ok=True)
            tokens = sorted(
                (item for item in recovered
                 if re.fullmatch(r'[\d/／]+', re.sub(r'\s+', '', str(item.get('text') or '')))),
                key=lambda item: float(item.get('left') or 0),
            )
            fraction = ''.join(re.sub(r'\s+', '', str(item.get('text') or '')).replace('／', '/')
                               for item in tokens)
            marker_text = fraction if re.fullmatch(r'\d+/\d+', fraction) else '__purchase_count_badge__'
            if any(
                (re.fullmatch(r'\s*\d+\s*[/／]\s*\d+\s*', str(item.get('text') or ''))
                 or str(item.get('text') or '') == '__purchase_count_badge__')
                and abs(float(item.get('left') or 0) - marker_left) < width * .08
                and abs(float(item.get('top') or 0) - marker_top) < height * .08
                for item in augmented
            ):
                continue
            augmented.append({
                'text': marker_text, 'left': marker_left, 'top': marker_top,
                'width': marker_width, 'height': marker_height,
                'confidence': min((float(item.get('confidence') or 0) for item in tokens), default=0),
                'source': ('secondary_purchase_marker_ocr'
                           if marker_text != '__purchase_count_badge__'
                           else 'purchase_count_badge_visual'),
            })
    return augmented


def _capture_private_ocr_frame(paths: dict[str, Path], capture: dict[str, Any]) -> dict[str, Any]:
    """Read every screenshot privately. Never classify a page or choose a control."""
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot:
        return {'ok': False, 'reason': 'ledger_screenshot_missing'}
    frame_path = _ocr_frame_path(paths, screenshot)
    if frame_path.is_file():
        return json.loads(frame_path.read_text(encoding='utf-8'))
    global _CATALOG_SCREEN_OCR
    try:
        from PIL import Image
        if _CATALOG_SCREEN_OCR is None:
            _CATALOG_SCREEN_OCR = _load_store_page_runner()
        image_path = openclaw_readable_path(screenshot)
        with Image.open(image_path) as image:
            size = list(image.size)
        words = _CATALOG_SCREEN_OCR.ocr_words_from_image(image_path)
        words = _augment_purchase_marker_ocr(image_path, words, size)
        failure = _CATALOG_SCREEN_OCR._rapidocr_failure()
        if failure:
            raise RuntimeError(failure)
        frame = {'ok': True, 'screenshot_path': screenshot, 'image_size': size, 'words': words}
    except Exception as exc:
        frame = {'ok': False, 'screenshot_path': screenshot, 'reason': f'ledger_ocr_failed:{type(exc).__name__}'}
    _write_json(frame_path, frame)
    return frame


def _ocr_category_headings(frame: dict[str, Any]) -> list[dict[str, Any]]:
    """Observe standalone, large central section titles, never product substrings."""
    if not frame.get('ok'):
        return []
    size = frame.get('image_size') or []
    if len(size) != 2 or not all(isinstance(value, (int, float)) and value > 0 for value in size):
        return []
    width, height = size
    headings = []
    for word in frame.get('words') or []:
        label = re.sub(r'\s+', '', str(word.get('text') or ''))
        if label not in CATALOG_LEDGER_CATEGORY_LABELS:
            continue
        left, top, word_width, word_height = (float(word.get(key) or 0)
                                             for key in ('left', 'top', 'width', 'height'))
        # Section headings are large text in the central catalog area, including
        # headings revealed near the bottom by a scroll. Card contents/labels
        # and left-rail text must not become a category-boundary observation.
        if not (.45 * width <= left + word_width / 2 <= .8 * width
                and .06 * height <= top < .96 * height and word_height >= .03 * height):
            continue
        headings.append({'label': label, 'bbox': [left, top, word_width, word_height]})
    return sorted(headings, key=lambda item: (item['bbox'][1], item['bbox'][0]))


def _save_catalog_capture(paths: dict[str, Path], capture: dict[str, Any],
                          *, state: dict[str, Any] | None = None) -> None:
    """Persist the current visual frame without creating product observations."""
    _persist_desktop_capture(paths, capture)



def _ocr_price_groups(frame: dict[str, Any]) -> list[dict[str, Any]]:
    """Return private card evidence groups without treating OCR text as identity.

    A group preserves its raw price-token bboxes. Adjacent tokens on one price
    baseline (for example old + sale USD) are one card-price group; separated
    columns remain separate groups even when their current USD is identical.
    A standalone purchase-count marker is also a card obligation: it can reveal
    an offer that rotates between gold and USD, so it survives without USD text.
    """
    width, height = frame['image_size']
    words = frame.get('words') or []
    entries: list[dict[str, Any]] = []
    for price in words:
        # Preserve incomplete tokens verbatim. In particular, "$4.9" must not
        # become "$4", and a clipped token must not become a detail obligation.
        prices = list(re.finditer(r'\$\s*([\d.,]+)', str(price.get('text') or '')))
        left = float(price.get('left') or 0)
        top = float(price.get('top') or 0)
        word_width = max(float(price.get('width') or 0), 1.0)
        word_height = max(float(price.get('height') or 0), 1.0)
        px = left + word_width / 2
        py = top
        if not prices or px < width * .14 or py < height * .18:
            continue
        text = str(price.get('text') or '')
        token_bboxes = []
        for match in prices:
            start, end = match.span()
            text_length = max(len(text), 1)
            token_left = left + word_width * start / text_length
            token_width = max(1.0, word_width * (end - start) / text_length)
            token_bboxes.append({
                'price_text': '$' + match.group(1),
                'bbox': [round(token_left, 3), round(top, 3), round(token_width, 3), round(word_height, 3)],
            })
        entries.append({
            'bbox': [left, top, word_width, word_height],
            'tokens': token_bboxes,
        })

    # First form visual baseline rows, then walk each row strictly left-to-right.
    # A global top/left walk can see the right card's old price before the left
    # card's sale price and incorrectly merge across cards.
    baseline_rows: list[list[dict[str, Any]]] = []
    baseline_tolerance = max(height * .015, 12)
    for entry in sorted(entries, key=lambda item: float(item['bbox'][1])):
        top = float(entry['bbox'][1])
        matching = [row for row in baseline_rows if abs(float(row[0]['bbox'][1]) - top) <= baseline_tolerance]
        if matching:
            min(matching, key=lambda row: abs(float(row[0]['bbox'][1]) - top)).append(entry)
        else:
            baseline_rows.append([entry])

    groups: list[dict[str, Any]] = []
    horizontal_gap = max(width * .06, 32)
    for row in baseline_rows:
        group: dict[str, Any] | None = None
        for entry in sorted(row, key=lambda item: float(item['bbox'][0])):
            left, top, entry_width, entry_height = entry['bbox']
            right = left + entry_width
            if group is None:
                group = {'bbox': [left, top, entry_width, entry_height], 'usd_tokens': list(entry['tokens'])}
                groups.append(group)
                continue
            group_left, group_top, group_width, group_height = group['bbox']
            group_right = group_left + group_width
            if left - group_right > horizontal_gap:
                group = {'bbox': [left, top, entry_width, entry_height], 'usd_tokens': list(entry['tokens'])}
                groups.append(group)
                continue
            group_right = max(group_right, right)
            group_bottom = max(group_top + group_height, top + entry_height)
            group['bbox'] = [group_left, min(group_top, top), group_right - group_left, group_bottom - min(group_top, top)]
            group['usd_tokens'].extend(entry['tokens'])

    groups.sort(key=lambda item: (float(item['bbox'][1]), float(item['bbox'][0])))

    for group in groups:
        bbox = group['bbox']
        px = float(bbox[0]) + float(bbox[2]) / 2
        py = float(bbox[1])
        # Bound a price column by its neighbouring price groups. A header is
        # the first text row in that column after the preceding price row,
        # not the last body/reward label encountered above this price.
        peers = [other for other in groups if other is not group
                 and abs(float(other['bbox'][1]) - py) <= max(height * .015, 12)]
        peer_centers = [float(other['bbox'][0]) + float(other['bbox'][2]) / 2 for other in peers]
        column_left = max([width * .14, px - width * .18]
                          + [(other + px) / 2 for other in peer_centers if other < px])
        column_right = min([width, px + width * .18]
                           + [(other + px) / 2 for other in peer_centers if other > px])
        previous_price_bottom = max([
            float(other['bbox'][1]) + float(other['bbox'][3]) for other in groups
            if float(other['bbox'][1]) < py - height * .04
            and column_left < float(other['bbox'][0]) + float(other['bbox'][2]) / 2 < column_right
        ], default=height * .10)
        # Only a title vertically above this price, in the same bounded card
        # column and within 60% of the frame height, is eligible. Never fall
        # back to a neighbouring column or a title below the price.
        titles = []
        for word in words:
            title = str(word.get('text') or '').strip()
            tx = float(word.get('left') or 0) + float(word.get('width') or 0) / 2
            ty = float(word.get('top') or 0)
            bottom = ty + max(float(word.get('height') or 0), 0)
            if not (column_left < tx < column_right and previous_price_bottom < ty
                    and bottom <= py and 0 < py - bottom <= height * .60):
                continue
            if _catalog_title_key(title) in {_catalog_title_key(label) for label in TARGET_CATEGORY_LABELS}:
                continue
            if ('$' in title or re.fullmatch(r'[\d\s.,xX×%+\-]+', title)
                    or re.match(r'^(剩余|购买|限购|\d+天|\d+小时)', title)
                    or len(_catalog_title_key(title)) < 4
                    or not _ledger_product_title_candidate(title)):
                continue
            titles.append((ty, tx, title))
        first_y = min((item[0] for item in titles), default=0)
        header_names = list(dict.fromkeys(item[2] for item in titles
                                          if item[0] - first_y < height * .025))
        group['ocr_title_candidates'] = header_names if len(header_names) == 1 else []
        group['ocr_title_hint'] = header_names[0] if len(header_names) == 1 else ''
        group['price_text'] = str(group['usd_tokens'][-1]['price_text'])

    # Purchase-count badges sit directly below a card title in the live shop
    # (for example Concept 1B -> 1/2). They are not prices and never establish
    # identity. Bind only an exact standalone numeric fraction to one unique
    # nearby title above it in the same card column.
    marker_pattern = re.compile(r'^\s*(\d+)\s*[/／]\s*(\d+)\s*$')
    for marker in words:
        marker_text = str(marker.get('text') or '').strip()
        match = marker_pattern.fullmatch(marker_text)
        visual_badge = marker_text == '__purchase_count_badge__'
        if not match and not visual_badge:
            continue
        left = float(marker.get('left') or 0)
        top = float(marker.get('top') or 0)
        marker_width = max(float(marker.get('width') or 0), 1.0)
        marker_height = max(float(marker.get('height') or 0), 1.0)
        mx = left + marker_width / 2
        title_candidates = []
        for word in words:
            title = str(word.get('text') or '').strip()
            if not title or word is marker or '$' in title or marker_pattern.fullmatch(title) or title == '__purchase_count_badge__':
                continue
            tx = float(word.get('left') or 0) + float(word.get('width') or 0) / 2
            ty = float(word.get('top') or 0)
            if not (0 < top - ty <= height * .12 and abs(tx - mx) <= width * .14):
                continue
            if re.fullmatch(r'[\d\s.,xX×%+\-]+', title) or re.match(r'^(剩余|购买|限购|\d+天|\d+小时)', title):
                continue
            if len(_catalog_title_key(title)) < 4 or not _ledger_product_title_candidate(title):
                continue
            title_candidates.append((top - ty, abs(tx - mx), title))
        if not title_candidates:
            # Wide hero cards place the count badge above the large title.
            # Accept one nearby title below only when its left edge remains in
            # the badge's card column; this does not apply to ordinary compact
            # cards, whose title-above relationship was handled first.
            for word in words:
                title = str(word.get('text') or '').strip()
                if not title or word is marker or '$' in title or marker_pattern.fullmatch(title) or title == '__purchase_count_badge__':
                    continue
                tx = float(word.get('left') or 0)
                ty = float(word.get('top') or 0)
                if not (0 < ty - top <= height * .38 and abs(tx - left) <= width * .08):
                    continue
                if re.fullmatch(r'[\d\s.,xX×%+\-]+', title) or re.match(r'^(剩余|购买|限购|\d+天|\d+小时)', title):
                    continue
                if len(_catalog_title_key(title)) < 4 or not _ledger_product_title_candidate(title):
                    continue
                title_candidates.append((ty - top, abs(tx - left), title))
        if not title_candidates:
            continue
        title_candidates.sort(key=lambda item: (item[0], item[1]))
        best = title_candidates[0]
        if len(title_candidates) > 1 and best[:2] == title_candidates[1][:2]:
            continue
        title = best[2]
        title_key = _catalog_title_key(title)
        matching_groups = [
            group for group in groups
            if {_catalog_title_key(item) for item in group.get('ocr_title_candidates') or []} == {title_key}
        ]
        if not matching_groups:
            def quantity_family_key(value: str) -> str:
                return re.sub(r'(?:x|×)\d+$', '', _catalog_title_key(value), flags=re.I)
            title_family = quantity_family_key(title)
            family_groups = [
                group for group in groups
                if title_family and {
                    quantity_family_key(item) for item in group.get('ocr_title_candidates') or []
                } == {title_family}
            ]
            if len(family_groups) == 1:
                matching_groups = family_groups
        marker_fields = {
            'purchase_count_text': (f'{match.group(1)}/{match.group(2)}' if match else 'badge_detected'),
            'requires_detail_reason': 'purchase_count_marker',
        }
        if len(matching_groups) == 1:
            matching_groups[0].update(marker_fields)
            continue
        groups.append({
            'bbox': [left, top, marker_width, marker_height],
            'usd_tokens': [],
            'price_text': '',
            'ocr_title_candidates': [title],
            'ocr_title_hint': title,
            **marker_fields,
        })
    _attach_card_countdowns(groups, words, width=width, height=height)
    groups.sort(key=lambda item: (float(item['bbox'][1]), float(item['bbox'][0])))
    return groups


def _normalized_card_countdown(value: Any) -> str:
    """Return one strict storefront countdown, never a general OCR duration."""
    text = re.sub(r'\s+', '', str(value or '')).replace('小時', '小时').replace('時', '时')
    text = re.sub(r'^(?:剩余|剩餘)', '', text)
    # The storefront clock glyph is frequently OCR'd as a circled symbol and
    # remains part of the same token (for example ``①9时``).
    text = re.sub(r'^[^0-9]+', '', text)
    match = re.fullmatch(r'(?:(\d+)天)?(?:(\d+)(?:小时|时))?', text)
    if not match or not any(part is not None for part in match.groups()):
        return ''
    days = int(match.group(1) or 0)
    hours = int(match.group(2) or 0)
    if days * 24 + hours <= 0:
        return ''
    return (f'{days}天' if days else '') + (f'{hours}时' if hours else '')


def _attach_card_countdowns(groups: list[dict[str, Any]], words: list[dict[str, Any]],
                            *, width: float, height: float) -> None:
    """Attach an OCR timer only to one same-card title/price group.

    Countdown evidence is passive catalog metadata. It never creates a group,
    changes a disposition, or participates in scroll/category/action gates.
    """
    for word in words:
        countdown = _normalized_card_countdown(word.get('text'))
        if not countdown:
            continue
        left = float(word.get('left') or 0)
        top = float(word.get('top') or 0)
        word_width = max(float(word.get('width') or 0), 1.0)
        word_height = max(float(word.get('height') or 0), 1.0)
        cx = left + word_width / 2
        cy = top + word_height / 2
        if cx < width * .14 or top < height * .18:
            continue
        candidates: list[tuple[float, dict[str, Any]]] = []
        for group in groups:
            titles = {
                _catalog_title_key(title)
                for title in group.get('ocr_title_candidates') or []
                if _ledger_product_title_candidate(title)
            }
            if len(titles) != 1:
                continue
            title_words = [
                item for item in words
                if _catalog_title_key(item.get('text')) in titles
            ]
            if not title_words:
                continue
            title = min(title_words, key=lambda item: abs(
                float(item.get('left') or 0) + float(item.get('width') or 0) / 2 - cx))
            title_top = float(title.get('top') or 0)
            if not (title_top < top and top - title_top <= height * .55):
                continue
            bbox = group.get('bbox') if isinstance(group.get('bbox'), list) else []
            if len(bbox) != 4:
                continue
            gx = float(bbox[0]) + float(bbox[2]) / 2
            gy = float(bbox[1])
            has_usd = bool(group.get('usd_tokens'))
            if has_usd and not (top < gy and gy - top <= height * .45):
                continue
            if not has_usd and not (cy >= float(bbox[1]) and cy - float(bbox[1]) <= height * .55):
                continue
            horizontal = abs(cx - gx)
            if horizontal > width * .16:
                continue
            candidates.append((horizontal + abs(gy - cy) * .08, group))
        candidates.sort(key=lambda item: item[0])
        if not candidates or (len(candidates) > 1 and abs(candidates[1][0] - candidates[0][0]) < 1.0):
            continue
        group = candidates[0][1]
        if group.get('remaining_delist_time'):
            continue
        group['remaining_delist_time'] = countdown
        group['remaining_delist_bbox'] = [left, top, word_width, word_height]
















def _grid_cell_raw_point(paths: dict[str, Path], grid_cell: Any) -> list[float] | None:
    """Map the model's current grid cell into raw OCR-frame coordinates."""
    grid_path = _current_capture_grid_path(paths)
    if grid_path is None:
        return None
    try:
        grid = json.loads(grid_path.read_text(encoding='utf-8'))
    except Exception:
        return None
    if not isinstance(grid, dict):
        return None
    match = re.fullmatch(r'R(\d{1,2})C(\d{1,2})(?::([1-4]))?', str(grid_cell or '').strip(), re.I)
    if not match:
        return None
    target = f'R{int(match.group(1)):02d}C{int(match.group(2)):02d}'
    quadrant = int(match.group(3)) if match.group(3) else None
    offset = grid.get('coordinate_origin_offset') if isinstance(grid.get('coordinate_origin_offset'), list) else [0, 0]
    try:
        offset_x, offset_y = float(offset[0] or 0), float(offset[1] or 0)
    except (IndexError, TypeError, ValueError):
        offset_x, offset_y = 0.0, 0.0
    for cell in grid.get('cells') or []:
        if not isinstance(cell, dict) or str(cell.get('id') or '').strip().upper() != target:
            continue
        if quadrant is None and isinstance(cell.get('center'), list) and len(cell['center']) == 2:
            return [offset_x + float(cell['center'][0]), offset_y + float(cell['center'][1])]
        rect = cell.get('rect')
        if not isinstance(rect, list) or len(rect) != 4:
            return None
        try:
            left, top, width, height = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
        except (TypeError, ValueError):
            return None
        x_factor = .5 if quadrant is None else (.25 if quadrant in {1, 3} else .75)
        y_factor = .5 if quadrant is None else (.25 if quadrant in {1, 2} else .75)
        return [offset_x + left + width * x_factor, offset_y + top + height * y_factor]
    return None










def _current_detail_screenshot_path(paths: dict[str, Path]) -> str:
    try:
        capture = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
    except Exception:
        return ''
    if not isinstance(capture, dict):
        return ''
    return str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()






def _action_result_executed(action_result: dict[str, Any]) -> bool:
    """Accept detail-entry provenance only from the executor's durable result."""
    return isinstance(action_result, dict) and action_result.get('executed') is True


def _load_current_page_fact(paths: dict[str, Path]) -> dict[str, Any]:
    """Read the already-bound frame; result/error paths must not recapture."""
    return _load_desktop_capture(paths)


def _detail_source_category(state: dict[str, Any]) -> str:
    """Pre-shop detail facts belong to push, never to the first scan target."""
    current = _category_key(str(state.get('current_category') or ''))
    if current in _scan_categories(state):
        return current
    if not current and not state.get('visited_categories') and not state.get('completed_categories'):
        return arsenal_catalog_update_recording.PUSH_SOURCE_CATEGORY
    return ''


_FAMILY_CONTROL_EVIDENCE = {
    '上个', '上一个', '下个', '下一个', '同组箭头', '页码圆点',
}

_RECORDING_STRUCTURE_INTERNAL = {
    'single_product': (False, ''),
    'all_visible_family': (True, 'all_visible'),
    'paged_family': (True, 'paged_next'),
}


def _derive_internal_family_fields(payload: dict[str, Any]) -> str:
    """Make one model-owned structure field the sole family discriminator.

    Legacy callers without recording_structure remain readable inside the
    backend, but the native model schema exposes only recording_structure.
    A model call may never submit both owners.
    """
    if 'recording_structure' not in payload:
        return ''
    structure = str(payload.get('recording_structure') or '').strip()
    internal = _RECORDING_STRUCTURE_INTERNAL.get(structure)
    if internal is None:
        return 'recording_structure_invalid'
    if 'is_family_product' in payload or 'family_display_mode' in payload:
        return 'recording_structure_conflicts_with_legacy_family_fields'
    is_family, display_mode = internal
    payload['is_family_product'] = is_family
    if display_mode:
        payload['family_display_mode'] = display_mode
    return ''


def _all_visible_family_identity_error(payload: dict[str, Any]) -> str:
    """Bind a selected child and every sibling to one model-declared family."""
    base_key = _catalog_title_key(payload.get('family_base_title'))
    family_key = _catalog_title_key(payload.get('family_title'))
    selected_key = _catalog_title_key(payload.get('product_title'))
    if not base_key:
        return 'all_visible_family_base_title_required'
    if re.search(r'系列\s*$', str(payload.get('family_base_title') or '').strip()):
        return 'all_visible_family_base_title_must_not_end_with_series'
    if family_key != f'{base_key}系列':
        return 'all_visible_family_title_must_match_base'
    members = payload.get('family_members')
    if not isinstance(members, list) or len(members) < 2:
        return 'all_visible_family_members_required'
    member_keys = [
        _catalog_title_key(item.get('title'))
        for item in members if isinstance(item, dict)
    ]
    if len(member_keys) != len(members) or any(
        not key.startswith(base_key) or key == base_key for key in member_keys
    ):
        return 'all_visible_family_members_must_share_base'
    if selected_key not in member_keys:
        return 'all_visible_selected_child_must_be_family_member'
    return ''


def _recording_layout_evidence_error(payload: dict[str, Any]) -> str:
    """Reject a recording whose model-authored layout evidence contradicts its branch."""
    evidence = payload.get('layout_evidence')
    required = {'visible_usd_options', 'visible_family_controls'}
    if (not isinstance(evidence, dict) or not required <= evidence.keys()
            or evidence.keys() - required - {'quantity_selector'}):
        return 'recording_layout_evidence_required'
    raw_options = evidence.get('visible_usd_options')
    raw_controls = evidence.get('visible_family_controls')
    if not isinstance(raw_options, list) or not raw_options:
        return 'visible_usd_options_required'
    if not isinstance(raw_controls, list):
        return 'visible_family_controls_must_be_array'
    controls = [str(item or '').strip() for item in raw_controls]
    if any(not item or item not in _FAMILY_CONTROL_EVIDENCE for item in controls):
        return 'invalid_visible_family_control'
    if len(set(controls)) != len(controls):
        return 'duplicate_visible_family_control'
    options: list[tuple[str, str]] = []
    for item in raw_options:
        if not isinstance(item, dict) or set(item) != {'title', 'price_text'}:
            return 'invalid_visible_usd_option'
        title = str(item.get('title') or '').strip()
        price_text = str(item.get('price_text') or '').strip()
        if not title or arsenal_catalog_update_recording.usd_price_from_text(price_text) is None:
            return 'invalid_visible_usd_option'
        options.append((title, price_text))
    normalized_options = {
        (_catalog_title_key(title), arsenal_catalog_update_recording.usd_price_from_text(price_text))
        for title, price_text in options
    }
    if len(normalized_options) != len(options):
        return 'duplicate_visible_usd_option'
    is_family = payload.get('is_family_product') is True
    mode = str(payload.get('family_display_mode') or '').strip()
    current = (
        _catalog_title_key(payload.get('product_title')),
        arsenal_catalog_update_recording.usd_price_from_text(payload.get('price_text')),
    )
    if 'quantity_selector' in evidence:
        selector = evidence['quantity_selector']
        if mode != 'paged_next' or not is_family or controls or len(options) != 1:
            return 'quantity_selector_requires_paged_family_with_one_visible_usd_price'
        if not isinstance(selector, dict) or set(selector) != {'options', 'selected'}:
            return 'quantity_selector_requires_options_and_selected'
        quantities = selector['options']
        selected = selector['selected']
        if (not isinstance(quantities, list)
                or not 2 <= len(quantities) <= arsenal_catalog_update_recording.MAX_FAMILY_NAVIGATION_COUNT
                or any(not isinstance(option, str) or not re.fullmatch(r'X[1-9][0-9]{0,3}', option) for option in quantities)
                or len(set(quantities)) != len(quantities) or selected not in quantities):
            return 'quantity_selector_requires_all_distinct_options_and_visible_selection'
        suffix = selected.lower()
        if current not in normalized_options or not current[0].endswith(suffix) or current[0] == suffix:
            return 'quantity_selector_title_and_price_must_match_selected_option'
        return ''
    if not is_family:
        if len(options) != 1 or controls:
            return 'ordinary_recording_requires_one_usd_option_and_no_family_controls'
        if current not in normalized_options:
            return 'ordinary_recording_layout_must_match_product'
        return ''
    if mode == 'all_visible':
        if len(options) < 2 or controls:
            return 'all_visible_requires_multiple_usd_options_and_no_paged_controls'
        identity_error = _all_visible_family_identity_error(payload)
        if identity_error:
            return identity_error
        members = payload.get('family_members')
        if not isinstance(members, list):
            return 'all_visible_family_members_required'
        normalized_members = {
            (
                _catalog_title_key(item.get('title')),
                arsenal_catalog_update_recording.usd_price_from_text(item.get('price_text')),
            )
            for item in members if isinstance(item, dict)
        }
        if normalized_members != normalized_options or len(normalized_members) != len(members):
            return 'all_visible_layout_must_match_family_members'
        return ''
    if mode == 'paged_next':
        if not controls:
            return 'paged_next_requires_visible_family_controls'
        if current not in normalized_options:
            return 'paged_next_layout_must_include_current_member'
        return ''
    return 'family_display_mode_required'


def _family_expected_member_count(traversal: dict[str, Any]) -> int:
    """Return the minimum member count proven by the entry card marker."""
    entry = traversal.get('entry_product') if isinstance(traversal.get('entry_product'), dict) else {}
    marker = str(entry.get('purchase_count_text') or '').strip()
    match = re.fullmatch(r'\s*\d+\s*/\s*(\d+)\s*', marker)
    if not match:
        return 2
    try:
        return max(2, min(int(match.group(1)), arsenal_catalog_update_recording.MAX_FAMILY_NAVIGATION_COUNT))
    except (TypeError, ValueError):
        return 2


def _family_visited_position_count(traversal: dict[str, Any], observed: list[dict[str, Any]]) -> int:
    """Count distinct model-visited pages without turning non-USD pages into products."""
    digests = {
        str(item.get('_frame_digest') or '')
        for item in observed if isinstance(item, dict) and str(item.get('_frame_digest') or '')
    }
    digests.update(
        str(item) for item in traversal.get('navigation_frame_digests') or [] if str(item)
    )
    return max(len(digests), len(observed))


def validate_recording_product_against_current_detail(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate model-recorded facts without requiring a card-to-detail binding."""
    declared_page_type = str(payload.get('page_type') or '').strip()
    if declared_page_type not in {'product_detail_page', 'push_product_page'}:
        return {'ok': False, 'reason': 'recording_product_requires_model_declared_product_page'}
    if {'grid_cell', 'wheel_delta', 'family_navigation_direction', 'waiting', 'visible_product_title'}.intersection(payload):
        return {'ok': False, 'reason': 'recording_product_accepts_detail_facts_only'}
    structure_error = _derive_internal_family_fields(payload)
    if structure_error:
        return {
            'ok': False,
            'reason': structure_error,
            'required_action': 'recording_product',
            'recovery_hint': (
                'Re-read the whole current detail and submit exactly one recording_structure: '
                'single_product, all_visible_family, or paged_family. Do not submit '
                'is_family_product or family_display_mode; the backend derives both.'
            ),
        }
    paths = artifact_paths(str(run_id or '').strip())
    state = _load_scan_state(paths)
    detail_source = _detail_source_category(state)
    completed = {_category_key(str(item)) for item in (state.get('completed_categories') or [])}
    first_unsettled = next((key for key in _scan_categories(state) if key not in completed), '')
    current_category = _category_key(str(state.get('current_category') or ''))
    if declared_page_type == 'product_detail_page' and (
        current_category not in _scan_categories(state) or current_category != first_unsettled
    ):
        return {
            'ok': False, 'reason': 'recording_requires_current_unfinished_category',
            'current_category': current_category, 'first_unsettled_category': first_unsettled,
            'required_action': 'coordinate_click',
            'recovery_hint': 'Acquire and verify the first unfinished category before recording its shop products. Limited-time popup products remain eligible for push_product_page.',
        }
    capture = _load_current_page_fact(paths)
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    bound_category = (arsenal_catalog_update_recording.PUSH_SOURCE_CATEGORY
                      if declared_page_type == 'push_product_page' else
                      detail_source if detail_source in _scan_categories(state) else '')
    source_category = _category_key(str(payload.get('source_category') or ''))
    if bound_category:
        if source_category and source_category != bound_category:
            return {'ok': False, 'reason': 'recording_category_must_match_current_category'}
        source_category = bound_category
        payload['source_category'] = source_category
    if source_category not in (*_scan_categories(state), arsenal_catalog_update_recording.PUSH_SOURCE_CATEGORY):
        return {'ok': False, 'reason': 'invalid_source_category'}
    layout_error = _recording_layout_evidence_error(payload)
    if layout_error:
        return {
            'ok': False,
            'reason': layout_error,
            'required_action': 'recording_product',
            'recovery_hint': (
                'Re-read the whole current detail image and submit layout_evidence. One visible USD option with no '
                'family controls requires recording_structure=single_product; multiple simultaneously visible USD '
                'prices require recording_structure=all_visible_family. Arrows, page dots, or quantity buttons that '
                'only show the selected price require paged_family. For quantity buttons use layout_evidence.quantity_selector '
                'and record the selected quantity before clicking another.'
            ),
        }
    paged_next = bool(payload.get('is_family_product')) and payload.get('family_display_mode') == 'paged_next'
    if paged_next:
        if 'family_members' in payload:
            return {'ok': False, 'reason': 'paged_next_requires_current_member_only'}
        # Recording is the only source of member facts. Movement never submits
        # or creates them, and screenshot identity remains backend-owned.
        member = _family_member_from_recording(payload, capture)
        if not member:
            return {'ok': False, 'reason': 'family_member_facts_required'}
        payload['family_members'] = [member]
    schema_record, reason = arsenal_catalog_update_recording.validate_record(payload)
    if not schema_record:
        return {'ok': False, 'reason': reason or 'invalid_recording_schema'}
    if screenshot:
        payload['detail_screenshot_path'] = screenshot
    if paged_next:
        # Use the recorder-normalized member so its observation timestamp and
        # fixed countdown survive deferred family aggregation and final apply.
        member = schema_record['family_members'][0]
        # Validation intentionally strips backend-private fields. Rebind the
        # current frame identity after normalization; it never enters the
        # public recording schema or final catalog record.
        member['_frame_digest'] = _screenshot_digest(screenshot)
        return _collect_paged_family_recording(paths, run_id, payload, member)
    if _load_scan_state(paths).get('family_traversal'):
        return {'ok': False, 'reason': 'pending_family_requires_paged_member_recording', 'required_action': 'recording_product',
                'recovery_hint': 'The family is still pending. Submit only the current member under paged_next; do not change it to an ordinary or all_visible record.'}
    return {'ok': True}

def recording_product_tool_result(result: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(result) if isinstance(result, dict) else {}
    run_id = str(enriched.get('run_id') or '').strip()
    if not run_id:
        return enriched
    paths = artifact_paths(run_id)
    state = _load_scan_state(paths)
    if enriched.get('recorded'):
        state.pop('active_ledger_product', None)
        _save_scan_state(paths, state)
        enriched.setdefault('reason', 'Recording succeeded. Close the detail directly and continue the category scan; do not navigate the family again.')
        enriched.setdefault('required_action', 'coordinate_click')
    capture = _load_current_page_fact(paths)
    enriched.setdefault('status', 'product_recorded' if enriched.get('recorded') else 'product_recording_rejected')
    enriched.setdefault('terminal', False)
    if enriched.get('ok') is False and not enriched.get('terminal'):
        enriched.setdefault('recovery_hint', 'Read the rejection and latest detail image, then correct the rejected facts or use its required_action. Continue in this turn; never replay unchanged rejected facts or an already persisted recording.')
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
    return _shared_current_capture_grid_path(paths)


def _capture_grid_failure(capture: dict[str, Any]) -> str:
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot:
        return 'capture_screenshot_missing'
    visual_grid = capture.get('visual_grid') if isinstance(capture.get('visual_grid'), dict) else {}
    if visual_grid.get('ok'):
        return ''
    blockers = visual_grid.get('blockers') if isinstance(visual_grid.get('blockers'), list) else []
    return str(blockers[0] or 'capture_grid_unavailable') if blockers else 'capture_grid_unavailable'


def _capture_grid_unavailable_result(
    paths: dict[str, Path], *, run_id: str, action: str, command: dict[str, Any],
    capture: dict[str, Any], state: dict[str, Any], source_category: str, blocker: str,
    model_declaration: dict[str, Any],
) -> dict[str, Any]:
    result = {
        'ok': False, 'status': 'capture_grid_unavailable', 'run_id': run_id,
        'action': action, 'runner_action': command.get('action'), 'terminal': False,
        'executed': False, 'blocker': blocker,
        'reason': 'the current capture has no usable same-frame grid; this action cannot be confirmed',
        'required_action': 'waiting',
        'recovery_hint': 'Refresh the current frame. Do not treat a raw screenshot, blank capture, or missing grid as proof that the requested action completed.',
        '_openclaw_tool_result_bridge': bridge_for_capture(capture, state=state, last_action=action, source_category=source_category),
    }
    _append_command_history(paths, command, result, model_declaration=model_declaration)
    write_runner_status(paths['status'], result)
    return result


def _coordinate_grid_blocker(paths: dict[str, Path], payload: dict[str, Any]) -> str:
    raw_grid = _normalize_coordinate_grid_path(paths, payload)
    if not raw_grid:
        return 'missing_grid_json'
    readable = Path(raw_grid)
    task_root = paths['task_root']
    if not readable.is_file():
        translated = Path(openclaw_readable_path(raw_grid))
        # A same-run native path may legitimately be waiting for the grid
        # writer.  Keep that identity while polling instead of replacing it
        # with a non-existent cross-platform projection.
        try:
            readable.resolve().relative_to(task_root.resolve())
            native_same_run = True
        except ValueError:
            native_same_run = False
        if translated.is_file() or not native_same_run:
            readable = translated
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
    readable = Path(raw_grid)
    if not readable.is_file():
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
        'executed': False,
        'blocker': blocker,
        'reason': 'current capture grid/overlay is unavailable or stale; coordinate_click is not executable',
        'required_action': 'waiting',
        'recovery_hint': 'Use waiting to obtain a new frame/grid, then choose the control again from that new image. Do not reuse the unavailable grid or terminate just because this click was rejected.',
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
        'terminal': False,
        'executed': False,
        'reason': 'product_card routing requires one canonical scan_state.current_category; caller source_category is ignored',
        'recovery_hint': 'Use the newest screenshot to select the next unfinished target category through ordinary coordinate_click on its visible rail icon, verify the returned category, then select the product again.',
        '_openclaw_tool_result_bridge': bridge_for_capture(capture, state=state, last_action='product_card_category_binding_failed'),
    }
    _append_command_history(paths, {
        'action': action,
        'agent_decision': payload,
        'backend_routing': {'status': 'unbound', 'owner': 'scan_state.current_category'},
    }, result)
    write_runner_status(paths['status'], result)
    return result


def _append_command_history(paths: dict[str, Path], command: dict[str, Any], result: dict[str, Any] | None = None,
                            *, model_declaration: dict[str, Any] | None = None) -> None:
    if isinstance(result, dict) and result.get('terminal') is True:
        with _terminal_commit_lock(paths):
            _append_command_history_unlocked(paths, command, result, model_declaration=model_declaration)
        return
    _append_command_history_unlocked(paths, command, result, model_declaration=model_declaration)


def _append_command_history_unlocked(paths: dict[str, Path], command: dict[str, Any], result: dict[str, Any] | None = None,
                                     *, model_declaration: dict[str, Any] | None = None) -> None:
    paths['command_history'].mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    action = ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '_' for ch in str(command.get('action') or 'command'))
    payload = {'command': command}
    if model_declaration is not None:
        payload['model_declaration'] = dict(model_declaration)
    if isinstance(result, dict):
        payload['result'] = result
    _write_json(paths['command_history'] / f'{stamp}_{action}.json', payload)


def _terminal_result_from_history(paths: dict[str, Path]) -> dict[str, Any] | None:
    history_dir = paths.get('command_history')
    if not history_dir or not history_dir.exists():
        return None
    for path in sorted(history_dir.glob('*.json')):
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


def _terminal_commit_lock(paths: dict[str, Path]):
    """Serialize only durable terminal/result commits for one run artifact root."""
    status_path = Path(paths['status'])
    lock_path = status_path.parent / '.terminal_commit.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open('a+b')
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def _authoritative_terminal_result(paths: dict[str, Path], candidate: dict[str, Any]) -> dict[str, Any] | None:
    """Return the first durable terminal decision for this run, if any."""
    terminal = _terminal_result_from_history(paths)
    if terminal is None:
        try:
            status = json.loads(paths['status'].read_text(encoding='utf-8'))
        except Exception:
            status = {}
        terminal = status if isinstance(status, dict) and status.get('terminal') is True else None
    if not isinstance(terminal, dict):
        return None
    expected_run = str(candidate.get('run_id') or '').strip()
    terminal_run = str(terminal.get('run_id') or '').strip()
    if expected_run and terminal_run and expected_run != terminal_run:
        return None
    return terminal


def _read_authoritative_terminal(paths: dict[str, Path], candidate: dict[str, Any]) -> dict[str, Any] | None:
    with _terminal_commit_lock(paths):
        return _authoritative_terminal_result(paths, candidate)


def write_runner_status(status_path: str | Path, candidate: dict[str, Any]) -> dict[str, Any]:
    """Keep a durable terminal result authoritative over late in-flight actions."""
    path = Path(status_path)
    paths = {'status': path, 'command_history': path.parent / 'command_history'}
    with _terminal_commit_lock(paths):
        terminal = _authoritative_terminal_result(paths, candidate)
        if terminal is not None:
            _write_runner_status(path, terminal)
            return terminal
        _write_runner_status(path, candidate)
        return candidate


def _discard_inflight_action_after_terminal(
    paths: dict[str, Path],
    *,
    run_id: str,
    action: str,
    command: dict[str, Any],
    proc: Any,
    terminal_result: dict[str, Any],
    stage: str,
    model_declaration: dict[str, Any] | None,
) -> dict[str, Any]:
    """Retain a late UI result as evidence without resuming a terminal run."""
    try:
        late_action_result = json.loads(paths['store_action_result'].read_text(encoding='utf-8'))
    except Exception:
        late_action_result = {}
    discarded_result = {
        'ok': proc.returncode == 0,
        'status': 'late_action_result_discarded_after_terminal',
        'run_id': run_id,
        'action': action,
        'runner_action': command.get('action'),
        'returncode': int(proc.returncode),
        'stdout_tail': proc.stdout[-1000:],
        'stderr_tail': proc.stderr[-1000:],
        'store_action_result': late_action_result if isinstance(late_action_result, dict) else {},
        'terminal': False,
        'executed': True,
        'discarded_after_terminal': True,
        'discarded_stage': stage,
        'authoritative_terminal_status': str(terminal_result.get('status') or ''),
    }
    _append_command_history(paths, command, discarded_result, model_declaration=model_declaration)
    write_runner_status(paths['status'], terminal_result)
    return terminal_result


def _commit_final_catalog_business(
    paths: dict[str, Path],
    run_id: str,
    *,
    existing_apply_result: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Linearize terminal observation against the irreversible catalog commit."""
    with _terminal_commit_lock(paths):
        terminal = _authoritative_terminal_result(paths, {'run_id': run_id})
        if terminal is not None:
            return terminal, None, None
        if existing_apply_result:
            launch_notice_result = _publish_launch_notice_durably(paths, run_id, existing_apply_result)
            return None, existing_apply_result, launch_notice_result
        apply_result, launch_notice_result = _finalize_completed_catalog_run(paths, run_id)
        return None, apply_result, launch_notice_result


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
    if current in _scan_categories(state) and current not in completed:
        return current
    return next((key for key in _scan_categories(state) if key not in completed), '')


def _model_declared_categories(reason: Any) -> list[str]:
    """Extract explicit category names from QQMA's own action explanation.

    This is model-supplied semantics, not OCR or backend position inference.
    ASCII aliases require token boundaries so ordinary words cannot silently
    become category declarations.
    """
    text = str(reason or '').strip().casefold()
    if not text:
        return []
    declared: list[str] = []
    # Chinese category labels overlap ("优惠" is a suffix of "活动优惠").
    # Consume longer labels first so one explicit activity_offer declaration
    # cannot silently become two conflicting category declarations.
    remaining = text
    for category, label in sorted(
        ((key, TARGET_CATEGORY_LABEL_BY_KEY.get(key, '')) for key in TARGET_CATEGORIES),
        key=lambda item: len(item[1]), reverse=True,
    ):
        if label and label in remaining:
            declared.append(category)
            remaining = remaining.replace(label, ' ' * len(label))
    for category in TARGET_CATEGORIES:
        if category in declared:
            continue
        if re.search(rf'(?<![a-z0-9_]){re.escape(category)}(?![a-z0-9_])', text):
            declared.append(category)
    return [category for category in TARGET_CATEGORIES if category in declared]


def _prepare_catalog_desktop_command(paths: dict[str, Path], action: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Bind Arsenal's accepted action to the shared desktop runtime.

    Catalog routing is resolved before this call. It can add only private
    target/category routing; the runtime retains the public same-frame decision.
    """
    runtime_action = action
    public_fields = PUBLIC_ACTION_FIELDS[runtime_action]
    public_payload = {key: payload[key] for key in public_fields if key in payload}
    backend_decision = {
        key: payload[key]
        for key in ('target_type', 'source_category')
        if key in payload and str(payload[key] or '').strip()
    }
    return _prepare_desktop_command(
        runtime_action,
        public_payload,
        paths,
        source='arsenal_catalog_action',
        backend_decision=backend_decision,
    )


def _command_for_action(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Compatibility command formatter for non-runtime callers and old unit tests.

    Active catalogue movement calls `_prepare_catalog_desktop_command`; this
    fallback remains only for terminal abort history and legacy direct tests.
    """
    decision = {
        key: value
        for key, value in payload.items()
        if key in {'page_type', 'grid_json', 'grid_cell', 'window_rect', 'wheel_delta', 'target_type', 'source_category', 'reason'}
    }
    bound_grid = str(payload.get('_bound_grid_json') or '').strip()
    if bound_grid:
        decision['grid_json'] = bound_grid
    if action == 'abort_scan':
        runner_action = 'abort_with_report'
    else:
        runner_action = action
    # Catalog scrolling includes model-directed evidence recovery. Do not pass
    # it through recharge's fixed-forward navigation policy.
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


def _family_member_from_recording(payload: dict[str, Any], capture: dict[str, Any]) -> dict[str, Any] | None:
    title = str(payload.get('product_title') or '').strip()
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
        '_frame_digest': _screenshot_digest(screenshot),
    }


def _screenshot_digest(value: Any) -> str:
    path = Path(str(value or '').strip())
    if not path.is_file():
        return ''
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _note_family_navigation_frame(state: dict[str, Any], capture: dict[str, Any]) -> None:
    traversal = state.get('family_traversal') if isinstance(state.get('family_traversal'), dict) else {}
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    digest = _screenshot_digest(screenshot)
    if not digest:
        return
    if traversal:
        frames = traversal.setdefault('navigation_frame_digests', [])
        if digest not in frames:
            frames.append(digest)
        state['family_traversal'] = traversal
        return
    frames = state.setdefault('pre_record_family_frame_digests', [])
    if digest not in frames:
        frames.append(digest)


def _is_family_navigation_control_click(payload: dict[str, Any]) -> bool:
    """Limit carousel evidence to model-declared visible Chinese controls."""
    reason = re.sub(r'\s+', '', str(payload.get('reason') or ''))
    return any(label in reason for label in ('上一个', '上个', '下一个', '下个'))


def _remaining_family_quantities(traversal: dict[str, Any]) -> list[str]:
    recorded_titles = {_catalog_title_key(member['title']) for member in traversal['observed_members']}
    base = traversal['quantity_base_key']
    return [option for option in traversal['quantity_options'] if base + option.lower() not in recorded_titles]


def _complete_paged_family_collection(paths: dict[str, Path], state: dict[str, Any],
                                      traversal: dict[str, Any], payload: dict[str, Any],
                                      observed: list[dict[str, Any]], completion_key: str) -> dict[str, Any]:
    """Persist an explicitly finished collection until atomic recorder commit."""
    quantities = traversal.get('quantity_options')
    if quantities:
        expected_count = len(quantities)
        visited_count = expected_count - len(_remaining_family_quantities(traversal))
    else:
        expected_count = _family_expected_member_count(traversal)
        visited_count = _family_visited_position_count(traversal, observed)
    if visited_count < expected_count:
        return {
            'ok': False,
            'run_id': str(payload.get('run_id') or ''),
            'recorded': False,
            'recording_pending': True,
            'terminal': False,
            'status': 'family_collection_incomplete',
            'required_action': 'coordinate_click',
            'observed_member_count': len(observed),
            'visited_position_count': visited_count,
            'expected_member_count': expected_count,
            'reason': 'paged family cannot complete before every model-visible member position has been processed',
            'recovery_hint': (
                '只点击未录入的规格，选中后立即 recording_product。'
                if quantities else
                f'当前只遍历了 {visited_count}/{expected_count} 个不同位置（已记录 {len(observed)} 个 USD 成员）。'
                '不要提交 family_collection_complete；点击当前详情中可见的“下个”或“下一个”控件。'
                '金币/免费成员只计入已遍历位置，不得写入商品目录；USD 成员必须逐页 recording_product。'
            ),
        }
    traversal['completion_pending_commit'] = True
    traversal['completion_member_key'] = completion_key
    traversal['completed_member_keys'] = [
        arsenal_catalog_update_recording.family_member_key(item) for item in observed
    ]
    state['family_traversal'] = traversal
    _save_scan_state(paths, state)
    payload['family_members'] = observed
    return {'ok': True}


def _collect_paged_family_recording(paths: dict[str, Path], run_id: str,
                                    payload: dict[str, Any], member: dict[str, Any]) -> dict[str, Any]:
    """Collect model-recorded facts, never infer family progress from a click."""
    state = _load_scan_state(paths)
    key = arsenal_catalog_update_recording.family_member_key(member)
    traversal = state.get('family_traversal') if isinstance(state.get('family_traversal'), dict) else {}
    observed = traversal.get('observed_members') if isinstance(traversal.get('observed_members'), list) else []
    selector = (payload.get('layout_evidence') or {}).get('quantity_selector')
    quantities = selector['options'] if selector else []
    base = _catalog_title_key(member['title']).removesuffix(selector['selected'].lower()) if selector else ''
    if traversal and (set(quantities) != set(traversal.get('quantity_options', []))
                      or base != traversal.get('quantity_base_key', '')):
        return {'ok': False, 'status': 'family_quantity_layout_changed', 'recording_pending': True,
                'required_action': 'recording_product', 'reason': '核对当前详情，恢复同一家族及全部可见规格后继续录入。'}
    collection_complete = payload.get('family_collection_complete') is True
    result = {'ok': True, 'run_id': run_id, 'recorded': False, 'recording_pending': True,
              'terminal': False, 'status': 'family_member_observed',
              'reason': 'current member recorded in pending family; if this is the last visible member, resubmit it with family_collection_complete=true, otherwise use one visible family control and record the new member',
              'required_action': 'recording_product_or_coordinate_click'}
    capacity_error = {**result, 'ok': False, 'status': 'family_traversal_limit_exceeded',
                      'reason': 'family member capacity reached; an extra distinct member remains unrecorded',
                      'required_action': 'recording_product',
                      'recovery_hint': 'Recheck the rejected member on its unchanged frame. Correct its title/price only if pixels prove it is an already observed member. If it genuinely exceeds capacity, report that blocker with abort_scan. Never omit the extra member or claim a complete cycle.'}
    unresolved_member = traversal.get('unrecorded_member') or {}
    if unresolved_member:
        if (member['screenshot_path'] == unresolved_member.get('screenshot_path')
                and key in {arsenal_catalog_update_recording.family_member_key(item) for item in observed}):
            traversal.pop('unrecorded_member', None)
            state['family_traversal'] = traversal
            _save_scan_state(paths, state)
        else:
            return capacity_error
    if traversal.get('completion_pending_commit'):
        if key != traversal.get('completion_member_key'):
            return {**result, 'ok': False, 'status': 'family_completed_member_mismatch',
                    'reason': 'the completed family collection may only retry its final member commit',
                    'required_action': 'recording_product'}
        payload['family_members'] = observed
        return {'ok': True}
    if quantities and observed and selector['selected'] not in _remaining_family_quantities(traversal):
        return {**result, 'status': 'family_quantity_already_recorded', 'required_action': 'coordinate_click',
                'reason': '当前规格已录。按剩余规格清单选择下一档。'}
    if traversal and member['screenshot_path'] == traversal.get('last_recorded_frame'):
        if collection_complete and key == traversal.get('current_member_key'):
            return _complete_paged_family_collection(
                paths, state, traversal, payload, observed, key)
        return {**result, 'ok': False, 'status': 'family_recording_same_frame',
                'reason': 'do not repeat recording on the same frame unless declaring the final already-seen member with family_collection_complete=true',
                'required_action': 'recording_product_or_coordinate_click',
                'recovery_hint': 'If every visible family member is already recorded, resubmit this current member with family_collection_complete=true. Otherwise use one visible family navigation control, then inspect and record the returned member.'}
    if not observed:
        entry_product = {'source_category': str(payload.get('source_category') or ''),
                         'product_title': str(payload.get('product_title') or ''),
                         'price_text': str(payload.get('price_text') or '')}
        traversal = {'first_member_key': key, 'current_member_key': key,
                     'observed_members': [member], 'unchanged_count': 0,
                     'first_member_frame_digest': str(member.get('_frame_digest') or ''),
                     'navigation_frame_digests': list(state.pop('pre_record_family_frame_digests', [])),
                     'entry_product': entry_product}
        if quantities:
            traversal.update(quantity_options=quantities, quantity_base_key=base)
        observed = traversal['observed_members']
    elif key == traversal.get('current_member_key'):
        misses = int(traversal.get('unchanged_count') or 0) + 1
        traversal['unchanged_count'] = misses
        result.update(status='family_member_unchanged', reason='member did not change; re-locate the visible control and retry once')
        if misses > 1:
            return {**result, 'ok': False, 'status': 'family_navigation_retry_exhausted',
                    'reason': 'member still unchanged after one re-located retry',
                    'required_action': 'abort_scan',
                    'recovery_hint': 'Do not repeat the exhausted click. Report the navigation blocker with abort_scan; already recorded members remain preserved.'}
    else:
        observed_keys = {arsenal_catalog_update_recording.family_member_key(item) for item in observed}
        if key in observed_keys:
            return {**result, 'ok': False, 'status': 'family_recording_repeated_member',
                    'reason': 'this family member was already recorded; completion had to be declared on the prior final member before revisiting any seen member',
                    'required_action': 'abort_scan',
                    'recovery_hint': 'Do not navigate around the family again or use a revisited member as closure proof. Report the missed final-member declaration with abort_scan; previously collected members remain preserved.'}
        if len(observed) >= arsenal_catalog_update_recording.MAX_FAMILY_NAVIGATION_COUNT:
            traversal['unrecorded_member'] = dict(member)
            state['family_traversal'] = traversal
            _save_scan_state(paths, state)
            return capacity_error
        observed.append(member)
        traversal.update(observed_members=observed, current_member_key=key, unchanged_count=0)
    traversal['last_recorded_frame'] = member['screenshot_path']
    state['family_traversal'] = traversal
    _save_scan_state(paths, state)
    if collection_complete or (quantities and not _remaining_family_quantities(traversal)):
        return _complete_paged_family_collection(
            paths, state, traversal, payload, observed, key)
    if quantities:
        result.update(required_action='coordinate_click', reason='当前规格已录。选中一个未录规格后立即录入。')
    return result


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
    if current_category not in _scan_categories(state):
        current_category = ''
    # Post-login page semantics have exactly one owner: the model declaration
    # in this action. Capture/OCR metadata is evidence only and must never fill
    # or override an omitted declaration.
    page_type = str(payload.get('page_type') or '').strip() or 'waiting_for_judgment'
    if action == 'coordinate_click':
        # Movement is decided from QQMA's explicit reason and page semantics;
        reason_text = str(payload.get('reason') or '').casefold()
        if str(state.get('required_recovery_action') or '').strip() == 'page_exit':
            resolved['target_type'] = 'page_exit'
        elif page_type == 'product_detail_page':
            resolved['source_category'] = _detail_source_category(state)
            # A detail control may be an X or a family arrow. Do not infer
            # business navigation from facts, reason text or backend OCR.
            resolved.pop('target_type', None)
        else:
            completed = {_category_key(str(item)) for item in state.get('completed_categories') or []}
            next_category = next((key for key in _scan_categories(state) if key not in completed), '')
            if page_type in {'task_popup', 'news_popup', 'product_popup', 'push_product_page', 'payment_page'}:
                resolved['target_type'] = 'page_exit'
            elif page_type == 'lobby_page' and set(_scan_categories(state)).issubset(completed):
                resolved['target_type'] = 'page_exit'
            elif page_type in {'garage_page', 'lobby_page', 'login_page'}:
                resolved['target_type'] = 'shop_entry'
            elif page_type == 'shop_page':
                if set(_scan_categories(state)).issubset(completed):
                    resolved['target_type'], resolved['source_category'] = 'page_exit', ''
                elif _is_shop_category_rail_cell(payload.get('grid_cell')):
                    declarations = _model_declared_categories(payload.get('reason'))
                    resolved['target_type'] = 'shop_category'
                    if len(declarations) == 1:
                        resolved['source_category'] = declarations[0]
                        resolved['_declared_shop_category'] = declarations[0]
                    else:
                        resolved['source_category'] = ''
                        resolved['_shop_category_declaration_blocker'] = (
                            'missing' if not declarations else 'ambiguous'
                        )
                else:
                    # coordinate_click is the generic movement primitive.  The
                    # backend must not guess that a non-rail point is a product
                    # card. Product identity is supplied later by recording_product.
                    resolved.pop('target_type', None)
                    resolved['source_category'] = current_category
            elif page_type in {'waiting_for_judgment', 'unknown', ''}:
                if _is_shop_category_rail_cell(payload.get('grid_cell')) and next_category:
                    resolved['target_type'], resolved['source_category'] = 'shop_category', next_category
                elif not current_category:
                    resolved['target_type'] = 'shop_entry'
                else:
                    resolved.pop('target_type', None)
                    resolved['source_category'] = current_category
            else:
                resolved.pop('target_type', None)
                resolved['source_category'] = current_category
    elif action == 'scroll_store':
        completed = {_category_key(str(item)) for item in state.get('completed_categories') or []}
        next_category = next((key for key in _scan_categories(state) if key not in completed), '')
        resolved['source_category'] = current_category or next_category
    return resolved


def _completion_ready(payload: dict[str, Any], paths: dict[str, Path], *, run_id: str | None = None) -> bool:
    _ = payload
    return not _completion_blocker(paths, run_id=run_id)


def _completed_categories(paths: dict[str, Path]) -> set[str]:
    state = _load_scan_state(paths)
    return {_category_key(str(item)) for item in state.get('completed_categories') or [] if str(item).strip()}


def _completion_blocker(paths: dict[str, Path], *, run_id: str | None = None) -> str:
    state = _load_scan_state(paths)
    if state.get('family_traversal'):
        return 'family_recording_incomplete'
    if state.get('pending_discovered_category'):
        return 'discovered_category_name_required'
    completed = _completed_categories(paths)
    missing_categories = sorted(set(_scan_categories(state)) - completed)
    if missing_categories:
        return 'scan_incomplete'
    if state.get('rail_discovery_required') and not state.get('rail_discovery_complete'):
        return 'rail_discovery_incomplete'
    recording_run_id = str(run_id or '').strip() or active_run_id()
    recorded = set(arsenal_catalog_update_recording.recorded_source_categories(recording_run_id))
    if not recorded:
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
    # Eligibility belongs to apply_recorded_run, the canonical catalog-diff
    # owner. This transport layer must not independently reinterpret updates.
    raw_notification_skus = apply_result.get('notification_skus')
    if not isinstance(raw_notification_skus, list):
        # Preserve replay compatibility for final_apply artifacts written
        # before notification_skus was introduced.
        raw_notification_skus = apply_result.get('added_skus') if isinstance(apply_result.get('added_skus'), list) else []
    notification_skus = [str(sku or '').strip() for sku in raw_notification_skus if str(sku or '').strip()]
    if not notification_skus:
        return {'ok': True, 'sent': False, 'skipped': True, 'reason': 'no_notification_skus'}
    if _launch_notice_already_sent(paths):
        return {'ok': True, 'sent': False, 'pending_approval': False, 'skipped': True, 'reason': 'already_sent'}
    groups = arsenal_catalog.launch_notice_groups_for_skus(notification_skus)
    if not groups:
        return {'ok': True, 'sent': False, 'pending_approval': False, 'skipped': True, 'reason': 'no_notice_groups', 'notification_skus': notification_skus}
    notice = arsenal_catalog.format_launch_notice(groups, include_media=True)
    try:
        dispatch = json.loads(paths['dispatch'].read_text(encoding='utf-8'))
    except (OSError, ValueError):
        dispatch = {}
    if dispatch.get('notification_delivery') == 'held_for_operator':
        paths['launch_notice'].write_text(notice, encoding='utf-8')
        payload = {'ok': True, 'run_id': run_id, 'status': 'paused', 'sent': False,
                   'pending_approval': False, 'reason': 'held_for_operator',
                   'notice_path': str(paths['launch_notice']), 'notification_skus': notification_skus}
        _write_json(paths['launch_notice_delivery'], payload)
        return payload
    payload = prepare_preview(paths=paths, run_id=run_id, notice=notice, added_skus=notification_skus, notice_groups=len(groups))
    payload['notification_skus'] = notification_skus
    payload.setdefault('notice_path', str(paths['launch_notice']))
    payload.setdefault('target_group_ids', list(LAUNCH_NOTICE_TARGET_GROUP_IDS))
    payload['pending_approval'] = bool(payload.get('pending_approval'))
    payload['sent'] = False
    payload['recorded_at'] = datetime.now(timezone.utc).isoformat()
    _write_json(paths['launch_notice_delivery'], payload)
    audit('arsenal_launch_notice_preview_prepared', run_id=run_id, pending_approval=payload['pending_approval'], sent=False, notification_skus=notification_skus)
    return payload


def _publish_launch_notice_durably(
    paths: dict[str, Path], run_id: str, apply_result: dict[str, Any] | None,
) -> dict[str, Any]:
    """Persist one transport outcome without coupling catalog durability to QQ."""
    try:
        return _publish_launch_notice_if_needed(paths, run_id, apply_result)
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
        return launch_notice_result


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
    # Only records produced by recording_product participate in this run.
    apply_result = arsenal_catalog_update_recording.apply_recorded_run(
        run_id,
        scanned_categories=list(_scan_categories(_load_scan_state(paths))),
    )
    _write_json(paths['final_apply'], apply_result)
    launch_notice_result = _publish_launch_notice_durably(paths, run_id, apply_result)
    return apply_result, launch_notice_result




def _mark_category_visited(state: dict[str, Any], source_category: str) -> None:
    if source_category not in _scan_categories(state):
        return
    state['current_category'] = source_category
    visited = set(state.get('visited_categories') or [])
    visited.add(source_category)
    state['visited_categories'] = sorted(visited)


def _bound_local_path(value: object) -> Path | None:
    text = str(value or '').strip()
    if not text:
        return None
    native = Path(text)
    return native if native.exists() else Path(openclaw_readable_path(text))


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


def _mark_successful_category_scroll(state: dict[str, Any], source_category: str, wheel_delta: int) -> None:
    if source_category not in _scan_categories(state):
        return
    _mark_category_visited(state, source_category)
    counts = state.get('category_scroll_counts') if isinstance(state.get('category_scroll_counts'), dict) else {}
    counts[source_category] = int(counts.get(source_category) or 0) + 1
    state['category_scroll_counts'] = counts
    last_actions = state.get('category_last_actions') if isinstance(state.get('category_last_actions'), dict) else {}
    last_actions[source_category] = 'scroll_store'
    state['category_last_actions'] = last_actions
    directions = dict(state.get('category_last_scroll_delta') or {})
    directions[source_category] = wheel_delta
    state['category_last_scroll_delta'] = directions


def _category_boundary_result(paths: dict[str, Path], state: dict[str, Any], run_id: str, completed_category: str, boundary_status: str, command: dict[str, Any]) -> dict[str, Any]:
    completed = set(state.get('completed_categories') or [])
    if completed_category:
        _mark_category_visited(state, completed_category)
        completed.add(completed_category)
        state['completed_categories'] = sorted(completed)
        state.pop('current_category', None)
        last_actions = state.get('category_last_actions') if isinstance(state.get('category_last_actions'), dict) else {}
        last_actions[completed_category] = 'category_complete'
        state['category_last_actions'] = last_actions
        state['last_boundary_status'] = boundary_status
    else:
        state['rail_discovery_complete'] = True
    remaining = [key for key in _scan_categories(state) if key not in completed]
    if remaining:
        # Completion must hand control directly to acquisition of the next
        # canonical rail. Until that click executes, no scroll/card action is
        # valid on the old category frame.
        state['required_next_category'] = remaining[0]
    else:
        state.pop('required_next_category', None)
    _save_scan_state(paths, state)
    capture = _load_current_page_fact(paths)
    completed_scan = not _completion_blocker(paths, run_id=run_id)
    apply_result: dict[str, Any] | None = None
    launch_notice_result: dict[str, Any] | None = None
    if completed_scan:
        terminal_result, apply_result, launch_notice_result = _commit_final_catalog_business(paths, run_id)
        if terminal_result is not None:
            write_runner_status(paths['status'], terminal_result)
            return terminal_result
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


def _discovery_result(paths: dict[str, Path], state: dict[str, Any], run_id: str,
                      declaration: dict[str, Any], status: str, guidance: str,
                      *, source_category: str = '') -> dict[str, Any]:
    result = {
        'ok': bool(source_category), 'executed': False, 'terminal': False,
        'run_id': run_id, 'status': status, 'recovery_hint': guidance,
        'source_category': source_category,
        '_openclaw_tool_result_bridge': bridge_for_capture(
            _load_current_page_fact(paths), state=state, last_action=status,
            source_category=source_category,
        ),
    }
    _append_command_history(paths, {'action': declaration.get('action') or 'discover_category'}, result,
                            model_declaration=declaration)
    write_runner_status(paths['status'], result)
    return result


def _name_discovered_category(paths: dict[str, Path], state: dict[str, Any], run_id: str,
                              declaration: dict[str, Any]) -> dict[str, Any]:
    pending = state.get('pending_discovered_category') or {}
    title = ' '.join(str(declaration.get('title') or '').split())
    cell = declaration.get('title_grid_cell')
    frame = _current_capture_path(paths)
    if (not pending or not frame or pending.get('before_frame') == frame
            or not 1 <= len(title) <= 40 or title in {'商店', 'Shop', 'Store'}
            or ':' in title or _grid_cell_column(cell) <= max(SHOP_CATEGORY_RAIL_GRID_COLUMNS)
            or not _grid_cell_raw_point(paths, cell)):
        return _discovery_result(
            paths, state, run_id, declaration, 'discovered_category_title_unverified',
            '必须先打开陌生图标，再按最新画面中央栏目的可见标题命名；不要使用商店总标题、商品名或左栏格。')
    canonical = arsenal_catalog_update_recording._source_category(title)
    categories = state.setdefault('discovered_categories', {})
    discovered = arsenal_catalog_update_recording.DISCOVERED_CATEGORY_PREFIX + title
    same_title = next((key for key in categories if key.casefold() == discovered.casefold()), '')
    category = canonical or same_title or discovered
    if category == arsenal_catalog_update_recording.PUSH_SOURCE_CATEGORY:
        return _discovery_result(paths, state, run_id, declaration, 'discovered_category_title_unverified',
                                 '请填写所选左栏入口打开后的真实商店栏目标题。')
    categories[category] = {'title': title, 'rail_cell': pending['grid_cell'],
                            'title_grid_cell': str(cell), 'screenshot_path': frame}
    state.pop('pending_discovered_category', None)
    if category in SKIPPED_DISCOVERED_CATEGORIES:
        _save_scan_state(paths, state)
        return _discovery_result(paths, state, run_id, declaration, 'discovered_category_skipped',
                                 '涂装已跳过。继续检查左栏，或在所有必扫栏目完成后调用 discover_category.finish。',
                                 source_category=category)
    completed = category in set(state.get('completed_categories') or [])
    if not completed:
        state.pop('required_next_category', None)
        state.pop('required_next_action', None)
        state.pop('required_next_action_reason', None)
        state.pop('failed_next_category_click', None)
        state.pop('failed_next_category_clicks', None)
        _mark_category_visited(state, category)
        state['verified_categories'] = sorted({*state.get('verified_categories', []), category})
    _save_scan_state(paths, state)
    guidance = ('该栏目已经完成，继续核对左栏。' if completed else
                '扫描该栏目，并用回执的 source_category 完成栏目。完成前禁止切换。')
    return _discovery_result(paths, state, run_id, declaration, 'discovered_category_named', guidance,
                             source_category=category)


def _category_unavailable_result(paths: dict[str, Path], state: dict[str, Any], run_id: str,
                                 source_category: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Settle one dynamic absent category from explicit model visual evidence."""
    completed = set(state.get('completed_categories') or [])
    completed.add(source_category)
    state['completed_categories'] = sorted(completed)
    state.pop('current_category', None)
    rows = [item for item in state.get('unavailable_categories') or []
            if isinstance(item, dict) and item.get('source_category') != source_category]
    rows.append({
        'source_category': source_category,
        'screenshot_path': _current_capture_path(paths),
        'activity_offer_icon_present': False,
        'observed_rail_icon_semantics': str(payload.get('observed_rail_icon_semantics') or '').strip(),
        'visible_central_title': str(payload.get('visible_central_title') or '').strip(),
        'reason': str(payload.get('reason') or '').strip(),
    })
    state['unavailable_categories'] = rows
    last_actions = state.get('category_last_actions') if isinstance(state.get('category_last_actions'), dict) else {}
    last_actions[source_category] = 'category_unavailable'
    state['category_last_actions'] = last_actions
    state.pop('required_next_action', None)
    state.pop('required_next_action_reason', None)
    visible = _category_key(str(payload.get('visible_central_title') or ''))
    next_category = next((key for key in _scan_categories(state) if key not in completed), '')
    if visible == next_category and visible in TARGET_CATEGORIES:
        state['current_category'] = visible
        state['verified_categories'] = sorted({
            *(_category_key(str(item)) for item in state.get('verified_categories') or []), visible,
        })
    _save_scan_state(paths, state)
    result = {
        'ok': True,
        'status': 'category_unavailable_accepted',
        'run_id': run_id,
        'source_category': source_category,
        'terminal': False,
        'executed': False,
        'unavailable_evidence': rows[-1],
        '_openclaw_tool_result_bridge': bridge_for_capture(
            _load_current_page_fact(paths), state=state,
            last_action='category_unavailable', source_category=source_category,
        ),
    }
    command = {'action': 'category_unavailable', 'agent_decision': payload}
    _append_command_history(paths, command, result)
    write_runner_status(paths['status'], result)
    return result


def run_catalog_action(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    action = str(action or '').strip()
    if action not in {'waiting', 'coordinate_click', 'scroll_store', 'category_complete', 'category_unavailable',
                      'discover_category', 'logout_account', 'abort_scan'}:
        raise ValueError(f'unsupported arsenal_catalog_action: {action}')
    # Every catalog action must explain the screenshot evidence behind the
    # decision. Validate before any state/capture access so rejected calls do
    # not create misleading command history entries.
    payload = dict(payload or {})
    discovery_stage = str(payload.get('stage') or '') if action == 'discover_category' else ''
    discovery_fields = {
        'open': {'grid_cell'},
        'name': {'title', 'title_grid_cell'},
        'finish': set(),
    }
    if action == 'discover_category' and discovery_stage not in discovery_fields:
        raise ValueError('discover_category requires stage=open, name or finish')
    requested_target_type = str(payload.get('target_type') or '').strip()
    reason = str(payload.get('reason') or '').strip()
    if not reason:
        raise ValueError('arsenal_catalog_action requires non-empty reason')
    payload['reason'] = reason
    owned_fields = {
        **PUBLIC_ACTION_FIELDS,
        'abort_scan': {'reason'},
        'category_complete': {'source_category', 'boundary_status', 'boundary_grid_cell', 'reason'},
        'category_unavailable': {'page_type', 'source_category', 'activity_offer_icon_present',
                                 'observed_rail_icon_semantics', 'visible_central_title', 'reason'},
        'discover_category': {'stage', 'reason', *discovery_fields.get(discovery_stage, set())},
    }
    # Run/routing identity may be present on internal callers, but must not
    # expand the semantic fields owned by an action. Existing frame/routing
    # mirrors are rebound below, never used as model evidence.
    internal_fields = {'action', 'run_id', 'target_type', 'grid_json', 'visual_grid_json', 'relative_point', 'window_rect'}
    ignored_source = {'source_category'} if action not in {'category_complete', 'category_unavailable'} else set()
    foreign_fields = set(payload) - owned_fields[action] - internal_fields - ignored_source
    if foreign_fields:
        raise ValueError(f'{action} contains fields owned by another action: {", ".join(sorted(foreign_fields))}')
    if action == 'category_complete':
        if payload.get('boundary_status') == 'next_category_visible':
            if not re.fullmatch(r'R\d{1,2}C\d{1,2}(?::[1-4])?', str(payload.get('boundary_grid_cell') or ''), re.I):
                raise ValueError('next_category_visible requires boundary_grid_cell locating the different central section heading in the newest grid image; this does not click or change category')
        elif 'boundary_grid_cell' in payload:
            raise ValueError('boundary_grid_cell belongs only to next_category_visible completion')
    if action == 'category_unavailable':
        if str(payload.get('page_type') or '').strip() != 'shop_page':
            raise ValueError('category_unavailable requires page_type=shop_page')
        if _category_key(str(payload.get('source_category') or '')) != 'activity_offer':
            raise ValueError('category_unavailable is allowed only for dynamic activity_offer')
        if payload.get('activity_offer_icon_present') is not False:
            raise ValueError('category_unavailable requires activity_offer_icon_present=false')
        if not str(payload.get('observed_rail_icon_semantics') or '').strip():
            raise ValueError('category_unavailable requires observed_rail_icon_semantics')
        visible_title = str(payload.get('visible_central_title') or '').strip()
        if not visible_title or _category_key(visible_title) == 'activity_offer':
            raise ValueError('category_unavailable requires a visible non-activity central title')
    # Retain the public declaration before adding routing or translating open
    # into an executor click. This audit belongs beside, never inside, the
    # Windows command; it is not UI evidence and is not exposed to the model.
    model_declaration = {'action': action, **{
        key: payload[key] for key in sorted(owned_fields[action]) if key in payload
    }}
    discovery_open = discovery_stage == 'open'
    if discovery_open:
        # Use the ordinary same-frame desktop click and worker receipt.
        action = 'coordinate_click'
        payload['page_type'] = 'shop_page'
        if not re.fullmatch(r'[Rr](?:0?[2-9]|[1-9]\d)[Cc]\d{1,2}(?::[1-4])?', str(payload.get('grid_cell') or '')):
            raise ValueError('discover_category.open requires a left-rail icon cell below the header')
        if not _is_shop_category_rail_cell(payload['grid_cell']):
            raise ValueError('discover_category.open requires a left-rail icon cell')
    if action in PUBLIC_ACTION_FIELDS:
        validate_public_action(
            action,
            ({key: payload[key] for key in PUBLIC_ACTION_FIELDS[action] if key in payload}
             if discovery_open else model_declaration),
        )
    # The public catalog movement contract deliberately contains no routing or
    # frame fields. Bind those fields here, from the active run's latest
    # capture, before any validation or Windows command is constructed.
    page_type = str(payload.get('page_type') or '').strip()
    if action == 'coordinate_click':
        if not str(payload.get('grid_cell') or '').strip():
            raise ValueError(f'{action} requires grid_cell')
        # Movement routing and geometry are backend-owned. These fields may be
        # present in stale/legacy callers, but must never influence this action.
        payload.pop('target_type', None)
        payload.pop('source_category', None)
        payload.pop('grid_json', None)
        payload.pop('visual_grid_json', None)
        payload.pop('relative_point', None)
    elif action == 'scroll_store':
        delta = payload.get('wheel_delta')
        # Forward catalog scanning is one canonical full-page movement. Tiny
        # negative model deltas used to produce hundreds of visually unchanged
        # frames while still advancing backend viewport state. Preserve small
        # positive reverse recovery, but normalize every forward request here.
        if type(delta) is int and delta < 0 and not payload.get('grid_cell'):
            delta = -1800
        payload = {
            'action': action,
            'run_id': payload.get('run_id'),
            'page_type': payload.get('page_type'),
            'wheel_delta': delta,
            **({'grid_cell': payload['grid_cell']} if payload.get('grid_cell') else {}),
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
    coordinate_movement = action == 'coordinate_click' or (action == 'scroll_store' and bool(payload.get('grid_cell')))
    rail_scroll = action == 'scroll_store' and _is_shop_category_rail_cell(payload.get('grid_cell'))
    if coordinate_movement:
        capture = _load_desktop_capture(paths)
    if coordinate_movement:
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
            raise ValueError(f'{action} requires latest capture grid')
        # Bind geometry into the backend capture context, not the public action
        # payload. The Windows command is constructed from this bound value
        # after normalization, so caller-supplied grid paths cannot drift frames.
        capture['grid_json'] = latest_grid
        payload['_bound_grid_json'] = latest_grid
        payload['grid_json'] = latest_grid
    state = _load_scan_state(paths)
    if discovery_stage:
        if paths['final_apply'].is_file() or _terminal_result_from_history(paths):
            return _discovery_result(paths, state, run_id, model_declaration, 'discovery_after_catalog_finish',
                                     '目录已提交。请按当前画面完成登出。')
        if discovery_stage == 'name':
            return _name_discovered_category(paths, state, run_id, model_declaration)
        if discovery_stage == 'finish':
            if set(_scan_categories(state)) - set(state.get('completed_categories') or []) or state.get('pending_discovered_category'):
                return _discovery_result(paths, state, run_id, model_declaration, 'rail_discovery_incomplete',
                                         '先完成已知栏目和已打开的陌生栏目，再确认左栏检查完毕。')
            return _category_boundary_result(paths, state, run_id, '', '', {
                'action': 'discover_category', 'agent_decision': model_declaration,
            })
        if (state.get('current_category') or state.get('family_traversal')
                or state.get('required_recovery_action')):
            return _discovery_result(paths, state, run_id, model_declaration, 'discovery_requires_finished_category',
                                     '先完成当前栏目并关闭详情，再点击陌生图标。')
    discovery_heading_search = bool(state.get('pending_discovered_category') and (
        action == 'waiting' or (action == 'scroll_store' and not rail_scroll)
    ))
    if state.get('pending_discovered_category') and not discovery_heading_search and action != 'abort_scan':
        return _discovery_result(paths, state, run_id, model_declaration, 'discovered_category_name_required',
                                 '先用 discover_category.name 确认已打开栏目的中央标题。')
    if (action == 'logout_account' and state.get('rail_discovery_required') and not state.get('rail_discovery_complete')
            and set(_scan_categories(state)).issubset(state.get('completed_categories') or [])):
        return _discovery_result(paths, state, run_id, model_declaration, 'rail_discovery_incomplete',
                                 '核对左栏无遗漏后调用 discover_category.finish，再登出。')
    required_next_action = str(state.get('required_next_action') or '').strip()
    if required_next_action and action != required_next_action and not (discovery_open or discovery_heading_search):
        result = {
            'ok': False,
            'status': 'required_next_action_pending',
            'run_id': run_id,
            'terminal': False,
            'executed': False,
            'required_action': required_next_action,
            'rejected_action': action,
            'reason': 'the previous nonterminal refusal established a mandatory recovery action',
            'recovery_hint': (
                'Submit category_unavailable for activity_offer using the newest same-frame model-observed '
                'rail icon semantics and visible non-activity central title. Do not wait, repeat the blocked '
                'rail click, logout, or abort while this safe recovery remains available.'
                if required_next_action == 'category_unavailable' else
                f'Complete the persisted {required_next_action} recovery before choosing another action.'
            ),
            '_openclaw_tool_result_bridge': bridge_for_capture(
                _load_current_page_fact(paths), state=state,
                last_action='required_next_action_pending',
                source_category=next(
                    (category for category in _scan_categories(state)
                     if category not in set(state.get('completed_categories') or [])),
                    '',
                ),
            ),
        }
        _append_command_history(
            paths, {'action': action, 'agent_decision': payload}, result,
            model_declaration=model_declaration,
        )
        write_runner_status(paths['status'], result)
        return result
    pre_action_capture = capture
    payload = _resolve_catalog_semantics(action, payload, state, capture)
    if discovery_open:
        payload['target_type'], payload['source_category'] = 'shop_category', ''
    elif discovery_heading_search:
        payload['source_category'] = ''
    if action == 'coordinate_click' and payload.get('target_type'):
        payload['_backend_routing'] = {
            'owner': 'scan_state.current_category',
            'target_type': str(payload.get('target_type') or ''),
            'source_category': str(payload.get('source_category') or ''),
        }
    completed_for_routing = {
        _category_key(str(item)) for item in (state.get('completed_categories') or [])
    }
    first_unsettled_for_routing = next(
        (category for category in _scan_categories(state) if category not in completed_for_routing), ''
    )
    if (action == 'coordinate_click' and page_type == 'shop_page'
            and payload.get('target_type') != 'shop_category'
            and first_unsettled_for_routing
            and _category_key(str(state.get('current_category') or '')) != first_unsettled_for_routing):
        return _backend_category_required_result(paths, state, run_id, action, payload)
    if action == 'coordinate_click' and payload.get('target_type') == 'shop_category' and not discovery_open:
        declaration_blocker = str(payload.get('_shop_category_declaration_blocker') or '').strip()
        declared_category = _category_key(str(payload.get('_declared_shop_category') or ''))
        if declaration_blocker or declared_category != first_unsettled_for_routing:
            activity_offer_must_be_settled = first_unsettled_for_routing == 'activity_offer'
            if activity_offer_must_be_settled and declared_category != 'activity_offer':
                state['required_next_action'] = 'category_unavailable'
                state['required_next_action_reason'] = 'activity_offer_unsettled_before_other_category'
                _save_scan_state(paths, state)
            result = {
                'ok': False,
                'status': (
                    'category_unavailable_required_before_other_category'
                    if activity_offer_must_be_settled and declared_category != 'activity_offer'
                    else 'shop_category_declaration_required'
                ),
                'run_id': run_id,
                'terminal': False,
                'executed': False,
                'required_action': (
                    'category_unavailable'
                    if activity_offer_must_be_settled and declared_category != 'activity_offer'
                    else 'coordinate_click'
                ),
                'first_unsettled_category': first_unsettled_for_routing,
                'declared_category': declared_category,
                'reason': (
                    'a shop rail click cannot be rebound to the first unsettled category when QQMA declared another category'
                    if declared_category else
                    'a shop rail click must name exactly one intended category in its reason'
                ),
                'recovery_hint': (
                    'Do not click the visible hot rail while activity_offer is unsettled. If the newest grid has no '
                    'parachute-box activity_offer icon and shows another central title, submit category_unavailable '
                    'with those model-observed facts. Otherwise click the activity_offer icon and name '
                    '活动优惠/activity_offer in the reason.'
                    if activity_offer_must_be_settled else
                    f'Name and click only the first unsettled rail '
                    f'{TARGET_CATEGORY_LABEL_BY_KEY.get(first_unsettled_for_routing, first_unsettled_for_routing)} '
                    'using its icon semantics; do not rely on position or candidate order.'
                ),
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    _load_current_page_fact(paths), state=state,
                    last_action='shop_category_declaration_required',
                    source_category=first_unsettled_for_routing,
                ),
            }
            _append_command_history(
                paths, {'action': action, 'agent_decision': payload}, result,
                model_declaration=model_declaration,
            )
            write_runner_status(paths['status'], result)
            return result
    declared_action_categories = _model_declared_categories(reason)
    current_for_routing = _category_key(str(state.get('current_category') or ''))
    if (
        action == 'coordinate_click' and page_type == 'shop_page' and not _is_shop_category_rail_cell(payload.get('grid_cell'))
        and current_for_routing in TARGET_CATEGORIES
        and len(declared_action_categories) == 1
        and declared_action_categories[0] != current_for_routing
    ):
        declared_category = declared_action_categories[0]
        if first_unsettled_for_routing == 'activity_offer':
            state['required_next_action'] = 'category_unavailable'
            state['required_next_action_reason'] = 'model_category_declaration_mismatch'
            _save_scan_state(paths, state)
        result = {
            'ok': False,
            'status': 'model_category_declaration_mismatch',
            'run_id': run_id,
            'terminal': False,
            'executed': False,
            'required_action': (
                'category_unavailable'
                if first_unsettled_for_routing == 'activity_offer'
                else 'coordinate_click'
            ),
            'current_category': current_for_routing,
            'declared_category': declared_category,
            'reason': 'QQMA declared a different visible category than the backend scan owner; product entry is blocked',
            'recovery_hint': (
                'Do not open or record this card under the wrong category. Settle the absent activity_offer with '
                'category_unavailable when its icon is absent, then acquire the declared rail and retry from a fresh frame.'
                if first_unsettled_for_routing == 'activity_offer' else
                'Return to the first unsettled rail, verify its icon and central title, then retry the product from a fresh frame.'
            ),
            '_openclaw_tool_result_bridge': bridge_for_capture(
                _load_current_page_fact(paths), state=state,
                last_action='model_category_declaration_mismatch',
                source_category=current_for_routing,
            ),
        }
        _append_command_history(
            paths, {'action': action, 'agent_decision': payload}, result,
            model_declaration=model_declaration,
        )
        write_runner_status(paths['status'], result)
        return result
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
            and (str(payload.get('target_type') or '').strip() == 'page_exit'
                 or (not payload.get('target_type') and page_type == 'product_detail_page'))
        )
        if action != 'logout_account' and not is_post_apply_page_exit:
            return _terminal_run_rejected_result(run_id, terminal_result, action)
    elif existing_apply_result and action not in {'waiting', 'logout_account'} and not (
        action == 'coordinate_click' and (str(payload.get('target_type') or '').strip() == 'page_exit'
                                         or (not payload.get('target_type') and page_type == 'product_detail_page'))
    ):
        result = {
            'ok': False,
            'status': 'post_apply_logout_required',
            'run_id': run_id,
            'terminal': False,
            'applied': True,
            'executed': False,
            'awaiting_logout': True,
            'rejected_action': str(action or ''),
            'reason': 'catalog already applied; verify the current page and logout_account before ending the run',
            'next_action': 'waiting or logout_account',
            'recovery_hint': 'Do not reapply or resume product scanning. Refresh an uncertain frame with waiting; use ordinary coordinate_click to leave the visible detail/shop, then logout_account from garage and verify login.',
            'tool_guidance': 'Do not reapply. If the current frame is a lobby/room with a visible back arrow, use coordinate_click page exit; if it is garage, call logout_account. Only verified logout is terminal.',
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    completed_categories = {
        _category_key(str(item)) for item in (state.get('completed_categories') or [])
    }
    unsettled_categories = [
        category for category in _scan_categories(state) if category not in completed_categories
    ]
    if action == 'logout_account' and not existing_apply_result and unsettled_categories:
        first_unsettled = unsettled_categories[0]
        activity_offer_unsettled = first_unsettled == 'activity_offer'
        required_action = (
            'category_unavailable' if activity_offer_unsettled
            else 'category_complete_or_continue_scan'
        )
        if required_action == 'category_unavailable':
            state['required_next_action'] = required_action
            state['required_next_action_reason'] = 'catalog_logout_before_completion'
            _save_scan_state(paths, state)
        result = {
            'ok': False,
            'status': 'catalog_logout_before_completion',
            'run_id': run_id,
            'terminal': False,
            'applied': False,
            'executed': False,
            'rejected_action': 'logout_account',
            'required_action': required_action,
            'first_unsettled_category': first_unsettled,
            'first_unsettled_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(
                first_unsettled, first_unsettled,
            ),
            'reason': 'logout_account cannot be used to abandon an incomplete catalog scan',
            'recovery_hint': (
                'The dynamic activity_offer category is still unsettled. If its parachute-box rail icon is absent '
                'and another central category title is visible, submit category_unavailable with those same-frame '
                'visual facts; otherwise acquire and scan activity_offer. Do not logout or abort merely because the '
                'dynamic category is absent.'
                if activity_offer_unsettled else
                f'Continue or complete the first unsettled category '
                f'{TARGET_CATEGORY_LABEL_BY_KEY.get(first_unsettled, first_unsettled)}. '
                'Only a successful catalog apply permits logout_account; use abort_scan only when no safe recovery exists.'
            ),
            '_openclaw_tool_result_bridge': bridge_for_capture(
                _load_current_page_fact(paths), state=state,
                last_action='catalog_logout_before_completion',
                source_category=first_unsettled,
            ),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    target_type = str(payload.get('target_type') or '').strip()
    previous_category = _category_key(str(state.get('current_category') or ''))
    source_category = _category_key(str(payload.get('source_category') or ''))
    entry_cell_match = re.fullmatch(r'[Rr](\d{1,2})[Cc](\d{1,2})(?::[1-4])?', str(payload.get('grid_cell') or ''))
    entry_cell = f'R{int(entry_cell_match[1]):02d}C{int(entry_cell_match[2]):02d}' if entry_cell_match else ''
    entry_attempts = dict(state.get('shop_entry_cell_attempts') or {})
    if action == 'coordinate_click' and target_type == 'shop_entry' and int(entry_attempts.get(entry_cell) or 0) >= 2:
        result = {
            'ok': False,
            'status': 'shop_entry_retry_exhausted',
            'run_id': run_id,
            'terminal': False,
            'applied': False,
            'executed': False,
            'reason': 'this shop-entry grid cell already had its initial click and one retry without a verified shop page',
            'recovery_hint': 'Do not click this cell again. Reclassify the newest image and choose another visible route to the shop, or waiting if loading or a fresh frame is needed. The run remains active.',
            '_openclaw_tool_result_bridge': bridge_for_capture(
                _load_current_page_fact(paths), state=state, last_action=action, source_category=source_category),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    required_recovery_action = str(state.get('required_recovery_action') or '')
    required_next_category = _category_key(str(state.get('required_next_category') or ''))
    direct_next_category_click = bool(
        required_next_category
        and action == 'coordinate_click'
        and target_type == 'shop_category'
        and source_category == required_next_category
    )
    failed_next_category_clicks = [
        dict(item) for item in state.get('failed_next_category_clicks') or []
        if isinstance(item, dict)
    ]
    legacy_failed_click = state.get('failed_next_category_click')
    if isinstance(legacy_failed_click, dict) and legacy_failed_click not in failed_next_category_clicks:
        failed_next_category_clicks.append(dict(legacy_failed_click))
    failed_cells_for_required = {
        str(item.get('grid_cell') or '')
        for item in failed_next_category_clicks
        if item.get('source_category') == required_next_category
        and str(item.get('grid_cell') or '')
    }
    if (
        direct_next_category_click
        and entry_cell in failed_cells_for_required
    ):
        capture_now = _load_current_page_fact(paths)
        result = {
            'ok': False,
            'status': 'next_category_same_point_retry_exhausted',
            'run_id': run_id,
            'terminal': False,
            'executed': False,
            'required_actions': ['coordinate_click', 'scroll_store'],
            'required_next_category': required_next_category,
            'rejected_grid_cell': entry_cell,
            'forbidden_base_grid_cells': sorted(failed_cells_for_required),
            'reason': 'this base rail cell and all of its quarter variants already failed to verify the required category',
            'recovery_hint': '该格及其子格已排除，勿原位重试；目标不在画面内时先滚动左侧栏。',
            '_openclaw_tool_result_bridge': bridge_for_capture(
                capture_now, state=state,
                last_action='next_category_same_point_retry_exhausted',
                source_category=required_next_category,
            ),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    if action == 'abort_scan' and required_next_category and 0 < len(failed_cells_for_required) < 2:
        capture_now = _load_current_page_fact(paths)
        result = {
            'ok': False,
            'status': 'next_category_alternative_required_before_abort',
            'run_id': run_id,
            'terminal': False,
            'executed': False,
            'required_actions': ['coordinate_click', 'scroll_store'],
            'required_next_category': required_next_category,
            'disproved_grid_cells': sorted(failed_cells_for_required),
            'reason': 'category navigation recovery remains available',
            'recovery_hint': '先在左侧栏内滚动寻找目标图标，再点击；一次未命中不能结束扫描。',
            '_openclaw_tool_result_bridge': bridge_for_capture(
                capture_now, state=state,
                last_action='next_category_alternative_required_before_abort',
                source_category=required_next_category,
            ),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    if (required_next_category and not direct_next_category_click and not rail_scroll
            and action != 'abort_scan' and not (discovery_open or discovery_heading_search)):
        capture_now = _load_current_page_fact(paths)
        result = {
            'ok': False,
            'status': 'next_category_acquisition_required',
            'run_id': run_id,
            'terminal': False,
            'executed': False,
            'required_actions': ['coordinate_click', 'scroll_store'],
            'required_next_category': required_next_category,
            'reason': 'a completed category must transition directly to the next canonical shop rail',
            'recovery_hint': '先取得下一栏目；允许在左侧栏内滚动寻找入口，禁止滚动商品区或打开其他商品。',
            '_openclaw_tool_result_bridge': bridge_for_capture(
                capture_now, state=state,
                last_action='next_category_acquisition_required',
                source_category=required_next_category,
            ),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    traversal = state.get('family_traversal') if isinstance(state.get('family_traversal'), dict) else {}
    family_entry = traversal.get('entry_product') if isinstance(traversal.get('entry_product'), dict) else {}
    family_entry_title = str(
        family_entry.get('product_title') or family_entry.get('declared_product_title') or ''
    ).strip()
    family_entry_price = str(
        family_entry.get('price_text') or family_entry.get('declared_price_text') or ''
    ).strip()
    family_reopen = bool(
        traversal and action == 'coordinate_click' and page_type == 'shop_page'
        and not _is_shop_category_rail_cell(payload.get('grid_cell'))
    )
    family_exit_blocked = action in {'category_complete', 'category_unavailable', 'logout_account'}
    family_shop_action_blocked = page_type == 'shop_page' and action not in {'scroll_store', 'waiting'}
    declared_family_wrap = bool(
        traversal and action == 'coordinate_click' and page_type == 'product_detail_page'
        and _is_family_navigation_control_click(payload)
        and any(label in re.sub(r'\s+', '', reason).casefold() for label in (
            '返回首', '回到首', '返回已', '回到已', '重访', '再访', '绕回', '闭合', '闭环',
            '已见成员', 'revisit', 'cycleback', 'returntofirst', 'returntoseen',
        ))
    )
    if declared_family_wrap:
        result = {
            'ok': False,
            'status': 'family_completion_required_before_wrap',
            'run_id': run_id,
            'terminal': False,
            'executed': False,
            'required_action': 'recording_product',
            'reason': 'the declared next/previous click would revisit a seen family member; the current member is final',
            'recovery_hint': 'Do not click the family control. Record or reaffirm the current visible member with family_display_mode=paged_next and family_collection_complete=true. The backend will atomically commit every observed member and close the detail after recorded=true.',
            '_openclaw_tool_result_bridge': bridge_for_capture(
                _load_current_page_fact(paths), state=state,
                last_action='family_completion_required_before_wrap', source_category=source_category,
            ),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    if traversal and not family_reopen and (family_exit_blocked or family_shop_action_blocked):
        result = {
            'ok': False,
            'status': 'family_recording_incomplete',
            'run_id': run_id,
            'terminal': False,
            'reason': 'cannot continue the shop scan or finalize with an unfinished family recording',
            'executed': False,
            'required_action': 'coordinate_click',
            'required_family_entry': {
                'source_category': str(family_entry.get('source_category') or ''),
                'product_title': family_entry_title,
                'price_text': family_entry_price,
            },
            'recovery_hint': 'Reopen the visible card from the same family with coordinate_click to resume its preserved member collection. Verify the family visually; do not open an unrelated card, switch category, or finalize. If the frame is uncertain use waiting to refresh it. Reopening does not reset the collected members.',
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
            'terminal': False,
            'executed': False,
            'required_recovery_action': required_recovery_action,
            'reason': 'complete the persisted recovery action before continuing the catalog scan',
            'recovery_hint': 'Reclassify the latest screenshot, then use ordinary coordinate_click on its visible exit control to complete recovery. Do not repeat the blocked scan action or add routing fields.',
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
    if action == 'category_unavailable':
        source_category = _category_key(str(payload.get('source_category') or ''))
        expected_category = next((key for key in _scan_categories(state)
                                  if key not in set(state.get('completed_categories') or [])), '')
        if source_category != expected_category:
            result = {
                'ok': False, 'status': 'category_unavailable_wrong_order', 'run_id': run_id,
                'terminal': False, 'executed': False, 'source_category': source_category,
                'reason': 'category_unavailable must settle the first unsettled canonical category',
                'recovery_hint': f'Inspect the first unsettled category {expected_category}; only dynamic activity_offer can be marked unavailable.',
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    _load_current_page_fact(paths), state=state, last_action=action),
            }
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            write_runner_status(paths['status'], result)
            return result
        return _category_unavailable_result(paths, state, run_id, source_category, payload)

    if action == 'category_complete':
        if source_category in SKIPPED_DISCOVERED_CATEGORIES:
            return _discovery_result(
                paths, state, run_id, model_declaration, 'discovered_category_skipped',
                '涂装已跳过，无须完成该栏目。核对左栏后继续扫描或调用 discover_category.finish。',
                source_category=source_category)
        if source_category not in _scan_categories(state):
            raise ValueError('category_complete requires source_category')
        boundary_status = str(payload.get('boundary_status') or '').strip()
        if boundary_status not in {'bottom', 'end_of_results', 'duplicate_page', 'next_category_visible', 'bottom_or_repeated_screen', 'repeated_screen'}:
            raise ValueError('category_complete requires valid boundary_status')
        if not reason:
            raise ValueError('category_complete requires reason')
        expected_category = next((key for key in _scan_categories(state) if key not in set(state.get('completed_categories') or [])), '')
        if source_category != expected_category:
            result = {'ok': False, 'status': 'category_complete_wrong_order', 'run_id': run_id,
                      'terminal': False, 'executed': False, 'source_category': source_category,
                      'reason': 'category_complete requires the first unfinished canonical category',
                      'recovery_hint': f'Continue the first unfinished category {expected_category}; select its visible rail icon if needed, inspect its USD cards and reach its boundary before category_complete.',
                      '_openclaw_tool_result_bridge': bridge_for_capture(_load_current_page_fact(paths), state=state, last_action=action)}
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            write_runner_status(paths['status'], result)
            return result
        if _category_key(str(state.get('current_category') or '')) != source_category:
            result = {'ok': False, 'status': 'category_complete_requires_current_category',
                      'run_id': run_id, 'terminal': False, 'executed': False,
                      'source_category': source_category,
                      'current_category': _category_key(str(state.get('current_category') or '')),
                      'reason': 'category_complete requires the currently acquired unfinished category',
                      'recovery_hint': 'Acquire and scan the first unfinished category before completing it.',
                      '_openclaw_tool_result_bridge': bridge_for_capture(_load_current_page_fact(paths), state=state, last_action=action)}
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            write_runner_status(paths['status'], result)
            return result
        if boundary_status == 'next_category_visible':
            boundary_point = _grid_cell_raw_point(paths, payload['boundary_grid_cell'])
            if boundary_point is None:
                result = {
                    'ok': False, 'status': 'category_boundary_grid_unavailable',
                    'run_id': run_id, 'terminal': False, 'executed': False,
                    'recovery_hint': 'Stay in this turn. Use waiting if the frame is stale; then resubmit category_complete with boundary_grid_cell inside the visible different central section heading on the newest grid. Do not click it or open next-section products.',
                    '_openclaw_tool_result_bridge': bridge_for_capture(
                        _load_current_page_fact(paths), state=state, last_action=action),
                }
                _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
                write_runner_status(paths['status'], result)
                return result
        # A reverse recovery, rejected forward request or waiting frame cannot
        # establish forward exhaustion. Check execution provenance only; the
        # model still owns all visual boundary judgments, never OCR.
        last_delta = (state.get('category_last_scroll_delta') or {}).get(source_category)
        if boundary_status != 'next_category_visible' and not (type(last_delta) is int and last_delta < 0):
            result = {
                'ok': False, 'status': 'category_boundary_requires_forward_evidence',
                'run_id': run_id, 'terminal': False, 'executed': False,
                'source_category': source_category,
                'reason': 'bottom or repeated-screen completion requires successful forward scrolling at the current category position',
                'recovery_hint': 'The run remains active. Finish current visible USD cards, then scroll forward and inspect the returned image. A reverse scroll, rejected action, waiting, completed known products or an empty ledger is not a boundary. If the last card is clipped, continue scanning. Complete only with a visible different section heading, or a visually verified end after executed forward movement; explain that evidence in reason.',
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    _load_current_page_fact(paths), state=state, last_action=action, source_category=source_category),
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

    if action == 'coordinate_click':
        grid_blocker = _coordinate_grid_blocker(paths, payload)
        if grid_blocker:
            return _invalid_coordinate_grid_result(paths, state, run_id, action, payload, grid_blocker)

    if action == 'waiting':
        command = _prepare_catalog_desktop_command(paths, action, payload)
        step = _execute_desktop_step(
            paths,
            command,
            execute=_run_windows_store_page_action,
            observe=lambda current_paths: _capture_after_runner_action(current_paths, action=action),
            build_grid=_visual_grid_for_screenshot,
        )
        capture = step['capture']
        blocker = _capture_grid_failure(capture)
        if blocker:
            return _capture_grid_unavailable_result(
                paths, run_id=run_id, action=action, command=command, capture=capture,
                state=state, source_category=source_category, blocker=blocker,
                model_declaration=model_declaration,
            )
        _save_catalog_capture(paths, capture, state=state)
        result = {
            'ok': True, 'status': 'observed', 'run_id': run_id, 'terminal': False,
            '_openclaw_tool_result_bridge': bridge_for_capture(capture, state=state, last_action=action, source_category=source_category),
        }
        _append_command_history(paths, command, result)
        return result

    if action == 'abort_scan':
        active_category = _category_key(str(state.get('current_category') or ''))
        completed_categories = {
            _category_key(str(item)) for item in state.get('completed_categories') or []
        }
        rejected_completion: dict[str, Any] | None = None
        executed_recovery_after_rejection = False
        if active_category in _scan_categories(state) and active_category not in completed_categories:
            history_dir = paths.get('command_history')
            for history_path in sorted(history_dir.glob('*.json')) if history_dir and history_dir.exists() else []:
                try:
                    history_item = json.loads(history_path.read_text(encoding='utf-8'))
                except Exception:
                    continue
                if not isinstance(history_item, dict):
                    continue
                history_command = history_item.get('command')
                history_result = history_item.get('result')
                if not isinstance(history_command, dict) or not isinstance(history_result, dict):
                    continue
                history_decision = (
                    history_command.get('agent_decision')
                    if isinstance(history_command.get('agent_decision'), dict) else {}
                )
                rejected_source = _category_key(str(
                    history_result.get('source_category')
                    or history_decision.get('source_category')
                    or ''
                ))
                if (history_command.get('action') == 'category_complete'
                        and history_result.get('terminal') is False
                        and str(history_result.get('status') or '') != 'category_completed'
                        and rejected_source == active_category):
                    rejected_completion = history_result
                    executed_recovery_after_rejection = False
                    continue
                # A rejected completion is a recovery checkpoint, not an
                # immortal veto on abort_scan.  Require at least one later
                # backend-executed, nonterminal strategy before an abort can
                # be accepted.  This preserves the contract that refusal does
                # not end the task while still allowing a clean terminal when
                # the model has actually tried another visible strategy and
                # no safe continuation remains.
                if (rejected_completion is not None
                        and history_command.get('action') in {
                            'coordinate_click', 'scroll_store', 'waiting', 'recording_product',
                        }
                        and history_result.get('executed') is True
                        and history_result.get('terminal') is False):
                    executed_recovery_after_rejection = True
        if rejected_completion is not None and not executed_recovery_after_rejection:
            required_action = 'category_complete_or_continue_scan'
            result = {
                'ok': False,
                'status': 'recoverable_rejection_requires_continuation',
                'run_id': run_id,
                'terminal': False,
                'applied': False,
                'executed': False,
                'rejected_action': 'abort_scan',
                'source_category': active_category,
                'prior_rejection_status': str(rejected_completion.get('status') or ''),
                'required_action': required_action,
                'reason': 'a rejected category completion is recoverable and cannot be promoted into a terminal scan abort',
                'recovery_hint': (
                    'The run remains active. Re-read the newest grid image and use another safe strategy. '
                    'If the category boundary is still visible, retry '
                    'category_complete; otherwise inspect the current-frame card, adjust the '
                    'viewport, or use waiting for a fresh frame. A backend rejection is not a terminal result.'
                ),
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    _load_current_page_fact(paths), state=state,
                    last_action='recoverable_rejection_requires_continuation',
                    source_category=active_category,
                ),
            }
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            write_runner_status(paths['status'], result)
            return result
        command = _command_for_action(action, payload)
        state.pop('family_traversal', None)
        state.pop('existing_detail_refresh_skus', None)
        _save_scan_state(paths, state)
        result = {'ok': True, 'status': 'aborted_by_qqma', 'action': 'abort_scan', 'run_id': run_id, 'terminal': True, 'applied': False, 'reason': str(payload.get('reason') or 'abort_scan')}
        _append_command_history(paths, command, result)
        write_runner_status(paths['status'], result)
        arsenal_session_lifecycle.hold_run(
            run_id,
            reason=str(payload.get('reason') or 'abort_scan'),
            state='BUSINESS_FAILED',
        )
        return result

    command = _prepare_catalog_desktop_command(paths, action, payload)

    def terminal_checkpoint(stage: str, proc: Any) -> dict[str, Any] | None:
        terminal_result = _read_authoritative_terminal(paths, {'run_id': run_id})
        if terminal_result is None:
            return None
        return _discard_inflight_action_after_terminal(
            paths, run_id=run_id, action=action, command=command, proc=proc,
            terminal_result=terminal_result, stage=stage,
            model_declaration=model_declaration,
        )

    step = _execute_desktop_step(
        paths,
        command,
        execute=_run_windows_store_page_action,
        observe=lambda current_paths: _capture_after_runner_action(current_paths, action=action),
        build_grid=_visual_grid_for_screenshot,
        checkpoint=terminal_checkpoint,
    )
    interruption = step.get('interruption')
    if isinstance(interruption, dict):
        return interruption
    proc = step['process']
    action_result = step['action_result']
    capture = step['capture']
    timings = step['timings']
    blocker = _capture_grid_failure(capture)
    if proc.returncode == 0 and blocker:
        return _capture_grid_unavailable_result(
            paths, run_id=run_id, action=action, command=command, capture=capture,
            state=state, source_category=source_category, blocker=blocker,
            model_declaration=model_declaration,
        )
    audit('arsenal_catalog_action_timing', run_id=run_id, action=action,
          windows_store_action_ms=timings['windows_store_action_ms'],
          post_action_capture_ms=timings['post_action_capture_ms'],
          grid_build_ms=timings['grid_build_ms'],
          grid_build_timing_available=timings['grid_build_ms'] is not None,
          total_ms=timings['total_ms'])
    _save_catalog_capture(paths, capture, state=state)
    # A post-action screenshot cannot prove the requested UI input ran. Every
    # non-waiting action requires the worker's explicit executed=true receipt.
    if proc.returncode == 0 and action_result.get('executed') is not True:
        required_action = 'waiting'
        recovery_hint = 'Refresh the current frame and inspect the returned tool result before retrying. A screenshot alone does not prove that the requested action executed.'
        result = {
            'ok': False,
            'status': 'store_page_action_execution_unknown',
            'run_id': run_id,
            'action': action,
            'runner_action': command.get('action'),
            'returncode': int(proc.returncode),
            'terminal': False,
            'executed': False,
            'reason': 'the current worker result contains no execution evidence; the post-action capture does not prove the action ran',
            'required_action': required_action,
            'recovery_hint': recovery_hint,
            '_openclaw_tool_result_bridge': bridge_for_capture(capture, state=state, last_action=action, source_category=source_category),
        }
        _append_command_history(paths, command, result, model_declaration=model_declaration)
        write_runner_status(paths['status'], result)
        return result
    if proc.returncode == 0 and is_required_page_exit:
        state.pop('required_recovery_action', None)
        _save_scan_state(paths, state)
    if proc.returncode == 0 and action == 'coordinate_click' and target_type == 'shop_entry':
        state['shop_entry_click_count'] = int(state.get('shop_entry_click_count') or 0) + 1
        entry_attempts[entry_cell] = int(entry_attempts.get(entry_cell) or 0) + 1
        state['shop_entry_cell_attempts'] = entry_attempts
        _save_scan_state(paths, state)
    elif proc.returncode == 0 and action == 'coordinate_click' and str(payload.get('page_type') or '').strip() == 'shop_page':
        state.pop('shop_entry_click_count', None)
        state.pop('shop_entry_cell_attempts', None)
        state.pop('pre_record_family_frame_digests', None)
        _save_scan_state(paths, state)
    if (proc.returncode == 0 and action == 'coordinate_click'
            and page_type == 'product_detail_page' and not traversal
            and not _is_family_navigation_control_click(payload)):
        state.pop('pre_record_family_frame_digests', None)
        _save_scan_state(paths, state)
    if (proc.returncode == 0 and action == 'coordinate_click'
          and page_type == 'product_detail_page'
          and _is_family_navigation_control_click(payload)):
        # Only a confirmed detail-control action contributes navigation-frame
        # evidence. Closing X and other generic detail controls must not make a
        # partial family look traversed. Candidate refresh already happened
        # above and is deliberately independent from the click receipt.
        _note_family_navigation_frame(state, pre_action_capture)
        _note_family_navigation_frame(state, capture)
        _save_scan_state(paths, state)
    if proc.returncode == 0 and action == 'scroll_store':
        if rail_scroll:
            # Navigation moved, but the product viewport and category owner did not.
            state.pop('failed_next_category_clicks', None)
            state.pop('failed_next_category_click', None)
        else:
            _mark_successful_category_scroll(state, source_category, payload['wheel_delta'])
        _save_scan_state(paths, state)
    elif proc.returncode == 0 and discovery_open:
        state['pending_discovered_category'] = {
            'grid_cell': str(payload['grid_cell']),
            'before_frame': str(pre_action_capture.get('screenshot_path') or pre_action_capture.get('image_path') or ''),
        }
        _save_scan_state(paths, state)
    elif proc.returncode == 0 and action == 'coordinate_click' and target_type == 'shop_category':
        required_category = _category_key(str(state.get('required_next_category') or ''))
        expected_category = required_category or source_category
        heading_rows = _ocr_category_headings(_capture_private_ocr_frame(paths, capture))
        observed_central_titles = sorted({
            str(item.get('label') or '').strip()
            for item in heading_rows if isinstance(item, dict) and str(item.get('label') or '').strip()
        })
        observed_headings = {
            TARGET_CATEGORY_KEY_BY_LABEL.get(str(item.get('label') or '').strip(), '')
            for item in heading_rows
            if isinstance(item, dict)
        }
        if expected_category and expected_category not in observed_headings:
            failed_clicks = [
                dict(item) for item in state.get('failed_next_category_clicks') or []
                if isinstance(item, dict)
            ]
            failed_click = {
                'source_category': expected_category,
                'grid_cell': entry_cell,
                'observed_central_titles': observed_central_titles,
            }
            if not any(
                item.get('source_category') == expected_category
                and item.get('grid_cell') == entry_cell
                for item in failed_clicks
            ):
                failed_clicks.append(failed_click)
            state['failed_next_category_clicks'] = failed_clicks
            state.pop('failed_next_category_click', None)
            _save_scan_state(paths, state)
            result = {
                'ok': False,
                'status': 'next_category_acquisition_unverified',
                'run_id': run_id,
                'terminal': False,
                'executed': True,
                'required_actions': ['coordinate_click', 'scroll_store'],
                'required_next_category': expected_category,
                'disproved_grid_cell': entry_cell,
                'forbidden_base_grid_cells': sorted({
                    *{
                        str(item.get('grid_cell') or '')
                        for item in failed_clicks
                        if item.get('source_category') == expected_category
                        and str(item.get('grid_cell') or '')
                    },
                    entry_cell,
                }),
                'observed_central_titles': observed_central_titles,
                'reason': 'the rail click executed but the returned frame does not verify the required central category heading',
                'recovery_hint': (
                    '中央标题未匹配；该格及子格已排除。'
                    f'目标图标语义：{TARGET_CATEGORY_RAIL_SEMANTIC_HINT.get(expected_category, "按图标语义辨认")}。'
                    + ('活动优惠图标确实不存在时提交 category_unavailable。' if expected_category == 'activity_offer' else '')
                ),
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    capture, state=state, last_action='next_category_acquisition_unverified',
                    source_category=expected_category,
                ),
            }
            _append_command_history(paths, command, result, model_declaration=model_declaration)
            write_runner_status(paths['status'], result)
            _save_scan_state(paths, state)
            return result
        _mark_category_visited(state, source_category)
        verified_categories = {
            _category_key(str(item)) for item in state.get('verified_categories') or []
            if _category_key(str(item)) in _scan_categories(state)
        }
        verified_categories.add(source_category)
        state['verified_categories'] = sorted(verified_categories)
        if required_category == source_category:
            state.pop('required_next_category', None)
            state.pop('failed_next_category_click', None)
            state.pop('failed_next_category_clicks', None)
        directions = dict(state.get('category_last_scroll_delta') or {})
        directions.pop(source_category, None)
        state['category_last_scroll_delta'] = directions
        _save_scan_state(paths, state)
    logout_verified = action == 'logout_account' and proc.returncode == 0 and _logout_capture_verified(capture)
    terminal = logout_verified
    apply_result: dict[str, Any] | None = None
    launch_notice_result: dict[str, Any] | None = None
    if terminal:
        terminal_result, apply_result, launch_notice_result = _commit_final_catalog_business(
            paths, run_id, existing_apply_result=existing_apply_result)
        if terminal_result is not None:
            return _discard_inflight_action_after_terminal(
                paths, run_id=run_id, action=action, command=command, proc=proc,
                terminal_result=terminal_result, stage='before_catalog_apply',
                model_declaration=model_declaration,
            )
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
    _append_command_history(paths, command, result, model_declaration=model_declaration)
    write_runner_status(paths['status'], result)
    if terminal:
        notice_state = 'none'
        notice_evidence = launch_notice_result if isinstance(launch_notice_result, dict) else {}
        try:
            persisted_notice = json.loads(paths['launch_notice_delivery'].read_text(encoding='utf-8'))
            if isinstance(persisted_notice, dict):
                notice_evidence = persisted_notice
        except Exception:
            pass
        if isinstance(notice_evidence, dict):
            notice_state = arsenal_session_lifecycle.notice_state_from_payload(notice_evidence)
        arsenal_session_lifecycle.mark_business_durable(
            run_id,
            final_apply_path=paths['final_apply'],
            product_ledger_path=arsenal_catalog.SHOP_FRONT_PATH,
            notice_path=paths['launch_notice_delivery'],
            notice_state=notice_state,
            logout_evidence_path=paths['status'],
        )
        arsenal_session_lifecycle.notify_coordinator()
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
