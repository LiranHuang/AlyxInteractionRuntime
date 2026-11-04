from __future__ import annotations

from typing import Any

from plugins.arsenal import arsenal_session_lifecycle, qqma_recharge_session_lifecycle


def terminal_evidence(task_type: str, task_id: str, result: dict[str, Any]) -> dict[str, Any]:
    """Extract terminal evidence from the canonical durable lifecycle owners."""
    if result.get("terminal") is not True:
        raise RuntimeError("native_task_terminal_evidence_required")
    if task_type == "arsenal_catalog_update_dispatch":
        record = arsenal_session_lifecycle.load_record(task_id)
        business = record.get("business") if isinstance(record.get("business"), dict) else {}
        lease = arsenal_session_lifecycle.load_lease()
        released = not str(lease.get("owner_run_id") or "").strip() or bool(lease.get("released_at"))
        if (
            result.get("action") != "logout_account"
            or record.get("state") != "COMPLETE"
            or business.get("catalog_applied") is not True
            or business.get("logout_verified") is not True
            or not released
        ):
            raise RuntimeError("native_catalog_durable_release_evidence_required")
        return {
            "lifecycle_state": "COMPLETE",
            "catalog_applied": True,
            "logout_verified": True,
            "lease_released": True,
        }
    execution = result.get("execution") if isinstance(result.get("execution"), dict) else {}
    record = qqma_recharge_session_lifecycle.state()
    if (
        execution.get("terminal") is not True
        or str(record.get("state") or "") not in {"COMPLETE", "CLEANED"}
        or not qqma_recharge_session_lifecycle.lane_available()
    ):
        raise RuntimeError("native_recharge_durable_release_evidence_required")
    return {"lifecycle_state": str(record.get("state")), "lane_available": True}
