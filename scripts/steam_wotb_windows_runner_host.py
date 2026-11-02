#!/usr/bin/env python3
"""Per-task persistent Windows host for WOTB runner actions.

Runs on Windows and stays alive for the lifetime of one recharge task. WSL-side
controllers talk to it through request/response JSON files under the task
artifact directory so repeated tool actions do not need to bootstrap a fresh
PowerShell + Python process each time.
"""

from __future__ import annotations

import argparse
import ctypes
import importlib.util
import json
import os
import platform
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# Tests may replace these module globals.  Production assigns both from the
# immutable instance host-runtime bundle in ``main`` before loading any helper.
STORE_PAGE_RUNNER_PATH: Path | None = None
CAPTURE_SAMPLE_PATH: Path | None = None
RUNTIME_ROOT: Path | None = None
ARTIFACT_ROOT: Path | None = None

DEFAULT_POLL_INTERVAL_SECONDS = 0.10
DEFAULT_IDLE_TIMEOUT_SECONDS = 900.0
HEARTBEAT_INTERVAL_SECONDS = 1.0
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
DPI_AWARENESS_PER_MONITOR = 2


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def enable_per_monitor_v2_dpi_awareness(user32: Any | None = None) -> dict[str, Any]:
    """Enter and verify the physical-pixel coordinate mode used by captures."""
    if platform.system().lower() != "windows" and user32 is None:
        return {"mode": "not_windows", "awareness": None, "set_succeeded": False}

    api = user32 if user32 is not None else ctypes.windll.user32
    set_context = api.SetProcessDpiAwarenessContext
    get_thread_context = api.GetThreadDpiAwarenessContext
    get_awareness = api.GetAwarenessFromDpiAwarenessContext
    if hasattr(set_context, "argtypes"):
        set_context.argtypes = [ctypes.c_void_p]
        set_context.restype = ctypes.c_bool
        get_thread_context.restype = ctypes.c_void_p
        get_awareness.argtypes = [ctypes.c_void_p]
        get_awareness.restype = ctypes.c_int

    set_succeeded = bool(set_context(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)))
    thread_context = get_thread_context()
    awareness = int(get_awareness(thread_context))
    if awareness != DPI_AWARENESS_PER_MONITOR:
        raise RuntimeError(
            "Windows runner host requires per-monitor DPI awareness before using physical screenshot coordinates "
            f"(set_succeeded={set_succeeded}, awareness={awareness})"
        )
    return {
        "mode": "per_monitor_v2",
        "awareness": awareness,
        "set_succeeded": set_succeeded,
    }


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _instance_path(value: str) -> Path:
    """Resolve only broker-validated instance wire tokens."""
    text = str(value or "").strip()
    for prefix, root in (("@runtime:", RUNTIME_ROOT), ("@artifact:", ARTIFACT_ROOT)):
        if text.startswith(prefix) and root is not None:
            relative = Path(text.removeprefix(prefix))
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("instance path token escapes root")
            candidate = (root / relative).resolve()
            if candidate != root and root not in candidate.parents:
                raise ValueError("instance path token escapes root")
            return candidate
    raise ValueError("instance path token required")


