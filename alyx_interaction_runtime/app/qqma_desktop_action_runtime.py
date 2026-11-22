"""Shared execution runtime for one QQMA desktop action and its fresh capture.

Workflow modules own authorization, routing, business state, and termination.
This module owns only the common command/capture mechanics used after a public
action has been accepted.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from alyx_interaction_runtime.app.openclaw_tool_bridge_paths import openclaw_readable_path, windows_native_path
from alyx_interaction_runtime.app.qqma_desktop_action_contract import COMMON_ACTIONS, normalize_action, validate_public_action


JsonObject = dict[str, Any]
MAX_CAPTURE_ATTEMPTS = 3


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_current_capture(paths: Mapping[str, Path]) -> JsonObject:
    """Read the canonical current page fact without recapturing or guessing."""
    page_fact = paths.get("page_fact")
    if not isinstance(page_fact, Path):
        return {}
    try:
        value = json.loads(page_fact.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def persist_current_capture(paths: Mapping[str, Path], capture: Mapping[str, Any]) -> None:
    """Persist the one current raw/grid capture record owned by the runtime."""
    page_fact = paths.get("page_fact")
    if not isinstance(page_fact, Path):
        raise ValueError("desktop action runtime requires paths['page_fact']")
    _write_json(page_fact, capture)


def current_capture_grid_path(paths: Mapping[str, Path], capture: Mapping[str, Any] | None = None) -> Path | None:
    """Derive only this capture's grid path; never search a newer directory."""
    current = dict(capture) if isinstance(capture, Mapping) else load_current_capture(paths)
    screenshot_path = str(current.get("screenshot_path") or current.get("image_path") or "").strip()
    if not screenshot_path:
        return None
    native_screenshot = Path(screenshot_path)
    # Windows-native tests and the desktop worker may already have a local
    # path. WSL callers use the canonical readable projection instead.
    screenshot = native_screenshot if native_screenshot.exists() else Path(openclaw_readable_path(screenshot_path))
    grid_path = screenshot.with_name(f"{screenshot.stem}_qqma_grid.json")
    task_root = paths.get("task_root")
    if isinstance(task_root, Path):
        try:
            grid_path.resolve().relative_to(task_root.resolve())
        except ValueError:
            return None
    return grid_path


def prepare_command(
    action: str,
    payload: Mapping[str, Any],
    paths: Mapping[str, Path],
    *,
    source: str,
    backend_decision: Mapping[str, Any] | None = None,
) -> JsonObject:
    """Bind a public common action to its current capture and backend routing."""
    if action not in COMMON_ACTIONS and action != "logout_account":
        raise ValueError(f"unsupported common desktop action: {action}")
    decision = validate_public_action(
        action,
        payload,
        payment_scroll=action == "scroll_store" and payload.get("page_type") == "payment_page",
    )
    capture = load_current_capture(paths)
    if action == "coordinate_click" or (action == 'scroll_store' and decision.get('grid_cell')):
        grid_path = current_capture_grid_path(paths, capture)
        if grid_path is None or not grid_path.is_file():
            raise ValueError(f"{action} requires the current capture grid")
        capture["grid_json"] = str(grid_path)
    if action in COMMON_ACTIONS:
        normalized = normalize_action(action, decision, capture=capture)
    else:
        normalized = dict(decision)
        if capture.get("window_rect") is not None:
            normalized["window_rect"] = capture["window_rect"]
    agent_decision = {
        key: normalized[key]
        for key in ("page_type", "grid_cell", "grid_json", "window_rect", "wheel_delta", "precise_scroll", "reason")
        if key in normalized
    }
    routing = {
        key: backend_decision[key]
        for key in ("target_type", "source_category")
        if isinstance(backend_decision, Mapping) and key in backend_decision and str(backend_decision[key] or "").strip()
    }
    # Worker routing is backend-owned. It cannot replace model page/grid facts.
    agent_decision.update(routing)
    command: JsonObject = {
        "action": action,
        "agent_decision": {
            key: windows_native_path(value) if key == "grid_json" else value
            for key, value in agent_decision.items()
        },
        "reason": str(decision["reason"]),
        "source": str(source),
    }
    if routing:
        command["backend_routing"] = dict(routing)
    return command


def _result_from_text(value: object) -> tuple[JsonObject, bool]:
    text = str(value or "").strip()
    if not text:
        return {}, False
    for line in reversed(text.splitlines()):
        try:
            parsed = json.loads(line)
        except Exception:
            continue
        if isinstance(parsed, dict):
            return parsed, True
    try:
        parsed = json.loads(text)
    except Exception:
        return {}, False
    return (parsed, True) if isinstance(parsed, dict) else ({}, False)


