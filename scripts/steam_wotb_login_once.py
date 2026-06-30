#!/usr/bin/env python3
"""Submit the visible WOTB login form once.

Reads credentials from stdin so they are not passed as command-line arguments.
The login form is located from the current screenshot instead of fixed points:
the script first looks for the red error outlines and then falls back to the
two dark input bars and green login button on the WOTB login page. The default
input path is the successful Unity-compatible path: WM_CHAR messages sent to
the detected fields.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path


DEFAULT_WM_CHAR_DELAY_SECONDS = 0.015
DEFAULT_KEY_DELAY_SECONDS = 0.002
DEFAULT_CLICK_SETTLE_SECONDS = 0.06
DEFAULT_FIELD_FOCUS_SETTLE_SECONDS = 0.18
DEFAULT_FIELD_SWITCH_SETTLE_SECONDS = 0.75
DEFAULT_PASSWORD_FIELD_FOCUS_SETTLE_SECONDS = 0.75
DEFAULT_AFTER_EMAIL_INPUT_SETTLE_SECONDS = 5.0
DEFAULT_BEFORE_LOGIN_SUBMIT_SECONDS = 5.0
LOGIN_FORM_EXIT_STABLE_MISSES = 3


def require_windows() -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("steam_wotb_login_once.py must run on Windows")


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
        if not win32gui.IsWindowVisible(hwnd):
            return
        if keyword in win32gui.GetWindowText(hwnd).strip().lower():
            matches.append(hwnd)

    win32gui.EnumWindows(collect, None)
    if not matches:
        raise RuntimeError(f"window not found: {title_keyword}")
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
    client_x, client_y = win32gui.ScreenToClient(hwnd, screen_point)
    lparam = (client_y << 16) | (client_x & 0xFFFF)
    win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
    win32gui.PostMessage(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lparam)
    win32gui.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, lparam)


@dataclass
class LoginTiming:
    steps_ms: dict[str, float]
    started_at: float

    @classmethod
    def start(cls) -> "LoginTiming":
        return cls(steps_ms={}, started_at=time.perf_counter())

    def mark(self, name: str, started_at: float) -> None:
        self.steps_ms[name] = round((time.perf_counter() - started_at) * 1000, 1)

    def as_report(
        self,
        *,
        controls: "LoginControls | None",
        input_mode: str | None,
        submitted: bool,
        login_form_exited: bool | None = None,
        already_authenticated: bool = False,
    ) -> dict[str, object]:
        return {
            "ok": True,
            "submitted": submitted,
            "login_form_exited": login_form_exited,
            "already_authenticated": already_authenticated,
            "input_mode": input_mode,
            "controls_method": controls.method if controls else None,
            "controls": controls_report(controls),
            "total_ms": round((time.perf_counter() - self.started_at) * 1000, 1),
            "steps_ms": self.steps_ms,
        }


def write_timing_report(path: str | None, report: dict[str, object]) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def rect_report(rect: "Rect") -> dict[str, object]:
    return {
        "rect": asdict(rect),
        "center": rect.center,
    }


def controls_report(controls: "LoginControls | None") -> dict[str, object] | None:
    if controls is None:
        return None
    return {
        "method": controls.method,
        "email": rect_report(controls.email),
        "password": rect_report(controls.password),
        "login_button": rect_report(controls.login_button),
    }


def write_agent_review_packet(
    path: str | None,
    *,
    image,
    reason: str,
    timing: "LoginTiming",
    controls: "LoginControls | None" = None,
    input_mode: str | None = None,
    submitted: bool = False,
    login_form_exited: bool | None = None,
) -> None:
    """Write an explicit artifact for agent-side visual review.

    This is intentionally opt-in because login screenshots can contain a
    visible email address. It does not change the default execution path.
    """
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    screenshot_path = target.with_suffix(".png")
    image.save(screenshot_path)
    packet = {
        "agent_review_required": True,
        "reason": reason,
        "main_path": "pixel_control_detection_then_wm_char_input",
        "agent_role": "visual_review_only_not_default_click_executor",
        "screenshot_path": str(screenshot_path),
        "sensitive_capture_note": "May contain a visible email address; do not attach to broad reports.",
        "controls": controls_report(controls),
        "timing": timing.as_report(
            controls=controls,
            input_mode=input_mode,
            submitted=submitted,
            login_form_exited=login_form_exited,
        ),
    }
    target.write_text(json.dumps(packet, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def capture_window_image(hwnd: int):
    import win32gui
    from PIL import ImageGrab

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    return ImageGrab.grab(bbox=(left, top, right, bottom)).convert("RGB")


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left + 1

    @property
    def height(self) -> int:
        return self.bottom - self.top + 1

    @property
    def center(self) -> list[int]:
        return [(self.left + self.right) // 2, (self.top + self.bottom) // 2]


@dataclass(frozen=True)
class LoginControls:
    email: Rect
    password: Rect
    login_button: Rect
    method: str


def field_text_anchor(rect: Rect) -> list[int]:
    return [rect.left + min(260, rect.width - 80), rect.center[1]]


def merge_y_intervals(
    rows: list[tuple[int, int, int]],
    *,
    gap: int,
) -> list[Rect]:
    if not rows:
        return []

    rows = sorted(rows)
    groups: list[list[int]] = []
    for y, left, right in rows:
        if not groups or y > groups[-1][1] + gap:
            groups.append([y, y, left, right])
            continue
        groups[-1][1] = y
        groups[-1][2] = min(groups[-1][2], left)
        groups[-1][3] = max(groups[-1][3], right)
    return [Rect(left, top, right, bottom) for top, bottom, left, right in groups]


def row_runs_for_color(image, predicate, *, min_width: int, roi: tuple[int, int, int, int]) -> list[tuple[int, int, int]]:
    pixels = image.load()
    left, top, right, bottom = roi
    rows: list[tuple[int, int, int]] = []
    for y in range(top, bottom):
        start: int | None = None
        for x in range(left, right):
            matched = predicate(pixels[x, y])
            if matched and start is None:
                start = x
            if (not matched or x == right - 1) and start is not None:
                end = x - 1 if not matched else x
                if end - start + 1 >= min_width:
                    rows.append((y, start, end))
                start = None
    return rows


def components_for_color(image, predicate, *, roi: tuple[int, int, int, int]) -> list[tuple[Rect, int]]:
    pixels = image.load()
    left, top, right, bottom = roi
    roi_width = right - left
    roi_height = bottom - top
    visited = bytearray(roi_width * roi_height)
    components: list[tuple[Rect, int]] = []

    def index(x: int, y: int) -> int:
        return (y - top) * roi_width + (x - left)

    for y in range(top, bottom):
        for x in range(left, right):
            idx = index(x, y)
            if visited[idx] or not predicate(pixels[x, y]):
                continue
            visited[idx] = 1
            stack = [(x, y)]
            min_x = max_x = x
            min_y = max_y = y
            count = 0
            while stack:
                cur_x, cur_y = stack.pop()
                count += 1
                min_x = min(min_x, cur_x)
                max_x = max(max_x, cur_x)
                min_y = min(min_y, cur_y)
                max_y = max(max_y, cur_y)
                for next_x, next_y in (
                    (cur_x - 1, cur_y),
                    (cur_x + 1, cur_y),
                    (cur_x, cur_y - 1),
                    (cur_x, cur_y + 1),
                ):
                    if next_x < left or next_x >= right or next_y < top or next_y >= bottom:
                        continue
                    next_idx = index(next_x, next_y)
                    if visited[next_idx] or not predicate(pixels[next_x, next_y]):
                        continue
                    visited[next_idx] = 1
                    stack.append((next_x, next_y))
            components.append((Rect(min_x, min_y, max_x, max_y), count))
    return components


def detect_red_input_boxes(image) -> list[Rect]:
    width, height = image.size
    roi = (int(width * 0.20), int(height * 0.35), int(width * 0.82), int(height * 0.68))
    min_box_width = max(180, int(width * 0.12))

    def is_error_red(rgb: tuple[int, int, int]) -> bool:
        red, green, blue = rgb
        return red >= 160 and green <= 80 and blue <= 80 and red > green * 2

    boxes = [
        rect
        for rect, count in components_for_color(image, is_error_red, roi=roi)
        if rect.width >= min_box_width and 40 <= rect.height <= 130 and count >= min_box_width
    ]
    return sorted(boxes, key=lambda rect: rect.top)[:2]


def detect_dark_input_boxes(image) -> list[Rect]:
    width, height = image.size
    roi = (int(width * 0.20), int(height * 0.35), int(width * 0.82), int(height * 0.68))
    min_box_width = max(180, int(width * 0.12))

    def is_input_dark(rgb: tuple[int, int, int]) -> bool:
        red, green, blue = rgb
        luminance = (red + green + blue) // 3
        return luminance < 75 and max(rgb) - min(rgb) < 55

    candidate_rows: list[tuple[int, int, int]] = []
    for y, left, right in row_runs_for_color(image, is_input_dark, min_width=min_box_width, roi=roi):
        run_width = right - left + 1
        run_center = (left + right) / 2
        if min_box_width <= run_width <= int(width * 0.45) and abs(run_center - width / 2) < width * 0.16:
            candidate_rows.append((y, left, right))

    primitives = [
        rect
        for rect in merge_y_intervals(candidate_rows, gap=20)
        if rect.width >= min_box_width and 20 <= rect.height <= 100
    ]
    primitives = sorted(primitives, key=lambda rect: rect.top)

    if len(primitives) >= 4:
        first = primitives[0]
        second = primitives[1]
        third = primitives[2]
        fourth = primitives[3]
        return [
            Rect(min(first.left, second.left), first.top, max(first.right, second.right), second.bottom),
            Rect(min(third.left, fourth.left), third.top, max(third.right, fourth.right), fourth.bottom),
        ]
    return primitives[:2]


def detect_login_button(image) -> Rect | None:
    width, height = image.size
    roi = (int(width * 0.20), int(height * 0.45), int(width * 0.82), int(height * 0.78))
    min_button_width = max(180, int(width * 0.12))

    def is_login_green(rgb: tuple[int, int, int]) -> bool:
        red, green, blue = rgb
        return green >= 95 and red <= 110 and blue <= 110 and green > red + 35

    rows = row_runs_for_color(image, is_login_green, min_width=min_button_width, roi=roi)
    boxes = [
        rect
        for rect in merge_y_intervals(rows, gap=40)
        if rect.width >= min_button_width and 45 <= rect.height <= 120
    ]
    if not boxes:
        return None
    return sorted(boxes, key=lambda rect: rect.width * rect.height, reverse=True)[0]


def input_boxes_from_login_button(button: Rect, image_height: int) -> list[Rect]:
    field_height = max(55, min(70, button.height))
    gap = max(18, min(26, field_height // 3))
    password_bottom = max(0, button.top - gap - 1)
    password_top = max(0, password_bottom - field_height + 1)
    email_bottom = max(0, password_top - gap - 1)
    email_top = max(0, email_bottom - field_height + 1)
    right = button.right
    left = button.left
    bottom_limit = image_height - 1
    return [
        Rect(left, email_top, right, min(email_bottom, bottom_limit)),
        Rect(left, password_top, right, min(password_bottom, bottom_limit)),
    ]


def detect_login_controls(image) -> LoginControls:
    button = detect_login_button(image)
    fields = detect_red_input_boxes(image)
    method = "red_error_outline"
    if len(fields) < 2:
        fields = detect_dark_input_boxes(image)
        method = "dark_input_bars"
        if len(fields) >= 2 and fields[1].right > fields[0].right + 80:
            fields[1] = Rect(fields[0].left, fields[1].top, fields[0].right, fields[1].bottom)
        password_overlaps_button = (
            button is not None
            and len(fields) >= 2
            and fields[1].bottom >= button.top - max(8, button.height // 8)
        )
        if button is not None and (len(fields) < 2 or max(fields[0].height, fields[1].height) < 40 or password_overlaps_button):
            fields = input_boxes_from_login_button(button, image.size[1])
            method = "dark_input_bars_button_geometry"

    if len(fields) >= 2 and fields[1].height < max(60, int(fields[0].height * 0.75)):
        fields[1] = Rect(
            fields[0].left,
            fields[1].top,
            fields[0].right,
            min(image.size[1] - 1, fields[1].top + fields[0].height - 1),
        )
        if method == "dark_input_bars" and button is not None and fields[1].bottom >= button.top - max(8, button.height // 8):
            fields = input_boxes_from_login_button(button, image.size[1])
            method = "dark_input_bars_button_geometry"

    if len(fields) < 2 or button is None:
        raise RuntimeError(
            "login controls not detected: "
            f"fields={len(fields)} button={'yes' if button else 'no'}"
        )
    return LoginControls(email=fields[0], password=fields[1], login_button=button, method=method)


def has_top_right_green_shop_cart(image) -> bool:
    width, height = image.size
    crop = image.convert("RGB").crop((round(width * 0.88), 0, width, round(height * 0.16)))
    green_pixels = 0
    for red, green, blue in crop.getdata():
        if green > 130 and red < 80 and blue < 100:
            green_pixels += 1
    return green_pixels > 1500


def has_top_left_close_x(image) -> bool:
    crop = image.convert("RGB").crop((0, 0, min(image.size[0], 220), min(image.size[1], 220)))
    pixels = crop.load()
    bright: set[tuple[int, int]] = set()
    for y in range(crop.height):
        for x in range(crop.width):
            red, green, blue = pixels[x, y]
            if red >= 210 and green >= 210 and blue >= 210 and max(red, green, blue) - min(red, green, blue) <= 35:
                bright.add((x, y))
    if len(bright) < 25:
        return False
    for center_x in range(45, min(145, crop.width - 15)):
        for center_y in range(55, min(155, crop.height - 15)):
            diag_a = 0
            diag_b = 0
            for offset in range(-18, 19):
                if (center_x + offset, center_y + offset) in bright:
                    diag_a += 1
                if (center_x + offset, center_y - offset) in bright:
                    diag_b += 1
            if diag_a >= 10 and diag_b >= 10:
                return True
    return False


def press_ctrl_a() -> None:
    import win32api
    import win32con

    win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
    win32api.keybd_event(ord("A"), 0, 0, 0)
    win32api.keybd_event(ord("A"), 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)


def press_tab() -> None:
    import win32api
    import win32con

    win32api.keybd_event(win32con.VK_TAB, 0, 0, 0)
    win32api.keybd_event(win32con.VK_TAB, 0, win32con.KEYEVENTF_KEYUP, 0)


def press_backspace(repeat: int = 1, *, delay_seconds: float = DEFAULT_KEY_DELAY_SECONDS) -> None:
    import win32api
    import win32con

    for _ in range(repeat):
        win32api.keybd_event(win32con.VK_BACK, 0, 0, 0)
        win32api.keybd_event(win32con.VK_BACK, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(delay_seconds)


def paste_text(text: str) -> None:
    import win32api
    import win32clipboard
    import win32con

    try:
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        type_text(text)
        return

    time.sleep(0.05)
    win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
    win32api.keybd_event(ord("V"), 0, 0, 0)
    win32api.keybd_event(ord("V"), 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)

    try:
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        return


def type_text(text: str) -> None:
    try:
        type_unicode_text(text)
        return
    except Exception:
        pass
    type_virtual_key_text(text)


def type_unicode_text(text: str) -> None:
    import ctypes

    user32 = ctypes.windll.user32
    input_keyboard = 1
    keyeventf_keyup = 0x0002
    keyeventf_unicode = 0x0004

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class INPUTUNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("union", INPUTUNION)]

    for char in text:
        scan = ord(char)
        down = INPUT(type=input_keyboard, union=INPUTUNION(ki=KEYBDINPUT(0, scan, keyeventf_unicode, 0, None)))
        up = INPUT(
            type=input_keyboard,
            union=INPUTUNION(ki=KEYBDINPUT(0, scan, keyeventf_unicode | keyeventf_keyup, 0, None)),
        )
        sent = user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
        sent += user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))
        if sent != 2:
            raise RuntimeError("SendInput unicode typing failed")
        time.sleep(0.03)


def type_virtual_key_text(text: str) -> None:
    import win32api
    import win32con

    special = {
        ".": 0xBE,
        "-": 0xBD,
        "_": (0xBD, True),
        "@": (ord("2"), True),
    }

    for char in text:
        shift = False
        if char.isalpha():
            key = ord(char.upper())
            shift = char.isupper()
        elif char.isdigit():
            key = ord(char)
        elif char in special:
            mapped = special[char]
            if isinstance(mapped, tuple):
                key, shift = mapped
            else:
                key = mapped
        else:
            raise RuntimeError(f"unsupported character for direct typing: {char!r}")

        if shift:
            win32api.keybd_event(win32con.VK_SHIFT, 0, 0, 0)
        win32api.keybd_event(key, 0, 0, 0)
        win32api.keybd_event(key, 0, win32con.KEYEVENTF_KEYUP, 0)
        if shift:
            win32api.keybd_event(win32con.VK_SHIFT, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.03)


def type_wm_char_text(hwnd: int, text: str, *, delay_seconds: float = DEFAULT_WM_CHAR_DELAY_SECONDS) -> None:
    import win32con
    import win32gui

    for char in text:
        win32gui.SendMessage(hwnd, win32con.WM_CHAR, ord(char), 0)
        time.sleep(delay_seconds)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Submit WOTB login once using stdin credentials.")
    parser.add_argument("--window-title-keyword", default="Blitz")
    parser.add_argument(
        "--clipboard-paste",
        action="store_true",
        help="Use clipboard paste instead of the default WM_CHAR input path.",
    )
    parser.add_argument(
        "--direct-type",
        action="store_true",
        help="Compatibility alias for the default direct WM_CHAR input path.",
    )
    parser.add_argument("--virtual-key-type", action="store_true", help="Use virtual key typing for diagnostics.")
    parser.add_argument("--wm-char-type", action="store_true", help="Use WM_CHAR messages for text input.")
    parser.add_argument("--dry-run", action="store_true", help="Detect controls and print JSON without typing/clicking.")
    parser.add_argument("--no-submit", action="store_true", help="Fill fields but do not click the login button.")
    parser.add_argument("--email-point", help="Agent-confirmed email field point as x,y in window-relative pixels.")
    parser.add_argument("--password-point", help="Agent-confirmed password field point as x,y in window-relative pixels.")
    parser.add_argument("--login-button-point", help="Agent-confirmed login button point as x,y in window-relative pixels.")
    parser.add_argument("--timing-output", help="Write a secret-free JSON timing report to this path.")
    parser.add_argument(
        "--agent-review-output",
        help=(
            "Write an explicit agent-side visual review packet and screenshot. "
            "Use only for failures or disputed localization because the screenshot may contain a visible email address."
        ),
    )
    parser.add_argument(
        "--wait-login-exit-timeout",
        type=float,
        default=0.0,
        help="After submit, wait until the detected login form disappears and include that timing.",
    )
    parser.add_argument(
        "--wait-login-ready-timeout",
        type=float,
        default=0.0,
        help="Before typing, wait until the Blitz login window and controls are detectable.",
    )
    parser.add_argument(
        "--wm-char-delay",
        type=float,
        default=DEFAULT_WM_CHAR_DELAY_SECONDS,
        help="Delay between WM_CHAR messages. Default is the optimized Unity-compatible path.",
    )
    return parser.parse_args()


def parse_point(value: str | None, *, name: str) -> tuple[int, int] | None:
    if value is None or not str(value).strip():
        return None
    parts = [part.strip() for part in str(value).split(",", 1)]
    if len(parts) != 2:
        raise RuntimeError(f"{name} must be x,y")
    try:
        return int(round(float(parts[0]))), int(round(float(parts[1])))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be numeric x,y") from exc


def rect_from_point(point: tuple[int, int], image_size: tuple[int, int], *, width: int = 360, height: int = 72) -> Rect:
    image_width, image_height = image_size
    x, y = point
    half_width = max(20, width // 2)
    half_height = max(12, height // 2)
    return Rect(
        max(0, x - half_width),
        max(0, y - half_height),
        min(image_width - 1, x + half_width),
        min(image_height - 1, y + half_height),
    )


def manual_login_controls_from_args(args: argparse.Namespace, image_size: tuple[int, int]) -> LoginControls | None:
    email_point = parse_point(args.email_point, name="email-point")
    password_point = parse_point(args.password_point, name="password-point")
    login_button_point = parse_point(args.login_button_point, name="login-button-point")
    points = [email_point, password_point, login_button_point]
    if all(point is None for point in points):
        return None
    if not all(point is not None for point in points):
        raise RuntimeError("email-point, password-point, and login-button-point must be provided together")
    assert email_point is not None and password_point is not None and login_button_point is not None
    return LoginControls(
        email=rect_from_point(email_point, image_size),
        password=rect_from_point(password_point, image_size),
        login_button=rect_from_point(login_button_point, image_size, width=300, height=80),
        method="agent_confirmed_points",
    )


def read_credentials() -> tuple[str, str]:
    lines = [line.rstrip("\r\n") for line in sys.stdin.read().splitlines()]
    lines = [line for line in lines if line]
    if len(lines) >= 2:
        return lines[0], lines[1]
    if len(lines) == 1:
        raise RuntimeError("email and password are required on stdin")
    raise RuntimeError("credentials are required on stdin")


def resolve_input_mode(*, clipboard_paste: bool = False, virtual_key_type: bool = False) -> str:
    if clipboard_paste:
        return "clipboard"
    if virtual_key_type:
        return "virtual_key"
    return "wm_char"


def fill_field(
    hwnd: int,
    rect: Rect,
    text: str,
    *,
    direct_type: bool,
    virtual_key_type: bool = False,
    wm_char_type: bool = False,
    clear_icon: bool = False,
    wm_char_delay: float = DEFAULT_WM_CHAR_DELAY_SECONDS,
    focus_settle_seconds: float = DEFAULT_FIELD_FOCUS_SETTLE_SECONDS,
) -> None:
    if clear_icon:
        click_relative(hwnd, rect.right - 35, rect.center[1])
        time.sleep(DEFAULT_CLICK_SETTLE_SECONDS)
    click_relative(hwnd, *field_text_anchor(rect))
    time.sleep(focus_settle_seconds)
    click_relative(hwnd, *rect.center)
    time.sleep(focus_settle_seconds)
    press_ctrl_a()
    time.sleep(DEFAULT_CLICK_SETTLE_SECONDS)
    press_backspace(64)
    time.sleep(DEFAULT_CLICK_SETTLE_SECONDS)
    click_relative(hwnd, *field_text_anchor(rect))
    time.sleep(focus_settle_seconds)
    if direct_type:
        if wm_char_type:
            type_wm_char_text(hwnd, text, delay_seconds=wm_char_delay)
        elif virtual_key_type:
            type_virtual_key_text(text)
        else:
            type_text(text)
    else:
        paste_text(text)


def wait_for_login_form_exit(hwnd: int, timeout_seconds: float) -> bool:
    deadline = time.perf_counter() + timeout_seconds
    consecutive_missing_controls = 0
    while time.perf_counter() < deadline:
        image = capture_window_image(hwnd)
        if has_top_right_green_shop_cart(image):
            return True
        try:
            detect_login_controls(image)
            consecutive_missing_controls = 0
        except RuntimeError:
            consecutive_missing_controls += 1
            if consecutive_missing_controls >= LOGIN_FORM_EXIT_STABLE_MISSES:
                return True
        time.sleep(0.5)
    return False


def wait_for_login_controls(title_keyword: str, timeout_seconds: float) -> tuple[object, object, LoginControls | None]:
    deadline = time.perf_counter() + max(0.0, timeout_seconds)
    last_error = "login controls not checked"
    while True:
        try:
            hwnd = focus_window(title_keyword)
            image = capture_window_image(hwnd)
            if has_top_right_green_shop_cart(image):
                return hwnd, image, None
            if has_top_left_close_x(image):
                return hwnd, image, None
            try:
                controls = detect_login_controls(image)
                return hwnd, image, controls
            except Exception as detect_exc:
                last_error = str(detect_exc)
            if time.perf_counter() >= deadline:
                raise RuntimeError(f"login controls not ready within {timeout_seconds:.1f}s: {last_error}")
            time.sleep(0.5)
        except Exception as exc:
            last_error = str(exc)
            try:
                if "image" in locals() and (has_top_right_green_shop_cart(image) or has_top_left_close_x(image)):
                    return hwnd, image, None
            except Exception:
                pass
            if time.perf_counter() >= deadline:
                raise RuntimeError(f"login controls not ready within {timeout_seconds:.1f}s: {last_error}") from exc
            time.sleep(0.5)


def main() -> int:
    require_windows()
    enable_dpi_awareness()
    args = parse_args()
    timing = LoginTiming.start()

    if args.wait_login_ready_timeout > 0:
        step = time.perf_counter()
        manual_controls_requested = any((args.email_point, args.password_point, args.login_button_point))
        if manual_controls_requested:
            hwnd = focus_window(args.window_title_keyword)
            image = capture_window_image(hwnd)
            controls = manual_login_controls_from_args(args, image.size)
        else:
            hwnd, image, controls = wait_for_login_controls(args.window_title_keyword, args.wait_login_ready_timeout)
        timing.mark("wait_login_ready", step)
    else:
        step = time.perf_counter()
        hwnd = focus_window(args.window_title_keyword)
        timing.mark("focus_window", step)
        time.sleep(0.2)

        step = time.perf_counter()
        image = capture_window_image(hwnd)
        timing.mark("capture_login_screen", step)

        controls = manual_login_controls_from_args(args, image.size)
        if controls is None:
            step = time.perf_counter()
            try:
                controls = detect_login_controls(image)
            except RuntimeError:
                timing.mark("detect_login_controls", step)
                write_agent_review_packet(
                    args.agent_review_output,
                    image=image,
                    reason="login_controls_not_detected",
                    timing=timing,
                )
                raise
            timing.mark("detect_login_controls", step)
    if controls is None:
        write_timing_report(
            args.timing_output,
            timing.as_report(
                controls=None,
                input_mode=None,
                submitted=False,
                login_form_exited=True,
                already_authenticated=True,
            ),
        )
        print("already authenticated; login form not needed")
        return 0
    if args.dry_run:
        report = {
            "ok": True,
            "method": controls.method,
            "email_center": controls.email.center,
            "password_center": controls.password.center,
            "login_button_center": controls.login_button.center,
            "email_rect": asdict(controls.email),
            "password_rect": asdict(controls.password),
            "login_button_rect": asdict(controls.login_button),
            "timing": timing.as_report(
                controls=controls,
                input_mode=None,
                submitted=False,
            ),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        write_timing_report(args.timing_output, report["timing"])
        write_agent_review_packet(
            args.agent_review_output,
            image=image,
            reason="dry_run_agent_review_requested",
            timing=timing,
            controls=controls,
        )
        return 0
    email, password = read_credentials()
    input_mode = resolve_input_mode(clipboard_paste=args.clipboard_paste, virtual_key_type=args.virtual_key_type)
    use_clipboard = input_mode == "clipboard"
    use_virtual_key = input_mode == "virtual_key"
    use_wm_char = input_mode == "wm_char"
    step = time.perf_counter()
    fill_field(
        hwnd,
        controls.email,
        email,
        direct_type=not use_clipboard,
        virtual_key_type=use_virtual_key,
        wm_char_type=use_wm_char,
        clear_icon=controls.method != "agent_confirmed_points",
        wm_char_delay=args.wm_char_delay,
    )
    timing.mark("fill_email", step)
    email = ""

    step = time.perf_counter()
    time.sleep(DEFAULT_AFTER_EMAIL_INPUT_SETTLE_SECONDS)
    timing.mark("settle_after_email_input", step)

    press_tab()
    time.sleep(DEFAULT_FIELD_SWITCH_SETTLE_SECONDS)

    step = time.perf_counter()
    fill_field(
        hwnd,
        controls.password,
        password,
        direct_type=not use_clipboard,
        virtual_key_type=use_virtual_key,
        wm_char_type=use_wm_char,
        wm_char_delay=args.wm_char_delay,
        focus_settle_seconds=DEFAULT_PASSWORD_FIELD_FOCUS_SETTLE_SECONDS,
    )
    timing.mark("fill_password", step)
    password = ""

    step = time.perf_counter()
    time.sleep(DEFAULT_BEFORE_LOGIN_SUBMIT_SECONDS)
    timing.mark("settle_before_login_submit", step)

    if args.no_submit:
        write_timing_report(
            args.timing_output,
            timing.as_report(controls=controls, input_mode=input_mode, submitted=False),
        )
        print("login fields filled via detected controls")
        return 0
    step = time.perf_counter()
    click_relative(hwnd, *controls.login_button.center)
    timing.mark("submit_click", step)
    login_form_exited = None
    if args.wait_login_exit_timeout > 0:
        step = time.perf_counter()
        login_form_exited = wait_for_login_form_exit(hwnd, args.wait_login_exit_timeout)
        timing.mark("wait_login_form_exit", step)
        if login_form_exited is False:
            write_agent_review_packet(
                args.agent_review_output,
                image=capture_window_image(hwnd),
                reason="login_form_still_visible_after_submit",
                timing=timing,
                controls=controls,
                input_mode=input_mode,
                submitted=True,
                login_form_exited=login_form_exited,
            )
    write_timing_report(
        args.timing_output,
        timing.as_report(
            controls=controls,
            input_mode=input_mode,
            submitted=True,
            login_form_exited=login_form_exited,
        ),
    )
    print("login submitted via detected controls")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