def _load_store_page_runner():
    if STORE_PAGE_RUNNER_PATH is None:
        raise RuntimeError("Windows runner runtime bundle is not configured")
    spec = importlib.util.spec_from_file_location("steam_wotb_store_page_runner_for_windows_host", STORE_PAGE_RUNNER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("store page runner script not found")
    script_dir = str(STORE_PAGE_RUNNER_PATH.parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_capture_sample():
    if CAPTURE_SAMPLE_PATH is None:
        raise RuntimeError("Windows runner runtime bundle is not configured")
    spec = importlib.util.spec_from_file_location("steam_wotb_capture_sample_for_windows_host", CAPTURE_SAMPLE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("capture sample script not found")
    script_dir = str(CAPTURE_SAMPLE_PATH.parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _completed_payload(*, op: str, returncode: int, stdout: str, stderr: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = {
        "ok": returncode == 0,
        "op": op,
        "returncode": int(returncode),
        "stdout": stdout,
        "stderr": stderr,
        "completed_at": utc_now(),
    }
    if extra:
        payload.update(extra)
    return payload


def _handle_store_page_action(runner: Any, payload: dict[str, Any]) -> dict[str, Any]:
    dispatch_path = _instance_path(str(payload.get("dispatch_path") or ""))
    command_path = _instance_path(str(payload.get("command_path") or ""))
    output_path = _instance_path(str(payload.get("output_path") or ""))
    capture_dir = _instance_path(str(payload.get("capture_dir") or ""))
    metadata_path_text = str(payload.get("metadata_path") or "").strip()
    execute = bool(payload.get("execute", True))
    if not dispatch_path.exists():
        raise FileNotFoundError(f"dispatch path missing: {dispatch_path}")
    if not command_path.exists():
        raise FileNotFoundError(f"command path missing: {command_path}")
    capture_dir.mkdir(parents=True, exist_ok=True)
    metadata = load_json(_instance_path(metadata_path_text)) if metadata_path_text else runner.capture_current_page(capture_dir)
    report = runner.build_store_page_action(
        load_json(dispatch_path),
        load_json(command_path),
        metadata,
        execute=execute,
    )
    report_payload = asdict(report)
    runner.write_json(output_path, report_payload)
    stdout = json.dumps(report_payload, ensure_ascii=False, indent=2)
    return _completed_payload(
        op="store_page_action",
        returncode=0 if report.ok else 2,
        stdout=stdout,
        stderr="",
        extra={"result_payload": report_payload},
    )


def _handle_capture_current_page(capture_sample: Any, payload: dict[str, Any]) -> dict[str, Any]:
    output_dir = _instance_path(str(payload.get("output_dir") or ""))
    if not str(output_dir):
        raise ValueError("output_dir is required for capture_current_page")
    output_dir.mkdir(parents=True, exist_ok=True)
    metadata = capture_sample.capture_page_sample(
        page_type="unknown",
        output_dir=output_dir,
        window_title_keyword="Blitz",
        note="qqma_runner_post_action_observation",
    )
    return _completed_payload(
        op="capture_current_page",
        returncode=0 if bool(metadata.get("ok")) else 2,
        stdout=json.dumps(metadata, ensure_ascii=False),
        stderr="",
    )


def _dispatch_request(runner: Any, capture_sample: Any, request: dict[str, Any]) -> dict[str, Any]:
    op = str(request.get("op") or "").strip()
    payload = request.get("payload") if isinstance(request.get("payload"), dict) else {}
    started = time.perf_counter()
    try:
        if op == "store_page_action":
            result = _handle_store_page_action(runner, payload)
        elif op == "capture_current_page":
            result = _handle_capture_current_page(capture_sample, payload)
        else:
            raise RuntimeError(f"unsupported host op: {op}")
    except Exception as exc:
        result = _completed_payload(
            op=op or "unknown",
            returncode=1,
            stdout="",
            stderr=f"{exc.__class__.__name__}: {exc}",
        )
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Persistent Windows host for Steam WOTB runner actions.")
    parser.add_argument("--session-root", required=True)
    parser.add_argument("--runtime-root", required=True)
    parser.add_argument("--artifact-root", required=True)
    parser.add_argument("--poll-interval-seconds", type=float, default=DEFAULT_POLL_INTERVAL_SECONDS)
    parser.add_argument("--idle-timeout-seconds", type=float, default=DEFAULT_IDLE_TIMEOUT_SECONDS)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    global RUNTIME_ROOT, ARTIFACT_ROOT, STORE_PAGE_RUNNER_PATH, CAPTURE_SAMPLE_PATH
    # Broker already resolves these tokens before process launch. Keep the
    # child strict too: it may never receive an arbitrary host path.
    RUNTIME_ROOT = Path(args.runtime_root).resolve()
    ARTIFACT_ROOT = Path(args.artifact_root).resolve()
    runtime_scripts = RUNTIME_ROOT / "scripts"
    STORE_PAGE_RUNNER_PATH = runtime_scripts / "steam_wotb_store_page_runner.py"
    CAPTURE_SAMPLE_PATH = runtime_scripts / "steam_wotb_capture_sample.py"
    session_root = Path(args.session_root).resolve()
    if session_root != ARTIFACT_ROOT and ARTIFACT_ROOT not in session_root.parents:
        raise ValueError("session root escapes artifact root")
    session_root.mkdir(parents=True, exist_ok=True)
    request_path = session_root / "request.json"
    response_path = session_root / "response.json"
    status_path = session_root / "status.json"
    pid = os.getpid()
    try:
        dpi_awareness = enable_per_monitor_v2_dpi_awareness()
    except Exception as exc:
        write_json(status_path, {
            "state": "failed_dpi_awareness",
            "pid": pid,
            "session_root": str(session_root),
            "error": f"{exc.__class__.__name__}: {exc}",
            "failed_at": utc_now(),
        })
        return 3
    runner = _load_store_page_runner()
    capture_sample = _load_capture_sample()
    last_request_id = ""
    last_activity = time.monotonic()
    last_heartbeat = 0.0

    while True:
        now = time.monotonic()
        if now - last_heartbeat >= HEARTBEAT_INTERVAL_SECONDS:
            write_json(status_path, {
                "state": "ready",
                "pid": pid,
                "session_root": str(session_root),
                "last_request_id": last_request_id,
                "heartbeat_at": utc_now(),
                "idle_timeout_seconds": float(args.idle_timeout_seconds),
                "dpi_awareness": dpi_awareness,
            })
            last_heartbeat = now
        if args.idle_timeout_seconds > 0 and now - last_activity >= args.idle_timeout_seconds:
            write_json(status_path, {
                "state": "stopped_idle_timeout",
                "pid": pid,
                "session_root": str(session_root),
                "last_request_id": last_request_id,
                "stopped_at": utc_now(),
                "dpi_awareness": dpi_awareness,
            })
            return 0
        if not request_path.exists():
            time.sleep(max(0.01, float(args.poll_interval_seconds)))
            continue
        try:
            request = load_json(request_path)
        except Exception:
            time.sleep(max(0.01, float(args.poll_interval_seconds)))
            continue
        request_id = str(request.get("request_id") or "").strip()
        if not request_id or request_id == last_request_id:
            time.sleep(max(0.01, float(args.poll_interval_seconds)))
            continue
        result = _dispatch_request(runner, capture_sample, request)
        result["request_id"] = request_id
        result["host_pid"] = pid
        result["session_root"] = str(session_root)
        write_json(response_path, result)
        last_request_id = request_id
        last_activity = time.monotonic()


if __name__ == "__main__":
    raise SystemExit(main())
