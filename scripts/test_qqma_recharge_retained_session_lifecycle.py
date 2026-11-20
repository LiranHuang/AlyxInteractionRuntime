from __future__ import annotations

import json
from pathlib import Path

import pytest

from plugins.arsenal import arsenal_orders
from plugins.arsenal import qqma_recharge_session_lifecycle as lifecycle


def _dispatch(task_id: str = "native-task-1", order_id: str = "order-1") -> dict[str, str]:
    return {"task_id": task_id, "source_order_id": order_id}


@pytest.fixture(autouse=True)
def isolated_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app import adapter_runtime
    monkeypatch.setattr(adapter_runtime, 'active_qq_adapter_runtime', lambda: object())
    state = tmp_path / "state"
    monkeypatch.setattr(lifecycle, "STATE_DIR", state)
    monkeypatch.setattr(lifecycle, "STATE_PATH", state / "fixed_lane.json")
    monkeypatch.setattr(lifecycle, "RUNS_DIR", state / "runs")
    monkeypatch.setattr(lifecycle, "LOCK_PATH", state / "fixed_lane.lock")
    monkeypatch.setattr(lifecycle, "EXECUTION_LOCK_PATH", state / "fixed_lane.execution.lock")
    monkeypatch.setattr(lifecycle.qqma_desktop_lane, "LOCK_PATH", state / "desktop_lane.lock")
    monkeypatch.setattr(lifecycle, "_catalog_lane_available", lambda: True)
    monkeypatch.setattr(lifecycle, "_terminal_report_path", lambda dispatch: str(tmp_path / f"{dispatch['task_id']}.json"))
    monkeypatch.setattr(lifecycle, "SESSION_BACKEND", "air_mcp")
    lifecycle.stop_coordinator()
    yield
    lifecycle.stop_coordinator()


def _bind(dispatch: dict[str, str]) -> None:
    assert lifecycle.acquire_submission(dispatch, operator_user_id="operator")["acquired"] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim["ok"] is True
        result = lifecycle.bind_submission(
            dispatch,
            {"submitted": True, "run_id": f"dsh:{dispatch['task_id']}"},
            execution_owned=True,
        )
    assert result["ok"] is True
    assert lifecycle.state()["state"] == "RUNNING"


def test_abort_diagnosis_delivered_once_by_air_after_archive(tmp_path, monkeypatch):
    from alyx_interaction_runtime.app import outbound_service
    from plugins.arsenal import qqma_recharge_login_worker as worker
    dispatch = _dispatch()
    _bind(dispatch)
    terminal = {'status': 'aborted_by_qqma', 'action': 'abort_with_report',
                'notification_owner': 'air_lifecycle', 'report': {'observed': '未找到目标商品'}}
    report = tmp_path / f"{dispatch['task_id']}.json"
    report.write_text(json.dumps({'status': 'aborted_by_qqma', 'task_id': dispatch['task_id'],
        'source_order_id': dispatch['source_order_id'], 'target_product_name': '目标礼包',
        'last_command_result': terminal}), encoding='utf-8')
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda *_: True)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _: {'order_id': 'order-1', 'user_id': '100', 'status': 'processing'})
    monkeypatch.setattr(worker, '_master_user_ids', lambda: ['200', '100'])
    sent = []
    monkeypatch.setattr(outbound_service, 'send_private_reply', lambda uid, text, **kw: sent.append((uid, text)) or {'success': True, 'delivery_status': 'delivered'})
    assert lifecycle.mark_terminal(dispatch, {'intervention_report': report}, terminal)['ok']
    lifecycle._deliver_terminal_notices()
    lifecycle._deliver_terminal_notices()
    assert [uid for uid, _ in sent] == ['100', '200']
    assert all('未找到目标商品' in text and 'processing' in text for _, text in sent)


