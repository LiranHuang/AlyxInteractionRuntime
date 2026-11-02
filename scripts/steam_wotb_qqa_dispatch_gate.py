#!/usr/bin/env python3
"""Gate AIR -> QQMA recharge dispatch on master payment confirmation.

AIR may draft an order from user input, but it must not dispatch the QQMA task
JSON until master replies exactly: 确认收款 <ARM order id>.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


CONFIRMATION_RE = re.compile(r"^确认收款\s+(ARM[0-9A-Za-z_-]+)$")


REQUIRED_ORDER_FIELDS = (
    "task_id",
    "source_order_id",
    "user_id",
    "account_label",
    "username_secret_ref",
    "password_secret_ref",
    "target_product_name",
    "max_usd_price",
)


@dataclass
class DispatchGateResult:
    ok: bool
    status: str
    source_order_id: str | None
    confirmation_order_id: str | None
    dispatch_json: dict[str, Any] | None
    blockers: list[str] = field(default_factory=list)
    checked_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def missing_required_fields(order: dict[str, Any]) -> list[str]:
    return [field for field in REQUIRED_ORDER_FIELDS if not order.get(field)]


def parse_master_confirmation(reply: str) -> str | None:
    match = CONFIRMATION_RE.fullmatch(reply.strip())
    if not match:
        return None
    return match.group(1)


def build_dispatch_json(order: dict[str, Any], confirmation_order_id: str) -> dict[str, Any]:
    dispatch = dict(order)
    dispatch["payment_confirmation"] = {
        "confirmed": True,
        "confirmed_order_id": confirmation_order_id,
        "confirmed_at": datetime.now(timezone.utc).isoformat(),
        "required_master_reply": f"确认收款 {confirmation_order_id}",
    }
    dispatch["dispatch_ready"] = True
    return dispatch


def evaluate_dispatch_gate(order: dict[str, Any], master_reply: str) -> DispatchGateResult:
    source_order_id = str(order.get("source_order_id") or "")
    confirmation_order_id = parse_master_confirmation(master_reply)
    blockers: list[str] = []

    missing = missing_required_fields(order)
    if missing:
        blockers.append("missing required order fields: " + ", ".join(missing))
    if not source_order_id.startswith("ARM"):
        blockers.append("source_order_id must be an ARM order id")
    if confirmation_order_id is None:
        blockers.append("master reply must exactly match: 确认收款 <ARM订单号>")
    elif confirmation_order_id != source_order_id:
        blockers.append(
            f"master confirmation order id mismatch: expected {source_order_id}, got {confirmation_order_id}"
        )

    ok = not blockers
    return DispatchGateResult(
        ok=ok,
        status="dispatch_ready" if ok else "waiting_master_payment_confirmation",
        source_order_id=source_order_id or None,
        confirmation_order_id=confirmation_order_id,
        dispatch_json=build_dispatch_json(order, confirmation_order_id) if ok and confirmation_order_id else None,
        blockers=blockers,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Gate AIR -> QQMA recharge dispatch on master payment confirmation.")
    parser.add_argument("--order-json", required=True)
    parser.add_argument("--master-reply", required=True)
    parser.add_argument("--output", default="artifacts/steam_wotb_alyx_dispatch_gate_latest.json")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    result = evaluate_dispatch_gate(load_json(Path(args.order_json)), args.master_reply)
    payload = asdict(result)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if result.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
