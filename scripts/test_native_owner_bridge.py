import sqlite3

import pytest

from alyx_interaction_runtime.native_owner import bridge as bridge_module
from alyx_interaction_runtime.native_owner import desktop as desktop_module
from alyx_interaction_runtime.native_owner.bridge import NativeBridge
from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec
from alyx_interaction_runtime.native_owner.store import NativeTaskConflict, NativeTaskStore


def _store(*task_ids: str) -> NativeTaskStore:
    store = NativeTaskStore(sqlite3.connect(":memory:"))
    for task_id in task_ids:
        store.enqueue(NativeTaskSpec(
            task_id=task_id,
            task_type="arsenal_catalog_update_dispatch",
            business_id=task_id,
            dispatch_id=task_id,
            payload={
                "task_type": "arsenal_catalog_update_dispatch",
                "run_id": task_id,
                "content": "execute commands only",
                "source_facts": [{"path": __file__}],
            },
        ))
    return store


def test_windows_launcher_refuses_existing_artifact_root(tmp_path, monkeypatch):
    from scripts import arsenal_catalog_update_scan as launcher
    root = tmp_path / 'existing'
    root.mkdir()
    evidence = root / 'evidence.txt'
    evidence.write_text('preserve', encoding='utf-8')
    monkeypatch.setattr(launcher.sys, 'argv', ['launcher', '--run-id', 'existing'])
    monkeypatch.setenv('ALYX_WINDOWS_RUNTIME_ROOT', str(tmp_path))
    monkeypatch.setattr(launcher.runner, 'resolve_catalog_update_credentials', lambda: ('account', 'password'))
    monkeypatch.setattr(launcher.runner, 'active_run_id', lambda: '')
    monkeypatch.setattr(launcher.runner, 'artifact_paths', lambda _run_id: {'task_root': root, 'dispatch': root / 'dispatch.json'})
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'acquire_run', lambda *_args, **_kwargs: pytest.fail('must not acquire'))
    monkeypatch.setattr(launcher, '_post', lambda *_args, **_kwargs: pytest.fail('must not contact DSH'))
    with pytest.raises(FileExistsError):
        launcher.main()
    assert evidence.read_text(encoding='utf-8') == 'preserve'


def test_windows_launcher_retains_lease_after_ambiguous_post(tmp_path, monkeypatch):
    from scripts import arsenal_catalog_update_scan as launcher
    root = tmp_path / 'new'
    monkeypatch.setattr(launcher.sys, 'argv', ['launcher', '--run-id', 'new'])
    monkeypatch.setenv('ALYX_WINDOWS_RUNTIME_ROOT', str(tmp_path))
    monkeypatch.setattr(launcher.runner, 'resolve_catalog_update_credentials', lambda: ('account', 'password'))
    monkeypatch.setattr(launcher.runner, 'active_run_id', lambda: '')
    monkeypatch.setattr(launcher.runner, 'artifact_paths', lambda _run_id: {'task_root': root, 'dispatch': root / 'dispatch.json'})
    monkeypatch.setattr(launcher.runner, '_write_runtime_credentials', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(launcher.runner, 'set_active_run', lambda *_args: None)
    monkeypatch.setattr(launcher.runner, 'dispatch_message', lambda *_args: ('scan', None))
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'acquire_run', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'load_record', lambda *_args: {'state': 'TURN_RUNNING'})
    pending = []
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'mark_native_submission_pending', lambda run, session: pending.append((run, session)))
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'release_unsubmitted', lambda *_args, **_kwargs: pytest.fail('ambiguous submission released'))
    monkeypatch.setattr(launcher, '_token', lambda *_args: 'test-token')
    monkeypatch.setattr(launcher, '_post', lambda *_args: (_ for _ in ()).throw(TimeoutError('lost response')))
    with pytest.raises(TimeoutError, match='lost response'):
        launcher.main()
    assert (root / 'dispatch.json').exists()
    assert pending[0][0] == 'new' and pending[0][1].startswith('arsenal-')


def test_claim_task_claims_exact_task_without_consuming_earlier_queue_item():
    store = _store("first", "target")
    claim = store.claim_task("target", "owner", now_ms=100, lease_ms=100)
    assert claim["task_id"] == "target"
    assert store.status("first")["state"] == "QUEUED"
    assert store.claim_task("missing", "owner", now_ms=100, lease_ms=100) is None


