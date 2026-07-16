#!/usr/bin/env python3
"""Capture named M1 screen samples for Steam WOTB recognition.

This script only captures screenshots. It does not click, type, log in, or
perform payment actions.
"""

from __future__ import annotations

import argparse
import json
import platform
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


PAGE_TYPES = (
    "steam_library",
    "wotb_launching",
    "login_page",
    "loading_page",
    "lobby_page",
    "profile_page",
    "shop_page",
    "product_detail_page",
    "news_popup",
    "task_popup",
    "payment_page",
    "human_verification_page",
    "training_room_page",
    "order_done",
    "unknown",
)


def artifact_prefix(page_type: str) -> str:
    normalized = str(page_type or "").strip() or "unknown"
    if normalized == "unknown":
        return "raw_observation"
    return normalized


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


@dataclass
class CaptureReport:
    ok: bool
    page_type: str
    image_path: str | None
    metadata_path: str | None
    capture_mode: str
    window_title: str | None
    window_rect: list[int] | None
    blockers: list[str]
    captured_at: str
    os_name: str


def _window_rect_from_hwnd(hwnd: int) -> list[int] | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import win32gui
    except Exception:
        return None
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    except Exception:
        return None
    return [int(left), int(top), int(right - left), int(bottom - top)]


def find_window(title_keyword: str) -> tuple[int, str] | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import win32gui
    except Exception:
        return None

    keyword = title_keyword.lower()
    matches: list[tuple[int, str]] = []

    def collect(hwnd: int, _: object) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd).strip()
        if not title or keyword not in title.lower():
            return
        matches.append((hwnd, title))

    win32gui.EnumWindows(collect, None)
    return matches[0] if matches else None


def focus_window(title_keyword: str) -> int | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import win32con
        import win32gui
    except Exception:
        return None

    match = find_window(title_keyword)
    if not match:
        return None
    hwnd, _title = match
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
    return hwnd


def capture_image(window_rect: list[int] | None):
    try:
        from PIL import ImageGrab
    except Exception as exc:
        raise RuntimeError(f"PIL ImageGrab unavailable: {exc}") from exc

    if window_rect:
        x, y, width, height = window_rect
        return ImageGrab.grab(bbox=(x, y, x + width, y + height))
    return ImageGrab.grab()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Capture a named Steam/WOTB page sample.")
    parser.add_argument("--page-type", choices=PAGE_TYPES)
    parser.add_argument("--label", dest="page_type", choices=PAGE_TYPES, help="Alias for --page-type.")
    parser.add_argument("--output-dir", default="artifacts/steam_wotb_samples")
    parser.add_argument("--window-title-keyword", help="Optional window title keyword for window-only capture.")
    parser.add_argument("--note", default="", help="Optional human note saved in metadata.")
    args = parser.parse_args()
    if not args.page_type:
        parser.error("--page-type is required")
    return args


def main() -> int:
    enable_dpi_awareness()
    args = parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    blockers: list[str] = []
    window_title = None
    window_rect = None
    capture_mode = "fullscreen"

    if args.window_title_keyword:
        match = find_window(args.window_title_keyword)
        if match:
            _hwnd, window_title = match
            capture_mode = "window"
            focused_hwnd = focus_window(args.window_title_keyword)
            window_rect = _window_rect_from_hwnd(focused_hwnd or _hwnd)
        else:
            blockers.append(f"No visible window matched title keyword: {args.window_title_keyword}")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = artifact_prefix(args.page_type)
    image_path = output_dir / f"{prefix}_{timestamp}.png"
    metadata_path = output_dir / f"{prefix}_{timestamp}.json"

    try:
        image = capture_image(window_rect)
        image.save(image_path)
        ok = True
    except Exception as exc:
        blockers.append(str(exc))
        ok = False

    report = CaptureReport(
        ok=ok,
        page_type=args.page_type,
        image_path=str(image_path) if ok else None,
        metadata_path=str(metadata_path),
        capture_mode=capture_mode,
        window_title=window_title,
        window_rect=window_rect,
        blockers=blockers,
        captured_at=datetime.now(timezone.utc).isoformat(),
        os_name=platform.system(),
    )

    metadata = asdict(report)
    metadata["note"] = args.note
    metadata["artifact_prefix"] = prefix
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metadata, ensure_ascii=False, indent=2))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