@pytest.mark.parametrize('legacy', [None, 'failed', 'unknown', 'sent'])
def test_completed_notice_uses_nested_terminal_and_closes_lane_once(tmp_path, monkeypatch, legacy):
    from alyx_interaction_runtime.app import outbound_service
    from plugins.arsenal import qqma_recharge_login_worker as worker
    dispatch = _dispatch()
    _bind(dispatch)
    terminal = {'status': 'purchase_completed', 'order_status': 'completed',
                'notification_owner': 'air_lifecycle'}
    if legacy:
        terminal.pop('notification_owner')
        outcome = {'success': False, 'reason': 'notification_transport_unavailable'} if legacy == 'failed' else {'success': legacy == 'sent', 'delivery_status': legacy}
        terminal.update(master_notifications=[outcome], user_notification=outcome)
    result = {'status': 'purchase_completed', 'auto_terminal_result': terminal}
    report = tmp_path / f"{dispatch['task_id']}.json"
    report.write_text(json.dumps({'status': 'purchase_completed', 'task_id': dispatch['task_id'],
        'source_order_id': dispatch['source_order_id'], 'last_command_result': result}), encoding='utf-8')
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda *_: True)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _: {'order_id': 'order-1', 'user_id': '100', 'status': 'completed'})
    monkeypatch.setattr(worker, '_master_user_ids', lambda: ['200', '100'])
    sent = []
    monkeypatch.setattr(outbound_service, 'send_private_reply', lambda uid, text, **kw: sent.append((uid, text)) or {'success': True, 'message_id': uid})
    assert lifecycle.mark_terminal(dispatch, {'intervention_report': report}, result)['ok']
    assert lifecycle.state()['state'] == 'COMPLETE'
    assert lifecycle.lane_available()
    lifecycle._deliver_terminal_notices(recovery_task_id=dispatch['task_id'])
    lifecycle._deliver_terminal_notices(recovery_task_id=dispatch['task_id'])
    assert len(sent) == (2 if legacy in {None, 'failed'} else 0)
    if sent:
        assert sent[0][0] == '100' and '[[sticker:thanks]]' in sent[0][1]
        assert sent[1][0] == '200' and 'completed' in sent[1][1]
    assert all(json.loads(p.read_text(encoding='utf-8'))['state'] == 'delivered' for p in (lifecycle.RUNS_DIR / 'terminal_notice_receipts').glob('*.json'))


def test_abort_notice_unknown_outcome_is_not_replayed(tmp_path, monkeypatch):
    from alyx_interaction_runtime.app import outbound_service
    from plugins.arsenal import qqma_recharge_login_worker as worker
    dispatch = _dispatch()
    _bind(dispatch)
    terminal = {'status': 'aborted_by_qqma', 'notification_owner': 'air_lifecycle', 'report': {'reason': '缺少目标'}}
    report = tmp_path / f"{dispatch['task_id']}.json"
    report.write_text(json.dumps({'status': 'aborted_by_qqma', 'task_id': dispatch['task_id'],
        'source_order_id': dispatch['source_order_id'], 'last_command_result': terminal}), encoding='utf-8')
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda *_: True)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _: {'order_id': 'order-1', 'user_id': '100', 'status': 'processing'})
    monkeypatch.setattr(worker, '_master_user_ids', lambda: [])
    attempts = []
    def fail(*args, **kwargs):
        attempts.append(1)
        raise TimeoutError()
    monkeypatch.setattr(outbound_service, 'send_private_reply', fail)
    assert lifecycle.mark_terminal(dispatch, {'intervention_report': report}, terminal)['ok']
    lifecycle._deliver_terminal_notices()
    lifecycle._deliver_terminal_notices()
    assert len(attempts) == 1
    assert json.loads(next((lifecycle.RUNS_DIR / 'terminal_notice_receipts').glob('*.json')).read_text(encoding='utf-8'))['state'] == 'failed_or_unknown'


def test_confirmed_failed_notice_is_retried(tmp_path, monkeypatch):
    from alyx_interaction_runtime.app import outbound_service
    from plugins.arsenal import qqma_recharge_login_worker as worker
    dispatch = _dispatch()
    _bind(dispatch)
    terminal = {'status': 'aborted_by_qqma', 'notification_owner': 'air_lifecycle', 'report': {'reason': '未找到商品'}}
    report = tmp_path / f"{dispatch['task_id']}.json"
    report.write_text(json.dumps({'status': 'aborted_by_qqma', 'task_id': dispatch['task_id'], 'source_order_id': dispatch['source_order_id'], 'last_command_result': terminal}), encoding='utf-8')
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda *_: True)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _: {'order_id': 'order-1', 'user_id': '100', 'status': 'processing'})
    monkeypatch.setattr(worker, '_master_user_ids', lambda: [])
    outcomes = iter([{'success': False, 'delivery_status': 'failed'}, {'success': True, 'delivery_status': 'success'}])
    calls = []
    monkeypatch.setattr(outbound_service, 'send_private_reply', lambda *_a, **_k: calls.append(1) or next(outcomes))
    assert lifecycle.mark_terminal(dispatch, {'intervention_report': report}, terminal)['ok']
    lifecycle._deliver_terminal_notices()
    lifecycle._deliver_terminal_notices()
    lifecycle._deliver_terminal_notices()
    assert len(calls) == 2
    assert json.loads(next((lifecycle.RUNS_DIR / 'terminal_notice_receipts').glob('*.json')).read_text(encoding='utf-8'))['state'] == 'delivered'


