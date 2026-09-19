#!/usr/bin/env python3
"""Windows-only fixed-action broker for restarting the canonical QQAgent pair."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
BROKER_ROOT = REPO_ROOT / "state" / "restart_broker"
REQUESTS_DIR = BROKER_ROOT / "requests"
RECEIPTS_DIR = BROKER_ROOT / "receipts"
REJECTED_DIR = BROKER_ROOT / "rejected"
LOG_PATH = REPO_ROOT / "logs" / "windows" / "restart-broker.jsonl"
RESTART_SCRIPT = REPO_ROOT / "scripts" / "restart_qqagent_windows.py"
POLL_SECONDS = 0.25
MAX_REQUEST_AGE_SECONDS = 180


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_json_write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    row = {"event_type": event_type, "timestamp": _utc_now(), "payload": payload}
    with LOG_PATH.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _load_request(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("request_must_be_object")
    nonce = str(value.get("nonce") or "")
    if path.stem != nonce or len(nonce) != 32 or any(char not in "0123456789abcdef" for char in nonce):
        raise ValueError("invalid_nonce")
    if int(value.get("schema_version") or 0) != 1:
        raise ValueError("unsupported_schema")
    if str(value.get("action") or "") != "restart_qqagent_pair":
        raise ValueError("unsupported_action")
    expires_at = float(value.get("expires_at_epoch") or 0)
    now = time.time()
    if expires_at <= now or expires_at > now + MAX_REQUEST_AGE_SECONDS:
        raise ValueError("request_expired_or_unbounded")
    value["health_timeout_seconds"] = max(5, min(120, int(value.get("health_timeout_seconds") or 30)))
    return value


def _extract_summary(stdout: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    text = str(stdout or "").lstrip("\ufeff\r\n ")
    for offset, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[offset:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "ok" in value:
            return value
    raise RuntimeError("restart_client_missing_json_summary")


def _receipt(nonce: str, *, status: str, ok: bool, **extra: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "nonce": nonce,
        "status": status,
        "ok": ok,
        "broker_pid": os.getpid(),
        "updated_at": _utc_now(),
        **extra,
    }


def _reject(path: Path, reason: str) -> None:
    nonce = path.stem
    receipt = _receipt(nonce, status="rejected", ok=False, error=reason)
    _atomic_json_write(RECEIPTS_DIR / f"{nonce}.json", receipt)
    REJECTED_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(path, REJECTED_DIR / path.name)
    except OSError:
        path.unlink(missing_ok=True)
    _log("restart_broker_request_rejected", {"nonce": nonce, "reason": reason})


def _process(path: Path) -> None:
    try:
        request = _load_request(path)
    except Exception as exc:
        _reject(path, str(exc))
        return
    nonce = str(request["nonce"])
    receipt_path = RECEIPTS_DIR / f"{nonce}.json"
    if receipt_path.exists():
        path.unlink(missing_ok=True)
        return
    _atomic_json_write(receipt_path, _receipt(nonce, status="started", ok=False, started_at=_utc_now()))
    _log("restart_broker_request_started", {"nonce": nonce, "health_timeout_seconds": request["health_timeout_seconds"]})
    command = [
        sys.executable,
        str(RESTART_SCRIPT),
        "--transport",
        "direct",
        "--health-timeout-seconds",
        str(request["health_timeout_seconds"]),
    ]
    completed = subprocess.run(
        command,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=request["health_timeout_seconds"] + 45,
        check=False,
    )
    try:
        summary = _extract_summary(completed.stdout)
    except RuntimeError as exc:
        summary = {"ok": False, "error": str(exc)}
    ok = completed.returncode == 0 and bool(summary.get("ok"))
    final = _receipt(
        nonce,
        status="completed" if ok else "failed",
        ok=ok,
        started_at=json.loads(receipt_path.read_text(encoding="utf-8-sig")).get("started_at"),
        completed_at=_utc_now(),
        returncode=completed.returncode,
        summary=summary,
        stderr_tail=completed.stderr[-1200:],
    )
    _atomic_json_write(receipt_path, final)
    path.unlink(missing_ok=True)
    _log("restart_broker_request_finished", {"nonce": nonce, "ok": ok, "returncode": completed.returncode, "summary": summary})


def main() -> int:
    if os.name != "nt":
        print(json.dumps({"ok": False, "error": "restart broker is Windows-only"}))
        return 2
    for directory in (REQUESTS_DIR, RECEIPTS_DIR, REJECTED_DIR, LOG_PATH.parent):
        directory.mkdir(parents=True, exist_ok=True)
    _log("restart_broker_started", {"pid": os.getpid(), "python": sys.executable, "repo_root": str(REPO_ROOT)})
    while True:
        for request_path in sorted(REQUESTS_DIR.glob("*.json")):
            try:
                _process(request_path)
            except subprocess.TimeoutExpired as exc:
                nonce = request_path.stem
                _atomic_json_write(
                    RECEIPTS_DIR / f"{nonce}.json",
                    _receipt(nonce, status="failed", ok=False, error="restart_timeout", timeout_seconds=exc.timeout),
                )
                request_path.unlink(missing_ok=True)
                _log("restart_broker_request_timeout", {"nonce": nonce, "timeout_seconds": exc.timeout})
            except Exception as exc:
                nonce = request_path.stem
                _atomic_json_write(RECEIPTS_DIR / f"{nonce}.json", _receipt(nonce, status="failed", ok=False, error=str(exc)))
                request_path.unlink(missing_ok=True)
                _log("restart_broker_request_failed", {"nonce": nonce, "error": str(exc)})
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
