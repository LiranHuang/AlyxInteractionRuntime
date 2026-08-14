#!/usr/bin/env python3
"""Build a guarded M2 action plan for Steam WOTB visual control.

Default mode is planning only. It maps a grid cell to window coordinates and
refuses payment, purchase, and gold-only product actions. Optional execution is
available only for explicitly allowed non-payment clicks.
"""

from __future__ import annotations

import argparse
import json
import platform
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path


FORBIDDEN_PAGE_TYPES = {"payment_page", "order_done"}
FORBIDDEN_ACTION_TERMS = (
    "buy",
    "purchase",
    "pay",
    "payment",
    "checkout",
    "authorize",
    "购买",
    "付款",
    "支付",
    "订单",
)
LOGIN_ACTION_TERMS = ("login", "sign in", "signin", "登录", "登陆")
GOLD_ONLY_TERMS = ("gold purchase", "金币购买", "金币", "gold")
USD_TERMS = ("usd", "us$", "$", "dollar", "美元", "现金")
POPUP_DISMISS_ACTION_TERMS = ("dismiss_popup", "close_popup", "close_x", "close_news_popup")


@dataclass
class ActionPlan:
    ok: bool
    dry_run: bool
    action: str
    cell_id: str | None
    relative_center: list[int] | None
    coordinate_origin_offset: list[int]
    absolute_point: list[int] | None
    page_type: str
    blockers: list[str] = field(default_factory=list)
    planned_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def enable_dpi_awareness() -> None:
    if platform.system().lower() != "windows":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            return


def _cell_spec_parts(cell_id: str) -> tuple[str, int | None]:
    raw = str(cell_id or "").strip().upper()
    if not raw:
        return "", None
    base, sep, suffix = raw.partition(":")
    if not sep:
        return base, None
    try:
        quadrant = int(suffix)
    except ValueError:
        return base, 0
    if quadrant not in {1, 2, 3, 4}:
        return base, 0
    return base, quadrant


def _cell_center(cell: dict, quadrant: int | None) -> list[int] | None:
    if quadrant is None:
        center = cell.get("center")
        if isinstance(center, list) and len(center) == 2:
            return [int(center[0]), int(center[1])]
        return None
    if quadrant not in {1, 2, 3, 4}:
        return None
    rect = cell.get("rect")
    if not isinstance(rect, list) or len(rect) != 4:
        return None
    left, top, width, height = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
    x_factor = 0.25 if quadrant in {1, 3} else 0.75
    y_factor = 0.25 if quadrant in {1, 2} else 0.75
    return [round(left + width * x_factor), round(top + height * y_factor)]


def find_cell(grid: dict, cell_id: str) -> dict | None:
    base_cell_id, quadrant = _cell_spec_parts(cell_id)
    if not base_cell_id:
        return None
    for cell in grid.get("cells") or []:
        if str(cell.get("id") or "").strip().upper() != base_cell_id:
            continue
        mapped = dict(cell)
        center = _cell_center(mapped, quadrant)
        if center:
            mapped["center"] = center
        return mapped
    return None


def coordinate_origin_offset(grid: dict) -> list[int]:
    raw = grid.get("coordinate_origin_offset") if isinstance(grid, dict) else None
    if not isinstance(raw, list) or len(raw) != 2:
        return [0, 0]
    try:
        x = int(raw[0])
        y = int(raw[1])
    except (TypeError, ValueError):
        return [0, 0]
    return [max(0, x), max(0, y)]


def joined_metadata_text(metadata: dict, action: str) -> str:
    fields = [
        action,
        metadata.get("page_type"),
        metadata.get("note"),
        metadata.get("product_name"),
        metadata.get("price_text"),
        metadata.get("currency"),
    ]
    return " ".join(str(field) for field in fields if field is not None).lower()


def joined_action_screen_text(metadata: dict, action: str) -> str:
    fields = [
        action,
        metadata.get("page_type"),
    ]
    return " ".join(str(field) for field in fields if field is not None).lower()


def has_any(text: str, terms: tuple[str, ...]) -> bool:
    return any(term in text for term in terms)


def is_popup_dismiss_action(action: str) -> bool:
    return has_any(str(action or "").lower(), POPUP_DISMISS_ACTION_TERMS)


def validate_plan(action: str, metadata: dict, allow_login_clicks: bool = False) -> list[str]:
    blockers: list[str] = []
    page_type = str(metadata.get("page_type") or "unknown")
    text = joined_metadata_text(metadata, action)
    action_screen_text = joined_action_screen_text(metadata, action)
    dismiss_popup = is_popup_dismiss_action(action)
    payment_surface = page_type == "payment_page"
    login_surface = page_type == "login_page"
    product_surface = page_type == "product_detail_page"

    if page_type in FORBIDDEN_PAGE_TYPES or payment_surface:
        blockers.append(f"screen is forbidden for action planning: {page_type}")
    if not allow_login_clicks and (login_surface or has_any(action_screen_text, LOGIN_ACTION_TERMS)):
        blockers.append("login action requires --allow-login-clicks")
    if has_any(text, FORBIDDEN_ACTION_TERMS):
        blockers.append("action text contains purchase/payment term")
    if has_any(text, GOLD_ONLY_TERMS) and not has_any(text, USD_TERMS):
        blockers.append("gold-only product action is forbidden")
    if (page_type == "product_detail_page" or product_surface) and not dismiss_popup and not has_any(text, USD_TERMS):
        blockers.append("product_detail_page action requires USD/cash anchor")
    return blockers


