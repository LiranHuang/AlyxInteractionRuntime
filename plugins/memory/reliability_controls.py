"""Memory plugin reliability reporting and maintenance controls."""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_qqmanager_memory_root
from plugins.memory.build_l2_memory import (
    MEMORY_KIND_GROUP_LEXICON,
    L3_CONSUMER_PROCESSOR_VERSIONS,
    L3_PROFILE_CONSUMER,
    extract_group_lexicon_definition,
    l2_db_path,
    l2_vector_index_status,
    l3_consumer_backlog,
    memory_v2_status,
    run_l2_semantic_quality_review,
)
from plugins.memory.group_memory import parse_group_memory_entries
from plugins.memory.build_l3_user_profile import (
    group_profile_root,
    l3_kg_db_path,
    l3_kg_health_report,
    rebuild_l3_kg,
    run_l3_kg_maintenance,
    user_profile_root,
)

AUDIT_VERSION = "qqma_memory_reliability_v3_l2_l3_coverage"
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
        current_versions = tuple(L3_CONSUMER_PROCESSOR_VERSIONS.values())
        placeholders = ','.join('?' for _ in current_versions)
        retry_rows = int(con.execute(
            f"SELECT COUNT(*) FROM l3_consumer_jobs WHERE processor_version IN ({placeholders}) AND status IN ('pending', 'failed') AND attempts >= ?",
            (*current_versions, RETRIABLE_ATTEMPTS_WARN),
        ).fetchone()[0])
        oldest = con.execute(
            f"SELECT MIN(created_at) AS created_at FROM l3_consumer_jobs WHERE processor_version IN ({placeholders}) AND status IN ('pending', 'failed')",
            current_versions,
        ).fetchone()["created_at"]
    finally:
        con.close()
    return {"statuses": statuses, "quality_statuses": quality, "new_active_last_24h": recent, "retry_rows_at_or_above_threshold": retry_rows, "oldest_consumer_pending_at": str(oldest or "")}


def _l2_shadow_metrics() -> dict[str, Any]:
    return {'available': False, 'reason': 'retired_single_model_vector_recall'}