def test_real_abort_result_reaches_air_notice_and_legacy_archive_is_not_replayed(tmp_path, monkeypatch):
    from alyx_interaction_runtime.app import outbound_service
    from plugins.arsenal import qqma_recharge_login_worker as worker
    dispatch = _dispatch()
    _bind(dispatch)
    order = {'order_id': 'order-1', 'user_id': '100', 'status': 'processing'}
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _: order)
    monkeypatch.setattr(worker, '_logout_completed', lambda *_: True)
    monkeypatch.setattr(worker, '_sanitize_abort_report_for_terminal', lambda _p, report, **_kw: report)
    monkeypatch.setattr(worker, '_master_user_ids', lambda: ['200'])
    sent = []
    monkeypatch.setattr(outbound_service, 'send_private_reply', lambda uid, text, **kw: sent.append((uid, text)) or {'success': True})
    command = {'action': 'abort_with_report', 'reason': '未核实目标商品', 'report': {'observed': '目标不在当前栏目'}}
    result = worker._execute_command(dispatch, {}, command)
    assert result['notification_owner'] == 'air_lifecycle' and not sent
    report = tmp_path / f"{dispatch['task_id']}.json"
    report.write_text(json.dumps({'status': result['status'], 'task_id': dispatch['task_id'],
        'source_order_id': dispatch['source_order_id'], 'last_command_result': result}), encoding='utf-8')
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda *_: True)
    assert lifecycle.mark_terminal(dispatch, {'intervention_report': report}, result)['ok']
    legacy = lifecycle.RUNS_DIR / 'legacy.json'
    legacy.write_text(json.dumps({'task_id': 'legacy', 'order_id': 'old', 'terminal_evidence': {'status': 'aborted_by_qqma'}}), encoding='utf-8')
    lifecycle._deliver_terminal_notices()
    assert len(sent) == 2
    assert all('未核实目标商品' in text and '目标不在当前栏目' in text for _, text in sent)


def test_retained_dsh_session_never_calls_openclaw_session_mutations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    for name in ("reset_session", "describe_session_identity", "delete_session"):
        monkeypatch.setattr(lifecycle.session_cli, name, lambda *_args, _name=name, **_kwargs: calls.append(_name))
    dispatch = _dispatch()
    _bind(dispatch)
    report = tmp_path / f"{dispatch['task_id']}.json"
    report.write_text(json.dumps({
        "status": "authorization_test_completed_no_purchase",
        "task_id": dispatch["task_id"],
        "source_order_id": dispatch["source_order_id"],
    }), encoding="utf-8")
    monkeypatch.setattr(lifecycle, "_verified_logout_and_payment", lambda _paths, _status: True)

    result = lifecycle.mark_terminal(
        dispatch,
        {"intervention_report": report},
        {"status": "authorization_test_completed_no_purchase", "terminal": True},
    )

    assert result["ok"] is True
    assert lifecycle.state()["state"] == "COMPLETE"
    assert lifecycle.lane_available() is True
    assert lifecycle.sweep_once() == {"state": "COMPLETE", "deleted": False, "session_retained": True}
    assert calls == []
    history = lifecycle.RUNS_DIR / f"{dispatch['task_id']}.json"
    assert json.loads(history.read_text(encoding="utf-8"))["submission_run_id"] == f"dsh:{dispatch['task_id']}"


