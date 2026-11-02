from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from plugins.arsenal import arsenal_orders, qqma_recharge_queue
from qq_agent_service.app.acl import role_members
from qq_agent_service.app.audit_logger import audit
from qq_agent_service.app.qqma_desktop_action_runtime import persist_current_capture
from plugins.arsenal.qqma_recharge_post_action import (
    POST_ACTION_STABILIZE_SECONDS,
    wait_post_action_stabilize,
    wait_pre_capture_stabilize,
)
from plugins.arsenal.qqma_recharge_runner import (
    DISPATCH_OVERRIDE_ENV,
    RUNNER_OBSERVED_STORE_COMMANDS,
    SAFE_ACTION_REQUIRED_COMMANDS,
    artifact_paths,
    validate_runner_command,
    write_runner_event,
    write_runner_status,
)


QQAGENT_ROOT = Path(__file__).resolve().parents[2]
TASK_SCHEMA_PATH = QQAGENT_ROOT / 'scripts/steam_wotb_qqma_task_schema.py'
STORE_PAGE_RUNNER_PATH = QQAGENT_ROOT / 'scripts/steam_wotb_store_page_runner.py'
PURCHASE_PLANNER_PATH = QQAGENT_ROOT / 'scripts/steam_wotb_purchase_planner.py'
GRID_OVERLAY_PATH = QQAGENT_ROOT / 'scripts/steam_wotb_grid_overlay.py'
QQMA_GRID_DEFAULT_ROWS = 16
QQMA_GRID_DEFAULT_COLS = 24
HUMAN_VERIFICATION_RUNNER_PATH = QQAGENT_ROOT / 'scripts/steam_wotb_human_verification.py'
WINDOWS_RUNNER_HOST_PATH = QQAGENT_ROOT / 'scripts/steam_wotb_windows_runner_host.py'
STEAM_WOTB_APP_ID = '444200'
RUNTIME_LOCK_PATH = QQAGENT_ROOT / 'state' / 'qqma_recharge_runtime.lock'
WINDOWS_RUNNER_HOST_IDLE_TIMEOUT_SECONDS = 900.0
WINDOWS_RUNNER_HOST_START_TIMEOUT_SECONDS = 12.0
WINDOWS_RUNNER_HOST_REQUEST_TIMEOUT_PADDING_SECONDS = 5.0
WINDOWS_RUNNER_PYTHON_LAUNCHER = "py"
WINDOWS_RUNNER_PYTHON_VERSION = "-3.13"
WINDOWS_REPO_ROOT_ENV = 'ALYX_WINDOWS_REPO_ROOT'
WINDOWS_ARTIFACT_ROOT_ENV = 'ALYX_WINDOWS_ARTIFACT_ROOT'
WINDOWS_RUNNER_REQUEST_ROOT_ENV = 'ALYX_WINDOWS_RUNNER_REQUEST_ROOT'
WINDOWS_RUNNER_BOOTSTRAP_POLL_SECONDS = 0.1