def test_desktop_lane_blocks_other_task_while_running_or_ambiguous():
    store = _store('first', 'target')
    first = store.claim_task('first', 'owner', now_ms=100, lease_ms=20)
    store.start('first', 'owner', first['claim_epoch'], now_ms=101, lease_ms=20)
    assert store.claim_task('target', 'other', now_ms=102, lease_ms=20) is None
    assert store.claim_task('target', 'other', now_ms=122, lease_ms=20) is None
    assert store.status('first')['state'] == 'HELD_AMBIGUOUS'
    assert store.status('target')['state'] == 'QUEUED'


def test_preexisting_multiple_leases_cannot_start_in_parallel():
    store = _store('first', 'target')
    first = store.claim_task('first', 'owner', now_ms=100, lease_ms=100)
    store.db.execute("UPDATE native_tasks SET state='LEASED', claim_owner='other', claim_epoch=1, lease_expires_at_ms=200 WHERE task_id='target'")
    store.db.commit()
    with pytest.raises(NativeTaskConflict, match='lane_occupied'):
        store.start('first', 'owner', first['claim_epoch'], now_ms=101, lease_ms=100)
    assert store.status('first')['state'] == 'LEASED'


def test_desktop_lane_blocks_inconsistent_terminal_row():
    store = _store('first', 'target')
    store.claim_task('first', 'owner', now_ms=100, lease_ms=20)
    store.db.execute("UPDATE native_tasks SET state='CANCELLED' WHERE task_id='first'")
    store.db.commit()
    assert store.claim_task('target', 'other', now_ms=121, lease_ms=20) is None
    assert store.status('target')['state'] == 'QUEUED'


def test_bridge_open_can_atomically_intake_and_claim_exact_task():
    store = _store()
    bridge = NativeBridge(store, lease_ms=100_000)
    payload = {
        "task_type": "arsenal_catalog_update_dispatch",
        "run_id": "task-1",
        "content": "execute commands only",
        "source_facts": [{"path": __file__}],
    }
    opened = bridge.open("task-1", {
        "task_id": "task-1",
        "task_type": "arsenal_catalog_update_dispatch",
        "business_id": "task-1",
        "dispatch_id": "dispatch-1",
        "payload": payload,
    })
    assert opened["task_id"] == "task-1"
    assert opened["payload"] == payload
    assert store.status("task-1")["state"] == "RUNNING"


def test_bridge_setup_failure_does_not_enter_running(monkeypatch):
    from plugins.arsenal import arsenal_session_lifecycle
    store = _store('task-1')
    store.db.execute("UPDATE native_tasks SET payload_json=json_set(payload_json, '$._catalog_lifecycle_managed', json('true')) WHERE task_id='task-1'")
    store.db.commit()
    bridge = NativeBridge(store, lease_ms=100_000)
    monkeypatch.setattr(arsenal_session_lifecycle, 'mark_native_owner_started', lambda *_args: (_ for _ in ()).throw(RuntimeError('setup failed')))
    with pytest.raises(RuntimeError, match='setup failed'):
        bridge.open('task-1')
    assert store.status('task-1')['state'] == 'LEASED'
    assert store.db.execute('select count(*) from native_tool_invocations').fetchone()[0] == 0