def test_unconfirmed_submit_is_held_without_replay_or_session_mutation(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    for name in ("reset_session", "describe_session_identity", "delete_session"):
        monkeypatch.setattr(lifecycle.session_cli, name, lambda *_args, _name=name, **_kwargs: calls.append(_name))
    dispatch = _dispatch()
    assert lifecycle.acquire_submission(dispatch, operator_user_id="operator")["acquired"] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim["ok"] is True
        result = lifecycle.bind_submission(
            dispatch,
            {"submitted": False, "reason": "transport_timeout"},
            execution_owned=True,
        )

    assert result["ok"] is False
    assert result["reason"] == "submission_not_confirmed"
    assert lifecycle.state()["state"] == "HOLD_SUBMISSION_UNCONFIRMED"
    assert lifecycle.lane_available() is False
    assert calls == []


def test_coordinator_preserves_recent_cross_host_submission(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = _dispatch()
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    assert lifecycle._claim_submission(dispatch)['ok'] is True
    assert lifecycle.sweep_once()['state'] == 'SUBMIT_IN_FLIGHT'
    assert lifecycle.state()['state'] == 'SUBMIT_IN_FLIGHT'
    with lifecycle._lock():
        record = lifecycle._read()
        record['submit_claimed_at'] = '2020-01-01T00:00:00+00:00'
        lifecycle._write(record)
    assert lifecycle.sweep_once()['state'] == 'HOLD_SUBMISSION_UNCONFIRMED'


def test_definitive_submit_rejection_releases_only_after_exact_safe_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = _dispatch()
    assert lifecycle.acquire_submission(dispatch, operator_user_id="operator")["acquired"] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim["ok"] is True
        lifecycle.mark_submission_rejected(dispatch, error="attachment unavailable")

    held = lifecycle.state()
    assert held["state"] == "HOLD_SUBMISSION_REJECTED"
    assert held["submission_run_id"] == ""
    assert lifecycle.lane_available() is False

    report = tmp_path / f"{dispatch['task_id']}.json"
    report.write_text(json.dumps({
        "status": "aborted_by_qqma",
        "task_id": dispatch["task_id"],
        "source_order_id": dispatch["source_order_id"],
    }), encoding="utf-8")
    monkeypatch.setattr(lifecycle, "_verified_logout_and_payment", lambda _paths, _status: True)

    result = lifecycle.mark_terminal(
        dispatch,
        {"intervention_report": report},
        {"status": "aborted_by_qqma", "terminal": True},
    )

    assert result["ok"] is True
    assert lifecycle.state()["state"] == "COMPLETE"
    assert lifecycle.lane_available() is True


def test_legacy_unknown_hold_requires_operator_rejection_evidence_before_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = _dispatch()
    assert lifecycle.acquire_submission(dispatch, operator_user_id="operator")["acquired"] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim["ok"] is True
        lifecycle.mark_submission_unknown(dispatch, error="legacy generic MCP error")

    report = tmp_path / f"{dispatch['task_id']}.json"
    report.write_text(json.dumps({
        "status": "aborted_by_qqma",
        "task_id": dispatch["task_id"],
        "source_order_id": dispatch["source_order_id"],
    }), encoding="utf-8")
    monkeypatch.setattr(lifecycle, "_verified_logout_and_payment", lambda _paths, _status: True)
    paths = {"intervention_report": report}
    result = {"status": "aborted_by_qqma", "terminal": True}

    assert lifecycle.mark_terminal(dispatch, paths, result)["ok"] is False
    reconciled = lifecycle.record_definitive_submission_rejection(
        dispatch,
        operator_evidence="AIR returned image attachment preparation was incomplete before task submit",
    )
    assert reconciled["ok"] is True
    assert lifecycle.mark_terminal(dispatch, paths, result)["ok"] is True
    assert lifecycle.state()["state"] == "COMPLETE"


def test_master_completion_waits_for_model_and_native_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = _dispatch()
    _bind(dispatch)
    monkeypatch.setattr(arsenal_orders, "get_order", lambda _order_id: {
        "status": "completed",
        "order_type": "qqma_recharge",
    })
    delete_calls: list[object] = []
    monkeypatch.setattr(lifecycle.session_cli, "delete_session", lambda *_args, **_kwargs: delete_calls.append(True))

    lifecycle._COORDINATOR_WAKE.clear()
    result = lifecycle.record_operator_logout_evidence(dispatch["source_order_id"], "master")

    assert result["ok"] is True and result["recorded"] is True
    assert result["state"] == "HOLD_TERMINAL_EVIDENCE"
    assert lifecycle._COORDINATOR_WAKE.is_set()
    assert lifecycle.lane_available() is False
    assert delete_calls == []

    from alyx_interaction_runtime.app import air_mcp_client
    monkeypatch.setattr(air_mcp_client, 'call_tool', lambda name, args: (
        {'account_id': 'test'} if name == 'air.runtime_status' else
        {'task': {'task_id': args['task_id'], 'state': 'failed',
                  'failure_reason': 'operator_completed_native_released'}}
    ))
    assert lifecycle.sweep_once()['state'] == 'COMPLETE'
    assert lifecycle.lane_available() is True


def test_master_completion_rechecks_previously_complete_lane(monkeypatch):
    from alyx_interaction_runtime.app import air_mcp_client
    dispatch = _dispatch()
    _bind(dispatch)
    with lifecycle._lock():
        record = lifecycle._read()
        record['state'] = 'COMPLETE'
        lifecycle._write(record)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda *_: {'status': 'completed'})
    state = {'value': 'claimed'}
    monkeypatch.setattr(air_mcp_client, 'call_tool', lambda name, args: (
        {'account_id': 'test'} if name == 'air.runtime_status' else
        {'task': {'task_id': args['task_id'], 'state': state['value']}}
    ))
    lifecycle.record_operator_logout_evidence('order-1', 'master')
    assert lifecycle.sweep_once()['state'] == 'HOLD_TERMINAL_EVIDENCE'
    state['value'] = 'completed'
    assert lifecycle.sweep_once()['state'] == 'COMPLETE'


def test_interrupted_completion_accepts_only_bound_native_release(monkeypatch):
    from alyx_interaction_runtime.app import air_mcp_client
    dispatch = _dispatch('qqma-recharge-order-1', 'order-1')
    _bind(dispatch)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda *_: {'status': 'completed'})
    monkeypatch.setattr(air_mcp_client, 'call_tool', lambda name, args: (
        {'account_id': 'test'} if name == 'air.runtime_status' else
        {'task': {'task_id': args['task_id'], 'state': 'failed', 'failure_reason': 'dsh_turn_aborted'}}
    ))
    lifecycle.record_operator_logout_evidence('order-1', 'master')
    record = lifecycle.state()
    receipt = {'task_id': record['task_id'], 'order_id': record['order_id'],
               'submission_run_id': record['submission_run_id'],
               'request_recorded_at': 'stale', 'claim_epoch': 1, 'released': True}
    lifecycle.RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = lifecycle.RUNS_DIR / f"{record['task_id']}.operator-release.json"
    path.write_text(json.dumps(receipt), encoding='utf-8')
    assert lifecycle.sweep_once()['state'] == 'HOLD_TERMINAL_EVIDENCE'
    receipt['request_recorded_at'] = record['operator_completion_request']['recorded_at']
    path.write_text(json.dumps(receipt), encoding='utf-8')
    assert lifecycle.sweep_once()['state'] == 'COMPLETE'
    assert lifecycle.lane_available()


