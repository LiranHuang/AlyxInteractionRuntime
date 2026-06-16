from __future__ import annotations

from pathlib import Path
from typing import Any


RECHARGE_SESSION_KEY_PREFIX = 'agent:qqmanageragent:recharge'
QQAGENT_ROOT = Path(__file__).resolve().parents[2]
RECHARGE_ARTIFACT_ROOT = QQAGENT_ROOT / 'artifacts' / 'qqma_recharge_runs'


def _recharge_session_key_for_order(source_order_id: str) -> str:
    order_id = str(source_order_id or '').strip()
    return f'{RECHARGE_SESSION_KEY_PREFIX}:{order_id}' if order_id else RECHARGE_SESSION_KEY_PREFIX


def _submit_to_recharge_session(
    content: str,
    *,
    operator_user_id: str,
    source_order_id: str,
    timeout_seconds: int = 8,
) -> dict[str, Any]:
    from qq_agent_service.app import model_backend

    session_key = _recharge_session_key_for_order(source_order_id)
    payload = {
        'task_type': 'qqma_recharge_dispatch',
        'content': content,
        'raw_content': content,
        'current_user_message': content,
        'persistent_submit_only': True,
        'persistent_session_key': session_key,
        'user': {'user_id': str(operator_user_id or '')},
        'current_speaker': {'user_id': str(operator_user_id or '')},
    }
    result = model_backend.generate_reply(payload, timeout_seconds=timeout_seconds)
    return {
        'submitted': bool(result.get('reply_suppressed') or result.get('run_id') or result.get('session_key')),
        'session_key': str(result.get('session_key') or session_key),
        'run_id': str(result.get('run_id') or ''),
        'reason': str(result.get('reason') or ''),
    }


def _path_is_under(path_text: str, root: Path) -> bool:
    text = str(path_text or '').strip()
    if not text:
        return False
    try:
        path = Path(text).expanduser().resolve()
        return path == root.resolve() or root.resolve() in path.parents
    except Exception:
        return False


def _validate_canonical_intervention_report(report: dict[str, Any]) -> str:
    order_id = str(report.get('source_order_id') or '').strip()
    task_id = str(report.get('task_id') or '').strip()
    if not order_id or task_id != f'qqma-recharge-{order_id}':
        return 'noncanonical_task_id'
    expected_prefix = f'qqma-recharge-{order_id}_'
    for key in ('event_path', 'command_path', 'intervention_report_path', 'purchase_plan_path'):
        value = str(report.get(key) or '').strip()
        if not value:
            return f'missing_{key}'
        if not _path_is_under(value, RECHARGE_ARTIFACT_ROOT):
            return f'noncanonical_{key}'
        if not Path(value).name.startswith(expected_prefix):
            return f'mismatched_{key}'
    return ''


def _lines(*items: object) -> str:
    return '\n'.join(str(item).rstrip() for item in items if str(item).strip()) + '\n'


