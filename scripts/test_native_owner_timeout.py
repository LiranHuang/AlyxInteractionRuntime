import json
import os
import subprocess
import sys

import pytest

from alyx_interaction_runtime.native_owner.bridge import NativeBridge, NATIVE_IDLE_TIMEOUT_MS
from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec
from alyx_interaction_runtime.native_owner.store import NativeTaskConflict, NativeTaskStore
from alyx_interaction_runtime.native_owner import processes
from plugins.arsenal import arsenal_orders, arsenal_session_lifecycle as catalog, arsenal_steam_balance
from plugins.arsenal import qqma_recharge_session_lifecycle as recharge


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    db = tmp_path / 'native.sqlite3'
    monkeypatch.setenv('ALYX_NATIVE_OWNER_DB', str(db))
    for name, value in {'LIFECYCLE_ROOT': tmp_path / 'catalog', 'LEASE_PATH': tmp_path / 'catalog/lease.json',
                        'LOCK_PATH': tmp_path / 'catalog/lock', 'ACTIVE_RUN_PATH': tmp_path / 'active.json'}.items():
        monkeypatch.setattr(catalog, name, value)
    for name, value in {'STATE_DIR': tmp_path / 'recharge', 'STATE_PATH': tmp_path / 'recharge/lane.json',
                        'RUNS_DIR': tmp_path / 'recharge/runs', 'LOCK_PATH': tmp_path / 'recharge/lock',
                        'EXECUTION_LOCK_PATH': tmp_path / 'recharge/execution.lock'}.items():
        monkeypatch.setattr(recharge, name, value)
    for name, value in {'ARSENAL_DIR': tmp_path, 'ORDERS_PATH': tmp_path / 'orders.json',
                        'AUDIT_PATH': tmp_path / 'audit.jsonl', 'LOCK_PATH': tmp_path / 'orders.lock'}.items():
        monkeypatch.setattr(arsenal_orders, name, value)
    monkeypatch.setattr(recharge.qqma_desktop_lane, 'LOCK_PATH', tmp_path / 'desktop.lock')
    store = NativeTaskStore.open(str(db))
    yield store
    store.db.close()


def running(store, kind):
    store.enqueue(NativeTaskSpec('old-task', kind, 'old-business', 'old-dispatch', {'operator_user_id': 'operator'}))
    claimed = store.claim_task('old-task', 'old-owner', lease_ms=3_600_000)
    store.start('old-task', 'old-owner', claimed['claim_epoch'], lease_ms=3_600_000)
    store.begin_tool_invocation('old-task', 'old-owner', claimed['claim_epoch'], 'call-1', 'action',
                                {'action': 'initialize'}, invocation_id='old-invocation')
    if kind == 'arsenal_catalog_update_dispatch':
        catalog.acquire_run('old-business', artifact_root=catalog.LIFECYCLE_ROOT / 'artifacts', operator_user_id='operator')
        catalog.mark_native_owner_started('old-business', 'old-task')
    else:
        recharge._write({'state': 'RUNNING', 'task_id': 'old-task', 'order_id': 'old-business',
                         'operator_user_id': 'operator', 'session_backend': 'air_mcp'})
    return claimed


@pytest.mark.skipif(os.name != 'nt', reason='Windows process acceptance')
@pytest.mark.parametrize('kind', ['arsenal_catalog_update_dispatch', 'qqma_recharge_dispatch'])
def test_timeout_kills_executor_preserves_unknown_effect_and_unblocks_next(isolated, monkeypatch, kind):
    store = isolated
    claimed = running(store, kind)
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])
    try:
        identity = catalog.bootstrap_process_identity(child.pid)
        store.record_executor('old-invocation', identity)
        real_inventory = processes.inventory
        monkeypatch.setattr(processes, 'inventory', lambda: [x for x in real_inventory() if x['pid'] == child.pid])
        bridge = NativeBridge(store)
        # A healthy task stays live and its child is untouched.
        assert bridge.recover_idle() == {'released': [], 'errors': []}
        assert child.poll() is None
        now = store._now_ms() + NATIVE_IDLE_TIMEOUT_MS + 1000
        result = bridge.recover_idle(now_ms=now)
        assert result == {'released': ['old-task'], 'errors': []}
        assert child.wait(timeout=5) != 0
        assert store.status('old-task')['state'] == 'HELD_AMBIGUOUS'
        release = store.get_operator_release('old-task', claimed['claim_epoch'])
        assert release['prior_invocations'][0]['state'] == 'STARTED'
        assert json.loads(release['quiescence_evidence'])['stopped'][0]['pid'] == child.pid
        with pytest.raises(NativeTaskConflict):
            store.assert_live_claim('old-task', 'old-owner', claimed['claim_epoch'])
        if kind == 'arsenal_catalog_update_dispatch':
            assert catalog.load_lease()['released_at']
            assert catalog.load_record('old-business')['state'] == 'BUSINESS_FAILED'
            assert not catalog.ACTIVE_RUN_PATH.exists()
        else:
            assert recharge.state()['state'] == 'ABANDONED'
        assert bridge.recover_idle(now_ms=now) == {'released': [], 'errors': []}
        store.enqueue(NativeTaskSpec('next-task', kind, 'next-business', 'next-dispatch', {}))
        assert store.claim_task('next-task', 'next-owner')['task_id'] == 'next-task'
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()