def absolute_point(
    metadata: dict,
    relative_center: list[int] | None,
    origin_offset: list[int] | None = None,
) -> list[int] | None:
    if not relative_center:
        return None
    rect = metadata.get("window_rect")
    if not rect or len(rect) < 2:
        return None
    offset = origin_offset if isinstance(origin_offset, list) and len(origin_offset) == 2 else [0, 0]
    return [
        int(rect[0]) + int(offset[0]) + int(relative_center[0]),
        int(rect[1]) + int(offset[1]) + int(relative_center[1]),
    ]


def execute_click(point: list[int]) -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("execution requires Windows")
    import win32api
    import win32con

    win32api.SetCursorPos((int(point[0]), int(point[1])))
    time.sleep(0.08)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.05)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def focus_window(title: str | None) -> None:
    if platform.system().lower() != "windows" or not title:
        return
    import win32con
    import win32gui

    target = title.lower()
    matches: list[int] = []

    def collect(hwnd: int, _: object) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        if target in win32gui.GetWindowText(hwnd).strip().lower():
            matches.append(hwnd)

    win32gui.EnumWindows(collect, None)
    if not matches:
        raise RuntimeError(f"target window not found before click: {title}")
    hwnd = matches[0]
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    win32gui.BringWindowToTop(hwnd)
    win32gui.SetWindowPos(
        hwnd,
        win32con.HWND_TOPMOST,
        0,
        0,
        0,
        0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
    )
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    win32gui.SetWindowPos(
        hwnd,
        win32con.HWND_NOTOPMOST,
        0,
        0,
        0,
        0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
    )


def parse_relative_point(value: str | None) -> list[int] | None:
    if not value:
        return None
    parts = [part.strip() for part in value.split(",")]
    if len(parts) != 2:
        raise ValueError("--relative-point must be formatted as X,Y")
    return [int(parts[0]), int(parts[1])]


def build_plan(
    action: str,
    cell_id: str | None,
    grid: dict,
    metadata: dict,
    dry_run: bool,
    relative_point: list[int] | None = None,
    allow_login_clicks: bool = False,
) -> ActionPlan:
    blockers = validate_plan(action, metadata, allow_login_clicks=allow_login_clicks)
    cell = find_cell(grid, cell_id) if cell_id else None
    if cell_id and not cell:
        blockers.append(f"grid cell not found: {cell_id}")
    if not cell_id and not relative_point:
        blockers.append("either --cell or --relative-point is required")
    relative_center = relative_point or (cell.get("center") if cell else None)
    origin_offset = coordinate_origin_offset(grid) if cell_id else [0, 0]
    point = absolute_point(metadata, relative_center, origin_offset=origin_offset)
    if relative_center and not point:
        blockers.append("sample metadata has no window_rect for absolute coordinate mapping")

    return ActionPlan(
        ok=not blockers,
        dry_run=dry_run,
        action=action,
        cell_id=cell_id,
        relative_center=relative_center,
        coordinate_origin_offset=origin_offset,
        absolute_point=point,
        page_type=str(metadata.get("page_type") or "unknown"),
        blockers=blockers,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a guarded Steam WOTB M2 visual action plan.")
    parser.add_argument("--grid-json", required=True)
    parser.add_argument("--sample-metadata", required=True)
    parser.add_argument("--cell", help="Grid cell id. Supports quadrant suffix RxxCyy:1..4 where 1=top-left, 2=top-right, 3=bottom-left, 4=bottom-right.")
    parser.add_argument("--relative-point", help="Window-relative X,Y point for precise non-payment UI controls.")
    parser.add_argument("--action", required=True, help="Human action label, e.g. open_shop_tab.")
    parser.add_argument("--output", default="artifacts/steam_wotb_action_plan_latest.json")
    parser.add_argument("--execute", action="store_true", help="Execute the guarded non-payment click.")
    parser.add_argument("--allow-non-payment-clicks", action="store_true")
    parser.add_argument("--allow-login-clicks", action="store_true")
    return parser.parse_args()


def main() -> int:
    enable_dpi_awareness()
    args = parse_args()
    dry_run = not args.execute
    relative_point = parse_relative_point(args.relative_point)
    metadata = load_json(Path(args.sample_metadata))
    plan = build_plan(
        action=args.action,
        cell_id=args.cell,
        grid=load_json(Path(args.grid_json)),
        metadata=metadata,
        dry_run=dry_run,
        relative_point=relative_point,
        allow_login_clicks=args.allow_login_clicks,
    )

    if args.execute and not args.allow_non_payment_clicks:
        plan.ok = False
        plan.blockers.append("execution requires --allow-non-payment-clicks")
    if args.execute and plan.ok:
        try:
            focus_window(str(metadata.get("window_title") or ""))
            execute_click(plan.absolute_point or [])
        except Exception as exc:
            plan.ok = False
            plan.blockers.append(str(exc))

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(plan)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if plan.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
