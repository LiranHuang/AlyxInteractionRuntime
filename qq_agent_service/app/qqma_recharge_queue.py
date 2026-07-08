from __future__ import annotations

from typing import Any

from qq_agent_service.app import arsenal_orders, qqma_recharge_dispatcher, qqma_recharge_runner_launcher


def _runtime_notice(dispatch: dict[str, Any], submission: dict[str, Any], runner_info: dict[str, Any]) -> str:
    submit_text = (
        f"\nQQMA单会话已提交：{submission.get('session_key')}"
        if submission.get('submitted')
        else f"\nQQMA单会话提交失败：{submission.get('reason')}"
    )
    runner_text = (
        f"\nrunner 自主登录/入店已启动：pid={runner_info.get('pid')}"
        if runner_info.get('started')
        else f"\nrunner 自主登录/入店启动失败：{runner_info.get('reason')}"
    )
    return (
        f"\n\nQQMA派发JSON已生成：{dispatch.get('task_id')}"
        "\n订单入口已并行启动 runner 自主完整代充链路和 QQMA 单会话监控；QQMA 只在 runner 明确 intervention 时介入。"
        f"{runner_text}"
        f"{submit_text}"
    )


def dispatch_order(
    order_id: str,
    operator_user_id: str,
    *,
    skip_final_authorization_click: bool = False,
    dry_run: bool = False,
    include_runtime_notice: bool = True,
) -> dict[str, Any]:
    claim = arsenal_orders.claim_qqma_recharge_order(
        order_id,
        operator_user_id,
    )
    if not claim.get('claimed'):
        active = claim.get('active_order') if isinstance(claim.get('active_order'), dict) else {}
        active_id = str(active.get('order_id') or '')
        notice = f"\n\nQQMA充值队列：当前已有订单处理中：{active_id}；本单保持已确认收款，等待前单结束后处理。"
        return {
            'started': False,
            'queued': True,
            'reason': str(claim.get('reason') or 'active_qqma_recharge_session_exists'),
            'active_order_id': active_id,
            'notice': notice if include_runtime_notice else '',
        }

    dispatch = arsenal_orders.create_qqma_recharge_dispatch(
        order_id,
        operator_user_id,
        skip_final_authorization_click=skip_final_authorization_click,
    )
    if dry_run:
        return {
            'started': False,
            'queued': False,
            'dispatch': dispatch,
            'notice': (
                f"\n\nQQMA派发JSON已生成：{dispatch.get('task_id')}\nQQMA主体执行会话未提交：dry_run"
                if include_runtime_notice
                else ''
            ),
        }
    runner_info = qqma_recharge_runner_launcher.start_autonomous_login_runner(
        dispatch,
        operator_user_id=operator_user_id,
    )
    submission = qqma_recharge_dispatcher.submit_recharge_dispatch(
        dispatch,
        operator_user_id=operator_user_id,
        runner_info=runner_info,
    )
    return {
        'started': bool(submission.get('submitted')),
        'queued': False,
        'dispatch': dispatch,
        'runner': runner_info,
        'submit': submission,
        'notice': _runtime_notice(dispatch, submission, runner_info) if include_runtime_notice else '',
    }


def dispatch_next_queued_order(
    *,
    operator_user_id: str,
    exclude_order_id: str = '',
    include_runtime_notice: bool = False,
) -> dict[str, Any]:
    queued = arsenal_orders.queued_qqma_recharge_orders(exclude_order_id=exclude_order_id)
    if not queued:
        return {'started': False, 'queued': False, 'reason': 'no_queued_qqma_recharge_order'}
    next_order = queued[0]
    return dispatch_order(
        str(next_order.get('order_id') or ''),
        operator_user_id,
        include_runtime_notice=include_runtime_notice,
    )
