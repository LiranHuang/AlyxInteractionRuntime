from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path
from typing import Any

ALYX_ROOT = Path("/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime")
ROUTE_MAP_PATH = ALYX_ROOT / "alyx_interaction_runtime" / "state" / "openclaw_sessions.json"
SESSION_STORE_PATH = Path("/home/leon/.openclaw/agents/qqmanageragent/sessions/sessions.json")
SESSIONS_DIR = SESSION_STORE_PATH.parent
ARCHIVE_ROOT = SESSIONS_DIR.parent / "sessions_archive"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _active_route_session_keys() -> set[str]:
    route_map = _read_json(ROUTE_MAP_PATH)
    active: set[str] = set()
    for value in route_map.values():
        if not isinstance(value, dict):
            continue
        session_key = str(value.get("session_key") or "").strip()
        if session_key:
            active.add(session_key)
    return active


def _candidate_artifacts(session_id: str, session_file: Path) -> list[Path]:
    names = [
        session_file.name,
        f"{session_id}.trajectory.jsonl",
        f"{session_id}.trajectory-path.json",
        f"{session_file.name}.codex-app-server.json",
    ]
    files = [SESSIONS_DIR / name for name in names]
    files.extend(sorted(SESSIONS_DIR.glob(f"{session_id}.checkpoint.*.jsonl")))
    return [path for path in files if path.exists() and path.is_file()]


def _collect_candidates(min_total_bytes: int) -> list[dict[str, Any]]:
    active_keys = _active_route_session_keys()
    session_store = _read_json(SESSION_STORE_PATH)
    candidates: list[dict[str, Any]] = []
    for session_key, meta in session_store.items():
        if not isinstance(meta, dict):
            continue
        if not str(session_key).startswith("agent:qqmanageragent:conv:"):
            continue
        if session_key in active_keys:
            continue
        session_id = str(meta.get("sessionId") or "").strip()
        session_file = Path(str(meta.get("sessionFile") or "").strip())
        if not session_id or not session_file.exists():
            continue
        artifacts = _candidate_artifacts(session_id, session_file)
        total_bytes = sum(path.stat().st_size for path in artifacts)
        if total_bytes < min_total_bytes:
            continue
        candidates.append(
            {
                "session_key": session_key,
                "session_id": session_id,
                "status": str(meta.get("status") or ""),
                "last_interaction_at": int(meta.get("lastInteractionAt") or 0),
                "total_bytes": total_bytes,
                "artifacts": [str(path) for path in artifacts],
            }
        )
    candidates.sort(key=lambda item: (int(item["total_bytes"]), int(item["last_interaction_at"])), reverse=True)
    return candidates


def archive(*, apply: bool, min_total_bytes: int) -> dict[str, Any]:
    candidates = _collect_candidates(min_total_bytes)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-qqmanageragent-large-unreferenced"
    archive_dir = ARCHIVE_ROOT / stamp
    result: dict[str, Any] = {
        "apply": apply,
        "min_total_bytes": min_total_bytes,
        "candidate_count": len(candidates),
        "archive_dir": str(archive_dir),
        "archived_session_keys": [item["session_key"] for item in candidates],
        "candidates": candidates,
    }
    if not apply or not candidates:
        return result

    archive_dir.mkdir(parents=True, exist_ok=True)
    sessions_backup = archive_dir / "sessions.json.before"
    shutil.copy2(SESSION_STORE_PATH, sessions_backup)

    session_store = _read_json(SESSION_STORE_PATH)
    moved_files: list[str] = []
    archived: list[str] = []
    for item in candidates:
        session_key = str(item["session_key"])
        target_dir = archive_dir / item["session_id"]
        target_dir.mkdir(parents=True, exist_ok=True)
        for artifact_text in item["artifacts"]:
            artifact = Path(artifact_text)
            if not artifact.exists():
                continue
            target = target_dir / artifact.name
            shutil.move(str(artifact), str(target))
            moved_files.append(str(target))
        session_store.pop(session_key, None)
        archived.append(session_key)

    _write_json(SESSION_STORE_PATH, session_store)
    manifest = {
        "archived_at": _now_iso(),
        "min_total_bytes": min_total_bytes,
        "archived_session_keys": archived,
        "moved_files": moved_files,
        "sessions_backup": str(sessions_backup),
    }
    (archive_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    result["archived_count"] = len(archived)
    result["moved_file_count"] = len(moved_files)
    result["sessions_backup"] = str(sessions_backup)
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--min-total-mb", type=int, default=20)
    args = parser.parse_args()
    result = archive(apply=args.apply, min_total_bytes=max(1, int(args.min_total_mb)) * 1024 * 1024)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
