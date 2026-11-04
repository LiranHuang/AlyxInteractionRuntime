import sqlite3
from pathlib import Path

import pytest

from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec
from alyx_interaction_runtime.native_owner.invocations import DurableToolInvoker
from alyx_interaction_runtime.native_owner.store import NativeTaskConflict, NativeTaskStore


def _task(task_id="task-1", dispatch_id="dispatch-1"):
    return NativeTaskSpec(
        task_id=task_id,
        task_type="arsenal_catalog_update_dispatch",
        business_id="catalog-20261103",
        dispatch_id=dispatch_id,
        payload={"account": "test"},
    )


def test_store_claim_epoch_fences_stale_owner_and_terminal_receipt_is_idempotent():
    store = NativeTaskStore(sqlite3.connect(":memory:"))
    store.enqueue(_task())
    first = store.claim("worker-a", now_ms=100, lease_ms=50)
    assert first["claim_epoch"] == 1
    second = store.claim("worker-b", now_ms=151, lease_ms=50)
    assert second["claim_epoch"] == 2
    with pytest.raises(NativeTaskConflict):
        store.start("task-1", "worker-a", 1, now_ms=152, lease_ms=50)
    store.start("task-1", "worker-b", 2, now_ms=152, lease_ms=50)
    receipt = store.terminal("task-1", "worker-b", 2, "SUCCEEDED", {"ok": True}, {"logout": True}, now_ms=153)
    assert store.terminal("task-1", "worker-b", 2, "SUCCEEDED", {"ok": True}, {"logout": True}, now_ms=999) == receipt
    with pytest.raises(NativeTaskConflict):
        store.terminal("task-1", "worker-b", 2, "FAILED", {}, {})


def test_store_business_identity_and_payload_are_immutable():
    store = NativeTaskStore(sqlite3.connect(":memory:"))
    store.enqueue(_task())
    store.enqueue(_task())
    with pytest.raises(NativeTaskConflict):
        store.enqueue(_task(task_id="task-2"))
    changed = NativeTaskSpec("task-1", "arsenal_catalog_update_dispatch", "catalog-20261103", "dispatch-1", {"account": "other"})
    with pytest.raises(NativeTaskConflict):
        store.enqueue(changed)


def test_unknown_side_effect_is_held_and_never_reclaimable():
    store = NativeTaskStore(sqlite3.connect(":memory:"))
    store.enqueue(_task())
    claim = store.claim("worker", now_ms=10, lease_ms=20)
    store.start("task-1", "worker", claim["claim_epoch"], now_ms=11, lease_ms=20)
    store.terminal("task-1", "worker", claim["claim_epoch"], "HELD_AMBIGUOUS", {}, {"reason": "click_result_unknown"}, now_ms=12)
    assert store.claim("other", now_ms=100, lease_ms=20) is None


@pytest.mark.parametrize("state", ["HELD_AMBIGUOUS", "CANCELLED"])
def test_operator_release_preserves_history_fences_late_writes_and_unblocks_exact_epoch(tmp_path, state):
    path = tmp_path / "release.sqlite3"
    store = NativeTaskStore.open(str(path))
    store.enqueue(_task(), now_ms=1)
    store.enqueue(_task("task-2", "dispatch-2"), now_ms=2)
    store.claim("worker", now_ms=3, lease_ms=100)
    store.start("task-1", "worker", 1, now_ms=4, lease_ms=100)
    store.begin_tool_invocation("task-1", "worker", 1, "call", "click", {}, invocation_id="inv", now_ms=5)
    if state == "HELD_AMBIGUOUS":
        store.terminal("task-1", "worker", 1, state, {}, {"unknown": True}, now_ms=6)
    else:
        store.db.execute("UPDATE native_tasks SET state='CANCELLED' WHERE task_id='task-1'")
    before_task = dict(store.db.execute("SELECT * FROM native_tasks WHERE task_id='task-1'").fetchone())
    before_inv = dict(store.db.execute("SELECT * FROM native_tool_invocations WHERE invocation_id='inv'").fetchone())
    assert store.claim("other", now_ms=7) is None
    with pytest.raises(NativeTaskConflict, match="epoch_conflict"):
        store.operator_release("task-1", 2, operator="alice", reason="checked", now_ms=8)
    receipt = store.operator_release("task-1", 1, operator="alice", reason="checked", now_ms=8)
    assert receipt["prior_task"] == before_task and receipt["prior_invocations"] == [before_inv]
    assert store.operator_release("task-1", 1, operator="alice", reason="checked", now_ms=9) == receipt
    with pytest.raises(NativeTaskConflict, match="receipt_conflict"):
        store.operator_release("task-1", 1, operator="bob", reason="checked")
    readonly = NativeTaskStore.open_readonly(str(path))
    assert readonly.get_operator_release("task-1", 1) == receipt
    assert readonly.get_operator_release("task-1", 2) is None
    with pytest.raises(sqlite3.OperationalError):
        readonly.db.execute("DELETE FROM native_operator_releases")
    readonly.db.close()
    with pytest.raises(NativeTaskConflict, match="operator_released"):
        store.finish_tool_invocation("inv", "SUCCEEDED", result={}, now_ms=10)
    with pytest.raises(NativeTaskConflict, match="operator_released"):
        store.terminal("task-1", "worker", 1, "SUCCEEDED", {}, {}, now_ms=10)
    assert store.claim("other", now_ms=11)["task_id"] == "task-2"
    assert dict(store.db.execute("SELECT * FROM native_tasks WHERE task_id='task-1'").fetchone()) == before_task
    assert dict(store.db.execute("SELECT * FROM native_tool_invocations WHERE invocation_id='inv'").fetchone()) == before_inv
    store.db.close()


