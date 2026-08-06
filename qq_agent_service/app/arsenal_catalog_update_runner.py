from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import arsenal_catalog_update_recording, arsenal_orders
from qq_agent_service.app.audit_logger import audit
from qq_agent_service.app.qqma_recharge_dispatcher import (
    MAIN_CONTROL_PROMPT_MODE,
    _pin_recharge_session_direct_image_model,
)
from qq_agent_service.app.qqma_recharge_main_control_rules import (
    qqma_main_control_pre_shop_rulebook_lines,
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


TASK_TYPE = 'arsenal_catalog_update_dispatch'
SCHEMA_VERSION = 'arsenal_catalog_update_task_v2'
RUN_ARTIFACT_ROOT = QQAGENT_ROOT / 'artifacts' / 'arsenal_catalog_update_runs'
ACTIVE_RUN_PATH = QQAGENT_ROOT / 'state' / 'merit' / 'arsenal_catalog_update' / 'active_run.json'
TARGET_CATEGORIES = ('hot', 'discount', 'tank', 'container')
TARGET_CATEGORY_LABELS = ('当红爆款', '优惠', '坦克', '集装箱')
DEFAULT_OPERATOR_USER_ID = '534612161'
DEFAULT_SERVER = 'asia'
CATALOG_SESSION_KEY_PREFIX = 'agent:qqmanageragent:arsenal-catalog-update'
CATALOG_SESSION_SUBMIT_TIMEOUT_SECONDS = 12
CATALOG_SESSION_PERSISTENT_UNAVAILABLE_RETRY_COUNT = 2
CATALOG_SESSION_PERSISTENT_UNAVAILABLE_RETRY_DELAY_SECONDS = 1.0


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
        'flow_state': task_root / 'flow_state.json',
        'intervention_report': task_root / 'intervention_report.json',
        'store_scans': task_root / 'store_scans',
        'scan_state': task_root / 'scan_state.json',
        'final_apply': task_root / 'final_apply.json',
    }


