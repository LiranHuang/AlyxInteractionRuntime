from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from plugins.persona_progression import profile_state as ups
from alyx_interaction_runtime.app.document_storage import (
    UserProfileDocumentLock,
    atomic_write_json_object,
    read_json_object,
)

MIGRATION_ID = "recover_affinity_and_profile_items_from_history_20260911"
PROFILE_ITEM_RE = re.compile(
    r"^- \[([^/\]]+)/([^\]]+)\] (.*?) "
    r"\(confidence=([0-9.]+), evidence=(\d+)\)$"
)
LEGACY_IMPRESSION_RE = re.compile(
    r"^- \[([^\]]+)\] (.*?) \(confidence=([0-9.]+)\)$"
)


def _real_qq_user_id(value: Any) -> str:
    uid = str(value or "").strip()
    return uid if uid.isdecimal() and len(uid) >= 6 else ""


def _affinity_events(log_path: Path) -> dict[str, list[dict[str, Any]]]:
    events: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with log_path.open("r", encoding="utf-8", errors="replace") as handle:
        for line_no, line in enumerate(handle, 1):
            if '"event_type": "affinity_delta_applied"' not in line:
                continue
            try:
                payload = json.loads(line).get("payload")
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            uid = _real_qq_user_id(payload.get("user_id"))
            if not uid:
                continue
            row = dict(payload)
            row["_log_line"] = line_no
            events[uid].append(row)
    return events


def _replayed_affinity(rows: list[dict[str, Any]], user_id: str) -> dict[str, Any] | None:
    if not rows:
        return None
    first = rows[0]
    score = int(first.get("old_score", 50) or 50)
    trust = int(first.get("old_trust", 50) or 50)
    cap = 101 if user_id == ups.SPECIAL_AFFINITY_101_USER_ID else 100
    discontinuities: list[dict[str, Any]] = []
    observed: tuple[int, int] | None = None
    for row in rows:
        old = (int(row.get("old_score", 50) or 50), int(row.get("old_trust", 50) or 50))
        new = (int(row.get("new_score", old[0]) or old[0]), int(row.get("new_trust", old[1]) or old[1]))
        if observed is not None and old != observed:
            discontinuities.append(
                {
                    "log_line": int(row["_log_line"]),
                    "expected_old": list(observed),
                    "recorded_old": list(old),
                }
            )
        score = max(0, min(cap, score + (new[0] - old[0])))
        trust = max(0, min(100, trust + (new[1] - old[1])))
        observed = new
    return {
        "score": score,
        "trust_score": trust,
        "event_count": len(rows),
        "first_log_line": int(rows[0]["_log_line"]),
        "last_log_line": int(rows[-1]["_log_line"]),
        "discontinuities": discontinuities,
    }


