from __future__ import annotations

from pathlib import Path
from typing import Any


RECHARGE_SESSION_KEY_PREFIX = 'agent:qqmanageragent:recharge'
QQAGENT_ROOT = Path(__file__).resolve().parents[2]
RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS = 8
AUTONOMOUS_PROMPT_MODE = 'minimal_runner_tool_v1'
MAIN_CONTROL_PROMPT_MODE = 'qqma_main_control_runner_ocr_v1'
RECHARGE_TOOL_COMMAND_TEMPLATE = (
    'cd /home/leon/OpenClawWorkspaces/QQAgent '
    '&& PYTHONPATH=/home/leon/OpenClawWorkspaces/QQAgent '
    'python3 scripts/qqma_recharge_tool.py --tool <tool_name>'
)


def _main_control_first_advance_runner_contract(*, task_id: str, source_order_id: str, operator_user_id: str) -> str:
    return (
        '首条工具契约：第一条工具调用必须是 advance_runner，stdin 必须严格使用 '
        f'{{"task_id":"{task_id}","source_order_id":"{source_order_id}","operator_user_id":"{operator_user_id}"}}；'
        '禁止空 {}，禁止省略任何一个字段。'
    )


def _main_control_single_turn_tool_contract() -> str:
    return (
        '单步工具契约：QQMA 在流程里禁止自己写 bash/python/shell 代码，禁止 for/while/sleep 批量轮询，'
        '禁止把多个代充步骤打包进同一条命令；只能调用当前已提供的代充工具。'
        'advance_runner 必须一次一返：每拿到一次 fresh OCR / purchase_plan / decision_prompt，必须先完成这一次决策，'
        '再决定是否进行下一次 advance_runner、scroll_store 或 coordinate_click；'
        '禁止预先连续调用多个 advance_runner，禁止同一步同时提交 advance_runner 和 coordinate_click。'
    )


def _recharge_session_key_for_order(source_order_id: str) -> str:
    order_id = ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '-' for ch in str(source_order_id or '').strip())
    return f'{RECHARGE_SESSION_KEY_PREFIX}:{order_id}' if order_id else RECHARGE_SESSION_KEY_PREFIX


def _submit_to_recharge_session(
    content: str,
    *,
    operator_user_id: str,
    source_order_id: str,
    recharge_prompt_mode: str = AUTONOMOUS_PROMPT_MODE,
    timeout_seconds: int = RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS,
    source_facts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from qq_agent_service.app import model_backend

    session_key = _recharge_session_key_for_order(source_order_id)
    payload = {
        'task_type': 'qqma_recharge_dispatch',
        'recharge_prompt_mode': str(recharge_prompt_mode or AUTONOMOUS_PROMPT_MODE),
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
    flow_mode = str(dispatch.get('recharge_flow_mode') or '').strip()
    main_control = flow_mode == 'qqma_intervention_recharge_flow'
    recharge_prompt_mode = MAIN_CONTROL_PROMPT_MODE if main_control else AUTONOMOUS_PROMPT_MODE
    runner_line = (
        f'runner：已由订单入口自主启动 pid={runner_pid} mode={runner_mode or "autonomous_login_bootstrap"}；默认由 runner 本地 OCR/视觉跑完整代充链路'
        if runner_started
        else 'runner：订单入口未能启动；只监控 runner_event，不要自行启动登录'
    )
    control = dispatch.get('qqma_runner_control') if isinstance(dispatch.get('qqma_runner_control'), dict) else {}
    tool_script = str(control.get('qqma_recharge_tool') or (QQAGENT_ROOT / 'scripts' / 'qqma_recharge_tool.py'))
    tool_names_line = (
        'tool_names: advance_runner, coordinate_click, scroll_store, retry_server_connect, logout_account, finalize_purchase_success, abort_with_report'
        if main_control
        else 'tool_names: dismiss_popup, retry_server_connect, continue_to_shop, scroll_store, return_to_shop, select_product, select_product_variant, switch_purchase_page, click_product_buy, logout_account, finalize_purchase_success, abort_with_report'
    )
    message = _lines(
        '【QQMA recharge main-control task v1】' if main_control else '【QQMA recharge runner-monitor task v2】',
        (
            '唯一会话：订单入口已启动 runner；QQMA 在这个单会话里主控代充决策，runner 只负责 OCR 观察、固化工具执行和终态落盘。'
            if main_control
            else '唯一会话：订单入口已启动 runner；QQMA 从现在开始监控 runner_event/intervention_report。'
        ),
        f'tool_script: {tool_script}',
        f'调用：{RECHARGE_TOOL_COMMAND_TEMPLATE}，stdin JSON。',
        tool_names_line,
        (
            '主控规则：先用 advance_runner 获取 runner RapidOCR 页面摘要、OCR 点位目标和 purchase_plan，再由 QQMA 自己判断下一步工具；禁止 QQMA 自身视觉介入。'
            if main_control
            else '默认只监控：runner 本地 OCR/视觉自主推进；不要主动接管。'
        ),
        (
            _main_control_first_advance_runner_contract(
                task_id=task_id,
                source_order_id=source_order_id,
                operator_user_id=str(operator_user_id or ''),
            )
            if main_control
            else ''
        ),
        _main_control_single_turn_tool_contract() if main_control else '',
        (
            'runner 不再替 QQMA 做主流程判断；QQMA 只可基于 advance_runner 返回的 OCR/plan/decision_prompt/点位目标 选工具。'
            if main_control
            else '只有 runner_event/intervention_report 明确 status=needs_qqma_intervention 时，才按 recommended_actions/allowed_commands 调工具处理瓶颈。'
        ),
        (
            '授权前所有点击都优先用 coordinate_click，必须使用现有 safe-action 脚本保护；但如果当前这一步 coordinate_click 明确是在详情页点击购买按钮，或点击精确 xN/USD 规格购买位，runner 必须在同一操作里自动静默 5s、下滑并 OCR Steam 授权页；点击购买后的 Steam 授权、确认、登出仍由 runner 固化工具负责。'
            if main_control
            else 'terminal report 出现后停止本单。登录、常规滚动、支付 skip、logout 优先由 runner 自主完成。'
        ),
        (
            '同回包观察规则：coordinate_click、scroll_store、retry_server_connect、logout_account、finalize_purchase_success 在主控模式下执行后，工具回包必须直接附带 fresh OCR / purchase_plan / ocr_click_targets / decision_prompt；QQMA 不要为这些工具结果立即再补打一条单独的 advance_runner。只有当返回明确要求 advance_runner，或回包缺少 fresh 页面真相时，才允许下一条再调 advance_runner。'
            if main_control
            else ''
        ),
        (
            '栏目扫描规则：最小扫描前提是当前候选栏目还没有命中目标商品；一旦命中目标商品，优先点击商品进入详情页，不要为了凑扫描量继续滚动。只有当前栏目仍未命中目标商品时，才继续 scroll_store / advance_runner；并且在完成最小扫描前，不允许提前切到 fallback 栏目，也不允许提前 abort_with_report。'
            if main_control
            else ''
        ),
        (
            '循环规则：只要工具结果不是 terminal=true，就必须继续下一步；任何宏动作回执都不算结束。宏动作后如果没有新 OCR/summary，就立刻再调 advance_runner；只有 terminal=true 才允许最终输出 NO_REPLY。'
            if main_control
            else ''
        ),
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
        recharge_prompt_mode=recharge_prompt_mode,
    )
