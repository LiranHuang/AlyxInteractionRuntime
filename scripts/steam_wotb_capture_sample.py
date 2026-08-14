#!/usr/bin/env python3
"""Capture named M1 screen samples for Steam WOTB recognition.

This script only captures screenshots. It does not click, type, log in, or
perform payment actions.
"""

from __future__ import annotations

import argparse
import json
import platform
import time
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
    "push_product_page",
    "product_popup",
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
    client_rect_in_window: list[int] | None
    blockers: list[str]
    captured_at: str
    os_name: str
    focus_window_elapsed_ms: float | None
    image_grab_elapsed_ms: float | None
    image_save_elapsed_ms: float | None
    metadata_write_elapsed_ms: float | None
    total_elapsed_ms: float | None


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


def _client_rect_in_window_from_hwnd(hwnd: int) -> list[int] | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import win32gui
    except Exception:
        return None
    try:
        window_left, window_top, _right, _bottom = win32gui.GetWindowRect(hwnd)
        client_left, client_top, client_right, client_bottom = win32gui.GetClientRect(hwnd)
        screen_left, screen_top = win32gui.ClientToScreen(hwnd, (client_left, client_top))
        screen_right, screen_bottom = win32gui.ClientToScreen(hwnd, (client_right, client_bottom))
    except Exception:
        return None
    return [
        int(screen_left - window_left),
        int(screen_top - window_top),
        int(screen_right - screen_left),
        int(screen_bottom - screen_top),
    ]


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


def capture_page_sample(
    *,
    page_type: str,
    output_dir: Path,
    window_title_keyword: str | None = None,
    note: str = "",
) -> dict[str, object]:
    total_started = time.perf_counter()
    enable_dpi_awareness()
    output_dir.mkdir(parents=True, exist_ok=True)

    blockers: list[str] = []
    window_title = None
    window_rect = None
    client_rect_in_window = None
    capture_mode = "fullscreen"
    focus_window_elapsed_ms: float | None = None
    image_grab_elapsed_ms: float | None = None
    image_save_elapsed_ms: float | None = None
    metadata_write_elapsed_ms: float | None = None

    if window_title_keyword:
        match = find_window(window_title_keyword)
        if match:
            _hwnd, window_title = match
            capture_mode = "window"
            focus_started = time.perf_counter()
            focused_hwnd = focus_window(window_title_keyword)
            focus_window_elapsed_ms = round((time.perf_counter() - focus_started) * 1000.0, 1)
            capture_hwnd = focused_hwnd or _hwnd
            window_rect = _window_rect_from_hwnd(capture_hwnd)
            client_rect_in_window = _client_rect_in_window_from_hwnd(capture_hwnd)
        else:
            blockers.append(f"No visible window matched title keyword: {window_title_keyword}")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = artifact_prefix(page_type)
    image_path = output_dir / f"{prefix}_{timestamp}.png"
    metadata_path = output_dir / f"{prefix}_{timestamp}.json"

    try:
        image_grab_started = time.perf_counter()
        image = capture_image(window_rect)
        image_grab_elapsed_ms = round((time.perf_counter() - image_grab_started) * 1000.0, 1)
        image_save_started = time.perf_counter()
        image.save(image_path)
        image_save_elapsed_ms = round((time.perf_counter() - image_save_started) * 1000.0, 1)
        ok = True
    except Exception as exc:
        blockers.append(str(exc))
        ok = False

    report = CaptureReport(
        ok=ok,
        page_type=page_type,
        image_path=str(image_path) if ok else None,
        metadata_path=str(metadata_path),
        capture_mode=capture_mode,
        window_title=window_title,
        window_rect=window_rect,
        client_rect_in_window=client_rect_in_window,
        blockers=blockers,
        captured_at=datetime.now(timezone.utc).isoformat(),
        os_name=platform.system(),
        focus_window_elapsed_ms=focus_window_elapsed_ms,
        image_grab_elapsed_ms=image_grab_elapsed_ms,
        image_save_elapsed_ms=image_save_elapsed_ms,
        metadata_write_elapsed_ms=None,
        total_elapsed_ms=None,
    )

    metadata = asdict(report)
    metadata["note"] = note
    metadata["artifact_prefix"] = prefix
    metadata_write_started = time.perf_counter()
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    metadata_write_elapsed_ms = round((time.perf_counter() - metadata_write_started) * 1000.0, 1)
    metadata["metadata_write_elapsed_ms"] = metadata_write_elapsed_ms
    metadata["total_elapsed_ms"] = round((time.perf_counter() - total_started) * 1000.0, 1)
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return metadata


def main() -> int:
    args = parse_args()
    metadata = capture_page_sample(
        page_type=args.page_type,
        output_dir=Path(args.output_dir),
        window_title_keyword=args.window_title_keyword,
        note=args.note,
    )
    print(json.dumps(metadata, ensure_ascii=False, indent=2))
    return 0 if bool(metadata.get("ok")) else 2


if __name__ == "__main__":
    raise SystemExit(main())