def test_interrupted_preclaim_completion_accepts_zero_epoch_only_with_preclaim_evidence(monkeypatch):
    from alyx_interaction_runtime.app import air_mcp_client
    dispatch = _dispatch('qqma-recharge-order-1', 'order-1')
    _bind(dispatch)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda *_: {'status': 'completed'})
    monkeypatch.setattr(air_mcp_client, 'call_tool', lambda name, args: (
        {'account_id': 'test'} if name == 'air.runtime_status' else
        {'task': {'task_id': args['task_id'], 'state': 'failed', 'failure_reason': 'dsh_turn_aborted'}}
    ))
    lifecycle.record_operator_logout_evidence('order-1', 'master')
    record = lifecycle.state()
    receipt = {'task_id': record['task_id'], 'order_id': record['order_id'],
               'submission_run_id': record['submission_run_id'],
               'request_recorded_at': record['operator_completion_request']['recorded_at'],
               'claim_epoch': 0, 'released': True}
    lifecycle.RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = lifecycle.RUNS_DIR / f"{record['task_id']}.operator-release.json"
    path.write_text(json.dumps(receipt), encoding='utf-8')
    assert lifecycle.sweep_once()['state'] == 'HOLD_TERMINAL_EVIDENCE'
    receipt['preclaim'] = True
    path.write_text(json.dumps(receipt), encoding='utf-8')
    assert lifecycle.sweep_once()['state'] == 'COMPLETE'


