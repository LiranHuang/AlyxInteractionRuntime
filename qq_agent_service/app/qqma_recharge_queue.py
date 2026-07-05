from __future__ import annotations

from typing import Any

from qq_agent_service.app import arsenal_orders, qqma_recharge_runner


def _runtime_notice(dispatch: dict[str, Any], runner: dict[str, Any]) -> str:
    runner_text = (
        f"\nrunner工具宿主已启动：pid={runner.get('pid')}"
        if runner.get('started')
        else f"\nrunner工具宿主未启动：{runner.get('reason')}"
    )
    return (
        f"\n\nQQMA派发JSON已生成：{dispatch.get('task_id')}"
        "\nQQMA主体执行会话暂不提交：等待 runner 完成登录、post-login 弹窗处理和入店 bootstrap 后再提交"
        f"{runner_text}"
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
    runner = qqma_recharge_runner.start_login_runner(dispatch, operator_user_id=operator_user_id)
    return {
        'started': bool(runner.get('started')),
        'queued': False,
        'dispatch': dispatch,
        'runner': runner,
        'submit': {'submitted': False, 'reason': 'runner_login_preparation_pending'},
        'notice': _runtime_notice(dispatch, runner) if include_runtime_notice else '',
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