def send_private_reply(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Load the optional notification layer only when a private notice is sent."""
    from qq_agent_service.app.outbound_service import send_private_reply as outbound_send_private_reply

    return outbound_send_private_reply(*args, **kwargs)


def _load_dispatch_override(order_id: str, operator_user_id: str) -> dict[str, Any] | None:
    override_path = str(os.environ.get(DISPATCH_OVERRIDE_ENV) or '').strip()
    if not override_path:
        return None
    path = Path(override_path)
    if not path.exists():
        return None
    dispatch = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(dispatch, dict):
        raise ValueError('dispatch override must be a JSON object')
    if str(dispatch.get('source_order_id') or '').strip() != str(order_id or '').strip():
        raise ValueError('dispatch override source_order_id does not match --order-id')
    if str(dispatch.get('operator_user_id') or '').strip() != str(operator_user_id or '').strip():
        raise ValueError('dispatch override operator_user_id does not match --operator-user-id')
    return dispatch


DEFAULT_WAIT_LOGIN_READY_SECONDS = 90
LOGIN_RUNNER_MAX_ATTEMPTS = 3
POST_ACTION_CAPTURE_DELAY_SECONDS = POST_ACTION_STABILIZE_SECONDS
POST_LOGIN_READY_TIMEOUT_SECONDS = 75.0
POST_LOGIN_READY_POLL_INTERVAL_SECONDS = 2.0
MAIN_CONTROL_POST_LOGIN_CAPTURE_DELAY_SECONDS = 10.0
MAIN_CONTROL_FIRST_CAPTURE_MAX_ATTEMPTS = 3
MAIN_CONTROL_FIRST_CAPTURE_RETRY_INTERVAL_SECONDS = 2.0
AUTONOMOUS_SCAN_MAX_ACTIONS = 8
AUTONOMOUS_SCROLLS_PER_CATEGORY = 2
AUTONOMOUS_CATEGORY_PASSES = 2
GOLD_VISUAL_ANCHOR_RECOVERY_SCROLL_DELTA = 2400
NON_USD_DETAIL_RECOVERY_SCROLL_DELTA = 960
NON_USD_DETAIL_RECOVERY_EXTRA_ACTIONS = 3
PAYMENT_AUTHORIZE_REVEAL_MAX_ATTEMPTS = 3
DETAIL_PURCHASE_PAGE_SWITCH_MAX_ATTEMPTS = 5
PUSH_DETAIL_NEXT_BEFORE_RETURN_ATTEMPTS = 3
AUTONOMOUS_CATEGORY_KEYS = {
    'hot',
    'discount',
    'tank',
    'container',
}
GARAGE_PUSH_PANEL_POINT_FRACTION = (0.875, 0.385)
LUCKY_VARIANT_TARGETS = ('幸运V级', '幸运VI级', '幸运VII级', '幸运VIII级')
TERMINAL_OUT_OF_STOCK_STATUS = 'product_out_of_stock'
TERMINAL_PURCHASE_COMPLETED_STATUS = 'purchase_completed'
TERMINAL_AUTHORIZATION_CLICK_SKIPPED_STATUS = 'authorization_click_skipped_no_purchase'
LOGIN_HUMAN_VERIFICATION_REQUIRED_STATUS = 'login_human_verification_required'
QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE = 'waiting_for_judgment'


def _page_type_value(payload: dict[str, Any] | None, default: str = 'unknown') -> str:
    if not isinstance(payload, dict):
        return default
    page_type = str(payload.get('page_type') or '').strip()
    return page_type or default


def _normalize_page_type_owner(payload: dict[str, Any] | None, default: str = 'unknown') -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    normalized = dict(payload)
    page_type = _page_type_value(normalized, default=default)
    normalized['page_type'] = page_type
    normalized.pop('screen_id', None)
    return normalized


def _qqma_visible_page_type(page_type: Any) -> str:
    normalized = str(page_type or '').strip()
    if normalized in {'', 'unknown'}:
        return QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE
    return normalized


def _main_control_capture_for_qqma(capture: dict[str, Any] | None) -> dict[str, Any]:
    normalized = _normalize_page_type_owner(capture)
    if not normalized:
        return {}
    if _page_type_value(normalized, default='') == 'login_page':
        normalized['page_type_owner'] = 'runner_logout_terminal_gate'
        return normalized
    normalized['page_type'] = QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE
    normalized['page_type_owner'] = 'qqma'
    normalized.pop('screen_inference', None)
    normalized.pop('page_type_inference', None)
    return normalized


def _load_task_schema():
    spec = importlib.util.spec_from_file_location('steam_wotb_qqma_task_schema', TASK_SCHEMA_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError('task schema script not found')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_store_page_runner():
    spec = importlib.util.spec_from_file_location('steam_wotb_store_page_runner_for_qqma_login_worker', STORE_PAGE_RUNNER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError('store page runner script not found')
    script_dir = str(STORE_PAGE_RUNNER_PATH.parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _infer_store_runner_page_type(runner: Any, metadata: dict[str, Any], *, target_product_name: str = '') -> dict[str, Any]:
    metadata = _normalize_page_type_owner(metadata)
    try:
        enriched = runner.enrich_metadata_with_ocr(metadata, target_product_name=target_product_name)
    except TypeError:
        enriched = runner.enrich_metadata_with_ocr(metadata)
    infer = getattr(runner, 'infer_page_type', None)
    if not callable(infer):
        raise AttributeError('store page runner missing infer_page_type')
    return _normalize_page_type_owner(infer(enriched))


def _load_purchase_planner():
    spec = importlib.util.spec_from_file_location('steam_wotb_purchase_planner_for_qqma_login_worker', PURCHASE_PLANNER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError('purchase planner script not found')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_grid_overlay():
    spec = importlib.util.spec_from_file_location('steam_wotb_grid_overlay_for_qqma_login_worker', GRID_OVERLAY_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError('grid overlay script not found')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _artifact_paths(task_id: str) -> dict[str, Path]:
    return artifact_paths(task_id)


def _event_payload(
    dispatch: dict[str, Any],
    *,
    phase: str,
    screen_class: str,
    status: str,
    recommended_actions: list[str] | None = None,
    risk: str = 'low',
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        'schema_version': 'qqma_runner_event_v1',
        'task_id': str(dispatch.get('task_id') or ''),
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'phase': phase,
        'screen_class': screen_class,
        'status': status,
        'recommended_actions': list(recommended_actions or []),
        'risk': risk,
        'checked_at': datetime.now(timezone.utc).isoformat(),
        'qqma_runner_control': dispatch.get('qqma_runner_control') if isinstance(dispatch.get('qqma_runner_control'), dict) else {},
    }
    if extra:
        payload.update(extra)
    return payload


class _QQMARechargeRuntimeLock:
    def __enter__(self):
        RUNTIME_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        self._fh = RUNTIME_LOCK_PATH.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


def _powershell_bin() -> str:
    for candidate in (
        '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',
        'powershell.exe',
        'powershell',
    ):
        if Path(candidate).exists() or shutil.which(candidate):
            return candidate
    raise RuntimeError('PowerShell not found for Windows WOTB automation')


def _windows_runner_host_disabled() -> bool:
    return str(os.environ.get('QQMA_WINDOWS_RUNNER_HOST_DISABLE') or '').strip().lower() in {'1', 'true', 'yes', 'on'}


def _runner_host_session_dir(paths: dict[str, Path]) -> Path:
    path = paths.get('runner_host_dir')
    if isinstance(path, Path):
        return path
    task_root = paths.get('task_root')
    if isinstance(task_root, Path):
        return task_root / 'windows_runner_host'
    flow_state = paths.get('flow_state') or Path('.')
    return flow_state.parent / 'windows_runner_host'


def _runner_host_paths(paths: dict[str, Path]) -> dict[str, Path]:
    root = _runner_host_session_dir(paths)
    return {
        'dir': root,
        'request': paths.get('runner_host_request') or root / 'request.json',
        'response': paths.get('runner_host_response') or root / 'response.json',
        'status': paths.get('runner_host_status') or root / 'status.json',
        'stdout': paths.get('runner_host_stdout') or root / 'stdout.log',
        'stderr': paths.get('runner_host_stderr') or root / 'stderr.log',
    }


def _host_status_payload(host_paths: dict[str, Path]) -> dict[str, Any]:
    path = host_paths['status']
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _runner_host_is_ready(host_paths: dict[str, Path], *, max_age_seconds: float = 10.0) -> bool:
    status = _host_status_payload(host_paths)
    if str(status.get('state') or '').strip() != 'ready':
        return False
    try:
        age_seconds = max(0.0, time.time() - host_paths['status'].stat().st_mtime)
    except FileNotFoundError:
        return False
    return age_seconds <= max_age_seconds


def _request_windows_process_start(
    *, kind: str, arguments: list[str], working_directory: str, stdout_path: Path, stderr_path: Path,
    stdin_text: str = '', timeout_seconds: float,
) -> dict[str, Any]:
    root_text = str(os.environ.get(WINDOWS_RUNNER_REQUEST_ROOT_ENV) or '').strip()
    if not root_text:
        raise RuntimeError(f'{WINDOWS_RUNNER_REQUEST_ROOT_ENV} is not configured')
    request_root = Path(root_text)
    request_root.mkdir(parents=True, exist_ok=True)
    request_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    request_path = request_root / f'{request_id}.request.json'
    response_path = request_root / f'{request_id}.response.json'
    request_payload = {
        'schema_version': 1,
        'request_id': request_id,
        'kind': str(kind),
        'executable': WINDOWS_RUNNER_PYTHON_LAUNCHER,
        'arguments': [str(item) for item in arguments],
        'working_directory': str(working_directory),
        'stdout_path': _windows_path(stdout_path),
        'stderr_path': _windows_path(stderr_path),
        'stdin_text': str(stdin_text),
        'created_at': datetime.now(timezone.utc).isoformat(),
    }
    temporary = request_path.with_suffix('.tmp')
    temporary.write_text(json.dumps(request_payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    temporary.replace(request_path)
    deadline = time.monotonic() + max(1.0, float(timeout_seconds))
    while time.monotonic() < deadline:
        if response_path.exists():
            response = json.loads(response_path.read_text(encoding='utf-8'))
            if isinstance(response, dict) and str(response.get('request_id') or '') == request_id:
                return response
        time.sleep(WINDOWS_RUNNER_BOOTSTRAP_POLL_SECONDS)
    raise TimeoutError(f'windows runner broker timed out for {kind}: {request_id}')


def _start_windows_runner_host(paths: dict[str, Path]) -> None:
    if _windows_runner_host_disabled():
        raise RuntimeError('windows runner host disabled')
    host_paths = _runner_host_paths(paths)
    if _runner_host_is_ready(host_paths):
        return
    host_paths['dir'].mkdir(parents=True, exist_ok=True)
    for key in ('request', 'response'):
        try:
            host_paths[key].unlink()
        except FileNotFoundError:
            pass
    cwd = _windows_path(QQAGENT_ROOT)
    host_script = _windows_path(WINDOWS_RUNNER_HOST_PATH)
    session_root = _windows_path(host_paths['dir'])
    request_root = str(os.environ.get(WINDOWS_RUNNER_REQUEST_ROOT_ENV) or '').strip()
    if request_root:
        response = _request_windows_process_start(
            kind='runner_host',
            arguments=[WINDOWS_RUNNER_PYTHON_VERSION, host_script, '--session-root', session_root,
                       '--idle-timeout-seconds', str(WINDOWS_RUNNER_HOST_IDLE_TIMEOUT_SECONDS)],
            working_directory=cwd,
            stdout_path=host_paths['stdout'], stderr_path=host_paths['stderr'],
            timeout_seconds=WINDOWS_RUNNER_HOST_START_TIMEOUT_SECONDS,
        )
        if not response.get('ok'):
            raise RuntimeError(f'failed to start windows runner host: {response.get("error") or "broker_rejected"}')
    else:
        command_text = (
            f'Set-Location -LiteralPath {_ps_quote(cwd)}; '
            f'$p = Start-Process -FilePath {_ps_quote(WINDOWS_RUNNER_PYTHON_LAUNCHER)} '
            f'-ArgumentList @({_ps_quote(WINDOWS_RUNNER_PYTHON_VERSION)}, {_ps_quote(host_script)}, "--session-root", {_ps_quote(session_root)}, "--idle-timeout-seconds", "{WINDOWS_RUNNER_HOST_IDLE_TIMEOUT_SECONDS}") '
            f'-WorkingDirectory {_ps_quote(cwd)} -WindowStyle Hidden -PassThru; '
            'Write-Output $p.Id; '
            'exit 0'
        )
        host_paths['stdout'].parent.mkdir(parents=True, exist_ok=True)
        with host_paths['stdout'].open('a', encoding='utf-8') as stdout_fh, host_paths['stderr'].open('a', encoding='utf-8') as stderr_fh:
            result = subprocess.run(
                [_powershell_bin(), '-NoProfile', '-Command', command_text],
                stdout=stdout_fh, stderr=stderr_fh, text=True, encoding='utf-8', errors='replace', timeout=15,
            )
        if result.returncode != 0:
            raise RuntimeError(f'failed to start windows runner host: returncode={result.returncode}')
    deadline = time.monotonic() + WINDOWS_RUNNER_HOST_START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _runner_host_is_ready(host_paths, max_age_seconds=30.0):
            return
        time.sleep(0.2)
    raise RuntimeError(f'windows runner host did not become ready: {_host_status_payload(host_paths) or "no_status"}')


def _call_windows_runner_host(paths: dict[str, Path], op: str, payload: dict[str, Any], *, timeout_seconds: float) -> dict[str, Any]:
    _start_windows_runner_host(paths)
    host_paths = _runner_host_paths(paths)
    request_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    request = {
        'request_id': request_id,
        'op': op,
        'payload': payload,
        'requested_at': datetime.now(timezone.utc).isoformat(),
    }
    try:
        host_paths['response'].unlink()
    except FileNotFoundError:
        pass
    host_paths['request'].write_text(json.dumps(request, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if host_paths['response'].exists():
            try:
                response = json.loads(host_paths['response'].read_text(encoding='utf-8'))
            except Exception:
                response = {}
            if isinstance(response, dict) and str(response.get('request_id') or '').strip() == request_id:
                return response
        if not _runner_host_is_ready(host_paths, max_age_seconds=max(30.0, timeout_seconds + WINDOWS_RUNNER_HOST_REQUEST_TIMEOUT_PADDING_SECONDS)):
            raise RuntimeError(f'windows runner host became unavailable during {op}: {_host_status_payload(host_paths) or "no_status"}')
        time.sleep(0.1)
    raise TimeoutError(f'windows runner host timed out during {op}: {_host_status_payload(host_paths) or "no_status"}')


def _taskkill_bin() -> str | None:
    for candidate in ('/mnt/c/Windows/System32/taskkill.exe', 'taskkill.exe'):
        if Path(candidate).exists() or shutil.which(candidate):
            return candidate
    return None


def _stop_existing_wotb() -> list[dict[str, Any]]:
    taskkill = _taskkill_bin()
    if not taskkill:
        return []
    warnings: list[dict[str, Any]] = []
    for image_name in ('wotblitz.exe', 'WorldOfTanksBlitz.exe'):
        try:
            subprocess.run(
                [taskkill, '/IM', image_name, '/F'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            warnings.append({
                'phase': 'prelaunch_taskkill_timeout',
                'image_name': image_name,
                'error_type': exc.__class__.__name__,
                'error': str(exc),
            })
        except OSError as exc:
            warnings.append({
                'phase': 'prelaunch_taskkill_exec_error',
                'taskkill': taskkill,
                'image_name': image_name,
                'error_type': exc.__class__.__name__,
                'errno': getattr(exc, 'errno', None),
                'error': str(exc),
            })
            break
    return warnings


def _configured_windows_path(path: Path | str) -> str:
    """Project Docker repository/artifact paths onto the configured Windows roots."""
    value = str(path).replace('\\', '/')
    mappings = (
        (str(QQAGENT_ROOT / 'artifacts').replace('\\', '/'), str(os.environ.get(WINDOWS_ARTIFACT_ROOT_ENV) or '').strip()),
        (str(QQAGENT_ROOT).replace('\\', '/'), str(os.environ.get(WINDOWS_REPO_ROOT_ENV) or '').strip()),
    )
    for source, target in mappings:
        if not target or (value != source and not value.startswith(source.rstrip('/') + '/')):
            continue
        suffix = value[len(source):].lstrip('/')
        return str(Path(target) / Path(suffix)) if suffix else str(Path(target))
    return ''


def _windows_path(path: Path) -> str:
    configured = _configured_windows_path(path)
    if configured:
        return configured
    try:
        result = subprocess.run(
            ['wslpath', '-w', str(path)],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except Exception:
        pass
    return str(path)


def _local_artifact_path(value: str) -> Path | None:
    text = str(value or '').strip().replace('\\', '/')
    if not text:
        return None
    windows_artifact_root = str(os.environ.get(WINDOWS_ARTIFACT_ROOT_ENV) or '').strip().replace('\\', '/')
    local_artifact_root = str(QQAGENT_ROOT / 'artifacts').replace('\\', '/')
    if windows_artifact_root and (text == windows_artifact_root or text.startswith(windows_artifact_root.rstrip('/') + '/')):
        suffix = text[len(windows_artifact_root):].lstrip('/')
        text = str(Path(local_artifact_root) / Path(suffix)).replace('\\', '/') if suffix else local_artifact_root
    drive_match = re.match(r'^([A-Za-z]):/(.+)$', text)
    if drive_match and os.name != 'nt':
        text = f'/mnt/{drive_match.group(1).lower()}/{drive_match.group(2)}'
    stripped = text.lstrip('/')
    if stripped.startswith('wsl.localhost/') or stripped.startswith('wsl$/'):
        while '//' in stripped:
            stripped = stripped.replace('//', '/')
        text = '//' + stripped
    for prefix in ('//wsl.localhost/ReflexSAM-Ubuntu-24.04/', '//wsl$/ReflexSAM-Ubuntu-24.04/'):
        if text.startswith(prefix):
            text = '/' + text[len(prefix):]
            break
    path = Path(text)
    return path if path.is_absolute() else QQAGENT_ROOT / path


def _normalize_local_artifact_paths(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(payload) if isinstance(payload, dict) else {}
    for key in ('image_path', 'screenshot_path', 'metadata_path'):
        value = normalized.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        local_path = _local_artifact_path(value)
        if not local_path:
            continue
        local_value = str(local_path)
        if local_value == value:
            continue
        normalized.setdefault(f'windows_{key}', value)
        normalized[key] = local_value
    return normalized


def _top_left_close_x_point(image_path: str) -> list[int] | None:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return None
    try:
        from PIL import Image

        image = Image.open(path).convert('RGB')
        width, height = image.size
        crop_left = 0
        crop_top = min(height - 1, max(0, round(height * 0.07)))
        crop_right = min(width, max(round(width * 0.18), 220))
        crop_bottom = min(height, max(crop_top + 80, round(height * 0.22)))
        crop = image.crop((crop_left, crop_top, crop_right, crop_bottom))
        pixels = crop.load()
        bright: set[tuple[int, int]] = set()
        for y in range(crop.height):
            for x in range(crop.width):
                red, green, blue = pixels[x, y]
                if red >= 210 and green >= 210 and blue >= 210 and max(red, green, blue) - min(red, green, blue) <= 35:
                    bright.add((x, y))
        if len(bright) < 25:
            return None
        best_point: list[int] | None = None
        best_score = 0
        remaining = set(bright)
        while remaining:
            seed = remaining.pop()
            stack = [seed]
            component = [seed]
            touches_edge = (
                seed[0] <= 1 or seed[1] <= 1 or seed[0] >= crop.width - 2 or seed[1] >= crop.height - 2
            )
            while stack:
                point_x, point_y = stack.pop()
                for delta_x in (-1, 0, 1):
                    for delta_y in (-1, 0, 1):
                        if delta_x == 0 and delta_y == 0:
                            continue
                        neighbor = (point_x + delta_x, point_y + delta_y)
                        if neighbor not in remaining:
                            continue
                        remaining.remove(neighbor)
                        stack.append(neighbor)
                        component.append(neighbor)
                        if (
                            neighbor[0] <= 1
                            or neighbor[1] <= 1
                            or neighbor[0] >= crop.width - 2
                            or neighbor[1] >= crop.height - 2
                        ):
                            touches_edge = True
            if touches_edge or len(component) < 24:
                continue
            xs = [point[0] for point in component]
            ys = [point[1] for point in component]
            min_x = min(xs)
            max_x = max(xs)
            min_y = min(ys)
            max_y = max(ys)
            width_px = max_x - min_x + 1
            height_px = max_y - min_y + 1
            if width_px < 10 or height_px < 10 or width_px > 50 or height_px > 50:
                continue
            center_x = round((min_x + max_x) / 2)
            center_y = round((min_y + max_y) / 2)
            diag_radius = min(20, max(6, min(width_px, height_px) // 2 + 4))
            component_points = set(component)
            diag_a = 0
            diag_b = 0
            for offset in range(-diag_radius, diag_radius + 1):
                if (center_x + offset, center_y + offset) in component_points:
                    diag_a += 1
                if (center_x + offset, center_y - offset) in component_points:
                    diag_b += 1
            score = min(diag_a, diag_b)
            if score >= 8 and score > best_score:
                best_score = score
                best_point = [center_x + crop_left, center_y + crop_top]
        return best_point
    except Exception:
        return None


def _has_top_left_close_x(image_path: str) -> bool:
    return _top_left_close_x_point(image_path) is not None


def _looks_like_wotb_login_page(image_path: str) -> bool:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return False
    try:
        from PIL import Image

        image = Image.open(path).convert('RGB')
        width, height = image.size
        input_crop = image.crop((round(width * 0.30), round(height * 0.38), round(width * 0.70), round(height * 0.57)))
        button_crop = image.crop((round(width * 0.30), round(height * 0.55), round(width * 0.70), round(height * 0.67)))
        dark_inputs = 0
        green_button = 0
        for red, green, blue in input_crop.getdata():
            if red < 90 and green < 90 and blue < 90:
                dark_inputs += 1
        for red, green, blue in button_crop.getdata():
            if green > 120 and red < 80 and blue < 80:
                green_button += 1
        return dark_inputs > input_crop.width * input_crop.height * 0.20 and green_button > button_crop.width * button_crop.height * 0.12
    except Exception:
        return False


def _looks_like_wotb_logged_out_start_page(image_path: str) -> bool:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return False
    try:
        from PIL import Image

        image = Image.open(path).convert('RGB')
        width, height = image.size
        play_crop = image.crop((round(width * 0.30), round(height * 0.66), round(width * 0.70), round(height * 0.79)))
        login_crop = image.crop((round(width * 0.30), round(height * 0.80), round(width * 0.70), round(height * 0.91)))
        green_button = 0
        muted_login_button = 0
        for red, green, blue in play_crop.getdata():
            if green >= 115 and red <= 80 and blue <= 90:
                green_button += 1
        for red, green, blue in login_crop.getdata():
            if (
                45 <= red <= 135
                and 45 <= green <= 135
                and 45 <= blue <= 135
                and max(red, green, blue) - min(red, green, blue) <= 35
            ):
                muted_login_button += 1
        return (
            green_button > play_crop.width * play_crop.height * 0.18
            and muted_login_button > login_crop.width * login_crop.height * 0.12
        )
    except Exception:
        return False


def _looks_like_wotb_human_verification_page(image_path: str) -> bool:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return False
    try:
        from PIL import Image

        image = Image.open(path).convert('RGB')
        width, height = image.size
        prompt_crop = image.crop((round(width * 0.04), round(height * 0.36), round(width * 0.46), round(height * 0.58)))
        captcha_crop = image.crop((round(width * 0.58), round(height * 0.38), round(width * 0.78), round(height * 0.52)))
        input_crop = image.crop((round(width * 0.76), round(height * 0.38), round(width * 0.98), round(height * 0.52)))
        button_crop = image.crop((round(width * 0.58), round(height * 0.50), round(width * 0.98), round(height * 0.66)))
        prompt_bright = 0
        captcha_light = 0
        dark_input = 0
        green_button = 0
        for red, green, blue in prompt_crop.getdata():
            if red >= 180 and green >= 180 and blue >= 180 and max(red, green, blue) - min(red, green, blue) <= 45:
                prompt_bright += 1
        for red, green, blue in captcha_crop.getdata():
            if red >= 170 and green >= 170 and blue >= 170:
                captcha_light += 1
        for red, green, blue in input_crop.getdata():
            if red <= 65 and green <= 65 and blue <= 65:
                dark_input += 1
        for red, green, blue in button_crop.getdata():
            if green >= 105 and red <= 85 and blue <= 95 and green > red + 35:
                green_button += 1
        return (
            prompt_bright > prompt_crop.width * prompt_crop.height * 0.01
            and captcha_light > captcha_crop.width * captcha_crop.height * 0.10
            and dark_input > input_crop.width * input_crop.height * 0.18
            and green_button > button_crop.width * button_crop.height * 0.18
        )
    except Exception:
        return False


def _steam_authorize_button_visible_in_image(image_path: str) -> bool:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return False
    try:
        from PIL import Image

        image = Image.open(path).convert('RGB')
    except Exception:
        return False
    width, height = image.size
    crop = image.crop((round(width * 0.62), round(height * 0.70), round(width * 0.97), round(height * 0.96)))
    green_pixels = []
    for y in range(crop.height):
        for x in range(crop.width):
            red, green, blue = crop.getpixel((x, y))
            if green >= 96 and red >= 70 and blue <= 95 and green > red + 10 and green > blue + 20:
                green_pixels.append((x, y))
    if len(green_pixels) < 1200:
        return False
    xs = [point[0] for point in green_pixels]
    ys = [point[1] for point in green_pixels]
    width_span = max(xs) - min(xs) + 1
    height_span = max(ys) - min(ys) + 1
    return width_span >= round(crop.width * 0.28) and height_span >= round(crop.height * 0.08) and width_span >= height_span * 2


def _steam_authorize_button_text_visible_in_metadata(metadata: dict[str, Any]) -> bool:
    words = metadata.get('ocr_words') if isinstance(metadata.get('ocr_words'), list) else []
    image_path = str(metadata.get('image_path') or metadata.get('screenshot_path') or '')
    size = _image_size(image_path)
    width, height = size if size else (0, 0)
    tokens = {'授权', 'authorize', 'authorise', '同意', '继续'}
    for word in words:
        if not isinstance(word, dict):
            continue
        token = str(word.get('text') or '').strip().lower()
        if token not in tokens:
            continue
        left = int(word.get('left') or 0)
        top = int(word.get('top') or 0)
        if width and left < round(width * 0.55):
            continue
        if height and top < round(height * 0.80):
            continue
        return True
    return False


def _steam_authorize_button_visible(metadata: dict[str, Any]) -> bool:
    image_path = str(metadata.get('image_path') or metadata.get('screenshot_path') or '')
    color_and_structure_visible = _steam_authorize_button_visible_in_image(image_path)
    if not color_and_structure_visible:
        return False
    words = metadata.get('ocr_words') if isinstance(metadata.get('ocr_words'), list) else []
    if words:
        return _steam_authorize_button_text_visible_in_metadata(metadata)
    return True

def _post_login_observation_is_human_verification_page(report: dict[str, Any]) -> bool:
    capture = _post_login_observation_capture(report)
    screenshot_path = str(capture.get('screenshot_path') or '').strip()
    if not screenshot_path:
        return False
    return _looks_like_wotb_human_verification_page(screenshot_path)


def _human_verification_default_points(image_path: str) -> dict[str, list[int]]:
    path = _local_artifact_path(image_path)
    try:
        from PIL import Image

        width, height = Image.open(path).size if path and path.exists() else (1280, 960)
    except Exception:
        width, height = (1280, 960)
    return {
        'captcha_input_point': [round(width * 0.88), round(height * 0.45)],
        'confirm_button_point': [round(width * 0.78), round(height * 0.55)],
    }


def _top_right_shop_cart_point(image_path: str) -> list[int] | None:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return None
    try:
        from PIL import Image

        image = Image.open(path).convert('RGB')
        width, height = image.size
        left = round(width * 0.92)
        right = round(width * 0.99)
        top = 0
        bottom = round(height * 0.12)
        crop = image.crop((left, top, right, bottom))
        red_badge_pixels: list[tuple[int, int]] = []
        for y in range(crop.height):
            for x in range(crop.width):
                red, green, blue = crop.getpixel((x, y))
                if red > 180 and green < 95 and blue < 95:
                    red_badge_pixels.append((left + x, top + y))
        if len(red_badge_pixels) >= 150:
            avg_x = round(sum(x for x, _ in red_badge_pixels) / len(red_badge_pixels))
            avg_y = round(sum(y for _, y in red_badge_pixels) / len(red_badge_pixels))
            return [max(left, avg_x - round(width * 0.02)), min(bottom, avg_y + round(height * 0.012))]
    except Exception:
        return None
    return None


def _has_top_right_shop_cart(image_path: str) -> bool:
    return _top_right_shop_cart_point(image_path) is not None


def _image_size(image_path: str) -> tuple[int, int] | None:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return None
    try:
        from PIL import Image

        with Image.open(path) as image:
            return int(image.width), int(image.height)
    except Exception:
        return None


def _top_left_close_point(image_path: str) -> list[int]:
    detected = _top_left_close_x_point(image_path)
    if detected:
        return detected
    width, height = _image_size(image_path) or (1280, 960)
    return [round(width * 0.045), round(height * 0.09)]


def _center_green_confirm_popup_point(image_path: str) -> list[int] | None:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return None
    try:
        from PIL import Image

        image = Image.open(path).convert('RGB')
    except Exception:
        return None
    width, height = image.size
    left = round(width * 0.20)
    right = round(width * 0.80)
    top = round(height * 0.52)
    bottom = round(height * 0.88)
    crop = image.crop((left, top, right, bottom))
    if crop.width <= 0 or crop.height <= 0:
        return None

    mask = [
        [
            red <= 120 and blue <= 105 and green >= 110 and green >= red + 25 and green >= blue + 25
            for red, green, blue in (crop.getpixel((x, y)) for x in range(crop.width))
        ]
        for y in range(crop.height)
    ]
    visited = [[False] * crop.width for _ in range(crop.height)]
    min_area = max(1200, round(width * height * 0.002))
    best_point: list[int] | None = None
    best_area = 0

    for start_y in range(crop.height):
        for start_x in range(crop.width):
            if not mask[start_y][start_x] or visited[start_y][start_x]:
                continue
            stack = [(start_x, start_y)]
            visited[start_y][start_x] = True
            area = 0
            min_x = max_x = start_x
            min_y = max_y = start_y
            while stack:
                x, y = stack.pop()
                area += 1
                if x < min_x:
                    min_x = x
                elif x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                elif y > max_y:
                    max_y = y
                for next_x, next_y in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                    if 0 <= next_x < crop.width and 0 <= next_y < crop.height and mask[next_y][next_x] and not visited[next_y][next_x]:
                        visited[next_y][next_x] = True
                        stack.append((next_x, next_y))

            box_width = max_x - min_x + 1
            box_height = max_y - min_y + 1
            fill_ratio = area / max(1, box_width * box_height)
            center_x = left + round((min_x + max_x) / 2)
            center_y = top + round((min_y + max_y) / 2)
            if area < min_area:
                continue
            if not (round(width * 0.10) <= box_width <= round(width * 0.32)):
                continue
            if not (round(height * 0.03) <= box_height <= round(height * 0.14)):
                continue
            if fill_ratio < 0.60:
                continue
            if not (round(width * 0.32) <= center_x <= round(width * 0.68)):
                continue
            if not (round(height * 0.58) <= center_y <= round(height * 0.86)):
                continue
            if area > best_area:
                best_area = area
                best_point = [center_x, center_y]
    return best_point


def _news_popup_green_cta_point(image_path: str) -> list[int] | None:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return None
    try:
        runner = _load_store_page_runner()
        point = runner.news_popup_green_cta_point(str(path))
    except Exception:
        return None
    if isinstance(point, (list, tuple)) and len(point) >= 2:
        return [int(point[0]), int(point[1])]
    return None


def _garage_right_push_panel_point(image_path: str) -> list[int] | None:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return None
    try:
        from PIL import Image

        width, height = Image.open(path).size
    except Exception:
        return None
    return [
        round(width * GARAGE_PUSH_PANEL_POINT_FRACTION[0]),
        round(height * GARAGE_PUSH_PANEL_POINT_FRACTION[1]),
    ]


def _cmd_quote(value: str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _resolve_credentials(order: dict[str, Any]) -> tuple[str, str]:
    acct = order.get('wotb_account') if isinstance(order.get('wotb_account'), dict) else {}
    passwords = acct.get('account_passwords') if isinstance(acct.get('account_passwords'), dict) else {}
    username = str(acct.get('login_account') or passwords.get('login_account') or '').strip()
    ciphertext = str(passwords.get('password_ciphertext') or '').strip()
    if not username:
        raise RuntimeError('missing login account')
    if not ciphertext:
        raise RuntimeError('missing password ciphertext')
    password = arsenal_orders.decrypt_secret(ciphertext)
    if not password:
        raise RuntimeError('decrypted password is empty')
    return username, password


def _master_user_ids() -> list[str]:
    ids = [str(uid).strip() for uid in (role_members('system_master') or ['534612161']) if str(uid).strip()]
    return ids or ['534612161']


def _notify_masters(text: str, *, order_id: str, source: str) -> list[dict[str, Any]]:
    sent = []
    for uid in _master_user_ids():
        sent.append(send_private_reply(uid, text, source=source, context={'order_id': str(order_id or '')}))
    return sent


def _notify_order_user(order: dict[str, Any], text: str, *, source: str) -> dict[str, Any]:
    user_id = str(order.get('user_id') or '').strip()
    if not user_id:
        return {'ok': False, 'reason': 'missing_user_id'}
    return send_private_reply(user_id, text, source=source, context={'order_id': str(order.get('order_id') or '')})


def _credential_retry_prompt(order: dict[str, Any], status: dict[str, Any]) -> str:
    acct = order.get('wotb_account') if isinstance(order.get('wotb_account'), dict) else {}
    attempts = len(list(status.get('login_attempts') or []))
    return (
        f"你的铁血军火库订单登录失败了喵：{order.get('order_id')}\n"
        f"Alyx 已让 runner 连续尝试 {attempts or LOGIN_RUNNER_MAX_ATTEMPTS} 次，还是没有登录成功。\n"
        "请重新确认并发送登录邮箱和密码，Alyx 会重新接上流程：\n"
        "第一行：登录邮箱\n"
        "第二行：登录密码\n"
        "也可以单行发送：登录邮箱后面直接接密码；邮箱 .com 后面的内容会作为密码。\n\n"
        f"当前服务器：{str(acct.get('server') or arsenal_orders.DEFAULT_RECHARGE_SERVER).upper()}\n"
        "如需切换服务器，回复 3 或“切换服务器”。"
    )


def _login_failure_notice_marker(paths: dict[str, Path]) -> Path:
    return paths['status'].with_name(paths['status'].stem.replace('_runner_status', '') + '_login_failure_notified.json')


def _return_order_to_credential_collection_after_login_failure(
    order: dict[str, Any],
    status: dict[str, Any],
    paths: dict[str, Path],
) -> dict[str, Any]:
    user_id = str(order.get('user_id') or '').strip()
    order_id = str(order.get('order_id') or status.get('source_order_id') or '').strip()
    release_result: dict[str, Any] | None = None
    if order_id:
        try:
            release_result = arsenal_orders.return_order_to_credential_collection(
                order_id,
                'qqma_recharge_login_worker',
                note='login failed after runner retries; requesting refreshed credentials',
            )
        except Exception as exc:
            release_result = {'released': False, 'reason': f'{exc.__class__.__name__}: {exc}'}
    marker = _login_failure_notice_marker(paths)
    credential_owner = str((order.get('credential_resolution') or {}).get('owner') or '')
    if order.get('suppress_login_failure_user_notification') is True or credential_owner == 'validation_runtime_encrypted':
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({
            'order_id': order_id,
            'user_id': user_id,
            'status': 'login_failed_credentials_requested',
            'attempts': len(list(status.get('login_attempts') or [])),
            'notified_at': datetime.now(timezone.utc).isoformat(),
            'suppressed': True,
            'suppression_reason': 'validation_runtime_encrypted',
            'order_release': release_result,
        }, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        return {
            'success': True,
            'suppressed': True,
            'reason': 'validation_runtime_encrypted',
            'marker_path': str(marker),
            'order_release': release_result,
        }
    if user_id and order_id:
        arsenal_orders.set_session(user_id, {'step': 'collect_credentials', 'order_id': order_id})
    if marker.exists():
        return {'success': True, 'deduped': True, 'marker_path': str(marker), 'order_release': release_result}
    sent = _notify_order_user(order, _credential_retry_prompt(order, status), source='qqma_recharge_login_failed')
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({
        'order_id': order_id,
        'user_id': user_id,
        'status': 'login_failed_credentials_requested',
        'attempts': len(list(status.get('login_attempts') or [])),
        'notified_at': datetime.now(timezone.utc).isoformat(),
        'send_result': sent,
        'order_release': release_result,
    }, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    result = dict(sent) if isinstance(sent, dict) else {'success': bool(sent)}
    result['order_release'] = release_result
    return result


def _agent_point_arg(agent_decision: dict[str, Any], *names: str) -> str:
    value: Any = None
    for name in names:
        if name in agent_decision:
            value = agent_decision.get(name)
            break
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise RuntimeError(f'agent_decision requires one of {names} as [x, y]')
    try:
        return f'{int(round(float(value[0])))},{int(round(float(value[1])))}'
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f'agent_decision point must be numeric for {names}') from exc


def _run_windows_login(
    *,
    username: str,
    password: str,
    target_server: str = '',
    timing_path: Path,
    wait_launch_seconds: int,
    agent_review_path: Path | None = None,
    launch_game: bool = True,
) -> subprocess.CompletedProcess[str]:
    cwd = _windows_path(QQAGENT_ROOT)
    timing = _windows_path(timing_path)
    prelaunch_warnings: list[dict[str, Any]] = []
    if str(os.environ.get(WINDOWS_RUNNER_REQUEST_ROOT_ENV) or '').strip():
        if launch_game:
            launch = _request_windows_process_start(
                kind='steam_launch', arguments=[f'steam://rungameid/{STEAM_WOTB_APP_ID}'],
                working_directory=cwd, stdout_path=timing_path.with_suffix('.launch.stdout.log'),
                stderr_path=timing_path.with_suffix('.launch.stderr.log'), timeout_seconds=15,
            )
            if not launch.get('ok'):
                raise RuntimeError(f'windows runner broker failed to launch WOTB: {launch.get("error") or "broker_rejected"}')
        arguments = [
            WINDOWS_RUNNER_PYTHON_VERSION, _windows_path(QQAGENT_ROOT / 'scripts' / 'steam_wotb_login_once.py'),
            '--window-title-keyword', 'Blitz', '--timing-output', timing,
            '--wait-login-ready-timeout', str(max(1, int(wait_launch_seconds))), '--wait-login-exit-timeout', '45',
        ]
        if str(target_server or '').strip():
            arguments.extend(['--target-server', str(target_server).strip().lower()])
        if agent_review_path:
            arguments.extend(['--agent-review-output', _windows_path(agent_review_path)])
        response = _request_windows_process_start(
            kind='login', arguments=arguments, working_directory=cwd,
            stdout_path=timing_path.with_suffix('.stdout.log'), stderr_path=timing_path.with_suffix('.stderr.log'),
            stdin_text=f'{username}\n{password}\n', timeout_seconds=max(90, int(wait_launch_seconds) + 75),
        )
        result = subprocess.CompletedProcess(
            args=[WINDOWS_RUNNER_PYTHON_LAUNCHER, *arguments], returncode=int(response.get('returncode') or 0),
            stdout=str(response.get('stdout') or ''), stderr=str(response.get('stderr') or ''),
        )
        setattr(result, 'prelaunch_warnings', prelaunch_warnings)
        return result
    if launch_game:
        prelaunch_warnings = _stop_existing_wotb()
        time.sleep(2)
        subprocess.run(
            [
                _powershell_bin(),
                '-NoProfile',
                '-Command',
                f'Start-Process {_ps_quote(f"steam://rungameid/{STEAM_WOTB_APP_ID}")}',
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    review_arg = f' --agent-review-output {_ps_quote(_windows_path(agent_review_path))}' if agent_review_path else ''
    target_server_arg = f' --target-server {_cmd_quote(str(target_server).strip().lower())}' if str(target_server or '').strip() else ''
    command = (
        f'Set-Location -LiteralPath {_ps_quote(cwd)}; '
        f'python scripts\\steam_wotb_login_once.py --window-title-keyword "Blitz" '
        f'--timing-output {_ps_quote(timing)} '
        f'--wait-login-ready-timeout {max(1, int(wait_launch_seconds))} '
        f'--wait-login-exit-timeout 45{target_server_arg}{review_arg}; '
        'exit $LASTEXITCODE'
    )
    result = subprocess.run(
        [_powershell_bin(), '-NoProfile', '-Command', command],
        input=f'{username}\n{password}\n',
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=max(90, int(wait_launch_seconds) + 75),
    )
    if prelaunch_warnings:
        setattr(result, 'prelaunch_warnings', prelaunch_warnings)
    return result


def _archive_login_attempt_artifacts(paths: dict[str, Path], attempt: int) -> None:
    timing_path = paths.get('timing')
    if timing_path and timing_path.exists():
        archived_timing = timing_path.with_name(f'{timing_path.stem}_attempt_{attempt}{timing_path.suffix}')
        shutil.copy2(timing_path, archived_timing)
    review_path = paths.get('login_agent_review')
    if review_path and review_path.exists():
        archived_review = review_path.with_name(f'{review_path.stem}_attempt_{attempt}{review_path.suffix}')
        shutil.copy2(review_path, archived_review)
        review_png = review_path.with_suffix('.png')
        if review_png.exists():
            archived_review_png = archived_review.with_suffix('.png')
            shutil.copy2(review_png, archived_review_png)


def _load_command(command_path: Path) -> dict[str, Any]:
    return json.loads(command_path.read_text(encoding='utf-8'))


def _safe_action_args(safe_action: dict[str, Any]) -> list[str]:
    args: list[str] = []
    grid_json = str(safe_action.get('grid_json') or '').strip()
    metadata_json = str(safe_action.get('metadata_json') or '').strip()
    action = str(safe_action.get('action') or '').strip()
    if not grid_json or not metadata_json or not action:
        raise RuntimeError('safe_action requires grid_json, metadata_json, and action')
    args.extend(['--grid-json', grid_json, '--sample-metadata', metadata_json, '--action', action])
    cell = str(safe_action.get('cell') or '').strip()
    relative_point = str(safe_action.get('relative_point') or '').strip()
    if cell:
        args.extend(['--cell', cell])
    if relative_point:
        args.extend(['--relative-point', relative_point])
    if not cell and not relative_point:
        raise RuntimeError('safe_action requires cell or relative_point')
    return args


def _safe_action_post_capture(paths: dict[str, Path]) -> dict[str, Any]:
    return _observe_current_page(paths)


def _write_runner_history_command(paths: dict[str, Path], command: dict[str, Any]) -> Path:
    history_dir = paths.get('command_history') or (paths.get('flow_state') or Path('.')).parent / 'command_history'
    history_dir.mkdir(parents=True, exist_ok=True)
    action = ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '_' for ch in str(command.get('action') or 'command'))
    path = history_dir / f'{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")}_{action}_runner.json'
    path.write_text(json.dumps(command, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return path


def _run_windows_safe_action(command: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    safe_action = command.get('safe_action') if isinstance(command.get('safe_action'), dict) else {}
    safe_args = _safe_action_args(safe_action)
    cwd = _windows_path(QQAGENT_ROOT)
    quoted_args = ' '.join(_cmd_quote(str(item)) for item in safe_args)
    command_text = (
        f'Set-Location -LiteralPath {_ps_quote(cwd)}; '
        f'python scripts\\steam_wotb_safe_action_plan.py {quoted_args} --execute --allow-non-payment-clicks; '
        'exit $LASTEXITCODE'
    )
    return subprocess.run(
        [_powershell_bin(), '-NoProfile', '-Command', command_text],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=30,
    )


def _run_windows_store_page_action(paths: dict[str, Path], command_path: Path) -> subprocess.CompletedProcess[str]:
    action = ''
    try:
        payload = json.loads(command_path.read_text(encoding='utf-8'))
        if isinstance(payload, dict):
            action = str(payload.get('action') or '').strip()
    except Exception:
        action = ''
    host_timeout = float(120 if action == 'logout_account' else 45)
    try:
        metadata_path = _current_store_page_runner_metadata_path(paths)
        response = _call_windows_runner_host(
            paths,
            'store_page_action',
            {
                'dispatch_path': _windows_path(paths['dispatch']),
                'command_path': _windows_path(command_path),
                'output_path': _windows_path(paths.get('store_action_result') or paths.get('flow_state') or Path('store_action_result.json')),
                'capture_dir': _windows_path(paths.get('store_scans') or ((paths.get('flow_state') or Path('.')).parent / 'store_scans')),
                'metadata_path': _windows_path(metadata_path) if metadata_path else '',
                'execute': True,
            },
            timeout_seconds=host_timeout + WINDOWS_RUNNER_HOST_REQUEST_TIMEOUT_PADDING_SECONDS,
        )
        stdout = str(response.get('stdout') or '')
        stderr = str(response.get('stderr') or '')
        return subprocess.CompletedProcess(
            args=['windows_runner_host', 'store_page_action', action],
            returncode=int(response.get('returncode') or 0),
            stdout=stdout,
            stderr=stderr,
        )
    except Exception as exc:
        audit(
            'qqma_windows_runner_host_store_action_unconfirmed',
            action=action,
            command_path=str(command_path),
            flow_state_path=str(paths.get('flow_state') or ''),
            reason=str(exc)[:500],
        )
        # A lost receipt cannot prove the input was never dispatched. Never
        # replay through another executor, even for a apparently unavailable
        # host; the caller gets a fresh capture and the model decides next.
        uncertain = {
            'ok': False, 'action': action, 'executed': False, 'terminal': False,
            'status': 'store_page_action_execution_unknown',
            'blockers': ['windows_action_execution_unconfirmed'],
            'reason': 'Windows action completion is unknown; it may already have executed. Inspect the fresh grid before choosing another action. No input was automatically replayed.',
            'flow_state': {'execution_error': {
                'type': type(exc).__name__,
                'completion': 'unconfirmed_may_be_partial',
                'automatic_replay': False,
            }},
        }
        return subprocess.CompletedProcess(
            args=['windows_runner_host', 'store_page_action', action],
            returncode=1, stdout=json.dumps(uncertain, ensure_ascii=False), stderr='',
        )


def _current_store_page_runner_metadata_arg(paths: dict[str, Path]) -> str:
    metadata_path = _current_store_page_runner_metadata_path(paths)
    if not metadata_path:
        return ''
    return f'--metadata {_cmd_quote(_windows_path(metadata_path))} '


def _current_store_page_runner_metadata_path(paths: dict[str, Path]) -> Path | None:
    candidates: list[str] = []
    page_fact = _load_page_fact(paths)
    if isinstance(page_fact, dict):
        candidates.append(str(page_fact.get('metadata_path') or ''))
    flow_state = _load_flow_state(paths)
    if isinstance(flow_state, dict):
        candidates.append(str(flow_state.get('metadata_path') or ''))
        for key in ('post_action_capture', 'store_action'):
            value = flow_state.get(key)
            if isinstance(value, dict):
                candidates.append(str(value.get('metadata_path') or ''))
    for candidate in candidates:
        local_path = _local_artifact_path(candidate)
        if local_path and local_path.exists():
            return local_path
    return None


def _run_windows_human_verification(command: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    decision = command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {}
    captcha_text = str(command.get('captcha_text') or decision.get('captcha_text') or command.get('verification_text') or '').strip()
    input_point = _agent_point_arg(decision, 'captcha_input_point', 'input_point', 'text_input_point')
    confirm_point = _agent_point_arg(decision, 'confirm_button_point', 'confirm_point', 'submit_button_point')
    cwd = _windows_path(QQAGENT_ROOT)
    command_text = (
        f'Set-Location -LiteralPath {_ps_quote(cwd)}; '
        'python scripts\\steam_wotb_human_verification.py '
        f'--window-title-keyword "Blitz" '
        f'--input-point {_cmd_quote(input_point)} '
        f'--confirm-button-point {_cmd_quote(confirm_point)}; '
        'exit $LASTEXITCODE'
    )
    return subprocess.run(
        [_powershell_bin(), '-NoProfile', '-Command', command_text],
        input=captcha_text,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=30,
    )
    return subprocess.run(
        [_powershell_bin(), '-NoProfile', '-Command', command_text],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=45,
    )


def _run_windows_capture_current_page_legacy(paths: dict[str, Path]) -> subprocess.CompletedProcess[str]:
    flow_state_path = paths.get('flow_state') or Path('.')
    store_scans_dir = paths.get('store_scans') or (flow_state_path.parent / 'store_scans')
    cwd = _windows_path(QQAGENT_ROOT)
    command_text = (
        f'Set-Location -LiteralPath {_ps_quote(cwd)}; '
        'python scripts\\steam_wotb_capture_sample.py '
        '--page-type unknown '
        '--window-title-keyword "Blitz" '
        '--note "qqma_runner_post_action_observation" '
        f'--output-dir {_cmd_quote(_windows_path(store_scans_dir))}; '
        'exit $LASTEXITCODE'
    )
    command = [_powershell_bin(), '-NoProfile', '-Command', command_text]
    started_at = time.time()
    monotonic_started = time.perf_counter()
    audit(
        'qqma_recharge_capture_subprocess_started',
        flow_state_path=str(flow_state_path),
        store_scans_dir=str(store_scans_dir),
        cwd=str(QQAGENT_ROOT),
        started_at=started_at,
        command_preview='python scripts\\steam_wotb_capture_sample.py --page-type unknown --window-title-keyword Blitz',
    )
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=30,
    )
    first_attempt_elapsed_ms = round((time.perf_counter() - monotonic_started) * 1000.0, 1)
    stderr_text = str(result.stderr or '')
    if result.returncode != 0 and 'UtilAcceptVsock' in stderr_text and 'accept4 failed 110' in stderr_text:
        audit(
            'qqma_recharge_capture_subprocess_retry_scheduled',
            flow_state_path=str(flow_state_path),
            store_scans_dir=str(store_scans_dir),
            first_attempt_returncode=int(result.returncode),
            first_attempt_elapsed_ms=first_attempt_elapsed_ms,
            retry_reason='UtilAcceptVsock accept4 failed 110',
        )
        time.sleep(1.0)
        retry_started_at = time.time()
        retry_monotonic_started = time.perf_counter()
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=30,
        )
        audit(
            'qqma_recharge_capture_subprocess_retry_finished',
            flow_state_path=str(flow_state_path),
            store_scans_dir=str(store_scans_dir),
            retry_started_at=retry_started_at,
            retry_elapsed_ms=round((time.perf_counter() - retry_monotonic_started) * 1000.0, 1),
            returncode=int(result.returncode),
            stdout_len=len(str(result.stdout or '')),
            stderr_len=len(str(result.stderr or '')),
        )
    audit(
        'qqma_recharge_capture_subprocess_finished',
        flow_state_path=str(flow_state_path),
        store_scans_dir=str(store_scans_dir),
        started_at=started_at,
        elapsed_ms=round((time.perf_counter() - monotonic_started) * 1000.0, 1),
        returncode=int(result.returncode),
        stdout_len=len(str(result.stdout or '')),
        stderr_len=len(str(result.stderr or '')),
    )
    return result


def _run_windows_capture_current_page(paths: dict[str, Path]) -> subprocess.CompletedProcess[str]:
    flow_state_path = paths.get('flow_state') or Path('.')
    store_scans_dir = paths.get('store_scans') or (flow_state_path.parent / 'store_scans')
    try:
        response = _call_windows_runner_host(
            paths,
            'capture_current_page',
            {
                'output_dir': _windows_path(store_scans_dir),
            },
            timeout_seconds=35.0,
        )
        return subprocess.CompletedProcess(
            args=['windows_runner_host', 'capture_current_page'],
            returncode=int(response.get('returncode') or 0),
            stdout=str(response.get('stdout') or ''),
            stderr=str(response.get('stderr') or ''),
        )
    except Exception as exc:
        audit(
            'qqma_windows_runner_host_capture_fallback',
            flow_state_path=str(flow_state_path),
            store_scans_dir=str(store_scans_dir),
            reason=f'{exc.__class__.__name__}: {exc}',
        )
        return _run_windows_capture_current_page_legacy(paths)


def _persist_capture_metadata_enrichment(
    payload: dict[str, Any],
    *,
    target_product_name: object = "",
) -> dict[str, Any]:
    payload = _normalize_local_artifact_paths(_normalize_page_type_owner(payload))
    metadata_path_raw = str(payload.get('metadata_path') or '').strip()
    screenshot_path = str(payload.get('image_path') or '').strip()
    metadata: dict[str, Any]
    metadata = _normalize_page_type_owner({
        'page_type': _page_type_value(payload),
        'image_path': screenshot_path,
        'metadata_path': metadata_path_raw,
        'window_rect': payload.get('window_rect'),
        'note': str(payload.get('note') or ''),
    })
    if not metadata_path_raw or not screenshot_path:
        local_metadata = None
    else:
        local_metadata = _local_artifact_path(metadata_path_raw)
        if local_metadata and local_metadata.exists():
            try:
                loaded = json.loads(local_metadata.read_text(encoding='utf-8'))
            except Exception:
                loaded = {}
            if isinstance(loaded, dict):
                metadata = _normalize_local_artifact_paths(_normalize_page_type_owner(loaded))
    if local_metadata is None and not screenshot_path:
        return {}
    metadata.setdefault('page_type', _page_type_value(payload))
    metadata.setdefault('image_path', screenshot_path)
    metadata.setdefault('metadata_path', metadata_path_raw)
    metadata.setdefault('window_rect', payload.get('window_rect'))
    metadata.setdefault('note', str(payload.get('note') or ''))
    try:
        runner = _load_store_page_runner()
        try:
            enriched_metadata = runner.enrich_metadata_with_ocr(
                metadata,
                target_product_name=target_product_name,
            )
        except TypeError:
            enriched_metadata = runner.enrich_metadata_with_ocr(metadata)
        enriched = runner.qqma_owned_page_metadata(enriched_metadata)
        if isinstance(enriched, dict):
            enriched = _normalize_local_artifact_paths(enriched)
        if local_metadata:
            local_metadata.write_text(json.dumps(enriched, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return enriched if isinstance(enriched, dict) else {}
    except Exception:
        return metadata


def _raw_capture_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    payload = _normalize_local_artifact_paths(_normalize_page_type_owner(payload))
    metadata_path_raw = str(payload.get('metadata_path') or '').strip()
    screenshot_path = str(payload.get('image_path') or '').strip()
    metadata: dict[str, Any] = _normalize_page_type_owner({
        'page_type': _page_type_value(payload),
        'image_path': screenshot_path,
        'metadata_path': metadata_path_raw,
        'window_rect': payload.get('window_rect'),
        'note': str(payload.get('note') or ''),
    })
    if metadata_path_raw:
        local_metadata = _local_artifact_path(metadata_path_raw)
        if local_metadata and local_metadata.exists():
            try:
                loaded = json.loads(local_metadata.read_text(encoding='utf-8'))
            except Exception:
                loaded = {}
            if isinstance(loaded, dict):
                metadata = _normalize_local_artifact_paths(_normalize_page_type_owner(loaded))
    metadata.setdefault('page_type', _page_type_value(payload))
    metadata.setdefault('image_path', screenshot_path)
    metadata.setdefault('metadata_path', metadata_path_raw)
    metadata.setdefault('window_rect', payload.get('window_rect'))
    metadata.setdefault('note', str(payload.get('note') or ''))
    return metadata


def _run_windows_click_capture_point(
    capture: dict[str, Any],
    relative_point: list[int],
    *,
    action_label: str = 'dismiss_popup',
) -> subprocess.CompletedProcess[str]:
    metadata_path = str(capture.get('metadata_path') or '').strip()
    if not metadata_path:
        raise RuntimeError('capture metadata_path is required for post-login click')
    local_metadata = _local_artifact_path(metadata_path)
    if not local_metadata:
        raise RuntimeError('capture metadata_path cannot be resolved for post-login click')
    grid_path = local_metadata.with_suffix('.click_grid.json')
    grid_path.write_text(
        json.dumps(
            {
                'cells': [
                    {
                        'id': 'post_login_click',
                        'center': [int(relative_point[0]), int(relative_point[1])],
                    }
                ]
            },
            ensure_ascii=False,
            indent=2,
        )
        + '\n',
        encoding='utf-8',
    )
    cwd = _windows_path(QQAGENT_ROOT)
    relative_arg = f'{int(relative_point[0])},{int(relative_point[1])}'
    command_text = (
        f'Set-Location -LiteralPath {_ps_quote(cwd)}; '
        'python scripts\\steam_wotb_safe_action_plan.py '
        f'--grid-json {_cmd_quote(_windows_path(grid_path))} '
        f'--sample-metadata {_cmd_quote(_windows_path(local_metadata))} '
        f'--action {_cmd_quote(action_label)} '
        f'--relative-point {_cmd_quote(relative_arg)} '
        '--execute --allow-non-payment-clicks; '
        'exit $LASTEXITCODE'
    )
    return subprocess.run(
        [_powershell_bin(), '-NoProfile', '-Command', command_text],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=30,
    )


def _write_fast_flow_state(
    paths: dict[str, Path],
    *,
    command: dict[str, Any],
    capture: dict[str, Any],
    result: subprocess.CompletedProcess[str],
) -> None:
    decision = _normalize_page_type_owner(command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {}, default='')
    capture = _normalize_page_type_owner(capture)
    page_type = _page_type_value(decision, default=_page_type_value(capture))
    flow_state = {
        'ok': result.returncode == 0,
        'page_type': page_type,
        'blockers': [] if result.returncode == 0 else ['fast bootstrap click failed'],
        'payment_gate_policy': 'agent_verified_dual_signal_required',
        'current_target_contract': 'current_page_coordinate_targets_only',
        'reason': str(command.get('reason') or decision.get('reason') or 'runner fast deterministic bootstrap'),
        'observed_at': datetime.now(timezone.utc).isoformat(),
    }
    _write_page_fact(paths, {
        'page_type': page_type,
        'image_path': str(capture.get('screenshot_path') or capture.get('image_path') or ''),
        'metadata_path': str(capture.get('metadata_path') or ''),
    })
    _write_flow_state(paths, {
        'page_type': page_type,
        'image_path': str(capture.get('screenshot_path') or capture.get('image_path') or ''),
        'metadata_path': str(capture.get('metadata_path') or ''),
    }, flow_state)


def _execute_known_point_command_fast(
    paths: dict[str, Path],
    command: dict[str, Any],
    capture: dict[str, Any],
) -> dict[str, Any]:
    decision = _normalize_page_type_owner(command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {}, default='')
    point = decision.get('relative_point')
    if not isinstance(point, list) or len(point) != 2:
        return {
            'status': 'store_page_action_failed',
            'action': str(command.get('action') or ''),
            'returncode': 1,
            'stderr_tail': 'agent_decision.relative_point is required for fast deterministic bootstrap',
        }
    result = _run_windows_click_capture_point(capture, [int(point[0]), int(point[1])], action_label=str(command.get('action') or 'coordinate_click'))
    _write_fast_flow_state(paths, command=command, capture=capture, result=result)
    report = {
        'status': 'store_page_action_executed' if result.returncode == 0 else 'store_page_action_failed',
        'action': str(command.get('action') or ''),
        'returncode': result.returncode,
        'flow_state_path': str(paths.get('flow_state') or ''),
        'stdout_tail': result.stdout[-1000:],
        'stderr_tail': result.stderr[-1000:],
        'store_action': {
            'page_type': _page_type_value(decision, default=_page_type_value(capture)),
            'requires_post_action_screenshot': True,
            'screenshot_path': str(capture.get('screenshot_path') or capture.get('image_path') or ''),
            'scroll_method': '',
            'executed': result.returncode == 0,
        },
    }
    if result.returncode == 0:
        report['post_action_capture'] = _observe_current_page(paths)
    return report


def _capture_can_fast_click(capture: dict[str, Any]) -> bool:
    return bool(str(capture.get('metadata_path') or '').strip())


def _autonomous_state_path(paths: dict[str, Path]) -> Path:
    path = paths.get('autonomous_state')
    if isinstance(path, Path):
        return path
    flow_state_path = paths.get('flow_state')
    if isinstance(flow_state_path, Path):
        return flow_state_path.with_name(flow_state_path.name.replace('_flow_state.json', '_autonomous_runner_state.json'))
    return Path('autonomous_runner_state.json')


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


def _mark_autonomous_category_entered(paths: dict[str, Path], category: str) -> None:
    category = str(category or '').strip()
    if not category:
        return
    path = _autonomous_state_path(paths)
    try:
        payload = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    except Exception:
        payload = {}
    state = payload if isinstance(payload, dict) else {}
    categories = state.setdefault('categories_entered', [])
    if isinstance(categories, list) and category not in categories:
        categories.append(category)
    started = state.setdefault('started_category_visits', {})
    if isinstance(started, dict):
        try:
            prior_started = int(started.get(category) or 0)
        except (TypeError, ValueError):
            prior_started = 0
        started[category] = max(1, prior_started)
    scrolls = state.setdefault('scrolls_by_category', {})
    if isinstance(scrolls, dict):
        scrolls[category] = int(scrolls.get(category) or 0)
    state['current_category'] = category
    state.pop('category_start_reset_pending', None)
    state.pop('category_switch_handoff', None)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _merge_categories_entered_from_command_history(paths: dict[str, Path], state: dict[str, Any]) -> None:
    history_dir = paths.get('command_history')
    if not isinstance(history_dir, Path) or not history_dir.exists():
        return
    categories = state.setdefault('categories_entered', [])
    if not isinstance(categories, list):
        categories = []
        state['categories_entered'] = categories
    seen = {str(category) for category in categories}
    last_category = ''
    for history_path in sorted(history_dir.glob('*.json')):
        try:
            payload = json.loads(history_path.read_text(encoding='utf-8'))
        except Exception:
            continue
        if not isinstance(payload, dict) or str(payload.get('action') or '') != 'coordinate_click':
            continue
        decision = payload.get('agent_decision')
        if not isinstance(decision, dict):
            continue
        target_category = str(decision.get('target_category') or '').strip()
        if not target_category or target_category in seen:
            if target_category:
                last_category = target_category
            continue
        categories.append(target_category)
        seen.add(target_category)
        last_category = target_category
    if last_category:
        state['current_category'] = last_category


def _capture_payload(
    result: subprocess.CompletedProcess[str],
    *,
    target_product_name: object = "",
    enrich_with_ocr: bool = True,
) -> dict[str, Any]:
    payload = _normalize_page_type_owner(_json_from_stdout(result.stdout))
    if enrich_with_ocr:
        enriched = _normalize_page_type_owner(
            _persist_capture_metadata_enrichment(payload, target_product_name=target_product_name)
        )
    else:
        enriched = _normalize_page_type_owner(_raw_capture_metadata(payload))
    page_type = QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE
    screenshot_path = str(enriched.get('image_path') or payload.get('image_path') or '')
    page_type_inference = ''
    looks_like_login_page = _looks_like_wotb_login_page(screenshot_path)
    looks_like_logged_out_start = _looks_like_wotb_logged_out_start_page(screenshot_path)
    if looks_like_login_page or looks_like_logged_out_start:
        page_type_inference = 'visual_logout_terminal_page'
        page_type = 'login_page'
    screen_inference = (
        {
            'method': page_type_inference,
            'confidence': 1.0,
            'anchors': ['credential_fields_or_logged_out_start'],
            'owner': 'runner_logout_terminal_gate',
        }
        if page_type == 'login_page'
        else {}
    )
    ocr_words = enriched.get('ocr_words') if isinstance(enriched.get('ocr_words'), list) else []
    page_analysis = {
        'page_type_owner': 'runner_logout_terminal_gate' if page_type == 'login_page' else 'qqma',
        'judgment_status': 'terminal_login_verified' if page_type == 'login_page' else 'waiting_for_qqma',
    }
    return {
        'ok': result.returncode == 0,
        'returncode': result.returncode,
        'metadata_path': str(payload.get('metadata_path') or ''),
        'screenshot_path': screenshot_path,
        'page_type': page_type,
        'page_type_owner': 'runner_logout_terminal_gate' if page_type == 'login_page' else 'qqma',
        'page_type_inference': page_type_inference,
        'screen_inference': screen_inference,
        'ocr_text': str(enriched.get('ocr_text') or ''),
        'ocr_words': ocr_words,
        'word_count': len(ocr_words),
        'page_analysis': page_analysis,
        'stdout_tail': result.stdout[-1000:],
        'stderr_tail': result.stderr[-1000:],
    }


def _observe_current_page(
    paths: dict[str, Path],
    *,
    target_product_name: object = "",
    enrich_with_ocr: bool = True,
) -> dict[str, Any]:
    # Arsenal exposes raw frames to its controller. Its runner maintains a
    # separate private OCR ledger; shared OCR enrichment must never classify
    # the controller's page or supply navigation decisions.
    if bool(paths.get('_catalog_model_only_evidence')):
        enrich_with_ocr = False
    observe_started_at = time.time()
    observe_monotonic_started = time.perf_counter()
    wait_pre_capture_stabilize(POST_ACTION_CAPTURE_DELAY_SECONDS, sleep_fn=time.sleep)
    capture = _run_windows_capture_current_page(paths)
    capture_finished_elapsed_ms = round((time.perf_counter() - observe_monotonic_started) * 1000.0, 1)
    payload_started = time.perf_counter()
    payload = _normalize_page_type_owner(
        _capture_payload(
            capture,
            target_product_name=target_product_name,
            enrich_with_ocr=enrich_with_ocr,
        )
    )
    payload_elapsed_ms = round((time.perf_counter() - payload_started) * 1000.0, 1)
    raw_capture_payload = _json_from_stdout(capture.stdout)
    capture_focus_window_elapsed_ms = None
    capture_image_grab_elapsed_ms = None
    capture_image_save_elapsed_ms = None
    capture_metadata_write_elapsed_ms = None
    capture_script_total_elapsed_ms = None
    if isinstance(raw_capture_payload, dict):
        try:
            capture_focus_window_elapsed_ms = float(raw_capture_payload.get('focus_window_elapsed_ms'))
        except Exception:
            capture_focus_window_elapsed_ms = None
        try:
            capture_image_grab_elapsed_ms = float(raw_capture_payload.get('image_grab_elapsed_ms'))
        except Exception:
            capture_image_grab_elapsed_ms = None
        try:
            capture_image_save_elapsed_ms = float(raw_capture_payload.get('image_save_elapsed_ms'))
        except Exception:
            capture_image_save_elapsed_ms = None
        try:
            capture_metadata_write_elapsed_ms = float(raw_capture_payload.get('metadata_write_elapsed_ms'))
        except Exception:
            capture_metadata_write_elapsed_ms = None
        try:
            capture_script_total_elapsed_ms = float(raw_capture_payload.get('total_elapsed_ms'))
        except Exception:
            capture_script_total_elapsed_ms = None
    audit(
        'qqma_recharge_followup_observation_payload_ready',
        flow_state_path=str(paths.get('flow_state') or ''),
        store_scans_dir=str(paths.get('store_scans') or ''),
        observe_started_at=observe_started_at,
        capture_finished_elapsed_ms=capture_finished_elapsed_ms,
        payload_elapsed_ms=payload_elapsed_ms,
        total_elapsed_ms=round((time.perf_counter() - observe_monotonic_started) * 1000.0, 1),
        capture_focus_window_elapsed_ms=capture_focus_window_elapsed_ms,
        capture_image_grab_elapsed_ms=capture_image_grab_elapsed_ms,
        capture_image_save_elapsed_ms=capture_image_save_elapsed_ms,
        capture_metadata_write_elapsed_ms=capture_metadata_write_elapsed_ms,
        capture_script_total_elapsed_ms=capture_script_total_elapsed_ms,
        enrich_with_ocr=bool(enrich_with_ocr),
        returncode=int(capture.returncode),
        page_type=_page_type_value(payload),
        metadata_path=str(payload.get('metadata_path') or ''),
        screenshot_path=str(payload.get('screenshot_path') or payload.get('image_path') or ''),
    )
    observation = {
        'ok': bool(payload.get('ok')),
        'returncode': int(payload.get('returncode') or capture.returncode),
        'metadata_path': str(payload.get('metadata_path') or ''),
        'screenshot_path': str(payload.get('screenshot_path') or payload.get('image_path') or ''),
        'page_type': _page_type_value(payload),
        'page_type_owner': str(payload.get('page_type_owner') or 'qqma'),
        'stdout_tail': capture.stdout[-1000:],
        'stderr_tail': capture.stderr[-1000:],
    }
    if payload.get('page_type_inference'):
        observation['page_type_inference'] = str(payload.get('page_type_inference') or '')
    if isinstance(payload.get('screen_inference'), dict) and payload.get('screen_inference'):
        observation['screen_inference'] = dict(payload.get('screen_inference') or {})
    if isinstance(payload.get('page_analysis'), dict) and payload.get('page_analysis'):
        observation['page_analysis'] = dict(payload.get('page_analysis') or {})
    if observation['ok'] and observation['screenshot_path']:
        # Persist geometry at the shared capture boundary, independently of any
        # planner/OCR path. The next generic action must bind to the frame just
        # returned to the model, including the first capture of a new run.
        _write_page_fact(paths, _load_observation_metadata_raw(observation))
    return observation


def _reusable_runner_followup_capture(payload: dict[str, Any]) -> dict[str, Any]:
    payload = _normalize_page_type_owner(payload)
    flow_state = payload.get('flow_state') if isinstance(payload.get('flow_state'), dict) else {}
    for reveal_key in ('post_variant_payment_reveal', 'post_buy_payment_reveal', 'post_switch_payment_reveal'):
        reveal = flow_state.get(reveal_key) if isinstance(flow_state.get(reveal_key), dict) else {}
        if not reveal or not bool(reveal.get('executed')):
            continue
        screenshot_path = str(reveal.get('screenshot_path') or '').strip()
        metadata_path = str(reveal.get('metadata_path') or '').strip()
        page_type = str(reveal.get('page_type') or '').strip()
        if not (screenshot_path or metadata_path):
            continue
        observation = {
            'ok': True,
            'page_type': page_type or _page_type_value(payload),
            'screenshot_path': screenshot_path,
            'metadata_path': metadata_path,
            'capture_source': reveal_key,
        }
        visual_grid = _visual_grid_for_screenshot(screenshot_path) if screenshot_path else {}
        if isinstance(visual_grid, dict) and visual_grid.get('ok'):
            observation['visual_grid'] = visual_grid
        return {key: value for key, value in observation.items() if value not in ('', None)}
    return {}


def _dismiss_post_login_close_x(paths: dict[str, Path], dispatch: dict[str, Any] | None = None) -> dict[str, Any]:
    dispatch = dispatch if isinstance(dispatch, dict) else {}
    main_control_flow = _dispatch_uses_main_control_flow(dispatch)
    first_capture = _normalize_page_type_owner(
        _observe_current_page(paths, enrich_with_ocr=not main_control_flow)
    )
    screenshot_path = str(first_capture.get('screenshot_path') or '')
    page_type = _page_type_value(first_capture, default='')
    runner_auto_dismiss = page_type in {'news_popup', 'task_popup', 'product_popup'}
    close_x_detected = _has_top_left_close_x(screenshot_path)
    green_confirm_point = _center_green_confirm_popup_point(screenshot_path)
    news_popup_cta_point = _news_popup_green_cta_point(screenshot_path) if page_type == 'news_popup' else None
    report: dict[str, Any] = {
        'first_capture': first_capture,
        'close_x_detected': close_x_detected,
        'green_confirm_detected': green_confirm_point is not None,
        'news_popup_cta_detected': news_popup_cta_point is not None,
        'runner_auto_dismiss': runner_auto_dismiss,
        'dismissed': False,
    }
    if _top_right_shop_cart_point(screenshot_path):
        report['close_x_detected'] = False
        report['close_x_skipped_reason'] = 'shop_cart_already_visible'
        return report
    if _looks_like_wotb_login_page(screenshot_path) and not (
        close_x_detected or runner_auto_dismiss or green_confirm_point is not None or news_popup_cta_point is not None
    ):
        report['close_x_skipped_reason'] = 'login_page_back_arrow'
        return report
    if _page_type_value(first_capture, default='') in {'push_product_page', 'product_detail_page'}:
        report['close_x_skipped_reason'] = 'product_surface_requires_order_match_or_branch'
        return report
    if main_control_flow:
        report['close_x_skipped_reason'] = 'qqma_main_control_owns_post_login_overlay_resolution'
        report['awaiting_same_session_tool'] = True
        return report
    if close_x_detected or runner_auto_dismiss or green_confirm_point is not None or news_popup_cta_point is not None:
        report['page_type_macro'] = 'dismiss_popup' if runner_auto_dismiss else ''
        if _task_popup_prefers_green_confirm(first_capture) and green_confirm_point is not None:
            report['auto_dismiss_reason'] = 'visible_green_confirm'
            close_point = list(green_confirm_point)
        elif close_x_detected:
            report['auto_dismiss_reason'] = 'visible_close_x'
            close_point = _top_left_close_point(screenshot_path)
        elif news_popup_cta_point is not None:
            report['auto_dismiss_reason'] = 'visible_news_popup_cta'
            close_point = list(news_popup_cta_point)
        elif green_confirm_point is not None:
            report['auto_dismiss_reason'] = 'visible_green_confirm'
            close_point = list(green_confirm_point or _top_left_close_point(screenshot_path))
        elif runner_auto_dismiss:
            report['auto_dismiss_reason'] = 'page_type_macro'
            close_point = _top_left_close_point(screenshot_path)
        else:
            report['auto_dismiss_reason'] = 'fallback_close_point'
            close_point = _top_left_close_point(screenshot_path)
        result = _run_windows_click_capture_point(first_capture, close_point)
        report['dismissed'] = result.returncode == 0
        report['close_point'] = close_point
        report['dismiss_result'] = {
            'returncode': result.returncode,
            'stdout_tail': result.stdout[-500:],
            'stderr_tail': result.stderr[-500:],
        }
        if result.returncode == 0:
            time.sleep(2)
            report['post_dismiss_capture'] = _observe_current_page(paths)
        else:
            report['close_x_skipped_reason'] = 'close_click_failed'
    return report


def _observation_shop_cart_point(report: dict[str, Any]) -> list[int] | None:
    capture = report.get('post_dismiss_capture') or report.get('first_capture') or {}
    if not isinstance(capture, dict):
        return None
    return _top_right_shop_cart_point(str(capture.get('screenshot_path') or ''))


def _post_login_observation_capture(report: dict[str, Any]) -> dict[str, Any]:
    for key in ('post_dismiss_capture', 'first_capture'):
        capture = report.get(key)
        if isinstance(capture, dict) and (capture.get('screenshot_path') or capture.get('metadata_path') or capture.get('page_type')):
            return _normalize_page_type_owner(capture)
    return {}


def _task_popup_prefers_green_confirm(capture: dict[str, Any]) -> bool:
    if not isinstance(capture, dict):
        return False
    if _page_type_value(capture, default='').strip() != 'task_popup':
        return False
    ocr_text = str(capture.get('ocr_text') or '').strip()
    if not ocr_text:
        return False
    normalized = ocr_text.casefold()
    semantic_groups = (
        ('确认', 'confirm'),
        ('拒绝', 'refuse'),
        ('邀请', 'invitation'),
    )
    return any(any(token in ocr_text or token in normalized for token in group) for group in semantic_groups)


def _post_login_observation_is_login_page(report: dict[str, Any]) -> bool:
    capture = _post_login_observation_capture(report)
    screenshot_path = str(capture.get('screenshot_path') or '').strip()
    page_type = _page_type_value(capture, default='').strip()
    if page_type in {'news_popup', 'task_popup', 'product_popup', 'push_product_page', 'product_detail_page'}:
        return False
    if not screenshot_path:
        return False
    return _looks_like_wotb_login_page(screenshot_path)


def _post_login_observation_requires_immediate_followup(report: dict[str, Any]) -> bool:
    capture = _post_login_observation_capture(report)
    screenshot_path = str(capture.get('screenshot_path') or '').strip()
    page_type = _page_type_value(capture, default='').strip()
    if page_type in {'news_popup', 'task_popup', 'product_popup'}:
        return True
    if not screenshot_path:
        return False
    return (
        _has_top_left_close_x(screenshot_path)
        or _center_green_confirm_popup_point(screenshot_path) is not None
        or _news_popup_green_cta_point(screenshot_path) is not None
    )


def _wait_for_post_login_observation(dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    main_control_flow = _dispatch_uses_main_control_flow(dispatch)
    deadline = time.monotonic() + POST_LOGIN_READY_TIMEOUT_SECONDS
    attempts = 0
    last_report: dict[str, Any] = {}
    while True:
        attempts += 1
        report = _dismiss_post_login_close_x(paths, dispatch=dispatch)
        report['attempts'] = attempts
        if _post_login_observation_is_login_page(report):
            report['ready_for_shop_bootstrap'] = False
            report['login_page_detected'] = True
            return report
        shop_cart_point = _observation_shop_cart_point(report)
        if shop_cart_point:
            report['ready_for_shop_bootstrap'] = True
            report['shop_cart_point'] = shop_cart_point
            return report
        if main_control_flow:
            report['ready_for_shop_bootstrap'] = False
            report['awaiting_same_session_tool'] = True
            return report
        last_report = report
        if report.get('dismissed') and _post_login_observation_requires_immediate_followup(report):
            if time.monotonic() >= deadline:
                last_report['ready_for_shop_bootstrap'] = False
                last_report['timeout_seconds'] = POST_LOGIN_READY_TIMEOUT_SECONDS
                return last_report
            continue
        if time.monotonic() >= deadline:
            last_report['ready_for_shop_bootstrap'] = False
            last_report['timeout_seconds'] = POST_LOGIN_READY_TIMEOUT_SECONDS
            return last_report
        time.sleep(POST_LOGIN_READY_POLL_INTERVAL_SECONDS)


def _capture_main_control_first_post_login_frame(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
) -> dict[str, Any]:
    time.sleep(MAIN_CONTROL_POST_LOGIN_CAPTURE_DELAY_SECONDS)
    capture_attempts: list[dict[str, Any]] = []
    first_capture: dict[str, Any] = {}
    for attempt in range(1, MAIN_CONTROL_FIRST_CAPTURE_MAX_ATTEMPTS + 1):
        first_capture = _main_control_capture_for_qqma(
            _observe_current_page(
                paths,
                target_product_name=dispatch.get('target_product_name'),
                enrich_with_ocr=False,
            )
        )
        capture_ready = bool(
            first_capture.get('ok') is not False
            and str(first_capture.get('screenshot_path') or '').strip()
        )
        capture_attempts.append({
            'attempt': attempt,
            'ok': capture_ready,
            'returncode': first_capture.get('returncode'),
            'screenshot_path': str(first_capture.get('screenshot_path') or ''),
        })
        if capture_ready:
            break
        if attempt < MAIN_CONTROL_FIRST_CAPTURE_MAX_ATTEMPTS:
            time.sleep(MAIN_CONTROL_FIRST_CAPTURE_RETRY_INTERVAL_SECONDS)
    ready = bool(capture_attempts and capture_attempts[-1].get('ok'))
    return {
        'capture_delay_seconds': MAIN_CONTROL_POST_LOGIN_CAPTURE_DELAY_SECONDS,
        'awaiting_same_session_tool': True,
        'ready_for_first_qqma_decision': ready,
        'capture_attempts': capture_attempts,
        'first_capture': first_capture,
    }


def _write_post_login_bootstrap_command(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    post_login: dict[str, Any],
) -> dict[str, Any]:
    if paths['command'].exists():
        return {'written': False, 'reason': 'command_already_exists'}
    store_entry_hint = str(dispatch.get('store_entry_hint') or '')
    capture = post_login.get('post_dismiss_capture') or post_login.get('first_capture') or {}
    screenshot_path = str(capture.get('screenshot_path') or '')
    page_type = _page_type_value(capture, default='lobby_page').strip() or 'lobby_page'
    shop_cart_point = post_login.get('shop_cart_point') or _top_right_shop_cart_point(screenshot_path)
    if not store_entry_hint and shop_cart_point:
        store_entry_hint = 'top_right_shop_cart'
    if store_entry_hint not in {'top_right_shop_cart', 'gold_balance_plus', 'garage_right_promo_panel'}:
        return {'written': False, 'reason': 'unsupported_store_entry_hint'}
    if store_entry_hint == 'garage_right_promo_panel':
        push_panel_point = _garage_right_push_panel_point(screenshot_path)
        if not push_panel_point:
            return {
                'written': False,
                'reason': 'push_panel_point_unavailable',
                'screenshot_path': screenshot_path,
            }
        command = {
            'schema_version': 'qqma_runner_command_v1',
            'task_id': str(dispatch.get('task_id') or ''),
            'source_order_id': str(dispatch.get('source_order_id') or ''),
            'action': 'coordinate_click',
            'reason': 'deterministic post-login garage push panel bootstrap; target product is bound to 推送',
            'agent_decision': {
                'page_type': page_type,
                'target_category': 'push',
                'selected_column': '推送',
                'relative_point': push_panel_point,
                'reason': 'garage right-side 推送 tile below the draw panel is the bound target entry; open it before product detail verification',
            },
        }
        paths['command'].write_text(json.dumps(command, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        return {
            'written': True,
            'reason': 'push_panel_visible',
            'command_path': str(paths['command']),
            'screenshot_path': screenshot_path,
            'relative_point': push_panel_point,
        }
    if not shop_cart_point:
        return {
            'written': False,
            'reason': 'shop_cart_not_visible',
            'screenshot_path': screenshot_path,
        }
    command = {
        'schema_version': 'qqma_runner_command_v1',
        'task_id': str(dispatch.get('task_id') or ''),
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'action': 'coordinate_click',
        'reason': 'deterministic post-login shop cart bootstrap; runner observed the top-right white shop cart',
        'agent_decision': {
            'page_type': page_type,
            'relative_point': shop_cart_point,
            'reason': 'top-right white shop cart is visible after login; enter the non-payment shop before QQMA product navigation',
        },
    }
    paths['command'].write_text(json.dumps(command, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return {
        'written': True,
        'reason': 'shop_cart_visible',
        'command_path': str(paths['command']),
        'screenshot_path': screenshot_path,
        'relative_point': shop_cart_point,
    }


def _run_post_login_shop_bootstrap(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    post_login: dict[str, Any],
) -> dict[str, Any]:
    bootstrap = _write_post_login_bootstrap_command(dispatch, paths, post_login)
    if not bootstrap.get('written'):
        return {
            'status': 'post_login_shop_bootstrap_skipped',
            'executed': False,
            'bootstrap_command': bootstrap,
        }
    command = _load_command(paths['command'])
    ok, blockers, normalized = validate_runner_command(command, dispatch)
    archived_command_path = _archive_consumed_command(paths, normalized if isinstance(normalized, dict) else command)
    if not ok:
        return {
            'status': 'post_login_shop_bootstrap_rejected',
            'executed': False,
            'blockers': blockers,
            'action': str(normalized.get('action') or ''),
            'archived_command_path': archived_command_path,
            'bootstrap_command': bootstrap,
        }
    write_runner_event(paths['event'], _event_payload(
        dispatch,
        phase='purchase_preparation',
        screen_class='lobby_page',
        status='post_login_shop_bootstrap_started',
        recommended_actions=[],
        risk='low',
        extra={
            'action': normalized.get('action'),
            'reason': normalized.get('reason'),
            'archived_command_path': archived_command_path,
            'bootstrap_command': bootstrap,
            'autonomous_policy': 'runner executes the deterministic post-login shop entry before handing product navigation to QQMA',
        },
    ))
    capture = post_login.get('post_dismiss_capture') or post_login.get('first_capture') or {}
    if isinstance(capture, dict) and _capture_can_fast_click(capture):
        result = _execute_known_point_command_fast(paths, normalized, capture)
    else:
        result = _execute_command(dispatch, paths, normalized, command_path=Path(archived_command_path))
    result['archived_command_path'] = archived_command_path
    status = str(result.get('status') or '')
    return {
        'status': (
            'post_login_shop_bootstrap_executed'
            if status == 'store_page_action_executed'
            else 'post_login_shop_bootstrap_failed'
        ),
        'executed': status == 'store_page_action_executed',
        'bootstrap_command': bootstrap,
        'result': result,
    }


def _run_post_login_target_category_bootstrap(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    shop_bootstrap: dict[str, Any],
) -> dict[str, Any]:
    if paths['command'].exists():
        return {'status': 'post_login_target_category_bootstrap_skipped', 'executed': False, 'reason': 'command_already_exists'}
    if str(dispatch.get('store_entry_hint') or '') == 'garage_right_promo_panel':
        return {'status': 'post_login_target_category_bootstrap_skipped', 'executed': False, 'reason': 'garage_push_entry_already_targets_category'}
    category = _dispatch_ingame_category_hint(dispatch)
    if not category or category not in AUTONOMOUS_CATEGORY_KEYS:
        return {'status': 'post_login_target_category_bootstrap_skipped', 'executed': False, 'reason': 'no_supported_target_category', 'target_category': category}
    result = shop_bootstrap.get('result') if isinstance(shop_bootstrap.get('result'), dict) else {}
    observation = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    if not observation:
        observation = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    metadata = _load_observation_metadata(observation)
    if not metadata:
        return {'status': 'post_login_target_category_bootstrap_skipped', 'executed': False, 'reason': 'no_post_shop_metadata', 'target_category': category}
    runner = _load_store_page_runner()
    metadata = _infer_store_runner_page_type(runner, metadata, target_product_name=dispatch.get('target_product_name') or '')
    if _page_type_value(metadata, default='') != 'shop_page':
        return {
            'status': 'post_login_target_category_bootstrap_skipped',
            'executed': False,
            'reason': 'post_shop_screen_not_category_rail',
            'target_category': category,
            'page_type': _page_type_value(metadata),
        }
    selected_category = runner.selected_shop_category_from_metadata(metadata) if hasattr(runner, 'selected_shop_category_from_metadata') else {}
    current_category = str(
        (selected_category.get('category') if isinstance(selected_category, dict) else '')
        or metadata.get('shop_column')
        or ''
    ).strip()
    if current_category == category:
        _mark_autonomous_category_entered(paths, category)
        return {
            'status': 'post_login_target_category_bootstrap_skipped',
            'executed': False,
            'reason': 'target_category_already_selected',
            'target_category': category,
            'current_category': current_category,
            'selected_category': selected_category if isinstance(selected_category, dict) else {},
        }
    command = _autonomous_category_command(dispatch, metadata, category)
    if not command:
        return {
            'status': 'post_login_target_category_bootstrap_failed',
            'executed': False,
            'reason': 'target_category_point_unavailable',
            'target_category': category,
            'page_type': _page_type_value(metadata),
            'category_switch_handoff': _category_switch_handoff(
                dispatch,
                metadata,
                category,
                'Target category is required immediately after entering the shop, but runner could not derive a safe category rail point.',
            ),
        }
    paths['command'].write_text(json.dumps(command, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    ok, blockers, normalized = validate_runner_command(command, dispatch)
    archived_command_path = _archive_consumed_command(paths, normalized if isinstance(normalized, dict) else command)
    if not ok:
        return {
            'status': 'post_login_target_category_bootstrap_rejected',
            'executed': False,
            'reason': 'target_category_command_rejected',
            'blockers': blockers,
            'target_category': category,
            'action': str(normalized.get('action') or ''),
            'archived_command_path': archived_command_path,
        }
    write_runner_event(paths['event'], _event_payload(
        dispatch,
        phase='purchase_preparation',
        screen_class=_page_type_value(metadata, default='shop_page'),
        status='post_login_target_category_bootstrap_started',
        recommended_actions=[],
        risk='low',
        extra={
            'action': normalized.get('action'),
            'reason': normalized.get('reason'),
            'target_category': category,
            'archived_command_path': archived_command_path,
            'autonomous_policy': 'runner enters the order target category before QQMA product navigation',
        },
    ))
    if _capture_can_fast_click(observation):
        result = _execute_known_point_command_fast(paths, normalized, observation)
    else:
        result = _execute_command(dispatch, paths, normalized, command_path=Path(archived_command_path))
    result['archived_command_path'] = archived_command_path
    status = str(result.get('status') or '')
    if status == 'store_page_action_executed':
        _mark_autonomous_category_entered(paths, category)
    return {
        'status': (
            'post_login_target_category_bootstrap_executed'
            if status == 'store_page_action_executed'
            else 'post_login_target_category_bootstrap_failed'
        ),
        'executed': status == 'store_page_action_executed',
        'target_category': category,
        'command': command,
        'result': result,
    }


def _json_from_stdout(stdout: str) -> dict[str, Any]:
    text = str(stdout or '').strip()
    if not text:
        return {}
    try:
        payload = json.loads(text)
        return payload if isinstance(payload, dict) else {}
    except Exception:
        decoder = json.JSONDecoder()
        last_payload: dict[str, Any] = {}
        last_end = -1
        for idx, ch in enumerate(text):
            if ch != '{':
                continue
            try:
                candidate, end = decoder.raw_decode(text, idx)
            except Exception:
                continue
            if isinstance(candidate, dict) and end >= last_end:
                last_payload = candidate
                last_end = end
        return last_payload


def _archive_consumed_command(paths: dict[str, Path], command: dict[str, Any]) -> str:
    command_path = paths['command']
    history_dir = paths.get('command_history') or command_path.parent / f'{command_path.stem}_history'
    history_dir.mkdir(parents=True, exist_ok=True)
    action = ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '_' for ch in str(command.get('action') or 'command'))
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    archived = history_dir / f'{stamp}_{action}.json'
    try:
        command_path.replace(archived)
    except FileNotFoundError:
        archived.write_text(json.dumps(command, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return str(archived)


def _startup_command_is_resumable(dispatch: dict[str, Any], paths: dict[str, Path]) -> bool:
    command_path = paths['command']
    if not command_path.exists():
        return False
    try:
        command = _load_command(command_path)
    except Exception:
        return False
    ok, _blockers, _normalized = validate_runner_command(command, dispatch)
    if not ok:
        return False

    newest_runner_context = 0.0
    for key in ('event', 'intervention_report'):
        path = paths.get(key)
        if isinstance(path, Path) and path.exists():
            newest_runner_context = max(newest_runner_context, path.stat().st_mtime)
    return newest_runner_context > 0 and command_path.stat().st_mtime >= newest_runner_context


def _logout_marker_path(paths: dict[str, Path]) -> Path:
    if isinstance(paths.get('logout_marker'), Path):
        return paths['logout_marker']
    event_path = paths.get('event') or paths.get('status') or paths.get('command')
    if isinstance(event_path, Path):
        stem = event_path.stem
        if stem.endswith('_runner_event'):
            stem = stem[:-len('_runner_event')]
        return event_path.with_name(f'{stem}_logout_marker.json')
    return Path('logout_marker.json')


def _payment_authorization_marker_path(paths: dict[str, Path]) -> Path:
    event_path = paths.get('event') or paths.get('status') or paths.get('command')
    if isinstance(event_path, Path):
        stem = event_path.stem
        if stem.endswith('_runner_event'):
            stem = stem[:-len('_runner_event')]
        return event_path.with_name(f'{stem}_payment_authorization_marker.json')
    return Path('payment_authorization_marker.json')


def _logout_completed(paths: dict[str, Path]) -> bool:
    try:
        payload = json.loads(_logout_marker_path(paths).read_text(encoding='utf-8'))
    except Exception:
        return False
    return (
        str(payload.get('action') or '') == 'logout_account'
        and bool(payload.get('verified_logout'))
    )


def _payment_authorization_completed(paths: dict[str, Path]) -> bool:
    try:
        payload = json.loads(_payment_authorization_marker_path(paths).read_text(encoding='utf-8'))
    except Exception:
        return False
    channel = str(payload.get('authorization_channel') or '')
    return (
        str(payload.get('status') or '') == 'store_page_action_executed'
        and str(payload.get('action') or '') == 'coordinate_click'
        and channel == 'qqma_visual_authorization_click'
        and bool(payload.get('executed'))
        and bool(payload.get('postcondition_verified'))
    )


def _payment_authorization_click_skipped(paths: dict[str, Path]) -> bool:
    try:
        payload = json.loads(_payment_authorization_marker_path(paths).read_text(encoding='utf-8'))
    except Exception:
        return False
    return (
        str(payload.get('status') or '') == 'store_page_action_executed'
        and str(payload.get('action') or '') == 'coordinate_click'
        and str(payload.get('authorization_channel') or '') == 'qqma_visual_authorization_click'
        and bool(payload.get('skip_click_execution'))
    )


def _dispatch_skip_final_authorization_click(dispatch: dict[str, Any]) -> bool:
    final_execution = dispatch.get('final_purchase_execution') if isinstance(dispatch.get('final_purchase_execution'), dict) else {}
    return bool(final_execution.get('skip_click_execution'))


def _dispatch_uses_validation_runtime_credentials(dispatch: dict[str, Any]) -> bool:
    credential_resolution = dispatch.get('credential_resolution') if isinstance(dispatch.get('credential_resolution'), dict) else {}
    return str(credential_resolution.get('owner') or '').strip() == 'validation_runtime_encrypted'


def _main_control_capture_enrich_with_ocr(
    dispatch: dict[str, Any],
    *,
    action: str = '',
    command: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> bool:
    if not _dispatch_uses_main_control_flow(dispatch):
        return True
    if str(action or '').strip() == 'logout_account':
        return True
    command = command if isinstance(command, dict) else {}
    payload = payload if isinstance(payload, dict) else {}
    decision = command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {}
    if (
        _page_type_value(decision, default='') == 'product_detail_page'
        and str(decision.get('target_type') or '').strip().lower() == 'buy_button'
    ):
        return True
    page_type = _page_type_value(payload, default=_page_type_value(decision))
    flow_state = payload.get('flow_state') if isinstance(payload.get('flow_state'), dict) else {}
    if page_type == 'payment_page':
        return True
    if bool(flow_state.get('authorization_button_visible')):
        return True
    if str(flow_state.get('authorization_result') or '').strip() in {'skip_click_completed', 'confirm_payment_executed'}:
        return True
    return False


def _skip_click_terminal_ready(dispatch: dict[str, Any], paths: dict[str, Path]) -> bool:
    return _payment_authorization_click_skipped(paths)


def _command_history_contains_action(paths: dict[str, Path], action: str) -> bool:
    target = str(action or '').strip()
    if not target:
        return False
    history_dir = paths.get('command_history')
    if not isinstance(history_dir, Path) or not history_dir.exists():
        return False
    for path in sorted(history_dir.glob('*.json')):
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            continue
        if str(payload.get('action') or '').strip() == target:
            return True
    return False


def _write_payment_authorization_marker(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    result: dict[str, Any],
    payload: dict[str, Any],
    *,
    post_action_capture: dict[str, Any] | None = None,
) -> bool:
    marker = _payment_authorization_marker_path(paths)
    flow_state = payload.get('flow_state') if isinstance(payload.get('flow_state'), dict) else {}
    skip_click_execution = bool(flow_state.get('skip_click_execution')) or _dispatch_skip_final_authorization_click(dispatch)
    authorization_button_visible = bool(flow_state.get('authorization_button_visible'))
    authorization_result = str(flow_state.get('authorization_result') or '').strip()
    if skip_click_execution and not authorization_button_visible and authorization_result not in {'skip_click_completed', 'confirm_payment_executed'}:
        return False
    authorization_channel = str(
        flow_state.get('authorization_channel')
        or ('live_final_purchase_execution' if bool(payload.get('executed')) or skip_click_execution else '')
    )
    postcondition: dict[str, Any] = {}
    if authorization_channel == 'qqma_visual_authorization_click' and not skip_click_execution:
        if not bool(payload.get('executed')) or not bool(flow_state.get('authorization_button_verified')):
            return False
        capture = post_action_capture if isinstance(post_action_capture, dict) else {}
        postcondition = {
            'verified': True,
            'final_judgment_owner': 'qqma',
            'verification_source': 'qqma_visual_authorization_click_execution',
            'backend_visual_verification': False,
            'declared_page_type': _page_type_value(flow_state, default='payment_page'),
            'screenshot_path': str(capture.get('screenshot_path') or payload.get('screenshot_path') or ''),
        }
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({
        'status': str(result.get('status') or ''),
        'action': str(result.get('action') or ''),
        'executed': bool(payload.get('executed')),
        'authorization_channel': authorization_channel,
        'authorization_result': 'confirm_payment_executed' if postcondition.get('verified') else authorization_result,
        'postcondition_verified': bool(postcondition.get('verified')),
        'postcondition': postcondition,
        'skip_click_execution': skip_click_execution,
        'recorded_at': datetime.now(timezone.utc).isoformat(),
        'flow_state': flow_state,
        'screenshot_path': str(payload.get('screenshot_path') or ''),
    }, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return True


def _logout_capture_verified(result: dict[str, Any]) -> bool:
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    screenshot_path = str(capture.get('screenshot_path') or '').strip()
    if not screenshot_path:
        return False
    return _looks_like_wotb_login_page(screenshot_path) or _looks_like_wotb_logged_out_start_page(screenshot_path)


def _write_logout_marker(paths: dict[str, Path], result: dict[str, Any]) -> None:
    marker = _logout_marker_path(paths)
    marker.parent.mkdir(parents=True, exist_ok=True)
    verified_logout = _logout_capture_verified(result)
    marker.write_text(json.dumps({
        'status': str(result.get('status') or ''),
        'action': str(result.get('action') or ''),
        'verified_logout': verified_logout,
        'recorded_at': datetime.now(timezone.utc).isoformat(),
        'post_action_capture': result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {},
    }, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _auto_terminal_command_after_verified_logout(dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any] | None:
    if not _logout_completed(paths):
        return None
    if _skip_click_terminal_ready(dispatch, paths):
        return {
            'schema_version': 'qqma_runner_command_v1',
            'task_id': str(dispatch.get('task_id') or ''),
            'source_order_id': str(dispatch.get('source_order_id') or ''),
            'action': 'finalize_purchase_success',
            'reason': 'runner verified logout after skip-click authorization boundary; close terminal state without waiting for another QQMA round',
            'operator_user_id': str(dispatch.get('operator_user_id') or '534612161'),
            'purchase_success_evidence': {'summary': 'authorization boundary verified; skip_click_execution=true; logout verified'},
        }
    if _payment_authorization_completed(paths):
        return {
            'schema_version': 'qqma_runner_command_v1',
            'task_id': str(dispatch.get('task_id') or ''),
            'source_order_id': str(dispatch.get('source_order_id') or ''),
            'action': 'finalize_purchase_success',
            'reason': 'runner verified logout after recorded payment execution; close terminal state without waiting for another QQMA round',
            'operator_user_id': str(dispatch.get('operator_user_id') or '534612161'),
            'purchase_success_evidence': {'summary': 'payment execution marker recorded; logout verified'},
        }
    return None


def _terminal_requires_logout(action: str) -> bool:
    return action in {'abort_with_report', 'finalize_purchase_success'}


def _execute_command(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    command: dict[str, Any],
    *,
    command_path: Path | None = None,
) -> dict[str, Any]:
    action = str(command.get('action') or '').strip()
    decision = command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {}
    if _terminal_requires_logout(action) and not _logout_completed(paths):
        report = command.get('report') if isinstance(command.get('report'), dict) else {}
        return {
            'status': 'logout_required_before_terminal',
            'action': action,
            'preferred_tool': 'logout_account',
            'reason': 'terminal command is blocked until runner-owned verified logout succeeds; dispatch logout_account now',
            'pending_terminal_status': str(command.get('terminal_status') or ('purchase_completed' if action == 'finalize_purchase_success' else 'aborted_by_qqma')),
            'report': report,
        }
    if action == 'abort_with_report':
        status = str(command.get('terminal_status') or 'aborted_by_qqma')
        report = command.get('report') if isinstance(command.get('report'), dict) else {}
        order_id = str(dispatch.get('source_order_id') or '').strip()
        terminal_reason = str(command.get('reason') or report.get('reason') or status)
        if status == TERMINAL_OUT_OF_STOCK_STATUS:
            target = str(dispatch.get('target_product_name') or '')
            price = str(dispatch.get('expected_usd_price') or dispatch.get('max_usd_price') or '')
            text = (
                f'QQMA 代充已中断：商品库存为 0\n'
                f'订单：{order_id}\n'
                f'商品：{target}\n'
                f'目标 USD：{price}\n'
                f'统一标记：out_of_stock_remaining_zero\n'
                f'证据：{report.get("evidence_text") or "剩余0"}\n'
                f'截图：{report.get("screenshot_path") or ""}'
            )
            sent = _notify_masters(text, order_id=order_id, source='qqma_recharge_out_of_stock')
            return {'status': status, 'action': action, 'report': report, 'master_notifications': sent}
        order = arsenal_orders.get_order(order_id)
        order_status = str(order.get('status') or '') if isinstance(order, dict) else ''
        report = _sanitize_abort_report_for_terminal(
            paths,
            report,
            command_reason=terminal_reason,
        )
        if not isinstance(order, dict) or order_status != arsenal_orders.QQMA_RECHARGE_ACTIVE_STATUS:
            if not isinstance(order, dict) and _dispatch_uses_validation_runtime_credentials(dispatch):
                return {
                    'status': status,
                    'action': action,
                    'report': report,
                    'order_status': '',
                    'manual_handoff_required': False,
                    'stale_order_missing': False,
                    'validation_dispatch_without_order': True,
                    'non_actionable_order_status': '',
                    'master_notifications': [],
                    'reason': terminal_reason,
                    'order_lifecycle_note': 'validation_runtime_encrypted dispatch has no persistent order record; suppress validation handoff notification',
                }
            return {
                'status': status,
                'action': action,
                'report': report,
                'order_status': order_status,
                'manual_handoff_required': False,
                'stale_order_missing': not isinstance(order, dict),
                'non_actionable_order_status': order_status,
                'master_notifications': [],
                'reason': terminal_reason,
                'order_lifecycle_note': 'source order is not an active QQMA recharge order; suppress stale recharge handoff notification',
            }
        target = str(dispatch.get('target_product_name') or report.get('target_product_name') or '')
        price = str(dispatch.get('expected_usd_price') or dispatch.get('max_usd_price') or report.get('target_usd') or '')
        reason = terminal_reason
        text = (
            f'QQMA 代充已登出并转人工接手：{order_id}\n'
            f'商品：{target}\n'
            f'目标 USD：{price}\n'
            f'当前订单状态：{order_status or "unknown"}\n'
            f'原因：{reason[:300]}\n'
            '订单未自动取消，等待人工处理。'
        )
        return {
            'status': status,
            'action': action,
            'report': report,
            'order_status': order_status,
            'manual_handoff_required': True,
            'master_notifications': _notify_masters(text, order_id=order_id, source='qqma_recharge_manual_handoff_after_abort'),
        }
    if action in {'retry_login', 'submit_login_controls'}:
        return {
            'status': 'login_action_disabled_for_monitor_session',
            'action': action,
            'reason': 'login is owned by the autonomous runner started at order dispatch time',
        }
    if action == 'finalize_purchase_success':
        skip_click_verified = _skip_click_terminal_ready(dispatch, paths)
        if skip_click_verified:
            order_id = str(dispatch.get('source_order_id') or '').strip()
            evidence = command.get('purchase_success_evidence') if isinstance(command.get('purchase_success_evidence'), dict) else {}
            note = (
                'QQMA 授权页核对完成：已核对商品/USD/授权按钮，skip_click_execution 跳过最终授权点击，'
                'runner 已关闭 Steam 页面并完成登出；未发生真实购买。'
            )
            try:
                order = arsenal_orders.cancel_order(order_id, str(command.get('operator_user_id') or dispatch.get('operator_user_id') or '534612161'), note)
            except arsenal_orders.ArsenalOrderError:
                order = {'status': 'unknown'}
            master_text = (
                f'QQMA 代充授权页跳过点击收口：{order_id}\n'
                f'商品：{dispatch.get("target_product_name")}\n'
                f'目标 USD：{dispatch.get("expected_usd_price") or dispatch.get("max_usd_price")}\n'
                '结果：QQMA 已确认授权页信号；live 通道 skip_click_execution 跳过 Steam 授权点击，已关闭 Steam 页面并登出；订单未标记完成。\n'
                f'证据：{evidence.get("summary") or evidence.get("screen_text") or "authorization_click_skipped"}'
            )
            return {
                'status': TERMINAL_AUTHORIZATION_CLICK_SKIPPED_STATUS,
                'action': action,
                'order_status': str(order.get('status') or ''),
                'master_notifications': _notify_masters(master_text, order_id=order_id, source='qqma_recharge_authorization_click_skipped'),
                'next_queue_dispatch': qqma_recharge_queue.dispatch_next_queued_order(
                    operator_user_id=str(command.get('operator_user_id') or dispatch.get('operator_user_id') or '534612161'),
                    exclude_order_id=order_id,
                ),
            }
        if not _payment_authorization_completed(paths):
            return {
                'status': 'purchase_completion_blocked_without_payment_execution',
                'action': action,
                'preferred_tool': 'abort_with_report',
                'reason': 'finalize_purchase_success requires a recorded executed payment-boundary coordinate_click; terminal recovery is runner-owned',
            }
        order_id = str(dispatch.get('source_order_id') or '').strip()
        evidence = command.get('purchase_success_evidence') if isinstance(command.get('purchase_success_evidence'), dict) else {}
        note = (
            'QQMA 自动确认购买完成；'
            f"success_evidence={str(evidence.get('summary') or evidence.get('screen_text') or 'purchase_success')[:180]}"
        )
        order = arsenal_orders.complete_order(order_id, str(command.get('operator_user_id') or dispatch.get('operator_user_id') or '534612161'), note)
        master_text = (
            f'QQMA 代充购买完成，订单已标记完成：{order_id}\n'
            f'商品：{dispatch.get("target_product_name")}\n'
            f'目标 USD：{dispatch.get("expected_usd_price") or dispatch.get("max_usd_price")}\n'
            f'证据：{evidence.get("summary") or evidence.get("screen_text") or "purchase_success"}'
        )
        user_text = (
            f'你的铁血军火库订单已完成：{order_id}\n'
            '已安全登出，邮箱凭据也清除干净啦。\n\n'
            '感谢车长的光临喵～Alyx 很开心，期待下次继续为你服务！\n'
            '[[sticker:thanks]]'
        )
        return {
            'status': TERMINAL_PURCHASE_COMPLETED_STATUS,
            'action': action,
            'order_status': str(order.get('status') or ''),
            'master_notifications': _notify_masters(master_text, order_id=order_id, source='qqma_recharge_purchase_completed'),
            'user_notification': _notify_order_user(order, user_text, source='qqma_recharge_user_purchase_completed'),
            'next_queue_dispatch': qqma_recharge_queue.dispatch_next_queued_order(
                operator_user_id=str(command.get('operator_user_id') or dispatch.get('operator_user_id') or '534612161'),
                exclude_order_id=order_id,
            ),
        }
    if action in SAFE_ACTION_REQUIRED_COMMANDS:
        result = _run_windows_safe_action(command)
        report = {
            'status': 'safe_action_executed' if result.returncode == 0 else 'safe_action_failed',
            'action': action,
            'returncode': result.returncode,
            'stdout_tail': result.stdout[-1000:],
            'stderr_tail': result.stderr[-1000:],
        }
        if result.returncode == 0:
            post_action_capture = _safe_action_post_capture(paths)
            metadata = _load_observation_metadata(post_action_capture)
            if metadata:
                runner = _load_store_page_runner()
                metadata = _infer_store_runner_page_type(runner, metadata, target_product_name=dispatch.get('target_product_name') or '')
                post_action_capture['page_type'] = str(
                    metadata.get('page_type')
                    or post_action_capture.get('page_type')
                    or 'unknown'
                )
            report['post_action_capture'] = post_action_capture
        return report
    if action in RUNNER_OBSERVED_STORE_COMMANDS:
        result = _run_windows_store_page_action(paths, command_path or paths['command'])
        payload = _json_from_stdout(result.stdout)
        report = {
            'status': 'store_page_action_executed' if result.returncode == 0 else 'store_page_action_failed',
            'action': action,
            'returncode': result.returncode,
            'flow_state_path': str(paths.get('flow_state') or ''),
            'stdout_tail': result.stdout[-1000:],
            'stderr_tail': result.stderr[-1000:],
        }
        write_payment_marker = False
        if payload:
            payload = _normalize_page_type_owner(payload)
            # Preserve the executor outcome across the observation bridge. A
            # fresh image is not evidence that a rejected click was executed.
            report['ok'] = bool(payload.get('ok', result.returncode == 0))
            report['executed'] = bool(payload.get('executed'))
            report['blockers'] = list(payload.get('blockers') or [])
            report['reason'] = str(payload.get('reason') or '; '.join(str(item) for item in report['blockers']))
            report['store_action'] = {
                'page_type': _page_type_value(payload, default=''),
                'requires_post_action_screenshot': bool(payload.get('requires_post_action_screenshot', True)),
                'screenshot_path': str(payload.get('screenshot_path') or ''),
                'scroll_method': str(payload.get('scroll_method') or ''),
                'executed': bool(payload.get('executed')),
            }
            flow_state = payload.get('flow_state') if isinstance(payload.get('flow_state'), dict) else {}
            post_buy_reveal = flow_state.get('post_buy_payment_reveal') if isinstance(flow_state.get('post_buy_payment_reveal'), dict) else {}
            if post_buy_reveal:
                report['store_action']['post_buy_payment_reveal'] = post_buy_reveal
            post_variant_reveal = flow_state.get('post_variant_payment_reveal') if isinstance(flow_state.get('post_variant_payment_reveal'), dict) else {}
            if post_variant_reveal:
                report['store_action']['post_variant_payment_reveal'] = post_variant_reveal
            post_switch_reveal = flow_state.get('post_switch_payment_reveal') if isinstance(flow_state.get('post_switch_payment_reveal'), dict) else {}
            if post_switch_reveal:
                report['store_action']['post_switch_payment_reveal'] = post_switch_reveal
            write_payment_marker = (
                action == 'coordinate_click'
                and result.returncode == 0
                and (
                    (
                        _page_type_value(decision, default='') == 'product_detail_page'
                        and str(decision.get('target_type') or '').strip().lower() == 'buy_button'
                    )
                    or _page_type_value(decision, default='') == 'payment_page'
                )
                and (
                    bool(payload.get('executed'))
                    or bool(flow_state.get('skip_click_execution'))
                    or _dispatch_skip_final_authorization_click(dispatch)
                )
            )
        if result.returncode == 0:
            reusable_followup = _reusable_runner_followup_capture(payload if isinstance(payload, dict) else {})
            if reusable_followup:
                report['post_action_capture'] = reusable_followup
            else:
                enrich_with_ocr = _main_control_capture_enrich_with_ocr(
                    dispatch,
                    action=action,
                    command=command,
                    payload=payload if isinstance(payload, dict) else {},
                )
                report['post_action_capture'] = _observe_current_page(
                    paths,
                    target_product_name=dispatch.get('target_product_name'),
                    enrich_with_ocr=enrich_with_ocr,
                )
            if write_payment_marker:
                _write_payment_authorization_marker(
                    dispatch,
                    paths,
                    report,
                    payload,
                    post_action_capture=report.get('post_action_capture'),
                )
            if action == 'logout_account':
                _write_logout_marker(paths, report)
                terminal_command = _auto_terminal_command_after_verified_logout(dispatch, paths)
                if terminal_command:
                    terminal_result = _execute_command(dispatch, paths, terminal_command)
                    report['auto_terminal_result'] = terminal_result
                    report['status'] = str(terminal_result.get('status') or report['status'])
        return report
    return {'status': 'command_ignored', 'action': action}


def _recommended_actions_after_result(result: dict[str, Any]) -> list[str]:
    status = str(result.get('status') or '')
    action = str(result.get('action') or '')
    page_type = _page_type_value(
        result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {},
        default=_page_type_value(result),
    )
    if status in {TERMINAL_OUT_OF_STOCK_STATUS, TERMINAL_PURCHASE_COMPLETED_STATUS, TERMINAL_AUTHORIZATION_CLICK_SKIPPED_STATUS}:
        return []
    if status == 'logout_required_before_terminal':
        return ['logout_account']
    if status == 'post_login_not_ready':
        return ['waiting'] if page_type == 'loading_page' else ['coordinate_click', 'abort_with_report']
    if status == 'aborted_by_qqma':
        return []
    if status.endswith('_failed') or status in {'command_ignored'}:
        return ['abort_with_report']
    if action == 'logout_account':
        return []
    if action in RUNNER_OBSERVED_STORE_COMMANDS:
        if page_type == 'loading_page':
            return ['waiting']
        return ['select_product', 'select_product_variant', 'coordinate_click', 'scroll_store', 'logout_account', 'abort_with_report']
    if action in SAFE_ACTION_REQUIRED_COMMANDS:
        if page_type == 'loading_page':
            return ['waiting']
        return ['coordinate_click', 'scroll_store', 'logout_account', 'abort_with_report']
    if page_type == 'loading_page':
        return ['waiting']
    return ['coordinate_click', 'scroll_store', 'logout_account', 'abort_with_report']


def _is_terminal_command_result(result: dict[str, Any]) -> bool:
    return str(result.get('status') or '') in {
        'aborted_by_qqma',
        TERMINAL_OUT_OF_STOCK_STATUS,
        TERMINAL_PURCHASE_COMPLETED_STATUS,
        TERMINAL_AUTHORIZATION_CLICK_SKIPPED_STATUS,
    }


def _load_legacy_selection_snapshot(paths: dict[str, Path]) -> dict[str, Any]:
    page_fact = _load_page_fact(paths)
    flow_state = _load_flow_state(paths)
    if page_fact or flow_state:
        page_type = _page_type_value(page_fact, default=_page_type_value(flow_state))
        return {
            'ok': True,
            'action': 'observe_current_page',
            'page_type': page_type,
            'metadata_path': str(page_fact.get('metadata_path') or ''),
            'screenshot_path': str(page_fact.get('image_path') or ''),
            'flow_state': flow_state,
            'page_fact': page_fact,
        }
    try:
        legacy_path = paths.get('store_action_result')
        if not isinstance(legacy_path, Path) or not legacy_path.exists():
            return {}
        if not isinstance(legacy_path, Path):
            return {}
        payload = json.loads(legacy_path.read_text(encoding='utf-8'))
        return _normalize_page_type_owner(payload) if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _base_selection_state(page_type: str) -> dict[str, Any]:
    normalized_page_type = str(page_type or 'unknown')
    return {
        'ok': True,
        'page_type': normalized_page_type,
        'blockers': [],
        'payment_gate_policy': 'agent_verified_dual_signal_required',
        'current_target_contract': 'current_page_coordinate_targets_only',
        'planned_at': datetime.now(timezone.utc).isoformat(),
    }


def _runner_labels_match_or_local(runner: Any, left: object, right: object) -> bool:
    matcher = getattr(runner, 'labels_match', None)
    if callable(matcher):
        return bool(matcher(left, right))
    left_text = str(left or '').strip()
    right_text = str(right or '').strip()
    if not left_text or not right_text:
        return False
    left_base = re.sub(r'\s*x\d+\b', '', left_text, flags=re.IGNORECASE).strip()
    right_base = re.sub(r'\s*x\d+\b', '', right_text, flags=re.IGNORECASE).strip()
    if left_base != right_base:
        return False
    left_qty = re.search(r'x(\d+)\b', left_text, flags=re.IGNORECASE)
    right_qty = re.search(r'x(\d+)\b', right_text, flags=re.IGNORECASE)
    if left_qty:
        return bool(right_qty) and left_qty.group(1) == right_qty.group(1)
    return True


def _runner_prices_equal_or_local(runner: Any, left: object, right: object) -> bool:
    comparer = getattr(runner, '_prices_equal', None)
    if callable(comparer):
        return bool(comparer(left, right))
    return str(left or '').strip() == str(right or '').strip()


def _facts_only_shop_candidate(
    dispatch: dict[str, Any],
    candidate: dict[str, Any],
    runner: Any,
) -> dict[str, Any]:
    enriched = dict(candidate)
    source = str(enriched.get('source') or '')
    if source == 'visual_ocr_shop_title_usd_card':
        enriched['name_signal'] = True
        enriched['price_signal'] = True
    if source == 'visual_ocr_shop_title_anchor':
        enriched['title_anchor_signal'] = True
    target_name = str(dispatch.get('target_product_name') or '')
    observed_name = str(enriched.get('product_name') or enriched.get('name') or '')
    if target_name and observed_name and _runner_labels_match_or_local(runner, target_name, observed_name):
        enriched['target_title_visible'] = True
    return enriched


def _facts_only_shop_match_score(
    dispatch: dict[str, Any],
    candidate: dict[str, Any],
    runner: Any,
) -> tuple[int, int, int, int]:
    target_name = str(dispatch.get('target_product_name') or '')
    observed_name = str(candidate.get('product_name') or candidate.get('name') or '')
    price_text = candidate.get('price_text') or candidate.get('price_usd') or candidate.get('usd_price')
    center = _point_from_candidate(candidate) or [0, 0]
    return (
        1 if target_name and observed_name and _runner_labels_match_or_local(runner, target_name, observed_name) else 0,
        1 if _runner_prices_equal_or_local(runner, price_text, dispatch.get('expected_usd_price') or dispatch.get('max_usd_price')) else 0,
        1 if candidate.get('title_anchor_signal') or candidate.get('requires_detail_usd_verification') else 0,
        int(center[1]),
    )


def _facts_only_shop_or_product_plan(dispatch: dict[str, Any], metadata: dict[str, Any], runner: Any) -> dict[str, Any]:
    page_type = _page_type_value(metadata, default='shop_page')
    plan = _base_selection_state(page_type)
    raw_candidates = metadata.get('products') if isinstance(metadata.get('products'), list) else []
    candidates: list[dict[str, Any]] = []
    for candidate in raw_candidates:
        if not isinstance(candidate, dict):
            continue
        enriched = _facts_only_shop_candidate(dispatch, candidate, runner)
        if not _point_from_candidate(enriched):
            continue
        candidates.append(enriched)
    plan['candidates'] = candidates
    if candidates:
        plan['matched_candidate'] = max(
            candidates,
            key=lambda candidate: _facts_only_shop_match_score(dispatch, candidate, runner),
        )
        plan['next_command'] = 'select_product'
    return plan


def _facts_only_detail_plan(dispatch: dict[str, Any], metadata: dict[str, Any], runner: Any) -> dict[str, Any]:
    plan = _base_selection_state(_page_type_value(metadata, default='product_detail_page'))
    image_path = str(metadata.get('image_path') or metadata.get('screenshot_path') or '')
    words = runner._ocr_words_from_metadata(metadata)
    size = runner.image_size(image_path)
    candidates: list[dict[str, Any]] = []
    for candidate in runner.visual_detail_variant_candidates_from_ocr_words(words, image_size_value=size):
        if not isinstance(candidate, dict):
            continue
        enriched = dict(candidate)
        enriched['variant_inspection_signal'] = True
        enriched['product_name'] = str(candidate.get('product_name') or dispatch.get('target_product_name') or '')
        candidates.append(enriched)
    matched = runner.visual_target_detail_variant_candidate(dispatch, metadata)
    if isinstance(matched, dict):
        matched = {**matched, 'variant_inspection_signal': True}
    buy_candidate = runner.visual_target_detail_buy_candidate(dispatch, metadata)
    if isinstance(buy_candidate, dict):
        buy_enriched = {**buy_candidate, 'name_signal': True, 'price_signal': True}
        if not any(_points_near(_point_from_candidate(item), _point_from_candidate(buy_enriched)) for item in candidates):
            candidates.append(buy_enriched)
        if matched is None:
            matched = buy_enriched
    plan['candidates'] = candidates
    plan['matched_candidate'] = matched
    return plan


def _facts_only_payment_plan(dispatch: dict[str, Any], metadata: dict[str, Any], runner: Any) -> dict[str, Any]:
    plan = _base_selection_state('payment_page')
    image_path = str(metadata.get('image_path') or metadata.get('screenshot_path') or '')
    expected_price = dispatch.get('expected_usd_price')
    if expected_price in (None, ''):
        expected_price = dispatch.get('max_usd_price')
    authorize_visible = _steam_authorize_button_visible(metadata)
    plan['authorization_button_visible'] = authorize_visible
    size = None
    image_size = getattr(runner, 'image_size', None)
    if callable(image_size):
        try:
            size = image_size(image_path)
        except Exception:
            size = None
    if not size and image_path:
        try:
            from PIL import Image
            with Image.open(image_path) as image:
                size = image.size
        except Exception:
            size = None
    if size:
        relative_center = [round(size[0] * 0.86), round(size[1] * 0.73)]
    else:
        relative_center = [1115, 735]
    matched_candidate = {
        'product_name': str(dispatch.get('target_product_name') or ''),
        'relative_center': relative_center,
    }
    if expected_price is not None:
        matched_candidate['price_text'] = f'${float(expected_price):.2f} USD'
    plan['matched_candidate'] = matched_candidate
    return plan


def _detail_surface_treated_as_push_detail(dispatch: dict[str, Any]) -> bool:
    return any(
        str(dispatch.get(key) or '').strip() in {'push', 'garage_right_promo_panel'}
        for key in ('product_category', 'ingame_shop_category_hint', 'store_entry_hint')
    )


def _command_history_mentions_page_type(paths: dict[str, Path] | None, *page_types: str) -> bool:
    if not isinstance(paths, dict):
        return False
    wanted = {str(page_type or '').strip() for page_type in page_types if str(page_type or '').strip()}
    if not wanted:
        return False
    history_dir = paths.get('command_history')
    if not isinstance(history_dir, Path) or not history_dir.exists():
        return False
    for path in sorted(history_dir.glob('*.json')):
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            continue
        candidates: list[dict[str, Any]] = []
        if isinstance(payload, dict):
            candidates.append(payload)
            nested = payload.get('agent_decision')
            if isinstance(nested, dict):
                candidates.append(nested)
            nested = payload.get('flow_state')
            if isinstance(nested, dict):
                candidates.append(nested)
        if any(_page_type_value(candidate, default='').strip() in wanted for candidate in candidates):
            return True
    return False


def _product_surface_has_next_switch(metadata: dict[str, Any]) -> bool:
    if not isinstance(metadata, dict):
        return False
    ocr_text = str(metadata.get('ocr_text') or '').casefold()
    if any(token in ocr_text for token in ('下一个', '下一页', 'next')):
        return True
    dots = metadata.get('pager_dots') if isinstance(metadata.get('pager_dots'), list) else []
    if len(dots) >= 2:
        return True
    return False


def _canonicalize_product_surface_page_type(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    paths: dict[str, Path] | None = None,
) -> dict[str, Any]:
    normalized = _normalize_page_type_owner(metadata, default='')
    page_type = _page_type_value(normalized, default='').strip()
    if page_type not in {'product_detail_page', 'product_popup', 'push_product_page'}:
        return normalized
    if _command_history_mentions_page_type(paths, 'shop_page'):
        normalized['page_type'] = 'product_detail_page'
        normalized['screen_surface_contract'] = 'post_shop_detail_page'
        return normalized
    if _detail_surface_treated_as_push_detail(dispatch) and _product_surface_has_next_switch(normalized):
        normalized['page_type'] = 'push_product_page'
        normalized['screen_surface_contract'] = 'pre_shop_push_product_page'
        return normalized
    normalized['page_type'] = 'product_popup'
    normalized['screen_surface_contract'] = 'pre_shop_product_popup'
    return normalized


def _current_selection_state(dispatch: dict[str, Any], metadata: dict[str, Any], paths: dict[str, Path] | None = None) -> dict[str, Any]:
    metadata = _canonicalize_product_surface_page_type(dispatch, metadata, paths)
    metadata = _normalize_page_type_owner(metadata)
    runner = _load_store_page_runner()
    page_type = _page_type_value(metadata, default='').strip()
    if page_type == 'shop_page':
        plan = _facts_only_shop_or_product_plan(dispatch, metadata, runner)
        if isinstance(plan, dict) and plan.get('candidates') == []:
            plan = dict(plan)
            plan.pop('candidates', None)
        return plan
    if page_type == 'product_detail_page':
        return _facts_only_detail_plan(dispatch, metadata, runner)
    if page_type == 'push_product_page':
        return _facts_only_detail_plan(dispatch, metadata, runner)
    if page_type == 'payment_page':
        return _facts_only_payment_plan(dispatch, metadata, runner)
    planner = _load_purchase_planner()
    return asdict(planner.build_plan(dispatch, metadata))


def _strip_store_stage_planner_guidance(metadata: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(plan, dict):
        return {}
    metadata = _normalize_page_type_owner(metadata, default='')
    plan = _normalize_page_type_owner(plan, default='')
    page_type = _page_type_value(metadata, default=_page_type_value(plan, default='')).strip()
    if page_type not in {'shop_page', 'push_product_page', 'product_detail_page'}:
        return dict(plan)
    sanitized = dict(plan)
    sanitized.setdefault('page_type', page_type)
    sanitized.setdefault('current_target_contract', 'current_page_coordinate_targets_only')
    sanitized.pop('next_command', None)
    sanitized.pop('reason', None)
    if page_type == 'shop_page':
        sanitized.pop('candidates', None)
        sanitized.pop('matched_candidate', None)
    return sanitized


def _write_current_selection_state(paths: dict[str, Path], metadata: dict[str, Any], plan: dict[str, Any]) -> None:
    plan = _strip_store_stage_planner_guidance(metadata, plan)
    _write_page_fact(paths, _normalize_page_type_owner(metadata))
    _write_flow_state(paths, _normalize_page_type_owner(metadata), plan)


def _current_terminal_page_context(paths: dict[str, Path]) -> tuple[str, str]:
    flow_state = _load_flow_state(paths)
    page_type = _page_type_value(flow_state, default='').strip()
    reason = str(flow_state.get('reason') or '').strip()
    nested_flow_state = flow_state.get('flow_state') if isinstance(flow_state.get('flow_state'), dict) else {}
    if not reason and nested_flow_state:
        reason = str(nested_flow_state.get('reason') or '').strip()
    if page_type:
        return page_type, reason
    try:
        logout_payload = json.loads(_logout_marker_path(paths).read_text(encoding='utf-8'))
    except Exception:
        logout_payload = {}
    capture = logout_payload.get('post_action_capture') if isinstance(logout_payload.get('post_action_capture'), dict) else {}
    return _page_type_value(capture, default='').strip(), reason


def _sanitize_abort_report_for_terminal(
    paths: dict[str, Path],
    report: dict[str, Any],
    *,
    command_reason: str,
) -> dict[str, Any]:
    sanitized = dict(report) if isinstance(report, dict) else {}
    original_reason = str(sanitized.get('reason') or '').strip()
    last_page_type = str(sanitized.get('last_page_type') or '').strip()
    current_page_type, current_page_reason = _current_terminal_page_context(paths)
    effective_page_type = current_page_type or last_page_type
    if effective_page_type != 'login_page':
        if current_page_type and not sanitized.get('last_page_type'):
            sanitized['last_page_type'] = current_page_type
        return sanitized

    search_exhausted = any(
        token in text
        for text in (original_reason, command_reason)
        for token in ('shop columns exhausted', 'no dual-signal product match')
    )
    no_purchase_confirmed = any(
        'No purchase or Steam authorization was confirmed.' in text
        for text in (original_reason, command_reason)
    )
    reason_parts = ['Runner-owned logout completed; current terminal page is login_page.']
    if search_exhausted:
        reason_parts.append('Shop search ended without a verified target product/USD match before logout.')
    if current_page_reason:
        reason_parts.append(f'Current page OCR/flow_state: {current_page_reason}.')
    if search_exhausted or no_purchase_confirmed:
        reason_parts.append('No purchase or Steam authorization was confirmed.')
    sanitized['reason'] = ' '.join(reason_parts)
    sanitized['last_page_type'] = 'login_page'
    return sanitized


def _latest_observation(last_result: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(last_result, dict):
        return {}
    for key in ('post_action_capture', 'store_action'):
        value = last_result.get(key)
        if isinstance(value, dict) and (value.get('screenshot_path') or value.get('metadata_path') or value.get('page_type')):
            return _normalize_page_type_owner(value)
    return {}


def _load_observation_metadata(observation: dict[str, Any]) -> dict[str, Any]:
    observation = _normalize_local_artifact_paths(_normalize_page_type_owner(observation))
    metadata_path = _local_artifact_path(str(observation.get('metadata_path') or ''))
    if metadata_path and metadata_path.exists():
        try:
            payload = json.loads(metadata_path.read_text(encoding='utf-8'))
            if isinstance(payload, dict):
                return _normalize_local_artifact_paths(_normalize_page_type_owner(payload))
        except Exception:
            pass
    metadata: dict[str, Any] = {}
    if observation.get('page_type'):
        metadata['page_type'] = _page_type_value(observation)
    if observation.get('screenshot_path'):
        local_image = _local_artifact_path(str(observation.get('screenshot_path') or ''))
        metadata['image_path'] = str(local_image or observation.get('screenshot_path') or '')
    if observation.get('metadata_path'):
        metadata['metadata_path'] = str(observation.get('metadata_path') or '')
    return metadata


def _load_observation_metadata_raw(observation: dict[str, Any]) -> dict[str, Any]:
    observation = _normalize_local_artifact_paths(_normalize_page_type_owner(observation))
    metadata_path = _local_artifact_path(str(observation.get('metadata_path') or ''))
    if metadata_path and metadata_path.exists():
        try:
            payload = json.loads(metadata_path.read_text(encoding='utf-8'))
        except Exception:
            payload = {}
        if isinstance(payload, dict):
            return _normalize_local_artifact_paths(_normalize_page_type_owner(payload))
    metadata: dict[str, Any] = {}
    if observation.get('page_type'):
        metadata['page_type'] = _page_type_value(observation)
    if observation.get('screenshot_path'):
        local_image = _local_artifact_path(str(observation.get('screenshot_path') or ''))
        metadata['image_path'] = str(local_image or observation.get('screenshot_path') or '')
    if observation.get('metadata_path'):
        metadata['metadata_path'] = str(observation.get('metadata_path') or '')
    return metadata


def _page_fact_from_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    metadata = _normalize_page_type_owner(metadata)
    page_type = _qqma_visible_page_type(_page_type_value(metadata).strip())
    page_fact = {
        'page_type': page_type,
        'image_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
        'metadata_path': str(metadata.get('metadata_path') or ''),
        'window_rect': metadata.get('window_rect'),
        'image_size': metadata.get('image_size'),
        'qqma_visual_page_type': str(metadata.get('qqma_visual_page_type') or ''),
        'page_type_source': str(metadata.get('page_type_source') or ''),
        'observed_at': datetime.now(timezone.utc).isoformat(),
    }
    return {
        key: value for key, value in page_fact.items()
        if value not in ('', None, [], {})
    }


def _write_page_fact(paths: dict[str, Path], metadata: dict[str, Any]) -> None:
    path = paths.get('page_fact')
    if not isinstance(path, Path):
        return
    payload = _page_fact_from_metadata(metadata)
    persist_current_capture(paths, payload)


def _load_page_fact(paths: dict[str, Path]) -> dict[str, Any]:
    path = paths.get('page_fact')
    if not isinstance(path, Path) or not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return _normalize_page_type_owner(payload) if isinstance(payload, dict) else {}


def _main_control_ocr_text_blocks(metadata: dict[str, Any], *, limit: int = 48) -> list[dict[str, Any]]:
    words = metadata.get('ocr_words') if isinstance(metadata.get('ocr_words'), list) else []
    blocks: list[dict[str, Any]] = []
    for word in words:
        if not isinstance(word, dict):
            continue
        text = str(word.get('text') or '').strip()
        if not text:
            continue
        try:
            left = int(word.get('left') or 0)
            top = int(word.get('top') or 0)
            width = int(word.get('width') or 0)
            height = int(word.get('height') or 0)
        except Exception:
            continue
        if width <= 0 or height <= 0:
            continue
        block = {
            'text': text,
            'bbox': [left, top, width, height],
            'relative_center': [left + round(width / 2), top + round(height / 2)],
        }
        confidence = word.get('confidence')
        if confidence not in ('', None):
            try:
                block['confidence'] = round(float(confidence), 2)
            except Exception:
                pass
        blocks.append(block)
        if len(blocks) >= limit:
            break
    return blocks


def _main_control_page_context(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    plan: dict[str, Any],
    paths: dict[str, Path],
) -> dict[str, Any]:
    metadata = _canonicalize_product_surface_page_type(dispatch, metadata, paths)
    metadata = _normalize_page_type_owner(metadata)
    plan = _normalize_page_type_owner(plan)
    raw_runner_page_type = _page_type_value(metadata, default=_page_type_value(plan)).strip() or 'unknown'
    screenshot_path = str(metadata.get('image_path') or metadata.get('screenshot_path') or '')
    ocr_text = str(metadata.get('ocr_text') or '').lower()
    runner = _load_store_page_runner()
    try:
        detail_variant = runner.visual_target_detail_variant_candidate(dispatch, metadata)
    except Exception:
        detail_variant = None
    try:
        detail_buy = runner.visual_target_detail_buy_candidate(dispatch, metadata)
    except Exception:
        detail_buy = None
    matched = plan.get('matched_target') if isinstance(plan.get('matched_target'), dict) else {}
    login_page_visual = bool(
        screenshot_path
        and (_looks_like_wotb_login_page(screenshot_path) or _looks_like_wotb_logged_out_start_page(screenshot_path))
    )
    page_type = raw_runner_page_type
    if page_type == 'unknown' and login_page_visual:
        page_type = 'login_page'
    detail_context = bool(
        page_type in {'push_product_page', 'product_detail_page'}
        or isinstance(detail_variant, dict)
        or isinstance(detail_buy, dict)
    )
    payment_page_like = bool(
        raw_runner_page_type == 'unknown'
        and not detail_context
        and matched
        and ('$' in ocr_text or 'usd' in ocr_text)
    )
    return {
        'page_type': _qqma_visible_page_type(page_type),
        'raw_page_type': _qqma_visible_page_type(raw_runner_page_type),
        'detail_context': detail_context,
        'detail_variant_visible': isinstance(detail_variant, dict),
        'detail_buy_visible': isinstance(detail_buy, dict),
        'payment_page_like': payment_page_like,
        'logout_pending_after_skip_click': _payment_authorization_click_skipped(paths) and not _logout_completed(paths),
        'detail_variant_candidate': detail_variant if isinstance(detail_variant, dict) else {},
        'detail_buy_candidate': detail_buy if isinstance(detail_buy, dict) else {},
    }


def _flow_state_from_plan(metadata: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    metadata = _normalize_page_type_owner(metadata)
    plan = _normalize_page_type_owner(plan)
    page_type = _qqma_visible_page_type(_page_type_value(metadata, default=_page_type_value(plan)).strip())
    flow_state: dict[str, Any] = {
        'page_type': page_type,
        'payment_gate_policy': str(plan.get('payment_gate_policy') or 'agent_verified_dual_signal_required'),
        'current_target_contract': str(plan.get('current_target_contract') or 'current_page_coordinate_targets_only'),
        'observed_at': datetime.now(timezone.utc).isoformat(),
    }
    blockers = plan.get('blockers') if isinstance(plan.get('blockers'), list) else []
    if blockers:
        flow_state['blockers'] = list(blockers)
    matched_candidate = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    if matched_candidate and page_type in {'push_product_page', 'product_detail_page', 'payment_page'}:
        flow_state['matched_target'] = {
            key: matched_candidate.get(key)
            for key in ('product_name', 'price_text', 'price_usd', 'usd_price', 'relative_center', 'center', 'click_point', 'variant_label', 'quantity')
            if key in matched_candidate and matched_candidate.get(key) not in ('', None, [], {})
        }
    if 'authorization_button_visible' in plan:
        flow_state['authorization_button_visible'] = bool(plan.get('authorization_button_visible'))
    for key in ('post_variant_payment_reveal', 'post_buy_payment_reveal', 'post_switch_payment_reveal'):
        reveal = plan.get(key) if isinstance(plan.get(key), dict) else {}
        if reveal:
            flow_state[key] = dict(reveal)
    return flow_state


def _write_flow_state(paths: dict[str, Path], metadata: dict[str, Any], plan: dict[str, Any]) -> None:
    path = paths.get('flow_state')
    if not isinstance(path, Path):
        return
    payload = dict(plan) if isinstance(plan, dict) and ('matched_target' in plan or 'current_target_contract' in plan) else _flow_state_from_plan(metadata, plan if isinstance(plan, dict) else {})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _load_flow_state(paths: dict[str, Path]) -> dict[str, Any]:
    path = paths.get('flow_state')
    if not isinstance(path, Path) or not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return _normalize_page_type_owner(payload) if isinstance(payload, dict) else {}


def _current_flow_state(dispatch: dict[str, Any], metadata: dict[str, Any], paths: dict[str, Path] | None = None) -> dict[str, Any]:
    plan = _current_selection_state(dispatch, metadata, paths)
    if not isinstance(plan, dict):
        return _flow_state_from_plan(metadata, {})
    return _flow_state_from_plan(metadata, plan)


def _dispatch_ingame_category_hint(dispatch: dict[str, Any]) -> str:
    hint = str(dispatch.get('ingame_shop_category_hint') or '').strip()
    if hint:
        return hint
    target = str(dispatch.get('target_product_name') or '').lower()
    category = str(dispatch.get('product_category') or '').strip()
    if 'jpanther' in target and '集装箱' in target:
        return 'discount'
    return category


def _dispatch_uses_main_control_flow(dispatch: dict[str, Any]) -> bool:
    return str(dispatch.get('recharge_flow_mode') or '').strip() == 'qqma_intervention_recharge_flow'


def _dispatch_shop_category_candidates(dispatch: dict[str, Any]) -> list[str]:
    candidates: list[str] = []
    raw = dispatch.get('shop_category_candidates')
    if isinstance(raw, list):
        candidates.extend(str(item or '').strip() for item in raw)
    for value in (
        _dispatch_ingame_category_hint(dispatch),
        str(dispatch.get('product_category') or '').strip(),
    ):
        if value:
            candidates.append(value)
    result: list[str] = []
    for category in candidates:
        if category in AUTONOMOUS_CATEGORY_KEYS and category not in result:
            result.append(category)
    return result


def _lucky_variant_target_name(dispatch: dict[str, Any]) -> str:
    target = str(dispatch.get('target_product_name') or '').strip()
    normalized = target.lower()
    if '幸运' not in target:
        return ''
    for variant in sorted(LUCKY_VARIANT_TARGETS, key=len, reverse=True):
        variant_normalized = variant.lower()
        if variant_normalized in normalized or normalized in variant_normalized:
            return variant
    return ''


def _requires_lucky_container_handoff(dispatch: dict[str, Any], state: dict[str, Any], current_category: str, scroll_count: int) -> bool:
    if not _lucky_variant_target_name(dispatch):
        return False
    if current_category != 'container':
        return False
    if 'container' not in set(state.get('categories_entered') or []):
        return False
    return scroll_count >= AUTONOMOUS_SCROLLS_PER_CATEGORY


def _requires_limited_bundle_exposure_handoff(dispatch: dict[str, Any], state: dict[str, Any], current_category: str, scroll_count: int) -> bool:
    return _requires_category_entry_product_handoff(dispatch, state, current_category, scroll_count)


def _requires_category_entry_product_handoff(dispatch: dict[str, Any], state: dict[str, Any], current_category: str, scroll_count: int) -> bool:
    current_category = str(current_category or '').strip()
    if current_category not in _dispatch_shop_category_candidates(dispatch):
        return False
    if current_category not in set(state.get('categories_entered') or []):
        return False
    completed_by_category = state.setdefault('category_entry_product_handoff_completed_by_category', {})
    if not isinstance(completed_by_category, dict):
        completed_by_category = {}
        state['category_entry_product_handoff_completed_by_category'] = completed_by_category
    return scroll_count >= 0 and not bool(completed_by_category.get(current_category))


def _mark_category_entry_handoff_completed(state: dict[str, Any], category: str) -> None:
    completed_by_category = state.setdefault('category_entry_product_handoff_completed_by_category', {})
    if not isinstance(completed_by_category, dict):
        completed_by_category = {}
        state['category_entry_product_handoff_completed_by_category'] = completed_by_category
    completed_by_category[str(category or '').strip()] = True
    state['category_entry_product_handoff_completed'] = True


def _base_command(dispatch: dict[str, Any], action: str, reason: str) -> dict[str, Any]:
    return {
        'schema_version': 'qqma_runner_command_v1',
        'task_id': str(dispatch.get('task_id') or ''),
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'action': action,
        'reason': reason,
    }


def _target_command(dispatch: dict[str, Any], action: str, reason: str) -> dict[str, Any]:
    command = _base_command(dispatch, action, reason)
    command['target_product_name'] = str(dispatch.get('target_product_name') or '')
    return command


def _point_from_candidate(candidate: dict[str, Any]) -> list[int] | None:
    for key in ('relative_center', 'center', 'click_point', 'point', 'relative_point'):
        value = candidate.get(key)
        if isinstance(value, list) and len(value) == 2:
            try:
                return [int(value[0]), int(value[1])]
            except Exception:
                return None
    return None


def _points_near(left: list[int] | None, right: list[int] | None, *, tolerance: int = 32) -> bool:
    if not left or not right:
        return False
    return abs(int(left[0]) - int(right[0])) <= tolerance and abs(int(left[1]) - int(right[1])) <= tolerance


def _metadata_rejected_visual_detail_without_usd(metadata: dict[str, Any]) -> bool:
    blockers = metadata.get('blockers')
    if not isinstance(blockers, list):
        return False
    return any('missing USD price marker' in str(blocker) for blocker in blockers)


def _remember_non_usd_detail_rejection(state: dict[str, Any]) -> None:
    candidate = state.get('last_selected_product_candidate') if isinstance(state.get('last_selected_product_candidate'), dict) else {}
    if not candidate:
        return
    point = _point_from_candidate(candidate)
    if not point:
        return
    rejected = state.setdefault('non_usd_detail_rejected_candidates', [])
    if not isinstance(rejected, list):
        rejected = []
        state['non_usd_detail_rejected_candidates'] = rejected
    for item in rejected:
        if isinstance(item, dict) and _points_near(point, _point_from_candidate(item)):
            return
    rejected.append({
        'product_name': str(candidate.get('product_name') or candidate.get('name') or ''),
        'price_text': str(candidate.get('price_text') or candidate.get('price_usd') or candidate.get('usd_price') or ''),
        'relative_point': point,
        'reason': 'selected product opened a visual detail frame without a USD price marker',
    })


def _candidate_rejected_as_non_usd_detail(candidate: dict[str, Any], state: dict[str, Any]) -> bool:
    point = _point_from_candidate(candidate)
    if not point:
        return False
    rejected = state.get('non_usd_detail_rejected_candidates')
    if not isinstance(rejected, list):
        return False
    return any(isinstance(item, dict) and _points_near(point, _point_from_candidate(item)) for item in rejected)


def _non_usd_detail_recovery_active(state: dict[str, Any]) -> bool:
    return isinstance(state.get('non_usd_detail_recovery'), dict)


def _autonomous_action_budget(state: dict[str, Any], base_limit: int = AUTONOMOUS_SCAN_MAX_ACTIONS) -> int:
    budget = int(base_limit)
    if _non_usd_detail_recovery_active(state):
        budget += NON_USD_DETAIL_RECOVERY_EXTRA_ACTIONS
    return budget


def _candidate_matches_target_variant_hint(candidate: dict[str, Any], target_product_name: str) -> bool:
    try:
        planner = _load_purchase_planner()
    except Exception:
        return False
    target_quantity = planner.target_variant_quantity(target_product_name)
    if target_quantity is None:
        return False
    candidate_text = " ".join(
        str(value or "")
        for value in (
            candidate.get('product_name'),
            candidate.get('name'),
            candidate.get('raw_text'),
            candidate.get('ocr_text'),
        )
    )
    candidate_quantity = planner.target_variant_quantity(candidate_text)
    return candidate_quantity == target_quantity


def _candidate_shop_select_priority(candidate: dict[str, Any], target_product_name: str) -> tuple[int, int, int, int, int, int]:
    center = _point_from_candidate(candidate) or [0, 0]
    return (
        1 if candidate.get('name_signal') and candidate.get('price_signal') else 0,
        1 if _candidate_matches_target_variant_hint(candidate, target_product_name) else 0,
        1 if candidate.get('variant_family_entry_signal') else 0,
        1 if candidate.get('variant_inspection_signal') else 0,
        1 if candidate.get('title_anchor_signal') else 0,
        int(center[1]),
    )


def _best_non_rejected_shop_candidate(plan: dict[str, Any], state: dict[str, Any], dispatch: dict[str, Any]) -> dict[str, Any] | None:
    candidates = plan.get('candidates') if isinstance(plan.get('candidates'), list) else []
    eligible: list[dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if _candidate_rejected_as_non_usd_detail(candidate, state):
            continue
        if not _point_from_candidate(candidate):
            continue
        if not (
            candidate.get('variant_family_entry_signal')
            or candidate.get('variant_inspection_signal')
            or candidate.get('title_anchor_signal')
            or (candidate.get('name_signal') and candidate.get('price_signal'))
        ):
            continue
        eligible.append(candidate)
    if not eligible:
        return None
    target_product_name = str(dispatch.get('target_product_name') or '')
    return max(eligible, key=lambda candidate: _candidate_shop_select_priority(candidate, target_product_name))


def _shop_candidate_for_current_pass(plan: dict[str, Any], state: dict[str, Any], dispatch: dict[str, Any]) -> dict[str, Any] | None:
    matched_candidate = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else None
    if not _non_usd_detail_recovery_active(state):
        return matched_candidate
    recovery_candidate = _best_non_rejected_shop_candidate(plan, state, dispatch)
    return recovery_candidate or matched_candidate


def _non_usd_detail_recovery_scroll_command(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    state: dict[str, Any],
    *,
    anchor_candidate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    runner = _load_store_page_runner()
    command = _base_command(
        dispatch,
        'scroll_store',
        'autonomous non-USD detail recovery: rejected current same-title detail, scroll gently to bring the next candidate into view',
    )
    decision = runner.default_store_scroll_decision(metadata, wheel_delta=NON_USD_DETAIL_RECOVERY_SCROLL_DELTA * -1)
    anchor_point = _point_from_candidate(anchor_candidate)
    if not anchor_point:
        last_skipped = state.get('last_skipped_non_usd_detail_candidate')
        if isinstance(last_skipped, dict):
            anchor_point = _point_from_candidate(last_skipped)
    if not anchor_point:
        rejected = state.get('non_usd_detail_rejected_candidates')
        if isinstance(rejected, list) and rejected:
            latest = rejected[-1]
            if isinstance(latest, dict):
                anchor_point = _point_from_candidate(latest)
    if anchor_point:
        decision['relative_point'] = anchor_point
    decision['precise_scroll'] = True
    decision['reason'] = 'non-USD detail recovery scroll: keep series region in view and search the next same-title/USD candidate'
    command['agent_decision'] = decision
    attempts = int(state.get('non_usd_detail_recovery_scroll_attempts') or 0)
    state['non_usd_detail_recovery_scroll_attempts'] = attempts + 1
    return command


def _non_usd_detail_return_to_shop_command(dispatch: dict[str, Any]) -> dict[str, Any]:
    command = _target_command(
        dispatch,
        'return_to_shop',
        'selected product detail has no USD price marker; return to shop and continue with another same-title/USD candidate',
    )
    command['agent_decision'] = {
        'page_type': 'product_detail_page',
        'reason': 'visual product detail frame was rejected because no $/USD price marker is visible',
    }
    return command


def _push_detail_next_before_return_command(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    state: dict[str, Any],
) -> dict[str, Any] | None:
    # Push-detail traversal is one step per failed observation: after each
    # next-page click, runner must recapture and re-run OCR before issuing the
    # next next-page click or finally returning to shop.
    if str(dispatch.get('store_entry_hint') or '') != 'garage_right_promo_panel':
        return None
    next_attempts = int(state.get('push_detail_next_before_return_attempts') or 0)
    if next_attempts >= PUSH_DETAIL_NEXT_BEFORE_RETURN_ATTEMPTS:
        return None
    command = _detail_purchase_page_switch_command(dispatch, metadata, 'next')
    if not command:
        return None
    state['push_detail_next_before_return_attempts'] = next_attempts + 1
    return command


def _autonomous_select_command(dispatch: dict[str, Any], candidate: dict[str, Any], page_type: str) -> dict[str, Any] | None:
    point = _point_from_candidate(candidate)
    if not point:
        return None
    family_entry = candidate.get('variant_family_entry_signal') is True
    command_target_name = str(
        candidate.get('inferred_target_variant')
        if family_entry and candidate.get('inferred_target_variant')
        else candidate.get('product_name') or candidate.get('name') or dispatch.get('target_product_name') or ''
    )
    reason = (
        'autonomous planner found related variant family entry in current viewport'
        if family_entry
        else 'autonomous planner found target name and USD price in current viewport'
    )
    command = _target_command(dispatch, 'select_product', reason)
    command['agent_decision'] = {
        'page_type': page_type,
        'product_name': command_target_name,
        'price_text': str(candidate.get('price_text') or candidate.get('price_usd') or candidate.get('usd_price') or ''),
        'relative_point': point,
        'reason': (
            'local planner family-entry match; open product detail before variant verification'
            if family_entry
            else 'local planner dual-signal match; open product detail before payment gate'
        ),
    }
    return command


def build_visible_shop_select_command(
    dispatch: dict[str, Any],
    *,
    product_name: str,
    relative_point: list[int],
    page_type: str = 'shop_page',
    reason: str = 'open a visible shop product card before the next in-game verification step',
) -> dict[str, Any]:
    command = _target_command(dispatch, 'select_product', reason)
    command['target_product_name'] = str(product_name or dispatch.get('target_product_name') or '')
    command['agent_decision'] = {
        'page_type': str(page_type or 'shop_page'),
        'product_name': str(product_name or ''),
        'relative_point': [int(relative_point[0]), int(relative_point[1])],
        'reason': reason,
    }
    return command


def _autonomous_category_command(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    category: str,
) -> dict[str, Any] | None:
    if str(category or '') not in AUTONOMOUS_CATEGORY_KEYS:
        return None
    runner = _load_store_page_runner()
    decision = runner.category_point_from_metadata(metadata, category)
    if not isinstance(decision, dict) or not decision.get('ok'):
        return None
    command = _base_command(dispatch, 'coordinate_click', f'autonomous weak-vision category switch: {decision.get("label") or category}')
    command['agent_decision'] = {
        'page_type': 'shop_page',
        'target_category': str(decision.get('category') or category),
        'selected_column': str(decision.get('label') or ''),
        'relative_point': decision.get('relative_point'),
        'reason': str(decision.get('reason') or 'category rail point verified from current screenshot'),
    }
    return command


def _autonomous_detail_buy_click_command(dispatch: dict[str, Any], candidate: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any] | None:
    runner = _load_store_page_runner()
    target_quantity = runner.target_variant_quantity(dispatch.get('target_product_name'))
    if target_quantity is not None:
        return None
    if runner.lucky_variant_label(dispatch.get('target_product_name')) and not candidate:
        return None
    visual_buy_candidate = runner.visual_target_detail_buy_candidate(dispatch, metadata)
    if not candidate and target_quantity is None and not visual_buy_candidate:
        return None
    point = runner.candidate_relative_point(visual_buy_candidate) if isinstance(visual_buy_candidate, dict) else None
    if not point:
        point = runner.candidate_relative_point(candidate)
    if not point:
        point = runner.green_product_buy_button_point(str(metadata.get('image_path') or ''))
    if not point:
        return None
    source = visual_buy_candidate if isinstance(visual_buy_candidate, dict) else candidate
    command = _target_command(dispatch, 'coordinate_click', 'autonomous product detail buy after exact product variant and USD price verification')
    command['agent_decision'] = {
        'page_type': 'product_detail_page',
        'product_name': str(source.get('product_name') or source.get('name') or dispatch.get('target_product_name') or ''),
        'variant_label': str(source.get('variant_label') or dispatch.get('target_product_name') or ''),
        'price_text': str(source.get('price_text') or source.get('price_usd') or source.get('usd_price') or dispatch.get('expected_usd_price') or ''),
        'target_type': 'buy_button',
        'relative_point': point,
        'reason': 'detail page has target variant/product evidence, expected USD price, and green buy-button visual anchor; click in-game buy, then stop at Steam authorization',
    }
    return command


def _autonomous_buy_command(dispatch: dict[str, Any], candidate: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any] | None:
    return _autonomous_detail_buy_click_command(dispatch, candidate, metadata)


def _verified_select_candidate_from_last_result(dispatch: dict[str, Any], last_result: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(last_result, dict) or str(last_result.get('action') or '') != 'select_product':
        return None
    if str(last_result.get('status') or '') != 'store_page_action_executed':
        return None
    if not bool(((last_result.get('store_action') or {}) if isinstance(last_result.get('store_action'), dict) else {}).get('executed')):
        return None
    command_path = _local_artifact_path(str(last_result.get('archived_command_path') or ''))
    if not command_path or not command_path.exists():
        return None
    try:
        command = json.loads(command_path.read_text(encoding='utf-8'))
    except Exception:
        return None
    decision = command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {}
    runner = _load_store_page_runner()
    target_name = str(dispatch.get('target_product_name') or '')
    decision_name = str(decision.get('product_name') or decision.get('variant_label') or command.get('target_product_name') or '')
    if not runner.labels_match(target_name, decision_name):
        return None
    expected_price = dispatch.get('expected_usd_price') or dispatch.get('max_usd_price')
    decision_price = decision.get('price_text') or decision.get('price_usd') or decision.get('usd_price')
    if expected_price is not None and not runner._prices_equal(decision_price, expected_price):
        return None
    return {
        'product_name': target_name,
        'variant_label': str(decision.get('variant_label') or target_name),
        'price_text': str(decision_price or expected_price or ''),
        'source': 'previous_select_product_dual_signal',
    }


def _autonomous_variant_command(dispatch: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any] | None:
    runner = _load_store_page_runner()
    candidate = runner.visual_target_detail_variant_candidate(dispatch, metadata)
    if not isinstance(candidate, dict):
        return None
    point = runner.candidate_relative_point(candidate)
    if not point:
        return None
    command = _target_command(dispatch, 'select_product_variant', 'autonomous product detail variant selection from generic xN/USD visual anchors')
    command['agent_decision'] = {
        'page_type': 'product_detail_page',
        'product_name': str(candidate.get('product_name') or dispatch.get('target_product_name') or ''),
        'variant_label': str(candidate.get('variant_label') or dispatch.get('target_product_name') or ''),
        'price_text': str(candidate.get('price_text') or dispatch.get('expected_usd_price') or dispatch.get('max_usd_price') or ''),
        'relative_point': point,
        'reason': 'detail page bottom variant row shows requested xN and expected USD price; select the variant before buying',
    }
    return command


def _detail_purchase_page_switch_command(dispatch: dict[str, Any], metadata: dict[str, Any], direction: str = 'next') -> dict[str, Any] | None:
    runner = _load_store_page_runner()
    point = runner.detail_purchase_page_switch_point(str(metadata.get('image_path') or ''), direction)
    if not point:
        return None
    command = _target_command(dispatch, 'switch_purchase_page', 'autonomous product detail purchase-mode switch before judging USD availability')
    command['agent_decision'] = {
        'page_type': 'product_detail_page',
        'direction': direction,
        'relative_point': point,
        'reason': 'detail page has bottom previous/next purchase-mode controls; switch pages until target USD price is visible before buying or blocking',
    }
    return command


CATEGORY_RAIL_VISUAL_GUIDES: dict[str, dict[str, str]] = {
    'hot': {
        'label': '当红爆款',
        'visual_anchor': 'diamond/starburst icon near the top of the left rail',
    },
    'discount': {
        'label': '优惠',
        'visual_anchor': 'percent-tag icon on the left rail, often with a red count badge',
    },
    'single_discount': {
        'label': '单人优惠',
        'visual_anchor': 'single-player discount category icon on the left rail, directly below 优惠 and above 资源',
    },
    'push': {
        'label': '推送',
        'visual_anchor': 'garage right-side promo tile below the draw panel; default center is about x=87.5%, y=38.5% of the current screenshot',
    },
    'resource': {
        'label': '资源',
        'visual_anchor': 'coins plus lightning icon on the left rail',
    },
    'tank': {
        'label': '坦克',
        'visual_anchor': 'stacked vehicle/hand-like icon on the left rail',
    },
    'gold': {
        'label': '金币',
        'visual_anchor': 'plain stacked coin icon on the left rail',
    },
    'premium': {
        'label': '高级账号',
        'visual_anchor': 'trophy icon on the left rail',
    },
    'container': {
        'label': '集装箱',
        'visual_anchor': 'white crate/box icon near the lower-left rail; do not use the laurel/flame icon above it',
    },
}


def _category_rail_visual_guide(category: str) -> dict[str, str]:
    key = str(category or '').strip()
    return dict(CATEGORY_RAIL_VISUAL_GUIDES.get(key) or {'label': key, 'visual_anchor': 'confirm the target category icon from the current screenshot'})


def _category_switch_handoff(dispatch: dict[str, Any], metadata: dict[str, Any], category: str, reason: str) -> dict[str, Any]:
    visual_guide = _category_rail_visual_guide(category)
    return {
        'target_category': str(category or ''),
        'target_category_label': visual_guide.get('label') or str(category or ''),
        'category_rail_visual_guide': visual_guide,
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'page_type': _page_type_value(metadata, default='shop_page'),
        'screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
        'metadata_path': str(metadata.get('metadata_path') or ''),
        'reason': reason,
        'required_agent_command': 'coordinate_click',
    }


def _load_screenshot_metadata_sidecar(image_path: Path) -> dict[str, Any]:
    metadata_path = image_path.with_suffix('.json')
    if not metadata_path.exists() or not metadata_path.is_file():
        return {}
    try:
        payload = json.loads(metadata_path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _client_grid_rect(metadata: dict[str, Any], image_size: tuple[int, int]) -> list[int] | None:
    rect = metadata.get('client_rect_in_window')
    if not isinstance(rect, list) or len(rect) != 4:
        return None
    try:
        left, top, width, height = [int(float(item)) for item in rect]
    except (TypeError, ValueError):
        return None
    image_width, image_height = image_size
    if width <= 0 or height <= 0:
        return None
    if left < 0 or top < 0 or left >= image_width or top >= image_height:
        return None
    right = min(image_width, left + width)
    bottom = min(image_height, top + height)
    if right <= left or bottom <= top:
        return None
    if left == 0 and top == 0 and right == image_width and bottom == image_height:
        return None
    return [left, top, right - left, bottom - top]


def _qqma_grid_source_image(image_path: Path) -> tuple[Path, list[int], list[dict[str, Any]]]:
    metadata = _load_screenshot_metadata_sidecar(image_path)
    try:
        from PIL import Image
        with Image.open(image_path) as image:
            rect = _client_grid_rect(metadata, image.size)
            if not rect:
                return image_path, [0, 0], []
            left, top, width, height = rect
            crop_path = image_path.with_name(f'{image_path.stem}_qqma_client{image_path.suffix}')
            image.crop((left, top, left + width, top + height)).save(crop_path)
    except Exception:
        return image_path, [0, 0], []
    return crop_path, [int(rect[0]), int(rect[1])], [
        {
            'name': 'window_non_client_area',
            'rect': [0, 0, int(rect[0] + width), int(rect[1])],
            'reason': 'excluded from QQMA grid to prevent Windows title-bar clicks',
        }
    ]


def _visual_grid_for_screenshot(screenshot_path: str) -> dict[str, Any]:
    image_path = _local_artifact_path(screenshot_path)
    if not image_path or not image_path.exists():
        return {}
    overlay_path = image_path.with_name(f'{image_path.stem}_qqma_grid{image_path.suffix}')
    grid_path = image_path.with_name(f'{image_path.stem}_qqma_grid.json')
    try:
        grid = _load_grid_overlay()
        rows = int(getattr(grid, 'DEFAULT_GRID_ROWS', QQMA_GRID_DEFAULT_ROWS) or QQMA_GRID_DEFAULT_ROWS)
        cols = int(getattr(grid, 'DEFAULT_GRID_COLS', QQMA_GRID_DEFAULT_COLS) or QQMA_GRID_DEFAULT_COLS)
        grid_source_path, coordinate_origin_offset, excluded_regions = _qqma_grid_source_image(image_path)
        cells, blockers = grid.draw_overlay(grid_source_path, overlay_path, rows, cols)
    except Exception as exc:
        return {'ok': False, 'blockers': [f'{exc.__class__.__name__}: {str(exc)[:160]}']}
    ok = bool(cells) and not blockers
    payload = {
        'ok': ok,
        'source_image': str(grid_source_path),
        'original_source_image': str(image_path),
        'overlay_image': str(overlay_path) if ok else '',
        'grid_json': str(grid_path),
        'rows': rows,
        'cols': cols,
        'cells': [asdict(cell) for cell in cells],
        'coordinate_origin_offset': coordinate_origin_offset,
        'excluded_regions': excluded_regions,
        'blockers': blockers,
        'command_usage': {
            'agent_decision.grid_json': str(grid_path),
            'agent_decision.grid_cell': 'RxxCyy or RxxCyy:1..4 from overlay_image; 1=top-left, 2=top-right, 3=bottom-left, 4=bottom-right; overlay excludes the Windows title bar and runner maps the selected center back to the original window coordinate space',
        },
    }
    grid_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return payload


def _autonomous_scroll_command(dispatch: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    runner = _load_store_page_runner()
    command = _base_command(dispatch, 'scroll_store', 'autonomous weak-vision scan scroll')
    command['agent_decision'] = runner.default_store_scroll_decision(metadata)
    return command


def _target_gold_amount(dispatch: dict[str, Any]) -> str:
    target = re.sub(r'(?<=\d)[,\s](?=\d)', '', str(dispatch.get('target_product_name') or ''))
    match = re.search(r'(?<!\d)(\d{3,6})\s*金币', target)
    return match.group(1) if match else ''


def _gold_visual_anchor_recovery_scroll_command(dispatch: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    runner = _load_store_page_runner()
    command = _base_command(dispatch, 'scroll_store', 'autonomous gold visual-anchor recovery scroll after lower-category overshoot')
    decision = runner.default_store_scroll_decision(metadata, wheel_delta=GOLD_VISUAL_ANCHOR_RECOVERY_SCROLL_DELTA)
    decision['precise_scroll'] = True
    decision['reason'] = 'gold category scan reached lower sections without a visual anchor match; reverse once and rescan by amount/USD OCR anchors before leaving gold category'
    command['agent_decision'] = decision
    return command


def _gold_visual_anchor_recovery_command(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    state: dict[str, Any],
    *,
    current_category: str,
    scroll_count: int,
    last_action: str,
    page_type: str,
) -> dict[str, Any] | None:
    if str(dispatch.get('product_category') or '') != 'gold' or not _target_gold_amount(dispatch):
        return None
    if current_category != 'gold':
        return None
    if scroll_count < AUTONOMOUS_SCROLLS_PER_CATEGORY:
        return None
    if not state.get('gold_visual_anchor_recovery_scrolled'):
        state['gold_visual_anchor_recovery_scrolled'] = True
        return _gold_visual_anchor_recovery_scroll_command(dispatch, metadata)
    return _base_command(dispatch, 'abort_with_report', 'gold visual anchor recovery failed after bounded reverse scroll; report instead of switching category')


def _autonomous_payment_boundary_click_command(dispatch: dict[str, Any], matched_candidate: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any] | None:
    point = _point_from_candidate(matched_candidate)
    if not point:
        return None
    raw_price = matched_candidate.get('price_text') or matched_candidate.get('price_usd') or matched_candidate.get('usd_price') or dispatch.get('expected_usd_price') or dispatch.get('max_usd_price') or ''
    price_text = str(raw_price)
    try:
        if price_text and '$' not in price_text.upper() and 'USD' not in price_text.upper():
            price_text = f'${float(price_text):.2f} USD'
    except ValueError:
        pass
    command = _target_command(dispatch, 'coordinate_click', 'autonomous payment-page dual-signal verification reached Steam authorize boundary')
    command['agent_decision'] = {
        'page_type': 'payment_page',
        'product_name': str(matched_candidate.get('product_name') or dispatch.get('target_product_name') or ''),
        'price_text': price_text,
        'relative_point': point,
        'reason': 'payment page already shows exact target product and expected USD price; apply final execution policy or skip-click without another reveal scroll',
    }
    return command


def _autonomous_logout_command(dispatch: dict[str, Any], metadata: dict[str, Any], reason: str) -> dict[str, Any]:
    command = _base_command(dispatch, 'logout_account', reason)
    command['agent_decision'] = {
        'page_type': _page_type_value(metadata),
        'reason': 'runner-owned verified logout after purchase flow boundary',
    }
    return command


def _payment_confirmation_handoff(dispatch: dict[str, Any], metadata: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    matched = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    return {
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'expected_usd_price': str(dispatch.get('expected_usd_price') or dispatch.get('max_usd_price') or ''),
        'page_type': _page_type_value(metadata, default='payment_page'),
        'screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
        'metadata_path': str(metadata.get('metadata_path') or ''),
        'matched_target': matched,
        'reason': 'Autonomous runner reached the Steam authorization page with a verified target/price plan; runner must verify the screenshot, apply skip-click/final authorization policy, and logout.',
        'required_agent_command': 'coordinate_click',
        'agent_decision_fields': {
            'page_type': 'payment_page',
            'reason': 'runner-owned payment boundary handling continues here; runner verifies the payment screenshot, applies skip-click/final authorization policy, and logs out',
        },
        'manual_view_correction': {
            'required_agent_command': 'scroll_store',
            'reason': 'If product name, USD price, or final authorize button cannot be kept in view together, QQMA may use one bounded scroll_store follow-up or abort with report.',
            'payment_page_wheel_delta_limit': 480,
        },
    }


def _build_autonomous_next_command(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    last_result: dict[str, Any] | None,
    state: dict[str, Any],
) -> dict[str, Any] | None:
    if _dispatch_uses_main_control_flow(dispatch):
        return None
    observation = _latest_observation(last_result)
    metadata = _load_observation_metadata(observation)
    if not metadata:
        return None
    runner = _load_store_page_runner()
    metadata = _infer_store_runner_page_type(runner, metadata, target_product_name=dispatch.get('target_product_name') or '')
    page_type = _page_type_value(metadata)
    if int(state.get('generated_actions') or 0) >= _autonomous_action_budget(state):
        # The bounded search budget should stop store scanning, not truncate a
        # payment-boundary skip-click/logout sequence that is already in flight.
        if page_type != 'payment_page' and not _payment_authorization_click_skipped(paths):
            return None
    metadata = _canonicalize_product_surface_page_type(dispatch, metadata, paths)
    plan = _current_selection_state(dispatch, metadata, paths)
    _write_current_selection_state(paths, metadata, plan)
    last_action = str((last_result or {}).get('action') or '')

    if _payment_authorization_click_skipped(paths) and not _logout_completed(paths):
        return _autonomous_logout_command(
            dispatch,
            metadata,
            'skip-click authorization boundary is recorded; runner must perform verified logout before terminal action',
        )

    if _metadata_rejected_visual_detail_without_usd(metadata):
        _remember_non_usd_detail_rejection(state)
        push_next_command = _push_detail_next_before_return_command(dispatch, metadata, state)
        if push_next_command:
            return push_next_command
        state.pop('detail_purchase_page_switch_attempts', None)
        state['non_usd_detail_recovery'] = {
            'target_product_name': str(dispatch.get('target_product_name') or ''),
            'screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
            'reason': 'visual product detail frame has no $/USD marker; return to shop and try another same-title/USD candidate',
        }
        state['non_usd_detail_recovery_scroll_attempts'] = 0
        return _non_usd_detail_return_to_shop_command(dispatch)

    if last_action == 'coordinate_click' and _payment_authorization_completed(paths):
        reason = 'Steam final authorization command executed; runner must perform verified logout'
        return _autonomous_logout_command(dispatch, metadata, reason)

    if page_type == 'payment_page':
        matched_candidate = plan.get('matched_candidate') if isinstance(plan, dict) and isinstance(plan.get('matched_candidate'), dict) else {}
        authorize_visible = _steam_authorize_button_visible(metadata)
        if matched_candidate and authorize_visible:
            command = _autonomous_payment_boundary_click_command(dispatch, matched_candidate, metadata)
            if command:
                state['payment_confirmation_handoff'] = _payment_confirmation_handoff(dispatch, metadata, plan)
                return command
        state['payment_confirmation_handoff'] = _payment_confirmation_handoff(dispatch, metadata, plan)
        return None

    if page_type not in {'shop_page', 'product_detail_page'}:
        return None

    if page_type == 'product_detail_page':
        out_of_stock = runner.visual_detail_out_of_stock_marker(dispatch, metadata)
        if isinstance(out_of_stock, dict):
            return {
                **_base_command(dispatch, 'abort_with_report', 'target product detail page is marked remaining 0; abort purchase and report master'),
                'terminal_status': TERMINAL_OUT_OF_STOCK_STATUS,
                'report': out_of_stock,
            }
        if last_action == 'select_product_variant':
            return None
        command = _autonomous_variant_command(dispatch, metadata)
        if command:
            return command
        matched_candidate = plan.get('matched_candidate') if isinstance(plan, dict) and isinstance(plan.get('matched_candidate'), dict) else {}
        command = _autonomous_detail_buy_click_command(dispatch, matched_candidate, metadata)
        if command:
            return command
        verified_select_candidate = _verified_select_candidate_from_last_result(dispatch, last_result)
        if isinstance(verified_select_candidate, dict):
            command = _autonomous_detail_buy_click_command(dispatch, verified_select_candidate, metadata)
            if command:
                return command
        switch_count = int(state.get('detail_purchase_page_switch_attempts') or 0)
        if switch_count < DETAIL_PURCHASE_PAGE_SWITCH_MAX_ATTEMPTS:
            command = _detail_purchase_page_switch_command(dispatch, metadata, 'next')
            if command:
                state['detail_purchase_page_switch_attempts'] = switch_count + 1
                return command
        return None

    if page_type == 'shop_page' and isinstance(plan, dict) and isinstance(plan.get('matched_candidate'), dict):
        matched_candidate = plan['matched_candidate']
        candidate_to_select = _shop_candidate_for_current_pass(plan, state, dispatch) or matched_candidate
        if _candidate_rejected_as_non_usd_detail(matched_candidate, state):
            state['last_skipped_non_usd_detail_candidate'] = {
                'product_name': str(matched_candidate.get('product_name') or matched_candidate.get('name') or ''),
                'price_text': str(matched_candidate.get('price_text') or matched_candidate.get('price_usd') or matched_candidate.get('usd_price') or ''),
                'relative_point': _point_from_candidate(matched_candidate),
                'reason': 'candidate previously opened a non-USD detail page; runner will continue scanning for another same-title/USD card',
            }
        if candidate_to_select and not _candidate_rejected_as_non_usd_detail(candidate_to_select, state):
            if _non_usd_detail_recovery_active(state) or plan.get('next_command') == 'select_product':
                command = _autonomous_select_command(dispatch, candidate_to_select, page_type)
                if command:
                    state['last_selected_product_candidate'] = dict(candidate_to_select)
                    state.pop('detail_purchase_page_switch_attempts', None)
                    state.pop('push_detail_next_before_return_attempts', None)
                    state.pop('non_usd_detail_recovery', None)
                    state.pop('non_usd_detail_recovery_scroll_attempts', None)
                    return command
        if _non_usd_detail_recovery_active(state):
            attempts = int(state.get('non_usd_detail_recovery_scroll_attempts') or 0)
            if attempts < AUTONOMOUS_SCROLLS_PER_CATEGORY:
                return _non_usd_detail_recovery_scroll_command(
                    dispatch,
                    metadata,
                    state,
                    anchor_candidate=matched_candidate,
                )

    _merge_categories_entered_from_command_history(paths, state)
    hint = _dispatch_ingame_category_hint(dispatch)
    categories_entered = state.setdefault('categories_entered', [])
    observed_category = _observed_shop_category(metadata, runner=runner)
    if hint and hint not in categories_entered and observed_category == hint:
        categories_entered.append(hint)
        state['current_category'] = hint
        _mark_category_visit_started(state, hint)
        state.pop('category_switch_handoff', None)
    if hint and hint not in categories_entered:
        command = _autonomous_category_command(dispatch, metadata, hint)
        if command:
            categories_entered.append(hint)
            state['current_category'] = hint
            _mark_category_visit_started(state, hint)
            state.pop('category_switch_handoff', None)
            return command
        state['category_switch_handoff'] = _category_switch_handoff(
            dispatch,
            metadata,
            hint,
            'Target category is needed, but runner could not derive a safe category rail point; QQMA must use coordinate_click on the current screenshot category rail or abort with report.',
        )
        return None

    current_category = str(state.get('current_category') or observed_category or hint or 'unknown')
    scrolls_by_category = state.setdefault('scrolls_by_category', {})
    scroll_count = int(scrolls_by_category.get(current_category) or 0)
    observed_other_category = (
        last_action == 'scroll_store'
        and bool(observed_category)
        and observed_category != current_category
    )
    command = _gold_visual_anchor_recovery_command(
        dispatch,
        metadata,
        state,
        current_category=current_category,
        scroll_count=scroll_count,
        last_action=last_action,
        page_type=page_type,
    )
    if command:
        return command
    if not observed_other_category:
        scrolls_by_category[current_category] = scroll_count + 1
        return _autonomous_scroll_command(dispatch, metadata)
    if _requires_lucky_container_handoff(dispatch, state, current_category, scroll_count):
        state['variant_family_scan_handoff'] = {
            'variant_family': 'lucky_tier_container',
            'target_product_name': str(dispatch.get('target_product_name') or ''),
            'inferred_target_variant': _lucky_variant_target_name(dispatch),
            'current_category': current_category,
            'scrolls_in_category': scroll_count,
            'reason': 'Lucky V/VI/VII/VIII target reached container scan limit; abort with report instead of scanning unrelated categories',
        }
        return None

    if current_category in _dispatch_shop_category_candidates(dispatch):
        _mark_category_visit_completed(state, current_category)
    if observed_other_category and observed_category in _dispatch_shop_category_candidates(dispatch):
        if observed_category not in categories_entered:
            categories_entered.append(observed_category)
        state['current_category'] = observed_category
        _ensure_category_visit_started(state, observed_category)
        scrolls_by_category[observed_category] = int(scrolls_by_category.get(observed_category) or 0)
        return _autonomous_scroll_command(dispatch, metadata)

    next_category = _next_category_pass_target(dispatch, state)
    if next_category:
        command = _autonomous_category_command(dispatch, metadata, next_category)
        if command:
            if next_category not in categories_entered:
                categories_entered.append(next_category)
            state['current_category'] = next_category
            _mark_category_visit_started(state, next_category)
            state.pop('category_switch_handoff', None)
            return command
        state['category_switch_handoff'] = _category_switch_handoff(
            dispatch,
            metadata,
            next_category,
            'Product was not found after the current category visit; QQMA must use coordinate_click/scroll_store to continue the ordered category scan or abort with report.',
        )
        return None
    return None


def _write_autonomous_command(paths: dict[str, Path], command: dict[str, Any], state: dict[str, Any]) -> None:
    paths['command'].write_text(json.dumps(command, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    state['generated_actions'] = int(state.get('generated_actions') or 0) + 1
    history = state.setdefault('generated_command_history', [])
    if isinstance(history, list):
        history.append({
            'action': str(command.get('action') or ''),
            'reason': str(command.get('reason') or ''),
            'agent_decision': command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {},
        })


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


def _mark_category_visit_started(state: dict[str, Any], category: str) -> None:
    started = state.setdefault('started_category_visits', {})
    if not isinstance(started, dict):
        started = {}
        state['started_category_visits'] = started
    try:
        prior = int(started.get(category) or 0)
    except (TypeError, ValueError):
        prior = 0
    started[category] = prior + 1
    scrolls = state.setdefault('scrolls_by_category', {})
    if isinstance(scrolls, dict):
        scrolls[category] = 0


def _mark_category_visit_completed(state: dict[str, Any], category: str) -> None:
    completed = state.setdefault('completed_category_visits', {})
    if not isinstance(completed, dict):
        completed = {}
        state['completed_category_visits'] = completed
    started = state.get('started_category_visits') if isinstance(state.get('started_category_visits'), dict) else {}
    try:
        started_count = int(started.get(category) or 0)
    except (TypeError, ValueError):
        started_count = 0
    try:
        prior_completed = int(completed.get(category) or 0)
    except (TypeError, ValueError):
        prior_completed = 0
    if started_count > prior_completed:
        completed[category] = started_count


def _ensure_category_visit_started(state: dict[str, Any], category: str) -> None:
    started = state.get('started_category_visits') if isinstance(state.get('started_category_visits'), dict) else {}
    completed = state.get('completed_category_visits') if isinstance(state.get('completed_category_visits'), dict) else {}
    try:
        started_count = int(started.get(category) or 0)
    except (TypeError, ValueError):
        started_count = 0
    try:
        completed_count = int(completed.get(category) or 0)
    except (TypeError, ValueError):
        completed_count = 0
    if started_count <= completed_count:
        _mark_category_visit_started(state, category)


def _observed_shop_category(metadata: dict[str, Any], *, runner: Any | None = None) -> str:
    if runner is not None and hasattr(runner, 'selected_shop_category_from_metadata'):
        try:
            selected = runner.selected_shop_category_from_metadata(metadata)
        except Exception:
            selected = {}
        if isinstance(selected, dict):
            category = str(selected.get('category') or '').strip()
            if category:
                return category
    return str(metadata.get('shop_column') or metadata.get('selected_column') or '').strip()


def _next_category_pass_target(dispatch: dict[str, Any], state: dict[str, Any]) -> str:
    candidates = _dispatch_shop_category_candidates(dispatch)
    for pass_index in range(AUTONOMOUS_CATEGORY_PASSES):
        for category in candidates:
            if _completed_category_visits(state, category) == pass_index:
                return category
    return ''


def _product_search_exhausted(dispatch: dict[str, Any], state: dict[str, Any]) -> bool:
    candidates = _dispatch_category_candidates(dispatch)
    if not candidates:
        return False
    for category in candidates:
        if _completed_category_visits(state, category) < AUTONOMOUS_CATEGORY_PASSES:
            return False
    return True


def _terminal_result(result: dict[str, Any]) -> bool:
    return str(result.get('status') or '') in {
        'purchase_completed',
        'order_already_completed',
        'authorization_test_completed_no_purchase',
        TERMINAL_AUTHORIZATION_CLICK_SKIPPED_STATUS,
        'aborted_by_qqma',
        TERMINAL_OUT_OF_STOCK_STATUS,
        'product_not_found',
        'order_cancelled_by_operator',
    }


def _capture_as_last_result(paths: dict[str, Path]) -> dict[str, Any]:
    return {
        'status': 'observed',
        'action': 'runner_local_observe',
        'post_action_capture': _observe_current_page(paths),
    }


def _execute_local_first_runner_command(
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
    action = str(normalized.get('action') or 'runner_action')
    command_path = paths['command_history'] / f'{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")}_{action}_runner.json'
    command_path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    result = _execute_command(dispatch, paths, normalized, command_path=command_path)
    if _terminal_result(result):
        _write_terminal_intervention_report(dispatch, paths, result, commands_processed=0)
    return result


def _run_local_first_purchase_flow(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    *,
    max_actions: int = AUTONOMOUS_SCAN_MAX_ACTIONS,
) -> dict[str, Any]:
    state = _load_autonomous_state(paths)
    last_result = _capture_as_last_result(paths)
    executed: list[dict[str, Any]] = []
    for _ in range(_autonomous_action_budget(state, max_actions)):
        command = _build_autonomous_next_command(dispatch, paths, last_result, state)
        _save_autonomous_state(paths, state)
        if not command:
            if _product_search_exhausted(dispatch, state):
                result = dict(last_result)
                result['status'] = 'product_not_found'
                result['action'] = 'runner_local_first'
                result['reason'] = 'runner local OCR/vision exhausted ordered shop categories without a target product match'
                result['runner_actions'] = executed
                _write_terminal_intervention_report(dispatch, paths, result, commands_processed=len(executed))
                return result
            return _write_intervention_report(
                dispatch,
                paths,
                reason='runner local OCR/vision reached a bottleneck and requires QQMA intervention',
                commands_processed=len(executed),
                last_result=last_result,
                autonomous_state=state,
            )
        action = str(command.get('action') or '')
        result = _execute_local_first_runner_command(dispatch, paths, command)
        executed.append({
            'action': action,
            'status': str(result.get('status') or ''),
            'page_type': str(
                ((result.get('post_action_capture') or {}) if isinstance(result.get('post_action_capture'), dict) else {}).get('page_type')
                or ''
            ),
        })
        last_result = result
        if _terminal_result(result):
            result['runner_actions'] = executed
            _save_autonomous_state(paths, state)
            return result
    return _write_intervention_report(
        dispatch,
        paths,
        reason='runner local OCR/vision action budget exhausted and requires QQMA intervention',
        commands_processed=len(executed),
        last_result=last_result,
        autonomous_state=state,
    )


def _candidate_report(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    observation: dict[str, Any],
    page_fact: dict[str, Any],
    flow_state: dict[str, Any],
    state: dict[str, Any] | None,
    visual_grid: dict[str, Any] | None = None,
    *,
    commands_processed: int,
) -> dict[str, Any]:
    autonomous_state = state if isinstance(state, dict) else {}
    return {
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'max_usd_price': dispatch.get('max_usd_price'),
        'current_category_hint': _dispatch_ingame_category_hint(dispatch),
        'screenshot_path': str(observation.get('screenshot_path') or page_fact.get('image_path') or ''),
        'metadata_path': str(observation.get('metadata_path') or page_fact.get('metadata_path') or ''),
        'flow_state_path': str(paths.get('flow_state') or ''),
        'scan_summary': {
            'commands_processed': int(commands_processed),
            'generated_actions': int(autonomous_state.get('generated_actions') or 0),
            'categories_entered': list(autonomous_state.get('categories_entered') or []),
            'scrolls_by_category': dict(autonomous_state.get('scrolls_by_category') or {}),
            'generated_command_history': list(autonomous_state.get('generated_command_history') or []),
        },
        'qqma_decision_options': ['waiting', 'coordinate_click', 'scroll_store', 'logout_account', 'abort_with_report'],
        'qqma_command_mapping': {
            'waiting': 'use only on loading_page; wait 5 seconds and return a fresh screenshot',
            'coordinate_click': 'click one point chosen directly from the current screenshot before the Steam boundary, including visible close X and “确认” confirmation buttons',
            'scroll_store': 'move the current store viewport vertically and then observe again',
            'logout_account': 'finish verified logout when the boundary/result already requires logout',
            'abort_with_report': 'stop and report when the current screenshot has no safe bounded action',
        },
        'visual_grid': visual_grid if isinstance(visual_grid, dict) else {},
    }


def _write_intervention_report(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    *,
    reason: str,
    commands_processed: int,
    last_result: dict[str, Any] | None,
    autonomous_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    observation = _latest_observation(last_result)
    page_fact = _load_page_fact(paths)
    flow_state = _load_flow_state(paths)
    control = dispatch.get('qqma_runner_control') if isinstance(dispatch.get('qqma_runner_control'), dict) else {}
    intervention_report_path = paths.get('intervention_report') or paths['event'].with_name(f'{paths["event"].stem.replace("_runner_event", "")}_intervention_report.json')
    blockers = list(flow_state.get('blockers') or []) if isinstance(flow_state, dict) else []
    if not blockers:
        blockers = [reason]
    recommended_actions = _recommended_actions_after_result(last_result or {})
    if not recommended_actions:
        recommended_actions = ['abort_with_report']
    screenshot_path = str(observation.get('screenshot_path') or page_fact.get('image_path') or '')
    visual_grid = _visual_grid_for_screenshot(screenshot_path) if screenshot_path else {}
    candidate_report = _candidate_report(
        dispatch,
        paths,
        observation,
        page_fact,
        flow_state if isinstance(flow_state, dict) else {},
        autonomous_state,
        visual_grid,
        commands_processed=commands_processed,
    )
    report = {
        'schema_version': 'qqma_intervention_report_v1',
        'status': 'needs_qqma_intervention',
        'reason': reason,
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'task_id': str(dispatch.get('task_id') or ''),
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'product_category': str(dispatch.get('product_category') or ''),
        'expected_usd_price': dispatch.get('expected_usd_price'),
        'max_usd_price': dispatch.get('max_usd_price'),
        'page_type': str(
            observation.get('page_type')
            or (flow_state.get('page_type') if isinstance(flow_state, dict) else '')
            or 'unknown'
        ),
        'screenshot_path': screenshot_path,
        'metadata_path': str(observation.get('metadata_path') or page_fact.get('metadata_path') or ''),
        'page_fact_path': str(paths.get('page_fact') or ''),
        'flow_state_path': str(paths.get('flow_state') or ''),
        'event_path': str(paths['event']),
        'commands_processed': int(commands_processed),
        'blockers': blockers,
        'recommended_actions': recommended_actions,
        'candidate_report': candidate_report,
        'visual_grid': visual_grid if isinstance(visual_grid, dict) else {},
        'autonomous_state': autonomous_state if isinstance(autonomous_state, dict) else {},
        'allowed_commands': list(control.get('allowed_commands') or []),
        'last_command_result': last_result or {},
        'flow_state': flow_state if isinstance(flow_state, dict) else {},
        'qqma_intervention': {
            'needed': True,
            'use_current_screenshot': str(observation.get('screenshot_path') or page_fact.get('image_path') or ''),
            'safe_boundary': 'Steam final authorize, skip-click recording, and verified logout remain runner-owned; QQMA must act only through the bounded tool contract on the current screenshot',
            'same_session_tool_only': True,
            'command_contract': control.get('command_contract') or {},
        },
        'checked_at': datetime.now(timezone.utc).isoformat(),
    }
    intervention_report_path.parent.mkdir(parents=True, exist_ok=True)
    report['intervention_report_path'] = str(intervention_report_path)
    intervention_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    event = _event_payload(
        dispatch,
        phase='purchase_navigation',
        screen_class=str(report.get('page_type') or 'unknown'),
        status='needs_qqma_intervention',
        recommended_actions=recommended_actions,
        risk='medium',
        extra={
            **report,
            'intervention_report_path': str(intervention_report_path),
            'awaiting_same_session_tool': True,
        },
    )
    write_runner_event(paths['event'], event)
    return {
        'status': 'needs_qqma_intervention',
        'reason': reason,
        'commands_processed': int(commands_processed),
        'intervention_report_path': str(intervention_report_path),
        'last_command_result': last_result or {},
    }


def _write_human_verification_intervention_report(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    post_login: dict[str, Any],
) -> dict[str, Any]:
    observation = _post_login_observation_capture(post_login)
    screenshot_path = str(observation.get('screenshot_path') or '')
    control = dispatch.get('qqma_runner_control') if isinstance(dispatch.get('qqma_runner_control'), dict) else {}
    intervention_report_path = paths.get('intervention_report') or paths['event'].with_name(f'{paths["event"].stem.replace("_runner_event", "")}_intervention_report.json')
    suggested_points = _human_verification_default_points(screenshot_path)
    report = {
        'schema_version': 'qqma_intervention_report_v1',
        'status': 'needs_qqma_intervention',
        'reason': 'runner clicked login and WOTB requested image-code human verification; QQMA must record the current screenshot and avoid captcha input automation',
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'task_id': str(dispatch.get('task_id') or ''),
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'product_category': str(dispatch.get('product_category') or ''),
        'expected_usd_price': dispatch.get('expected_usd_price'),
        'max_usd_price': dispatch.get('max_usd_price'),
        'page_type': 'human_verification_page',
        'screenshot_path': screenshot_path,
        'metadata_path': str(observation.get('metadata_path') or ''),
        'page_fact_path': str(paths.get('page_fact') or ''),
        'flow_state_path': str(paths.get('flow_state') or ''),
        'event_path': str(paths['event']),
        'commands_processed': 0,
        'blockers': ['human_verification_required'],
        'recommended_actions': ['abort_with_report'],
        'candidate_report': {
            'page_type': 'human_verification_page',
            'screenshot_path': screenshot_path,
            'metadata_path': str(observation.get('metadata_path') or ''),
            'suggested_agent_decision': (
                'Human verification input is outside the login runner path. QQMA must not use waiting here; keep manual handoff/report semantics.'
            ),
            'suggested_points': suggested_points,
            'qqma_decision_options': ['abort_with_report'],
            'qqma_command_mapping': {
                'abort_with_report': 'human verification blocks automation; stop and hand off instead of using waiting or blind clicks',
            },
        },
        'post_login_observation': post_login,
        'allowed_commands': list(control.get('allowed_commands') or []),
        'last_command_result': {
            'status': LOGIN_HUMAN_VERIFICATION_REQUIRED_STATUS,
            'action': 'login_submit',
            'post_action_capture': observation,
        },
        'flow_state': {},
        'qqma_intervention': {
            'needed': True,
            'use_current_screenshot': screenshot_path,
            'safe_boundary': 'human verification text entry only; no payment or purchase action is allowed on this screen',
            'same_session_tool_only': True,
            'command_contract': control.get('command_contract') or {},
        },
        'checked_at': datetime.now(timezone.utc).isoformat(),
    }
    intervention_report_path.parent.mkdir(parents=True, exist_ok=True)
    report['intervention_report_path'] = str(intervention_report_path)
    intervention_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    write_runner_event(paths['event'], _event_payload(
        dispatch,
        phase='login',
        screen_class='human_verification_page',
        status='needs_qqma_intervention',
        recommended_actions=['abort_with_report'],
        risk='medium',
        extra={**report, 'awaiting_same_session_tool': True},
    ))
    return {
        'status': 'needs_qqma_intervention',
        'reason': 'human_verification_required',
        'intervention_report_path': str(intervention_report_path),
        'post_login_observation': post_login,
    }


def _write_terminal_intervention_report(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    result: dict[str, Any],
    *,
    commands_processed: int,
) -> None:
    intervention_report_path = paths.get('intervention_report') or paths['event'].with_name(f'{paths["event"].stem.replace("_runner_event", "")}_intervention_report.json')
    status = str(result.get('status') or 'terminal')
    report = {
        'schema_version': 'qqma_intervention_report_v1',
        'status': status,
        'reason': 'runner reached terminal state; QQMA must not write additional commands for this task',
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'task_id': str(dispatch.get('task_id') or ''),
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'expected_usd_price': dispatch.get('expected_usd_price'),
        'max_usd_price': dispatch.get('max_usd_price'),
        'event_path': str(paths['event']),
        'commands_processed': int(commands_processed),
        'blockers': [],
        'recommended_actions': [],
        'candidate_report': {},
        'last_command_result': result,
        'qqma_intervention': {
            'needed': False,
            'use_current_screenshot': '',
            'safe_boundary': 'closed',
            'same_session_tool_only': True,
            'command_contract': {},
        },
        'awaiting_same_session_tool': False,
        'checked_at': datetime.now(timezone.utc).isoformat(),
    }
    intervention_report_path.parent.mkdir(parents=True, exist_ok=True)
    report['intervention_report_path'] = str(intervention_report_path)
    intervention_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def run_dispatch(
    dispatch: dict[str, Any],
    *,
    wait_launch_seconds: int = DEFAULT_WAIT_LOGIN_READY_SECONDS,
    continue_local_first: bool = True,
    launch_game_first_attempt: bool = True,
) -> dict[str, Any]:
    task_id = str(dispatch.get('task_id') or '')
    order_id = str(dispatch.get('source_order_id') or '')
    paths = _artifact_paths(task_id)
    flow_state_path = paths.get('flow_state') or Path('.')
    store_scans_dir = paths.get('store_scans') or (flow_state_path.parent / 'store_scans')
    paths['dispatch'].parent.mkdir(parents=True, exist_ok=True)
    store_scans_dir.mkdir(parents=True, exist_ok=True)
    if paths['command'].exists():
        if not _startup_command_is_resumable(dispatch, paths):
            _archive_consumed_command(paths, {'action': 'stale_startup_command'})
    for stale_key in ('page_fact', 'flow_state', 'autonomous_state', 'store_action_result', 'timing', 'intervention_report', 'login_agent_review'):
        stale_path = paths.get(stale_key)
        if not isinstance(stale_path, Path):
            continue
        try:
            stale_path.unlink()
        except FileNotFoundError:
            pass
    for stale_dir in (paths.get('command_history'), store_scans_dir):
        if isinstance(stale_dir, Path) and stale_dir.exists():
            shutil.rmtree(stale_dir, ignore_errors=True)
    paths['command_history'].mkdir(parents=True, exist_ok=True)
    store_scans_dir.mkdir(parents=True, exist_ok=True)
    paths['dispatch'].write_text(json.dumps(dispatch, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    write_runner_event(paths['event'], _event_payload(
        dispatch,
        phase='validation',
        screen_class='not_observed',
        status='schema_check_started',
        recommended_actions=[],
    ))

    schema = _load_task_schema()
    validation = schema.validate_task(dispatch)
    paths['schema'].write_text(json.dumps(asdict(validation), ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    status: dict[str, Any] = {
        'task_id': task_id,
        'source_order_id': str(dispatch.get('source_order_id') or ''),
        'status': validation.status,
        'schema_ok': bool(validation.ok),
        'checked_at': datetime.now(timezone.utc).isoformat(),
        'dispatch_path': str(paths['dispatch']),
        'schema_path': str(paths['schema']),
        'timing_path': str(paths['timing']),
        'event_path': str(paths['event']),
        'command_path': str(paths['command']),
        'intervention_report_path': str(paths['intervention_report']),
    }
    if not validation.ok:
        status['blockers'] = list(validation.blockers)
        write_runner_status(paths['status'], status)
        write_runner_event(paths['event'], _event_payload(
            dispatch,
            phase='validation',
            screen_class='not_observed',
            status='schema_failed',
            recommended_actions=[],
            risk='high',
            extra={'blockers': list(validation.blockers)},
        ))
        return status

    order = arsenal_orders.get_order(order_id)
    if not order and _dispatch_uses_validation_runtime_credentials(dispatch):
        order = dispatch
    if not order:
        raise RuntimeError('order not found')
    username, password = _resolve_credentials(order)
    status['runtime_lock_path'] = str(RUNTIME_LOCK_PATH)
    status['status'] = 'waiting_for_runtime_lock'
    write_runner_status(paths['status'], status)
    write_runner_event(paths['event'], _event_payload(
        dispatch,
        phase='login',
        screen_class='not_observed',
        status='waiting_for_runtime_lock',
        recommended_actions=[],
        extra={'runtime_lock_path': str(RUNTIME_LOCK_PATH)},
    ))
    login_attempts: list[dict[str, Any]] = []
    post_login: dict[str, Any] = {}
    result: subprocess.CompletedProcess[str] | None = None
    try:
        with _QQMARechargeRuntimeLock():
            write_runner_event(paths['event'], _event_payload(
                dispatch,
                phase='login',
                screen_class='launching',
                status='login_runner_started',
                recommended_actions=[],
                extra={'runtime_lock_path': str(RUNTIME_LOCK_PATH)},
            ))
            for attempt in range(1, LOGIN_RUNNER_MAX_ATTEMPTS + 1):
                try:
                    paths['timing'].unlink()
                except FileNotFoundError:
                    pass
                result = _run_windows_login(
                    username=username,
                    password=password,
                    target_server=str(dispatch.get('target_server') or dispatch.get('region') or ''),
                    timing_path=paths['timing'],
                    wait_launch_seconds=wait_launch_seconds,
                    agent_review_path=paths.get('login_agent_review'),
                    launch_game=bool(launch_game_first_attempt and attempt == 1),
                )
                timing_exists = paths['timing'].exists()
                timing_payload: dict[str, Any] = {}
                if timing_exists:
                    try:
                        timing_payload = json.loads(paths['timing'].read_text(encoding='utf-8'))
                    except Exception:
                        timing_payload = {}
                _archive_login_attempt_artifacts(paths, attempt)
                attempt_report = {
                    'attempt': attempt,
                    'returncode': result.returncode,
                    'timing_exists': timing_exists,
                    'submitted': timing_payload.get('submitted'),
                    'login_form_exited': timing_payload.get('login_form_exited'),
                    'reused_login_control_points': False,
                    'login_script_parameters_reused_from_first_attempt': attempt > 1,
                }
                login_attempts.append(attempt_report)
                prelaunch_warnings = list(getattr(result, 'prelaunch_warnings', []) or [])
                if prelaunch_warnings:
                    attempt_report['prelaunch_warnings'] = prelaunch_warnings
                status.update({
                    'status': 'login_submitted' if result.returncode == 0 and timing_exists else 'login_failed',
                    'returncode': result.returncode,
                    'timing_exists': timing_exists,
                    'stdout_tail': result.stdout[-1000:],
                    'stderr_tail': result.stderr[-1000:],
                    'login_attempts': login_attempts,
                })
                if prelaunch_warnings:
                    status['prelaunch_warnings'] = prelaunch_warnings
                write_runner_status(paths['status'], status)
                login_form_still_visible = timing_payload.get('submitted') is True and timing_payload.get('login_form_exited') is False
                if status['status'] != 'login_submitted' or login_form_still_visible:
                    attempt_report['retry_reason'] = 'login_form_still_visible' if login_form_still_visible else 'login_runner_failed'
                    if attempt < LOGIN_RUNNER_MAX_ATTEMPTS:
                        write_runner_event(paths['event'], _event_payload(
                            dispatch,
                            phase='login',
                            screen_class=str(attempt_report['retry_reason']),
                            status='login_retry_scheduled',
                            recommended_actions=[],
                            risk='medium',
                            extra={'login_attempts': login_attempts},
                        ))
                        continue
                    status['status'] = 'login_failed'
                    break
                if _dispatch_uses_main_control_flow(dispatch):
                    post_login = _capture_main_control_first_post_login_frame(dispatch, paths)
                    attempt_report['post_login_capture_ready'] = bool(post_login.get('ready_for_first_qqma_decision'))
                    status['post_login_observation'] = post_login
                    write_runner_status(paths['status'], status)
                    break
                post_login = _wait_for_post_login_observation(dispatch, paths)
                attempt_report['post_login_ready'] = bool(post_login.get('ready_for_shop_bootstrap'))
                attempt_report['post_login_still_login_page'] = _post_login_observation_is_login_page(post_login)
                attempt_report['post_login_human_verification_required'] = _post_login_observation_is_human_verification_page(post_login)
                status['post_login_observation'] = post_login
                write_runner_status(paths['status'], status)
                if attempt_report['post_login_human_verification_required']:
                    status['status'] = LOGIN_HUMAN_VERIFICATION_REQUIRED_STATUS
                    status['intervention_report'] = _write_human_verification_intervention_report(dispatch, paths, post_login)
                    write_runner_status(paths['status'], status)
                    return status
                if attempt_report['post_login_still_login_page']:
                    attempt_report['retry_reason'] = 'post_login_still_on_login_page'
                    if attempt < LOGIN_RUNNER_MAX_ATTEMPTS:
                        write_runner_event(paths['event'], _event_payload(
                            dispatch,
                            phase='login',
                            screen_class='login_page_after_submit',
                            status='login_retry_scheduled',
                            recommended_actions=[],
                            risk='medium',
                            extra={'login_attempts': login_attempts, 'post_login_observation': post_login},
                        ))
                        continue
                    status['status'] = 'login_failed'
                    break
                break
    finally:
        password = ''

    main_control_flow = _dispatch_uses_main_control_flow(dispatch)
    if status['status'] == 'login_submitted' and post_login and main_control_flow:
        status['status'] = 'login_runner_ready'
        status['post_login_observation'] = post_login
        write_runner_status(paths['status'], status)
        return status
    if status['status'] == 'login_submitted' and post_login and not _post_login_observation_is_login_page(post_login):
        timing_payload: dict[str, Any] = {}
        try:
            timing_payload = json.loads(paths['timing'].read_text(encoding='utf-8'))
        except Exception:
            timing_payload = {}
        if timing_payload.get('submitted') is True and timing_payload.get('login_form_exited') is False:
            status['status'] = 'login_retry_needed'
            write_runner_event(paths['event'], _event_payload(
                dispatch,
                phase='login',
                screen_class='login_form_still_visible',
                status='login_retry_needed',
                recommended_actions=[],
                risk='medium',
                extra={
                    'timing_path': str(paths['timing']),
                    'login_agent_review_path': str(paths.get('login_agent_review') or ''),
                },
            ))
            write_runner_status(paths['status'], status)
            return status
        if not post_login.get('ready_for_shop_bootstrap'):
            status['status'] = 'post_login_not_ready'
            status['post_login_observation'] = post_login
            write_runner_status(paths['status'], status)
            last_result = {
                'status': 'post_login_not_ready',
                'store_action': _post_login_observation_capture(post_login),
                'post_login_observation': post_login,
            }
            write_runner_event(paths['event'], _event_payload(
                dispatch,
                phase='purchase_preparation',
                screen_class=_page_type_value(post_login.get('first_capture') if isinstance(post_login.get('first_capture'), dict) else {}, default='not_observed'),
                status='needs_qqma_intervention',
                recommended_actions=['coordinate_click', 'abort_with_report'],
                risk='medium',
                extra={
                    'post_login_observation': post_login,
                    'awaiting_same_session_tool': True,
                },
            ))
            status['intervention_report'] = _write_intervention_report(
                dispatch,
                paths,
                reason='post-login lobby/shop bootstrap is blocked by an overlay or news popup; QQMA must use the current screenshot to close the overlay or enter shop directly',
                commands_processed=0,
                last_result=last_result,
                autonomous_state={},
            )
            write_runner_status(paths['status'], status)
            return status
        if main_control_flow:
            status['status'] = 'login_runner_ready'
            status['post_login_observation'] = post_login
            write_runner_status(paths['status'], status)
            return status
        shop_bootstrap = _run_post_login_shop_bootstrap(dispatch, paths, post_login)
        post_login['shop_bootstrap'] = shop_bootstrap
        if not shop_bootstrap.get('executed'):
            status['status'] = str(shop_bootstrap.get('status') or 'post_login_shop_bootstrap_failed')
            status['post_login_observation'] = post_login
            status['post_login_shop_bootstrap'] = shop_bootstrap
            last_result = {
                'status': status['status'],
                'action': 'post_login_shop_bootstrap',
                'store_action': (shop_bootstrap.get('result') or {}).get('store_action') if isinstance(shop_bootstrap.get('result'), dict) else {},
                'post_action_capture': (shop_bootstrap.get('result') or {}).get('post_action_capture') if isinstance(shop_bootstrap.get('result'), dict) else _post_login_observation_capture(post_login),
                'post_login_observation': post_login,
                'post_login_shop_bootstrap': shop_bootstrap,
            }
            status['intervention_report'] = _write_intervention_report(
                dispatch,
                paths,
                reason='post-login runner bootstrap failed once; QQMA must inspect the latest screenshot and choose the next shop-entry or recovery command',
                commands_processed=1,
                last_result=last_result,
                autonomous_state={},
            )
            write_runner_status(paths['status'], status)
            return status
        status['status'] = 'login_runner_ready'
        status['post_login_observation'] = post_login
        status['post_login_shop_bootstrap'] = shop_bootstrap
        category_bootstrap = _run_post_login_target_category_bootstrap(dispatch, paths, shop_bootstrap)
        post_login['target_category_bootstrap'] = category_bootstrap
        if str(category_bootstrap.get('status') or '').endswith('_failed') or str(category_bootstrap.get('status') or '').endswith('_rejected'):
            status['status'] = str(category_bootstrap.get('status') or 'post_login_target_category_bootstrap_failed')
            status['post_login_observation'] = post_login
            status['post_login_shop_bootstrap'] = shop_bootstrap
            status['post_login_target_category_bootstrap'] = category_bootstrap
            last_result = {
                'status': status['status'],
                'action': 'post_login_target_category_bootstrap',
                'store_action': (category_bootstrap.get('result') or {}).get('store_action') if isinstance(category_bootstrap.get('result'), dict) else {},
                'post_action_capture': (category_bootstrap.get('result') or {}).get('post_action_capture') if isinstance(category_bootstrap.get('result'), dict) else ((shop_bootstrap.get('result') or {}).get('post_action_capture') if isinstance(shop_bootstrap.get('result'), dict) else _post_login_observation_capture(post_login)),
                'post_login_observation': post_login,
                'post_login_shop_bootstrap': shop_bootstrap,
                'post_login_target_category_bootstrap': category_bootstrap,
            }
            status['intervention_report'] = _write_intervention_report(
                dispatch,
                paths,
                reason='post-login target category bootstrap failed; QQMA must inspect the current shop screenshot and confirm the target category rail point before product scrolling',
                commands_processed=2,
                last_result=last_result,
                autonomous_state={'category_switch_handoff': category_bootstrap.get('category_switch_handoff') if isinstance(category_bootstrap.get('category_switch_handoff'), dict) else {}},
            )
            write_runner_status(paths['status'], status)
            return status
        status['post_login_target_category_bootstrap'] = category_bootstrap
        if not continue_local_first:
            write_runner_status(paths['status'], status)
            return status
        local_first_result = _run_local_first_purchase_flow(dispatch, paths)
        status['local_first_purchase_flow'] = local_first_result
        if _terminal_result(local_first_result):
            status['status'] = str(local_first_result.get('status') or 'runner_terminal')
        elif str(local_first_result.get('status') or '') == 'needs_qqma_intervention':
            status['status'] = 'needs_qqma_intervention'
        write_runner_status(paths['status'], status)
        return status
    else:
        status['status'] = 'login_failed_credentials_requested'
        status['user_notification'] = _return_order_to_credential_collection_after_login_failure(order, status, paths)
        write_runner_status(paths['status'], status)
        write_runner_event(paths['event'], _event_payload(
            dispatch,
            phase='login',
            screen_class='login_failed',
            status='login_failed_credentials_requested',
            recommended_actions=[],
            risk='medium',
            extra={
                'returncode': result.returncode if result is not None else None,
                'timing_exists': bool(paths['timing'].exists()),
                'login_attempts': login_attempts,
                'user_session_step': 'collect_credentials',
            },
        ))
    return status


def run(
    order_id: str,
    operator_user_id: str,
    *,
    wait_launch_seconds: int = DEFAULT_WAIT_LOGIN_READY_SECONDS,
) -> dict[str, Any]:
    dispatch = _load_dispatch_override(order_id, operator_user_id) or arsenal_orders.create_qqma_recharge_dispatch(order_id, operator_user_id)
    return run_dispatch(
        dispatch,
        wait_launch_seconds=wait_launch_seconds,
        continue_local_first=not _dispatch_uses_main_control_flow(dispatch),
        launch_game_first_attempt=True,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Run QQMA WOTB login preparation for one dispatch.')
    parser.add_argument('--order-id', required=True)
    parser.add_argument('--operator-user-id', required=True)
    parser.add_argument('--wait-launch-seconds', type=int, default=DEFAULT_WAIT_LOGIN_READY_SECONDS)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        status = run(
            args.order_id,
            args.operator_user_id,
            wait_launch_seconds=args.wait_launch_seconds,
        )
        print(json.dumps(status, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if status.get('status') in {
            'login_submitted',
            'login_runner_ready',
            'needs_qqma_intervention',
            'product_not_found',
            TERMINAL_OUT_OF_STOCK_STATUS,
            TERMINAL_PURCHASE_COMPLETED_STATUS,
            TERMINAL_AUTHORIZATION_CLICK_SKIPPED_STATUS,
        } else 2
    except Exception as exc:
        payload = {
            'source_order_id': args.order_id,
            'status': 'runner_failed',
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:500],
            'checked_at': datetime.now(timezone.utc).isoformat(),
        }
        task_id = f'qqma-recharge-{args.order_id}'
        paths = _artifact_paths(task_id)
        write_runner_status(paths['status'], payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
