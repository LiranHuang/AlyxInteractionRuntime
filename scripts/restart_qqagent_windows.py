#!/usr/bin/env python3
"""Restart and verify the canonical Windows QQAgent service pair."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
VERIFY_SCRIPT = REPO_ROOT / "deploy" / "windows" / "verify_qqagent_windows_runtime.ps1"
BROKER_ROOT = REPO_ROOT / "state" / "restart_broker"
BROKER_REQUESTS = BROKER_ROOT / "requests"
BROKER_RECEIPTS = BROKER_ROOT / "receipts"


def _powershell_executable(explicit: str = "") -> str:
    if explicit:
        return explicit
    for name in ("powershell.exe", "powershell", "pwsh.exe", "pwsh"):
        resolved = shutil.which(name)
        if resolved:
            return resolved
    raise RuntimeError("PowerShell was not found; run this script from Windows or pass --powershell PATH")


def _command(*, powershell: str, health_timeout_seconds: int) -> list[str]:
    return [
        powershell,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(VERIFY_SCRIPT),
        "-RunRestart",
        "-HealthTimeoutSeconds",
        str(max(5, int(health_timeout_seconds))),
    ]


def _parse_report(stdout: str) -> dict[str, Any]:
    text = str(stdout or "").lstrip("\ufeff\r\n ")
    decoder = json.JSONDecoder()
    for offset, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[offset:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "restart_evidence" in value:
            return value
    raise RuntimeError("Windows runtime verifier did not return its JSON report")


def _summary(report: dict[str, Any]) -> dict[str, Any]:
    evidence = report.get("restart_evidence")
    if not isinstance(evidence, dict):
        evidence = {}
    main_pids = [int(value) for value in (evidence.get("new_main_pids") or [])]
    worker_pids = [int(value) for value in (evidence.get("new_worker_pids") or [])]
    health_rows = [row for row in (evidence.get("health_after_restart") or []) if isinstance(row, dict)]
    health = {str(row.get("name") or ""): bool(row.get("ok")) for row in health_rows}
    required_health = health.get("qqagent") is True and health.get("qqagent-worker") is True
    return {
        "ok": bool(main_pids and worker_pids and required_health),
        "qqagent_new_pids": main_pids,
        "worker_new_pids": worker_pids,
        "health": health,
        "canonical_owner": "deploy/windows/verify_qqagent_windows_runtime.ps1 -RunRestart",
    }


def _atomic_json_write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _broker_request(*, health_timeout_seconds: int, broker_timeout_seconds: int) -> tuple[str, Path]:
    nonce = uuid.uuid4().hex
    now = time.time()
    request = {
        "schema_version": 1,
        "action": "restart_qqagent_pair",
        "nonce": nonce,
        "requested_at": datetime.now(timezone.utc).isoformat(),
        "expires_at_epoch": now + max(30, int(broker_timeout_seconds)),
        "health_timeout_seconds": max(5, min(120, int(health_timeout_seconds))),
        "client": {
            "platform": platform.system().lower(),
            "pid": os.getpid(),
        },
    }
    request_path = BROKER_REQUESTS / f"{nonce}.json"
    _atomic_json_write(request_path, request)
    return nonce, request_path


def _wait_for_broker_receipt(*, nonce: str, timeout_seconds: int) -> dict[str, Any]:
    receipt_path = BROKER_RECEIPTS / f"{nonce}.json"
    deadline = time.monotonic() + max(5, int(timeout_seconds))
    last_status = ""
    while time.monotonic() < deadline:
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            time.sleep(0.25)
            continue
        if not isinstance(receipt, dict) or str(receipt.get("nonce") or "") != nonce:
            time.sleep(0.25)
            continue
        last_status = str(receipt.get("status") or "")
        if last_status in {"completed", "failed", "rejected", "expired"}:
            return receipt
        time.sleep(0.25)
    raise RuntimeError(f"restart broker timed out waiting for nonce={nonce}; last_status={last_status or 'none'}")


def _run_via_broker(*, health_timeout_seconds: int, broker_timeout_seconds: int) -> dict[str, Any]:
    nonce, request_path = _broker_request(
        health_timeout_seconds=health_timeout_seconds,
        broker_timeout_seconds=broker_timeout_seconds,
    )
    try:
        receipt = _wait_for_broker_receipt(nonce=nonce, timeout_seconds=broker_timeout_seconds)
    except Exception:
        try:
            request_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    summary = receipt.get("summary") if isinstance(receipt.get("summary"), dict) else {}
    return {
        **summary,
        "ok": bool(receipt.get("ok") and summary.get("ok")),
        "transport": "windows_restart_broker",
        "broker_nonce": nonce,
        "broker_status": str(receipt.get("status") or ""),
        "broker_pid": int(receipt.get("broker_pid") or 0),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--health-timeout-seconds", type=int, default=30)
    parser.add_argument("--broker-timeout-seconds", type=int, default=90)
    parser.add_argument("--powershell", default="", help="Override the PowerShell executable.")
    parser.add_argument("--transport", choices=("auto", "direct", "broker"), default="auto")
    parser.add_argument("--dry-run", action="store_true", help="Print the canonical command without restarting services.")
    args = parser.parse_args()

    if not VERIFY_SCRIPT.is_file():
        print(json.dumps({"ok": False, "error": f"missing verifier: {VERIFY_SCRIPT}"}, ensure_ascii=False))
        return 2
    powershell = ""
    direct_error = None
    if args.transport != "broker":
        try:
            powershell = _powershell_executable(args.powershell)
        except RuntimeError as exc:
            direct_error = exc
            if args.transport == "direct":
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
                return 2
    command = _command(powershell=powershell, health_timeout_seconds=args.health_timeout_seconds) if powershell else []
    if args.dry_run:
        print(json.dumps({
            "ok": True,
            "dry_run": True,
            "transport": "direct" if command else "broker",
            "command": command,
            "broker_root": str(BROKER_ROOT),
        }, ensure_ascii=False))
        return 0


    if args.transport == "broker" or not command:
        try:
            summary = _run_via_broker(
                health_timeout_seconds=args.health_timeout_seconds,
                broker_timeout_seconds=args.broker_timeout_seconds,
            )
        except RuntimeError as exc:
            print(json.dumps({"ok": False, "error": str(exc), "direct_error": str(direct_error or "")}, ensure_ascii=False))
            return 2
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["ok"] else 1

    try:
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    except OSError as exc:
        if args.transport == "auto":
            try:
                summary = _run_via_broker(
                    health_timeout_seconds=args.health_timeout_seconds,
                    broker_timeout_seconds=args.broker_timeout_seconds,
                )
            except RuntimeError as broker_exc:
                print(json.dumps({
                    "ok": False,
                    "error": "PowerShell could not be executed and the restart broker failed",
                    "direct_reason": str(exc),
                    "broker_reason": str(broker_exc),
                }, ensure_ascii=False))
                return 2
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0 if summary["ok"] else 1
        print(json.dumps({
            "ok": False,
            "error": "PowerShell could not be executed from this runtime",
            "reason": str(exc),
            "hint": "Run the same script from Windows when WSL interop is disabled.",
        }, ensure_ascii=False))
        return 2
    if completed.returncode != 0:
        print(json.dumps({
            "ok": False,
            "error": "Windows runtime verifier failed",
            "returncode": completed.returncode,
            "stderr": completed.stderr[-1200:],
        }, ensure_ascii=False))
        return completed.returncode or 1
    try:
        report = _parse_report(completed.stdout)
        summary = _summary(report)
    except RuntimeError as exc:
        print(json.dumps({"ok": False, "error": str(exc), "stdout_tail": completed.stdout[-1200:]}, ensure_ascii=False))
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
