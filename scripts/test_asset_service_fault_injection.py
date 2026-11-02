#!/usr/bin/env python3
from __future__ import annotations

import json
import multiprocessing as mp
import os
import tempfile
from pathlib import Path

from plugins.economy.state import asset_service


def _patch_paths(root: Path):
    old = (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
        asset_service.append_ledger,
        asset_service.append_audit,
    )
    asset_service.ASSETS_PATH = root / "assets.json"
    asset_service.LOCK_PATH = root / "assets.lock"
    asset_service.LEGACY_WALLETS_PATH = root / "wallets.json"
    asset_service.LEGACY_WAREHOUSE_PATH = root / "user_warehouse.json"
    asset_service.LEGACY_ORDERS_PATH = root / "orders.json"
    asset_service.append_ledger = lambda row: row
    asset_service.append_audit = lambda event_type, payload: payload
    return old


def _restore_paths(old) -> None:
    (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
        asset_service.append_ledger,
        asset_service.append_audit,
    ) = old


def _seed(path: Path) -> bytes:
    payload = {
        "version": 1,
        "users": {
            "792976187": {
                "wallet": {
                    "user_id": "792976187",
                    "available": 47,
                    "frozen": 0,
                    "lifetime_earned": 47,
                    "lifetime_spent": 0,
                },
                "items": {"viagra": {"count": 1}},
            }
        },
        "orders": {},
        "transactions": [{"tx_id": "before-incident", "user_id": "792976187"}],
        "migrations": {"wallets_v1": "existing"},
    }
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode()
    path.write_bytes(raw)
    return raw


def _expect_asset_error(operation) -> str:
    try:
        operation()
    except asset_service.AssetError as exc:
        return str(exc)
    raise AssertionError("operation must fail closed")


def _scenario_transient_missing(root: Path) -> None:
    path = root / "assets.json"
    original = _seed(path)
    hidden = root / "assets.hidden"
    os.replace(path, hidden)
    try:
        _expect_asset_error(lambda: asset_service.get_items("792976187"))
        assert not path.exists(), "a transiently missing store must not be recreated by a read"
    finally:
        if hidden.exists():
            os.replace(hidden, path)
    assert path.read_bytes() == original


def _scenario_corrupt_json(root: Path) -> None:
    path = root / "assets.json"
    for raw in (
        b'{"users":',
        b'{}\n',
        b'{"version":1,"users":{"u1":{"wallet":{"available":"broken"},"items":{}}},"orders":{},"transactions":[],"migrations":{}}\n',
    ):
        path.write_bytes(raw)
        _expect_asset_error(asset_service.load_unlocked)
        assert path.read_bytes() == raw


def _scenario_read_oserror(root: Path) -> None:
    path = root / "assets.json"
    original = _seed(path)
    old_read_text = Path.read_text

    def failing_read_text(self: Path, *args, **kwargs):
        if self == path:
            raise PermissionError("fault-injected permission error")
        return old_read_text(self, *args, **kwargs)

    Path.read_text = failing_read_text
    try:
        _expect_asset_error(lambda: asset_service.get_wallet("792976187"))
    finally:
        Path.read_text = old_read_text
    assert path.read_bytes() == original


def _scenario_external_stale_replace(root: Path) -> None:
    path = root / "assets.json"
    _seed(path)
    stale = asset_service._empty()
    stale["migrations"]["wallets_v1"] = "stale"
    replacement = root / "stale.json"
    replacement.write_text(json.dumps(stale), encoding="utf-8")
    os.replace(replacement, path)
    before = path.read_bytes()
    asset_service.get_orders()
    assert path.read_bytes() == before, "read APIs must never rewrite externally replaced state"


def _scenario_windows_directory_fsync_is_skipped(root: Path) -> None:
    old_name = asset_service.os.name
    old_open = asset_service.os.open
    asset_service.os.name = "nt"
    asset_service.os.open = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("Windows must not open a directory handle for fsync")
    )
    try:
        asset_service._fsync_parent_directory(root)
    finally:
        asset_service.os.open = old_open
        asset_service.os.name = old_name


def _scenario_replace_error_preserves_original(root: Path) -> None:
    path = root / "assets.json"
    original = _seed(path)
    data = asset_service.load_unlocked()
    data["users"]["792976187"]["wallet"]["available"] = 99
    old_replace = os.replace

    def failing_replace(src, dst):
        if Path(dst) == path:
            raise OSError("fault-injected replace failure")
        return old_replace(src, dst)

    os.replace = failing_replace
    try:
        try:
            asset_service.save_unlocked(data)
        except OSError:
            pass
        else:
            raise AssertionError("replace failure must propagate")
    finally:
        os.replace = old_replace
    assert path.read_bytes() == original
    assert not list(root.glob("assets.*.tmp")), "failed writes must clean temporary files"


def _concurrent_writer(root_text: str, iterations: int) -> None:
    root = Path(root_text)
    old = _patch_paths(root)
    try:
        for _ in range(iterations):
            asset_service.change_merit(
                "792976187",
                available_delta=1,
                lifetime_earned_delta=1,
                reason="fault_injection_concurrency",
                tx_type="test",
            )
    finally:
        _restore_paths(old)


def _scenario_cross_process_atomic_writes(root: Path) -> None:
    _seed(root / "assets.json")
    workers = 4
    iterations = 100
    ctx = mp.get_context("fork")
    processes = [ctx.Process(target=_concurrent_writer, args=(str(root), iterations)) for _ in range(workers)]
    for process in processes:
        process.start()
    for process in processes:
        process.join(30)
        assert process.exitcode == 0, f"concurrent writer failed: exit={process.exitcode}"
    data = json.loads((root / "assets.json").read_text(encoding="utf-8"))
    wallet = data["users"]["792976187"]["wallet"]
    assert wallet["available"] == 47 + workers * iterations
    assert len(data["transactions"]) == 1 + workers * iterations


def main() -> None:
    parent = os.environ.get("ALYX_ASSET_FAULT_ROOT") or None
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="alyx-asset-faults-", dir=parent) as td:
        root = Path(td)
        old = _patch_paths(root)
        try:
            _scenario_transient_missing(root)
            _scenario_corrupt_json(root)
            _scenario_read_oserror(root)
            _scenario_external_stale_replace(root)
            _scenario_windows_directory_fsync_is_skipped(root)
            _scenario_replace_error_preserves_original(root)
            _scenario_cross_process_atomic_writes(root)
        finally:
            _restore_paths(old)
    print("OK: asset fault-injection scenarios fail closed")


if __name__ == "__main__":
    main()
