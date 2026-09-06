from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app.config_service import get_qqmanager_memory_root
from qq_agent_service.app.qqma_memory_v2.build_l2_memory import (
    l2_db_path,
    l2_vector_index_status,
    l3_consumer_backlog,
    memory_v2_status,
    run_l2_semantic_quality_review,
)
from qq_agent_service.app.qqma_memory_v2.recall_l2_memory_hybrid import l2_hybrid_index_path
from qq_agent_service.app.qqma_memory_v2.build_l3_user_profile import (
    group_profile_root,
    l3_kg_db_path,
    l3_kg_health_report,
    rebuild_l3_kg,
    run_l3_kg_maintenance,
    user_profile_root,
)

AUDIT_VERSION = "qqma_memory_reliability_v1"
REPORT_ROOT_NAME = "reliability_reports"
RETRIABLE_ATTEMPTS_WARN = 3


def _now_iso(now: float) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).isoformat(timespec="seconds")


def _report_root() -> Path:
    path = get_qqmanager_memory_root() / "audits" / REPORT_ROOT_NAME
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def _write_report(kind: str, run_id: str, payload: dict[str, Any]) -> str:
    path = _report_root() / f"{kind}-{run_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return str(path)


def _l2_metrics() -> dict[str, Any]:
    con = sqlite3.connect(l2_db_path())
    con.row_factory = sqlite3.Row
    try:
        statuses = {str(row["status"]): int(row["n"]) for row in con.execute("SELECT status, COUNT(*) AS n FROM l2_items GROUP BY status")}
        quality = {str(row["quality_status"] or ""): int(row["n"]) for row in con.execute("SELECT COALESCE(quality_status, '') AS quality_status, COUNT(*) AS n FROM l2_items GROUP BY COALESCE(quality_status, '')")}
        recent = int(con.execute("SELECT COUNT(*) FROM l2_items WHERE created_at >= datetime('now', '-1 day')").fetchone()[0])
        retry_rows = int(con.execute("SELECT COUNT(*) FROM l3_consumer_jobs WHERE status IN ('pending', 'retry') AND attempts >= ?", (RETRIABLE_ATTEMPTS_WARN,)).fetchone()[0])
        oldest = con.execute("SELECT MIN(created_at) AS created_at FROM l3_consumer_jobs WHERE status IN ('pending', 'retry')").fetchone()["created_at"]
    finally:
        con.close()
    return {"statuses": statuses, "quality_statuses": quality, "new_active_last_24h": recent, "retry_rows_at_or_above_threshold": retry_rows, "oldest_consumer_pending_at": str(oldest or "")}


def _l2_shadow_metrics() -> dict[str, Any]:
    path = l2_hybrid_index_path()
    if not path.exists():
        return {'available': False, 'reason': 'index_missing'}
    con = sqlite3.connect(path)
    try:
        requests = {str(row[0]): int(row[1]) for row in con.execute(
            'SELECT status, COUNT(*) FROM l2_dual_debug_requests GROUP BY status'
        )}
        recent = con.execute(
            '''
            SELECT COUNT(*), COALESCE(MAX(new_elapsed_ms), 0)
            FROM l2_dual_debug_observations
            WHERE observed_at >= datetime('now', '-1 day')
            '''
        ).fetchone()
        return {
            'available': True,
            'requests': requests,
            'observations_last_24h': int(recent[0] or 0),
            'max_elapsed_ms_last_24h': int(recent[1] or 0),
            'legacy_baseline': 'unavailable_offline_only',
        }
    finally:
        con.close()


def collect_daily_audit(*, now: float) -> dict[str, Any]:
    run_id = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%d")
    l2 = _l2_metrics()
    consumers = l3_consumer_backlog()
    kg = l3_kg_health_report(pending_warn_threshold=0, retry_warn_threshold=RETRIABLE_ATTEMPTS_WARN)
    vector = l2_vector_index_status()
    memory = memory_v2_status()
    shadow = _l2_shadow_metrics()
    warnings: list[dict[str, Any]] = []
    if l2["retry_rows_at_or_above_threshold"]:
        warnings.append({"code": "consumer_retry_threshold", "count": l2["retry_rows_at_or_above_threshold"], "action": "inspect consumer jobs and last_error"})
    for consumer, counts in consumers.items():
        pending = int((counts if isinstance(counts, dict) else {}).get("pending", 0))
        retry = int((counts if isinstance(counts, dict) else {}).get("retry", 0))
        if pending or retry:
            warnings.append({"code": "consumer_backlog", "consumer": consumer, "pending": pending, "retry": retry, "action": "observe next scheduler drain; investigate if older than 30m"})
    shadow_pending = int((shadow.get('requests') if isinstance(shadow.get('requests'), dict) else {}).get('pending', 0))
    if shadow_pending > 30:
        warnings.append({'code': 'l2_shadow_backlog', 'pending': shadow_pending, 'action': 'inspect scheduler shadow drain and hybrid index health'})
    if not bool(vector.get("fresh")):
        warnings.append({"code": "l2_vector_not_fresh", "action": "rebuild index through approved maintenance path"})
    if not bool(kg.get("ok")):
        warnings.append({"code": "kg_health_not_ok", "action": "inspect KG health report; do not run production rebuild automatically"})
    report = {"version": AUDIT_VERSION, "kind": "daily", "run_id": run_id, "generated_at": _now_iso(now), "read_only": True, "l2": l2, "l2_shadow": shadow, "consumers": consumers, "kg": kg, "vector": vector, "memory": memory, "warnings": warnings}
    report["report_path"] = _write_report("daily", run_id, report)
    return report


def run_weekly_quality_dry_run(*, now: float) -> dict[str, Any]:
    run_id = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%GW%V")
    result = run_l2_semantic_quality_review(dry_run=True)
    report = {"version": AUDIT_VERSION, "kind": "weekly_quality_dry_run", "run_id": run_id, "generated_at": _now_iso(now), "read_only": True, "result": result}
    report["report_path"] = _write_report("weekly-quality", run_id, report)
    return report


def run_monthly_shadow_recovery(*, now: float) -> dict[str, Any]:
    run_id = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m")
    root = get_qqmanager_memory_root()
    shadow = root / "audits" / "shadow_recovery" / run_id
    if shadow.exists():
        shutil.rmtree(shadow)
    shadow.mkdir(parents=True, exist_ok=True)
    shadow.chmod(0o700)
    shadow_l2 = shadow / l2_db_path().name
    shadow_kg = shadow / l3_kg_db_path().name
    shutil.copy2(l2_db_path(), shadow_l2)
    user_shadow = shadow / "user_profile_v2"
    group_shadow = shadow / "group_profile_v2"
    shutil.copytree(user_profile_root(), user_shadow)
    shutil.copytree(group_profile_root(), group_shadow)
    rebuilt = rebuild_l3_kg(kg_path=shadow_kg, user_root=user_shadow, group_root=group_shadow, max_user_profiles=100000, max_group_profiles=100000)
    maintenance = run_l3_kg_maintenance(kg_path=shadow_kg, db_path=shadow_l2, dry_run=False)
    health = l3_kg_health_report(kg_path=shadow_kg, db_path=shadow_l2)
    report = {"version": AUDIT_VERSION, "kind": "monthly_shadow_recovery", "run_id": run_id, "generated_at": _now_iso(now), "read_only": True, "shadow_root": str(shadow), "rebuilt": rebuilt, "maintenance": maintenance, "health": health, "ok": bool(rebuilt.get("ok")) and bool(health.get("ok"))}
    report["report_path"] = _write_report("monthly-recovery", run_id, report)
    return report