def test_bridge_token_binds_internal_owner_task_and_epoch(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    assert opened["token"]
    assert "owner" not in opened
    assert store.status("task-1")["claim_owner"].startswith("native-bridge:")
    assert store.db.execute("SELECT token_sha256 FROM native_bridge_sessions").fetchone()[0] != opened["token"]
    assert bridge.status(token=opened["token"])["task_id"] == "task-1"
    with pytest.raises(NativeTaskConflict, match="token_invalid"):
        bridge.status(token=opened["token"] + "tampered")
    store.db.execute("UPDATE native_tasks SET claim_epoch=claim_epoch+1 WHERE task_id='task-1'")
    store.db.commit()
    with pytest.raises(NativeTaskConflict, match="stale_or_invalid"):
        bridge.status(token=opened["token"])


def test_bridge_schema_validation_precedes_handler_and_durable_success_replays(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    calls = []
    monkeypatch.setitem(bridge_module._HANDLERS, "arsenal_catalog_update_dispatch", lambda args: calls.append(dict(args)) or {"ok": True, "terminal": False})
    with pytest.raises(ValueError, match="schema_invalid"):
        bridge.action(opened["token"], "bad", {"action": "waiting", "reason": "observe", "extra": True})
    assert calls == []
    arguments = {"action": "waiting", "page_type": "shop_page", "reason": "observe"}
    assert bridge.action(opened["token"], "same-id", arguments) == {"ok": True, "terminal": False}
    assert bridge.action(opened["token"], "same-id", arguments) == {"ok": True, "terminal": False}
    assert calls == [arguments]


def test_bridge_accepts_fresh_catalog_initialize_without_page_evidence(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    arguments = {"action": "initialize", "reason": "initialize this fresh catalog run"}
    calls = []
    monkeypatch.setitem(
        bridge_module._HANDLERS,
        "arsenal_catalog_update_dispatch",
        lambda args: calls.append(dict(args)) or {"ok": True, "status": "initialized", "terminal": False},
    )
    assert bridge.action(opened["token"], "initialize", arguments)["status"] == "initialized"
    assert calls == [arguments]


def test_recharge_native_binds_exact_claimed_order_without_global_guess(monkeypatch):
    seen = []
    monkeypatch.setattr(desktop_module, 'run_recharge_tool_action', lambda action, payload: seen.append((action, payload)) or {'ok': True})
    with pytest.raises(RuntimeError, match='identity_mismatch'):
        desktop_module.run_recharge_native_action({'action': 'waiting', 'reason': 'observe'})
    assert seen == []
    result = desktop_module.run_recharge_native_action({
        'action': 'waiting', 'page_type': 'shop_page', 'reason': 'observe',
        '_native_task_id': 'qqma-recharge-order-a', '_native_business_id': 'order-a', '_native_order_id': 'order-a', '_native_operator_id': 'operator-a',
    })
    assert result['ok'] is True
    assert seen[0][1]['task_id'] == 'qqma-recharge-order-a'
    assert seen[0][1]['source_order_id'] == 'order-a'
    assert seen[0][1]['operator_user_id'] == 'operator-a'
    with pytest.raises(RuntimeError, match='identity_mismatch'):
        desktop_module.run_recharge_native_action({'action': 'waiting', '_native_task_id': 'task-a', '_native_business_id': 'order-b', '_native_order_id': 'order-a'})
    assert len(seen) == 1


def test_catalog_native_rejects_wrong_active_run_before_desktop_effect(monkeypatch):
    monkeypatch.setattr(desktop_module, "active_run_id", lambda: "other-run")
    touched = []
    monkeypatch.setattr(desktop_module, "_credentials_for_run", lambda _run_id: touched.append(True))
    with pytest.raises(RuntimeError, match="catalog_active_run_mismatch"):
        desktop_module.run_catalog_native_action({
            "action": "initialize", "reason": "start", "_native_task_id": "task-1",
            "_native_business_id": "task-1", "_native_run_id": "task-1",
        })
    assert touched == []


def test_catalog_native_requires_initialize_before_desktop_effect(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop_module, "active_run_id", lambda: "task-1")
    monkeypatch.setattr(desktop_module, "artifact_paths", lambda _run_id: {
        "page_fact": tmp_path / "page_fact.json",
    })
    touched = []
    monkeypatch.setattr(desktop_module, "_credentials_for_run", lambda _run_id: touched.append(True))
    with pytest.raises(RuntimeError, match="catalog_initialize_required"):
        desktop_module.run_catalog_native_action({
            "action": "waiting", "page_type": "shop_page", "reason": "observe",
            "_native_task_id": "task-1", "_native_business_id": "task-1", "_native_run_id": "task-1",
        })
    assert touched == []


def test_catalog_initialize_reuses_committed_page_without_login(monkeypatch, tmp_path):
    page_fact = tmp_path / "page_fact.json"
    page_fact.write_text('{"page_type":"shop_page"}', encoding="utf-8")
    monkeypatch.setattr(desktop_module, "active_run_id", lambda: "task-1")
    monkeypatch.setattr(desktop_module, "artifact_paths", lambda _run_id: {"page_fact": page_fact})
    touched = []
    monkeypatch.setattr(desktop_module, "_credentials_for_run", lambda _run_id: touched.append("credentials"))
    monkeypatch.setattr(desktop_module, "_run_windows_login", lambda **_kwargs: touched.append("login"))
    monkeypatch.setattr(desktop_module, "bridge_for_capture", lambda capture, **_kwargs: {"page_type": capture["page_type"]})
    result = desktop_module.run_catalog_native_action({
        "action": "initialize", "reason": "resume", "_native_task_id": "task-1",
        "_native_business_id": "task-1", "_native_run_id": "task-1",
    })
    assert result["status"] == "initialized"
    assert result["_openclaw_tool_result_bridge"]["page_type"] == "shop_page"
    assert touched == []


def test_failure_and_cancellation_hold_desktop_even_without_unresolved_action():
    for state in ('FAILED', 'CANCELLED'):
        store = _store('task-1')
        bridge = NativeBridge(store, lease_ms=100_000)
        opened = bridge.open('task-1')
        receipt = bridge.finish(opened['token'], state, {'reason': 'no logout proof'})
        assert receipt['terminal_state'] == 'HELD_AMBIGUOUS'
        assert store.claim('other', lease_ms=100_000) is None


def test_distinct_actions_and_terminal_cannot_overtake_inflight_action(tmp_path):
    path = str(tmp_path / 'lane.sqlite3')
    first = NativeTaskStore.open(path)
    second = NativeTaskStore.open(path)
    try:
        first.enqueue(NativeTaskSpec('task-1', 'arsenal_catalog_update_dispatch', 'task-1', 'task-1', {'run_id': 'task-1'}))
        first.claim_task('task-1', 'owner', now_ms=100, lease_ms=100)
        first.start('task-1', 'owner', 1, now_ms=101, lease_ms=100)
        first.begin_tool_invocation('task-1', 'owner', 1, 'call-a', 'desktop_action', {}, invocation_id='a', now_ms=102)
        with pytest.raises(NativeTaskConflict, match='action_unresolved'):
            second.begin_tool_invocation('task-1', 'owner', 1, 'call-b', 'desktop_action', {}, invocation_id='b', now_ms=103)
        for state in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
            with pytest.raises(NativeTaskConflict, match='unresolved_tool'):
                second.terminal('task-1', 'owner', 1, state, {}, {}, now_ms=104)
        assert second.status('task-1')['state'] == 'RUNNING'
    finally:
        first.db.close()
        second.db.close()


def test_bridge_unknown_effect_is_not_replayed_and_finish_is_held(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    arguments = {"action": "waiting", "page_type": "shop_page", "reason": "observe"}
    monkeypatch.setitem(bridge_module._HANDLERS, "arsenal_catalog_update_dispatch", lambda _args: (_ for _ in ()).throw(TimeoutError("uncertain")))
    with pytest.raises(TimeoutError):
        bridge.action(opened["token"], "uncertain-id", arguments)
    monkeypatch.setitem(bridge_module._HANDLERS, "arsenal_catalog_update_dispatch", lambda _args: {"ok": True})
    with pytest.raises(RuntimeError, match="outcome_unknown"):
        bridge.action(opened["token"], "uncertain-id", arguments)
    receipt = bridge.finish(opened["token"], "FAILED", {"reason": "effect uncertain"})
    assert receipt["terminal_state"] == "HELD_AMBIGUOUS"
    assert receipt["evidence"]["unresolved_tool_invocations"]
    assert store.claim("other", lease_ms=100_000) is None


def test_terminal_rejects_newer_action_after_evidence_snapshot(tmp_path):
    store = NativeTaskStore.open(str(tmp_path / 'race.sqlite3'))
    try:
        store.enqueue(NativeTaskSpec('task-1', 'arsenal_catalog_update_dispatch', 'task-1', 'task-1', {}))
        store.claim_task('task-1', 'owner', now_ms=100, lease_ms=100)
        store.start('task-1', 'owner', 1, now_ms=101, lease_ms=100)
        for call, invocation in [('first', 'z'), ('second', 'a')]:
            store.begin_tool_invocation('task-1', 'owner', 1, call, 'desktop_action', {}, invocation_id=invocation, now_ms=102)
            store.finish_tool_invocation(invocation, 'SUCCEEDED', result={'ok': True}, now_ms=102)
        with pytest.raises(NativeTaskConflict, match='terminal_invocation_changed'):
            store.terminal('task-1', 'owner', 1, 'SUCCEEDED', {}, {}, now_ms=103, expected_terminal_invocation_id='z')
        assert store.status('task-1')['state'] == 'RUNNING'
        assert store.terminal('task-1', 'owner', 1, 'SUCCEEDED', {}, {}, now_ms=103, expected_terminal_invocation_id='a')['terminal_state'] == 'SUCCEEDED'
    finally:
        store.db.close()


def test_bridge_success_uses_canonical_terminal_evidence(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    terminal = {"ok": True, "terminal": True, "action": "logout_account"}
    monkeypatch.setitem(bridge_module._HANDLERS, "arsenal_catalog_update_dispatch", lambda _args: terminal)
    monkeypatch.setattr(bridge_module, "terminal_evidence", lambda task_type, task_id, result: {"verified": task_type, "task_id": task_id, "same": result == terminal})
    arguments = {"action": "logout_account", "page_type": "shop_page", "reason": "complete"}
    assert bridge.action(opened["token"], "logout", arguments) == terminal
    receipt = bridge.finish(opened["token"], "SUCCEEDED", {"content": "done"})
    assert receipt["terminal_state"] == "SUCCEEDED"
    assert receipt["evidence"]["terminal_result"] == terminal
    assert receipt["evidence"]["release"]["same"] is True
