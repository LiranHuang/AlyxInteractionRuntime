import json
import os
import subprocess
import sys

import pytest

from alyx_interaction_runtime.native_owner.bridge import NativeBridge, NATIVE_IDLE_TIMEOUT_MS
from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec
from alyx_interaction_runtime.native_owner.store import NativeTaskConflict, NativeTaskStore
from alyx_interaction_runtime.native_owner import processes
from plugins.arsenal import arsenal_session_lifecycle as catalog
from plugins.arsenal import qqma_recharge_session_lifecycle as recharge


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    db = tmp_path / 'native.sqlite3'
    monkeypatch.setenv('ALYX_NATIVE_OWNER_DB', str(db))
    for name, value in {'LIFECYCLE_ROOT': tmp_path / 'catalog', 'LEASE_PATH': tmp_path / 'catalog/lease.json',
                        'LOCK_PATH': tmp_path / 'catalog/lock', 'ACTIVE_RUN_PATH': tmp_path / 'active.json'}.items():
        monkeypatch.setattr(catalog, name, value)
    for name, value in {'STATE_DIR': tmp_path / 'recharge', 'STATE_PATH': tmp_path / 'recharge/lane.json',
                        'RUNS_DIR': tmp_path / 'recharge/runs', 'LOCK_PATH': tmp_path / 'recharge/lock'}.items():
        monkeypatch.setattr(recharge, name, value)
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