def test_completed_order_cannot_be_reopened_by_stale_login_worker(tmp_path, monkeypatch):
    from plugins.arsenal import qqma_recharge_login_worker as worker
    monkeypatch.setattr(arsenal_orders, 'ORDERS_PATH', tmp_path / 'orders.json')
    monkeypatch.setattr(arsenal_orders, 'LOCK_PATH', tmp_path / 'orders.lock')
    monkeypatch.setattr(arsenal_orders, '_append_audit', lambda *_args, **_kwargs: None)
    order = {'order_id': 'order-1', 'status': 'processing', 'user_id': 'user-1', 'wotb_account': {}}
    arsenal_orders.update_order(order, 'test_created')
    stale = dict(order, status='collecting_login_account')
    arsenal_orders.update_order(dict(order, status='completed', credentials_cleared_at='already-cleared'), 'test_completed')
    assert arsenal_orders.complete_order('order-1', 'master')['status'] == 'completed'
    with pytest.raises(arsenal_orders.ArsenalOrderError, match='cannot be reopened'):
        arsenal_orders.update_order(stale, 'stale_worker')
    monkeypatch.setattr(worker, '_notify_order_user', lambda *_args, **_kwargs: pytest.fail('must not notify'))
    result = worker._return_order_to_credential_collection_after_login_failure(order, {}, {'status': tmp_path / 'status.json'})
    assert result['success'] is False
    assert arsenal_orders.get_order('order-1')['status'] == 'completed'


@pytest.mark.parametrize('task_state,logout,expected', [
    ('completed', True, 'COMPLETE'),
    ('claimed', True, 'HOLD_TERMINAL_EVIDENCE'),
    ('failed', False, 'RUNNING'),
])
def test_sweep_recovers_only_exact_finished_task_with_safe_business_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    task_state: str, logout: bool, expected: str,
) -> None:
    from alyx_interaction_runtime.app import air_mcp_client

    dispatch = _dispatch()
    _bind(dispatch)
    report = tmp_path / f"{dispatch['task_id']}.json"
    report.write_text(json.dumps({
        'status': 'authorization_test_completed_no_purchase',
        'task_id': dispatch['task_id'],
        'source_order_id': dispatch['source_order_id'],
    }), encoding='utf-8')
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda *_args: logout)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda *_args: {})
    monkeypatch.setattr(air_mcp_client, 'call_tool', lambda name, args: (
        {'account_id': 'test'} if name == 'air.runtime_status' else
        {'task': {'task_id': args['task_id'], 'state': task_state}}
    ))

    assert lifecycle.sweep_once()['state'] == expected
    assert lifecycle.lane_available() is (expected == 'COMPLETE')
    if expected == 'COMPLETE':
        assert (lifecycle.RUNS_DIR / f"{dispatch['task_id']}.json").exists()


@pytest.mark.parametrize('task_state,expected', [('failed', 'COMPLETE'), ('claimed', 'HOLD_TERMINAL_EVIDENCE')])
def test_cancelled_order_operator_logout_requires_terminal_air_task(monkeypatch, task_state, expected):
    from alyx_interaction_runtime.app import air_mcp_client

    dispatch = _dispatch()
    _bind(dispatch)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda *_args: {'status': 'cancelled'})
    monkeypatch.setattr(air_mcp_client, 'call_tool', lambda name, args: (
        {'account_id': 'test'} if name == 'air.runtime_status' else
        {'task': {'task_id': args['task_id'], 'state': task_state}}
    ))
    assert lifecycle.record_operator_logout_evidence('order-1', 'master')['recorded'] is False
    result = lifecycle.record_operator_logout_evidence('order-1', 'master', confirmed_logout=True)
    assert result['requires_sweep'] is True
    assert lifecycle.sweep_once()['state'] == expected
    assert lifecycle.lane_available() is (expected == 'COMPLETE')


def test_coordinator_wakes_queue_only_when_lane_is_reusable(monkeypatch: pytest.MonkeyPatch) -> None:
    from plugins.arsenal import qqma_recharge_queue, runtime

    calls = []
    monkeypatch.setattr(arsenal_orders, 'queued_qqma_recharge_orders', lambda: [{'order_id': 'waiting'}])
    monkeypatch.setattr(runtime, '_frontend_recharge_flow_mode', lambda: 'test-flow')
    monkeypatch.setattr(qqma_recharge_queue, 'dispatch_next_queued_order',
                        lambda **kwargs: calls.append(kwargs) or {'started': True})
    dispatch = _dispatch()
    _bind(dispatch)
    lifecycle._dispatch_waiting_order()
    assert calls == []
    with lifecycle._lock():
        record = lifecycle._read()
        record['state'] = 'COMPLETE'
        lifecycle._write(record)
    lifecycle._dispatch_waiting_order()
    assert len(calls) == 1 and calls[0]['flow_mode'] == 'test-flow'