def _current_action_result(path: Path | None, *, previous_mtime_ns: int | None, stdout: object) -> tuple[JsonObject, bool]:
    """Use only a result written by this command; failures cannot reuse stale JSON."""
    if isinstance(path, Path):
        try:
            current_mtime_ns = path.stat().st_mtime_ns
            if previous_mtime_ns is None or current_mtime_ns != previous_mtime_ns:
                parsed = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    return parsed, True
        except Exception:
            pass
    return _result_from_text(stdout)


def execute_step(
    paths: Mapping[str, Path],
    command: Mapping[str, Any],
    *,
    execute: Callable[[Mapping[str, Path], Path], Any],
    observe: Callable[[Mapping[str, Path]], Mapping[str, Any]],
    build_grid: Callable[[str], Mapping[str, Any]],
    checkpoint: Callable[[str, Any], Mapping[str, Any] | None] | None = None,
) -> JsonObject:
    """Execute one common action, then persist one usable fresh grid capture.

    A Windows input is never replayed here.  Only the read-only post-action
    capture/grid step is retried when a screenshot is missing or its grid
    cannot be decoded yet (for example while the PNG writer is still
    finishing the file).
    """
    started = time.perf_counter()
    command_path = paths.get("command")
    if not isinstance(command_path, Path):
        raise ValueError("desktop action runtime requires paths['command']")
    action = str(command.get("action") or "").strip()
    _write_json(command_path, command)
    result_path = paths.get("store_action_result")
    previous_mtime_ns: int | None = None
    if isinstance(result_path, Path):
        try:
            previous_mtime_ns = result_path.stat().st_mtime_ns
        except OSError:
            pass

    proc = None
    action_started = time.perf_counter()
    if action != "waiting":
        proc = execute(paths, command_path)
    windows_store_action_ms = round((time.perf_counter() - action_started) * 1000, 3)
    interruption = checkpoint("after_windows_action", proc) if checkpoint else None
    if interruption is not None:
        return {
            "process": proc,
            "action_result": {},
            "action_result_present": False,
            "capture": {},
            "interruption": dict(interruption),
            "timings": {
                "windows_store_action_ms": windows_store_action_ms,
                "post_action_capture_ms": 0.0,
                "grid_build_ms": 0.0,
                "total_ms": round((time.perf_counter() - started) * 1000, 3),
            },
        }

    action_result, action_result_present = {}, False
    if proc is not None and getattr(proc, "returncode", 0) != 0:
        # An explicit unconfirmed/failed receipt must not be replaced by a late
        # result-file write from the host after its response deadline elapsed.
        action_result, action_result_present = _result_from_text(getattr(proc, "stdout", ""))
    if not action_result_present:
        action_result, action_result_present = _current_action_result(
            result_path if isinstance(result_path, Path) else None,
            previous_mtime_ns=previous_mtime_ns,
            stdout=getattr(proc, "stdout", "") if proc is not None else "",
        )
    capture: JsonObject = {}
    post_action_capture_ms = 0.0
    grid_build_ms = 0.0
    for _attempt in range(MAX_CAPTURE_ATTEMPTS):
        capture_started = time.perf_counter()
        observed = observe(paths)
        capture = observed if isinstance(observed, dict) else dict(observed or {})
        post_action_capture_ms += (time.perf_counter() - capture_started) * 1000
        grid_started = time.perf_counter()
        visual_grid = capture.get("visual_grid") if isinstance(capture.get("visual_grid"), dict) else {}
        screenshot = str(capture.get("screenshot_path") or capture.get("image_path") or "").strip()
        if not visual_grid.get("ok"):
            if screenshot:
                built = build_grid(screenshot)
                if isinstance(built, Mapping):
                    visual_grid = dict(built)
                    capture["visual_grid"] = visual_grid
            else:
                capture.setdefault("ok", False)
                capture.setdefault("visual_grid", {"ok": False, "blockers": ["capture_screenshot_missing"]})
        grid_build_ms += (time.perf_counter() - grid_started) * 1000
        if isinstance(capture.get("visual_grid"), dict) and capture["visual_grid"].get("ok"):
            break
    post_action_capture_ms = round(post_action_capture_ms, 3)
    grid_build_ms = round(grid_build_ms, 3)
    capture["grid_build_ms"] = grid_build_ms
    interruption = checkpoint("after_capture", proc) if checkpoint else None
    if interruption is None:
        persist_current_capture(paths, capture)
    return {
        "process": proc,
        "action_result": action_result,
        "action_result_present": action_result_present,
        "capture": capture,
        "interruption": dict(interruption) if interruption is not None else None,
        "timings": {
            "windows_store_action_ms": windows_store_action_ms,
            "post_action_capture_ms": post_action_capture_ms,
            "grid_build_ms": grid_build_ms,
            "total_ms": round((time.perf_counter() - started) * 1000, 3),
        },
    }
