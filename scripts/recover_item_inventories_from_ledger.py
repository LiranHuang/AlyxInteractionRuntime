#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import tempfile
import uuid
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

RECOVERY_ID = "item_inventory_ledger_recovery_20260911"
NIUNIU_ITEM_CAP = 3


def is_real_qq_user(user_id: str) -> bool:
    return user_id.isdigit() and len(user_id) >= 6


def load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"expected object: {path}")
    return data


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"invalid JSONL at {path}:{line_no}") from exc
        if not isinstance(row, dict):
            raise RuntimeError(f"invalid JSONL row at {path}:{line_no}")
        tx_id = str(row.get("tx_id") or "")
        if tx_id and tx_id in seen:
            raise RuntimeError(f"duplicate tx_id: {tx_id}")
        if tx_id:
            seen.add(tx_id)
        rows.append(row)
    return rows


def build_targets(rows: list[dict[str, Any]]) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    running: dict[str, Counter[str]] = defaultdict(Counter)
    minimum: dict[str, Counter[str]] = defaultdict(Counter)
    item_events = 0
    for row in rows:
        if str(row.get("type") or "") == "item_inventory_recovery":
            continue
        uid = str(row.get("user_id") or "").strip()
        if not is_real_qq_user(uid):
            continue
        adds = row.get("item_adds") or {}
        removes = row.get("item_removes") or {}
        if not isinstance(adds, dict) or not isinstance(removes, dict):
            raise RuntimeError(f"invalid item delta row: {row.get('tx_id')}")
        if not adds and not removes:
            continue
        item_events += 1
        for item_id in set(adds) | set(removes):
            iid = str(item_id or "").strip()
            if not iid:
                raise RuntimeError(f"empty item id: {row.get('tx_id')}")
            try:
                delta = int(adds.get(item_id, 0) or 0) - int(removes.get(item_id, 0) or 0)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(f"invalid item count: {row.get('tx_id')}:{iid}") from exc
            running[uid][iid] += delta
            minimum[uid][iid] = min(minimum[uid][iid], running[uid][iid])

    targets: dict[str, dict[str, int]] = {}
    opening_units = cap_hits = cap_removed_units = 0
    for uid in sorted(running):
        inventory: dict[str, int] = {}
        for iid in sorted(running[uid]):
            opening = max(0, -minimum[uid][iid])
            opening_units += opening
            count = opening + running[uid][iid]
            if count < 0:
                raise RuntimeError(f"negative reconstructed inventory: {uid}:{iid}={count}")
            if iid.startswith("niuniu:") and count > NIUNIU_ITEM_CAP:
                cap_removed_units += count - NIUNIU_ITEM_CAP
                cap_hits += 1
                count = NIUNIU_ITEM_CAP
            if count > 0:
                inventory[iid] = count
        targets[uid] = inventory
    return targets, {
        "item_events": item_events,
        "minimum_opening_units": opening_units,
        "cap_hits": cap_hits,
        "cap_removed_units": cap_removed_units,
    }


def current_items(user: Any) -> dict[str, int]:
    if not isinstance(user, dict) or not isinstance(user.get("items"), dict):
        return {}
    result: dict[str, int] = {}
    for item_id, rec in user["items"].items():
        try:
            count = int((rec or {}).get("count", 0) if isinstance(rec, dict) else rec or 0)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"invalid current item count: {item_id}") from exc
        if count > 0:
            result[str(item_id)] = count
    return result


