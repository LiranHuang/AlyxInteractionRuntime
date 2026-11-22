"""Canonical contract for QQMA desktop actions shared by recharge and Arsenal.

Workflow modules own authorization/state gates; this module owns the common action
shape, capture context, bounded wait policy, and result envelope.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Any, Callable, Mapping

COMMON_ACTIONS = ("waiting", "coordinate_click", "scroll_store")
SCHEMA_VERSION = "qqma_desktop_action_v1"
WAIT_SECONDS = 5
MAX_WAIT_SECONDS = 5
PUBLIC_PAGE_TYPES = (
    'garage_page', 'lobby_page', 'login_page', 'shop_page',
    'product_detail_page', 'task_popup', 'news_popup', 'product_popup',
    'push_product_page', 'payment_page', 'loading_page',
)
PUBLIC_ACTION_FIELDS = {
    'coordinate_click': frozenset({'page_type', 'grid_cell', 'reason'}),
    'scroll_store': frozenset({'page_type', 'wheel_delta', 'grid_cell', 'reason'}),
    'waiting': frozenset({'page_type', 'reason'}),
    'logout_account': frozenset({'page_type', 'reason'}),
}


def validate_public_action(action: str, payload: Mapping[str, Any], *, payment_scroll: bool = False) -> dict[str, Any]:
    """Arsenal's public movement contract, also consumed by recharge.

    Payment scrolling is a recharge-only business extension. Identity, geometry
    and routing never enter this model-owned declaration.
    """
    allowed = PUBLIC_ACTION_FIELDS[action]
    if payment_scroll and action == 'scroll_store' and payload.get('page_type') == 'payment_page':
        allowed = allowed | {'precise_scroll'}
    foreign = set(payload) - allowed - {'action'}
    if foreign:
        raise ValueError(f'{action} contains fields owned by another action: {", ".join(sorted(foreign))}')
    out = {key: payload[key] for key in allowed if key in payload}
    if not str(out.get('reason') or '').strip():
        raise ValueError(f'{action} requires non-empty reason')
    if out.get('page_type') not in PUBLIC_PAGE_TYPES:
        raise ValueError(f'{action} requires an actual QQMA page_type')
    if action == 'logout_account' and out['page_type'] == 'payment_page':
        raise ValueError('logout_account does not close checkout; use ordinary coordinate_click on the visible close control, inspect each fresh frame, and return to the garage before logout')
    if action == 'coordinate_click' and not re.fullmatch(r'R\d{1,2}C\d{1,2}(?::[1-4])?', str(out.get('grid_cell') or ''), re.I):
        raise ValueError('coordinate_click requires same-frame grid_cell RxxCyy with optional quadrant :1..4')
    if action == 'scroll_store':
        if 'grid_cell' in out and not re.fullmatch(r'R\d{1,2}C\d{1,2}(?::[1-4])?', str(out['grid_cell']), re.I):
            raise ValueError('scroll_store grid_cell must select a same-frame cell with optional quadrant :1..4')
        if payment_scroll and out['page_type'] == 'payment_page' and 'grid_cell' in out:
            raise ValueError('payment scroll uses the canonical authorization-page origin')
        is_payment = payment_scroll and out['page_type'] == 'payment_page'
        limit = 480 if is_payment else 1800
        delta = out.get('wheel_delta')
        if out['page_type'] != 'shop_page' and not is_payment:
            raise ValueError('scroll_store requires page_type=shop_page')
        if type(delta) is not int or not 0 < abs(delta) <= limit:
            raise ValueError(f'scroll_store requires a nonzero integer wheel_delta between -{limit} and {limit}')
        if 'precise_scroll' in out and not isinstance(out['precise_scroll'], bool):
            raise ValueError('precise_scroll must be boolean')
    return out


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
        if out.get('grid_cell'):
            bound_grid = _text(context.get('grid_json'))
            if not bound_grid:
                raise ValueError('coordinate scroll requires the current capture grid')
            out['grid_json'] = bound_grid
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
