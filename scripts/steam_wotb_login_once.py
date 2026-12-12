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
import io
import json
import os
import platform
import shutil
import subprocess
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
LOGIN_AUTHENTICATED_STABLE_FRAMES = 2
SERVER_SWITCH_SETTLE_SECONDS = 1.0
SERVER_MENU_CONFIRM_SETTLE_SECONDS = 1.5
SERVER_REGION_LOADING_WAIT_SECONDS = 15.0

SERVER_ALIASES = {
    "asia": {"asia", "as", "apac", "asia-pacific", "asia pacific", "亚太", "亞太"},
    "eu": {"eu", "europe", "欧洲", "歐洲"},
    "na": {"na", "north america", "north-america", "america", "北美"},
}

SERVER_SWITCH_ROUTES = {
    ("asia", "eu"): {"drag": "", "visual_anchor_page": "asia_page"},
    ("asia", "na"): {"drag": "right", "visual_anchor_page": "north_america_page"},
    ("eu", "asia"): {"drag": "", "visual_anchor_page": "europe_page"},
    ("eu", "na"): {"drag": "", "visual_anchor_page": "europe_page"},
    ("na", "eu"): {"drag": "", "visual_anchor_page": "north_america_page"},
    ("na", "asia"): {"drag": "left", "visual_anchor_page": "asia_page"},
}

SERVER_MENU_VISUAL_ANCHORS = {
    ("asia_page", "eu"): (246 / 1280, 357 / 1000),
    ("north_america_page", "na"): (690 / 1280, 412 / 1000),
    ("europe_page", "asia"): (1040 / 1280, 556 / 1000),
    ("europe_page", "na"): (178 / 1280, 383 / 1000),
    ("north_america_page", "eu"): (1148 / 1280, 356 / 1000),
    ("asia_page", "asia"): (590 / 1280, 538 / 1000),
}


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
    client_x, client_y = win32gui.ScreenToClient(hwnd, screen_point)
    lparam = (client_y << 16) | (client_x & 0xFFFF)
    try:
        win32api.SetCursorPos(screen_point)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    except Exception:
        pass
    win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
    win32gui.PostMessage(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lparam)
    win32gui.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, lparam)


def click_single_relative(hwnd: int, x: int, y: int) -> None:
    import win32api
    import win32con
    import win32gui

    left, top, _, _ = win32gui.GetWindowRect(hwnd)
    screen_point = (left + int(x), top + int(y))
    win32api.SetCursorPos(screen_point)
    time.sleep(0.08)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.05)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def click_client_relative(hwnd: int, x: int, y: int) -> None:
    import win32api
    import win32con
    import win32gui

    screen_point = win32gui.ClientToScreen(hwnd, (int(x), int(y)))
    lparam = (int(y) << 16) | (int(x) & 0xFFFF)
    try:
        win32api.SetCursorPos(screen_point)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(0.08)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    except Exception:
        pass
    win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
    win32gui.PostMessage(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lparam)
    win32gui.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, lparam)