def prepare_recovery(
    assets: dict[str, Any],
    targets: dict[str, dict[str, int]],
    created_at: str,
    *,
    label_fn,
    category_fn,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    restored = deepcopy(assets)
    migrations = restored.setdefault("migrations", {})
    if migrations.get(RECOVERY_ID):
        raise RuntimeError(f"recovery already applied: {migrations[RECOVERY_ID]}")
    users = restored.setdefault("users", {})
    transactions = restored.setdefault("transactions", [])
    recovery_rows: list[dict[str, Any]] = []
    added_totals: Counter[str] = Counter()

    for uid in sorted(targets):
        target = targets[uid]
        user = users.get(uid)
        if not isinstance(user, dict):
            continue
        current = current_items(user)
        reductions = {iid: current[iid] - target.get(iid, 0) for iid in current if current[iid] > target.get(iid, 0)}
        if reductions:
            raise RuntimeError(f"recovery would remove current items for {uid}: {reductions}")
        adds = {iid: target[iid] - current.get(iid, 0) for iid in target if target[iid] > current.get(iid, 0)}
        if not adds:
            continue
        items = user.setdefault("items", {})
        for iid, amount in adds.items():
            existing = items.get(iid) if isinstance(items.get(iid), dict) else {}
            record = dict(existing)
            record.update({
                "count": current.get(iid, 0) + amount,
                "name": str(label_fn(iid)),
                "category": str(category_fn(iid)),
                "updated_at": created_at,
                "recovery_id": RECOVERY_ID,
            })
            items[iid] = record
            added_totals[iid] += amount
        user["updated_at"] = created_at
        wallet = user.get("wallet") if isinstance(user.get("wallet"), dict) else {}
        tx = {
            "tx_id": f"item_recovery_{uid}_{uuid.uuid4().hex[:10]}",
            "created_at": created_at,
            "user_id": uid,
            "type": "item_inventory_recovery",
            "amount": 0,
            "balance_before": int(wallet.get("available", 0) or 0),
            "balance_after": int(wallet.get("available", 0) or 0),
            "frozen_before": int(wallet.get("frozen", 0) or 0),
            "frozen_after": int(wallet.get("frozen", 0) or 0),
            "reason": f"{RECOVERY_ID}: replay canonical item ledger with minimum proven opening stock",
            "operator_user_id": "system_recovery",
            "recovery_id": RECOVERY_ID,
            "item_adds": adds,
            "item_removes": {},
        }
        transactions.append(dict(tx))
        recovery_rows.append(tx)
    if len(transactions) > 1000:
        restored["transactions"] = transactions[-1000:]
    migrations[RECOVERY_ID] = created_at
    return restored, recovery_rows, {
        "changed_users": len(recovery_rows),
        "added_units": sum(added_totals.values()),
        "added_by_item": dict(sorted(added_totals.items())),
    }


def atomic_write(path: Path, content: str) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f"{path.name}.recovery.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
        dir_fd = os.open(str(path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def jsonl_text(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    from plugins.economy.state.user_warehouse import item_category, item_label

    assets = load_json(args.assets)
    ledger_rows = load_jsonl(args.ledger)
    audit_rows = load_jsonl(args.audit)
    targets, evidence = build_targets(ledger_rows)
    current_users = assets.get("users") if isinstance(assets.get("users"), dict) else {}
    current_units = sum(sum(current_items(user).values()) for user in current_users.values())
    target_units = sum(sum(items.values()) for items in targets.values())
    changed_users = sum(
        1 for uid, target in targets.items()
        if any(target.get(iid, 0) > current_items(current_users.get(uid)).get(iid, 0) for iid in target)
    )
    preview = {
        "recovery_id": RECOVERY_ID,
        "real_users_with_item_history": len(targets),
        "target_users_with_items": sum(bool(items) for items in targets.values()),
        "current_units": current_units,
        "target_units": target_units,
        "units_to_add": target_units - current_units,
        "changed_users": changed_users,
        **evidence,
        "apply": args.apply,
    }
    print(json.dumps(preview, ensure_ascii=False, sort_keys=True))
    if not args.apply:
        return

    created_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    restored, recovery_rows, applied = prepare_recovery(
        assets, targets, created_at, label_fn=item_label, category_fn=item_category
    )
    new_ledger = ledger_rows + recovery_rows
    new_audit = audit_rows + [{
        "audit_id": f"audit_item_recovery_{uuid.uuid4().hex[:12]}",
        "event_type": "asset_item_inventory_recovery",
        "payload": {
            "recovery_id": RECOVERY_ID,
            "changed_users": applied["changed_users"],
            "added_units": applied["added_units"],
            "transaction_ids": [row["tx_id"] for row in recovery_rows],
        },
        "created_at": created_at,
    }]
    atomic_write(args.ledger, jsonl_text(new_ledger))
    atomic_write(args.audit, jsonl_text(new_audit))
    atomic_write(args.assets, json.dumps(restored, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"applied": True, **applied}, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
