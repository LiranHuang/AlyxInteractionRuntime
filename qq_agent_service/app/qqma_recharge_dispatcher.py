from __future__ import annotations

from pathlib import Path
from typing import Any


RECHARGE_SESSION_KEY_PREFIX = 'agent:qqmanageragent:recharge'
QQAGENT_ROOT = Path(__file__).resolve().parents[2]
RECHARGE_ARTIFACT_ROOT = QQAGENT_ROOT / 'artifacts' / 'qqma_recharge_runs'


def _recharge_session_key_for_order(source_order_id: str) -> str:
    order_id = ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '-' for ch in str(source_order_id or '').strip())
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
        'recharge_prompt_mode': 'minimal_runner_tool_v1',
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
    runner_line = f'login runner：已启动 pid={runner_pid}' if runner_started else 'login runner：等待 QQA 启动'
    control = dispatch.get('qqma_runner_control') if isinstance(dispatch.get('qqma_runner_control'), dict) else {}
    tool_script = str(control.get('qqma_recharge_tool') or (QQAGENT_ROOT / 'scripts' / 'qqma_recharge_tool.py'))
    message = _lines(
        '【QQMA recharge tool-loop task v1】',
        '',
        '## 任务',
        '你只处理这一个代充订单。登录由 QQA runner 准备；登录后的购买链路由你在本 session 内连续调用 recharge tool 完成。',
        '不要写 command_path，不要返回 qqma_runner_command_v1 给对话，不要输出 QQ 聊天 JSON。',
        '',
        '## 内部工具',
        f'tool_script: {tool_script}',
        '调用方式：在 /home/leon/OpenClawWorkspaces/QQAgent 下运行 python scripts/qqma_recharge_tool.py --tool <tool_name>，stdin 传工具参数 JSON。',
        'tool_names: observe_page, dismiss_popup, continue_to_shop, scroll_store, adjust_view, return_to_shop, reveal_payment_authorize, select_product, select_product_variant, switch_purchase_page, click_product_buy, confirm_payment, logout_account, finalize_purchase_success, abort_with_report',
        '先调用 observe_page 获取当前截图/页面状态；再按 suggested_next_tools 连续调用下一个工具。',
        '每个工具结果都会返回 terminal、suggested_next_tools、current_screen_summary。',
        'terminal=false 时，必须在同一次 assistant run 内继续调用 suggested_next_tools 里的下一个工具；不要结束本轮，不要回复 NO_REPLY。',
        '只有 terminal=true 时，才允许停止 tool-loop 并最终回复 NO_REPLY。',
        '',
        '## 决策',
        '所有点击/滑动动作必须基于最新 observe_page 返回的截图；截图过期就重新 observe_page。',
        'agent_decision.screen_id 必须使用 current_screen_summary.screen_id；不要写 unknown。',
        '执行顺序是 screen_id 宏指令优先：先按 suggested_next_tools 使用对应页面宏；只有宏指令失败、被工具拒绝、或 intervention_report 明确要求人工视觉介入后，才允许使用精确坐标介入。',
        'agent_decision.relative_point 必须使用当前截图/窗口内像素坐标 [x,y]；不要使用 0-1 归一化坐标。',
        '弹窗 screen_id：news_popup/task_popup 直接调用 dismiss_popup 自动关闭；product_popup 先让 runner/视觉计划识别当前弹窗商品名/USD 并与订单目标比对；如果 runner 不能确认但当前截图可人工确认一致，才允许 QQMA 用精确坐标介入重试 click_product_buy；不一致 dismiss_popup 或 pause_for_master。',
        '关闭登录后/商店内遮挡弹窗只能调用 dismiss_popup；不要用 continue_to_shop 伪装成关弹窗。news_popup/task_popup 可只带 screen_id+metadata_json 走自动关闭；其它 dismiss_popup 需要 safe_action，或在 agent_decision 里提供 metadata_json、grid_json、relative_point。',
        '如果遮挡层是商品礼包、付费 offer、支付样式窗口，且不是明确无害的奖励/新闻关闭控件，不要自动关闭，调用 pause_for_master 交人工接手。',
        'scroll_store、adjust_view、reveal_payment_authorize 必须显式提供 agent_decision.wheel_delta；缺 wheel_delta 的滑动命令会被工具入口直接拒绝。',
        'reveal_payment_authorize 和 confirm_payment 必须显式提供 agent_decision.screen_id=payment_page；unknown 不允许用于支付页动作。',
        '从 lobby/profile 进入商店时，continue_to_shop 以右上角绿色购物车入口为目标；工具层会把入店点击归一到该购物车锚点。不要把顶部资源栏的绿色加号/资源图标当作商店购物车；资源栏不允许作为入店目标。',
        '如果 store_entry_hint=garage_right_promo_panel 或 ingame_shop_category_hint=push，目标是车库右侧抽奖栏目下方的“推送”商品位；点击该位进入详情，若详情页不是目标商品，则用详情页底部左右切换页面箭头继续检索。',
        '商品/支付动作必须带 target_product_name 且等于订单目标。',
        '阶段顺序：select_product 打开商品详情 -> observe_page 确认当前页 -> 再执行购买动作；不要在商店页把商品卡片当购买按钮。select_product 点位规则：目标名字在商品卡/框内时点击名字所在坐标；目标名字不在商品卡/框内时，先找到该卡价格，再点击同一商品卡。',
        '如果商品详情页底部有 xN/数量 + USD 价格变体按钮，必须直接调用 select_product_variant 点击对应数量和价格的底部按钮，例如 x7 / $10.99；不要用左侧绿色“打开/购买”按钮替代变体按钮。',
        '只有当前详情页没有底部数量/价格变体按钮，且绿色购买按钮本身就是目标商品和目标 USD 时，才调用 click_product_buy。',
        '非支付页目标不可见时继续在安全动作内找商品，不要 pause_for_master。',
        '',
        '## 付款边界',
        'confirm_payment 只允许在 Steam 授权页商品名、订单目标、USD、授权按钮全部一致且可见时调用。',
        'Steam 授权页商品/USD 已匹配但授权按钮未露出时，优先调用 reveal_payment_authorize；不要用泛化 adjust_view 反复小滚动。',
        'select_product_variant 或 click_product_buy 后，先 observe_page/confirm_payment；工具会在可能进入 Steam 授权时由 runner 同操作执行必要的固定小下滑，不要再默认补一轮 reveal。',
        'live 通道默认可点击 Steam 授权；如果 final_purchase_execution.skip_click_execution=true，则只记录已核对授权页，不执行点击。',
        'skip_click_execution=true 的 confirm_payment 之后只能调用 logout_account，直到工具返回 verified_logout=true；不要 observe/continue_to_shop/adjust_view/finalize。',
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
        f'target_usd: {dispatch.get("expected_usd_price") or dispatch.get("max_usd_price")}',
        f'skip_click_execution: {bool((dispatch.get("final_purchase_execution") or {}).get("skip_click_execution"))}',
        runner_line,
    )
    return _submit_to_recharge_session(
        message,
        operator_user_id=str(operator_user_id or ''),
        source_order_id=source_order_id,
        timeout_seconds=8,
    )


