from __future__ import annotations

import json
import re
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app.config_service import get_qqmanager_memory_root
from qq_agent_service.app.qqma_memory_v2.build_l2_memory import (
    BOT_USER_IDS,
    MEMORY_KIND_GROUP_LEXICON,
    extract_group_lexicon_definition,
    l2_db_path,
    l2_vector_index_status,
    l3_consumer_backlog,
    memory_v2_status,
    run_l2_semantic_quality_review,
)
from qq_agent_service.app.qqma_memory_v2.group_memory import parse_group_memory_entries
from qq_agent_service.app.qqma_memory_v2.build_l3_user_profile import (
    group_profile_root,
    l3_kg_db_path,
    l3_kg_health_report,
    rebuild_l3_kg,
    run_l3_kg_maintenance,
    user_profile_root,
)

AUDIT_VERSION = "qqma_memory_reliability_v2_lexicon_coverage"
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
    return {'available': False, 'reason': 'retired_single_model_vector_recall'}


def group_lexicon_coverage_metrics(
    *,
    now: float,
    max_files: int = 300,
    days: int = 14,
    group_memory_root: Path | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Bounded raw-to-L2 coverage check for explicit group-local definitions."""
    root = group_memory_root or (get_qqmanager_memory_root() / 'group_memory')
    cutoff = (datetime.fromtimestamp(now, tz=timezone.utc) - timedelta(days=max(1, days))).date().isoformat()
    paths: list[Path] = []
    for path in sorted(root.glob('group_memory_*.md'), reverse=True):
        match = re.match(r'^group_memory_(.+)_(\d{4}-\d{2}-\d{2})\.md$', path.name)
        if not match or match.group(2) < cutoff:
            continue
        paths.append(path)
        if len(paths) >= max(1, max_files):
            break
    entries: list[Any] = []
    for path in paths:
        match = re.match(r'^group_memory_(.+)_\d{4}-\d{2}-\d{2}\.md$', path.name)
        group_id = match.group(1) if match else ''
        try:
            entries.extend(parse_group_memory_entries(path.read_text(encoding='utf-8', errors='ignore'), default_group_id=group_id))
        except OSError:
            continue
    eligible: set[tuple[str, str, str]] = set()
    explicit_definitions = 0
    definitions_without_message_id = 0
    for definition in entries:
        relation = extract_group_lexicon_definition(definition.text)
        if relation is None:
            continue
        explicit_definitions += 1
        if not definition.message_id:
            definitions_without_message_id += 1
            continue
        term, meaning = relation
        corroborated = any(
            other.group_id == definition.group_id
            and other.user_id not in {'', definition.user_id}
            and other.user_id not in BOT_USER_IDS
            and bool(other.message_id)
            and extract_group_lexicon_definition(other.text) is None
            and (term in other.text or meaning in other.text)
            for other in entries
        )
        if corroborated:
            eligible.add((definition.group_id, term, meaning))
    covered: set[tuple[str, str, str]] = set()
    con = sqlite3.connect(db_path or l2_db_path())
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT group_id, metadata_json FROM l2_items WHERE status IN ('active', 'quality_review_pending')"
        ).fetchall()
    finally:
        con.close()
    for row in rows:
        try:
            metadata = json.loads(str(row['metadata_json'] or '{}'))
        except (TypeError, ValueError):
            continue
        if not isinstance(metadata, dict) or metadata.get('memory_kind') != MEMORY_KIND_GROUP_LEXICON:
            continue
        terms = metadata.get('lexicon_terms')
        if isinstance(terms, list) and len(terms) >= 2:
            covered.add((str(row['group_id'] or ''), str(terms[0] or ''), str(terms[1] or '')))
    message_ids_present = sum(1 for entry in entries if entry.message_id)
    latest_day = max((str(entry.timestamp or '')[:10] for entry in entries if str(entry.timestamp or '')[:10]), default='')
    latest_day_entries = [entry for entry in entries if str(entry.timestamp or '')[:10] == latest_day]
    latest_day_ids_present = sum(1 for entry in latest_day_entries if entry.message_id)
    missing = eligible - covered
    return {
        'window_days': max(1, days),
        'files_scanned': len(paths),
        'entries_scanned': len(entries),
        'entries_with_message_id': message_ids_present,
        'message_id_coverage': round(message_ids_present / len(entries), 4) if entries else 1.0,
        'latest_day': latest_day,
        'latest_day_entries': len(latest_day_entries),
        'latest_day_entries_with_message_id': latest_day_ids_present,
        'latest_day_message_id_coverage': round(latest_day_ids_present / len(latest_day_entries), 4) if latest_day_entries else 1.0,
        'explicit_definitions': explicit_definitions,
        'definitions_without_message_id': definitions_without_message_id,
        'eligible_relations': len(eligible),
        'covered_relations': len(eligible & covered),
        'missing_relations': len(missing),
    }

def collect_daily_audit(*, now: float) -> dict[str, Any]:
    run_id = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%d")
    l2 = _l2_metrics()
    consumers = l3_consumer_backlog()
    kg = l3_kg_health_report(pending_warn_threshold=0, retry_warn_threshold=RETRIABLE_ATTEMPTS_WARN)
    vector = l2_vector_index_status()
    memory = memory_v2_status()
    shadow = _l2_shadow_metrics()
    lexicon_coverage = group_lexicon_coverage_metrics(now=now)
    warnings: list[dict[str, Any]] = []
    if l2["retry_rows_at_or_above_threshold"]:
        warnings.append({"code": "consumer_retry_threshold", "count": l2["retry_rows_at_or_above_threshold"], "action": "inspect consumer jobs and last_error"})
    for consumer, counts in consumers.items():
        pending = int((counts if isinstance(counts, dict) else {}).get("pending", 0))
        retry = int((counts if isinstance(counts, dict) else {}).get("retry", 0))
        if pending or retry:
            warnings.append({"code": "consumer_backlog", "consumer": consumer, "pending": pending, "retry": retry, "action": "observe next scheduler drain; investigate if older than 30m"})
    if not bool(vector.get("fresh")):
        warnings.append({"code": "l2_vector_not_fresh", "action": "rebuild index through approved maintenance path"})
    if not bool(kg.get("ok")):
        warnings.append({"code": "kg_health_not_ok", "action": "inspect KG health report; do not run production rebuild automatically"})
    if int(lexicon_coverage.get('missing_relations') or 0):
        warnings.append({"code": "l2_group_lexicon_coverage_gap", "count": int(lexicon_coverage['missing_relations']), "action": "replay eligible source evidence through the canonical L2 builder"})
    if float(lexicon_coverage.get('latest_day_message_id_coverage', 1.0)) < 1.0:
        warnings.append({"code": "group_memory_latest_day_message_id_gap", "coverage": float(lexicon_coverage['latest_day_message_id_coverage']), "action": "inspect current group-memory ingress before the next L2 batch"})
    report = {"version": AUDIT_VERSION, "kind": "daily", "run_id": run_id, "generated_at": _now_iso(now), "read_only": True, "l2": l2, "l2_shadow": shadow, "l2_group_lexicon_coverage": lexicon_coverage, "consumers": consumers, "kg": kg, "vector": vector, "memory": memory, "warnings": warnings}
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