def test_operator_release_rejects_live_and_clean_terminal_and_keeps_other_blockers():
    store = NativeTaskStore(sqlite3.connect(":memory:"))
    store.enqueue(_task())
    with pytest.raises(ValueError, match="operator_and_reason_required"):
        store.operator_release("task-1", 0, operator="", reason="checked")
    with pytest.raises(NativeTaskConflict, match="not_eligible"):
        store.operator_release("task-1", 0, operator="op", reason="checked")
    store.claim("worker", now_ms=1, lease_ms=100)
    store.start("task-1", "worker", 1, now_ms=2, lease_ms=100)
    with pytest.raises(NativeTaskConflict, match="not_eligible"):
        store.operator_release("task-1", 1, operator="op", reason="checked")
    store.terminal("task-1", "worker", 1, "CANCELLED", {}, {}, now_ms=3)
    with pytest.raises(NativeTaskConflict, match="not_eligible"):
        store.operator_release("task-1", 1, operator="op", reason="checked")


def test_operator_release_does_not_unblock_other_held_epoch():
    store = NativeTaskStore(sqlite3.connect(":memory:"))
    store.enqueue(_task())
    store.enqueue(_task("task-2", "dispatch-2"))
    store.enqueue(_task("task-3", "dispatch-3"))
    store.db.execute("UPDATE native_tasks SET state='HELD_AMBIGUOUS', claim_epoch=2 WHERE task_id IN ('task-1','task-2')")
    store.db.commit()
    store.operator_release("task-1", 2, operator="op", reason="verified")
    assert store.claim("worker") is None
    store.operator_release("task-2", 2, operator="op", reason="verified")
    assert store.claim("worker")["task_id"] == "task-3"
    assert store.claim_task("task-1", "other") is None


def test_durable_tool_invocation_replays_success_and_holds_unknown():
    store = NativeTaskStore(sqlite3.connect(":memory:"))
    store.enqueue(_task())
    claim = store.claim("worker", lease_ms=100_000)
    store.start("task-1", "worker", claim["claim_epoch"], lease_ms=100_000)
    invoker = DurableToolInvoker(store, "task-1", "worker", claim["claim_epoch"])
    calls = []
    assert invoker("call-1", "waiting", {"seconds": 1}, lambda: calls.append(1) or {"ok": True}) == {"ok": True}
    assert invoker("call-1", "waiting", {"seconds": 1}, lambda: calls.append(2) or {"ok": False}) == {"ok": True}
    assert calls == [1]
    with pytest.raises(TimeoutError):
        invoker("call-2", "click", {"cell": "R1C1"}, lambda: (_ for _ in ()).throw(TimeoutError("unknown")))
    with pytest.raises(RuntimeError, match="outcome_unknown"):
        invoker("call-2", "click", {"cell": "R1C1"}, lambda: {"ok": True})
    assert len(store.unresolved_tool_invocations("task-1", claim["claim_epoch"])) == 1
    with pytest.raises(NativeTaskConflict, match="unresolved_tool"):
        store.terminal("task-1", "worker", claim["claim_epoch"], "SUCCEEDED", {"ok": True}, {})


def test_durable_tool_call_identity_conflicts_on_changed_arguments():
    store = NativeTaskStore(sqlite3.connect(":memory:"))
    store.enqueue(_task())
    claim = store.claim("worker", lease_ms=100_000)
    store.start("task-1", "worker", claim["claim_epoch"], lease_ms=100_000)
    invoker = DurableToolInvoker(store, "task-1", "worker", claim["claim_epoch"])
    invoker("call-1", "waiting", {"seconds": 1}, lambda: {"ok": True})
    with pytest.raises(NativeTaskConflict, match="identity_conflict"):
        invoker("call-1", "waiting", {"seconds": 2}, lambda: {"ok": True})


def test_dsh_bridge_is_the_only_model_loop_owner() -> None:
    root = Path(__file__).resolve().parents[1]
    package = root / "alyx_interaction_runtime" / "native_owner"
    assert not (package / "worker.py").exists()
    assert not (package / "ollama_model.py").exists()
    assert not (package / "tool_loop.py").exists()
    assert "enqueue_business_dispatch" not in (package / "__init__.py").read_text(encoding="utf-8")


def test_windows_cutover_installs_one_beijing_scheduler_and_retires_legacy_broker() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "scripts" / "install_windows_native_business_runtime.ps1").read_text(encoding="utf-8")

    assert "'Alyx Arsenal Catalog Update'" in source
    assert "'Alyx Windows Runner Broker'" in source
    assert "T15:10:00+08:00" in source
    assert "<Interval>PT5M</Interval><Count>12</Count>" in source
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in source
    assert "Unregister-ScheduledTask" in source
    assert "canonical_owner = 'dsh_host_native_bridge'" in source