def submit_recharge_watchdog_poke(
    dispatch: dict[str, Any],
    *,
    operator_user_id: str,
    idle_seconds: float,
    idle_sla_seconds: float = 0,
    last_action: str = '',
    last_action_source: str = '',
) -> dict[str, Any]:
    """Nudge an active recharge tool-loop when no new tool action arrives on time."""
    if not isinstance(dispatch, dict):
        return {'submitted': False, 'reason': 'dispatch_not_dict'}
    task_id = str(dispatch.get('task_id') or '').strip()
    source_order_id = str(dispatch.get('source_order_id') or '').strip()
    if not task_id or not source_order_id:
        return {'submitted': False, 'reason': 'missing_task_id_or_order_id'}
    message = _lines(
        '【QQMA recharge watchdog】',
        '',
        '当前充值 tool-loop 超过 SLA 未产生新工具动作。',
        f'task_id: {task_id}',
        f'order_id: {source_order_id}',
        f'target_product_name: {dispatch.get("target_product_name")}',
        f'idle_seconds: {round(float(idle_seconds or 0), 1)}',
        f'idle_sla_seconds: {round(float(idle_sla_seconds or 0), 1)}',
        f'last_action: {last_action or "none"}',
        f'last_action_source: {last_action_source or "none"}',
        '',
        '立即继续本 session 的工具链：先调用 observe_page 获取最新截图，再按 suggested_next_tools 调用下一步。',
        '如果 last_action_source=runner_bootstrap，说明 QQA 已经完成入店；先调用 observe_page 获取最新商店截图并做视觉识别，再决定 select_product / scroll_store / continue_to_shop。',
        '不要输出 QQ 聊天 JSON，不要返回解释文本；只有 terminal=true 后最终回复 NO_REPLY。',
        'scroll_store/adjust_view/reveal_payment_authorize 必须带 agent_decision.wheel_delta。',
        '支付页 reveal/confirm 必须带 agent_decision.screen_id=payment_page；unknown 时先 observe_page。',
    )
    return _submit_to_recharge_session(
        message,
        operator_user_id=str(operator_user_id or dispatch.get('operator_user_id') or ''),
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
        'screen_id 宏指令优先；只有宏指令失败、被工具拒绝、或本 intervention_report 明确要求人工视觉介入后，精确坐标介入才生效。',
        '点击类 agent_decision 必须来自当前截图。',
        '可写 relative_point；也可写 grid_json + grid_cell，runner 点击该网格中心。',
        '',
        '## 动作规则',
        '登录人机验证页：如果 screen_id=human_verification_page，只记录当前截图并等待人工处理；不要调用验证码输入工具。',
        '商品选择：目标卡片/标题可见时写 select_product；target_product_name 必须等于订单目标；目标名字在商品卡/框内时点击名字所在坐标；目标名字不在商品卡/框内时，先找到该卡价格，再点击同一商品卡；价格可由详情页后验；select_product 后先 observe_page 确认商品详情页，再 click_product_buy。',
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
