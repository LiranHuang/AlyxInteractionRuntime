"""Canonical contract for QQMA desktop actions shared by recharge and Arsenal.

Workflow modules own authorization/state gates; this module owns the common action
shape, capture context, bounded wait policy, and result envelope.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Callable, Mapping

COMMON_ACTIONS = ("waiting", "coordinate_click", "scroll_store")
SCHEMA_VERSION = "qqma_desktop_action_v1"
WAIT_SECONDS = 5
MAX_WAIT_SECONDS = 5


def _text(value: Any) -> str:
    return str(value or "").strip()


def capture_context(capture: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return the geometry context required by absolute-point execution."""
    source = dict(capture or {})
    rect = source.get("window_rect")
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        rect = source.get("windowRect")
    if isinstance(rect, (list, tuple)) and len(rect) == 4:
        try:
            source["window_rect"] = [int(float(item)) for item in rect]
        except (TypeError, ValueError):
            source.pop("window_rect", None)
    return source


def normalize_action(action: str, payload: Mapping[str, Any] | None = None, *, capture: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Normalize one shared action without applying workflow authorization."""
    name = _text(action)
    if name not in COMMON_ACTIONS:
        raise ValueError(f"unsupported common desktop action: {name}")
    out = deepcopy(dict(payload or {}))
    out["action"] = name
    out.setdefault("schema_version", SCHEMA_VERSION)
    context = capture_context(capture)
    if context.get("window_rect") is not None:
        out["window_rect"] = context["window_rect"]
    if name == "waiting":
        requested = out.get("wait_seconds", WAIT_SECONDS)
        try:
            requested = float(requested)
        except (TypeError, ValueError):
            requested = WAIT_SECONDS
        out["wait_seconds"] = max(0.0, min(requested, float(MAX_WAIT_SECONDS)))
        out["fresh_capture"] = True
    elif name == "coordinate_click":
        # Grid geometry is backend-owned when a capture is bound. Callers only
        # select the same-frame cell; never require them to echo a grid path.
        bound_grid = _text(context.get("grid_json"))
        if not bound_grid and isinstance(context.get("visual_grid"), Mapping):
            bound_grid = _text(context["visual_grid"].get("grid_json"))
        if bound_grid and not _text(out.get("grid_json") or out.get("visual_grid_json")):
            out["grid_json"] = bound_grid
        has_grid = bool(bound_grid and _text(out.get("grid_cell"))) or bool(
            _text(out.get("grid_json") or out.get("visual_grid_json")) and _text(out.get("grid_cell"))
        )
        point = out.get("relative_point")
        has_point = isinstance(point, (list, tuple)) and len(point) == 2
        if not has_grid and not has_point:
            raise ValueError("coordinate_click requires grid_json+grid_cell or relative_point")
        # Backend runners may carry an already-resolved relative point before
        # the platform capture supplies window geometry. Public payloads cannot
        # submit this field; the execution adapter binds geometry when available.
        out["fresh_capture"] = True
    elif name == "scroll_store":
        try:
            delta = int(out.get("wheel_delta", -1800))
        except (TypeError, ValueError):
            delta = -1800
        if delta == 0:
            raise ValueError("scroll_store requires non-zero wheel_delta")
        out["wheel_delta"] = delta
        out["fresh_capture"] = True
    return out


def normalize_result(action: str, result: Mapping[str, Any] | None = None, *, capture: Mapping[str, Any] | None = None, error: str = "") -> dict[str, Any]:
    """Produce the stable result/error fields used by both workflows."""
    source = deepcopy(dict(result or {}))
    source["action"] = _text(action)
    source.setdefault("ok", not bool(error))
    source.setdefault("status", "ok" if source["ok"] else "error")
    if error:
        source["ok"] = False
        source["error"] = _text(error)
        source.setdefault("reason", source["error"])
    context = capture_context(capture)
    if context.get("window_rect") is not None:
        source.setdefault("window_rect", context["window_rect"])
    source.setdefault("fresh_capture", bool(context))
    source.setdefault("screenshot", context.get("screenshot_path") or context.get("image_path") or "")
    source.setdefault("schema_version", SCHEMA_VERSION)
    return source


def execute_common_action(action: str, payload: Mapping[str, Any] | None, executor: Callable[[dict[str, Any]], Mapping[str, Any]], *, capture: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Canonical normalize/execute/result path; executor remains workflow-aware."""
    try:
        normalized = normalize_action(action, payload, capture=capture)
        return normalize_result(action, executor(normalized), capture=capture)
    except Exception as exc:
        return normalize_result(action, {}, capture=capture, error=str(exc))
