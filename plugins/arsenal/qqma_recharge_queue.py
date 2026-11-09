from __future__ import annotations

import threading
import os
from typing import Any

from plugins.arsenal import (
    arsenal_orders,
    qqma_recharge_dispatcher,
    qqma_recharge_runner_launcher,
    qqma_recharge_session_lifecycle,
)
from alyx_interaction_runtime.app.audit_logger import audit


AUTONOMOUS_FULL_RECHARGE_FLOW = 'autonomous_full_recharge_flow'
QQMA_INTERVENTION_RECHARGE_FLOW = 'qqma_intervention_recharge_flow'
DEFAULT_RECHARGE_FLOW = QQMA_INTERVENTION_RECHARGE_FLOW
ASYNC_SUBMISSION_ACK_WAIT_SECONDS = 1.0

FLOW_NOTICE_LABELS = {
    AUTONOMOUS_FULL_RECHARGE_FLOW: '完整自主代充流程',
    QQMA_INTERVENTION_RECHARGE_FLOW: 'QQMA介入代充流程',
}


def recharge_flow_modes() -> tuple[str, ...]:
    return tuple(FLOW_NOTICE_LABELS.keys())


def normalize_recharge_flow_mode(flow_mode: str) -> str:
    mode = str(flow_mode or '').strip()
    if mode not in FLOW_NOTICE_LABELS:
        raise ValueError(f'unknown recharge flow mode: {flow_mode}')
    return mode


def _flow_notice_label(flow_mode: str) -> str:
    return FLOW_NOTICE_LABELS[normalize_recharge_flow_mode(flow_mode)]


def _runtime_notice(
    dispatch: dict[str, Any],
    runner_info: dict[str, Any],
    *,
    flow_mode: str,
    session_info: dict[str, Any] | None = None,
) -> str:
    runner_text = (
        f"\nrunner 自主完整代充链路已启动：pid={runner_info.get('pid')}"
        if runner_info.get('started')
        else '\nrunner 将由原生任务初始化。' if runner_info.get('pending')
        else f"\nrunner 自主完整代充链路启动失败：{runner_info.get('reason')}"
    )
    flow_label = _flow_notice_label(flow_mode)
    session_text = ''
    if flow_mode == QQMA_INTERVENTION_RECHARGE_FLOW:
        session_info = session_info or {}
        if session_info.get('submitted'):
            session_text = f"\nQQMA介入会话已提交：{session_info.get('session_key') or session_info.get('run_id') or 'submitted'}"
        elif session_info.get('pending'):
            session_text = '\nQQMA介入会话正在提交，等待回执。'
        else:
            session_text = f"\nQQMA介入会话未提交：{session_info.get('reason') or 'submit_failed'}"
    entry_text = (
        "\n订单入口现在只启动 runner 自主完整代充链路；不再自动拉起 QQMA session。"
        if flow_mode == AUTONOMOUS_FULL_RECHARGE_FLOW
        else "\n订单入口会并行启动 runner 自主链路，并提交 QQMA runner-monitor 介入会话。"
    )
    return f"\n\nQQMA派发JSON已生成：{dispatch.get('task_id')}\n当前流程线：{flow_label}{entry_text}{runner_text}{session_text}"


def _dispatch_runner(
    dispatch: dict[str, Any],
    *,
    operator_user_id: str,
    flow_mode: str,
    submit_session_async: bool = False,
) -> dict[str, Any]:
    if os.name != 'nt' and flow_mode == QQMA_INTERVENTION_RECHARGE_FLOW:
        runner_info = {'started': False, 'pending': True, 'mode': 'native_owner_initialize'}
    else:
        runner_info = qqma_recharge_runner_launcher.start_autonomous_login_runner(
            dispatch,
            operator_user_id=operator_user_id,
        )
    if flow_mode != QQMA_INTERVENTION_RECHARGE_FLOW:
        return {'runner': runner_info, 'session': {}}
    if submit_session_async:
        session_key = qqma_recharge_dispatcher._recharge_session_key_for_order(str(dispatch.get('source_order_id') or '').strip())
        completed = threading.Event()
        outcome: dict[str, Any] = {}

        def submit_session() -> None:
            try:
                result = qqma_recharge_dispatcher.submit_recharge_dispatch(
                    dispatch,
                    operator_user_id=operator_user_id,
                    runner_info=runner_info,
                )
            except Exception as exc:
                outcome.update({'submitted': False, 'pending': False, 'session_key': session_key,
                                'reason': 'submission_outcome_unknown'})
                completed.set()
                audit(
                    'qqma_recharge_async_session_submit_failed',
                    order_id=str(dispatch.get('source_order_id') or ''),
                    task_id=str(dispatch.get('task_id') or ''),
                    exception_type=exc.__class__.__name__,
                    error_preview=str(exc)[:300],
                )
                return
            outcome.update(result if isinstance(result, dict) else {'submitted': False, 'reason': 'submission_outcome_unknown'})
            completed.set()
            audit(
                'qqma_recharge_async_session_submit_finished',
                order_id=str(dispatch.get('source_order_id') or ''),
                task_id=str(dispatch.get('task_id') or ''),
                submitted=bool(result.get('submitted')),
                reason=str(result.get('reason') or ''),
                session_key=str(result.get('session_key') or ''),
                run_id=str(result.get('run_id') or ''),
            )

        thread = threading.Thread(
            target=submit_session,
            name=f"qqma-recharge-session-{str(dispatch.get('source_order_id') or '').strip()}",
            daemon=True,
        )
        thread.start()
        if completed.wait(ASYNC_SUBMISSION_ACK_WAIT_SECONDS):
            return {'runner': runner_info, 'session': dict(outcome)}
        return {
            'runner': runner_info,
            'session': {
                'submitted': False,
                'pending': True,
                'session_key': session_key,
                'reason': 'main_control_session_submit_async',
            },
        }
    session_info = qqma_recharge_dispatcher.submit_recharge_dispatch(
        dispatch,
        operator_user_id=operator_user_id,
        runner_info=runner_info,
    )
    return {'runner': runner_info, 'session': session_info}