def _legacy_profile_items(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    updated_at = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    items: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = PROFILE_ITEM_RE.match(raw.strip())
        if match:
            category, polarity, text, confidence, evidence_count = match.groups()
        else:
            legacy_match = LEGACY_IMPRESSION_RE.match(raw.strip())
            if not legacy_match:
                continue
            category, text, confidence = legacy_match.groups()
            polarity = "neutral"
            evidence_count = "1"
        clean = ups._sanitize_impression_text(text, ups.PROFILE_ITEM_TEXT_LIMIT)
        if not clean:
            continue
        items.append(
            {
                "category": category,
                "polarity": polarity,
                "text": clean,
                "confidence": float(confidence),
                "evidence_count": int(evidence_count),
                "updated_at": updated_at,
            }
        )
    return items


def _runtime_profile(document: dict[str, Any], user_id: str) -> dict[str, Any]:
    return ups._runtime_profile_from_document(document, user_id=user_id)


def _current_affinity(profile: dict[str, Any]) -> tuple[int, int]:
    affinity = profile.get("affinity") if isinstance(profile.get("affinity"), dict) else {}
    return (
        int(affinity.get("score", affinity.get("affinity_score", 50)) or 50),
        int(affinity.get("trust_score", 50) or 50),
    )


def _merge_legacy_items(profile: dict[str, Any], rows: list[dict[str, Any]]) -> int:
    existing = profile.get("profile_items") if isinstance(profile.get("profile_items"), list) else []
    blocked = {
        ups._profile_item_norm(item.get("text"))
        for item in existing
        if isinstance(item, dict) and str(item.get("text") or "").strip()
    }
    added = 0
    for row in rows:
        norm = ups._profile_item_norm(row["text"])
        if not norm or norm in blocked:
            continue
        before = len(profile.get("profile_items") or [])
        ups._upsert_profile_item(
            profile,
            category=str(row["category"]),
            text=str(row["text"]),
            polarity=str(row["polarity"]),
            polarity_explicit=True,
            confidence=float(row["confidence"]),
            now=str(row["updated_at"]),
            source="legacy_profile_projection_recovery",
            importance=65,
            stability="long_term",
        )
        items = profile.get("profile_items") if isinstance(profile.get("profile_items"), list) else []
        restored = ups._find_profile_item_in_items(
            items,
            text=str(row["text"]),
            category=ups._profile_item_category(str(row["category"])),
        )
        if restored is not None:
            restored["evidence_count"] = max(
                int(restored.get("evidence_count", 0) or 0),
                int(row["evidence_count"]),
            )
            restored["recovery_source"] = "legacy_user_profiles_markdown"
        after = len(profile.get("profile_items") or [])
        if after > before or restored is not None:
            blocked.add(norm)
            added += 1
    return added


def build_plan(*, profile_root: Path, legacy_root: Path, log_path: Path) -> dict[str, Any]:
    events = _affinity_events(log_path)
    changes: dict[str, dict[str, Any]] = {}
    user_ids = {path.stem for path in profile_root.glob("*.json") if _real_qq_user_id(path.stem)}
    for uid in sorted(user_ids):
        path = profile_root / f"{uid}.json"
        document = read_json_object(path)
        profile = _runtime_profile(document, uid)
        affinity_target = _replayed_affinity(events.get(uid, []), uid)
        current = _current_affinity(profile)
        affinity_changed = bool(
            affinity_target
            and current != (int(affinity_target["score"]), int(affinity_target["trust_score"]))
        )
        legacy_rows = _legacy_profile_items(legacy_root / f"{uid}.md")
        preview = json.loads(json.dumps(profile, ensure_ascii=False))
        added_items = _merge_legacy_items(preview, legacy_rows)
        if affinity_changed or added_items:
            changes[uid] = {
                "current_affinity": list(current),
                "target_affinity": [
                    int(affinity_target["score"]),
                    int(affinity_target["trust_score"]),
                ] if affinity_target else list(current),
                "affinity_evidence": affinity_target,
                "profile_items_before": len(profile.get("profile_items") or []),
                "profile_items_restored": added_items,
                "profile_items_after": len(preview.get("profile_items") or []),
            }
    return {
        "migration_id": MIGRATION_ID,
        "profiles_scanned": len(user_ids),
        "changed_users": len(changes),
        "affinity_changed_users": sum(1 for row in changes.values() if row["current_affinity"] != row["target_affinity"]),
        "profile_item_changed_users": sum(1 for row in changes.values() if row["profile_items_restored"]),
        "profile_items_restored": sum(int(row["profile_items_restored"]) for row in changes.values()),
        "changes": changes,
    }


def apply_plan(*, profile_root: Path, legacy_root: Path, log_path: Path) -> dict[str, Any]:
    plan = build_plan(profile_root=profile_root, legacy_root=legacy_root, log_path=log_path)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    for uid, change in plan["changes"].items():
        path = profile_root / f"{uid}.json"
        with UserProfileDocumentLock(path):
            document = read_json_object(path)
            migrations = document.get("recovery_migrations") if isinstance(document.get("recovery_migrations"), dict) else {}
            if MIGRATION_ID in migrations:
                raise RuntimeError(f"migration already applied for {uid}")
            profile = _runtime_profile(document, uid)
            target_score, target_trust = change["target_affinity"]
            if change["current_affinity"] != change["target_affinity"]:
                affinity = ups._ensure_affinity(profile)
                old_score, old_trust = _current_affinity(profile)
                affinity["score"] = int(target_score)
                affinity["affinity_score"] = int(target_score)
                affinity["trust_score"] = int(target_trust)
                affinity["updated_at"] = now
                affinity["last_reason"] = "historical_affinity_recovery"
                history = [row for row in list(affinity.get("history") or []) if isinstance(row, dict)]
                history.append(
                    {
                        "timestamp": now,
                        "event_type": "affinity_history_recovery",
                        "scene_id": "profile_storage_recovery",
                        "branch_flag": "recovered",
                        "delta": int(target_score) - old_score,
                        "trust_delta": int(target_trust) - old_trust,
                        "score_after": int(target_score),
                        "trust_after": int(target_trust),
                        "reason_tag": "ledger_replay",
                        "confidence": 1.0,
                        "source_log_lines": [
                            change["affinity_evidence"]["first_log_line"],
                            change["affinity_evidence"]["last_log_line"],
                        ],
                    }
                )
                affinity["history"] = history[-200:]
                ups._ensure_affinity(profile)
            _merge_legacy_items(profile, _legacy_profile_items(legacy_root / f"{uid}.md"))
            output = ups._v2_profile_base(user_id=uid, existing=document)
            output[ups.RUNTIME_PROFILE_KEY] = ups._runtime_profile_payload(profile)
            output["runtime_profile_schema_version"] = ups.RUNTIME_PROFILE_SCHEMA_VERSION
            migrations[MIGRATION_ID] = {
                "applied_at": now,
                "affinity_evidence": change["affinity_evidence"],
                "profile_items_restored": int(change["profile_items_restored"]),
            }
            output["recovery_migrations"] = migrations
            atomic_write_json_object(path, output)
    return plan


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--profile-root", type=Path, default=ups.PROFILE_ROOT)
    parser.add_argument("--legacy-root", type=Path, default=ups.PROFILE_ROOT.parent / "user_profiles")
    parser.add_argument("--log-path", type=Path, default=ups.LOG_PATH)
    args = parser.parse_args()
    result = apply_plan(
        profile_root=args.profile_root,
        legacy_root=args.legacy_root,
        log_path=args.log_path,
    ) if args.apply else build_plan(
        profile_root=args.profile_root,
        legacy_root=args.legacy_root,
        log_path=args.log_path,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