def build_dispatch(
    *,
    run_id: str,
    email: str,
    password: str,
    operator_user_id: str = DEFAULT_OPERATOR_USER_ID,
    server: str = DEFAULT_SERVER,
) -> dict[str, Any]:
    return {
        'schema_version': SCHEMA_VERSION,
        'task_type': TASK_TYPE,
        'run_id': str(run_id),
        'task_id': str(run_id),
        'user_id': str(operator_user_id or ''),
        'operator_user_id': str(operator_user_id or ''),
        'account_label': f"{str(server or DEFAULT_SERVER).upper()} / catalog_update",
        'credential_resolution': {
            'owner': 'catalog_update_runner_encrypted',
            'password_ciphertext_present': True,
        },
        'username_secret_ref': f'arsenal_catalog_update:{run_id}:login_account',
        'password_secret_ref': f'arsenal_catalog_update:{run_id}:password_ciphertext',
        'wotb_account': {
            'server': str(server or DEFAULT_SERVER).strip().lower() or DEFAULT_SERVER,
            'login_account': str(email or '').strip(),
            'account_passwords': {
                'login_account': str(email or '').strip(),
                'password_ciphertext': arsenal_orders.encrypt_secret(str(password or '')),
            },
        },
        'catalog_update': {
            'run_id': str(run_id),
            'target_categories': list(TARGET_CATEGORIES),
            'target_category_labels': list(TARGET_CATEGORY_LABELS),
            'action_tool': 'arsenal_catalog_action',
            'recording_tool': 'recording_product',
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


def active_run_id() -> str:
    try:
        payload = json.loads(ACTIVE_RUN_PATH.read_text(encoding='utf-8'))
    except Exception:
        return ''
    if not isinstance(payload, dict):
        return ''
    return str(payload.get('run_id') or '').strip()


def _source_fact(path: str, *, source: str, role: str) -> dict[str, Any]:
    path = _host_path_text(path)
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


def _host_path_text(path: Any) -> str:
    text = str(path or '').strip()
    if not text:
        return ''
    normalized = text.replace('\\', '/')
    if normalized.startswith('/home/'):
        return normalized
    return text


def source_facts_for_capture(capture: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    screenshot_path = _host_path_text(capture.get('screenshot_path') or capture.get('image_path'))
    if not screenshot_path:
        return [], {}
    visual_grid = _visual_grid_for_screenshot(screenshot_path)
    facts = [
        _source_fact(screenshot_path, source='arsenal_catalog_update_raw_screenshot', role='visual_judgment'),
    ]
    overlay = str(visual_grid.get('overlay_image') or '').strip() if isinstance(visual_grid, dict) else ''
    if overlay:
        facts.append(_source_fact(overlay, source='arsenal_catalog_update_grid_overlay', role='grid_cell_selection'))
    return facts, visual_grid if isinstance(visual_grid, dict) else {}


def bridge_for_capture(capture: dict[str, Any]) -> dict[str, Any]:
    facts, visual_grid = source_facts_for_capture(capture)
    images = [
        {'path': item['path'], 'mimeType': item['mimeType'], 'role': item['role'], 'label': item['role']}
        for item in facts
    ]
    return {
        'text_payload': {
            'ok': True,
            'page': {
                'capture': {
                    'page_type': str(capture.get('page_type') or 'waiting_for_judgment'),
                    'metadata_path': str(capture.get('metadata_path') or ''),
                    'visual_grid': visual_grid,
                },
                'current_screenshot_source': facts[0] if facts else {},
                'current_grid_source': facts[1] if len(facts) > 1 else {},
                'current_screenshot_sources': facts,
            },
            'decision': {
                'tool_guidance': (
                    'Use raw screenshot for visual judgment and grid overlay only to choose same-frame grid_cell. '
                    'This is a catalog scan contract: no purchase, no authorization, no target product.'
                ),
            },
        },
        'images': images,
    }


def _known_catalog_lines() -> list[str]:
    rows = arsenal_catalog_update_recording.known_product_summary(categories=TARGET_CATEGORIES)
    return [
        f"- {item['category']} | {item['name']} | ${float(item['usd_price']):.2f}"
        for item in rows
        if item.get('name')
    ]


def dispatch_message(dispatch: dict[str, Any], capture: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    facts, visual_grid = source_facts_for_capture(capture)
    grid_json = str(visual_grid.get('grid_json') or '').strip() if isinstance(visual_grid, dict) else ''
    overlay = str(visual_grid.get('overlay_image') or '').strip() if isinstance(visual_grid, dict) else ''
    lines = [
        '【QQMA arsenal catalog update task v2】',
        '唯一会话：独立军火库更新 runner 已按 QQMA 主控 runner 形态完成登录后首帧观察；QQMA 主控进商店与扫描决策，runner 只负责观察、执行与落盘。',
        'tool_names: arsenal_catalog_action, recording_product',
        '使用 arsenal_catalog_action：close_page / coordinate_click / scroll_store / back_to_shop / waiting / logout_account / abort_scan。',
        *qqma_main_control_pre_shop_rulebook_lines(),
        '使用 recording_product：仅在商品详情页记录可见事实；必须带 product_title / price_text / labels / contents / is_family_product / family_members / remaining_delist_time / source_category；contents 只写详情页可见商品内容/奖励行，不能写折扣、剩余、倒计时或“店内限时商品”这类标签说明，没看见真实内容才写空数组；系统会自动把当前详情页截图绑定为商品展示图，不要手填图片路径；不要用它点击或猜商品；详情页确认 USD 后，下一次工具调用必须是 recording_product，不能只在 arsenal_catalog_action 的 reason 中写“已记录”。',
        '只做扫描记录；不要进入支付页；不要按单品目标检索。',
        '扫描范围只限：当红爆款 / 优惠 / 坦克 / 集装箱。',
        '橙色高亮为当前商品栏；原始截图用于判断，grid 图只用于选择同帧 grid_cell。',
        '商品卡处理只有三类：1) 外层清晰 USD：点击详情页，详情页显示 USD 后调用 recording_product；2) 外层清晰金币/免费/非现金标记：跳过；3) 外层无价格下标、价格被遮挡、未完整露出、或无法确定 USD/金币/免费：必须先点击详情页确认，不允许直接 scroll_store 或 category_complete。',
        '无下标/不确定商品卡点击格式：arsenal_catalog_action(action=coordinate_click,target_type=product_card,product_title=可见标题,price_text="",source_category=当前栏目,grid_cell=同帧格子)。详情页若显示 USD，按上一条记录规则处理；详情页仍是金币/免费/非现金再返回商店继续扫描。',
        '已上架商品卡不要进详情页；用 arsenal_catalog_action(action=coordinate_click,target_type=product_card,product_title=...,price_text=...,source_category=...) 标记已观察，工具会跳过点击。',
        '优惠栏目下滑到“单人优惠”标题时，单人优惠不属于优惠栏目商品；视为优惠栏目结束，调用 arsenal_catalog_action(action=category_complete,source_category=优惠,boundary_status=next_section_single_offer)，不要点击单人优惠商品。',
        '每个栏目由 QQMA 判断已 scroll_store 到边界/重复屏/下个栏目标题后调用 arsenal_catalog_action(action=category_complete,source_category=...,boundary_status=...)，再切换下个栏目；boundary_status 是可选证据，工具不会因缺字段拒绝。',
        '栏目切换格式：arsenal_catalog_action(action=coordinate_click,target_type=shop_category,source_category=目标栏目,grid_json=同帧grid_json,grid_cell=目标栏目左侧栏可见按钮格子)。不要用 relative_point。',
        '四个栏目都 category_complete 后调用 arsenal_catalog_action(action=logout_account)。',
        'terminal report => output exactly NO_REPLY。',
        f'run_id: {dispatch.get("run_id")}',
        f'target_categories: {", ".join(TARGET_CATEGORY_LABELS)}',
        f'first_grid_image: {overlay}',
        f'coordinate_click grid_json: {grid_json}',
    ]
    known_lines = _known_catalog_lines()
    if known_lines:
        lines.append('已上架 USD 商品清单；同栏目标题和价格同时匹配时跳过进详情，只标记 observed：')
        lines.extend(known_lines)
    return '\n'.join(lines) + '\n', facts


def submit_catalog_session(dispatch: dict[str, Any], capture: dict[str, Any], *, timeout_seconds: int = 12) -> dict[str, Any]:
    from qq_agent_service.app import model_backend

    run_id = str(dispatch.get('run_id') or '').strip()
    content, facts = dispatch_message(dispatch, capture)
    session_key = f'{CATALOG_SESSION_KEY_PREFIX}:{safe_task_id(run_id)}' if run_id else CATALOG_SESSION_KEY_PREFIX
    payload = {
        'task_type': TASK_TYPE,
        'recharge_prompt_mode': MAIN_CONTROL_PROMPT_MODE,
        'content': content,
        'raw_content': content,
        'current_user_message': content,
        'persistent_submit_only': True,
        'persistent_session_key': session_key,
        'source_facts': facts,
        'user': {'user_id': str(dispatch.get('operator_user_id') or '')},
        'current_speaker': {'user_id': str(dispatch.get('operator_user_id') or '')},
    }
    result: dict[str, Any] = {}
    attempts_remaining = max(0, int(CATALOG_SESSION_PERSISTENT_UNAVAILABLE_RETRY_COUNT))
    while True:
        result = model_backend.generate_reply(payload, timeout_seconds=timeout_seconds)
        reason = str(result.get('reason') or '')
        run_id_for_turn = str(result.get('run_id') or '')
        submitted = bool(run_id_for_turn or reason == 'submitted_to_qqma_session' or (result.get('reply_suppressed') and reason != 'persistent_unavailable'))
        if reason != 'persistent_unavailable' or submitted or attempts_remaining <= 0:
            break
        attempts_remaining -= 1
        time.sleep(CATALOG_SESSION_PERSISTENT_UNAVAILABLE_RETRY_DELAY_SECONDS)
    if str(result.get('reason') or '') == 'persistent_unavailable':
        submitted = False
    if submitted:
        _pin_recharge_session_direct_image_model(str(result.get('session_key') or session_key))
    return {
        'submitted': submitted,
        'session_key': str(result.get('session_key') or session_key),
        'run_id': str(result.get('run_id') or ''),
        'reason': str(result.get('reason') or ''),
    }


def run_login_and_submit(dispatch: dict[str, Any], *, wait_launch_seconds: int = 90) -> dict[str, Any]:
    run_id = str(dispatch.get('run_id') or '').strip()
    paths = artifact_paths(run_id)
    paths['task_root'].mkdir(parents=True, exist_ok=True)
    _write_json(paths['dispatch'], dispatch)
    set_active_run(run_id, paths)
    account = dispatch.get('wotb_account') if isinstance(dispatch.get('wotb_account'), dict) else {}
    passwords = account.get('account_passwords') if isinstance(account.get('account_passwords'), dict) else {}
    username = str(account.get('login_account') or passwords.get('login_account') or '').strip()
    password = arsenal_orders.decrypt_secret(str(passwords.get('password_ciphertext') or ''))
    server = str(account.get('server') or DEFAULT_SERVER).strip().lower()

    login = _run_windows_login(
        username=username,
        password=password,
        target_server=server,
        timing_path=paths['timing'],
        wait_launch_seconds=wait_launch_seconds,
        agent_review_path=paths['login_agent_review'],
        launch_game=True,
    )
    post_login = _capture_main_control_first_post_login_frame(dispatch, paths)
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
        submit = submit_catalog_session(dispatch, capture)
        status['session'] = submit
    write_runner_status(paths['status'], status)
    audit('arsenal_catalog_update_runner_submitted', run_id=run_id, submitted=bool(submit.get('submitted')), reason=str(submit.get('reason') or ''))
    return {'started': True, 'run_id': run_id, 'task_id': run_id, 'login_returncode': int(login.returncode), 'submitted': bool(submit.get('submitted')), 'session': submit}


def start_catalog_update(
    *,
    run_id: str | None = None,
    operator_user_id: str = DEFAULT_OPERATOR_USER_ID,
    server: str = DEFAULT_SERVER,
    email: str | None = None,
    password: str | None = None,
    wait_launch_seconds: int = 90,
) -> dict[str, Any]:
    email_value = str(email if email is not None else os.environ.get('QQMA_VALIDATION_EMAIL', '')).strip()
    password_value = str(password if password is not None else os.environ.get('QQMA_VALIDATION_PASSWORD', '')).strip()
    if not email_value or not password_value:
        return {'started': False, 'reason': 'missing_QQMA_VALIDATION_EMAIL_or_PASSWORD'}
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


def _category_key(value: str) -> str:
    text = str(value or '').strip()
    return {
        '当红爆款': 'hot',
        '优惠': 'discount',
        '坦克': 'tank',
        '集装箱': 'container',
    }.get(text, text)


def _load_scan_state(paths: dict[str, Path]) -> dict[str, Any]:
    try:
        data = json.loads(paths['scan_state'].read_text(encoding='utf-8'))
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}


def _save_scan_state(paths: dict[str, Path], state: dict[str, Any]) -> None:
    state['updated_at'] = datetime.now(timezone.utc).isoformat()
    _write_json(paths['scan_state'], state)


def _append_command_history(paths: dict[str, Path], command: dict[str, Any], result: dict[str, Any] | None = None) -> None:
    paths['command_history'].mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    action = ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '_' for ch in str(command.get('action') or 'command'))
    payload = {'command': command}
    if isinstance(result, dict):
        payload['result'] = result
    _write_json(paths['command_history'] / f'{stamp}_{action}.json', payload)


def _command_for_action(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    decision = {
        key: value
        for key, value in payload.items()
        if key in {'page_type', 'grid_json', 'visual_grid_json', 'grid_cell', 'wheel_delta', 'target_type', 'source_category', 'product_title', 'visible_product_title', 'price_text', 'reason', 'waiting'}
    }
    if action == 'back_to_shop':
        runner_action = 'return_to_shop'
    elif action == 'abort_scan':
        runner_action = 'abort_with_report'
    else:
        runner_action = action
    if runner_action == 'close_page':
        decision['relative_point'] = [48, 77]
        decision.setdefault('target_type', 'close_button')
    if runner_action == 'scroll_store':
        decision.setdefault('wheel_delta', -1800)
    return {
        'action': runner_action,
        'agent_decision': decision,
        'reason': str(payload.get('reason') or ''),
        'source': 'arsenal_catalog_action',
    }


def _completion_ready(payload: dict[str, Any], paths: dict[str, Path], *, run_id: str | None = None) -> bool:
    _ = payload
    return not _completion_blocker(paths, run_id=run_id)


def _completed_categories(paths: dict[str, Path]) -> set[str]:
    state = _load_scan_state(paths)
    return {_category_key(str(item)) for item in state.get('completed_categories') or [] if str(item).strip()}


def _completion_blocker(paths: dict[str, Path], *, run_id: str | None = None) -> str:
    completed = _completed_categories(paths)
    missing_categories = sorted(set(TARGET_CATEGORIES) - completed)
    if missing_categories:
        return 'scan_incomplete'
    recording_run_id = str(run_id or '').strip() or active_run_id()
    recorded = set(arsenal_catalog_update_recording.recorded_source_categories(recording_run_id))
    state = _load_scan_state(paths)
    observed = {
        _category_key(str(item.get('category') or ''))
        for item in state.get('observed_existing_products') or []
        if isinstance(item, dict)
    }
    if not recorded and not observed:
        return 'no_recorded_products'
    return ''


def _mark_category_visited(state: dict[str, Any], source_category: str) -> None:
    if source_category not in TARGET_CATEGORIES:
        return
    state['current_category'] = source_category
    visited = set(state.get('visited_categories') or [])
    visited.add(source_category)
    state['visited_categories'] = sorted(visited)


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


def run_catalog_action(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    action = str(action or '').strip()
    if action not in {'waiting', 'close_page', 'coordinate_click', 'scroll_store', 'back_to_shop', 'category_complete', 'logout_account', 'abort_scan'}:
        raise ValueError(f'unsupported arsenal_catalog_action: {action}')
    run_id = str(payload.get('run_id') or '').strip() or active_run_id()
    if not run_id:
        raise ValueError('missing_run_id')
    paths = artifact_paths(run_id)
    if action == 'coordinate_click' and not ((payload.get('grid_json') or payload.get('visual_grid_json')) and payload.get('grid_cell')):
        raise ValueError('coordinate_click requires same-frame grid_json and grid_cell')
    target_type = str(payload.get('target_type') or '').strip()
    if action == 'coordinate_click' and not target_type:
        raise ValueError('coordinate_click requires target_type')
    if payload.get('relative_point') is not None:
        raise ValueError('relative_point is forbidden for arsenal_catalog_action')

    state = _load_scan_state(paths)
    previous_category = _category_key(str(state.get('current_category') or ''))
    source_category = _category_key(str(payload.get('source_category') or ''))

    if action == 'category_complete':
        if source_category not in TARGET_CATEGORIES:
            raise ValueError('category_complete requires source_category')
        _mark_category_visited(state, source_category)
        completed = set(state.get('completed_categories') or [])
        completed.add(source_category)
        state['completed_categories'] = sorted(completed)
        last_actions = state.get('category_last_actions') if isinstance(state.get('category_last_actions'), dict) else {}
        last_actions[source_category] = 'category_complete'
        state['category_last_actions'] = last_actions
        _save_scan_state(paths, state)
        capture = _observe_current_page(paths, enrich_with_ocr=False)
        _write_json(paths['page_fact'], capture)
        result = {'ok': True, 'status': 'category_completed', 'run_id': run_id, 'source_category': source_category, '_openclaw_tool_result_bridge': bridge_for_capture(capture)}
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        return result

    if action == 'coordinate_click' and target_type == 'product_card':
        title = str(payload.get('product_title') or payload.get('visible_product_title') or '').strip()
        price_text = str(payload.get('price_text') or '').strip()
        existing = arsenal_catalog_update_recording.find_existing_product(product_title=title, price_text=price_text, source_category=source_category)
        if existing:
            _mark_category_visited(state, source_category)
            observed = state.get('observed_existing_products') if isinstance(state.get('observed_existing_products'), list) else []
            row = {
                'sku': str(existing.get('sku') or '').strip(),
                'category': str(existing.get('category') or '').strip(),
                'name': str(existing.get('name') or '').strip(),
                'usd_price': existing.get('usd_price'),
                'observed_at': datetime.now(timezone.utc).isoformat(),
            }
            if row['sku'] and row['sku'] not in {str(item.get('sku') or '') for item in observed if isinstance(item, dict)}:
                observed.append(row)
            state['observed_existing_products'] = observed
            _save_scan_state(paths, state)
            capture = _observe_current_page(paths, enrich_with_ocr=False)
            _write_json(paths['page_fact'], capture)
            result = {
                'ok': True,
                'status': 'existing_product_observed_skipped',
                'run_id': run_id,
                'action': action,
                'observed_existing_sku': row['sku'],
                '_openclaw_tool_result_bridge': bridge_for_capture(capture),
            }
            _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
            return result

    if action == 'waiting':
        capture = _observe_current_page(paths, enrich_with_ocr=False)
        _write_json(paths['page_fact'], capture)
        result = {'ok': True, 'status': 'observed', 'run_id': run_id, '_openclaw_tool_result_bridge': bridge_for_capture(capture)}
        _append_command_history(paths, {'action': action, 'agent_decision': payload}, result)
        return result

    if action == 'abort_scan':
        command = _command_for_action(action, payload)
        result = {'ok': True, 'status': 'aborted_by_qqma', 'run_id': run_id, 'terminal': True, 'applied': False, 'reason': str(payload.get('reason') or 'abort_scan')}
        _append_command_history(paths, command, result)
        write_runner_status(paths['status'], result)
        return result

    command = _command_for_action(action, payload)
    _write_json(paths['command'], command)
    proc = _run_windows_store_page_action(paths, paths['command'])
    action_result = {}
    try:
        action_result = json.loads(paths['store_action_result'].read_text(encoding='utf-8'))
    except Exception:
        action_result = {}
    capture = _observe_current_page(paths, enrich_with_ocr=False)
    _write_json(paths['page_fact'], capture)
    if proc.returncode == 0 and action == 'scroll_store':
        _mark_successful_category_scroll(state, source_category)
        _save_scan_state(paths, state)
    elif proc.returncode == 0 and action == 'coordinate_click' and target_type in {'shop_category', 'product_card'}:
        _mark_category_visited(state, source_category)
        _save_scan_state(paths, state)
    terminal = action == 'logout_account'
    apply_result: dict[str, Any] | None = None
    if terminal:
        blocker = _completion_blocker(paths, run_id=run_id)
        if not blocker:
            state = _load_scan_state(paths)
            observed_existing = [
                str(item.get('sku') or '').strip()
                for item in state.get('observed_existing_products') or []
                if isinstance(item, dict) and str(item.get('sku') or '').strip()
            ]
            apply_result = arsenal_catalog_update_recording.apply_recorded_run(run_id, scanned_categories=list(TARGET_CATEGORIES), observed_existing_skus=observed_existing)
            _write_json(paths['final_apply'], apply_result)
        else:
            apply_result = {
                'ok': False,
                'applied': False,
                'reason': blocker,
                'completed_categories': sorted(_completed_categories(paths)),
                'recorded_categories': arsenal_catalog_update_recording.recorded_source_categories(run_id),
            }
            _write_json(paths['final_apply'], apply_result)
    result = {
        'ok': proc.returncode == 0,
        'status': 'store_page_action_executed' if proc.returncode == 0 else 'store_page_action_failed',
        'run_id': run_id,
        'action': action,
        'runner_action': command.get('action'),
        'returncode': int(proc.returncode),
        'stdout_tail': proc.stdout[-1000:],
        'stderr_tail': proc.stderr[-1000:],
        'store_action_result': action_result if isinstance(action_result, dict) else {},
        'terminal': terminal,
        'apply_result': apply_result,
        '_openclaw_tool_result_bridge': bridge_for_capture(capture),
    }
    _append_command_history(paths, command, result)
    write_runner_status(paths['status'], result)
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
    return 0 if bool(result.get('started')) else 1


if __name__ == '__main__':
    raise SystemExit(_main())
