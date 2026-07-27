#!/usr/bin/env python3
"""Validate QQMA recharge task JSON before any game automation starts."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


REQUIRED_STRING_FIELDS = (
    "task_id",
    "source_order_id",
    "user_id",
    "account_label",
    "username_secret_ref",
    "password_secret_ref",
    "target_product_name",
    "max_usd_price",
)

CATALOG_UPDATE_TASK_TYPE = "arsenal_catalog_update_dispatch"
CATALOG_UPDATE_REQUIRED_STRING_FIELDS = (
    "task_id",
    "source_order_id",
    "user_id",
    "account_label",
    "username_secret_ref",
    "password_secret_ref",
    "target_product_name",
)
CATALOG_UPDATE_CATEGORIES = {"hot", "discount", "tank", "container"}


@dataclass
class TaskValidationResult:
    ok: bool
    status: str
    task_id: str | None
    source_order_id: str | None
    normalized_task: dict[str, Any] | None
    blockers: list[str] = field(default_factory=list)
    checked_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def parse_usd_price(value: Any, field_name: str, blockers: list[str]) -> Decimal | None:
    try:
        price = Decimal(str(value))
    except (InvalidOperation, ValueError):
        blockers.append(f"{field_name} must be a decimal USD amount")
        return None
    if price <= 0:
        blockers.append(f"{field_name} must be greater than 0")
        return None
    return price


def parse_iso_datetime(value: Any, field_name: str, blockers: list[str]) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        blockers.append(f"{field_name} is required")
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        blockers.append(f"{field_name} must be ISO-8601")
        return None
    if parsed.tzinfo is None:
        blockers.append(f"{field_name} must include timezone")
        return None
    return parsed.astimezone(timezone.utc)


def missing_string_fields(task: dict[str, Any]) -> list[str]:
    return [field for field in REQUIRED_STRING_FIELDS if not isinstance(task.get(field), str) or not task[field].strip()]


def validate_secret_refs(task: dict[str, Any], blockers: list[str]) -> None:
    if "username" in task or "password" in task:
        blockers.append("raw username/password fields are not allowed; use secret refs")
    for field_name in ("username_secret_ref", "password_secret_ref"):
        value = str(task.get(field_name) or "")
        if "@" in value or "\n" in value or "\r" in value:
            blockers.append(f"{field_name} must be a secret reference, not raw credential text")


def validate_payment_confirmation(task: dict[str, Any], source_order_id: str, blockers: list[str]) -> None:
    confirmation = task.get("payment_confirmation")
    if not isinstance(confirmation, dict):
        blockers.append("payment_confirmation is required")
        return
    if confirmation.get("confirmed") is not True:
        blockers.append("payment_confirmation.confirmed must be true")
    if confirmation.get("confirmed_order_id") != source_order_id:
        blockers.append("payment_confirmation.confirmed_order_id must match source_order_id")
    if confirmation.get("required_master_reply") != f"确认收款 {source_order_id}":
        blockers.append("payment_confirmation.required_master_reply must exactly match source_order_id")
    parse_iso_datetime(confirmation.get("confirmed_at"), "payment_confirmation.confirmed_at", blockers)


def validate_order_authorization(
    task: dict[str, Any],
    *,
    now: datetime,
    blockers: list[str],
) -> None:
    authorization = task.get("order_authorization")
    if not isinstance(authorization, dict):
        blockers.append("order_authorization is required")
        return
    if authorization.get("authorized") is not True:
        blockers.append("order_authorization.authorized must be true")
    if not isinstance(authorization.get("whitelist_product_id"), str) or not authorization["whitelist_product_id"].strip():
        blockers.append("order_authorization.whitelist_product_id is required")
    expires_at = parse_iso_datetime(authorization.get("expires_at"), "order_authorization.expires_at", blockers)
    if expires_at and expires_at <= now:
        blockers.append("order_authorization.expires_at must be in the future")


def validate_catalog_update_task(task: dict[str, Any]) -> TaskValidationResult:
    task_id = task.get("task_id") if isinstance(task.get("task_id"), str) else None
    source_order_id = task.get("source_order_id") if isinstance(task.get("source_order_id"), str) else None
    blockers: list[str] = []

    missing = [
        field
        for field in CATALOG_UPDATE_REQUIRED_STRING_FIELDS
        if not isinstance(task.get(field), str) or not task[field].strip()
    ]
    if missing:
        blockers.append("missing required catalog update task fields: " + ", ".join(missing))

    validate_secret_refs(task, blockers)

    catalog_update = task.get("catalog_update")
    if not isinstance(catalog_update, dict):
        blockers.append("catalog_update is required")
        catalog_update = {}
    target_categories = catalog_update.get("target_categories")
    if not isinstance(target_categories, list) or not target_categories:
        blockers.append("catalog_update.target_categories is required")
        category_values: set[str] = set()
    else:
        category_values = {str(item).strip() for item in target_categories if str(item).strip()}
        unexpected = sorted(category_values - CATALOG_UPDATE_CATEGORIES)
        missing_categories = sorted(CATALOG_UPDATE_CATEGORIES - category_values)
        if unexpected:
            blockers.append("catalog_update.target_categories has unsupported values: " + ", ".join(unexpected))
        if missing_categories:
            blockers.append("catalog_update.target_categories missing required values: " + ", ".join(missing_categories))
    if str(catalog_update.get("recording_tool") or "").strip() != "recording_product":
        blockers.append("catalog_update.recording_tool must be recording_product")

    final_purchase = task.get("final_purchase_execution")
    if not isinstance(final_purchase, dict) or final_purchase.get("skip_click_execution") is not True:
        blockers.append("final_purchase_execution.skip_click_execution must be true")

    ok = not blockers
    normalized = dict(task) if ok else None
    if normalized is not None:
        normalized["qqma_recharge_session_ready"] = True
        normalized["schema_version"] = "arsenal_catalog_update_qqma_task_v1"
    return TaskValidationResult(
        ok=ok,
        status="qqma_task_ready" if ok else "qqma_task_rejected",
        task_id=task_id,
        source_order_id=source_order_id,
        normalized_task=normalized,
        blockers=blockers,
    )


def normalize_task(task: dict[str, Any], max_usd_price: Decimal, expected_usd_price: Decimal | None) -> dict[str, Any]:
    normalized = dict(task)
    normalized["max_usd_price"] = f"{max_usd_price:.2f}"
    if expected_usd_price is not None:
        normalized["expected_usd_price"] = f"{expected_usd_price:.2f}"
    normalized["qqma_recharge_session_ready"] = True
    normalized["schema_version"] = "steam_wotb_qqma_task_v1"
    return normalized


def validate_task(task: dict[str, Any], *, now: datetime | None = None) -> TaskValidationResult:
    if str(task.get("task_type") or "").strip() == CATALOG_UPDATE_TASK_TYPE:
        return validate_catalog_update_task(task)

    checked_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    task_id = task.get("task_id") if isinstance(task.get("task_id"), str) else None
    source_order_id = task.get("source_order_id") if isinstance(task.get("source_order_id"), str) else None
    blockers: list[str] = []

    missing = missing_string_fields(task)
    if missing:
        blockers.append("missing required task fields: " + ", ".join(missing))

    source_order_id_text = str(source_order_id or "")
    if not source_order_id_text.startswith("ARM"):
        blockers.append("source_order_id must be an ARM order id")

    validate_secret_refs(task, blockers)

    max_usd_price = parse_usd_price(task.get("max_usd_price"), "max_usd_price", blockers)
    expected_usd_price = None
    if task.get("expected_usd_price") not in (None, ""):
        expected_usd_price = parse_usd_price(task.get("expected_usd_price"), "expected_usd_price", blockers)
    if max_usd_price is not None and expected_usd_price is not None and expected_usd_price > max_usd_price:
        blockers.append("expected_usd_price must not exceed max_usd_price")

    validate_payment_confirmation(task, source_order_id_text, blockers)
    validate_order_authorization(task, now=checked_now, blockers=blockers)

    ok = not blockers
    return TaskValidationResult(
        ok=ok,
        status="qqma_task_ready" if ok else "qqma_task_rejected",
        task_id=task_id,
        source_order_id=source_order_id,
        normalized_task=normalize_task(task, max_usd_price, expected_usd_price) if ok and max_usd_price else None,
        blockers=blockers,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate QQMA Steam WOTB recharge task JSON.")
    parser.add_argument("--task-json", required=True)
    parser.add_argument("--output", default="artifacts/steam_wotb_qqma_task_schema_latest.json")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    result = validate_task(load_json(Path(args.task_json)))
    payload = asdict(result)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if result.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