def test_recovery_resolves_report_from_current_artifact_root(tmp_path: Path) -> None:
    dispatch = _dispatch()
    _bind(dispatch)
    report = tmp_path / f"{dispatch['task_id']}.json"
    report.write_text(json.dumps({'task_id': dispatch['task_id']}), encoding='utf-8')
    record = lifecycle.state()
    record['terminal_report_path'] = 'Z:/old-host/unavailable.json'
    assert lifecycle._terminal_report_from_record(record)['task_id'] == dispatch['task_id']


@pytest.mark.skipif(__import__('os').name != 'nt', reason='native Windows recovery only')
@pytest.mark.parametrize('native_hold', [False, True])
@pytest.mark.parametrize('task_state,game,executed,order_exists,expected', [
    ('failed', False, False, False, 'ABANDONED'),
    ('claimed', False, False, False, 'validation_air_task_not_stopped'),
    ('failed', True, False, False, 'validation_desktop_or_runner_still_active'),
    ('failed', False, True, False, 'validation_no_purchase_evidence_missing'),
    ('failed', False, False, True, 'validation_order_exists_in_production_store'),
])
def test_abandon_only_stopped_no_purchase_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, task_state: str,
    game: bool, executed: bool, order_exists: bool, expected: str, native_hold: bool,
) -> None:
    from types import SimpleNamespace
    from alyx_interaction_runtime.app import air_mcp_client
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore
    from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec
    from plugins.arsenal import qqma_recharge_runner
    monkeypatch.setenv('ALYX_NATIVE_OWNER_DB', str(tmp_path / 'native-owner.sqlite3'))
    order_id = 'ARMVALtest'
    dispatch = _dispatch('qqma-recharge-' + order_id, order_id)
    native = NativeTaskStore.open(str(tmp_path / 'native-owner.sqlite3'))
    if native_hold:
        native.enqueue(NativeTaskSpec(dispatch['task_id'], 'qqma_recharge_dispatch', order_id, 'dispatch-id', {}))
        claim = native.claim_task(dispatch['task_id'], 'old-owner', lease_ms=100000)
        native.start(dispatch['task_id'], 'old-owner', claim['claim_epoch'], lease_ms=100000)
        native.terminal(dispatch['task_id'], 'old-owner', claim['claim_epoch'], 'HELD_AMBIGUOUS',
                        {'reason': 'interrupted validation'}, {'source': 'test'})
    native.db.close()
    _bind(dispatch)
    paths = {'dispatch': tmp_path / 'dispatch.json', 'event': tmp_path / 'test_runner_event.json'}
    paths['dispatch'].write_text(json.dumps({
        'task_id': dispatch['task_id'], 'source_order_id': order_id,
        'credential_resolution': {'owner': 'validation_runtime_encrypted'},
        'final_purchase_execution': {'authorized_by': 'validation_skip_final_authorize', 'skip_click_execution': True},
    }), encoding='utf-8')
    (tmp_path / 'test_payment_authorization_marker.json').write_text(json.dumps({
        'source_order_id': order_id, 'skip_click_execution': True, 'executed': executed,
    }), encoding='utf-8')
    monkeypatch.setattr(qqma_recharge_runner, 'artifact_paths', lambda _: paths)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _: {'status': 'pending_pay'} if order_exists else None)
    monkeypatch.setattr(air_mcp_client, 'call_tool', lambda name, args: (
        {'account_id': 'test'} if name == 'air.runtime_status' else
        {'task': {'task_id': args['task_id'], 'state': task_state}}
    ))
    monkeypatch.setattr(lifecycle.subprocess, 'run', lambda *a, **kw: SimpleNamespace(
        stdout=json.dumps([{'ProcessId': 77777, 'Name': 'wotblitz.exe'}]) if game else ''
    ))
    result = lifecycle.abandon_interrupted_validation(task_id=dispatch['task_id'], operator_user_id='master')
    assert (result.get('state') == expected if expected == 'ABANDONED' else result.get('reason') == expected), result
    assert lifecycle.lane_available() is (expected == 'ABANDONED')
    if native_hold:
        native = NativeTaskStore.open_readonly(str(tmp_path / 'native-owner.sqlite3'))
        assert bool(native.get_operator_release(dispatch['task_id'], 1)) is (expected == 'ABANDONED')
        native.db.close()