def group_lexicon_coverage_metrics(
    *,
    now: float,
    excluded_user_ids: frozenset[str] = frozenset(),
    max_files: int = 300,
    days: int = 14,
    group_memory_root: Path | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Bounded raw-to-L2 coverage check for explicit group-local definitions."""
    if not excluded_user_ids:
        return {'available': False, 'reason': 'self_identity_unavailable'}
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
        if definition.user_id in excluded_user_ids:
            continue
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
            and other.user_id not in excluded_user_ids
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


def active_l2_l3_coverage_metrics(
    *,
    db_path: Path | None = None,
    user_root: Path | None = None,
    group_root: Path | None = None,
) -> dict[str, Any]:
    """Audit every active L2 against an L3 representation or audited exclusion."""
    evidence_ids: set[str] = set()
    for root, sections in (
        (user_root or user_profile_root(), ('identity', 'preferences', 'boundaries', 'relationships', 'stable_facts')),
        (group_root or group_profile_root(), ('rules', 'atmosphere', 'topics', 'boundaries', 'relationships', 'stable_facts')),
    ):
        if not root.exists():
            continue
        for path in root.glob('*.json'):
            try:
                profile = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if not isinstance(profile, dict):
                continue
            for section in sections:
                for item in profile.get(section) if isinstance(profile.get(section), list) else []:
                    if not isinstance(item, dict) or str(item.get('status') or 'active') != 'active':
                        continue
                    evidence_ids.update(str(value) for value in item.get('evidence_l2_ids') or [] if str(value))
    con = sqlite3.connect(db_path or l2_db_path())
    con.row_factory = sqlite3.Row
    try:
        active_ids = {str(row['id']) for row in con.execute("SELECT id FROM l2_items WHERE status = 'active'")}
        rows = con.execute(
            '''
            SELECT j.l2_fact_id, j.status, j.output_refs_json
            FROM l3_consumer_jobs AS j
            JOIN l2_items AS i ON i.id = j.l2_fact_id AND i.revision = j.l2_revision
            WHERE j.consumer = ? AND j.processor_version = ? AND i.status = 'active'
            '''
            , (L3_PROFILE_CONSUMER, L3_CONSUMER_PROCESSOR_VERSIONS[L3_PROFILE_CONSUMER])
        ).fetchall()
    finally:
        con.close()
    job_by_id = {str(row['l2_fact_id']): row for row in rows}
    not_promotable_ids: set[str] = set()
    for fact_id, row in job_by_id.items():
        try:
            refs = json.loads(str(row['output_refs_json'] or '[]'))
        except ValueError:
            refs = []
        if str(row['status']) == 'processed' and any(str(ref).startswith('not_promotable:') for ref in refs if str(ref)):
            not_promotable_ids.add(fact_id)
    represented = active_ids & evidence_ids
    covered = represented | not_promotable_ids
    missing = active_ids - covered
    processed_without_outcome = {
        fact_id for fact_id in missing
        if fact_id in job_by_id and str(job_by_id[fact_id]['status']) == 'processed'
    }
    return {
        'active_l2': len(active_ids),
        'represented_in_l3': len(represented),
        'not_promotable_audited': len(not_promotable_ids),
        'covered': len(covered),
        'coverage_ratio': round(len(covered) / len(active_ids), 4) if active_ids else 1.0,
        'missing': len(missing),
        'processed_without_audited_outcome': len(processed_without_outcome),
        'missing_l2_ids': sorted(missing)[:100],
        'processed_without_audited_outcome_l2_ids': sorted(processed_without_outcome)[:100],
    }

def collect_daily_audit(*, now: float, excluded_user_ids: frozenset[str] = frozenset()) -> dict[str, Any]:
    run_id = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%d")
    l2 = _l2_metrics()
    consumer_snapshot = l3_consumer_backlog()
    consumers = consumer_snapshot.get('consumers') if isinstance(consumer_snapshot.get('consumers'), dict) else {}
    kg = l3_kg_health_report(pending_warn_threshold=0, retry_warn_threshold=RETRIABLE_ATTEMPTS_WARN)
    vector = l2_vector_index_status()
    memory = memory_v2_status(excluded_user_ids=excluded_user_ids)
    shadow = _l2_shadow_metrics()
    lexicon_coverage = group_lexicon_coverage_metrics(now=now, excluded_user_ids=excluded_user_ids)
    l2_l3_coverage = active_l2_l3_coverage_metrics()
    warnings: list[dict[str, Any]] = []
    if l2["retry_rows_at_or_above_threshold"]:
        warnings.append({"code": "consumer_retry_threshold", "count": l2["retry_rows_at_or_above_threshold"], "action": "inspect consumer jobs and last_error"})
    for consumer, counts in consumers.items():
        pending = int((counts if isinstance(counts, dict) else {}).get("pending", 0))
        failed = int((counts if isinstance(counts, dict) else {}).get("failed", 0))
        if pending or failed:
            warnings.append({"code": "consumer_backlog", "consumer": consumer, "pending": pending, "failed": failed, "action": "observe next scheduler drain; investigate if older than 30m"})
    if not bool(vector.get("fresh")):
        warnings.append({"code": "l2_vector_not_fresh", "action": "rebuild index through approved maintenance path"})
    if not bool(kg.get("ok")):
        warnings.append({"code": "kg_health_not_ok", "action": "inspect KG health report; do not run production rebuild automatically"})
    if int(lexicon_coverage.get('missing_relations') or 0):
        warnings.append({"code": "l2_group_lexicon_coverage_gap", "count": int(lexicon_coverage['missing_relations']), "action": "replay eligible source evidence through the canonical L2 builder"})
    if float(lexicon_coverage.get('latest_day_message_id_coverage', 1.0)) < 1.0:
        warnings.append({"code": "group_memory_latest_day_message_id_gap", "coverage": float(lexicon_coverage['latest_day_message_id_coverage']), "action": "inspect current group-memory ingress before the next L2 batch"})
    if int(l2_l3_coverage.get('missing') or 0):
        warnings.append({"code": "active_l2_l3_coverage_gap", "count": int(l2_l3_coverage['missing']), "action": "replay unresolved L2 through profile_abstractor; processed requires represented or not_promotable"})
    if int(l2_l3_coverage.get('processed_without_audited_outcome') or 0):
        warnings.append({"code": "l3_processed_without_audited_outcome", "count": int(l2_l3_coverage['processed_without_audited_outcome']), "action": "requeue legacy false-processed rows"})
    report = {"version": AUDIT_VERSION, "kind": "daily", "run_id": run_id, "generated_at": _now_iso(now), "read_only": True, "l2": l2, "l2_shadow": shadow, "l2_group_lexicon_coverage": lexicon_coverage, "active_l2_l3_coverage": l2_l3_coverage, "consumers": consumers, "consumer_pending_details": consumer_snapshot.get('pending') or [], "kg": kg, "vector": vector, "memory": memory, "warnings": warnings}
    report["report_path"] = _write_report("daily", run_id, report)
    return report


def run_weekly_quality_dry_run(*, now: float, excluded_user_ids: frozenset[str] = frozenset()) -> dict[str, Any]:
    run_id = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%GW%V")
    result = run_l2_semantic_quality_review(dry_run=True, excluded_user_ids=excluded_user_ids)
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
