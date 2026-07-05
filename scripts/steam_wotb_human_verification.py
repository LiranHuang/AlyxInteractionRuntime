#!/usr/bin/env python3
"""Submit WOTB post-login human verification text.

Reads the verification code from stdin so the code is not placed in the
process list. Points are window-relative pixels from the current screenshot.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time


def require_windows() -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("steam_wotb_human_verification.py must run on Windows")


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


def focus_window(title_keyword: str):
    import win32con
    import win32gui

    keyword = title_keyword.lower()
    matches: list[int] = []

    def collect(hwnd: int, _: object) -> None:
        if win32gui.IsWindowVisible(hwnd) and keyword in win32gui.GetWindowText(hwnd).strip().lower():
            matches.append(hwnd)

    win32gui.EnumWindows(collect, None)
    if not matches:
        raise RuntimeError(f"window not found: {title_keyword}")
    hwnd = matches[0]
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    win32gui.BringWindowToTop(hwnd)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    return hwnd


def click_relative(hwnd: int, x: int, y: int) -> None:
    import win32api
    import win32con
    import win32gui

    left, top, _, _ = win32gui.GetWindowRect(hwnd)
    screen_point = (left + x, top + y)
    win32api.SetCursorPos(screen_point)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def press_ctrl_a() -> None:
    import win32api
    import win32con

    win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
    win32api.keybd_event(ord("A"), 0, 0, 0)
    win32api.keybd_event(ord("A"), 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)


def press_backspace() -> None:
    import win32api
    import win32con

    win32api.keybd_event(win32con.VK_BACK, 0, 0, 0)
    win32api.keybd_event(win32con.VK_BACK, 0, win32con.KEYEVENTF_KEYUP, 0)


def type_wm_char_text(hwnd: int, text: str) -> None:
    import win32con
    import win32gui

    for char in text:
        win32gui.SendMessage(hwnd, win32con.WM_CHAR, ord(char), 0)
        time.sleep(0.02)


def parse_point(value: str, *, name: str) -> tuple[int, int]:
    parts = [part.strip() for part in str(value or "").split(",", 1)]
    if len(parts) != 2:
        raise RuntimeError(f"{name} must be x,y")
    try:
        return int(round(float(parts[0]))), int(round(float(parts[1])))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be numeric x,y") from exc


def read_verification_text() -> str:
    text = sys.stdin.read().strip()
    if not text:
        raise RuntimeError("verification text is required on stdin")
    return text


def main() -> int:
    require_windows()
    enable_dpi_awareness()
    parser = argparse.ArgumentParser()
    parser.add_argument("--window-title-keyword", default="Blitz")
    parser.add_argument("--input-point", required=True)
    parser.add_argument("--confirm-button-point", required=True)
    args = parser.parse_args()

    code = read_verification_text()
    input_point = parse_point(args.input_point, name="input-point")
    confirm_point = parse_point(args.confirm_button_point, name="confirm-button-point")
    hwnd = focus_window(args.window_title_keyword)

    click_relative(hwnd, *input_point)
    time.sleep(0.12)
    press_ctrl_a()
    time.sleep(0.04)
    press_backspace()
    time.sleep(0.04)
    type_wm_char_text(hwnd, code)
    time.sleep(0.16)
    click_relative(hwnd, *confirm_point)
    print(json.dumps({"ok": True, "submitted": True}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
