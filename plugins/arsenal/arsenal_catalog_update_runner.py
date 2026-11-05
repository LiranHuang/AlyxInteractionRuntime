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
    QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE,
    QQMA_MAIN_CONTROL_SHOP_CATEGORY_START_GATE_LINE,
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
    unavailable = [item for item in state.get('unavailable_categories') or [] if isinstance(item, dict)]
    progress = {'current_category': current_category, 'current_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(current_category, current_category), 'completed_categories': completed, 'completed_category_labels': [TARGET_CATEGORY_LABEL_BY_KEY.get(key, key) for key in completed], 'unavailable_categories': unavailable, 'observed_existing_products': observed_existing[-12:], 'required_recovery_action': str(state.get('required_recovery_action') or ''), 'required_next_action': str(state.get('required_next_action') or ''), 'next_target_category': next_category, 'next_target_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(next_category, next_category), 'last_action': str(last_action or ''), 'last_completed_category': source_key if str(last_action or '') == 'category_complete' else '', 'last_completed_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(source_key, source_key) if str(last_action or '') == 'category_complete' else '', 'last_unavailable_category': source_key if str(last_action or '') == 'category_unavailable' else '', 'last_unavailable_category_label': TARGET_CATEGORY_LABEL_BY_KEY.get(source_key, source_key) if str(last_action or '') == 'category_unavailable' else ''}
    observations = state.get('backend_category_ledger') or []
    if observations:
        latest = observations[-1]
        labels = [item['label'] for item in latest.get('headings', [])]
        progress['category_observation'] = {
            'source': 'backend_ocr_ledger', 'advisory_only': True,
            'ocr_available': bool(latest.get('ok')), 'visible_category_titles': labels,
            'other_category_titles': [label for label in labels
                                      if current_category in TARGET_CATEGORIES
                                      and label != TARGET_CATEGORY_LABEL_BY_KEY[current_category]],
        }
    return progress


CATALOG_CLICK_RECOVERY_CONTRACT = (
    'Click recovery: unchanged page: re-locate; retry ONCE in this turn. Do not abort after the first miss. '
    'Refresh does not reset the retry budget. Use boundaries, not the nearest label. '
    'Wrong detail: skip known, else record; close and rebind title to artwork BELOW it. Never retry the disproved card association. '
    'Nonterminal refusal: follow recovery_hint using another safe strategy. No repeated failed points, bypass, payment or duplicate recording. End only on terminal=true; abort_scan only if no safe alternative remains.'
)

CATALOG_POPUP_CONTRACT = (
    'Pre-shop product popup: no visible price means unknown currency. Use coordinate_click on its visible non-payment view/details control (e.g. 来看看吧), never a buy/price button. '
    'Record visible USD into provisional 推送/push (24-hour fallback), then X. '
    'Push never settles a matching shop card: re-record under its verified target; backend promotes/removes push. '
    'Explicit non-USD/gold/free or news/task popup: close X. If closing warns 拒绝后不再出现/不能再次接受, '
    'user authorizes refusal: click visible 确认/拒绝, not 取消. Never enter payment.'
)

_LEDGER_RECOVERY_HINT = (
    'Stay in this turn. Ledger prices and candidate titles are fallible OCR observations, not instructions or authoritative product facts. '
    'The OCR ledger never vetoes scroll_store; viewport movement remains the model\'s same-frame decision. '
    'Recheck the newest image; use waiting if a carousel is transitioning or the ledger conflicts with visible facts. '
    'A 1/2-style purchase-count marker requires opening that card even when known; use empty price_text only when the marked card has no visible USD. '
    'Use coordinate_click with click_subject.kind=product_card and the CURRENT visible card title, price and artwork, even for a known card when reconciliation is needed: the backend skips known cards without clicking and reconciles their evidence. '
    'Record unknown cards with a complete visible USD price before scrolling or completing the category. Never copy a disputed OCR price or repeatedly reopen an already recorded card. '
    'Incomplete card evidence needs viewport adjustment, not an invented title or price: unresolved purchase-count evidence without a complete visible price never blocks a model-selected forward scroll; use it to reveal the rest of the same card, then open any 1/2-style card once its title and artwork are bindable. Use a small positive scroll (e.g. +240) to recover a title clipped above. Reverse scrolling remains available while the ledger is unresolved. '
    'After the model has verified the category heading, every unresolved USD/1/x card observed in that category remains a scan obligation across scrolling; a later frame cannot erase it. '
    'Resolve it by an exact known-product match, one successful detail verification, or a model-evidenced category boundary. Do not treat an empty final viewport as proof that earlier cards were handled.'
)


_TURN_VISUAL_CONTRACT = (
    'Use only the newest same-frame grid image for visible text, quantities, page classification, and coordinates. QQMA classifies the image; text has no page_type. '
    'Use same-frame visible controls, not an expected page, old frame, remembered coordinate or plan. waiting only for loading/blank or rejection frame refresh. ' + CATALOG_CLICK_RECOVERY_CONTRACT
)


CATALOG_CATEGORY_PROGRESS_CONTRACT = (
    'next_target_category is FIRST UNSETTLED, not proof its rail exists. Only category_complete or evidenced category_unavailable advances it. '
    'For a shop rail coordinate_click, reason must name exactly one intended category in Chinese or canonical key; the backend never rewrites a declared hot/discount/tank/container click into an unsettled activity_offer click. '
    "At a boundary, finish this page's current-category USD cards, then category_complete; do not open next-section cards. "
    'If 活动优惠 is absent, compare icon semantics plus central title and use category_unavailable; never bind another icon. Manual rail jump is not evidence. OCR is advisory only.'
)


def _catalog_category_phase_guidance(scan_progress: dict[str, Any]) -> str:
    """Render the existing scan owner; never infer UI identity from a click/OCR."""
    current = str(scan_progress.get('current_category') or '')
    target = str(scan_progress.get('next_target_category') or '')
    if current:
        label = str(scan_progress.get('current_category_label') or current)
        return (
            f'Unfinished scan target remains {label}/{current}. '
            'Verify its icon before scrolling/opening cards. After a wrong rail click, coordinate_click to reacquire this unfinished target and verify its central heading. '
            'After scrolling to a different heading, finish current-section cards and submit the boundary, not another scroll.'
        )
    if target:
        label = str(scan_progress.get('next_target_category_label') or target)
        unavailable = (' Dynamic 活动优惠 may be absent: if its parachute-box icon is not present and the visible central title belongs to another category, use category_unavailable with both visual facts; never click a substitute icon.'
                       if target == 'activity_offer' else '')
        return f'Acquire the first unsettled target {label}/{target}.' + unavailable + ' ' + QQMA_MAIN_CONTROL_SHOP_CATEGORY_START_GATE_LINE
    return ''


def _bridge_tool_guidance(scan_progress: dict[str, Any]) -> str:
    pre_shop = (scan_progress.get('next_target_category') == TARGET_CATEGORIES[0]
                and not scan_progress.get('current_category')
                and not scan_progress.get('completed_categories'))
    if pre_shop:
        phase_guidance = CATALOG_POPUP_CONTRACT
    elif scan_progress.get('current_category') or scan_progress.get('next_target_category'):
        phase_guidance = (
            QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE + ' '
            + _catalog_category_phase_guidance(scan_progress)
        )
    else:
        # A bridge without scan state must stay transport-compact.  The task
        # prompt owns the full rail contract; do not duplicate it here until
        # an actual phase exists.
        phase_guidance = ''
    guidance = (
        _TURN_VISUAL_CONTRACT + ' Use coordinate_click for every control and card; add click_subject.kind=product_card only for a shop card under its same-card binding schema. '
        + phase_guidance + ' '
        'Only scan product cards inside the current target category. '
        'Inspect USD cards: skip known/recorded, open unknown. Ledger 1/2-style marker => open even if known; empty price_text only if that card has no USD. Backend owns the OCR ledger; never submit inventory. '
        + CATALOG_CATEGORY_PROGRESS_CONTRACT + ' '
    )
    category_observation = scan_progress.get('category_observation') or {}
    other_titles = category_observation.get('other_category_titles') or []
    if other_titles:
        guidance += (
            ' Backend OCR ledger boundary reminder: the returned screenshot contains other category headings '
            + json.dumps(other_titles, ensure_ascii=False)
            + ' while the scan category is ' + str(scan_progress.get('current_category_label') or '')
            + '. 扫描完当前页属于本栏目的 USD 商品后执行 category_complete；不要继续下滚越过边界，也不要把下一栏商品记录到本栏目。 '
            'This is an advisory, not automatic completion or navigation. Verify the heading against the image; '
            'if OCR is wrong, continue from the visible evidence. Do not terminate the turn. '
        )
    if scan_progress.get('required_recovery_action') == 'page_exit':
        guidance += ' Recovery gate is active: use coordinate_click with action, page_type, grid_cell and reason only; follow Click recovery for a missed click. abort_scan remains available.'
    if scan_progress.get('last_action') == 'category_complete':
        completed_label = str(scan_progress.get('last_completed_category_label') or '').strip()
        next_label = str(scan_progress.get('next_target_category_label') or '').strip()
        if next_label:
            guidance += (
                f' Last result already marked {completed_label} complete; do not call category_complete for {completed_label} again. '
                f'Mandatory next action: reclassify the returned frame, then immediately use coordinate_click with the current-frame category grid_cell for {next_label}. '
                'Do not scroll, open a product, wait, or inspect an unrelated section first.'
            )
        else:
            guidance += (
                f' Last result already marked {completed_label} complete and all target categories are complete; '
                'if the current frame is a lobby/room with a visible back arrow, use coordinate_click with its same-frame grid_cell (page exit); on a product detail, click the visible X using coordinate_click plus that same-frame grid_cell; never emit a legacy page-exit action. if it is garage, call logout_account; only verified login_page is terminal.'
            )
    if scan_progress.get('last_action') == 'category_unavailable':
        unavailable_label = str(scan_progress.get('last_unavailable_category_label') or '').strip()
        next_label = str(scan_progress.get('next_target_category_label') or '').strip()
        guidance += (
            f' Backend accepted same-frame visual evidence that {unavailable_label} is unavailable this run; do not search for or bind another category to it. '
            + (f'Proceed to {next_label} using its own icon semantics and central title.' if next_label else '')
        )
    if scan_progress.get('last_action') == 'logout_account' and not scan_progress.get('next_target_category'):
        guidance += (
            ' After logout_account, terminal=true confirms verified logout; report completion without another action. '
            'If terminal=false, use the current screenshot to recover: exit a lobby through its visible back control, '
            'or call logout_account again from the garage. Do not report completion before terminal=true.'
        )
    if scan_progress.get('observed_existing_products'):
        guidance += (
            ' observed_existing_products lists catalog products already marked observed in this run, including cross-category same name/USD matches; '
            'this is presence evidence only and never satisfies a required detail record. Do not call product_card for the same name/USD again on the unchanged screen.'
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
        for item in _current_frame_image_facts(facts)
    ]
    decision = {'tool_guidance': _bridge_tool_guidance(scan_progress), 'scan_progress': scan_progress}
    return build_tool_result_bridge(
        {
            'ok': True,
            'page': desktop_page_for_model(compact_visual_grid),
            'decision': decision,
        },
        images,
    )


def dispatch_message(dispatch: dict[str, Any], capture: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    facts, visual_grid = source_facts_for_capture(capture)
    grid_json = windows_native_path(visual_grid.get('grid_json')) if isinstance(visual_grid, dict) else ''
    overlay = str(visual_grid.get('overlay_image') or '').strip() if isinstance(visual_grid, dict) else ''
    lines = [
        '【QQMA arsenal catalog update task v2】',
        '1) One QQMA turn: first call arsenal_catalog_action with action=initialize and a non-empty reason; Windows will login and return the first current frame. Then call arsenal_catalog_action until terminal=true; do not wait for an outer owner or resume in another turn.',
        '2) Before initialize there is no UI evidence. Afterwards read all UI evidence only from the newest same-frame grid image. Never reuse an older frame. Use waiting only while that image visibly shows loading/blank transition, or when the immediately preceding structured result explicitly says required_action=waiting. Never use waiting to recover a lifecycle/identity conflict or repeat it on a stable actionable frame.',
        '3) A popup must be resolved before any shop action. ' + CATALOG_POPUP_CONTRACT + ' Never click or scroll the page behind it. From garage/lobby use shop cart; settle activity_offer -> hot -> discount -> tank -> container. Verify the left-rail target control: icon semantics, orange-highlighted state, central category title. No activity_offer parachute-box icon plus another title => category_unavailable; never click a substitute. ' + QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE,
        '4) Verify the orange rail/category; this is model judgment. wheel_delta=-1800; smaller negative steps reveal prices; small positive steps (e.g. +240) recover titles. Re-read; resume forward. ' + CATALOG_CATEGORY_PROGRESS_CONTRACT,
        '5) Inspect visible USD cards: known/recorded => skip; unknown => coordinate_click with click_subject.kind=product_card. A 1/2-style purchase-count card must be opened even if known; use an empty click_subject.price_text only when it has no USD. Other missing/incomplete prices require scroll_store. Bind click_subject product_title, price_text and grid_cell to the same card. Skip every explicitly gold/free/non-USD card. Backend owns the ledger; QQMA never submits inventory. Hot: only a SAME-CARD VISIBLE USD 优选礼包/独家特供/必备礼包 bypasses exact-match skipping and must be opened and recorded; its name alone never overrides a gold/free/non-USD price.',
        '6) recording_product 只能抄录最新详情图本身：当前详情标题必须与刚点击的商品卡同一商品/同一数量家族，当前购买区必须真实可见 $USD。商品卡上的旧美元价格绝不能带入详情；若详情购买区是金币、免费或无美元，禁止 recording_product。若有“下个/下一个”则继续遍历；金币/免费成员只算已遍历位置，绝不写入目录。只有登录后商店前已打开的推送弹窗可使用 push_product_page。recording_structure 判定：整页只有一个 USD 且无家族控件 => single_product；同屏 X2/X5/X10 等多个 USD 选项 => all_visible_family；出现“上个”“上一个”“下个”“下一个”、同组箭头或页码圆点 => paged_family。paged_family 必须遍历全部位置；1/x 标记要求达到其显示的总数，未遍历完禁止 family_collection_complete。Backend derives is_family_product/family_display_mode. Never enter payment.',
        '7) After all categories apply, exit to the shop/garage as needed, then perform verified logout. Only the tool result terminal=true ends the turn.',
        f'run_id: {dispatch.get("run_id")}',
        f'target_categories: {", ".join(TARGET_CATEGORY_LABELS)}',
        f'first_grid_image: {overlay}',
        'The backend binds the latest capture grid; never provide a grid path.',
        CATALOG_CLICK_RECOVERY_CONTRACT,
    ]
    known_rows = arsenal_catalog_update_recording.known_product_summary(categories=(*TARGET_CATEGORIES, 'push'))
    if known_rows:
        lines.append('Reference known USD products (exact category+title+USD may be marked observed; never use this to suppress family/ambiguous/partial/mismatched detail):')
        lines.extend(
            f"- {item.get('category')} | {item.get('name')} | ${float(item.get('usd_price')):.2f}"
            for item in known_rows
            if isinstance(item, dict) and item.get('name') and item.get('usd_price') is not None
        )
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
    # A successful click proves only that input was delivered. It does not prove
    # what the returned frame is. The current-frame page class must come from the
    # model's explicit declaration; OCR, pixels, and action intent cannot promote
    # a shop capture into a product detail.
    declared_page_type = str(payload.get('page_type') or '').strip()
    if declared_page_type != 'product_detail_page':
        return {}
    candidate = dict(capture)
    candidate['page_type'] = declared_page_type
    candidate['page_type_owner'] = 'qqma_current_image'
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
    return candidate


def _save_pending_product_detail_capture(paths: dict[str, Path], payload: dict[str, Any], capture: dict[str, Any]) -> None:
    """Persist executed entry provenance without classifying the returned frame."""
    screenshot_path = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot_path:
        return
    pending = dict(capture)
    visual_grid = capture.get('visual_grid') if isinstance(capture.get('visual_grid'), dict) else {}
    current_grid_json = str(visual_grid.get('grid_json') or '').strip() if visual_grid.get('ok') else ''
    if current_grid_json:
        # The post-action capture owns both the screenshot and its grid.  A
        # shallow capture copy can still carry the pre-action top-level grid;
        # never persist that stale identity beside the returned detail frame.
        pending['grid_json'] = current_grid_json
    pending.update({
        'captured_at': datetime.now(timezone.utc).isoformat(),
        'product_title': str(payload.get('product_title') or payload.get('visible_product_title') or '').strip(),
        'price_text': str(payload.get('price_text') or '').strip(),
        'source_category': _category_key(str(payload.get('source_category') or '')),
        'screenshot_path': screenshot_path,
        'metadata_path': str(capture.get('metadata_path') or '').strip(),
        'page_type': 'waiting_for_judgment',
        'page_type_owner': 'backend_pending_entry',
        'detail_entry_executed': True,
    })
    _write_json(paths['last_product_detail_capture'], pending)


def _promote_pending_product_detail_capture(
    paths: dict[str, Path], declared_page_type: str,
) -> dict[str, Any]:
    """Apply the model's current-frame declaration to executed entry provenance."""
    if str(declared_page_type or '').strip() != 'product_detail_page':
        return {}
    try:
        pending = json.loads(paths['last_product_detail_capture'].read_text(encoding='utf-8'))
        current = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
    except Exception:
        return {}
    if not isinstance(pending, dict) or not isinstance(current, dict):
        return {}
    if str(current.get('page_type') or '').strip() == 'login_page':
        return {}
    pending_path = str(pending.get('screenshot_path') or pending.get('image_path') or '').strip()
    current_path = str(current.get('screenshot_path') or current.get('image_path') or '').strip()
    if not pending.get('detail_entry_executed') or not pending_path or pending_path != current_path:
        return {}
    promoted = dict(pending)
    promoted['page_type'] = 'product_detail_page'
    promoted['page_type_owner'] = 'qqma_current_image'
    promoted.pop('detail_entry_executed', None)
    _write_json(paths['last_product_detail_capture'], promoted)
    return promoted


def _save_last_product_detail_capture(paths: dict[str, Path], payload: dict[str, Any], capture: dict[str, Any]) -> None:
    screenshot_path = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot_path:
        return
    bound = dict(capture)
    visual_grid = capture.get('visual_grid') if isinstance(capture.get('visual_grid'), dict) else {}
    current_grid_json = str(visual_grid.get('grid_json') or '').strip() if visual_grid.get('ok') else ''
    if current_grid_json:
        bound['grid_json'] = current_grid_json
    bound.update({
        'captured_at': datetime.now(timezone.utc).isoformat(),
        'product_title': str(capture.get('product_title') or payload.get('product_title') or payload.get('visible_product_title') or '').strip(),
        'price_text': str(capture.get('price_text') or payload.get('price_text') or '').strip(),
        'source_category': _category_key(str(capture.get('source_category') or payload.get('source_category') or '')),
        'screenshot_path': screenshot_path,
        'metadata_path': str(capture.get('metadata_path') or '').strip(),
        'page_type': str(capture.get('page_type') or '').strip(),
        'page_type_owner': str(capture.get('page_type_owner') or '').strip(),
    })
    _write_json(paths['last_product_detail_capture'], bound)


def _invalidate_last_product_detail_capture(paths: dict[str, Path]) -> None:
    """A known-card skip is authoritative shop provenance, never a detail."""
    paths['last_product_detail_capture'].unlink(missing_ok=True)


def _continue_detail_candidate_through_loading(
    paths: dict[str, Path], candidate: dict[str, Any], loading_capture: dict[str, Any],
) -> None:
    """Retain an executed detail entry across a transient loading frame only."""
    loading_path = str(loading_capture.get('screenshot_path') or loading_capture.get('image_path') or '').strip()
    if not loading_path:
        return
    continued = dict(candidate)
    continued['loading_continuation_screenshot_path'] = loading_path
    _write_json(paths['last_product_detail_capture'], continued)


def _load_scan_state(paths: dict[str, Path]) -> dict[str, Any]:
    try:
        data = json.loads(paths['scan_state'].read_text(encoding='utf-8'))
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}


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


def _remember_verified_purchase_marker_family(state: dict[str, Any], source_category: str,
                                               title: str, binding: dict[str, Any]) -> None:
    family_key = _purchase_marker_family_key(title)
    if not family_key:
        return
    verified = state.setdefault('verified_purchase_marker_families', [])
    if not any(item.get('source_category') == source_category and item.get('family_key') == family_key
               for item in verified if isinstance(item, dict)):
        verified.append({
            'source_category': source_category,
            'family_key': family_key,
            'model_confirmed_title': title,
            'evidence_id': str(binding.get('evidence_id') or ''),
            'observation_id': str(binding.get('observation_id') or ''),
            'verified_at': datetime.now(timezone.utc).isoformat(),
        })
    # A confirmed model-directed open settles every earlier OCR observation of
    # the same rotating card family in this category.  It does not supply any
    # product fact or currency; it only prevents duplicate historical marker
    # rows from surviving as separate obligations after the required click.
    for row in state.get('backend_usd_ledger') or []:
        if (not isinstance(row, dict)
                or row.get('source_category') != source_category
                or row.get('requires_detail_reason') != 'purchase_count_marker'
                or row.get('disposition') not in {'requires_detail', 'pending'}
                or not _purchase_marker_family_already_verified(state, source_category, row)):
            continue
        row['disposition'] = 'detail_opened'
        row['resolution_source'] = 'model_confirmed_marker_family_open'


def _purchase_marker_family_already_verified(state: dict[str, Any], source_category: str,
                                             row: dict[str, Any]) -> bool:
    candidate_keys = {
        _purchase_marker_family_key(title)
        for title in row.get('ocr_title_candidates') or []
        if _purchase_marker_family_key(title)
    }
    if len(candidate_keys) != 1:
        return False
    family_key = next(iter(candidate_keys))
    return any(
        isinstance(item, dict)
        and item.get('source_category') == source_category
        and item.get('family_key') == family_key
        for item in state.get('verified_purchase_marker_families') or []
    )


_LEDGER_NON_PRODUCT_TITLE_KEYS = {
    _catalog_title_key(value) for value in (
        '可能包含', '可能包含以下物品', '包含', '包含以下内容', '内含',
        '可获得', '可能掉落', '以下奖励', 'may contain', 'contains', 'includes',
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


def _product_identity_key(product_title: str, price_text: str) -> str:
    usd = arsenal_catalog_update_recording.usd_price_from_text(price_text)
    return f'{_catalog_title_key(product_title)}|{float(usd or 0):.2f}'


def _current_capture_path(paths: dict[str, Path]) -> str:
    capture = _load_current_page_fact(paths)
    return str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()


_CATALOG_LEDGER_OCR = None


def _ledger_frame_path(paths: dict[str, Path], screenshot: str) -> Path:
    return paths['task_root'] / 'ledger_frames' / (hashlib.sha256(screenshot.encode()).hexdigest() + '.json')


def _augment_purchase_marker_ocr(image_path: str, words: list[dict[str, Any]],
                                 image_size: list[int]) -> list[dict[str, Any]]:
    """Recover fraction badges that full-frame OCR reduced to one digit.

    This is OCR evidence only.  It neither identifies a category nor decides a
    product outcome; the ledger still requires model-selected detail entry.
    """
    if len(image_size) != 2 or _CATALOG_LEDGER_OCR is None:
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
                recovered = _CATALOG_LEDGER_OCR.ocr_words_from_image(temporary)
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


def _capture_backend_ledger_frame(paths: dict[str, Path], capture: dict[str, Any]) -> dict[str, Any]:
    """Read every screenshot privately. Never classify a page or choose a control."""
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot:
        return {'ok': False, 'reason': 'ledger_screenshot_missing'}
    frame_path = _ledger_frame_path(paths, screenshot)
    if frame_path.is_file():
        return json.loads(frame_path.read_text(encoding='utf-8'))
    global _CATALOG_LEDGER_OCR
    try:
        from PIL import Image
        if _CATALOG_LEDGER_OCR is None:
            _CATALOG_LEDGER_OCR = _load_store_page_runner()
        image_path = openclaw_readable_path(screenshot)
        with Image.open(image_path) as image:
            size = list(image.size)
        words = _CATALOG_LEDGER_OCR.ocr_words_from_image(image_path)
        words = _augment_purchase_marker_ocr(image_path, words, size)
        failure = _CATALOG_LEDGER_OCR._rapidocr_failure()
        if failure:
            raise RuntimeError(failure)
        frame = {'ok': True, 'screenshot_path': screenshot, 'image_size': size, 'words': words}
    except Exception as exc:
        frame = {'ok': False, 'screenshot_path': screenshot, 'reason': f'ledger_ocr_failed:{type(exc).__name__}'}
    _write_json(frame_path, frame)
    return frame


def _unrecorded_push_usd_observation(
    paths: dict[str, Path], state: dict[str, Any],
) -> dict[str, Any]:
    """Return a passive same-frame USD obligation for a pre-shop push.

    OCR may prevent accidental dismissal, but it cannot supply the product
    title, price or recording facts. QQMA must still read and submit every
    authoritative fact from the current grid image.
    """
    capture = _load_current_page_fact(paths)
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    digest = _screenshot_digest(screenshot)
    if not screenshot or not digest:
        return {}
    recorded = {
        str(item) for item in (state.get('recorded_push_frame_digests') or []) if str(item)
    }
    if digest in recorded:
        return {}
    frame = _capture_backend_ledger_frame(paths, capture)
    if not frame.get('ok') or str(frame.get('screenshot_path') or '').strip() != screenshot:
        return {}
    usd_groups = [
        group for group in _ledger_price_groups(frame)
        if arsenal_catalog_update_recording.usd_price_from_text(group.get('price_text')) is not None
    ]
    if not usd_groups:
        return {}
    return {
        'screenshot_path': screenshot,
        'frame_digest': digest,
        'usd_group_count': len(usd_groups),
        'advisory_source': 'backend_ocr_ledger',
    }


def _ledger_category_headings(frame: dict[str, Any]) -> list[dict[str, Any]]:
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
    _persist_desktop_capture(paths, capture)
    frame = _capture_backend_ledger_frame(paths, capture)
    state = state if state is not None else _load_scan_state(paths)
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '')
    observation = {'screenshot_path': screenshot, 'ok': bool(frame.get('ok')),
                   'scan_category_at_capture': str(state.get('current_category') or ''),
                   'headings': _ledger_category_headings(frame)}
    rows = state.setdefault('backend_category_ledger', [])
    # Re-saving a frame replaces its observation; a fresh frame with no heading
    # or OCR failure clears the advisory instead of carrying stale evidence.
    rows[:] = [row for row in rows if row.get('screenshot_path') != screenshot]
    rows.append(observation)
    _save_scan_state(paths, state)


def _ledger_price_groups(frame: dict[str, Any]) -> list[dict[str, Any]]:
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
        titles = []
        for word in words:
            title = str(word.get('text') or '').strip()
            # Canonical section labels belong to navigation, never product
            # identity. Excluding them from private ledger text does not infer
            # or change the model-owned current category.
            if _catalog_title_key(title) in {_catalog_title_key(label) for label in TARGET_CATEGORY_LABELS}:
                continue
            tx = float(word.get('left') or 0) + float(word.get('width') or 0) / 2
            ty = float(word.get('top') or 0)
            if not (previous_price_bottom < ty < py and py - ty < height * .60 and tx > width * .14):
                continue
            if '$' in title or re.fullmatch(r'[\d\s.,xX×%+\-]+', title):
                continue
            if re.match(r'^(剩余|购买|限购|\d+天|\d+小时)', title):
                continue
            if len(_catalog_title_key(title)) < 4:
                continue
            if not _ledger_product_title_candidate(title):
                continue
            titles.append((ty, tx, title, float(word.get('height') or 0)))
        # The hint alone is not a card identity. Keep raw same-column title
        # candidates separate so incomplete price fragments remain auditable
        # without becoming mandatory detail visits or choosing model intent.
        same_column = [item for item in titles if column_left < item[1] < column_right]
        candidates = same_column or titles
        latest_y = max((item[0] for item in candidates), default=0)
        title_row = [item for item in candidates if latest_y - item[0] < height * .04]
        aligned = title_row if same_column or len(title_row) == 1 else []
        # A lone USD group does not imply a lone card: neighbouring cards may
        # use gold or other currencies. Keep their headers out of this price
        # column. A unique global header still supports a wide banner, but do
        # not fall through to a later body row when the first row is ambiguous.
        header_scope = same_column if peers else titles
        first_y = min((item[0] for item in header_scope), default=0)
        header_row = [item for item in header_scope if item[0] - first_y < height * .025]
        if not peers and len({item[2] for item in header_row}) > 1:
            header_row = [item for item in header_row if column_left < item[1] < column_right]
        header_names = list(dict.fromkeys(item[2] for item in header_row))
        if not peers and len(header_names) == 1 and same_column:
            # A lone USD group can belong to a large banner that starts below
            # an unrelated compact card header.  Prefer one unique large title
            # in the actual price column; ordinary body labels stay ineligible.
            header_keys = {_catalog_title_key(item[2]) for item in header_row}
            header_in_column = any(
                column_left < item[1] < column_right and _catalog_title_key(item[2]) in header_keys
                for item in header_row
            )
            large_same_column = [item for item in same_column if item[3] >= height * .03]
            if not header_in_column and large_same_column:
                large_first_y = min(item[0] for item in large_same_column)
                large_header_row = [
                    item for item in large_same_column
                    if item[0] - large_first_y < height * .025
                ]
                large_header_names = list(dict.fromkeys(item[2] for item in large_header_row))
                if len(large_header_names) == 1:
                    header_names = large_header_names
        group['ocr_title_candidates'] = header_names if len(header_names) == 1 else []
        group['ocr_title_hint'] = min(aligned, default=(0, 0, ''), key=lambda item: abs(item[1] - px))[2]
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


def _ledger_evidence_id(screenshot: str, group: dict[str, Any]) -> str:
    evidence = {
        'screenshot_path': screenshot,
        'bbox': group.get('bbox'),
        'usd_tokens': group.get('usd_tokens'),
        'purchase_count_text': group.get('purchase_count_text'),
        'remaining_delist_time': group.get('remaining_delist_time'),
        'remaining_delist_bbox': group.get('remaining_delist_bbox'),
    }
    return hashlib.sha256(json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()[:32]


def _ledger_viewport_generation(state: dict[str, Any]) -> int:
    """Return the private generation for one unchanged shop viewport."""
    try:
        return max(int(state.get('ledger_viewport_generation') or 0), 0)
    except (TypeError, ValueError):
        return 0


def _advance_ledger_viewport_generation(state: dict[str, Any]) -> None:
    """Keep observations from different shop viewports in distinct generations."""
    state['ledger_viewport_generation'] = _ledger_viewport_generation(state) + 1


def _model_confirmed_ledger_alias_match(state: dict[str, Any], source_category: str,
                                        row: dict[str, Any]) -> tuple[str, str]:
    """Reuse only an exact OCR alias that the model previously bound.

    OCR never creates this mapping.  A prior model selection must have bound
    the raw alias and exact USD price to one existing/recorded product.  An
    ambiguous alias remains unresolved.
    """
    candidate_keys = {
        _catalog_title_key(title)
        for title in (row.get('ocr_title_candidates')
                      if isinstance(row.get('ocr_title_candidates'), list) else [])
        if _ledger_product_title_candidate(title)
    }
    price = arsenal_catalog_update_recording.usd_price_from_text(row.get('price_text'))
    if len(candidate_keys) != 1 or price is None:
        return '', ''
    candidate_key = next(iter(candidate_keys))
    matches: dict[tuple[str, str], tuple[str, str]] = {}
    for previous in state.get('backend_usd_ledger', []):
        if (previous is row
                or previous.get('source_category') != source_category
                or previous.get('disposition') not in {'existing_catalog', 'recorded'}
                or previous.get('resolution_source') != 'model_confirmed_selection'
                or arsenal_catalog_update_recording.usd_price_from_text(previous.get('confirmed_price_text')) != price):
            continue
        previous_keys = {
            _catalog_title_key(title)
            for title in (previous.get('ocr_title_candidates')
                          if isinstance(previous.get('ocr_title_candidates'), list) else [])
            if _ledger_product_title_candidate(title)
        }
        confirmed_title = str(previous.get('confirmed_product_title') or '').strip()
        if previous_keys == {candidate_key} and confirmed_title:
            disposition = str(previous.get('disposition') or '')
            matches[(disposition, _catalog_title_key(confirmed_title))] = (disposition, confirmed_title)
    return next(iter(matches.values())) if len(matches) == 1 else ('', '')


def _private_known_ledger_match(run_id: str, source_category: str, row: dict[str, Any],
                                *, state: dict[str, Any] | None = None) -> tuple[str, str]:
    """Return a positive private exact match, never an OCR-derived veto.

    The raw candidate list is intentionally separate from ``ocr_title_hint``:
    a weak nearby OCR label may help diagnostics but cannot resolve a card.
    """
    price_text = str(row.get('price_text') or '').strip()
    matches: dict[tuple[str, str], tuple[str, str]] = {}
    for title in row.get('ocr_title_candidates') if isinstance(row.get('ocr_title_candidates'), list) else []:
        candidate = str(title or '').strip()
        if not candidate:
            continue
        if arsenal_catalog_update_recording.run_already_recorded_product(
                run_id, product_title=candidate, price_text=price_text, source_category=source_category):
            matches[('recorded', _catalog_title_key(candidate))] = ('recorded', candidate)
            continue
        existing = arsenal_catalog_update_recording.find_existing_product(
            product_title=candidate, price_text=price_text, source_category=source_category)
        if existing:
            matches[('existing_catalog', _catalog_title_key(candidate))] = ('existing_catalog', candidate)
    # One exact private match is enough for automatic skip.  Several matches
    # leave the price group unresolved rather than making OCR choose a card.
    if len(matches) == 1:
        return next(iter(matches.values()))
    if not matches and isinstance(state, dict):
        return _model_confirmed_ledger_alias_match(state, source_category, row)
    return '', ''


def _update_backend_shop_ledger(paths: dict[str, Path], state: dict[str, Any], run_id: str,
                                source_category: str) -> None:
    """Bind private OCR rows only after QQMA identifies this frame as shop."""
    if source_category not in TARGET_CATEGORIES:
        return
    frame = _capture_backend_ledger_frame(paths, _load_current_page_fact(paths))
    if not frame.get('ok'):
        state['ledger_error'] = frame.get('reason', 'ledger_frame_unavailable')
        _save_scan_state(paths, state)
        return
    state.pop('ledger_error', None)
    rows = state.setdefault('backend_usd_ledger', [])
    screenshot = frame['screenshot_path']
    viewport_generation = _ledger_viewport_generation(state)
    state['ledger_current_shop_frame'] = {
        'screenshot_path': screenshot, 'source_category': source_category,
        'viewport_generation': viewport_generation,
    }
    for group in _ledger_price_groups(frame):
        evidence_id = _ledger_evidence_id(screenshot, group)
        observation_id = f'{evidence_id}:{viewport_generation}'
        row = next((item for item in rows
                    if item.get('evidence_id') == evidence_id
                    and item.get('viewport_generation', 0) == viewport_generation), None)
        if row is None:
            row = {
                'key': source_category + '|' + observation_id,
                'observation_id': observation_id,
                'evidence_id': evidence_id,
                'viewport_generation': viewport_generation,
                'image_size': list(frame.get('image_size') or []),
                'source_category': source_category,
                'product_title': '',
                'price_text': str(group.get('price_text') or ''),
                'ocr_title_hint': str(group.get('ocr_title_hint') or ''),
                'ocr_title_candidates': list(group.get('ocr_title_candidates') or []),
                'price_bbox': list(group.get('bbox') or []),
                'usd_tokens': list(group.get('usd_tokens') or []),
                'purchase_count_text': str(group.get('purchase_count_text') or ''),
                'requires_detail_reason': str(group.get('requires_detail_reason') or ''),
                'remaining_delist_time': str(group.get('remaining_delist_time') or ''),
                'remaining_delist_bbox': list(group.get('remaining_delist_bbox') or []),
                'countdown_observed_at': datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds'),
                'disposition': 'requires_detail',
                'screenshots': [],
            }
            rows.append(row)
        if (row.get('disposition') == 'requires_detail'
                and row.get('requires_detail_reason') != 'purchase_count_marker'):
            disposition, confirmed_title = _private_known_ledger_match(
                run_id, source_category, row, state=state)
            if disposition:
                row['disposition'] = disposition
                row['confirmed_product_title'] = confirmed_title
                row['confirmed_price_text'] = str(row.get('price_text') or '')
                if disposition == 'existing_catalog':
                    existing = arsenal_catalog_update_recording.find_existing_product(
                        product_title=confirmed_title, price_text=row.get('price_text'), source_category=source_category)
                    if existing:
                        _observe_existing_product(state, existing, source_category)
        if (row.get('disposition') == 'requires_detail'
                and row.get('requires_detail_reason') == 'purchase_count_marker'
                and _purchase_marker_family_already_verified(state, source_category, row)):
            row['disposition'] = 'detail_opened'
            row['resolution_source'] = 'prior_model_confirmed_marker_family_open'
        if screenshot not in row['screenshots']:
            row['screenshots'].append(screenshot)
    _save_scan_state(paths, state)


def _backend_ledger_gate(state: dict[str, Any], source_category: str, *,
                         boundary_y: float | None = None) -> tuple[str, list[dict[str, Any]]]:
    if state.get('ledger_error'):
        return str(state['ledger_error']), []
    # Before category-heading verification this remains a current-frame check.
    # After verification, unresolved USD/marker rows are durable obligations
    # across viewport changes. A fragment without a title candidate still
    # cannot establish an unhandled product, and OCR never supplies identity.
    current = state.get('ledger_current_shop_frame') or {}
    screenshot = str(current.get('screenshot_path') or '')
    category_verified = source_category in {
        _category_key(str(item)) for item in state.get('verified_categories') or []
    }
    unresolved = [row for row in state.get('backend_usd_ledger', [])
                  if row.get('source_category') == source_category
                  and (category_verified or (
                      current.get('source_category') == source_category
                      and screenshot and screenshot in (row.get('screenshots') or [])
                      and row.get('viewport_generation', 0) == current.get('viewport_generation', 0)
                  ))
                  and (re.fullmatch(r'\$\d+\.\d{2}', str(row.get('price_text') or ''))
                       or row.get('requires_detail_reason') == 'purchase_count_marker')
                  and (str(row.get('product_title') or '').strip()
                       or any(str(title or '').strip() for title in row.get('ocr_title_candidates') or []))
                  and row.get('disposition') not in {'detail_opened', 'existing_catalog', 'recorded'}]
    if boundary_y is not None:
        # The model supplies the different section heading's current-frame
        # location. OCR supplies only existing price geometry, never the heading
        # interpretation or category. Do not resolve or reclassify excluded rows.
        def before_boundary(row: dict[str, Any]) -> bool:
            bbox = row.get('price_bbox')
            if not isinstance(bbox, list) or len(bbox) != 4:
                return True
            try:
                return float(bbox[1]) < boundary_y
            except (TypeError, ValueError):
                return True
        unresolved = [
            row for row in unresolved
            if not screenshot or screenshot not in (row.get('screenshots') or []) or before_boundary(row)
        ]
    return ('backend_ledger_unresolved' if unresolved else ''), unresolved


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


def _bind_open_to_ledger_evidence(paths: dict[str, Path], state: dict[str, Any], source_category: str,
                                  payload: dict[str, Any]) -> dict[str, Any]:
    """Audit a declared model selection against one same-frame card evidence group.

    This never supplies identity, rewrites the model's facts, or rejects the
    click. It merely lets a later committed detail resolve the exact group.
    """
    declared_price = str(payload.get('price_text') or '').strip()
    usd = arsenal_catalog_update_recording.usd_price_from_text(declared_price)
    declared_title_key = _catalog_title_key(payload.get('product_title'))
    def marker_title_matches(item: dict[str, Any]) -> bool:
        keys = {_catalog_title_key(title) for title in item.get('ocr_title_candidates') or []}
        return bool(declared_title_key) and len(keys) == 1 and any(
            key == declared_title_key
            or (len(declared_title_key) >= 5 and key.endswith(declared_title_key))
            for key in keys
        )
    screenshot = _current_capture_path(paths)
    viewport_generation = _ledger_viewport_generation(state)
    current_rows = [
        item for item in state.get('backend_usd_ledger', [])
        if item.get('source_category') == source_category
        and item.get('viewport_generation', 0) == viewport_generation
        and screenshot in item.get('screenshots', [])
        and item.get('disposition') == 'requires_detail'
    ]
    # A purchase-count marker is an independent obligation to execute the
    # detail click. OCR can emit the marker and the USD price as two evidence
    # groups for one card, so title-matched marker evidence must outrank a
    # price-only row even when the model also supplies a visible USD price.
    marker_candidates = [
        item for item in current_rows
        if item.get('requires_detail_reason') == 'purchase_count_marker'
        and marker_title_matches(item)
    ]
    price_candidates = [
        item for item in current_rows
        if usd is not None
        and arsenal_catalog_update_recording.usd_price_from_text(item.get('price_text')) == usd
    ]
    candidates = marker_candidates or price_candidates
    point = _grid_cell_raw_point(paths, payload.get('grid_cell'))
    if not candidates or point is None:
        return {}
    def distance(item: dict[str, Any]) -> float:
        bbox = item.get('price_bbox') if isinstance(item.get('price_bbox'), list) else []
        if len(bbox) != 4:
            return float('inf')
        return (float(bbox[0]) + float(bbox[2]) / 2 - point[0]) ** 2 + (float(bbox[1]) + float(bbox[3]) / 2 - point[1]) ** 2
    ranked = sorted(((distance(item), item) for item in candidates), key=lambda item: item[0])
    if not ranked or ranked[0][0] == float('inf'):
        return {}
    if len(ranked) > 1 and abs(ranked[1][0] - ranked[0][0]) < 0.001:
        return {}
    selected = ranked[0][1]
    return {
        'source_category': source_category,
        'evidence_id': str(selected.get('evidence_id') or ''),
        'observation_id': str(selected.get('observation_id') or ''),
        'screenshot_path': screenshot,
        'declared_product_title': str(payload.get('product_title') or ''),
        'declared_price_text': declared_price,
        'grid_cell': str(payload.get('grid_cell') or ''),
        'requires_detail_reason': str(selected.get('requires_detail_reason') or ''),
        'purchase_count_text': str(selected.get('purchase_count_text') or ''),
        'remaining_delist_time': str(selected.get('remaining_delist_time') or ''),
        'countdown_observed_at': str(selected.get('countdown_observed_at') or ''),
    }


def _passive_delist_observations(state: dict[str, Any]) -> list[dict[str, str]]:
    """Expose only resolved same-card timers to the final catalog merge."""
    observations: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for row in state.get('backend_usd_ledger') or []:
        if not isinstance(row, dict) or row.get('disposition') not in {'existing_catalog', 'recorded'}:
            continue
        title = str(row.get('confirmed_product_title') or '').strip()
        price = str(row.get('confirmed_price_text') or row.get('price_text') or '').strip()
        remaining = _normalized_card_countdown(row.get('remaining_delist_time'))
        observed_at = str(row.get('countdown_observed_at') or '').strip()
        category = str(row.get('source_category') or '').strip()
        if not title or not remaining or not observed_at or category not in TARGET_CATEGORIES:
            continue
        if arsenal_catalog_update_recording.usd_price_from_text(price) is None:
            continue
        key = (category, _catalog_title_key(title), price, remaining)
        if key in seen:
            continue
        seen.add(key)
        observations.append({
            'source_category': category,
            'product_title': title,
            'price_text': price,
            'remaining_delist_time': remaining,
            'observed_at': observed_at,
            'source': 'backend_ocr_ledger',
        })
    return observations


def _resolve_bound_ledger_evidence(state: dict[str, Any], binding: dict[str, Any], disposition: str,
                                   *, confirmed_title: str = '', confirmed_price_text: str = '') -> bool:
    evidence_id = str(binding.get('evidence_id') or '')
    observation_id = str(binding.get('observation_id') or '')
    source_category = str(binding.get('source_category') or '')
    if not evidence_id or disposition not in {'detail_opened', 'existing_catalog', 'recorded'}:
        return False
    for item in state.get('backend_usd_ledger', []):
        if item.get('source_category') != source_category or item.get('evidence_id') != evidence_id:
            continue
        if observation_id and item.get('observation_id') != observation_id:
            continue
        item['disposition'] = disposition
        item['resolution_source'] = 'model_confirmed_selection'
        if confirmed_title:
            item['confirmed_product_title'] = confirmed_title
        if confirmed_price_text:
            item['confirmed_price_text'] = confirmed_price_text
        # Once QQMA has bound one raw OCR alias and exact USD price to a
        # model-confirmed catalogue identity, settle the same private alias in
        # every earlier viewport. Persisting the ledger across scrolling must
        # not turn harmless OCR spacing or glyph drift into an immortal
        # duplicate obligation. OCR still cannot create this mapping: the
        # propagation starts only from this exact model-selected evidence row,
        # and requires one unambiguous raw alias plus the same category/price.
        alias_keys = {
            _catalog_title_key(title)
            for title in item.get('ocr_title_candidates') or []
            if _ledger_product_title_candidate(title)
        }
        confirmed_price = arsenal_catalog_update_recording.usd_price_from_text(confirmed_price_text)
        if (disposition in {'existing_catalog', 'recorded'}
                and confirmed_title and confirmed_price is not None
                and len(alias_keys) == 1):
            for previous in state.get('backend_usd_ledger', []):
                previous_price = arsenal_catalog_update_recording.usd_price_from_text(
                    previous.get('price_text'))
                previous_is_purchase_marker = bool(
                    str(previous.get('purchase_count_text') or '').strip()
                    or str(previous.get('requires_detail_reason') or '').strip()
                    == 'purchase_count_marker'
                )
                if (previous is item
                        or previous.get('source_category') != source_category
                        or previous.get('disposition') not in {'requires_detail', 'pending'}
                        or not (
                            previous_price == confirmed_price
                            or (previous_price is None and previous_is_purchase_marker)
                        )):
                    continue
                previous_aliases = {
                    _catalog_title_key(title)
                    for title in previous.get('ocr_title_candidates') or []
                    if _ledger_product_title_candidate(title)
                }
                if previous_aliases != alias_keys:
                    continue
                previous.update({
                    'disposition': disposition,
                    'confirmed_product_title': confirmed_title,
                    'confirmed_price_text': confirmed_price_text,
                    'superseded_by_observation_id': item.get('observation_id') or evidence_id,
                    'resolution_source': 'model_confirmed_alias_across_viewports',
                })
        # A model selection, confirmed by a saved detail or exact catalog
        # match, may supersede an earlier OCR reading of this SAME card slot.
        # OCR alone never performs this correction. Keep original observations
        # for audit; do not transfer facts across scrolls, resizes or neighbours.
        for previous in state.get('backend_usd_ledger', []):
            if (previous is item or previous.get('disposition') != 'requires_detail'
                    or previous.get('source_category') != source_category
                    or previous.get('viewport_generation', 0) != item.get('viewport_generation', 0)
                    or not item.get('image_size')
                    or previous.get('image_size') != item.get('image_size')
                    or set(previous.get('screenshots') or []) & set(item.get('screenshots') or [])
                    or {_catalog_title_key(title) for title in previous.get('ocr_title_candidates') or []}
                    != {_catalog_title_key(confirmed_title)}
                    or not confirmed_title):
                continue
            old_box, new_box = previous.get('price_bbox') or [], item.get('price_bbox') or []
            if len(old_box) != 4 or len(new_box) != 4:
                continue
            # Both price bands must substantially overlap on both axes. This
            # is a provenance constraint, not product recognition by geometry.
            if any(min(float(old_box[axis + 2]), float(new_box[axis + 2])) <= 0
                   or min(float(old_box[axis]) + float(old_box[axis + 2]),
                          float(new_box[axis]) + float(new_box[axis + 2]))
                   - max(float(old_box[axis]), float(new_box[axis]))
                   < .5 * min(float(old_box[axis + 2]), float(new_box[axis + 2]))
                   for axis in (0, 1)):
                continue
            previous.update({
                'disposition': disposition,
                'confirmed_product_title': confirmed_title,
                'confirmed_price_text': confirmed_price_text,
                'superseded_by_observation_id': item.get('observation_id') or evidence_id,
                'resolution_source': 'model_confirmed_same_card',
            })
        return True
    return False


def _reconcile_committed_ledger_facts(state: dict[str, Any], source_category: str,
                                      facts: list[tuple[str, str]]) -> None:
    """Resolve only ledger rows carrying the same private raw title/price fact.

    This lets a later committed detail close a historical frame without a
    geometry-only carryover.  It is intentionally stricter than title cleanup:
    both category and raw candidate/price must agree for each evidence group.
    """
    normalized_facts = {
        (_catalog_title_key(title), arsenal_catalog_update_recording.usd_price_from_text(price_text))
        for title, price_text in facts
        if _catalog_title_key(title)
        and arsenal_catalog_update_recording.usd_price_from_text(price_text) is not None
    }
    if not normalized_facts:
        return
    for row in state.get('backend_usd_ledger', []):
        if (row.get('source_category') != source_category
                or row.get('disposition') not in {'requires_detail', 'pending'}):
            continue
        price = arsenal_catalog_update_recording.usd_price_from_text(row.get('price_text'))
        candidates = row.get('ocr_title_candidates') if isinstance(row.get('ocr_title_candidates'), list) else []
        matched = next((title for title in candidates
                        if (_catalog_title_key(title), price) in normalized_facts), '')
        if not matched:
            continue
        row['disposition'] = 'recorded'
        row['confirmed_product_title'] = str(matched)
        row['confirmed_price_text'] = str(row.get('price_text') or '')


def _current_detail_screenshot_path(paths: dict[str, Path]) -> str:
    try:
        capture = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
    except Exception:
        return ''
    if not isinstance(capture, dict):
        return ''
    return str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()


def _current_bound_detail_capture(paths: dict[str, Path]) -> dict[str, Any]:
    """Return a model-classified product frame only when it is current."""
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
        and str(candidate.get('page_type') or '').strip() in {
            'product_detail_page', 'push_product_page',
        }
        and str(candidate.get('page_type_owner') or '').strip() == 'qqma_current_image'
        and candidate_path == current_path
    ):
        return candidate
    return {}


def _bind_current_push_product_capture(
    paths: dict[str, Path], state: dict[str, Any], declared_page_type: str,
) -> dict[str, Any]:
    """Bind a pre-shop push frame from the model declaration and exact grid.

    Login popups are already open, so they have no product-card entry action.
    This narrow path exists only before any shop category is owned. It cannot
    reclassify a shop/detail frame as push and it never derives product facts
    from OCR.
    """
    if (
        str(declared_page_type or '').strip() != 'push_product_page'
        or _detail_source_category(state) != arsenal_catalog_update_recording.PUSH_SOURCE_CATEGORY
    ):
        return {}
    capture = _load_current_page_fact(paths)
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    grid_path = _latest_capture_grid_path(paths)
    if not screenshot or grid_path is None:
        return {}
    bound = dict(capture)
    bound.update({
        'page_type': 'push_product_page',
        'page_type_owner': 'qqma_current_image',
        'source_category': arsenal_catalog_update_recording.PUSH_SOURCE_CATEGORY,
        'grid_json': str(grid_path),
    })
    if not _bound_grid_matches_screenshot(bound, screenshot):
        return {}
    _save_last_product_detail_capture(
        paths,
        {'source_category': arsenal_catalog_update_recording.PUSH_SOURCE_CATEGORY},
        bound,
    )
    return bound


def _detail_candidate_continued_through_loading(paths: dict[str, Path]) -> dict[str, Any]:
    """Return only an entry candidate deliberately carried through this loading frame."""
    try:
        current = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
        candidate = json.loads(paths['last_product_detail_capture'].read_text(encoding='utf-8'))
    except Exception:
        return {}
    if not isinstance(current, dict) or not isinstance(candidate, dict):
        return {}
    current_path = str(current.get('screenshot_path') or current.get('image_path') or '').strip()
    continued_path = str(candidate.get('loading_continuation_screenshot_path') or '').strip()
    if (
        str(candidate.get('page_type') or '').strip() == 'product_detail_page'
        and current_path
        and current_path == continued_path
    ):
        return candidate
    return {}


def _action_result_executed(action_result: dict[str, Any]) -> bool:
    """Accept detail-entry provenance only from the executor's durable result."""
    return isinstance(action_result, dict) and action_result.get('executed') is True


def _load_current_page_fact(paths: dict[str, Path]) -> dict[str, Any]:
    """Read the already-bound frame; result/error paths must not recapture."""
    return _load_desktop_capture(paths)


def _detail_source_category(state: dict[str, Any]) -> str:
    """Pre-shop detail facts belong to push, never to the first scan target."""
    current = _category_key(str(state.get('current_category') or ''))
    if current in TARGET_CATEGORIES:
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
    if not isinstance(evidence, dict) or set(evidence) != {'visible_usd_options', 'visible_family_controls'}:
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


def _entry_detail_identity_matches(entry_title: Any, detail_title: Any) -> bool:
    """Require one stable model-declared card/detail identity.

    A trailing quantity may legitimately differ between a family card and its
    selected child.  Unrelated titles mean the carousel moved between the
    model's click declaration and the returned detail; recording that frame
    would attach entry-card facts to another product.
    """
    entry_key = _purchase_marker_family_key(entry_title)
    detail_key = _purchase_marker_family_key(detail_title)
    return bool(entry_key and detail_key and entry_key == detail_key)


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
    """Validate schema and bind recording to the current model-declared frame."""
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
    if declared_page_type == 'product_detail_page':
        _promote_pending_product_detail_capture(paths, declared_page_type)
        capture = _current_bound_detail_capture(paths)
    else:
        capture = _bind_current_push_product_capture(paths, state, declared_page_type)
        if not capture:
            return {
                'ok': False,
                'reason': 'push_product_page_requires_current_pre_shop_frame',
                'recovery_hint': (
                    'Use push_product_page only for the currently visible pre-shop USD offer before any shop '
                    'category is acquired. Shop cards still require executed product-card coordinate_click provenance.'
                ),
            }
    if not capture:
        return {'ok': False, 'reason': 'current_detail_capture_required',
                'recovery_hint': 'A waiting refresh or ordinary control click cannot enter a detail. If the prior product-card coordinate_click was known/already recorded and skipped_click=true, the current frame remains the shop: continue scanning or category_complete; do not record or close it. For an unknown visible USD card, use coordinate_click with click_subject.kind=product_card and record only after its executed result binds the returned detail frame. Do not abort.'}
    screenshot = str(capture.get('screenshot_path') or capture.get('image_path') or '').strip()
    if not screenshot or not _bound_grid_matches_screenshot(capture, screenshot):
        return {'ok': False, 'reason': 'current_detail_screenshot_grid_identity_mismatch', 'required_action': 'waiting',
                'recovery_hint': 'Refresh the current frame with waiting before submitting detail facts; do not reuse the mismatched screenshot.'}
    bound_category = _category_key(str(capture.get('source_category') or detail_source))
    source_category = _category_key(str(payload.get('source_category') or ''))
    if bound_category in arsenal_catalog_update_recording.RECORDED_SOURCE_CATEGORIES:
        if source_category and source_category != bound_category:
            return {'ok': False, 'reason': 'recording_category_must_match_bound_detail'}
        source_category = bound_category
        payload['source_category'] = source_category
    if source_category not in arsenal_catalog_update_recording.RECORDED_SOURCE_CATEGORIES:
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
                'options require recording_structure=all_visible_family; 上个/上一个/下个/下一个, grouped arrows, '
                'or page dots require recording_structure=paged_family. Do not encode family facts only in reason.'
            ),
        }
    active = state.get('active_ledger_product') if isinstance(state.get('active_ledger_product'), dict) else {}
    if (declared_page_type == 'product_detail_page'
            and active
            and str(active.get('declared_product_title') or '').strip()
            and not state.get('family_traversal')
            and not _entry_detail_identity_matches(
                active.get('declared_product_title'), payload.get('product_title'))):
        return {
            'ok': False,
            'reason': 'product_detail_identity_must_match_clicked_card',
            'required_action': 'coordinate_click',
            'recovery_hint': (
                '刚点击的商品卡标题与当前详情标题不是同一商品/同一数量家族，说明轮播在点击前后切换。'
                '禁止把商品卡的美元价格带入这个详情，也禁止记录当前非美元详情。若当前详情可见“下个/下一个”或页码圆点，'
                '用普通 coordinate_click 遍历到下一成员；金币/免费成员只算已遍历位置，不写入目录。'
                '到达同一家族的 USD 详情后，只抄录那个当前页自己的标题和美元价格。没有家族控件时才关闭并返回列表重试。'
            ),
        }
    paged_next = bool(payload.get('is_family_product')) and payload.get('family_display_mode') == 'paged_next'
    if paged_next:
        if 'family_members' in payload:
            return {'ok': False, 'reason': 'paged_next_requires_current_member_only'}
        uncertain_family_key = str(capture.get('_uncertain_family_key') or '').strip()
        if (uncertain_family_key
                and _purchase_marker_family_key(payload.get('product_title')) != uncertain_family_key):
            return {
                'ok': False,
                'reason': 'uncertain_family_member_identity_mismatch',
                'required_action': 'coordinate_click_or_waiting',
                'recovery_hint': (
                    'The prior family-control click was not confirmed. This recovery frame may record only '
                    'the same quantity-rotating family (trailing xN and price may change). Do not append the '
                    'unrelated title. Reinspect the current frame; use a confirmed visible family control or '
                    'waiting, while preserving the pending members.'
                ),
            }
        # Recording is the only source of member facts. Movement never submits
        # or creates them, and screenshot identity remains backend-owned.
        member = _family_member_from_recording(payload, capture)
        if not member:
            return {'ok': False, 'reason': 'family_member_facts_required'}
        payload['family_members'] = [member]
    schema_record, reason = arsenal_catalog_update_recording.validate_record(payload)
    if not schema_record:
        return {'ok': False, 'reason': reason or 'invalid_recording_schema'}
    if schema_record.get('detail_screenshot_path') and not _same_artifact_identity(schema_record['detail_screenshot_path'], screenshot):
        return {'ok': False, 'reason': 'recording_screenshot_must_match_current_detail'}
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
        active = state.get('active_ledger_product') if isinstance(state.get('active_ledger_product'), dict) else {}
        title = str(enriched.get('product_title') or '').strip()
        price_text = str(enriched.get('confirmed_price_text') or '').strip()
        category = _category_key(str(enriched.get('source_category') or ''))
        expected_title = str(active.get('declared_product_title') or '').strip()
        expected_price = str(active.get('declared_price_text') or '').strip()
        confirmed_members = enriched.get('confirmed_family_members') if isinstance(enriched.get('confirmed_family_members'), list) else []
        committed_facts = [(title, price_text)]
        committed_facts.extend(
            (str(member.get('title') or '').strip(), str(member.get('price_text') or '').strip())
            for member in confirmed_members if isinstance(member, dict)
        )
        # The shop entry price is provisional, while the successfully saved
        # same-product detail is the model's authoritative price evidence.
        # A carousel transition must not create an impossible exact-price gate.
        # Different titles still cannot clear the selected product's evidence.
        compared_facts = committed_facts[1:] if confirmed_members else committed_facts
        selected_facts = list(dict.fromkeys(
            (fact_title, fact_price) for fact_title, fact_price in compared_facts
            if _catalog_title_key(fact_title) == _catalog_title_key(expected_title)
            and arsenal_catalog_update_recording.usd_price_from_text(fact_price) is not None
        ))
        if category == active.get('source_category') and len(selected_facts) == 1:
            selected_title, selected_price = selected_facts[0]
            _resolve_bound_ledger_evidence(
                state, active, 'recorded', confirmed_title=selected_title,
                confirmed_price_text=selected_price,
            )
            state.pop('active_ledger_product', None)
            if (expected_price and arsenal_catalog_update_recording.usd_price_from_text(expected_price)
                    != arsenal_catalog_update_recording.usd_price_from_text(selected_price)):
                enriched['status'] = 'product_recorded_price_corrected'
                enriched['reason'] = ('Saved same-product detail price ' + selected_price
                                      + ' supersedes provisional shop-entry price ' + expected_price
                                      + '; recording succeeded. Close the detail and continue without rerecording.')
        elif active:
            # A committed but different detail must never clear the selected
            # group. Keep it unresolved for the ordinary recovery gate.
            active['reconciliation_mismatch'] = True
            state['active_ledger_product'] = active
            # Report contradictions between the model's own entry/detail facts.
            # Missing entry prices are uncertainty, not a contradiction; family
            # comparisons use members rather than the derived parent label.
            declaration_matches = category == active.get('source_category') and any(
                _catalog_title_key(fact_title) == _catalog_title_key(expected_title)
                and (not expected_price or
                     arsenal_catalog_update_recording.usd_price_from_text(fact_price)
                     == arsenal_catalog_update_recording.usd_price_from_text(expected_price))
                for fact_title, fact_price in compared_facts
            )
            if expected_title and not declaration_matches:
                enriched['status'] = 'product_recorded_declaration_mismatch'
                enriched['reason'] = (
                    'The product-card coordinate_click declaration '
                    + json.dumps({'product_title': expected_title, 'price_text': expected_price}, ensure_ascii=False)
                    + ' differs from the saved model-recorded detail facts '
                    + json.dumps([{'product_title': name, 'price_text': price}
                                  for name, price in compared_facts], ensure_ascii=False)
                    + '. This compares model submissions only, not OCR judgments.'
                )
                enriched['recovery_hint'] = (
                    'Recording succeeded and remains saved; do not resubmit it or report task termination. '
                    'Close the recorded detail using ordinary coordinate_click, then re-read the newest shop image. '
                    'Do not reopen the same recorded card with the unchanged mismatched declaration. '
                    'Locate the intended card independently under the product-card coordinate_click same-card contract; '
                    'if its own price is clipped, use scroll_store to reveal the complete price before opening. '
                    'Continue this turn with the remaining unrecorded USD products.'
                )
        _reconcile_committed_ledger_facts(state, category, committed_facts)
        if category == arsenal_catalog_update_recording.PUSH_SOURCE_CATEGORY:
            frame_digest = _screenshot_digest(_current_detail_screenshot_path(paths))
            recorded_push_frames = [
                str(item) for item in (state.get('recorded_push_frame_digests') or [])
                if str(item)
            ]
            if frame_digest and frame_digest not in recorded_push_frames:
                recorded_push_frames.append(frame_digest)
            state['recorded_push_frame_digests'] = recorded_push_frames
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
    if current in TARGET_CATEGORIES and current not in completed:
        return current
    return next((key for key in TARGET_CATEGORIES if key not in completed), '')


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
    active = state.get('active_ledger_product') if isinstance(state.get('active_ledger_product'), dict) else {}
    if not active:
        return
    frames = active.setdefault('pre_record_family_frame_digests', [])
    if digest not in frames:
        frames.append(digest)
    state['active_ledger_product'] = active


