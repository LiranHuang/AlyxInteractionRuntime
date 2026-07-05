from __future__ import annotations

import argparse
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

from qq_agent_service.app import arsenal_orders, qqma_recharge_queue
from qq_agent_service.app.acl import role_members
from qq_agent_service.app.outbound_service import send_private_reply
from qq_agent_service.app.qqma_recharge_runner import (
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
HUMAN_VERIFICATION_RUNNER_PATH = QQAGENT_ROOT / 'scripts/steam_wotb_human_verification.py'
STEAM_WOTB_APP_ID = '444200'
COMMAND_POLL_INTERVAL_SECONDS = 1


def _load_dispatch_override(order_id: str, operator_user_id: str) -> dict[str, Any] | None:
    override_path = str(os.environ.get(DISPATCH_OVERRIDE_ENV) or '').strip()
    env_override_path = bool(override_path)
    if not override_path:
        override_path = str(_artifact_paths(f'qqma-recharge-{str(order_id or "").strip()}').get('dispatch_override') or '').strip()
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
    if env_override_path and str(dispatch.get('operator_user_id') or '').strip() != str(operator_user_id or '').strip():
        raise ValueError('dispatch override operator_user_id does not match --operator-user-id')
    return dispatch
DEFAULT_WAIT_LOGIN_READY_SECONDS = 90
LOGIN_RUNNER_MAX_ATTEMPTS = 3
POST_ACTION_CAPTURE_DELAY_SECONDS = 2.0
POST_LOGIN_READY_TIMEOUT_SECONDS = 75.0
POST_LOGIN_READY_POLL_INTERVAL_SECONDS = 2.0
AUTONOMOUS_SCAN_MAX_ACTIONS = 8
AUTONOMOUS_SCROLLS_PER_CATEGORY = 2
GOLD_VISUAL_ANCHOR_RECOVERY_SCROLL_DELTA = 2400
PAYMENT_AUTHORIZE_REVEAL_MAX_ATTEMPTS = 2
DETAIL_PURCHASE_PAGE_SWITCH_MAX_ATTEMPTS = 5
AUTONOMOUS_CATEGORY_KEYS = {
    'hot',
    'discount',
    'single_discount',
    'resource',
    'tank',
    'gold',
    'premium',
    'container',
}
GARAGE_PUSH_PANEL_POINT_FRACTION = (0.875, 0.385)
LUCKY_VARIANT_TARGETS = ('幸运V级', '幸运VI级', '幸运VII级', '幸运VIII级')
TERMINAL_OUT_OF_STOCK_STATUS = 'product_out_of_stock'
TERMINAL_PURCHASE_COMPLETED_STATUS = 'purchase_completed'
TERMINAL_AUTHORIZATION_CLICK_SKIPPED_STATUS = 'authorization_click_skipped_no_purchase'
LOGIN_HUMAN_VERIFICATION_REQUIRED_STATUS = 'login_human_verification_required'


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


def _resident_command_wait_metadata() -> dict[str, Any]:
    return {'command_wait_mode': 'resident_until_terminal'}


def _powershell_bin() -> str:
    for candidate in (
        '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',
        'powershell.exe',
        'powershell',
    ):
        if Path(candidate).exists() or shutil.which(candidate):
            return candidate
    raise RuntimeError('PowerShell not found for Windows WOTB automation')


def _taskkill_bin() -> str | None:
    for candidate in ('/mnt/c/Windows/System32/taskkill.exe', 'taskkill.exe'):
        if Path(candidate).exists() or shutil.which(candidate):
            return candidate
    return None


def _stop_existing_wotb() -> None:
    taskkill = _taskkill_bin()
    if not taskkill:
        return
    for image_name in ('wotblitz.exe', 'WorldOfTanksBlitz.exe'):
        subprocess.run(
            [taskkill, '/IM', image_name, '/F'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )


def _windows_path(path: Path) -> str:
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
    stripped = text.lstrip('/')
    if stripped.startswith('wsl.localhost/') or stripped.startswith('wsl$/'):
        while '//' in stripped:
            stripped = stripped.replace('//', '/')
        text = '//' + stripped
    for prefix in ('//wsl.localhost/Ubuntu-22.04/', '//wsl$/Ubuntu-22.04/'):
        if text.startswith(prefix):
            text = '/' + text[len(prefix):]
            break
    path = Path(text)
    return path if path.is_absolute() else QQAGENT_ROOT / path


def _top_left_close_x_point(image_path: str) -> list[int] | None:
    path = _local_artifact_path(image_path)
    if not path or not path.exists():
        return None
    try:
        from PIL import Image

        image = Image.open(path).convert('RGB')
        width, height = image.size
        crop = image.crop((0, 0, min(width, 220), min(height, 220)))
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
        for center_x in range(45, min(145, crop.width - 15)):
            for center_y in range(55, min(155, crop.height - 15)):
                diag_a = 0
                diag_b = 0
                for offset in range(-18, 19):
                    if (center_x + offset, center_y + offset) in bright:
                        diag_a += 1
                    if (center_x + offset, center_y - offset) in bright:
                        diag_b += 1
                score = min(diag_a, diag_b)
                if score >= 10 and score > best_score:
                    best_score = score
                    best_point = [center_x, center_y]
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
        "请重新确认并发送账号密码，Alyx 会重新接上流程：\n"
        "第一行：登录账号\n"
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
    if user_id and order_id:
        arsenal_orders.set_session(user_id, {'step': 'collect_credentials', 'order_id': order_id})
    marker = _login_failure_notice_marker(paths)
    if marker.exists():
        return {'success': True, 'deduped': True, 'marker_path': str(marker)}
    sent = _notify_order_user(order, _credential_retry_prompt(order, status), source='qqma_recharge_login_failed')
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({
        'order_id': order_id,
        'user_id': user_id,
        'status': 'login_failed_credentials_requested',
        'attempts': len(list(status.get('login_attempts') or [])),
        'notified_at': datetime.now(timezone.utc).isoformat(),
        'send_result': sent,
    }, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return sent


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


def _login_control_points_from_timing(timing_payload: dict[str, Any]) -> dict[str, Any]:
    controls = timing_payload.get('controls') if isinstance(timing_payload.get('controls'), dict) else {}
    points: dict[str, Any] = {}
    for source_name, target_name in (
        ('email', 'email_point'),
        ('password', 'password_point'),
        ('login_button', 'login_button_point'),
    ):
        item = controls.get(source_name) if isinstance(controls.get(source_name), dict) else {}
        center = item.get('center')
        if not isinstance(center, list) or len(center) != 2:
            return {}
        try:
            points[target_name] = [int(round(float(center[0]))), int(round(float(center[1])))]
        except (TypeError, ValueError):
            return {}
    return points


def _run_windows_login(
    *,
    username: str,
    password: str,
    target_server: str = '',
    timing_path: Path,
    wait_launch_seconds: int,
    agent_review_path: Path | None = None,
    agent_decision: dict[str, Any] | None = None,
    launch_game: bool = True,
) -> subprocess.CompletedProcess[str]:
    cwd = _windows_path(QQAGENT_ROOT)
    timing = _windows_path(timing_path)
    if launch_game:
        _stop_existing_wotb()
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
    point_args = ''
    if isinstance(agent_decision, dict) and agent_decision:
        point_args = (
            f' --email-point {_cmd_quote(_agent_point_arg(agent_decision, "email_point", "email"))}'
            f' --password-point {_cmd_quote(_agent_point_arg(agent_decision, "password_point", "password"))}'
            f' --login-button-point {_cmd_quote(_agent_point_arg(agent_decision, "login_button_point", "login_button"))}'
        )
    review_arg = f' --agent-review-output {_ps_quote(_windows_path(agent_review_path))}' if agent_review_path else ''
    target_server_arg = f' --target-server {_cmd_quote(str(target_server).strip().lower())}' if str(target_server or '').strip() else ''
    command = (
        f'Set-Location -LiteralPath {_ps_quote(cwd)}; '
        f'python scripts\\steam_wotb_login_once.py --window-title-keyword "Blitz" '
        f'--timing-output {_ps_quote(timing)} '
        f'--wait-login-ready-timeout {max(1, int(wait_launch_seconds))} '
        f'--wait-login-exit-timeout 45{target_server_arg}{review_arg}{point_args}; '
        'exit $LASTEXITCODE'
    )
    return subprocess.run(
        [_powershell_bin(), '-NoProfile', '-Command', command],
        input=f'{username}\n{password}\n',
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=max(90, int(wait_launch_seconds) + 75),
    )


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
    cwd = _windows_path(QQAGENT_ROOT)
    command_text = (
        f'Set-Location -LiteralPath {_ps_quote(cwd)}; '
        'python scripts\\steam_wotb_store_page_runner.py '
        f'--dispatch {_cmd_quote(_windows_path(paths["dispatch"]))} '
        f'--command {_cmd_quote(_windows_path(command_path))} '
        f'--output {_cmd_quote(_windows_path(paths["purchase_plan"]))} '
        f'--capture-dir {_cmd_quote(_windows_path(paths["purchase_plan"].parent / "store_scans"))} '
        '--execute; '
        'exit $LASTEXITCODE'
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


def _run_windows_capture_current_page(paths: dict[str, Path]) -> subprocess.CompletedProcess[str]:
    cwd = _windows_path(QQAGENT_ROOT)
    command_text = (
        f'Set-Location -LiteralPath {_ps_quote(cwd)}; '
        'python scripts\\steam_wotb_capture_sample.py '
        '--screen-id unknown '
        '--window-title-keyword "Blitz" '
        '--note "qqma_runner_post_action_observation" '
        f'--output-dir {_cmd_quote(_windows_path(paths["purchase_plan"].parent / "store_scans"))}; '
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


def _run_windows_click_capture_point(capture: dict[str, Any], relative_point: list[int]) -> subprocess.CompletedProcess[str]:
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
        '--action dismiss_popup '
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


def _capture_payload(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    payload = _json_from_stdout(result.stdout)
    screen_id = str(payload.get('screen_id') or 'unknown')
    screenshot_path = str(payload.get('image_path') or '')
    screen_id_inference = ''
    if screen_id == 'unknown' and payload.get('image_path'):
        try:
            runner = _load_store_page_runner()
            metadata = {
                'screen_id': screen_id,
                'image_path': screenshot_path,
                'metadata_path': str(payload.get('metadata_path') or ''),
                'window_rect': payload.get('window_rect'),
                'ocr_text': str(payload.get('ocr_text') or ''),
                'note': str(payload.get('note') or ''),
            }
            inferred = runner.infer_screen_id(runner.enrich_metadata_with_ocr(metadata))
            if isinstance(inferred, dict):
                screen_id = str(inferred.get('screen_id') or screen_id)
        except Exception:
            screen_id = screen_id or 'unknown'
    shop_cart_point = _top_right_shop_cart_point(screenshot_path)
    looks_like_login_page = _looks_like_wotb_login_page(screenshot_path)
    looks_like_logged_out_start = _looks_like_wotb_logged_out_start_page(screenshot_path)
    looks_like_human_verification = _looks_like_wotb_human_verification_page(screenshot_path)
    if screen_id in {'unknown', 'lobby_page'} and not shop_cart_point and not looks_like_login_page and not looks_like_logged_out_start and not looks_like_human_verification:
        if _has_top_left_close_x(screenshot_path):
            screen_id_inference = 'post_login_close_x_without_shop_cart'
            screen_id = 'news_popup'
        elif screen_id == 'lobby_page':
            screen_id_inference = 'post_login_lobby_without_shop_cart'
            screen_id = 'news_popup'
    return {
        'ok': result.returncode == 0,
        'returncode': result.returncode,
        'metadata_path': str(payload.get('metadata_path') or ''),
        'screenshot_path': screenshot_path,
        'screen_id': screen_id,
        'screen_id_inference': screen_id_inference,
        'stdout_tail': result.stdout[-1000:],
        'stderr_tail': result.stderr[-1000:],
    }


def _dismiss_post_login_close_x(paths: dict[str, Path]) -> dict[str, Any]:
    first_capture = _capture_payload(_run_windows_capture_current_page(paths))
    screenshot_path = str(first_capture.get('screenshot_path') or '')
    screen_id = str(first_capture.get('screen_id') or '')
    runner_auto_dismiss = screen_id in {'news_popup', 'task_popup'}
    close_x_detected = _has_top_left_close_x(screenshot_path)
    report: dict[str, Any] = {
        'first_capture': first_capture,
        'close_x_detected': close_x_detected,
        'runner_auto_dismiss': runner_auto_dismiss,
        'dismissed': False,
    }
    if _top_right_shop_cart_point(screenshot_path):
        report['close_x_detected'] = False
        report['close_x_skipped_reason'] = 'shop_cart_already_visible'
        return report
    if _looks_like_wotb_login_page(screenshot_path):
        report['close_x_skipped_reason'] = 'login_page_back_arrow'
        return report
    if str(first_capture.get('screen_id') or '') == 'product_popup':
        report['close_x_skipped_reason'] = 'product_popup_requires_order_match'
        return report
    if close_x_detected or runner_auto_dismiss:
        report['screen_id_macro'] = 'dismiss_popup' if runner_auto_dismiss else ''
        report['auto_dismiss_reason'] = 'screen_id_macro' if runner_auto_dismiss else 'visible_close_x'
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
            report['post_dismiss_capture'] = _capture_payload(_run_windows_capture_current_page(paths))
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
        if isinstance(capture, dict) and (capture.get('screenshot_path') or capture.get('metadata_path') or capture.get('screen_id')):
            return dict(capture)
    return {}


def _post_login_observation_is_login_page(report: dict[str, Any]) -> bool:
    capture = _post_login_observation_capture(report)
    screenshot_path = str(capture.get('screenshot_path') or '').strip()
    if not screenshot_path:
        return False
    return _looks_like_wotb_login_page(screenshot_path)


def _wait_for_post_login_observation(paths: dict[str, Path]) -> dict[str, Any]:
    deadline = time.monotonic() + POST_LOGIN_READY_TIMEOUT_SECONDS
    attempts = 0
    last_report: dict[str, Any] = {}
    while True:
        attempts += 1
        report = _dismiss_post_login_close_x(paths)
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
        last_report = report
        if time.monotonic() >= deadline:
            last_report['ready_for_shop_bootstrap'] = False
            last_report['timeout_seconds'] = POST_LOGIN_READY_TIMEOUT_SECONDS
            return last_report
        time.sleep(POST_LOGIN_READY_POLL_INTERVAL_SECONDS)


def _write_post_login_bootstrap_command(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    post_login: dict[str, Any],
) -> dict[str, Any]:
    if paths['command'].exists():
        return {'written': False, 'reason': 'command_already_exists'}
    store_entry_hint = str(dispatch.get('store_entry_hint') or '')
    if store_entry_hint not in {'top_right_shop_cart', 'gold_balance_plus', 'garage_right_promo_panel'}:
        return {'written': False, 'reason': 'unsupported_store_entry_hint'}
    capture = post_login.get('post_dismiss_capture') or post_login.get('first_capture') or {}
    screenshot_path = str(capture.get('screenshot_path') or '')
    screen_id = str(capture.get('screen_id') or 'lobby_page').strip() or 'lobby_page'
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
            'action': 'continue_to_shop',
            'reason': 'deterministic post-login garage push panel bootstrap; target product is bound to 推送',
            'agent_decision': {
                'screen_id': screen_id,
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
    shop_cart_point = post_login.get('shop_cart_point') or _top_right_shop_cart_point(screenshot_path)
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
        'action': 'continue_to_shop',
        'reason': 'deterministic post-login shop cart bootstrap; runner observed the top-right white shop cart',
        'agent_decision': {
            'screen_id': screen_id,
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
        recommended_actions=['pause_for_master'],
        risk='low',
        extra={
            'action': normalized.get('action'),
            'reason': normalized.get('reason'),
            'archived_command_path': archived_command_path,
            'bootstrap_command': bootstrap,
            'autonomous_policy': 'runner executes the deterministic post-login shop entry before handing product navigation to QQMA',
        },
    ))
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
    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr(metadata))
    if str(metadata.get('screen_id') or '') not in {'shop_page', 'product_page'}:
        return {
            'status': 'post_login_target_category_bootstrap_skipped',
            'executed': False,
            'reason': 'post_shop_screen_not_category_rail',
            'target_category': category,
            'screen_id': str(metadata.get('screen_id') or 'unknown'),
        }
    command = _autonomous_category_command(dispatch, metadata, category)
    if not command:
        return {
            'status': 'post_login_target_category_bootstrap_failed',
            'executed': False,
            'reason': 'target_category_point_unavailable',
            'target_category': category,
            'screen_id': str(metadata.get('screen_id') or 'unknown'),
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
        screen_class=str(metadata.get('screen_id') or 'shop_page'),
        status='post_login_target_category_bootstrap_started',
        recommended_actions=['pause_for_master'],
        risk='low',
        extra={
            'action': normalized.get('action'),
            'reason': normalized.get('reason'),
            'target_category': category,
            'archived_command_path': archived_command_path,
            'autonomous_policy': 'runner enters the order target category before QQMA product navigation',
        },
    ))
    result = _execute_command(dispatch, paths, normalized, command_path=Path(archived_command_path))
    result['archived_command_path'] = archived_command_path
    status = str(result.get('status') or '')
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


def _submit_qqma_tool_loop(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    *,
    operator_user_id: str,
    post_login: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        from qq_agent_service.app import qqma_recharge_dispatcher

        submission = qqma_recharge_dispatcher.submit_recharge_dispatch(
            dispatch,
            operator_user_id=str(operator_user_id or dispatch.get('operator_user_id') or '534612161'),
            runner_info={
                'started': True,
                'pid': os.getpid(),
                'login_ready': bool((post_login or {}).get('ready_for_shop_bootstrap')),
                'tool_script': str(QQAGENT_ROOT / 'scripts' / 'qqma_recharge_tool.py'),
            },
        )
    except Exception as exc:
        submission = {'submitted': False, 'reason': f'{exc.__class__.__name__}: {str(exc)[:180]}'}
    write_runner_event(paths['event'], _event_payload(
        dispatch,
        phase='purchase_preparation',
        screen_class=str(((post_login or {}).get('post_dismiss_capture') or (post_login or {}).get('first_capture') or {}).get('screen_id') or 'unknown'),
        status='qqma_tool_loop_submitted' if submission.get('submitted') else 'qqma_tool_loop_submit_failed',
        recommended_actions=['observe_page', 'dismiss_popup', 'continue_to_shop', 'scroll_store'],
        risk='low' if submission.get('submitted') else 'medium',
        extra={
            'qqma_tool_loop_submission': submission,
            'qqma_recharge_tool': str(QQAGENT_ROOT / 'scripts' / 'qqma_recharge_tool.py'),
            'post_login_observation': post_login or {},
            'awaiting_next_command': False,
            'deprecated_command_path': str(paths['command']),
            'controller_mode': 'qqma_internal_tool_loop',
        },
    ))
    return submission


def _json_from_stdout(stdout: str) -> dict[str, Any]:
    try:
        payload = json.loads(stdout or '{}')
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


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
        str(payload.get('status') or '') == 'store_page_action_executed'
        and str(payload.get('action') or '') == 'logout_account'
        and bool(payload.get('verified_logout'))
    )


def _payment_authorization_completed(paths: dict[str, Path]) -> bool:
    try:
        payload = json.loads(_payment_authorization_marker_path(paths).read_text(encoding='utf-8'))
    except Exception:
        return False
    return (
        str(payload.get('status') or '') == 'store_page_action_executed'
        and str(payload.get('action') or '') == 'confirm_payment'
        and bool(payload.get('executed'))
    )


def _payment_authorization_click_skipped(paths: dict[str, Path]) -> bool:
    try:
        payload = json.loads(_payment_authorization_marker_path(paths).read_text(encoding='utf-8'))
    except Exception:
        return False
    return (
        str(payload.get('status') or '') == 'store_page_action_executed'
        and str(payload.get('action') or '') == 'confirm_payment'
        and str(payload.get('authorization_channel') or '') == 'live_final_purchase_execution'
        and bool(payload.get('skip_click_execution'))
    )


def _write_payment_authorization_marker(paths: dict[str, Path], result: dict[str, Any], payload: dict[str, Any]) -> None:
    marker = _payment_authorization_marker_path(paths)
    purchase_plan = payload.get('purchase_plan') if isinstance(payload.get('purchase_plan'), dict) else {}
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({
        'status': str(result.get('status') or ''),
        'action': str(result.get('action') or ''),
        'executed': bool(payload.get('executed')),
        'authorization_channel': str(purchase_plan.get('authorization_channel') or ('live_final_purchase_execution' if payload.get('executed') else '')),
        'skip_click_execution': bool(purchase_plan.get('skip_click_execution')),
        'recorded_at': datetime.now(timezone.utc).isoformat(),
        'purchase_plan': purchase_plan,
        'screenshot_path': str(payload.get('screenshot_path') or ''),
    }, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _payment_boundary_pause_logout_command(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    command: dict[str, Any],
) -> dict[str, Any] | None:
    if str(command.get('action') or '').strip() != 'pause_for_master':
        return None
    try:
        report = json.loads(paths['intervention_report'].read_text(encoding='utf-8'))
    except Exception:
        return None
    candidate = report.get('candidate_report') if isinstance(report.get('candidate_report'), dict) else {}
    handoff = candidate.get('payment_confirmation_handoff') if isinstance(candidate.get('payment_confirmation_handoff'), dict) else {}
    if not handoff:
        return None
    metadata = {
        'screen_id': str(handoff.get('screen_id') or report.get('screen_id') or 'payment_page'),
        'image_path': str(handoff.get('screenshot_path') or report.get('screenshot_path') or ''),
        'metadata_path': str(handoff.get('metadata_path') or report.get('metadata_path') or ''),
    }
    return _autonomous_logout_command(
        dispatch,
        metadata,
        'pause_for_master was requested at the Steam authorization boundary; unified purchase-flow exit requires verified logout instead of holding on the payment page',
    )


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
    if _payment_authorization_click_skipped(paths):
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
    if action == 'pause_for_master':
        return {'status': 'paused_for_master', 'action': action}
    if _terminal_requires_logout(action) and not _logout_completed(paths):
        report = command.get('report') if isinstance(command.get('report'), dict) else {}
        return {
            'status': 'logout_required_before_terminal',
            'action': action,
            'required_next_action': 'logout_account',
            'reason': 'terminal command is blocked until logout_account succeeds; logout is the only purchase-flow exit',
            'pending_terminal_status': str(command.get('terminal_status') or ('purchase_completed' if action == 'finalize_purchase_success' else 'aborted_by_qqma')),
            'report': report,
        }
    if action == 'abort_with_report':
        status = str(command.get('terminal_status') or 'aborted_by_qqma')
        report = command.get('report') if isinstance(command.get('report'), dict) else {}
        order_id = str(dispatch.get('source_order_id') or '').strip()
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
        target = str(dispatch.get('target_product_name') or report.get('target_product_name') or '')
        price = str(dispatch.get('expected_usd_price') or dispatch.get('max_usd_price') or report.get('target_usd') or '')
        reason = str(report.get('reason') or command.get('reason') or status)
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
    if action == 'retry_login':
        return {'status': 'retry_login_requested', 'action': action}
    if action == 'finalize_purchase_success':
        if _payment_authorization_click_skipped(paths):
            order_id = str(dispatch.get('source_order_id') or '').strip()
            evidence = command.get('purchase_success_evidence') if isinstance(command.get('purchase_success_evidence'), dict) else {}
            note = (
                'QQMA 授权页核对完成：已核对商品/USD/授权按钮，skip_click_execution 跳过最终授权点击，'
                'runner 已关闭 Steam 页面并完成登出；未发生真实购买。'
            )
            order = arsenal_orders.cancel_order(order_id, str(command.get('operator_user_id') or dispatch.get('operator_user_id') or '534612161'), note)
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
                'required_next_action': 'abort_with_report',
                'reason': 'finalize_purchase_success requires a recorded executed confirm_payment; QQMA confirm_payment alone is not purchase evidence',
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
        user_text = f'你的铁血军火库订单已完成：{order_id}\n账号已登出，账号凭据已清除。'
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
    if action == 'submit_login_controls':
        order_id = str(dispatch.get('source_order_id') or '').strip()
        order = arsenal_orders.get_order(order_id)
        if not order:
            raise RuntimeError('order not found for submit_login_controls')
        username, password = _resolve_credentials(order)
        try:
            result = _run_windows_login(
                username=username,
                password=password,
                target_server=str(dispatch.get('region') or ''),
                timing_path=paths['timing'],
                wait_launch_seconds=5,
                agent_review_path=paths.get('login_agent_review'),
                agent_decision=command.get('agent_decision') if isinstance(command.get('agent_decision'), dict) else {},
                launch_game=False,
            )
        finally:
            password = ''
        report: dict[str, Any] = {
            'status': 'login_controls_submitted' if result.returncode == 0 and paths['timing'].exists() else 'login_controls_failed',
            'action': action,
            'returncode': result.returncode,
            'timing_path': str(paths['timing']),
            'stdout_tail': result.stdout[-1000:],
            'stderr_tail': result.stderr[-1000:],
        }
        if report['status'] == 'login_controls_submitted':
            post_login = _wait_for_post_login_observation(paths)
            report['post_login_observation'] = post_login
            if post_login.get('ready_for_shop_bootstrap'):
                shop_bootstrap = _run_post_login_shop_bootstrap(dispatch, paths, post_login)
                report['status'] = str(shop_bootstrap.get('status') or 'post_login_shop_bootstrap_failed')
                report['post_login_shop_bootstrap'] = shop_bootstrap
        return report
    if action in SAFE_ACTION_REQUIRED_COMMANDS:
        result = _run_windows_safe_action(command)
        return {
            'status': 'safe_action_executed' if result.returncode == 0 else 'safe_action_failed',
            'action': action,
            'returncode': result.returncode,
            'stdout_tail': result.stdout[-1000:],
            'stderr_tail': result.stderr[-1000:],
        }
    if action in RUNNER_OBSERVED_STORE_COMMANDS:
        result = _run_windows_store_page_action(paths, command_path or paths['command'])
        payload = _json_from_stdout(result.stdout)
        report = {
            'status': 'store_page_action_executed' if result.returncode == 0 else 'store_page_action_failed',
            'action': action,
            'returncode': result.returncode,
            'purchase_plan_path': str(paths['purchase_plan']),
            'stdout_tail': result.stdout[-1000:],
            'stderr_tail': result.stderr[-1000:],
        }
        if payload:
            report['store_action'] = {
                'screen_id': str(payload.get('screen_id') or ''),
                'requires_post_action_screenshot': bool(payload.get('requires_post_action_screenshot', True)),
                'screenshot_path': str(payload.get('screenshot_path') or ''),
                'scroll_method': str(payload.get('scroll_method') or ''),
                'executed': bool(payload.get('executed')),
            }
            purchase_plan = payload.get('purchase_plan') if isinstance(payload.get('purchase_plan'), dict) else {}
            post_buy_reveal = purchase_plan.get('post_buy_payment_reveal') if isinstance(purchase_plan.get('post_buy_payment_reveal'), dict) else {}
            if post_buy_reveal:
                report['store_action']['post_buy_payment_reveal'] = post_buy_reveal
            post_variant_reveal = purchase_plan.get('post_variant_payment_reveal') if isinstance(purchase_plan.get('post_variant_payment_reveal'), dict) else {}
            if post_variant_reveal:
                report['store_action']['post_variant_payment_reveal'] = post_variant_reveal
            if action == 'confirm_payment' and result.returncode == 0 and (bool(payload.get('executed')) or bool(purchase_plan.get('skip_click_execution'))):
                _write_payment_authorization_marker(paths, report, payload)
        if result.returncode == 0:
            time.sleep(POST_ACTION_CAPTURE_DELAY_SECONDS)
            capture = _run_windows_capture_current_page(paths)
            capture_payload = _capture_payload(capture)
            report['post_action_capture'] = {
                'ok': bool(capture_payload.get('ok')),
                'returncode': int(capture_payload.get('returncode') or capture.returncode),
                'metadata_path': str(capture_payload.get('metadata_path') or ''),
                'screenshot_path': str(capture_payload.get('screenshot_path') or capture_payload.get('image_path') or ''),
                'screen_id': str(capture_payload.get('screen_id') or 'unknown'),
                'stdout_tail': capture.stdout[-1000:],
                'stderr_tail': capture.stderr[-1000:],
            }
            if capture_payload.get('screen_id_inference'):
                report['post_action_capture']['screen_id_inference'] = str(capture_payload.get('screen_id_inference') or '')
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
    if status in {TERMINAL_OUT_OF_STOCK_STATUS, TERMINAL_PURCHASE_COMPLETED_STATUS, TERMINAL_AUTHORIZATION_CLICK_SKIPPED_STATUS}:
        return []
    if status == 'logout_required_before_terminal':
        return ['logout_account', 'pause_for_master']
    if status == 'post_login_not_ready':
        return ['dismiss_popup', 'pause_for_master']
    if status in {'paused_for_master', 'aborted_by_qqma', 'retry_login_requested'}:
        return ['pause_for_master']
    if status.endswith('_failed') or status in {'command_ignored'}:
        return ['pause_for_master', 'abort_with_report']
    if action == 'logout_account':
        return ['abort_with_report', 'finalize_purchase_success', 'pause_for_master']
    if action == 'confirm_payment':
        return ['logout_account', 'pause_for_master']
    if action in RUNNER_OBSERVED_STORE_COMMANDS:
        return ['adjust_view', 'return_to_shop', 'continue_to_shop', 'scroll_store', 'select_product', 'select_product_variant', 'switch_purchase_page', 'click_product_buy', 'confirm_payment', 'pause_for_master']
    if action == 'submit_login_controls':
        return ['continue_to_shop', 'retry_login', 'pause_for_master']
    if action in SAFE_ACTION_REQUIRED_COMMANDS:
        return ['continue_to_shop', 'retry_server_connect', 'pause_for_master']
    return ['pause_for_master']


def _is_terminal_command_result(result: dict[str, Any]) -> bool:
    return str(result.get('status') or '') in {
        'paused_for_master',
        'aborted_by_qqma',
        'retry_login_requested',
        TERMINAL_OUT_OF_STOCK_STATUS,
        TERMINAL_PURCHASE_COMPLETED_STATUS,
        TERMINAL_AUTHORIZATION_CLICK_SKIPPED_STATUS,
    }


def _load_purchase_plan(paths: dict[str, Path]) -> dict[str, Any]:
    try:
        payload = json.loads(paths['purchase_plan'].read_text(encoding='utf-8'))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _current_purchase_plan(dispatch: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    planner = _load_purchase_planner()
    return asdict(planner.build_plan(dispatch, metadata))


def _write_current_purchase_plan(paths: dict[str, Path], metadata: dict[str, Any], plan: dict[str, Any]) -> None:
    payload = {
        'ok': bool(plan.get('ok')),
        'action': 'observe_current_page',
        'screen_id': str(metadata.get('screen_id') or plan.get('screen_id') or 'unknown'),
        'purchase_plan': plan,
        'metadata_path': str(metadata.get('metadata_path') or ''),
        'screenshot_path': str(metadata.get('image_path') or ''),
        'observed_at': datetime.now(timezone.utc).isoformat(),
    }
    paths['purchase_plan'].write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _latest_observation(last_result: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(last_result, dict):
        return {}
    for key in ('post_action_capture', 'store_action'):
        value = last_result.get(key)
        if isinstance(value, dict) and (value.get('screenshot_path') or value.get('metadata_path') or value.get('screen_id')):
            return value
    return {}


def _load_observation_metadata(observation: dict[str, Any]) -> dict[str, Any]:
    metadata_path = _local_artifact_path(str(observation.get('metadata_path') or ''))
    if metadata_path and metadata_path.exists():
        try:
            payload = json.loads(metadata_path.read_text(encoding='utf-8'))
            if isinstance(payload, dict):
                for key in ('image_path', 'metadata_path'):
                    local_path = _local_artifact_path(str(payload.get(key) or ''))
                    if local_path:
                        payload[key] = str(local_path)
                return payload
        except Exception:
            pass
    metadata: dict[str, Any] = {}
    if observation.get('screen_id'):
        metadata['screen_id'] = str(observation.get('screen_id') or 'unknown')
    if observation.get('screenshot_path'):
        local_image = _local_artifact_path(str(observation.get('screenshot_path') or ''))
        metadata['image_path'] = str(local_image or observation.get('screenshot_path') or '')
    if observation.get('metadata_path'):
        metadata['metadata_path'] = str(observation.get('metadata_path') or '')
    return metadata


def _dispatch_ingame_category_hint(dispatch: dict[str, Any]) -> str:
    hint = str(dispatch.get('ingame_shop_category_hint') or '').strip()
    if hint:
        return hint
    target = str(dispatch.get('target_product_name') or '').lower()
    category = str(dispatch.get('product_category') or '').strip()
    if 'jpanther' in target and '集装箱' in target:
        return 'discount'
    return category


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
    hint = _dispatch_ingame_category_hint(dispatch)
    if not hint or current_category != hint:
        return False
    if hint not in set(state.get('categories_entered') or []):
        return False
    return scroll_count >= 0 and not state.get('category_entry_product_handoff_completed')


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


def _autonomous_select_command(dispatch: dict[str, Any], candidate: dict[str, Any], screen_id: str) -> dict[str, Any] | None:
    point = None
    for key in ('relative_center', 'center', 'click_point', 'point'):
        value = candidate.get(key)
        if isinstance(value, list) and len(value) == 2:
            point = [int(value[0]), int(value[1])]
            break
    if not point:
        return None
    title_only = bool(candidate.get('title_visible_signal') is True and not candidate.get('price_signal'))
    reason = (
        'autonomous weak-vision planner found target title in current viewport; open detail for USD verification'
        if title_only else
        'autonomous weak-vision planner found target name and USD price in current viewport'
    )
    command = _target_command(dispatch, 'select_product', reason)
    command['agent_decision'] = {
        'screen_id': screen_id,
        'product_name': str(candidate.get('product_name') or candidate.get('name') or ''),
        'price_text': str(candidate.get('price_text') or candidate.get('price_usd') or candidate.get('usd_price') or ''),
        'relative_point': point,
        'reason': (
            'local planner target-title match; open product detail before USD/payment verification'
            if title_only else
            'local planner dual-signal match; open product detail before payment gate'
        ),
    }
    if title_only:
        command['agent_decision']['target_title_visible'] = True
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
    command = _base_command(dispatch, 'continue_to_shop', f'autonomous weak-vision category switch: {decision.get("label") or category}')
    command['agent_decision'] = {
        'screen_id': 'shop_page',
        'target_category': str(decision.get('category') or category),
        'selected_column': str(decision.get('label') or ''),
        'relative_point': decision.get('relative_point'),
        'reason': str(decision.get('reason') or 'category rail point verified from current screenshot'),
    }
    return command


def _autonomous_buy_command(dispatch: dict[str, Any], candidate: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any] | None:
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
    command = _target_command(dispatch, 'click_product_buy', 'autonomous product detail buy after exact product variant and USD price verification')
    command['agent_decision'] = {
        'screen_id': 'product_detail_page',
        'product_name': str(source.get('product_name') or source.get('name') or dispatch.get('target_product_name') or ''),
        'variant_label': str(source.get('variant_label') or dispatch.get('target_product_name') or ''),
        'price_text': str(source.get('price_text') or source.get('price_usd') or source.get('usd_price') or dispatch.get('expected_usd_price') or ''),
        'relative_point': point,
        'reason': 'detail page has target variant/product evidence, expected USD price, and green buy-button visual anchor; click in-game buy, then stop at Steam authorization',
    }
    return command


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
        'screen_id': 'product_detail_page',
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
        'screen_id': 'product_detail_page',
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
        'screen_id': str(metadata.get('screen_id') or 'shop_page'),
        'screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
        'metadata_path': str(metadata.get('metadata_path') or ''),
        'reason': reason,
        'required_agent_command': 'continue_to_shop',
        'agent_decision_fields': {
            'screen_id': 'shop_page',
            'target_category': str(category or ''),
            'relative_point': 'agent-confirmed category rail point from the current screenshot',
            'reason': 'agent-confirmed category switch using category_rail_visual_guide; fixed weak-vision category slots are disabled',
        },
    }


def _visual_grid_for_screenshot(screenshot_path: str) -> dict[str, Any]:
    image_path = _local_artifact_path(screenshot_path)
    if not image_path or not image_path.exists():
        return {}
    overlay_path = image_path.with_name(f'{image_path.stem}_qqma_grid{image_path.suffix}')
    grid_path = image_path.with_name(f'{image_path.stem}_qqma_grid.json')
    try:
        grid = _load_grid_overlay()
        cells, blockers = grid.draw_overlay(image_path, overlay_path, 8, 12)
    except Exception as exc:
        return {'ok': False, 'blockers': [f'{exc.__class__.__name__}: {str(exc)[:160]}']}
    ok = bool(cells) and not blockers
    payload = {
        'ok': ok,
        'source_image': str(image_path),
        'overlay_image': str(overlay_path) if ok else '',
        'grid_json': str(grid_path),
        'rows': 8,
        'cols': 12,
        'cells': [asdict(cell) for cell in cells],
        'blockers': blockers,
        'command_usage': {
            'agent_decision.grid_json': str(grid_path),
            'agent_decision.grid_cell': 'RxxCyy from overlay_image; runner maps the cell center to relative_point',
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
    screen_id: str,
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
    state['gold_visual_anchor_handoff'] = {
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'current_category': current_category,
        'screen_id': screen_id,
        'screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
        'reason': 'Gold target still lacked a generic amount/USD visual anchor after bounded reverse recovery; hold instead of switching into league or unrelated categories.',
    }
    return _base_command(dispatch, 'pause_for_master', 'gold visual anchor recovery failed after bounded reverse scroll; hold for QQMA instead of switching category')


def _payment_authorize_reveal_command(dispatch: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    runner = _load_store_page_runner()
    command = _base_command(dispatch, 'reveal_payment_authorize', 'autonomous bounded payment-page reveal before hard-stop verification')
    size = runner.image_size(str(metadata.get('image_path') or ''))
    relative_point = [round(size[0] * 0.86), round(size[1] * 0.73)] if size else [1115, 735]
    command['agent_decision'] = {
        'screen_id': 'payment_page',
        'relative_point': relative_point,
        'wheel_delta': runner.PAYMENT_AUTHORIZE_REVEAL_WHEEL_DELTA,
        'reason': 'small bounded payment-page movement to expose the Steam authorize button; not final authorization',
    }
    return command


def _autonomous_logout_command(dispatch: dict[str, Any], metadata: dict[str, Any], reason: str) -> dict[str, Any]:
    command = _base_command(dispatch, 'logout_account', reason)
    command['agent_decision'] = {
        'screen_id': str(metadata.get('screen_id') or 'unknown'),
        'reason': 'runner-owned verified logout after purchase flow boundary',
    }
    return command


def _payment_confirmation_handoff(dispatch: dict[str, Any], metadata: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    matched = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    return {
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'expected_usd_price': str(dispatch.get('expected_usd_price') or dispatch.get('max_usd_price') or ''),
        'screen_id': str(metadata.get('screen_id') or 'payment_page'),
        'screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
        'metadata_path': str(metadata.get('metadata_path') or ''),
        'matched_candidate': matched,
        'reason': 'Steam authorization page reached with target/price plan; QQMA must verify current screenshot and authorize only with a confirm_payment command.',
        'required_agent_command': 'confirm_payment',
        'agent_decision_fields': {
            'screen_id': 'payment_page',
            'product_name': 'QQMA-confirmed Steam product text from the current screenshot',
            'price_text': 'QQMA-confirmed USD text from the current screenshot',
            'relative_point': 'QQMA-confirmed final Steam authorize button point',
            'reason': 'QQMA verified target product, order id/target, expected USD, and visible final authorize button',
        },
        'manual_view_correction': {
            'required_agent_command': 'adjust_view',
            'reason': 'If product name, USD price, or final authorize button cannot be kept in view together, use small positive/negative wheel_delta corrections before deciding confirm_payment or logout_account.',
            'payment_page_wheel_delta_limit': 480,
        },
    }


def _build_autonomous_next_command(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    last_result: dict[str, Any] | None,
    state: dict[str, Any],
) -> dict[str, Any] | None:
    if int(state.get('generated_actions') or 0) >= AUTONOMOUS_SCAN_MAX_ACTIONS:
        return None
    observation = _latest_observation(last_result)
    metadata = _load_observation_metadata(observation)
    if not metadata:
        return None
    runner = _load_store_page_runner()
    metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr(metadata))
    screen_id = str(metadata.get('screen_id') or 'unknown')
    plan = _current_purchase_plan(dispatch, metadata)
    _write_current_purchase_plan(paths, metadata, plan)
    last_action = str((last_result or {}).get('action') or '')

    if last_action == 'confirm_payment':
        if _payment_authorization_completed(paths):
            reason = 'Steam final authorization command executed; runner must perform verified logout'
        else:
            reason = 'confirm_payment was blocked or not executed by the payment gate; runner must perform verified logout without marking purchase success'
        return _autonomous_logout_command(dispatch, metadata, reason)

    if screen_id == 'payment_page':
        reveal_count = int(state.get('payment_authorize_reveal_attempts') or 0)
        if reveal_count < PAYMENT_AUTHORIZE_REVEAL_MAX_ATTEMPTS:
            state['payment_authorize_reveal_attempts'] = reveal_count + 1
            state['payment_authorize_reveal_attempted'] = True
            return _payment_authorize_reveal_command(dispatch, metadata)
        state['payment_confirmation_handoff'] = _payment_confirmation_handoff(dispatch, metadata, plan)
        return None

    if screen_id not in {'shop_page', 'product_page', 'product_detail_page'}:
        return None

    if screen_id == 'product_detail_page':
        out_of_stock = runner.visual_detail_out_of_stock_marker(dispatch, metadata)
        if isinstance(out_of_stock, dict):
            return {
                **_base_command(dispatch, 'abort_with_report', 'target product detail page is marked remaining 0; abort purchase and report master'),
                'terminal_status': TERMINAL_OUT_OF_STOCK_STATUS,
                'report': out_of_stock,
            }
        if last_action == 'select_product_variant':
            state['detail_variant_handoff'] = {
                'target_product_name': str(dispatch.get('target_product_name') or ''),
                'screen_id': screen_id,
                'screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
                'reason': 'target quantity/USD variant was selected, but Steam checkout did not open; green detail button semantics are unsafe for autonomous buy',
                'required_agent_command': 'pause_for_master',
            }
            return None
        command = _autonomous_variant_command(dispatch, metadata)
        if command:
            return command
        matched_candidate = plan.get('matched_candidate') if isinstance(plan, dict) and isinstance(plan.get('matched_candidate'), dict) else {}
        command = _autonomous_buy_command(dispatch, matched_candidate, metadata)
        if command:
            return command
        verified_select_candidate = _verified_select_candidate_from_last_result(dispatch, last_result)
        if isinstance(verified_select_candidate, dict):
            command = _autonomous_buy_command(dispatch, verified_select_candidate, metadata)
            if command:
                return command
        switch_count = int(state.get('detail_purchase_page_switch_attempts') or 0)
        if switch_count < DETAIL_PURCHASE_PAGE_SWITCH_MAX_ATTEMPTS:
            command = _detail_purchase_page_switch_command(dispatch, metadata, 'next')
            if command:
                state['detail_purchase_page_switch_attempts'] = switch_count + 1
                return command
        state['detail_purchase_page_switch_handoff'] = {
            'target_product_name': str(dispatch.get('target_product_name') or ''),
            'screen_id': screen_id,
            'screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
            'attempts': switch_count,
            'max_attempts': DETAIL_PURCHASE_PAGE_SWITCH_MAX_ATTEMPTS,
            'reason': 'detail page next/previous purchase-mode switch exceeded the bounded attempt limit without matching target quantity and USD price',
            'required_agent_command': 'pause_for_master',
        }
        return None

    if screen_id in {'shop_page', 'product_page'} and isinstance(plan, dict) and plan.get('next_command') == 'select_product' and isinstance(plan.get('matched_candidate'), dict):
        command = _autonomous_select_command(dispatch, plan['matched_candidate'], screen_id)
        if command:
            return command

    hint = _dispatch_ingame_category_hint(dispatch)
    categories_entered = state.setdefault('categories_entered', [])
    if hint and hint not in categories_entered:
        command = _autonomous_category_command(dispatch, metadata, hint)
        if command:
            categories_entered.append(hint)
            state.pop('category_switch_handoff', None)
            return command
        state['category_switch_handoff'] = _category_switch_handoff(
            dispatch,
            metadata,
            hint,
            'Target category is needed, but fixed weak-vision category rail slots are disabled; QQMA must confirm the category coordinate from the current screenshot.',
        )
        return None

    current_category = hint or str(metadata.get('shop_column') or 'unknown')
    scrolls_by_category = state.setdefault('scrolls_by_category', {})
    scroll_count = int(scrolls_by_category.get(current_category) or 0)
    command = _gold_visual_anchor_recovery_command(
        dispatch,
        metadata,
        state,
        current_category=current_category,
        scroll_count=scroll_count,
        last_action=last_action,
        screen_id=screen_id,
    )
    if command:
        return command
    if _requires_limited_bundle_exposure_handoff(dispatch, state, current_category, scroll_count):
        state['category_entry_product_handoff'] = {
            'target_product_name': str(dispatch.get('target_product_name') or ''),
            'current_category': current_category,
            'scrolls_in_category': scroll_count,
            'reason': 'target category has been entered; hand off the current screenshot to QQMA for product selection before any coarse product scan scroll',
            'required_agent_command': 'select_product',
        }
        state['limited_bundle_exposure_handoff'] = state['category_entry_product_handoff'] if str(dispatch.get('product_category') or '') == 'limited_bundle' else {}
        return None
    if scroll_count < AUTONOMOUS_SCROLLS_PER_CATEGORY:
        scrolls_by_category[current_category] = scroll_count + 1
        return _autonomous_scroll_command(dispatch, metadata)
    if _requires_lucky_container_handoff(dispatch, state, current_category, scroll_count):
        state['variant_family_scan_handoff'] = {
            'variant_family': 'lucky_tier_container',
            'target_product_name': str(dispatch.get('target_product_name') or ''),
            'inferred_target_variant': _lucky_variant_target_name(dispatch),
            'current_category': current_category,
            'scrolls_in_category': scroll_count,
            'reason': 'Lucky V/VI/VII/VIII target reached container scan limit; hold for QQMA instead of scanning unrelated categories',
        }
        return None

    runner_category_slots = [key for key, _label in runner.SHOP_CATEGORY_SLOTS]
    for category in runner_category_slots:
        if category in categories_entered:
            continue
        command = _autonomous_category_command(dispatch, metadata, category)
        if command:
            categories_entered.append(category)
            state.pop('category_switch_handoff', None)
            return command
        state['category_switch_handoff'] = _category_switch_handoff(
            dispatch,
            metadata,
            category,
            'Product was not found after current-category scans; QQMA must confirm the next category coordinate from the current screenshot.',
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


def _candidate_report(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    observation: dict[str, Any],
    purchase_plan: dict[str, Any],
    plan: dict[str, Any],
    state: dict[str, Any] | None,
    visual_grid: dict[str, Any] | None = None,
    *,
    commands_processed: int,
) -> dict[str, Any]:
    autonomous_state = state if isinstance(state, dict) else {}
    matched = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    candidates = plan.get('candidates') if isinstance(plan.get('candidates'), list) else []
    candidate_summaries: list[dict[str, Any]] = []
    related_variant_entry: dict[str, Any] = {}
    for candidate in candidates[:8]:
        if not isinstance(candidate, dict):
            continue
        summary = {
            'product_name': str(candidate.get('product_name') or candidate.get('name') or ''),
            'price_text': str(candidate.get('price_text') or candidate.get('price_usd') or candidate.get('usd_price') or ''),
            'relative_center': candidate.get('relative_center') or candidate.get('center') or candidate.get('click_point'),
            'name_signal': bool(candidate.get('name_signal')),
            'price_signal': bool(candidate.get('price_signal')),
            'variant_inspection_signal': bool(candidate.get('variant_inspection_signal')),
            'purchase_page_marker': candidate.get('purchase_page_marker'),
            'variant_family_entry_signal': bool(candidate.get('variant_family_entry_signal')),
            'variant_family': candidate.get('variant_family'),
            'inferred_target_variant': candidate.get('inferred_target_variant'),
            'variant_family_reason': candidate.get('variant_family_reason'),
        }
        candidate_summaries.append(summary)
        if summary['variant_family_entry_signal'] and not related_variant_entry:
            related_variant_entry = summary
    suggested_agent_decision = ''
    if related_variant_entry:
        suggested_agent_decision = (
            'Inspect the current screenshot/card entrance; if the visible 1/4-4/4 Lucky family card is confirmed, '
            'select the entry and navigate variants to the inferred target before any payment action.'
        )
    elif isinstance(autonomous_state.get('variant_family_scan_handoff'), dict):
        suggested_agent_decision = (
            'Runner stopped after container-category Lucky-family scan limit; inspect the current and recent container screenshots, '
            'then either select a confirmed Lucky 1/4-4/4 entry, scroll container precisely, or pause for master.'
        )
    elif isinstance(autonomous_state.get('category_entry_product_handoff'), dict):
        suggested_agent_decision = (
            'Runner stopped immediately after entering the target category. Inspect the current screenshot; if the order target card/title is visible, '
            'write action=select_product with target_product_name and an agent-confirmed relative_point or visual_grid grid_cell. If not visible, use precise scroll_store or pause_for_master.'
        )
    elif isinstance(autonomous_state.get('limited_bundle_exposure_handoff'), dict):
        suggested_agent_decision = (
            'Runner stopped at a legacy limited_bundle exposure handoff. Inspect the current screenshot; if the target title/card is visible, write action=select_product with the confirmed '
            'relative_point or visual_grid grid_cell, otherwise use a precise small scroll or pause for master.'
        )
    elif isinstance(autonomous_state.get('payment_confirmation_handoff'), dict):
        suggested_agent_decision = (
            'Runner exposed the Steam authorization boundary. Inspect the current screenshot; if product name, order target, expected USD, and final authorize button are all visible and consistent, '
            'write action=confirm_payment with target_product_name plus agent_decision.product_name, price_text, relative_point or visual_grid grid_cell, and reason. If any required signal is just out of view, write action=adjust_view with a small positive/negative wheel_delta to recover it; if it still cannot be recovered, write logout_account.'
        )
    elif isinstance(autonomous_state.get('category_switch_handoff'), dict):
        handoff = autonomous_state.get('category_switch_handoff') if isinstance(autonomous_state.get('category_switch_handoff'), dict) else {}
        guide = handoff.get('category_rail_visual_guide') if isinstance(handoff.get('category_rail_visual_guide'), dict) else {}
        suggested_agent_decision = (
            'Runner stopped before a category-rail click because fixed weak-vision category slots are disabled; inspect the current '
            'screenshot and write action=continue_to_shop with an agent-confirmed category rail relative_point or visual_grid grid_cell. '
            f'Visual anchor: {guide.get("visual_anchor") or "confirm target category icon from screenshot"}.'
        )
    variant_price_evidence_guidance = {
        'for_click_product_buy': (
            'Use click_product_buy only when the current detail page has no bottom quantity/price variant button and the green buy/open button itself '
            'is the exact target product and USD; include agent_decision.product_name, price_text, relative_point or visual_grid grid_cell.'
        ),
        'for_variant_products': (
            'For xN/detail-variant products, directly use select_product_variant on the bottom button that shows the requested quantity and USD price '
            '(for example x7 / $10.99); do not click the left green open/buy button as a substitute. Then verify the Steam authorization page repeats the expected USD price before hard stop.'
        ),
        'for_lucky_tier_products': (
            'For Lucky V/VI/VII/VIII, exact tier text is mandatory: 幸运V级, 幸运VI级, 幸运VII级, and 幸运VIII级 are not interchangeable. '
            'If a partially visible/overlapped card opens the wrong detail page, do not buy; write action=return_to_shop to go back to the store, '
            'then select the exact target tier only after the target title/card is visible.'
        ),
        'steam_final_authorize': 'Only QQMA may request confirm_payment after current Steam page product, expected USD, and final authorize button are verified from the screenshot; live_final_purchase_execution clicks authorize unless skip_click_execution=true, which records the verified boundary without clicking.',
    }
    return {
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'max_usd_price': dispatch.get('max_usd_price'),
        'current_category_hint': _dispatch_ingame_category_hint(dispatch),
        'screen_id': str(observation.get('screen_id') or plan.get('screen_id') or 'unknown'),
        'screenshot_path': str(observation.get('screenshot_path') or purchase_plan.get('screenshot_path') or ''),
        'metadata_path': str(observation.get('metadata_path') or purchase_plan.get('metadata_path') or ''),
        'purchase_plan_path': str(paths['purchase_plan']),
        'visual_grid': visual_grid if isinstance(visual_grid, dict) else {},
        'scan_summary': {
            'commands_processed': int(commands_processed),
            'generated_actions': int(autonomous_state.get('generated_actions') or 0),
            'categories_entered': list(autonomous_state.get('categories_entered') or []),
            'scrolls_by_category': dict(autonomous_state.get('scrolls_by_category') or {}),
            'generated_command_history': list(autonomous_state.get('generated_command_history') or []),
        },
        'visible_candidates': candidate_summaries,
        'matched_candidate': matched,
        'related_variant_entry_found': bool(related_variant_entry),
        'related_variant_entry': related_variant_entry,
        'variant_family_scan_handoff': autonomous_state.get('variant_family_scan_handoff') if isinstance(autonomous_state.get('variant_family_scan_handoff'), dict) else {},
        'category_entry_product_handoff': autonomous_state.get('category_entry_product_handoff') if isinstance(autonomous_state.get('category_entry_product_handoff'), dict) else {},
        'limited_bundle_exposure_handoff': autonomous_state.get('limited_bundle_exposure_handoff') if isinstance(autonomous_state.get('limited_bundle_exposure_handoff'), dict) else {},
        'payment_confirmation_handoff': autonomous_state.get('payment_confirmation_handoff') if isinstance(autonomous_state.get('payment_confirmation_handoff'), dict) else {},
        'category_switch_handoff': autonomous_state.get('category_switch_handoff') if isinstance(autonomous_state.get('category_switch_handoff'), dict) else {},
        'variant_price_evidence_guidance': variant_price_evidence_guidance,
        'suggested_agent_decision': suggested_agent_decision,
        'coordinate_intervention_policy': 'screen_id macro commands are authoritative first; use precise relative_point/grid_cell only after the macro path failed, was rejected, or this intervention report explicitly requests visual intervention',
        'popup_screen_policy': {
            'news_popup': 'directly call dismiss_popup with agent_decision.screen_id=news_popup and metadata_json; no visual coordinate intervention unless the macro fails',
            'task_popup': 'directly call dismiss_popup with agent_decision.screen_id=task_popup and metadata_json; no visual coordinate intervention unless the macro fails',
            'product_popup': 'let the runner/visual plan compare popup product name and USD price with the order first; if runner cannot confirm but the current screenshot visibly matches the order, QQMA may retry click_product_buy with precise relative_point/grid_cell; otherwise dismiss_popup or pause_for_master',
        },
        'qqma_decision_options': ['dismiss_popup', 'select_product', 'select_product_variant', 'switch_purchase_page', 'return_to_shop', 'click_product_buy', 'confirm_payment', 'adjust_view', 'logout_account', 'scroll_more', 'switch_category', 'pause_for_master'],
        'qqma_command_mapping': {
            'dismiss_popup': 'for screen_id=news_popup/task_popup, write action=dismiss_popup with agent_decision.screen_id and metadata_json for automatic close; for other popups use safe_action only after the screen_id macro/auto-close path failed or this intervention report asks for visual popup handling',
            'select_product': 'write action=select_product with target_product_name and either agent_decision.relative_point or agent_decision.grid_json + agent_decision.grid_cell from the current screenshot',
            'select_product_variant': 'write action=select_product_variant when a detail page bottom button shows the requested xN/quantity and expected USD price; directly click that bottom button and include agent_decision.variant_label, price_text, and relative_point',
            'switch_purchase_page': 'write action=switch_purchase_page when a detail page bottom previous/next control can switch from the current non-USD purchase mode to another mode; include agent_decision.direction and relative_point; after more than 5 next-page attempts without target quantity/USD match, pause_for_master',
            'return_to_shop': 'write action=return_to_shop when a non-payment product detail page shows the wrong product name or wrong USD price; include agent_decision.screen_id=product_detail_page, relative_point when visible, and reason, then reselect the target from the shop page',
            'click_product_buy': 'write action=click_product_buy only when there is no bottom quantity/price variant button and the green buy/open button itself is the exact target product and expected USD price; on product_popup, let runner compare product name/USD first, and only if runner cannot solve while QQMA can visibly confirm the order match may QQMA provide precise relative_point/grid_cell; for xN variants, use select_product_variant instead; for Lucky V/VI/VII/VIII, product_name or variant_label must contain the exact tier; include agent_decision.product_name, price_text, variant_label, and either relative_point or grid_json + grid_cell',
            'confirm_payment': 'write action=confirm_payment only on Steam payment_page after product name, order target, expected USD price, and final authorize button are verified; include agent_decision.product_name, price_text, and either relative_point or grid_json + grid_cell. live_final_purchase_execution clicks authorize unless skip_click_execution=true records the verified boundary without clicking',
            'adjust_view': 'write action=adjust_view with agent_decision.screen_id, relative_point, wheel_delta, and reason when key product/price/button text is just out of view; use small positive or negative corrections on payment_page',
            'scroll_more': 'write action=scroll_store with agent_decision.wheel_delta, default -2400 on shop page',
            'switch_category': 'write action=continue_to_shop with agent_decision.target_category and agent-confirmed relative_point or grid_json + grid_cell from the current screenshot category rail; never use the top resource bar green plus/resource icon as the shop cart target',
            'logout_account': 'write action=logout_account when the current Steam authorization boundary cannot be safely confirmed; logout is the only purchase-flow exit',
            'pause_for_master': 'write action=pause_for_master only before the Steam authorization boundary when non-payment screenshots are ambiguous',
        },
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
    purchase_plan = _load_purchase_plan(paths)
    plan = purchase_plan.get('purchase_plan') if isinstance(purchase_plan.get('purchase_plan'), dict) else purchase_plan
    control = dispatch.get('qqma_runner_control') if isinstance(dispatch.get('qqma_runner_control'), dict) else {}
    intervention_report_path = paths.get('intervention_report') or paths['event'].with_name(f'{paths["event"].stem.replace("_runner_event", "")}_intervention_report.json')
    blockers = list(plan.get('blockers') or []) if isinstance(plan, dict) else []
    if not blockers:
        blockers = [reason]
    recommended_actions = _recommended_actions_after_result(last_result or {})
    if not recommended_actions:
        recommended_actions = ['pause_for_master']
    screenshot_path = str(observation.get('screenshot_path') or purchase_plan.get('screenshot_path') or '')
    visual_grid = _visual_grid_for_screenshot(screenshot_path)
    candidate_report = _candidate_report(
        dispatch,
        paths,
        observation,
        purchase_plan,
        plan if isinstance(plan, dict) else {},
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
        'screen_id': str(observation.get('screen_id') or (plan.get('screen_id') if isinstance(plan, dict) else '') or 'unknown'),
        'screenshot_path': screenshot_path,
        'metadata_path': str(observation.get('metadata_path') or purchase_plan.get('metadata_path') or ''),
        'visual_grid': visual_grid,
        'purchase_plan_path': str(paths['purchase_plan']),
        'command_path': str(paths['command']),
        'event_path': str(paths['event']),
        'commands_processed': int(commands_processed),
        'blockers': blockers,
        'recommended_actions': recommended_actions,
        'candidate_report': candidate_report,
        'autonomous_state': autonomous_state if isinstance(autonomous_state, dict) else {},
        'allowed_commands': list(control.get('allowed_commands') or []),
        'last_command_result': last_result or {},
        'purchase_plan': plan if isinstance(plan, dict) else {},
        'qqma_intervention': {
            'needed': True,
            'write_next_command_to': str(paths['command']),
            'use_current_screenshot': str(observation.get('screenshot_path') or purchase_plan.get('screenshot_path') or ''),
            'safe_boundary': 'Steam final authorize may only be clicked by runner after QQMA writes confirm_payment with product/USD/button evidence',
            'command_contract': control.get('command_contract') or {},
        },
        'checked_at': datetime.now(timezone.utc).isoformat(),
    }
    intervention_report_path.parent.mkdir(parents=True, exist_ok=True)
    report['intervention_report_path'] = str(intervention_report_path)
    intervention_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    try:
        from qq_agent_service.app import qqma_recharge_dispatcher

        submission = qqma_recharge_dispatcher.submit_intervention_report(
            report,
            operator_user_id=str(dispatch.get('operator_user_id') or '534612161'),
        )
    except Exception as exc:
        submission = {'submitted': False, 'reason': f'{exc.__class__.__name__}: {str(exc)[:180]}'}
    report['qqma_intervention_submission'] = submission
    intervention_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    event = _event_payload(
        dispatch,
        phase='purchase_navigation',
        screen_class=str(report.get('screen_id') or 'unknown'),
        status='needs_qqma_intervention',
        recommended_actions=recommended_actions,
        risk='medium',
        extra={
            **report,
            'intervention_report_path': str(intervention_report_path),
            'awaiting_next_command': True,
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
    visual_grid = _visual_grid_for_screenshot(screenshot_path)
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
        'screen_id': 'human_verification_page',
        'screenshot_path': screenshot_path,
        'metadata_path': str(observation.get('metadata_path') or ''),
        'visual_grid': visual_grid,
        'purchase_plan_path': str(paths['purchase_plan']),
        'command_path': str(paths['command']),
        'event_path': str(paths['event']),
        'commands_processed': 0,
        'blockers': ['human_verification_required'],
        'recommended_actions': ['retry_login', 'abort_with_report', 'pause_for_master'],
        'candidate_report': {
            'screen_id': 'human_verification_page',
            'screenshot_path': screenshot_path,
            'metadata_path': str(observation.get('metadata_path') or ''),
            'suggested_agent_decision': (
                'Human verification input is outside the login runner path. Record the screenshot and choose retry_login only '
                'if the page returns to the normal login form; otherwise pause or abort with report.'
            ),
            'suggested_points': suggested_points,
            'qqma_decision_options': ['retry_login', 'abort_with_report', 'pause_for_master'],
            'qqma_command_mapping': {
                'retry_login': 'use only if the verification page disappears back to the login form or the captcha cannot be read after refresh',
                'abort_with_report': 'use only for unrecoverable verification loop or unsafe screen state',
            },
        },
        'post_login_observation': post_login,
        'allowed_commands': list(control.get('allowed_commands') or []),
        'last_command_result': {
            'status': LOGIN_HUMAN_VERIFICATION_REQUIRED_STATUS,
            'action': 'login_submit',
            'post_action_capture': observation,
        },
        'purchase_plan': {},
        'qqma_intervention': {
            'needed': True,
            'write_next_command_to': str(paths['command']),
            'use_current_screenshot': screenshot_path,
            'safe_boundary': 'human verification text entry only; no payment or purchase action is allowed on this screen',
            'command_contract': control.get('command_contract') or {},
        },
        'checked_at': datetime.now(timezone.utc).isoformat(),
    }
    intervention_report_path.parent.mkdir(parents=True, exist_ok=True)
    report['intervention_report_path'] = str(intervention_report_path)
    intervention_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    try:
        from qq_agent_service.app import qqma_recharge_dispatcher

        submission = qqma_recharge_dispatcher.submit_intervention_report(
            report,
            operator_user_id=str(dispatch.get('operator_user_id') or '534612161'),
        )
    except Exception as exc:
        submission = {'submitted': False, 'reason': f'{exc.__class__.__name__}: {str(exc)[:180]}'}
    report['qqma_intervention_submission'] = submission
    intervention_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    write_runner_event(paths['event'], _event_payload(
        dispatch,
        phase='login',
        screen_class='human_verification_page',
        status='needs_qqma_intervention',
        recommended_actions=['retry_login', 'abort_with_report', 'pause_for_master'],
        risk='medium',
        extra={**report, 'awaiting_next_command': True, **_resident_command_wait_metadata()},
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
        'command_path': str(paths['command']),
        'event_path': str(paths['event']),
        'commands_processed': int(commands_processed),
        'blockers': [],
        'recommended_actions': [],
        'candidate_report': {},
        'last_command_result': result,
        'qqma_intervention': {
            'needed': False,
            'write_next_command_to': '',
            'use_current_screenshot': '',
            'safe_boundary': 'closed',
            'command_contract': {},
        },
        'awaiting_next_command': False,
        'checked_at': datetime.now(timezone.utc).isoformat(),
    }
    intervention_report_path.parent.mkdir(parents=True, exist_ok=True)
    report['intervention_report_path'] = str(intervention_report_path)
    intervention_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _wait_for_qqma_command(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    *,
    idle_intervention: bool = False,
) -> dict[str, Any]:
    commands_processed = 0
    last_result: dict[str, Any] | None = None
    autonomous_state: dict[str, Any] = {}
    intervention_result: dict[str, Any] | None = None
    while True:
        if paths['command'].exists():
            try:
                command = _load_command(paths['command'])
            except Exception as exc:
                result = {
                    'status': 'command_rejected',
                    'error': f'invalid command json: {exc}',
                }
                write_runner_event(paths['event'], _event_payload(
                    dispatch,
                    phase='command',
                    screen_class='not_observed',
                    status='command_rejected',
                    recommended_actions=['pause_for_master'],
                    risk='medium',
                    extra=result,
                ))
                return result
            coerced_command = _payment_boundary_pause_logout_command(dispatch, paths, command)
            if coerced_command:
                command = coerced_command
            ok, blockers, normalized = validate_runner_command(command, dispatch)
            archived_command_path = _archive_consumed_command(paths, normalized if isinstance(normalized, dict) else command)
            if not ok:
                result = {
                    'status': 'command_rejected',
                    'blockers': blockers,
                    'action': str(normalized.get('action') or ''),
                    'archived_command_path': archived_command_path,
                }
                write_runner_event(paths['event'], _event_payload(
                    dispatch,
                    phase='command',
                    screen_class='not_observed',
                    status='command_rejected',
                    recommended_actions=['pause_for_master'],
                    risk='medium',
                    extra=result,
                ))
                return result
            write_runner_event(paths['event'], _event_payload(
                dispatch,
                phase='command',
                screen_class='not_observed',
                status='command_received',
                recommended_actions=['pause_for_master'],
                extra={'action': normalized.get('action'), 'reason': normalized.get('reason'), 'archived_command_path': archived_command_path},
            ))
            result = _execute_command(dispatch, paths, normalized, command_path=Path(archived_command_path))
            result['archived_command_path'] = archived_command_path
            commands_processed += 1
            last_result = result
            intervention_result = None
            write_runner_event(paths['event'], _event_payload(
                dispatch,
                phase='command',
                screen_class=str((result.get('post_action_capture') or {}).get('screen_id') or 'not_observed') if isinstance(result.get('post_action_capture'), dict) else 'not_observed',
                status=str(result.get('status') or 'command_finished'),
                recommended_actions=_recommended_actions_after_result(result),
                risk='medium' if str(result.get('status') or '').endswith('_failed') else 'low',
                extra={**result, 'commands_processed': commands_processed, 'awaiting_next_command': not _is_terminal_command_result(result)},
            ))
            if _is_terminal_command_result(result):
                _write_terminal_intervention_report(dispatch, paths, result, commands_processed=commands_processed)
                return result
            continue
        if idle_intervention and commands_processed > 0:
            if intervention_result is None:
                intervention_result = _write_intervention_report(
                    dispatch,
                    paths,
                    reason='runner completed one command and is handing the latest screenshot to QQMA instead of continuing weak-vision autonomy',
                    commands_processed=commands_processed,
                    last_result=last_result,
                    autonomous_state=autonomous_state,
                )
            time.sleep(COMMAND_POLL_INTERVAL_SECONDS)
            continue
        time.sleep(COMMAND_POLL_INTERVAL_SECONDS)


def run(
    order_id: str,
    operator_user_id: str,
    *,
    wait_launch_seconds: int = DEFAULT_WAIT_LOGIN_READY_SECONDS,
) -> dict[str, Any]:
    dispatch = _load_dispatch_override(order_id, operator_user_id) or arsenal_orders.create_qqma_recharge_dispatch(order_id, operator_user_id)
    task_id = str(dispatch.get('task_id') or '')
    paths = _artifact_paths(task_id)
    paths['dispatch'].parent.mkdir(parents=True, exist_ok=True)
    if paths['command'].exists():
        if not _startup_command_is_resumable(dispatch, paths):
            _archive_consumed_command(paths, {'action': 'stale_startup_command'})
    for stale_key in ('purchase_plan', 'timing', 'intervention_report', 'login_agent_review'):
        try:
            paths[stale_key].unlink()
        except FileNotFoundError:
            pass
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
            recommended_actions=['abort_with_report'],
            risk='high',
            extra={'blockers': list(validation.blockers)},
        ))
        return status

    order = arsenal_orders.get_order(order_id)
    if not order:
        raise RuntimeError('order not found')
    username, password = _resolve_credentials(order)
    write_runner_event(paths['event'], _event_payload(
        dispatch,
        phase='login',
        screen_class='launching',
        status='login_runner_started',
        recommended_actions=['pause_for_master'],
    ))
    login_attempts: list[dict[str, Any]] = []
    post_login: dict[str, Any] = {}
    result: subprocess.CompletedProcess[str] | None = None
    retry_login_control_points: dict[str, Any] = {}
    try:
        for attempt in range(1, LOGIN_RUNNER_MAX_ATTEMPTS + 1):
            try:
                paths['timing'].unlink()
            except FileNotFoundError:
                pass
            result = _run_windows_login(
                username=username,
                password=password,
                target_server=str(dispatch.get('region') or ''),
                timing_path=paths['timing'],
                wait_launch_seconds=wait_launch_seconds if attempt == 1 else 5,
                agent_review_path=paths.get('login_agent_review'),
                agent_decision=retry_login_control_points if attempt > 1 else None,
                launch_game=attempt == 1,
            )
            timing_exists = paths['timing'].exists()
            timing_payload: dict[str, Any] = {}
            if timing_exists:
                try:
                    timing_payload = json.loads(paths['timing'].read_text(encoding='utf-8'))
                except Exception:
                    timing_payload = {}
            attempt_report = {
                'attempt': attempt,
                'returncode': result.returncode,
                'timing_exists': timing_exists,
                'submitted': timing_payload.get('submitted'),
                'login_form_exited': timing_payload.get('login_form_exited'),
            }
            if not retry_login_control_points:
                retry_login_control_points = _login_control_points_from_timing(timing_payload)
            if retry_login_control_points:
                attempt_report['reused_login_control_points'] = attempt > 1
            login_attempts.append(attempt_report)
            status.update({
                'status': 'login_submitted' if result.returncode == 0 and timing_exists else 'login_failed',
                'returncode': result.returncode,
                'timing_exists': timing_exists,
                'stdout_tail': result.stdout[-1000:],
                'stderr_tail': result.stderr[-1000:],
                'login_attempts': login_attempts,
            })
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
                        recommended_actions=['retry_login'],
                        risk='medium',
                        extra={'login_attempts': login_attempts},
                    ))
                    continue
                status['status'] = 'login_failed'
                break
            post_login = _wait_for_post_login_observation(paths)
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
                        recommended_actions=['retry_login'],
                        risk='medium',
                        extra={'login_attempts': login_attempts, 'post_login_observation': post_login},
                    ))
                    continue
                status['status'] = 'login_failed'
                break
            break
    finally:
        password = ''

    if status['status'] == 'login_submitted' and post_login and not _post_login_observation_is_login_page(post_login):
        timing_payload: dict[str, Any] = {}
        try:
            timing_payload = json.loads(paths['timing'].read_text(encoding='utf-8'))
        except Exception:
            timing_payload = {}
        if timing_payload.get('submitted') is True and timing_payload.get('login_form_exited') is False:
            write_runner_event(paths['event'], _event_payload(
                dispatch,
                phase='login',
                screen_class='login_form_still_visible',
                status='awaiting_qqma_command',
                recommended_actions=['submit_login_controls', 'retry_login', 'abort_with_report'],
                risk='medium',
                extra={
                    'timing_path': str(paths['timing']),
                    'login_agent_review_path': str(paths.get('login_agent_review') or ''),
                    **_resident_command_wait_metadata(),
                },
            ))
            command_result = _wait_for_qqma_command(
                dispatch,
                paths,
                idle_intervention=False,
            )
            status['command_result'] = command_result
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
                screen_class=str((post_login.get('first_capture') or {}).get('screen_id') or 'not_observed'),
                status='needs_qqma_intervention',
                recommended_actions=['dismiss_popup', 'pause_for_master'],
                risk='medium',
                extra={
                    'post_login_observation': post_login,
                    **_resident_command_wait_metadata(),
                },
            ))
            status['intervention_report'] = _write_intervention_report(
                dispatch,
                paths,
                reason='post-login lobby/shop bootstrap is blocked by an overlay or news popup; QQMA must inspect the current screenshot and either use dismiss_popup for an explicitly safe close control or pause_for_master for manual handoff',
                commands_processed=0,
                last_result=last_result,
                autonomous_state={},
            )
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
        submission = _submit_qqma_tool_loop(
            dispatch,
            paths,
            operator_user_id=operator_user_id,
            post_login=post_login,
        )
        status['status'] = 'qqma_tool_loop_submitted' if submission.get('submitted') else 'qqma_tool_loop_submit_failed'
        status['qqma_tool_loop_submission'] = submission
        status['post_login_observation'] = post_login
        status['post_login_shop_bootstrap'] = shop_bootstrap
        status['post_login_target_category_bootstrap'] = category_bootstrap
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
        return 0 if status.get('status') == 'login_submitted' else 2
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
