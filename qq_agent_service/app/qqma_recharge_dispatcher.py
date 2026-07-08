from __future__ import annotations

from pathlib import Path
from typing import Any


RECHARGE_SESSION_KEY_PREFIX = 'agent:qqmanageragent:recharge'
QQAGENT_ROOT = Path(__file__).resolve().parents[2]
RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS = 8


def _recharge_session_key_for_order(source_order_id: str) -> str:
    order_id = ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '-' for ch in str(source_order_id or '').strip())
    return f'{RECHARGE_SESSION_KEY_PREFIX}:{order_id}' if order_id else RECHARGE_SESSION_KEY_PREFIX


def _submit_to_recharge_session(
    content: str,
    *,
    operator_user_id: str,
    source_order_id: str,
    timeout_seconds: int = RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS,
    source_facts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from qq_agent_service.app import model_backend

    session_key = _recharge_session_key_for_order(source_order_id)
    payload = {
        'task_type': 'qqma_recharge_dispatch',
        'recharge_prompt_mode': 'minimal_runner_tool_v1',
        'content': content,
        'raw_content': content,
        'current_user_message': content,
        'persistent_submit_only': True,
        'persistent_session_key': session_key,
        'user': {'user_id': str(operator_user_id or '')},
        'current_speaker': {'user_id': str(operator_user_id or '')},
    }
    if source_facts:
        payload['source_facts'] = source_facts
    result = model_backend.generate_reply(payload, timeout_seconds=timeout_seconds)
    reason = str(result.get('reason') or '')
    run_id = str(result.get('run_id') or '')
    submitted = bool(run_id or result.get('reply_suppressed') or reason == 'submitted_to_qqma_session')
    if reason in {'persistent_unavailable'}:
        submitted = False
    return {
        'submitted': submitted,
        'session_key': str(result.get('session_key') or session_key),
        'run_id': run_id,
        'reason': reason,
    }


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
    runner_mode = str((runner_info or {}).get('mode') or '').strip()
    runner_line = (
        f'runner：已由订单入口自主启动 pid={runner_pid} mode={runner_mode or "autonomous_login_bootstrap"}；默认由 runner 本地 OCR/视觉跑完整代充链路'
        if runner_started
        else 'runner：订单入口未能启动；只监控 runner_event，不要自行启动登录'
    )
    control = dispatch.get('qqma_runner_control') if isinstance(dispatch.get('qqma_runner_control'), dict) else {}
    tool_script = str(control.get('qqma_recharge_tool') or (QQAGENT_ROOT / 'scripts' / 'qqma_recharge_tool.py'))
    message = _lines(
        '【QQMA recharge runner-monitor task v2】',
        '唯一会话：订单入口已启动 runner；QQMA 从现在开始监控 runner_event/intervention_report。',
        f'tool_script: {tool_script}',
        '调用：cd /home/leon/OpenClawWorkspaces/QQAgent && python scripts/qqma_recharge_tool.py --tool <tool_name>，stdin JSON。',
        'tool_names: dismiss_popup, retry_server_connect, continue_to_shop, scroll_store, adjust_view, return_to_shop, reveal_payment_authorize, select_product, select_product_variant, switch_purchase_page, click_product_buy, confirm_payment, logout_account, finalize_purchase_success, abort_with_report',
        '默认只监控：runner 本地 OCR/视觉自主推进；不要主动接管。',
        '只有 runner_event/intervention_report 明确 status=needs_qqma_intervention 时，才按 recommended_actions/allowed_commands 调工具处理瓶颈。',
        'terminal report 出现后停止本单。登录、常规滚动、支付 skip、logout 优先由 runner 自主完成。',
        f'task_id: {task_id}',
        f'order_id: {source_order_id}',
        f'target_product_name: {dispatch.get("target_product_name")}',
        f'product_category: {dispatch.get("product_category")}',
        f'ingame_shop_category_hint: {dispatch.get("ingame_shop_category_hint")}',
        f'shop_category_candidates: {dispatch.get("shop_category_candidates")}',
        f'store_entry_hint: {dispatch.get("store_entry_hint")}',
        f'max_usd_price: {dispatch.get("max_usd_price")}',
        f'target_usd: {dispatch.get("expected_usd_price") or dispatch.get("max_usd_price")}',
        f'skip_click_execution: {bool((dispatch.get("final_purchase_execution") or {}).get("skip_click_execution"))}',
        runner_line,
    )
    return _submit_to_recharge_session(
        message,
        operator_user_id=str(operator_user_id or ''),
        source_order_id=source_order_id,
    )