def submit_recharge_dispatch(
    dispatch: dict[str, Any],
    *,
    operator_user_id: str,
    runner_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Submit a validated recharge dispatch to the QQMA recharge session."""
    if not isinstance(dispatch, dict):
        return {'submitted': False, 'reason': 'dispatch_not_dict'}
    task_id = str(dispatch.get('task_id') or '').strip()
    source_order_id = str(dispatch.get('source_order_id') or '').strip()
    if not task_id or not source_order_id:
        return {'submitted': False, 'reason': 'missing_task_id_or_order_id'}

    runner_started = bool((runner_info or {}).get('started'))
    runner_pid = str((runner_info or {}).get('pid') or '').strip()
    runner_line = f'runner：已启动 pid={runner_pid}' if runner_started else 'runner：启动状态未知'
    control = dispatch.get('qqma_runner_control') if isinstance(dispatch.get('qqma_runner_control'), dict) else {}
    allowed_commands = ', '.join(str(item) for item in (control.get('allowed_commands') or []))
    message = _lines(
        '【QQMA recharge task】',
        '',
        '## 任务',
        '你只在 runner 上报 needs_qqma_intervention 时介入；其他状态保持 NO_REPLY。',
        '不要直接操作桌面，不要运行 shell/runner 脚本。',
        '',
        '## 输出',
        '唯一有效动作：写入 command_path 的 qqma_runner_command_v1 JSON。',
        '禁止 QQ 聊天 JSON：user_id/reply/safety/affinity/impression/item_changes。',
        '写命令前必须重读 event_path；若 awaiting_next_command=false 或已终态，停止写命令。',
        '',
        '## 决策',
        'agent_decision 必须来自当前 runner 截图。',
        '点击类命令必须给 screen_id、reason，以及 relative_point 或 visual_grid 的 grid_json+grid_cell。',
        'select_product/select_product_variant/switch_purchase_page/click_product_buy/confirm_payment 必须带 target_product_name，且等于订单目标。',
        '非支付页判断不足：pause_for_master。支付边界判断不足：先 adjust_view，小步恢复失败后 logout_account。',
        '',
        '## 付款边界',
        'confirm_payment 只允许在 Steam 授权页商品名、订单目标、USD、授权按钮全部一致且可见时写入。',
        'live 通道默认可点击 Steam 授权；如果 final_purchase_execution.skip_click_execution=true，则只记录已核对授权页，不执行点击。',
        '购买链路唯一出口：先 logout_account；登出成功后再 abort_with_report 或 finalize_purchase_success。',
        '',
        '## 任务数据',
        f'task_id: {task_id}',
        f'order_id: {source_order_id}',
        f'target_product_name: {dispatch.get("target_product_name")}',
        f'product_category: {dispatch.get("product_category")}',
        f'ingame_shop_category_hint: {dispatch.get("ingame_shop_category_hint")}',
        f'store_entry_hint: {dispatch.get("store_entry_hint")}',
        f'max_usd_price: {dispatch.get("max_usd_price")}',
        f'event_path: {control.get("event_path")}',
        f'command_path: {control.get("command_path")}',
        f'intervention_report_path: {control.get("intervention_report_path")}',
        f'purchase_plan_path: {control.get("purchase_plan_path")}',
        f'allowed_commands: {allowed_commands}',
        runner_line,
    )
    return _submit_to_recharge_session(
        message,
        operator_user_id=str(operator_user_id or ''),
        source_order_id=source_order_id,
        timeout_seconds=8,
    )


def submit_intervention_report(
    report: dict[str, Any],
    *,
    operator_user_id: str,
) -> dict[str, Any]:
    """Wake the QQMA recharge session when runner reaches a handoff point."""
    if not isinstance(report, dict):
        return {'submitted': False, 'reason': 'report_not_dict'}
    status = str(report.get('status') or '')
    if status != 'needs_qqma_intervention':
        return {'submitted': False, 'reason': 'not_intervention_status'}
    invalid_reason = _validate_canonical_intervention_report(report)
    if invalid_reason:
        return {'submitted': False, 'reason': invalid_reason}
    candidate_report = report.get('candidate_report') if isinstance(report.get('candidate_report'), dict) else {}
    control = report.get('qqma_intervention') if isinstance(report.get('qqma_intervention'), dict) else {}
    order_id = str(report.get('source_order_id') or '')
    task_id = str(report.get('task_id') or '')
    target = str(report.get('target_product_name') or '')
    reason = str(report.get('reason') or '')
    visual_grid = report.get('visual_grid') if isinstance(report.get('visual_grid'), dict) else {}
    message = _lines(
        '【QQMA recharge intervention】',
        '',
        '## 当前状态',
        'status: needs_qqma_intervention',
        f'task_id: {task_id}',
        f'order_id: {order_id}',
        f'target_product_name: {target}',
        f'target_usd: {report.get("expected_usd_price") or report.get("max_usd_price")}',
        f'reason: {reason}',
        f'screen_id: {report.get("screen_id")}',
        '',
        '## 读取材料',
        f'screenshot: {report.get("screenshot_path") or control.get("use_current_screenshot")}',
        f'grid_overlay: {visual_grid.get("overlay_image") or ""}',
        f'grid_json: {visual_grid.get("grid_json") or ""}',
        f'intervention_report: {report.get("intervention_report_path") or ""}',
        f'purchase_plan: {report.get("purchase_plan_path")}',
        f'command_path: {report.get("command_path") or control.get("write_next_command_to")}',
        f'suggested_decision: {candidate_report.get("suggested_agent_decision") or ""}',
        '',
        '## 输出契约',
        '只写 qqma_runner_command_v1 到 command_path；最终消息 NO_REPLY。',
        '禁止 QQ 聊天 JSON：user_id/reply/safety/affinity/impression/item_changes。',
        '写命令前重读 event_path；若 awaiting_next_command=false 或已终态，停止。',
        '',
        '## 点位',
        '点击类 agent_decision 必须来自当前截图。',
        '可写 relative_point；也可写 grid_json + grid_cell，runner 点击该网格中心。',
        '',
        '## 动作规则',
        '商品选择：目标卡片/标题可见时写 select_product；target_product_name 必须等于订单目标；价格可由详情页后验。',
        '错误详情页：商品名或 USD 不一致时写 return_to_shop，不要继续购买。',
        'Steam 授权页：商品名、订单目标、USD、授权按钮全部一致且可见时才写 confirm_payment。',
        '支付边界信号不全：先 adjust_view；仍无法恢复则 logout_account，不要 pause_for_master，不要猜测点击。',
    )
    return _submit_to_recharge_session(
        message,
        operator_user_id=str(operator_user_id or ''),
        source_order_id=order_id,
        timeout_seconds=8,
    )