def drag_relative(hwnd: int, start: tuple[int, int], end: tuple[int, int], *, steps: int = 18) -> None:
    import win32api
    import win32con
    import win32gui

    left, top, _, _ = win32gui.GetWindowRect(hwnd)
    start_screen = (left + int(start[0]), top + int(start[1]))
    end_screen = (left + int(end[0]), top + int(end[1]))
    win32api.SetCursorPos(start_screen)
    time.sleep(0.08)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    for index in range(1, max(2, steps) + 1):
        ratio = index / max(2, steps)
        x = round(start_screen[0] + (end_screen[0] - start_screen[0]) * ratio)
        y = round(start_screen[1] + (end_screen[1] - start_screen[1]) * ratio)
        win32api.SetCursorPos((x, y))
        time.sleep(0.025)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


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
        server_match: dict[str, object] | None = None,
    ) -> dict[str, object]:
        return {
            "ok": not (submitted and login_form_exited is False),
            "submitted": submitted,
            "login_form_exited": login_form_exited,
            "already_authenticated": already_authenticated,
            "server_match": server_match,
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
    target.write_text(json.dumps(json_safe(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def json_safe(value):
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    if isinstance(value, tuple):
        return [json_safe(item) for item in value]
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    return value


def save_trace_image(trace_dir: str | None, name: str, image) -> None:
    if not trace_dir:
        return
    target_dir = Path(trace_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    image.save(target_dir / name)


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
    """Capture the window surface even when this worker cannot own foreground.

    A DSH child process is not always permitted to take Windows foreground.
    Desktop ImageGrab would then capture whichever window overlaps the game and
    make an authenticated shop page look like an unknown login frame.  Use the
    window-owned PrintWindow surface first; screen capture is only a compatibility
    fallback when that API is unavailable.
    """
    import ctypes
    import win32gui
    import win32ui
    from PIL import Image, ImageGrab

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    window_dc_handle = 0
    source_dc = memory_dc = bitmap = None
    try:
        window_dc_handle = win32gui.GetWindowDC(hwnd)
        source_dc = win32ui.CreateDCFromHandle(window_dc_handle)
        memory_dc = source_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(source_dc, width, height)
        memory_dc.SelectObject(bitmap)
        rendered = ctypes.windll.user32.PrintWindow(hwnd, memory_dc.GetSafeHdc(), 0x00000002)
        if rendered != 1:
            raise RuntimeError("print_window_failed")
        info = bitmap.GetInfo()
        bits = bitmap.GetBitmapBits(True)
        return Image.frombuffer(
            "RGB",
            (info["bmWidth"], info["bmHeight"]),
            bits,
            "raw",
            "BGRX",
            0,
            1,
        ).copy()
    except Exception:
        return ImageGrab.grab(bbox=(left, top, right, bottom)).convert("RGB")
    finally:
        if bitmap is not None:
            try:
                win32gui.DeleteObject(bitmap.GetHandle())
            except Exception:
                pass
        if memory_dc is not None:
            try:
                memory_dc.DeleteDC()
            except Exception:
                pass
        if source_dc is not None:
            try:
                source_dc.DeleteDC()
            except Exception:
                pass
        if window_dc_handle:
            try:
                win32gui.ReleaseDC(hwnd, window_dc_handle)
            except Exception:
                pass


def normalize_server(value: str | None) -> str:
    text = str(value or "").strip().casefold().replace("_", "-")
    if not text:
        return ""
    for server, aliases in SERVER_ALIASES.items():
        if text in aliases:
            return server
    return ""


def server_switch_route(current_server: str, target_server: str) -> dict[str, str]:
    current = normalize_server(current_server)
    target = normalize_server(target_server)
    if not current or not target or current == target:
        return {"drag": "", "visual_anchor_page": ""}
    return dict(SERVER_SWITCH_ROUTES.get((current, target), {"drag": "", "visual_anchor_page": ""}))


def ocr_words(image) -> list[dict[str, object]]:
    try:
        import pytesseract
        data = pytesseract.image_to_data(image, lang="chi_sim+eng", output_type=pytesseract.Output.DICT)
    except Exception:
        return []
    words: list[dict[str, object]] = []
    count = len(data.get("text", []))
    for index in range(count):
        text = str(data.get("text", [""])[index] or "").strip()
        if not text:
            continue
        try:
            conf = float(data.get("conf", ["-1"])[index])
        except (TypeError, ValueError):
            conf = -1.0
        if conf < 0:
            continue
        words.append({
            "text": text,
            "left": int(data.get("left", [0])[index]),
            "top": int(data.get("top", [0])[index]),
            "width": int(data.get("width", [0])[index]),
            "height": int(data.get("height", [0])[index]),
            "conf": conf,
            "block_num": int(data.get("block_num", [0])[index]),
            "par_num": int(data.get("par_num", [0])[index]),
            "line_num": int(data.get("line_num", [0])[index]),
        })
    return words


def ocr_text(image, *, psm: int = 6) -> str:
    try:
        import pytesseract
        return str(pytesseract.image_to_string(image, lang="chi_sim+eng", config=f"--psm {psm}") or "")
    except Exception:
        pass

    # RapidOCR is the repository's declared, Windows-native OCR dependency.
    # Keep this inside the canonical OCR owner so server verification and all
    # callers share one strict text source without a WSL executable fallback.
    try:
        from rapidocr_onnxruntime import RapidOCR
        rows, _elapsed = RapidOCR()(image)
        text = "\n".join(str(row[1]).strip() for row in (rows or []) if len(row) > 1 and str(row[1]).strip())
        if text:
            return text
    except Exception:
        pass

    commands: list[list[str]] = []
    if shutil.which("tesseract"):
        commands.append(["tesseract", "stdin", "stdout", "-l", "chi_sim+eng", "--psm", str(psm)])
    if not commands:
        return ""

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    payload = buffer.getvalue()
    for command in commands:
        try:
            result = subprocess.run(
                command,
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=8,
                check=False,
            )
        except Exception:
            continue
        if result.returncode == 0 and result.stdout:
            return result.stdout.decode("utf-8", errors="ignore")
    return ""


def _alias_matches_text(alias: str, text: str) -> bool:
    if not alias:
        return False
    folded_alias = alias.casefold()
    folded_text = text.casefold()
    if any("\u4e00" <= char <= "\u9fff" for char in folded_alias):
        return folded_alias in folded_text
    if len(folded_alias) <= 2:
        tokens = [
            token.strip(" \t\r\n:：,.;|[](){}<>")
            for token in folded_text.replace("-", " ").split()
        ]
        return folded_alias in tokens
    return folded_alias in folded_text


def _chinese_font(size: int):
    from PIL import ImageFont

    candidates = []
    windir = os.environ.get("WINDIR")
    if windir:
        candidates.extend([
            Path(windir) / "Fonts" / "msyh.ttc",
            Path(windir) / "Fonts" / "msyhbd.ttc",
            Path(windir) / "Fonts" / "simhei.ttf",
            Path(windir) / "Fonts" / "simsun.ttc",
        ])
    candidates.extend([
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    ])
    for candidate in candidates:
        try:
            if candidate.exists():
                return ImageFont.truetype(str(candidate), size)
        except Exception:
            continue
    return ImageFont.load_default()


def _render_text_mask(text: str, *, width: int, height: int):
    from PIL import Image, ImageDraw, ImageOps

    best = None
    for size in range(max(10, height - 8), height + 14, 2):
        font = _chinese_font(size)
        canvas = Image.new("L", (max(1, width), max(1, height)), 0)
        draw = ImageDraw.Draw(canvas)
        try:
            bbox = draw.textbbox((0, 0), text, font=font)
        except Exception:
            try:
                text_width, text_height = draw.textsize(text, font=font)
            except Exception:
                continue
            bbox = (0, 0, text_width, text_height)
        text_width = max(1, bbox[2] - bbox[0])
        text_height = max(1, bbox[3] - bbox[1])
        if text_width > width * 1.25 or text_height > height * 1.35:
            continue
        x = (width - text_width) // 2 - bbox[0]
        y = (height - text_height) // 2 - bbox[1]
        draw.text((x, y), text, fill=255, font=font)
        mask = canvas.point(lambda value: 255 if value >= 48 else 0)
        score = sum(1 for value in mask.getdata() if value)
        if score and (best is None or score > best[0]):
            best = (score, mask)
    return best[1] if best else ImageOps.grayscale(Image.new("RGB", (max(1, width), max(1, height)), "black"))


def login_server_status_crop(image):
    width, height = image.size
    crop_box = (
        round(width * 0.40),
        round(height * 0.89),
        round(width * 0.75),
        round(height * 0.95),
    )
    return image.crop(crop_box), crop_box


def detect_login_selected_server(image) -> dict[str, object]:
    crop, _crop_box = login_server_status_crop(image)
    raw_texts: list[str] = []
    anchored: list[tuple[str, str]] = []
    for psm in (11, 6):
        attempt_text = ocr_text(crop, psm=psm).strip()
        raw_texts.append(attempt_text)
        for text in attempt_text.splitlines():
            compact = "".join(text.split())
            label = next((item for item in ("服务器", "服務器") if item in compact), "")
            if label:
                suffix = compact.split(label, 1)[1].lstrip(":：﹕;；")
                anchored.append((text.strip(), suffix))
                continue
            # RapidOCR may split the native small-window status into an
            # anchored label line followed by the selected region line.
            if anchored and not anchored[-1][1] and compact:
                label_text, _empty = anchored[-1]
                anchored[-1] = (f"{label_text} {text.strip()}", compact)
            elif compact in ("服务器", "服務器"):
                anchored.append((text.strip(), ""))
        if anchored:
            break
    raw_text = "\n".join(text for text in raw_texts if text)
    if not anchored:
        # The current native Windows client build does not render a server
        # status line on the credential form. Its keyed device state is the
        # authoritative UI selection persisted by that same client. Parse the
        # exact length-prefixed Region record and accept only one known value;
        # never infer a region from locale, cache filenames, or defaults.
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            device_state_path = Path(local_app_data) / "wotblitz" / "DAVAProject" / "cache" / "device_data.dat"
            try:
                device_state = device_state_path.read_bytes()
                marker = b"Region\x04"
                marker_index = device_state.find(marker)
                if marker_index >= 0 and device_state.find(marker, marker_index + len(marker)) < 0:
                    length_offset = marker_index + len(marker)
                    value_length = int.from_bytes(device_state[length_offset:length_offset + 4], "little")
                    value_offset = length_offset + 4
                    value = device_state[value_offset:value_offset + value_length].decode("ascii", errors="strict")
                    native_aliases = {"Asia": "asia", "Europe": "eu", "NorthAmerica": "na"}
                    native_server = native_aliases.get(value, "")
                    if native_server and value_offset + value_length <= len(device_state):
                        width, height = image.size
                        return {
                            "server": native_server,
                            "status": "ready",
                            "server_click_point": [round(width * 0.535), round(height * 0.926)],
                            "method": "native_client_region_state",
                            "ocr_text": raw_text,
                            "native_region": value,
                            "native_state_path": str(device_state_path),
                        }
            except (OSError, UnicodeError, ValueError):
                pass
        return {
            "server": "",
            "status": "line_missing",
            "method": "login_server_status_line",
            "ocr_text": raw_text,
        }

    matches: set[str] = set()
    for _text, suffix in anchored:
        for server, aliases in SERVER_ALIASES.items():
            if any(_alias_matches_text(alias, suffix) for alias in aliases):
                matches.add(server)
    if len(matches) != 1:
        return {
            "server": "",
            "status": "ambiguous" if len(matches) > 1 else "server_unknown",
            "method": "login_server_status_line",
            "ocr_text": raw_text,
            "server_lines": [text for text, _suffix in anchored],
        }

    matched_server = next(iter(matches))
    matched_text, _suffix = next(
        item for item in anchored
        if any(_alias_matches_text(alias, item[1]) for alias in SERVER_ALIASES[matched_server])
    )
    width, height = image.size
    return {
        "server": matched_server,
        "status": "ready",
        "server_click_point": [round(width * 0.535), round(height * 0.926)],
        "method": "login_server_status_line",
        "ocr_text": raw_text,
        "server_line": matched_text,
    }


def detect_server_menu_selected_server(image) -> dict[str, object]:
    width, height = image.size

    def is_selected_green(rgb: tuple[int, int, int]) -> bool:
        red, green, blue = rgb
        return green >= 125 and red <= 95 and blue <= 115 and green > red + 45

    roi = (round(width * 0.04), round(height * 0.20), round(width * 0.96), round(height * 0.78))
    rows = row_runs_for_color(image, is_selected_green, min_width=max(70, width // 20), roi=roi)
    rects = [
        rect for rect in merge_y_intervals(rows, gap=8)
        if 70 <= rect.width <= round(width * 0.22) and 35 <= rect.height <= 130
    ]
    if not rects:
        return {"server": "", "method": "server_menu_selected_not_detected"}
    rect = sorted(rects, key=lambda item: item.width * item.height, reverse=True)[0]
    label = image.crop((
        max(0, rect.left + round(rect.width * 0.20)),
        max(0, rect.top + round(rect.height * 0.18)),
        min(width, rect.right - round(rect.width * 0.20)),
        min(height, rect.top + round(rect.height * 0.68)),
    ))
    text = ocr_text(label.resize((label.width * 3, label.height * 3)), psm=7)
    for server, aliases in SERVER_ALIASES.items():
        for alias in aliases:
            if _alias_matches_text(alias, text):
                return {
                    "server": server,
                    "server_click_point": rect.center,
                    "method": "server_menu_selected_ocr_text",
                    "ocr_text": text.strip(),
                    "selected_rect": asdict(rect),
                }
    return {
        "server": "",
        "server_click_point": rect.center,
        "method": "server_menu_selected_unclassified",
        "ocr_text": text.strip(),
        "selected_rect": asdict(rect),
    }


def search_chinese_server_label_template(image, target_server: str) -> dict[str, object]:
    target = normalize_server(target_server)
    labels = {"asia": "亚太", "eu": "欧洲", "na": "北美"}
    label = labels.get(target)
    if not label:
        return {"server": "", "method": "server_menu_target_template_not_applicable"}
    try:
        import numpy as np
        from numpy.lib.stride_tricks import sliding_window_view
    except Exception as exc:
        return {"server": "", "method": "server_menu_target_template_unavailable", "error": str(exc)}

    width, height = image.size
    roi = (
        round(width * 0.03),
        round(height * 0.18),
        round(width * 0.97),
        round(height * 0.78),
    )
    array = np.asarray(image.convert("RGB"))
    sub = array[roi[1]:roi[3], roi[0]:roi[2]]
    if sub.size == 0:
        return {"server": "", "method": "server_menu_target_template_empty_roi"}
    channel_range = sub.max(axis=2) - sub.min(axis=2)
    bright = (
        (sub[:, :, 0] >= 170)
        & (sub[:, :, 1] >= 170)
        & (sub[:, :, 2] >= 170)
        & (channel_range <= 95)
    )
    best_score = 0.0
    best_point: list[int] | None = None
    best_size: tuple[int, int] | None = None
    for template_height in range(16, 35, 2):
        template_width = template_height * len(label) + 12
        if template_height >= bright.shape[0] or template_width >= bright.shape[1]:
            continue
        template = np.asarray(_render_text_mask(label, width=template_width, height=template_height)) >= 48
        template_pixels = int(template.sum())
        if template_pixels < 8:
            continue
        windows = sliding_window_view(bright, (template_height, template_width))[::2, ::2]
        intersections = (windows & template).sum(axis=(-1, -2))
        observed_pixels = windows.sum(axis=(-1, -2))
        extra_penalty = np.maximum(observed_pixels - template_pixels * 2, 0) / max(1, template_pixels * 5)
        scores = intersections / template_pixels - extra_penalty
        y_index, x_index = np.unravel_index(int(np.argmax(scores)), scores.shape)
        score = float(scores[y_index, x_index])
        if score > best_score:
            x = x_index * 2
            y = y_index * 2
            best_score = score
            best_point = [roi[0] + x + template_width // 2, roi[1] + y + template_height // 2]
            best_size = (template_width, template_height)
    if best_point is None or best_score < 0.30:
        return {
            "server": "",
            "method": "server_menu_target_template_not_detected",
            "template_score": round(best_score, 4),
        }
    return {
        "server": target,
        "server_click_point": best_point,
        "method": "server_menu_target_template",
        "template_score": round(best_score, 4),
        "template_size": list(best_size or (0, 0)),
    }


def server_menu_visual_anchor(image, visual_anchor_page: str, target_server: str) -> dict[str, object]:
    target = normalize_server(target_server)
    anchor = SERVER_MENU_VISUAL_ANCHORS.get((visual_anchor_page, target))
    if not anchor:
        return {"server": "", "method": "server_menu_target_visual_anchor_unavailable"}
    width, height = image.size
    return {
        "server": target,
        "server_click_point": [round(width * anchor[0]), round(height * anchor[1])],
        "method": "server_menu_target_visual_anchor",
        "visual_anchor_page": visual_anchor_page,
    }


def detect_server_menu_target_anchor(
    image,
    target_server: str,
    *,
    visual_anchor_page: str = "",
) -> dict[str, object]:
    target = normalize_server(target_server)
    if not target:
        return {"server": "", "method": "target_server_not_set"}
    width, height = image.size
    menu_words = [
        word for word in ocr_words(image)
        if height * 0.18 <= int(word.get("top") or 0) <= height * 0.78
        and width * 0.03 <= int(word.get("left") or 0) <= width * 0.97
    ]
    aliases = SERVER_ALIASES.get(target, set())
    for word in menu_words:
        text = str(word.get("text") or "")
        if not any(_alias_matches_text(alias, text) for alias in aliases):
            continue
        left = int(word.get("left") or 0)
        top = int(word.get("top") or 0)
        word_width = int(word.get("width") or 0)
        word_height = int(word.get("height") or 0)
        return {
            "server": target,
            "server_click_point": [left + word_width // 2, top + word_height // 2],
            "method": "server_menu_target_ocr_word",
            "ocr_text": text,
        }

    if visual_anchor_page:
        visual_anchor = server_menu_visual_anchor(image, visual_anchor_page, target)
        if visual_anchor.get("server"):
            return visual_anchor

    template_match = search_chinese_server_label_template(image, target)
    if template_match.get("server"):
        return template_match

    menu_text = " ".join(str(word.get("text") or "") for word in menu_words)
    return {
        "server": "",
        "method": template_match.get("method") or "server_menu_target_not_detected",
        "ocr_text": menu_text,
        "template_score": template_match.get("template_score"),
    }


def detect_server_menu_confirm_button(image) -> Rect | None:
    width, height = image.size
    roi = (
        round(width * 0.50),
        round(height * 0.76),
        round(width * 0.96),
        round(height * 0.96),
    )
    min_button_width = max(120, round(width * 0.10))

    def is_confirm_green(rgb: tuple[int, int, int]) -> bool:
        red, green, blue = rgb
        return green >= 115 and red <= 95 and blue <= 115 and green > red + 45

    rows = row_runs_for_color(image, is_confirm_green, min_width=min_button_width, roi=roi)
    buttons = [
        rect
        for rect in merge_y_intervals(rows, gap=18)
        if rect.width >= min_button_width and 35 <= rect.height <= 95
    ]
    if buttons:
        return sorted(buttons, key=lambda rect: rect.width * rect.height, reverse=True)[0]

    confirm_words = [
        word for word in ocr_words(image)
        if height * 0.76 <= int(word.get("top") or 0) <= height * 0.96
        and _alias_matches_text("确认", str(word.get("text") or ""))
    ]
    if not confirm_words:
        return None
    word = confirm_words[0]
    center_x = int(word.get("left") or 0) + int(word.get("width") or 0) // 2
    center_y = int(word.get("top") or 0) + int(word.get("height") or 0) // 2
    button_width = max(160, round(width * 0.14))
    button_height = max(48, round(height * 0.055))
    return Rect(
        max(0, center_x - button_width // 2),
        max(0, center_y - button_height // 2),
        min(width - 1, center_x + button_width // 2),
        min(height - 1, center_y + button_height // 2),
    )


def is_server_menu_page(image) -> bool:
    if detect_server_menu_confirm_button(image) is not None:
        return True
    words = " ".join(str(word.get("text") or "") for word in ocr_words(image))
    compact = words.replace(" ", "")
    return "选择服务器" in compact or ("选择" in compact and "服务器" in compact)


def is_server_region_loading_page(image) -> bool:
    words = " ".join(str(word.get("text") or "") for word in ocr_words(image))
    compact = words.replace(" ", "")
    return "验证地区" in compact or ("验证" in compact and "地区" in compact)


def wait_for_server_menu_page(hwnd: int, *, trace_dir: str | None = None) -> tuple[object, bool, bool]:
    deadline = time.time() + SERVER_REGION_LOADING_WAIT_SECONDS
    last_image = capture_window_image(hwnd)
    saw_region_loading = False
    while True:
        if is_server_menu_page(last_image):
            save_trace_image(trace_dir, "01_menu_opened.png", last_image)
            return last_image, True, saw_region_loading
        if is_server_region_loading_page(last_image):
            saw_region_loading = True
            save_trace_image(trace_dir, "01_region_loading.png", last_image)
        if time.time() >= deadline:
            save_trace_image(trace_dir, "01_menu_not_opened.png", last_image)
            return last_image, False, saw_region_loading
        time.sleep(0.5)
        last_image = capture_window_image(hwnd)


def maybe_match_login_server(
    hwnd: int,
    image,
    target_server: str,
    *,
    trace_dir: str | None = None,
    initial_detection: dict[str, object] | None = None,
) -> dict[str, object]:
    target = normalize_server(target_server)
    if not target:
        return {"checked": False, "reason": "target_server_not_set"}
    initial_status_crop, _initial_status_box = login_server_status_crop(image)
    save_trace_image(trace_dir, "00_initial_login_server_status.png", initial_status_crop)
    detected = initial_detection or detect_login_selected_server(image)
    current = str(detected.get("server") or "")
    menu_image = None
    menu_already_open = False
    report = {
        "checked": True,
        "target_server": target,
        "current_server": current,
        "detect_method": detected.get("method"),
        "detection_status": detected.get("status"),
        "server_line": detected.get("server_line"),
        "ocr_text": detected.get("ocr_text"),
        "attempt_count": detected.get("attempt_count"),
        "elapsed_ms": detected.get("elapsed_ms"),
    }
    if not current:
        report["status"] = "server_detection_unavailable"
        report["reason"] = f"login_server_status_{detected.get('status') or 'unavailable'}"
        return report
    if current == target:
        if menu_already_open:
            press_backspace()
            time.sleep(SERVER_MENU_CONFIRM_SETTLE_SECONDS)
        report["status"] = "server_already_matched"
        return report
    route = server_switch_route(current, target)
    report["route"] = route
    drag_direction = route.get("drag", "")
    click_point = detected.get("server_click_point")
    if not isinstance(click_point, list) or len(click_point) != 2:
        click_point = [round(image.size[0] * 0.535), round(image.size[1] * 0.925)]
    if menu_image is None:
        click_single_relative(hwnd, int(click_point[0]), int(click_point[1]))
        time.sleep(SERVER_SWITCH_SETTLE_SECONDS)
        menu_image, menu_opened, saw_region_loading = wait_for_server_menu_page(hwnd, trace_dir=trace_dir)
        if not menu_opened:
            report.update({
                "status": "server_menu_not_opened",
                "server_click_point": click_point,
                "drag": drag_direction or None,
                "saw_region_loading": saw_region_loading,
                "menu_wait_seconds": SERVER_REGION_LOADING_WAIT_SECONDS,
            })
            return report
        report["saw_region_loading"] = saw_region_loading
    if drag_direction:
        menu_width, menu_height = menu_image.size
        start = (round(menu_width * 0.30), round(menu_height * 0.48))
        end = (round(menu_width * 0.70), round(menu_height * 0.48))
        if drag_direction == "left":
            start, end = end, start
        drag_relative(hwnd, start, end)
        time.sleep(SERVER_SWITCH_SETTLE_SECONDS)
        menu_image = capture_window_image(hwnd)
        save_trace_image(trace_dir, "02_menu_after_drag.png", menu_image)
    else:
        save_trace_image(trace_dir, "02_menu_ready_without_drag.png", menu_image)
    target_anchor = detect_server_menu_target_anchor(
        menu_image,
        target,
        visual_anchor_page=str(route.get("visual_anchor_page") or ""),
    )
    select = target_anchor.get("server_click_point")
    if not isinstance(select, list) or len(select) != 2:
        report.update({
            "status": "server_target_anchor_unavailable",
            "drag": drag_direction or None,
            "target_detect_method": target_anchor.get("method"),
            "target_ocr_text": target_anchor.get("ocr_text"),
        })
        return report
    click_single_relative(hwnd, int(select[0]), int(select[1]))
    time.sleep(SERVER_MENU_CONFIRM_SETTLE_SECONDS)
    post_select_image = capture_window_image(hwnd)
    save_trace_image(trace_dir, "03_after_target_select.png", post_select_image)
    selected_after_click = detect_server_menu_selected_server(post_select_image)
    selected_after_click_server = str(selected_after_click.get("server") or "")
    if selected_after_click_server and selected_after_click_server != target:
        report.update({
            "status": "server_target_not_selected",
            "menu_from_server": current,
            "selected_server": selected_after_click_server,
            "requested_server": target,
            "server_click_point": click_point,
            "drag": drag_direction or None,
            "target_detect_method": target_anchor.get("method"),
            "target_ocr_text": target_anchor.get("ocr_text"),
            "select_point": list(select),
            "post_select_detect_method": selected_after_click.get("method"),
            "post_select_ocr_text": selected_after_click.get("ocr_text"),
            "confirm_point": None,
        })
        return report
    confirm_button = detect_server_menu_confirm_button(post_select_image)
    if confirm_button is None:
        report.update({
            "status": "server_confirm_anchor_unavailable",
            "menu_from_server": current,
            "selected_server": target,
            "server_click_point": click_point,
            "drag": drag_direction or None,
            "target_detect_method": target_anchor.get("method"),
            "target_ocr_text": target_anchor.get("ocr_text"),
            "select_point": list(select),
            "confirm_point": None,
        })
        return report
    click_single_relative(hwnd, *confirm_button.center)
    time.sleep(SERVER_MENU_CONFIRM_SETTLE_SECONDS)
    post_confirm_image = capture_window_image(hwnd)
    post_confirm_status_crop, _post_confirm_status_box = login_server_status_crop(post_confirm_image)
    save_trace_image(trace_dir, "04_after_confirm_server_status.png", post_confirm_status_crop)
    post_confirm_detected = detect_login_selected_server(post_confirm_image)
    post_confirm_server = str(post_confirm_detected.get("server") or "")
    verified = post_confirm_server == target
    report.update({
        "status": "server_switched" if verified else "server_switch_verification_failed",
        "menu_from_server": current,
        "selected_server": target,
        "post_confirm_server": post_confirm_server,
        "post_confirm_detect_method": post_confirm_detected.get("method"),
        "post_confirm_ocr_text": post_confirm_detected.get("ocr_text"),
        "server_click_point": click_point,
        "drag": drag_direction or None,
        "target_detect_method": target_anchor.get("method"),
        "target_ocr_text": target_anchor.get("ocr_text"),
        "select_point": list(select),
        "confirm_point": confirm_button.center,
    })
    return report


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
    roi = (int(width * 0.20), int(height * 0.35), int(width * 0.99), int(height * 0.68))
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
    roi = (int(width * 0.20), int(height * 0.45), int(width * 0.99), int(height * 0.78))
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
    field_height = max(55, button.height)
    gap = max(18, field_height // 3)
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


def _top_left_bright_points(image) -> tuple[object, set[tuple[int, int]]]:
    crop = image.convert("RGB").crop((0, 0, min(image.size[0], 220), min(image.size[1], 220)))
    pixels = crop.load()
    bright: set[tuple[int, int]] = set()
    for y in range(crop.height):
        for x in range(crop.width):
            red, green, blue = pixels[x, y]
            if red >= 210 and green >= 210 and blue >= 210 and max(red, green, blue) - min(red, green, blue) <= 35:
                bright.add((x, y))
    return crop, bright


def _top_left_close_x_detected(crop, bright: set[tuple[int, int]]) -> bool:
    if len(bright) < 25:
        return False
    for center_x in range(45, min(145, crop.width - 15)):
        for center_y in range(55, min(155, crop.height - 15)):
            diag_a = 0
            diag_b = 0
            diag_a_left = 0
            diag_a_right = 0
            diag_b_left = 0
            diag_b_right = 0
            for offset in range(-18, 19):
                if (center_x + offset, center_y + offset) in bright:
                    diag_a += 1
                    if offset < 0:
                        diag_a_left += 1
                    elif offset > 0:
                        diag_a_right += 1
                if (center_x + offset, center_y - offset) in bright:
                    diag_b += 1
                    if offset < 0:
                        diag_b_left += 1
                    elif offset > 0:
                        diag_b_right += 1
            if (
                diag_a >= 10
                and diag_b >= 10
                and min(diag_a_left, diag_a_right, diag_b_left, diag_b_right) >= 4
            ):
                return True
    return False


def _top_left_back_arrow_detected(crop, bright: set[tuple[int, int]]) -> bool:
    if len(bright) < 20:
        return False
    for center_x in range(45, min(125, crop.width - 20)):
        for center_y in range(45, min(130, crop.height - 20)):
            shaft = 0
            diag_up = 0
            diag_down = 0
            for offset in range(0, 26):
                if (center_x + offset, center_y) in bright:
                    shaft += 1
                if (center_x - offset, center_y - offset) in bright:
                    diag_up += 1
                if (center_x - offset, center_y + offset) in bright:
                    diag_down += 1
            if shaft >= 12 and diag_up >= 6 and diag_down >= 6:
                return True
    return False


def top_left_glyph(image) -> str:
    crop, bright = _top_left_bright_points(image)
    close_x = _top_left_close_x_detected(crop, bright)
    back_arrow = _top_left_back_arrow_detected(crop, bright)
    if close_x:
        return "close_x"
    if back_arrow:
        return "back_arrow"
    return "none"


def has_top_left_close_x(image) -> bool:
    return top_left_glyph(image) == "close_x"


def has_top_left_back_arrow(image) -> bool:
    return top_left_glyph(image) == "back_arrow"


def has_authenticated_left_navigation_rail(image) -> bool:
    """Detect the persistent in-game category rail without OCR.

    The credential and server-selection shells may also expose a top-left back
    arrow, so the arrow alone is not authentication evidence.  In the native
    client the authenticated shop/garage shell also has a full-height neutral
    navigation rail separated from the darker content pane.  Requiring that
    structure keeps the login boundary fail-closed while allowing a scan to
    start from a nested shop category.
    """
    width, height = image.size
    if width < 400 or height < 300:
        return False

    rgb = image.convert("RGB")
    rail_x1 = max(1, round(width * 0.10))
    content_x0 = min(width - 2, round(width * 0.14))
    content_x1 = min(width - 1, round(width * 0.26))
    pale_rail_bands = 0
    icon_rail_bands = 0
    band_count = 8
    y_start = 0.10
    band_height = 0.105

    for index in range(band_count):
        y0 = round(height * (y_start + index * band_height))
        y1 = min(height, round(height * (y_start + (index + 1) * band_height)))
        if y1 <= y0:
            continue
        rail_pixels = list(rgb.crop((0, y0, rail_x1, y1)).getdata())
        content_pixels = list(rgb.crop((content_x0, y0, content_x1, y1)).getdata())
        if not rail_pixels or not content_pixels:
            continue

        def neutral_bright_ratio(pixels) -> float:
            count = sum(
                1
                for red, green, blue in pixels
                if min(red, green, blue) >= 150
                and max(red, green, blue) - min(red, green, blue) <= 50
            )
            return count / len(pixels)

        rail_ratio = neutral_bright_ratio(rail_pixels)
        content_ratio = neutral_bright_ratio(content_pixels)
        rail_luma = sum((red + green + blue) / 3 for red, green, blue in rail_pixels) / len(rail_pixels)
        content_luma = sum((red + green + blue) / 3 for red, green, blue in content_pixels) / len(content_pixels)
        if rail_ratio >= 0.78 and content_ratio <= 0.45 and rail_luma >= content_luma + 45:
            pale_rail_bands += 1

        icon_pixels = list(rgb.crop((round(width * 0.02), y0, round(width * 0.08), y1)).getdata())
        icon_ratio = sum(
            1
            for red, green, blue in icon_pixels
            if min(red, green, blue) >= 190
            and max(red, green, blue) - min(red, green, blue) <= 50
        ) / len(icon_pixels)
        content_icon_ratio = sum(
            1
            for red, green, blue in content_pixels
            if min(red, green, blue) >= 190
            and max(red, green, blue) - min(red, green, blue) <= 50
        ) / len(content_pixels)
        if icon_ratio >= 0.055 and icon_ratio >= content_icon_ratio + 0.04:
            icon_rail_bands += 1

    return pale_rail_bands >= 6 or icon_rail_bands >= 6


def looks_like_login_form_shell(image) -> bool:
    try:
        detect_login_controls(image)
    except Exception:
        return False
    return True


def looks_like_authenticated_game_shell(image) -> bool:
    """Return true only for visual structures that exist after authentication."""
    if looks_like_login_form_shell(image):
        return False
    if has_top_right_green_shop_cart(image):
        return True
    if has_authenticated_left_navigation_rail(image):
        return True
    glyph = top_left_glyph(image)
    if glyph == "close_x":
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
    parser.add_argument("--switch-server-only", action="store_true", help="Only perform target-server matching and do not type credentials.")
    parser.add_argument("--email-point", help="Agent-confirmed email field point as x,y in window-relative pixels.")
    parser.add_argument("--password-point", help="Agent-confirmed password field point as x,y in window-relative pixels.")
    parser.add_argument("--login-button-point", help="Agent-confirmed login button point as x,y in window-relative pixels.")
    parser.add_argument(
        "--force-clear-fields",
        action="store_true",
        help="Compatibility option; fields are always cleared before input.",
    )
    parser.add_argument("--target-server", choices=["asia", "eu", "na"], help="Switch the visible login-page server before entering credentials.")
    parser.add_argument("--timing-output", help="Write a secret-free JSON timing report to this path.")
    parser.add_argument("--trace-dir", help="Write step screenshots for server-switch diagnostics.")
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


def password_clear_point(image, rect: Rect) -> tuple[int, int] | None:
    """Locate the gray X that this login form displays only for a nonempty field."""
    x_center = rect.right - round(rect.height * 0.42)
    y_center = rect.center[1]
    radius = max(3, round(rect.height * 0.115))
    tolerance = max(1, round(rect.height * 0.045))
    pixels = image.convert("RGB").load()
    for y in range(y_center - tolerance, y_center + tolerance + 1):
        for x in range(x_center - tolerance, x_center + tolerance + 1):
            if not (radius <= x < image.width - radius and radius <= y < image.height - radius):
                continue
            center = sum(pixels[x, y]) / 3
            ring = (pixels[x - radius, y], pixels[x + radius, y], pixels[x, y - radius], pixels[x, y + radius])
            if all(max(color) - min(color) < 35 and sum(color) / 3 > max(95, center + 48) for color in ring):
                return x, y
    return None


def click_login_control_once(hwnd: int, x: int, y: int) -> None:
    import win32gui

    left, top, _, _ = win32gui.GetWindowRect(hwnd)
    if win32gui.WindowFromPoint((left + x, top + y)) != hwnd:
        raise RuntimeError("login_control_window_obscured")
    click_single_relative(hwnd, x, y)


def password_mask_count(image, rect: Rect) -> int:
    """Count visible mask glyphs, excluding the thin caret and the clear icon."""
    pixels = image.convert("RGB").load()
    height = rect.height
    runs: list[int] = []
    width = 0
    for x in range(rect.left + round(height * 0.2), rect.right - height):
        bright = sum(
            min(pixels[x, y]) > 180 and max(pixels[x, y]) - min(pixels[x, y]) < 50
            for y in range(rect.top + round(height * 0.35), rect.top + round(height * 0.65))
        ) >= 3
        if bright:
            width += 1
        elif width:
            runs.append(width)
            width = 0
    if width:
        runs.append(width)
    return sum(width >= max(3, round(height * 0.04)) for width in runs)


def fill_field(
    hwnd: int,
    rect: Rect,
    text: str,
    *,
    direct_type: bool,
    virtual_key_type: bool = False,
    wm_char_type: bool = False,
    clear_icon: bool = False,
    verify_password: bool = False,
    wm_char_delay: float = DEFAULT_WM_CHAR_DELAY_SECONDS,
    focus_settle_seconds: float = DEFAULT_FIELD_FOCUS_SETTLE_SECONDS,
) -> None:
    import win32gui

    if clear_icon or verify_password:
        image = capture_window_image(hwnd)
        if verify_password:
            rect = detect_login_controls(image).password
        clear_point = password_clear_point(image, rect)
        if clear_point is not None:
            click_login_control_once(hwnd, *clear_point)
            time.sleep(focus_settle_seconds)
            if password_clear_point(capture_window_image(hwnd), rect) is not None:
                raise RuntimeError("login_field_clear_unverified")
        click_login_control_once(hwnd, *field_text_anchor(rect))
    else:
        click_login_control_once(hwnd, *field_text_anchor(rect))
        time.sleep(focus_settle_seconds)
        press_ctrl_a()
        time.sleep(DEFAULT_CLICK_SETTLE_SECONDS)
        press_backspace(64)
        time.sleep(DEFAULT_CLICK_SETTLE_SECONDS)
    time.sleep(focus_settle_seconds)
    if win32gui.GetForegroundWindow() != hwnd:
        raise RuntimeError("login_field_window_not_focused")
    if direct_type:
        if wm_char_type:
            type_wm_char_text(hwnd, text, delay_seconds=wm_char_delay)
        elif virtual_key_type:
            type_virtual_key_text(text)
        else:
            type_text(text)
    else:
        paste_text(text)
    if verify_password:
        deadline = time.perf_counter() + 2.0
        while True:
            image = capture_window_image(hwnd)
            if password_clear_point(image, rect) is not None and password_mask_count(image, rect) == len(text):
                break
            if time.perf_counter() >= deadline:
                raise RuntimeError("login_password_input_unverified")
            time.sleep(DEFAULT_CLICK_SETTLE_SECONDS)


def wait_for_login_form_exit(hwnd: int, timeout_seconds: float) -> bool:
    deadline = time.perf_counter() + timeout_seconds
    authenticated_frames = 0
    while time.perf_counter() < deadline:
        image = capture_window_image(hwnd)
        authenticated_frames = authenticated_frames + 1 if looks_like_authenticated_game_shell(image) else 0
        if authenticated_frames >= LOGIN_AUTHENTICATED_STABLE_FRAMES:
            return True
        time.sleep(0.5)
    return False


class LoginServerReadyError(RuntimeError):
    def __init__(self, message: str, detection: dict[str, object]) -> None:
        super().__init__(message)
        self.detection = detection


def wait_for_login_controls(
    title_keyword: str,
    timeout_seconds: float,
    *,
    target_server: str | None = None,
    trace_dir: str | None = None,
) -> tuple[object, object, LoginControls | None, dict[str, object] | None]:
    deadline = time.perf_counter() + max(0.0, timeout_seconds)
    started_at = time.perf_counter()
    target = normalize_server(target_server)
    if target_server and not target:
        raise RuntimeError(f"unsupported target server: {target_server}")
    last_error = "login controls not checked"
    attempts = 0
    last_detection: dict[str, object] | None = None
    while True:
        try:
            hwnd = focus_window(title_keyword)
            image = capture_window_image(hwnd)
            if looks_like_authenticated_game_shell(image):
                return hwnd, image, None, None
            try:
                controls = detect_login_controls(image)
                if not looks_like_login_form_shell(image):
                    return hwnd, image, None, None
                if not target:
                    return hwnd, image, controls, None
                attempts += 1
                detected = detect_login_selected_server(image)
                detected = {
                    **detected,
                    "attempt_count": attempts,
                    "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 1),
                }
                last_detection = detected
                crop, _crop_box = login_server_status_crop(image)
                save_trace_image(trace_dir, "00_login_server_status_wait.png", crop)
                current = str(detected.get("server") or "")
                if detected.get("status") == "ready" and current:
                    return hwnd, image, controls, detected
                last_error = f"login server status unavailable on first login frame: {detected.get('status')}"
            except LoginServerReadyError:
                raise
            except Exception as detect_exc:
                last_error = str(detect_exc)
                if top_left_glyph(image) == "close_x" and not looks_like_login_form_shell(image):
                    return hwnd, image, None, None
            if time.perf_counter() >= deadline:
                detail = dict(last_detection or {})
                detail.update({
                    "attempt_count": attempts,
                    "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 1),
                })
                message = (
                    f"login controls/server status not ready within {timeout_seconds:.1f}s: "
                    f"{last_error}; detection={json.dumps(detail, ensure_ascii=False)}"
                )
                if target:
                    raise LoginServerReadyError(message, detail)
                raise RuntimeError(message)
            time.sleep(0.5)
        except Exception as exc:
            last_error = str(exc)
            if isinstance(exc, LoginServerReadyError):
                raise
            try:
                if "image" in locals() and looks_like_authenticated_game_shell(image):
                    return hwnd, image, None, None
            except Exception:
                pass
            if time.perf_counter() >= deadline:
                if isinstance(exc, LoginServerReadyError):
                    raise
                detail = dict(last_detection or {})
                detail.update({
                    "attempt_count": attempts,
                    "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 1),
                })
                if target:
                    raise LoginServerReadyError(
                        f"login controls/server status not ready within {timeout_seconds:.1f}s: {last_error}",
                        detail,
                    ) from exc
                raise RuntimeError(
                    f"login controls/server status not ready within {timeout_seconds:.1f}s: {last_error}"
                ) from exc
            time.sleep(0.5)


def main() -> int:
    require_windows()
    enable_dpi_awareness()
    args = parse_args()
    timing = LoginTiming.start()

    initial_server_detection: dict[str, object] | None = None
    if args.wait_login_ready_timeout > 0:
        step = time.perf_counter()
        manual_controls_requested = any((args.email_point, args.password_point, args.login_button_point))
        if manual_controls_requested:
            hwnd = focus_window(args.window_title_keyword)
            image = capture_window_image(hwnd)
            controls = manual_login_controls_from_args(args, image.size)
        else:
            try:
                hwnd, image, controls, initial_server_detection = wait_for_login_controls(
                    args.window_title_keyword,
                    args.wait_login_ready_timeout,
                    target_server=args.target_server,
                    trace_dir=args.trace_dir,
                )
            except LoginServerReadyError as exc:
                timing.mark("wait_login_ready", step)
                detected = exc.detection
                server_match = {
                    "checked": True,
                    "target_server": normalize_server(args.target_server),
                    "current_server": str(detected.get("server") or ""),
                    "detect_method": detected.get("method"),
                    "detection_status": detected.get("status"),
                    "server_line": detected.get("server_line"),
                    "ocr_text": detected.get("ocr_text"),
                    "attempt_count": detected.get("attempt_count"),
                    "elapsed_ms": detected.get("elapsed_ms"),
                    "status": "server_detection_unavailable",
                    "reason": f"login_server_status_{detected.get('status') or 'unavailable'}",
                }
                write_timing_report(
                    args.timing_output,
                    timing.as_report(controls=None, input_mode=None, submitted=False, server_match=server_match),
                )
                raise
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
    server_match: dict[str, object] | None = None
    if args.target_server:
        step = time.perf_counter()
        if args.dry_run:
            detected = detect_login_selected_server(image)
            server_match = {
                "checked": True,
                "target_server": normalize_server(args.target_server),
                "current_server": str(detected.get("server") or ""),
                "detect_method": detected.get("method"),
                "ocr_text": detected.get("ocr_text"),
                "status": "dry_run_no_switch",
            }
        else:
            server_match = maybe_match_login_server(
                hwnd,
                image,
                args.target_server,
                trace_dir=args.trace_dir,
                initial_detection=initial_server_detection,
            )
            if server_match.get("status") == "server_switched" and not args.switch_server_only:
                image = capture_window_image(hwnd)
                manual_controls = manual_login_controls_from_args(args, image.size)
                controls = manual_controls or detect_login_controls(image)
        timing.mark("match_login_server", step)
        allowed_server_statuses = {"server_already_matched", "server_switched"}
        if not args.dry_run and server_match.get("status") not in allowed_server_statuses:
            write_timing_report(
                args.timing_output,
                timing.as_report(controls=controls, input_mode=None, submitted=False, server_match=server_match),
            )
            raise RuntimeError(
                f"login blocked because target server was not verified: {server_match.get('status')}"
            )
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
            "server_match": server_match,
            "timing": timing.as_report(
                controls=controls,
                input_mode=None,
                submitted=False,
                server_match=server_match,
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
    if args.switch_server_only:
        write_timing_report(
            args.timing_output,
            timing.as_report(controls=controls, input_mode=None, submitted=False, server_match=server_match),
        )
        print("server matching completed without credential input")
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
        focus_settle_seconds=DEFAULT_PASSWORD_FIELD_FOCUS_SETTLE_SECONDS,
    )
    timing.mark("fill_email", step)
    email = ""

    step = time.perf_counter()
    time.sleep(DEFAULT_AFTER_EMAIL_INPUT_SETTLE_SECONDS)
    timing.mark("settle_after_email_input", step)

    step = time.perf_counter()
    fill_field(
        hwnd,
        controls.password,
        password,
        direct_type=not use_clipboard,
        virtual_key_type=use_virtual_key,
        wm_char_type=use_wm_char,
        verify_password=True,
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
            timing.as_report(controls=controls, input_mode=input_mode, submitted=False, server_match=server_match),
        )
        write_agent_review_packet(
            args.agent_review_output,
            image=capture_window_image(hwnd),
            reason="filled_fields_pre_submit_review_requested",
            timing=timing,
            controls=controls,
            input_mode=input_mode,
            submitted=False,
        )
        print("login fields filled via detected controls")
        return 0
    step = time.perf_counter()
    image = capture_window_image(hwnd)
    verified_controls = detect_login_controls(image)
    if password_clear_point(image, verified_controls.password) is None:
        raise RuntimeError("login_password_input_unverified_before_submit")
    click_login_control_once(hwnd, *verified_controls.login_button.center)
    timing.mark("submit_click", step)
    login_form_exited = None
    if args.wait_login_exit_timeout > 0:
        step = time.perf_counter()
        login_form_exited = wait_for_login_form_exit(hwnd, args.wait_login_exit_timeout)
        timing.mark("wait_authenticated_game", step)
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
            server_match=server_match,
        ),
    )
    if login_form_exited is False:
        print("login form remained visible after submission")
        return 1
    print("login submitted via detected controls")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