def test_quarantine_fences_progress_race_and_failed_cleanup_keeps_lane(isolated, monkeypatch):
    store = isolated
    claim = running(store, 'qqma_recharge_dispatch')
    now = store._now_ms()
    assert store.quarantine_idle('old-task', claim_epoch=claim['claim_epoch'] + 1, cutoff_ms=now + 1000) is None
    assert store.quarantine_idle('old-task', claim_epoch=claim['claim_epoch'], cutoff_ms=now - 1000) is None
    monkeypatch.setattr(processes, 'quiesce', lambda *_: (_ for _ in ()).throw(RuntimeError('termination_failed')))
    result = NativeBridge(store).recover_idle(now_ms=now + NATIVE_IDLE_TIMEOUT_MS + 1000)
    assert result['errors'] and result['released'] == []
    assert not store.get_operator_release('old-task', claim['claim_epoch'])
    store.enqueue(NativeTaskSpec('next-task', 'qqma_recharge_dispatch', 'next-business', 'next-dispatch', {}))
    assert store.claim_task('next-task', 'new-owner') is None


def test_failed_recharge_releases_both_lanes_before_idle_timeout(isolated, monkeypatch):
    store = isolated
    task_id = 'qqma-recharge-old-business'
    store.enqueue(NativeTaskSpec(task_id, 'qqma_recharge_dispatch', 'old-business', 'old-dispatch', {
        'task_type': 'qqma_recharge_dispatch', 'task_id': task_id, 'source_order_id': 'old-business',
        'operator_user_id': 'operator', 'native_initialize': True, 'content': 'initialize',
    }))
    paid_at = '2026-12-06T20:15:49+08:00'
    arsenal_orders._write_json(arsenal_orders.ORDERS_PATH, {'orders': {
        'old-business': {'order_id': 'old-business', 'status': 'processing', 'paid_confirmed_at': paid_at},
        'next-business': {'order_id': 'next-business', 'status': 'paid_confirmed'},
    }})
    bridge = NativeBridge(store)
    opened = bridge.open(task_id)
    epoch = opened['claim_epoch']
    owner = store.status(task_id)['claim_owner']
    store.begin_tool_invocation(task_id, owner, epoch, 'call-1', 'desktop_action',
                                {'action': 'coordinate_click'}, invocation_id='unknown-click')
    store.finish_tool_invocation('unknown-click', 'UNKNOWN', error='lost tool response')
    recharge._write({'state': 'RUNNING', 'task_id': task_id, 'order_id': 'old-business',
                     'submission_run_id': 'retained-request', 'session_backend': 'air_mcp'})
    receipt = bridge.finish(opened['token'], 'FAILED', {'terminal': True, 'action': 'lifecycle_hold'})
    assert receipt['evidence']['unresolved_tool_invocations'] == ['unknown-click']
    store.enqueue(NativeTaskSpec('next-task', 'qqma_recharge_dispatch', 'next-business', 'next-dispatch', {}))

    quiesce = processes.quiesce
    monkeypatch.setattr(processes, 'quiesce', lambda *_: (_ for _ in ()).throw(RuntimeError('unowned_game')))
    assert bridge.recover_idle()['errors']
    assert not recharge.lane_available() and store.claim_task('next-task', 'next-owner') is None
    assert arsenal_orders.get_order('old-business')['status'] == 'processing'

    monkeypatch.setattr(processes, 'inventory', lambda: [])
    monkeypatch.setattr(processes, 'quiesce', quiesce)
    assert bridge.recover_idle() == {'released': [task_id], 'errors': []}
    assert recharge.state()['state'] == 'ABANDONED' and recharge.lane_available()
    release = store.get_operator_release(task_id, epoch)
    assert release['reason'] == 'native_recharge_turn_failed'
    assert release['prior_invocations'][0]['state'] == 'UNKNOWN'
    old = arsenal_orders.get_order('old-business')
    assert old['status'] == 'recharge_manual_review' and old['paid_confirmed_at'] == paid_at
    assert not old.get('completed_at')
    assert store.claim_task('next-task', 'next-owner') is not None
    assert arsenal_orders.claim_qqma_recharge_order('next-business', 'operator')['claimed'] is True

    monkeypatch.setattr(arsenal_steam_balance, 'record_completed_order_debit', lambda *_: {})
    assert arsenal_orders.complete_order('old-business', 'operator')['status'] == 'completed'
    assert recharge.record_operator_logout_evidence('old-business', 'operator')['recorded'] is False
    assert recharge.lane_available()


def test_manual_complete_accepts_paid_login_failure_only(isolated, monkeypatch):
    monkeypatch.setattr(arsenal_steam_balance, 'record_completed_order_debit', lambda *_: {})
    paid_at = '2026-12-06T20:15:49+08:00'
    arsenal_orders._write_json(arsenal_orders.ORDERS_PATH, {'orders': {
        'paid': {'order_id': 'paid', 'status': 'collecting_login_account',
                 'paid_confirmed_at': paid_at, 'credentials_cleared_at': paid_at},
        'unpaid': {'order_id': 'unpaid', 'status': 'collecting_login_account'},
    }})
    order = arsenal_orders.complete_order('paid', 'operator')
    assert order['status'] == 'completed' and order['paid_confirmed_at'] == paid_at
    with pytest.raises(arsenal_orders.ArsenalOrderError, match='order status cannot complete'):
        arsenal_orders.complete_order('unpaid', 'operator')


@pytest.mark.skipif(os.name != 'nt', reason='Windows process acceptance')
def test_pid_birth_mismatch_does_not_kill_new_process():
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])
    try:
        identity = catalog.bootstrap_process_identity(child.pid)
        identity['start_ticks'] = str(int(identity['start_ticks']) - 1)
        processes.terminate(identity)
        assert child.poll() is None
    finally:
        child.kill()
        child.wait()