def dispatch_order(
    order_id: str,
    operator_user_id: str,
    *,
    skip_final_authorization_click: bool = False,
    dry_run: bool = False,
    include_runtime_notice: bool = True,
    flow_mode: str = DEFAULT_RECHARGE_FLOW,
    submit_session_async: bool = False,
) -> dict[str, Any]:
    flow_mode = normalize_recharge_flow_mode(flow_mode)
    if flow_mode == QQMA_INTERVENTION_RECHARGE_FLOW and not qqma_recharge_session_lifecycle.lane_available():
        return {
            'started': False,
            'queued': True,
            'reason': 'fixed_recharge_session_lane_busy',
            'notice': (
                '\n\nQQMA充值队列：前一单固定会话仍在安全清理或人工对账；本单保持队列，未启动 runner。'
                if include_runtime_notice else ''
            ),
        }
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
        flow_mode=flow_mode,
    )
    if dry_run:
        return {
            'started': False,
            'queued': False,
            'dispatch': dispatch,
            'notice': (
                f"\n\nQQMA派发JSON已生成：{dispatch.get('task_id')}\n当前流程线：{_flow_notice_label(flow_mode)}\nrunner 自主完整代充链路未启动：dry_run"
                if include_runtime_notice
                else ''
            ),
        }
    # Do the official fixed-lane absence/reset/revision fence before launching
    # the game runner.  A legacy or ambiguous session therefore leaves this
    # order safely held without changing the desktop state.  The dispatcher
    # calls acquire again and receives the same durable RESERVED lease.
    if flow_mode == QQMA_INTERVENTION_RECHARGE_FLOW:
        lease = qqma_recharge_session_lifecycle.acquire_submission(
            dispatch, operator_user_id=operator_user_id,
        )
        if not lease.get('acquired'):
            return {
                'started': False,
                'queued': True,
                'dispatch': dispatch,
                'reason': str(lease.get('reason') or 'fixed_recharge_session_lane_busy'),
                'session': {
                    'submitted': False,
                    'session_key': qqma_recharge_dispatcher._recharge_session_key_for_order(str(dispatch.get('source_order_id') or '')),
                    'reason': str(lease.get('reason') or 'fixed_recharge_session_lane_busy'),
                },
                'notice': (
                    '\n\nQQMA充值队列：固定会话尚未安全创建或上一轮仍待对账；未启动 runner。'
                    if include_runtime_notice else ''
                ),
            }
    start_result = _dispatch_runner(
        dispatch,
        operator_user_id=operator_user_id,
        flow_mode=flow_mode,
        submit_session_async=submit_session_async,
    )
    runner_info = start_result['runner']
    session_info = start_result['session']
    return {
        'started': bool(runner_info.get('started')),
        'queued': False,
        'dispatch': dispatch,
        'runner': runner_info,
        'session': session_info,
        'flow_mode': flow_mode,
        'notice': (
            _runtime_notice(
                dispatch,
                runner_info,
                flow_mode=flow_mode,
                session_info=session_info,
            )
            if include_runtime_notice
            else ''
        ),
    }


def dispatch_autonomous_full_order(
    order_id: str,
    operator_user_id: str,
    *,
    skip_final_authorization_click: bool = False,
    dry_run: bool = False,
    include_runtime_notice: bool = True,
    submit_session_async: bool = False,
) -> dict[str, Any]:
    return dispatch_order(
        order_id,
        operator_user_id,
        skip_final_authorization_click=skip_final_authorization_click,
        dry_run=dry_run,
        include_runtime_notice=include_runtime_notice,
        flow_mode=AUTONOMOUS_FULL_RECHARGE_FLOW,
        submit_session_async=submit_session_async,
    )


def dispatch_qqma_intervention_order(
    order_id: str,
    operator_user_id: str,
    *,
    skip_final_authorization_click: bool = False,
    dry_run: bool = False,
    include_runtime_notice: bool = True,
    submit_session_async: bool = False,
) -> dict[str, Any]:
    return dispatch_order(
        order_id,
        operator_user_id,
        skip_final_authorization_click=skip_final_authorization_click,
        dry_run=dry_run,
        include_runtime_notice=include_runtime_notice,
        flow_mode=QQMA_INTERVENTION_RECHARGE_FLOW,
        submit_session_async=submit_session_async,
    )


def dispatch_next_queued_order(
    *,
    operator_user_id: str,
    exclude_order_id: str = '',
    include_runtime_notice: bool = False,
    flow_mode: str = DEFAULT_RECHARGE_FLOW,
) -> dict[str, Any]:
    flow_mode = normalize_recharge_flow_mode(flow_mode)
    queued = arsenal_orders.queued_qqma_recharge_orders(exclude_order_id=exclude_order_id)
    if not queued:
        return {'started': False, 'queued': False, 'reason': 'no_queued_qqma_recharge_order'}
    next_order = queued[0]
    return dispatch_order(
        str(next_order.get('order_id') or ''),
        operator_user_id,
        include_runtime_notice=include_runtime_notice,
        flow_mode=flow_mode,
    )