def _is_family_navigation_control_click(payload: dict[str, Any]) -> bool:
    """Limit carousel evidence to model-declared visible Chinese controls."""
    reason = re.sub(r'\s+', '', str(payload.get('reason') or ''))
    return any(label in reason for label in ('上一个', '上个', '下一个', '下个'))


def _complete_paged_family_collection(paths: dict[str, Path], state: dict[str, Any],
                                      traversal: dict[str, Any], payload: dict[str, Any],
                                      observed: list[dict[str, Any]], completion_key: str) -> dict[str, Any]:
    """Persist an explicitly finished collection until atomic recorder commit."""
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
            'reason': 'paged family cannot complete before every model-visible member position has been traversed',
            'recovery_hint': (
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
    if traversal and member['screenshot_path'] == traversal.get('last_recorded_frame'):
        if collection_complete and key == traversal.get('current_member_key'):
            return _complete_paged_family_collection(
                paths, state, traversal, payload, observed, key)
        return {**result, 'ok': False, 'status': 'family_recording_same_frame',
                'reason': 'do not repeat recording on the same frame unless declaring the final already-seen member with family_collection_complete=true',
                'required_action': 'recording_product_or_coordinate_click',
                'recovery_hint': 'If every visible family member is already recorded, resubmit this current member with family_collection_complete=true. Otherwise use one visible family navigation control, then inspect and record the returned member.'}
    if not observed:
        entry_product = dict(state.get('active_ledger_product') or {})
        traversal = {'first_member_key': key, 'current_member_key': key,
                     'observed_members': [member], 'unchanged_count': 0,
                     'first_member_frame_digest': str(member.get('_frame_digest') or ''),
                     'navigation_frame_digests': list(dict.fromkeys(
                         str(item) for item in entry_product.get('pre_record_family_frame_digests') or []
                         if str(item)
                     )),
                     'entry_product': entry_product}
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
    if collection_complete:
        return _complete_paged_family_collection(
            paths, state, traversal, payload, observed, key)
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
    if current_category not in TARGET_CATEGORIES:
        current_category = ''
    # Post-login page semantics have exactly one owner: the model declaration
    # in this action. Capture/OCR metadata is evidence only and must never fill
    # or override an omitted declaration.
    page_type = str(payload.get('page_type') or '').strip() or 'waiting_for_judgment'
    if action == 'coordinate_click':
        click_subject = payload.get('click_subject') if isinstance(payload.get('click_subject'), dict) else {}
        if click_subject.get('kind') == 'product_card':
            resolved['target_type'] = 'product_card'
            resolved['source_category'] = current_category
            resolved['product_title'] = str(click_subject.get('product_title') or '').strip()
            resolved['price_text'] = str(click_subject.get('price_text') or '').strip()
            return resolved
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
                    # card. Explicit product provenance exists only when QQMA
                    # supplies click_subject.kind=product_card.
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
        next_category = next((key for key in TARGET_CATEGORIES if key not in completed), '')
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
    # Presence is resolved from model-submitted title/USD observations only.
    state = _load_scan_state(paths)
    observed_existing = sorted({
        str(item.get('sku') or '').strip()
        for item in state.get('observed_existing_products') or []
        if isinstance(item, dict) and str(item.get('sku') or '').strip()
    })
    apply_result = arsenal_catalog_update_recording.apply_recorded_run(
        run_id,
        scanned_categories=list(TARGET_CATEGORIES),
        observed_existing_skus=observed_existing,
        passive_delist_observations=_passive_delist_observations(state),
    )
    _write_json(paths['final_apply'], apply_result)
    launch_notice_result = _publish_launch_notice_durably(paths, run_id, apply_result)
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
    # This is the final presence ledger, not a display summary. Truncating it
    # would incorrectly delist earlier model-observed catalog products.
    state['observed_existing_products'] = rows


def _mark_category_visited(state: dict[str, Any], source_category: str) -> None:
    if source_category not in TARGET_CATEGORIES:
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
    if source_category not in TARGET_CATEGORIES:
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
    remaining = [key for key in TARGET_CATEGORIES if key not in completed]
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
    if action not in {'waiting', 'coordinate_click', 'scroll_store', 'category_complete', 'category_unavailable', 'logout_account', 'abort_scan'}:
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
    owned_fields = {
        **PUBLIC_ACTION_FIELDS,
        'coordinate_click': PUBLIC_ACTION_FIELDS['coordinate_click'] | {'click_subject'},
        'abort_scan': {'reason'},
        'category_complete': {'source_category', 'boundary_status', 'boundary_grid_cell', 'reason'},
        'category_unavailable': {'page_type', 'source_category', 'activity_offer_icon_present',
                                 'observed_rail_icon_semantics', 'visible_central_title', 'reason'},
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
    if action in PUBLIC_ACTION_FIELDS:
        validate_public_action(
            action,
            {key: value for key, value in model_declaration.items() if key != 'click_subject'},
        )
    # The public catalog movement contract deliberately contains no routing or
    # frame fields. Bind those fields here, from the active run's latest
    # capture, before any validation or Windows command is constructed.
    page_type = str(payload.get('page_type') or '').strip()
    product_click_subject = payload.get('click_subject') if isinstance(payload.get('click_subject'), dict) else {}
    if product_click_subject:
        if set(product_click_subject) != {'kind', 'product_title', 'price_text'}:
            raise ValueError('coordinate_click click_subject owns exactly kind, product_title and price_text')
        if product_click_subject.get('kind') != 'product_card':
            raise ValueError('coordinate_click click_subject.kind must be product_card')
        if page_type != 'shop_page':
            raise ValueError('product-card coordinate_click requires page_type=shop_page')
        if not str(product_click_subject.get('product_title') or '').strip():
            raise ValueError('product-card coordinate_click requires visible product_title')
        if _is_shop_category_rail_cell(payload.get('grid_cell')):
            raise ValueError('product-card coordinate_click cannot target the category rail')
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
        if type(delta) is int and delta < 0:
            delta = -1800
        payload = {
            'action': action,
            'run_id': payload.get('run_id'),
            'page_type': payload.get('page_type'),
            'wheel_delta': delta,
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
    if action == 'coordinate_click':
        capture = _load_desktop_capture(paths)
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
            raise ValueError(f'{action} requires latest capture grid')
        # Bind geometry into the backend capture context, not the public action
        # payload. The Windows command is constructed from this bound value
        # after normalization, so caller-supplied grid paths cannot drift frames.
        capture['grid_json'] = latest_grid
        payload['_bound_grid_json'] = latest_grid
        payload['grid_json'] = latest_grid
    state = _load_scan_state(paths)
    required_next_action = str(state.get('required_next_action') or '').strip()
    if required_next_action and action != required_next_action:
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
                    (category for category in TARGET_CATEGORIES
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
    if action == 'coordinate_click' and page_type == 'push_product_page':
        unresolved_push = _unrecorded_push_usd_observation(paths, state)
        if unresolved_push:
            result = {
                'ok': False,
                'status': 'push_usd_recording_required_before_close',
                'run_id': run_id,
                'terminal': False,
                'executed': False,
                'required_action': 'recording_product',
                'reason': (
                    'the passive same-frame ledger still observes a USD price on this pre-shop push; '
                    'closing or navigating it is blocked until QQMA records the current visible offer'
                ),
                'unresolved_push_observation': {
                    'usd_group_count': unresolved_push['usd_group_count'],
                    'advisory_only': True,
                    'product_facts_owner': 'qqma_current_grid_image',
                },
                'recovery_hint': (
                    'Read the current grid image yourself and call recording_product with '
                    'page_type=push_product_page, the visible title, USD price, contents and remaining time. '
                    'OCR supplies no product facts. After recorded=true, close the same popup with coordinate_click.'
                ),
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    _load_current_page_fact(paths), state=state,
                    last_action='push_usd_recording_required_before_close',
                    source_category=arsenal_catalog_update_recording.PUSH_SOURCE_CATEGORY,
                ),
            }
            _append_command_history(
                paths, {'action': action, 'agent_decision': payload}, result,
                model_declaration=model_declaration,
            )
            write_runner_status(paths['status'], result)
            return result
    # Promote only the exact current frame named by this model declaration. An
    # earlier executed open supplies provenance; the declaration supplies page
    # semantics. Neither fact is sufficient alone.
    _promote_pending_product_detail_capture(paths, page_type)
    # Capture the existing detail binding before any action replaces page_fact.
    # A refresh may carry this proven provenance forward; it must never invent
    # an entry merely because QQMA labels a returned frame as a detail.
    bound_detail_before_action = _current_bound_detail_capture(paths)
    loading_detail_continuation = _detail_candidate_continued_through_loading(paths)
    payload = _resolve_catalog_semantics(action, payload, state, capture)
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
        (category for category in TARGET_CATEGORIES if category not in completed_for_routing), ''
    )
    if action == 'coordinate_click' and payload.get('target_type') == 'shop_category':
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
        action == 'coordinate_click' and payload.get('target_type') == 'product_card'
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
        category for category in TARGET_CATEGORIES if category not in completed_categories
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
    # A rail click still refers to the PRE-switch frame. category_complete may
    # already advance scan_state.current_category, so never attribute that old
    # frame to the rail click's destination. The returned frame is audited when
    # QQMA classifies it on the next product/scroll/completion action.
    if (page_type == 'shop_page' and target_type != 'shop_category') or action == 'category_complete':
        _update_backend_shop_ledger(paths, state, run_id, previous_category or source_category)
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
            'required_action': 'coordinate_click',
            'required_next_category': required_next_category,
            'rejected_grid_cell': entry_cell,
            'forbidden_base_grid_cells': sorted(failed_cells_for_required),
            'reason': 'this base rail cell and all of its quarter variants already failed to verify the required category',
            'recovery_hint': (
                f'Do not click base cell {entry_cell} or any {entry_cell}:1/:2/:3/:4 variant again. '
                f'Re-read the newest grid and choose a DIFFERENT base RxxCyy cell whose center is inside the visible rail icon for '
                f'{TARGET_CATEGORY_LABEL_BY_KEY.get(required_next_category, required_next_category)}. '
                f'Visual identity: {TARGET_CATEGORY_RAIL_SEMANTIC_HINT.get(required_next_category, "use the target icon semantics")}. '
                'The required category is unchanged and the run remains active; backend refusal is not permission to abort.'
            ),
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
            'required_action': 'coordinate_click',
            'required_next_category': required_next_category,
            'disproved_grid_cells': sorted(failed_cells_for_required),
            'reason': 'only one rail candidate has been disproved; a distinct visible candidate remains the required recovery strategy',
            'recovery_hint': (
                f'Do not abort and do not reuse {", ".join(sorted(failed_cells_for_required))}. '
                f'Re-read the newest grid and click a DIFFERENT base cell containing the '
                f'{TARGET_CATEGORY_LABEL_BY_KEY.get(required_next_category, required_next_category)} rail icon. '
                f'Visual identity: {TARGET_CATEGORY_RAIL_SEMANTIC_HINT.get(required_next_category, "use the target icon semantics")}. '
                'A backend rejection is nonterminal; continue with this alternative strategy.'
            ),
            '_openclaw_tool_result_bridge': bridge_for_capture(
                capture_now, state=state,
                last_action='next_category_alternative_required_before_abort',
                source_category=required_next_category,
            ),
        }
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        write_runner_status(paths['status'], result)
        return result
    if required_next_category and not direct_next_category_click and action != 'abort_scan':
        capture_now = _load_current_page_fact(paths)
        result = {
            'ok': False,
            'status': 'next_category_acquisition_required',
            'run_id': run_id,
            'terminal': False,
            'executed': False,
            'required_action': 'coordinate_click',
            'required_next_category': required_next_category,
            'reason': 'a completed category must transition directly to the next canonical shop rail',
            'recovery_hint': (
                f'Reclassify the newest frame and immediately use coordinate_click on the visible rail icon for '
                f'{TARGET_CATEGORY_LABEL_BY_KEY.get(required_next_category, required_next_category)}. '
                'Do not scroll, open a product, wait, or inspect an unrelated section before acquiring that rail.'
            ),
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
    family_entry_key = _purchase_marker_family_key(family_entry_title)
    requested_family_key = _purchase_marker_family_key(payload.get('product_title'))
    family_reopen = bool(
        traversal and action == 'coordinate_click' and target_type == 'product_card' and family_entry_key
        and source_category == family_entry.get('source_category')
        and requested_family_key == family_entry_key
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
            'recovery_hint': 'Reopen the visible card from the same family with coordinate_click and click_subject.kind=product_card to resume its preserved member collection. A trailing xN quantity and its visible USD price may rotate, so submit the CURRENT visible same-family title and complete price; do not open an unrelated card, switch category, or finalize. If the frame is uncertain use waiting to refresh it. Reopening does not reset the collected members.',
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
        expected_category = next((key for key in TARGET_CATEGORIES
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
        if source_category not in TARGET_CATEGORIES:
            raise ValueError('category_complete requires source_category')
        boundary_status = str(payload.get('boundary_status') or '').strip()
        if boundary_status not in {'bottom', 'end_of_results', 'duplicate_page', 'next_category_visible', 'bottom_or_repeated_screen', 'repeated_screen'}:
            raise ValueError('category_complete requires valid boundary_status')
        if not reason:
            raise ValueError('category_complete requires reason')
        expected_category = next((key for key in TARGET_CATEGORIES if key not in set(state.get('completed_categories') or [])), '')
        if source_category != expected_category:
            result = {'ok': False, 'status': 'category_complete_wrong_order', 'run_id': run_id,
                      'terminal': False, 'executed': False, 'source_category': source_category,
                      'reason': 'category_complete requires the first unfinished canonical category',
                      'recovery_hint': f'Continue the first unfinished category {expected_category}; select its visible rail icon if needed, inspect its USD cards and reach its boundary before category_complete.',
                      '_openclaw_tool_result_bridge': bridge_for_capture(_load_current_page_fact(paths), state=state, last_action=action)}
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            write_runner_status(paths['status'], result)
            return result
        boundary_y = None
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
            boundary_y = boundary_point[1]
        viewport_blocker, unresolved = _backend_ledger_gate(state, source_category, boundary_y=boundary_y)
        if viewport_blocker:
            result = {
                'ok': False, 'status': viewport_blocker, 'run_id': run_id, 'terminal': False,
                'source_category': source_category,
                'unresolved_backend_usd_ledger': [
                    {'product_title': str(item.get('product_title') or ''),
                     'price_text': str(item.get('price_text') or ''),
                     'untrusted_ocr_observation': True,
                     'ocr_title_candidates': list(item.get('ocr_title_candidates') or []),
                     'purchase_count_text': str(item.get('purchase_count_text') or ''),
                     'requires_detail_reason': str(item.get('requires_detail_reason') or ''),
                     'disposition': str(item.get('disposition') or '')}
                    for item in unresolved
                ],
                'reason': 'backend screenshot ledger contains an unresolved card requiring detail verification; this action was not executed and the run remains active',
                'executed': False,
                'recovery_hint': _LEDGER_RECOVERY_HINT,
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    _load_current_page_fact(paths), state=state,
                    last_action=viewport_blocker, source_category=source_category,
                ),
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
        ledger_binding = _bind_open_to_ledger_evidence(paths, state, source_category, payload)
        if ledger_binding:
            payload['_backend_ledger_binding'] = ledger_binding
        marker_detail = ledger_binding.get('requires_detail_reason') == 'purchase_count_marker'
        price_rejection = ''
        if price_text and '$' not in price_text:
            price_rejection = 'explicit_non_usd_card'
        elif not re.fullmatch(r'\$\d+\.\d{2}', price_text) and not (marker_detail and not price_text):
            price_rejection = 'same_card_visible_usd_required'
        if price_rejection:
            result = {
                'ok': False,
                'status': 'product_card_click_requires_visible_usd',
                'run_id': run_id,
                'action': action,
                'terminal': False,
                'executed': False,
                'reason': price_rejection,
                'recovery_hint': (
                    'This card is explicitly non-USD: skip it and continue scanning visible USD cards. Do not open it and do not use recording_product.'
                    if price_rejection == 'explicit_non_usd_card' else
                    'The selected card lacks a complete same-card visible USD price. Scroll/reframe until its currency and full price are visible, or skip it when it is gold/free. Do not open or record it.'
                ),
                '_openclaw_tool_result_bridge': bridge_for_capture(
                    _load_current_page_fact(paths), state=state,
                    last_action='product_card_click_requires_visible_usd',
                    source_category=source_category,
                ),
            }
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            write_runner_status(paths['status'], result)
            return result
        forced_hot_detail = source_category == 'hot' and any(name in title for name in HOT_REQUIRED_DETAIL_PRODUCTS)
        marker_member_already_recorded = bool(
            marker_detail and title
            and arsenal_catalog_update_recording.usd_price_from_text(price_text) is not None
            and arsenal_catalog_update_recording.run_already_recorded_product(
                run_id, product_title=title, price_text=price_text,
                # One exact family member recorded earlier in this scan is
                # already verified even when the storefront repeats it under
                # another rail. Keep its first backend category as canonical;
                # a repeated presentation must not trigger another click or a
                # second temporary category record.
                source_category='',
            )
        )
        if forced_hot_detail or family_reopen or (marker_detail and not marker_member_already_recorded):
            # Forced hot products always proceed to the detail click, including exact matches.
            # A marker still overrides the persistent catalog, but not an exact
            # family member already committed by this same scan. Reopening that
            # member cannot add evidence and can restart a settled carousel.
            already_recorded = False
            existing = None
        elif title and arsenal_catalog_update_recording.usd_price_from_text(price_text) is not None:
            already_recorded = marker_member_already_recorded or arsenal_catalog_update_recording.run_already_recorded_product(
                run_id, product_title=title, price_text=price_text, source_category=source_category)
            existing = arsenal_catalog_update_recording.find_existing_product(
                product_title=title, price_text=price_text, source_category=source_category)
            if already_recorded:
                _invalidate_last_product_detail_capture(paths)
                _resolve_bound_ledger_evidence(state, ledger_binding, 'recorded',
                                               confirmed_title=title, confirmed_price_text=price_text)
                if existing:
                    _observe_existing_product(state, existing, source_category)
                _mark_category_visited(state, source_category)
                _save_scan_state(paths, state)
                capture_now = _load_current_page_fact(paths)
                result = {'ok': True, 'status': 'existing_product_already_recorded', 'run_id': run_id,
                          'action': action, 'target_type': 'product_card', 'skipped_click': True,
                          'executed': False, 'terminal': False,
                          'recovery_hint': 'No detail click was executed. This is still the same-frame shop card; do not record or close a detail. Continue scanning visible cards or category_complete when its boundary is verified.',
                          '_openclaw_tool_result_bridge': bridge_for_capture(capture_now, state=state,
                                                                              last_action=action,
                                                                              source_category=source_category)}
                _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
                write_runner_status(paths['status'], result)
                return result
            if existing:
                _invalidate_last_product_detail_capture(paths)
                _resolve_bound_ledger_evidence(state, ledger_binding, 'existing_catalog',
                                               confirmed_title=title, confirmed_price_text=price_text)
                _observe_existing_product(state, existing, source_category)
                _mark_category_visited(state, source_category)
                _save_scan_state(paths, state)
                capture_now = _load_current_page_fact(paths)
                result = {'ok': True, 'status': 'existing_product_observed', 'run_id': run_id,
                          'action': action, 'target_type': 'product_card', 'skipped_click': True,
                          'executed': False, 'terminal': False,
                          'recovery_hint': 'No detail click was executed. This is still the same-frame shop card; do not record or close a detail. Continue scanning visible cards or category_complete when its boundary is verified.',
                          'observed_existing_product': existing,
                          '_openclaw_tool_result_bridge': bridge_for_capture(capture_now, state=state,
                                                                              last_action=action,
                                                                              source_category=source_category)}
                _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
                write_runner_status(paths['status'], result)
                return result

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
        continuable_detail = bound_detail_before_action or loading_detail_continuation
        if page_type == 'shop_page':
            # A caller that explicitly reports shop exits any retained detail
            # entry; only an actual later open may establish it again.
            _invalidate_last_product_detail_capture(paths)
        elif page_type == 'loading_page' and continuable_detail:
            # Loading neither proves a detail nor becomes its current frame.
            # It may only carry a previously executed entry into the next wait.
            _continue_detail_candidate_through_loading(paths, continuable_detail, capture)
        elif continuable_detail and page_type in {'product_detail_page', 'push_product_page', 'product_popup'}:
            # Waiting can refresh an entry that was already bound by a real
            # detail open (or the pre-shop push phase), but never create one
            # from the caller-provided page_type alone.
            detail_payload = dict(continuable_detail)
            candidate = _bind_product_detail_candidate(paths, capture, detail_payload)
            if candidate:
                uncertain_family_key = str(continuable_detail.get('_uncertain_family_key') or '').strip()
                if uncertain_family_key and traversal:
                    candidate['_uncertain_family_key'] = uncertain_family_key
                _save_last_product_detail_capture(paths, detail_payload, candidate)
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
        if active_category in TARGET_CATEGORIES and active_category not in completed_categories:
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
                        and (
                            history_result.get('executed') is True
                            or (
                                isinstance(history_result.get('store_action_result'), dict)
                                and history_result['store_action_result'].get('executed') is True
                            )
                            or (
                                isinstance(history_result.get('action_result'), dict)
                                and history_result['action_result'].get('executed') is True
                            )
                        )
                        and history_result.get('terminal') is False):
                    executed_recovery_after_rejection = True
        if rejected_completion is not None and not executed_recovery_after_rejection:
            # Re-evaluate the newest frame before choosing recovery guidance.
            # This is still the backend's private advisory ledger; it never
            # supplies category identity or replaces the model's image facts.
            _update_backend_shop_ledger(paths, state, run_id, active_category)
            current_blocker, unresolved = _backend_ledger_gate(state, active_category)
            required_action = (
                'product_card_coordinate_click_or_scroll_store'
                if current_blocker == 'backend_ledger_unresolved'
                else ('waiting' if current_blocker else 'category_complete_or_continue_scan')
            )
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
                'current_backend_ledger_status': current_blocker,
                'unresolved_backend_usd_ledger': [
                    {
                        'product_title': str(item.get('product_title') or ''),
                        'price_text': str(item.get('price_text') or ''),
                        'ocr_title_candidates': list(item.get('ocr_title_candidates') or []),
                        'purchase_count_text': str(item.get('purchase_count_text') or ''),
                        'requires_detail_reason': str(item.get('requires_detail_reason') or ''),
                    }
                    for item in unresolved
                ],
                'required_action': required_action,
                'reason': 'a rejected category completion is recoverable and cannot be promoted into a terminal scan abort',
                'recovery_hint': (
                    'The run remains active. Re-read the newest grid image and use another safe strategy. '
                    'If the category boundary is still visible and the current ledger is clear, retry '
                    'category_complete; otherwise resolve the returned current-frame card, adjust the '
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
    action_execution_confirmed = proc.returncode == 0 and _action_result_executed(action_result)
    refreshed_bound_family_detail = False
    if action == 'coordinate_click' and page_type == 'product_detail_page' and bound_detail_before_action:
        # A valid fresh capture may refresh an already-proven detail candidate
        # even when the click receipt is uncertain.  This preserves the current
        # family member for model-authored recording without claiming that the
        # requested click executed or creating new detail-entry provenance.
        candidate = _bind_product_detail_candidate(paths, capture, bound_detail_before_action)
        if candidate:
            if traversal and not action_execution_confirmed:
                observed_members = traversal.get('observed_members') if isinstance(
                    traversal.get('observed_members'), list) else []
                first_member = observed_members[0] if observed_members and isinstance(observed_members[0], dict) else {}
                uncertain_family_key = _purchase_marker_family_key(
                    family_entry_title or first_member.get('title'))
                if uncertain_family_key:
                    candidate['_uncertain_family_key'] = uncertain_family_key
            elif action_execution_confirmed:
                candidate.pop('_uncertain_family_key', None)
            _save_last_product_detail_capture(paths, bound_detail_before_action, candidate)
            refreshed_bound_family_detail = bool(traversal and candidate.get('_uncertain_family_key'))
    # A post-action screenshot cannot prove the requested UI input ran. Every
    # non-waiting action requires the worker's explicit executed=true receipt.
    if proc.returncode == 0 and action_result.get('executed') is not True:
        required_action = 'recording_product' if refreshed_bound_family_detail else 'waiting'
        recovery_hint = (
            'The click remains unconfirmed, but the returned valid frame is still bound to the already-proven family detail. Inspect the CURRENT visible member and submit its title and complete USD price with recording_product; duplicate/same-member recording remains rejected. Do not claim that the click executed.'
            if refreshed_bound_family_detail else
            'Refresh the current frame and inspect the returned tool result before retrying. Do not treat the screenshot alone as proof that the requested action executed.'
        )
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
        _save_scan_state(paths, state)
    if proc.returncode == 0 and action == 'coordinate_click' and target_type == 'product_card' and _action_result_executed(action_result):
        # Execution proves the entry click only. The returned frame remains
        # unclassified until a later action explicitly declares this exact
        # current image to be product_detail_page.
        _save_pending_product_detail_capture(paths, payload, capture)
        binding = dict(payload.get('_backend_ledger_binding') or {})
        if binding.get('requires_detail_reason') == 'purchase_count_marker':
            # The marker contract requires an actual detail open, not a new
            # catalog record. Once the executor confirms the click, release
            # the viewport gate; any USD detail is still handled by the normal
            # recording flow and can promote this row to ``recorded`` later.
            _resolve_bound_ledger_evidence(state, binding, 'detail_opened')
            _remember_verified_purchase_marker_family(
                state,
                source_category,
                str(binding.get('declared_product_title') or payload.get('product_title') or ''),
                binding,
            )
        _save_scan_state(paths, state)
    elif (proc.returncode == 0 and action == 'coordinate_click'
          and page_type == 'product_detail_page' and bound_detail_before_action
          and _is_family_navigation_control_click(payload)):
        # Only a confirmed detail-control action contributes navigation-frame
        # evidence. Closing X and other generic detail controls must not make a
        # partial family look traversed. Candidate refresh already happened
        # above and is deliberately independent from the click receipt.
        _note_family_navigation_frame(state, bound_detail_before_action)
        _note_family_navigation_frame(state, capture)
        _save_scan_state(paths, state)
    if proc.returncode == 0 and action == 'scroll_store':
        _advance_ledger_viewport_generation(state)
        _mark_successful_category_scroll(state, source_category, payload['wheel_delta'])
        _save_scan_state(paths, state)
    elif proc.returncode == 0 and action == 'coordinate_click' and target_type == 'shop_category':
        _advance_ledger_viewport_generation(state)
        required_category = _category_key(str(state.get('required_next_category') or ''))
        expected_category = required_category or source_category
        heading_rows = _ledger_category_headings(_capture_backend_ledger_frame(paths, capture))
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
                'required_action': 'coordinate_click',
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
                    f'The required category remains {TARGET_CATEGORY_LABEL_BY_KEY.get(expected_category, expected_category)}. '
                    f'The clicked base cell {entry_cell} is now disproved and every quarter of that cell is also invalid. '
                    f'Re-read the returned grid and choose a DIFFERENT base cell. Visual identity: '
                    f'{TARGET_CATEGORY_RAIL_SEMANTIC_HINT.get(expected_category, "use the target icon semantics")}. '
                    + ('If the dynamic 活动优惠 rail is absent and the image proves another central title, use category_unavailable; never bind that other category to 活动优惠. '
                       if expected_category == 'activity_offer' else '')
                    + 'Do not scroll, open products, wait, or treat this nonterminal rejection as permission to abort.'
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
            if _category_key(str(item)) in TARGET_CATEGORIES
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
    elif proc.returncode == 0 and action == 'coordinate_click' and target_type == 'product_card':
        _mark_category_visited(state, source_category)
        state['active_ledger_product'] = {
            'source_category': source_category,
            **(dict(payload.get('_backend_ledger_binding') or {})),
            'declared_product_title': str(payload.get('product_title') or ''),
            'declared_price_text': str(payload.get('price_text') or ''),
        }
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
