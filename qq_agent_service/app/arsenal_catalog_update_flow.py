from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import Any

from qq_agent_service.app import arsenal_orders
from qq_agent_service.app.audit_logger import audit
from qq_agent_service.app.qqma_recharge_dispatcher import (
    MAIN_CONTROL_PROMPT_MODE,
    _main_control_initial_screenshot_source_fact,
    _main_control_initial_source_facts,
    _pin_recharge_session_direct_image_model,
    _submit_to_recharge_session,
)
from qq_agent_service.app.qqma_recharge_runner import artifact_paths
from qq_agent_service.app.qqma_recharge_runner_launcher import start_autonomous_login_runner


TASK_TYPE = 'arsenal_catalog_update_dispatch'
FLOW_MODE = 'qqma_intervention_recharge_flow'
TARGET_CATEGORIES = ('hot', 'discount', 'tank', 'container')
TARGET_CATEGORY_LABELS = ('当红爆款', '优惠', '坦克', '集装箱')
DEFAULT_OPERATOR_USER_ID = '534612161'
DEFAULT_SERVER = 'asia'


def _utc_run_id(now: float | None = None) -> str:
    stamp = datetime.fromtimestamp(now or time.time(), timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    return f'arsenal-catalog-update-{stamp}'


def build_dispatch(
    *,
    run_id: str,
    email: str,
    password: str,
    operator_user_id: str = DEFAULT_OPERATOR_USER_ID,
    server: str = DEFAULT_SERVER,
) -> dict[str, Any]:
    source_order_id = run_id
    task_id = f'qqma-recharge-{source_order_id}'
    return {
        'schema_version': 'arsenal_catalog_update_qqma_task_v1',
        'task_type': TASK_TYPE,
        'source_order_id': source_order_id,
        'task_id': task_id,
        'user_id': str(operator_user_id or ''),
        'operator_user_id': str(operator_user_id or ''),
        'account_label': f"{str(server or DEFAULT_SERVER).upper()} / catalog_update",
        'credential_resolution': {
            'owner': 'validation_runtime_encrypted',
            'password_ciphertext_present': True,
        },
        'suppress_login_failure_user_notification': True,
        'username_secret_ref': f'arsenal_catalog_update:{source_order_id}:login_account',
        'password_secret_ref': f'arsenal_catalog_update:{source_order_id}:password_ciphertext',
        'wotb_account': {
            'server': str(server or DEFAULT_SERVER).strip().lower() or DEFAULT_SERVER,
            'login_account': str(email or '').strip(),
            'account_passwords': {
                'login_account': str(email or '').strip(),
                'password_ciphertext': arsenal_orders.encrypt_secret(str(password or '')),
            },
        },
        'target_product_name': '军火库商品自动更新扫描',
        'product_category': 'catalog_update',
        'ingame_shop_category_hint': '',
        'shop_category_candidates': [],
        'expected_usd_price': '',
        'max_usd_price': '',
        'final_purchase_execution': {'skip_click_execution': True},
        'recharge_flow_mode': FLOW_MODE,
        'catalog_update': {
            'run_id': source_order_id,
            'target_categories': list(TARGET_CATEGORIES),
            'target_category_labels': list(TARGET_CATEGORY_LABELS),
            'recording_tool': 'recording_product',
            'updater': 'arsenal_catalog_update_recording.apply_recorded_run',
        },
    }

def _dispatch_message(dispatch: dict[str, Any], runner_info: dict[str, Any], initial_fact: dict[str, Any]) -> str:
    visual_grid = initial_fact.get('visual_grid') if isinstance(initial_fact.get('visual_grid'), dict) else {}
    grid_json = str(visual_grid.get('grid_json') or '').strip()
    overlay = str(visual_grid.get('overlay_image') or '').strip()
    return '\n'.join([
        '【QQMA arsenal catalog update task v1】',
        '唯一会话：runner 已启动并完成登录首帧；QQMA 只负责视觉主控扫描和记录，不允许购买/授权。',
        'tool_names: qqma_recharge_action, recording_product',
        '使用 qqma_recharge_action：close_page / coordinate_click / scroll_store / waiting / logout_account / abort_with_report。',
        '使用 recording_product：仅在商品详情页记录可见事实；不要用它点击、购买或猜商品。',
        '扫描范围只限：当红爆款 / 优惠 / 坦克 / 集装箱。金币/非 USD 商品必须跳过，不调用 recording_product。',
        '每个目标栏目逐个点击商品卡进详情页，读取标题、标签、USD价格、家族信息、剩余下架时间后调用 recording_product。',
        '弹窗商品如果剩余约 24h 且 USD 结算，先记录 source_category=popup，再 close_page。',
        '完成四个栏目后 logout_account；terminal report => output exactly NO_REPLY。',
        f'run_id: {dispatch.get("source_order_id")}',
        f'task_id: {dispatch.get("task_id")}',
        f'target_categories: {", ".join(TARGET_CATEGORY_LABELS)}',
        f'first_grid_image: {overlay}',
        f'coordinate_click grid_json: {grid_json}',
        f'runner_pid: {runner_info.get("pid") if isinstance(runner_info, dict) else ""}',
    ]) + '\n'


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
    update_run_id = run_id or _utc_run_id()
    dispatch = build_dispatch(
        run_id=update_run_id,
        email=email_value,
        password=password_value,
        operator_user_id=operator_user_id,
        server=server,
    )
    paths = artifact_paths(str(dispatch.get('task_id') or ''))
    paths['dispatch'].parent.mkdir(parents=True, exist_ok=True)
    paths['dispatch'].write_text(json.dumps(dispatch, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    runner_info = start_autonomous_login_runner(
        dispatch,
        operator_user_id=operator_user_id,
        wait_launch_seconds=wait_launch_seconds,
    )
    initial_fact = _main_control_initial_screenshot_source_fact(dispatch)
    if not initial_fact:
        audit('arsenal_catalog_update_first_capture_not_ready', run_id=update_run_id)
        return {
            'started': bool(runner_info.get('started')),
            'run_id': update_run_id,
            'task_id': dispatch.get('task_id'),
            'runner': runner_info,
            'submitted': False,
            'reason': 'first_capture_not_ready',
        }
    submit = _submit_to_recharge_session(
        _dispatch_message(dispatch, runner_info, initial_fact),
        operator_user_id=operator_user_id,
        source_order_id=update_run_id,
        recharge_prompt_mode=MAIN_CONTROL_PROMPT_MODE,
        source_facts=_main_control_initial_source_facts(initial_fact),
        task_type=TASK_TYPE,
        timeout_seconds=12,
    )
    if bool(submit.get('submitted')):
        _pin_recharge_session_direct_image_model(str(submit.get('session_key') or ''))
    audit(
        'arsenal_catalog_update_submitted',
        run_id=update_run_id,
        task_id=str(dispatch.get('task_id') or ''),
        runner_started=bool(runner_info.get('started')),
        submitted=bool(submit.get('submitted')),
        reason=str(submit.get('reason') or ''),
    )
    return {
        'started': bool(runner_info.get('started')),
        'run_id': update_run_id,
        'task_id': dispatch.get('task_id'),
        'runner': runner_info,
        'session': submit,
        'submitted': bool(submit.get('submitted')),
    }
