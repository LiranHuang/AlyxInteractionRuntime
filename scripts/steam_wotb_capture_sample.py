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

from steam_wotb_window_placement import ensure_window_on_target_monitor


SCREEN_IDS = (
    "steam_library",
    "wotb_launching",
    "login_page",
    "loading_page",
    "lobby_page",
    "profile_page",
    "shop_page",
    "product_popup",
    "news_popup",
    "task_popup",
    "product_page",
    "product_detail_page",
    "payment_page",
    "human_verification_page",
    "training_room_page",
    "order_done",
    "unknown",
)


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
    screen_id: str
    image_path: str | None
    metadata_path: str | None
    capture_mode: str
    window_title: str | None
    window_rect: list[int] | None
    blockers: list[str]
    captured_at: str
    os_name: str


def find_window_rect(title_keyword: str) -> tuple[str, list[int]] | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import win32gui
    except Exception:
        return None

    keyword = title_keyword.lower()
    matches: list[tuple[str, list[int]]] = []

    def collect(hwnd: int, _: object) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd).strip()
        if not title or keyword not in title.lower():
            return
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        matches.append((title, [int(left), int(top), int(right - left), int(bottom - top)]))

    win32gui.EnumWindows(collect, None)
    return matches[0] if matches else None


def focus_window(title_keyword: str) -> None:
    if platform.system().lower() != "windows":
        return
    try:
        import win32con
        import win32gui
    except Exception:
        return

    keyword = title_keyword.lower()
    matches: list[int] = []

    def collect(hwnd: int, _: object) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        if keyword in win32gui.GetWindowText(hwnd).strip().lower():
            matches.append(hwnd)

    win32gui.EnumWindows(collect, None)
    if not matches:
        return
    win32gui.ShowWindow(matches[0], win32con.SW_RESTORE)
    ensure_window_on_target_monitor(matches[0])
    win32gui.BringWindowToTop(matches[0])
    win32gui.SetWindowPos(
        matches[0],
        win32con.HWND_TOPMOST,
        0,
        0,
        0,
        0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
    )
    try:
        win32gui.SetForegroundWindow(matches[0])
    except Exception:
        pass
    win32gui.SetWindowPos(
        matches[0],
        win32con.HWND_NOTOPMOST,
        0,
        0,
        0,
        0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
    )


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
    parser.add_argument("--screen-id", choices=SCREEN_IDS)
    parser.add_argument("--label", dest="screen_id", choices=SCREEN_IDS, help="Alias for --screen-id.")
    parser.add_argument("--output-dir", default="artifacts/steam_wotb_samples")
    parser.add_argument("--window-title-keyword", help="Optional window title keyword for window-only capture.")
    parser.add_argument("--note", default="", help="Optional human note saved in metadata.")
    args = parser.parse_args()
    if not args.screen_id:
        parser.error("--screen-id is required")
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
        match = find_window_rect(args.window_title_keyword)
        if match:
            window_title, window_rect = match
            capture_mode = "window"
            focus_window(args.window_title_keyword)
        else:
            blockers.append(f"No visible window matched title keyword: {args.window_title_keyword}")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    image_path = output_dir / f"{args.screen_id}_{timestamp}.png"
    metadata_path = output_dir / f"{args.screen_id}_{timestamp}.json"

    try:
        image = capture_image(window_rect)
        image.save(image_path)
        ok = True
    except Exception as exc:
        blockers.append(str(exc))
        ok = False

    report = CaptureReport(
        ok=ok,
        screen_id=args.screen_id,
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
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metadata, ensure_ascii=False, indent=2))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
