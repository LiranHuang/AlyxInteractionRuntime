#!/usr/bin/env python3
from __future__ import annotations

from copy import deepcopy

from scripts.recover_item_inventories_from_ledger import RECOVERY_ID, build_targets, prepare_recovery


def row(uid: str, tx_id: str, *, adds=None, removes=None, row_type="item_change"):
    return {
        "tx_id": tx_id,
        "user_id": uid,
        "type": row_type,
        "item_adds": adds or {},
        "item_removes": removes or {},
    }


def main() -> None:
    rows = [
        row("123456789", "consume-legacy", removes={"niuniu:guard": 2}),
        row("123456789", "gain", adds={"niuniu:guard": 5, "palou:ball:normal": 2}),
        row("123456789", "consume", removes={"niuniu:guard": 1, "palou:ball:normal": 1}),
        row("u-test", "test", adds={"niuniu:guard": 99}),
        row("10001", "short", adds={"niuniu:guard": 99}),
        row("123456789", "old-recovery", adds={"niuniu:guard": 50}, row_type="item_inventory_recovery"),
    ]
    targets, evidence = build_targets(rows)
    assert targets == {"123456789": {"niuniu:guard": 3, "palou:ball:normal": 1}}, targets
    assert evidence["minimum_opening_units"] == 2
    assert evidence["cap_hits"] == 1 and evidence["cap_removed_units"] == 1

    assets = {
        "version": 1,
        "users": {
            "123456789": {
                "wallet": {"available": 47, "frozen": 0},
                "items": {"niuniu:guard": {"count": 1, "name": "old"}},
                "created_at": "old",
                "updated_at": "old",
            }
        },
        "orders": {"keep": {"order_id": "keep"}},
        "transactions": [],
        "migrations": {},
    }
    restored, txs, applied = prepare_recovery(
        deepcopy(assets),
        targets,
        "2026-09-11T10:00:00+08:00",
        label_fn=lambda iid: f"label:{iid}",
        category_fn=lambda iid: f"category:{iid}",
    )
    assert restored["users"]["123456789"]["items"]["niuniu:guard"]["count"] == 3
    assert restored["users"]["123456789"]["items"]["palou:ball:normal"]["count"] == 1
    assert restored["users"]["123456789"]["wallet"] == assets["users"]["123456789"]["wallet"]
    assert restored["orders"] == assets["orders"]
    assert applied["changed_users"] == 1 and applied["added_units"] == 3
    assert len(txs) == 1 and txs[0]["item_adds"] == {"niuniu:guard": 2, "palou:ball:normal": 1}
    assert restored["migrations"][RECOVERY_ID]

    try:
        prepare_recovery(restored, targets, "2026-09-11T10:01:00+08:00", label_fn=str, category_fn=lambda _: "test")
    except RuntimeError as exc:
        assert "already applied" in str(exc)
    else:
        raise AssertionError("recovery must be idempotence-guarded")

    reducing = deepcopy(assets)
    reducing["users"]["123456789"]["items"]["niuniu:guard"]["count"] = 4
    try:
        prepare_recovery(reducing, targets, "2026-09-11T10:02:00+08:00", label_fn=str, category_fn=lambda _: "test")
    except RuntimeError as exc:
        assert "would remove current items" in str(exc)
    else:
        raise AssertionError("recovery must never remove live inventory")

    print("OK: item recovery replays ledger, proves opening stock, caps niuniu, and preserves live state")


if __name__ == "__main__":
    main()