@pytest.mark.skipif(__import__('os').name != 'nt', reason='native Windows recovery only')
@pytest.mark.parametrize('task_state,active,expected', [
    ('failed', False, 'ABANDONED'),
    ('claimed', False, 'validation_air_task_identity_or_state_mismatch'),
    ('failed', True, 'validation_desktop_or_runner_still_active'),
])
def test_abandon_cancelled_validation_only_before_native_claim(tmp_path, monkeypatch, task_state, active, expected):
    from types import SimpleNamespace
    from alyx_interaction_runtime.app import air_mcp_client
    from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore
    from plugins.arsenal import qqma_recharge_dispatcher, qqma_recharge_runner
    order_id = 'ARMVALtest'
    dispatch = _dispatch('qqma-recharge-' + order_id, order_id)
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    with lifecycle._lock():
        record = lifecycle._read()
        record.update(state='HOLD_SUBMISSION_UNCONFIRMED')
        lifecycle._write(record)
    p = tmp_path / 'dispatch.json'
    p.write_text(json.dumps({**dispatch, 'final_purchase_execution': {'skip_click_execution': True}}), encoding='utf8')
    monkeypatch.setattr(qqma_recharge_runner, 'artifact_paths', lambda _: {'dispatch': p})
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _: {'order_id': order_id, 'status': 'cancelled'})
    monkeypatch.setattr(air_mcp_client, 'call_tool', lambda name, args: {'account_id': 'test'} if name == 'air.runtime_status' else {
        'task': {'task_id': args['task_id'], 'state': task_state, 'session_id': qqma_recharge_dispatcher._recharge_session_key_for_order(order_id)}})
    monkeypatch.setattr(lifecycle.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout='[{"ProcessId":77777}]' if active else ''))
    db = tmp_path / 'native.sqlite3'
    monkeypatch.setenv('ALYX_NATIVE_OWNER_DB', str(db))
    native = NativeTaskStore.open(str(db))
    native.enqueue(NativeTaskSpec(dispatch['task_id'], 'qqma_recharge_dispatch', order_id, 'dispatch-id', {}))
    native.db.close()
    result = lifecycle.abandon_unclaimed_validation(task_id=dispatch['task_id'], air_task_id='air-test', operator_user_id='master')
    assert (result.get('state') == expected if expected == 'ABANDONED' else result.get('reason') == expected), result
    assert lifecycle.lane_available() is (expected == 'ABANDONED')


@pytest.mark.skipif(__import__('os').name != 'nt', reason='native Windows recovery only')
@pytest.mark.parametrize('lease_state', ['RUNNING', 'HOLD_TERMINAL_EVIDENCE'])
def test_abandon_bound_failed_validation_before_native_owner_created(tmp_path, monkeypatch, lease_state):
    from types import SimpleNamespace
    from alyx_interaction_runtime.app import air_mcp_client
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore
    from plugins.arsenal import qqma_recharge_dispatcher, qqma_recharge_runner
    order_id = 'ARMVALtest'
    dispatch = _dispatch('qqma-recharge-' + order_id, order_id)
    _bind(dispatch)
    with lifecycle._lock():
        record = lifecycle._read()
        record['state'] = lease_state
        lifecycle._write(record)
    run_id = 'dsh:' + dispatch['task_id']
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _: {'order_id': order_id, 'status': 'cancelled'})
    monkeypatch.setattr(arsenal_orders, '_existing_qqma_recharge_dispatch', lambda _: {
        **dispatch, 'final_purchase_execution': {'skip_click_execution': True}})
    monkeypatch.setattr(qqma_recharge_runner, 'artifact_paths', lambda _: {'dispatch': tmp_path / 'missing.json'})
    monkeypatch.setattr(air_mcp_client, 'call_tool', lambda name, args: {'account_id': 'test'} if name == 'air.runtime_status' else {
        'task': {'task_id': args['task_id'], 'state': 'failed', 'session_id': qqma_recharge_dispatcher._recharge_session_key_for_order(order_id)}})
    monkeypatch.setattr(lifecycle.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout=''))
    db = tmp_path / 'native.sqlite3'
    monkeypatch.setenv('ALYX_NATIVE_OWNER_DB', str(db))
    native = NativeTaskStore.open(str(db)); native.db.close()
    result = lifecycle.abandon_unclaimed_validation(task_id=dispatch['task_id'], air_task_id=run_id, operator_user_id='master')
    assert result.get('state') == 'ABANDONED', result
    assert lifecycle.lane_available()
