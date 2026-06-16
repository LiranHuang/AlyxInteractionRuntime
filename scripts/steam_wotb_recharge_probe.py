#!/usr/bin/env python3
"""M0 environment probe for Steam WOTB recharge automation.

This script does not log in, does not type credentials, and does not perform
payment actions. It only checks whether the host can control and observe a
Windows GUI session well enough for the later automation stages.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


STEAM_WOTB_APP_ID = "444200"
WINDOW_KEYWORDS = ("steam", "world of tanks", "wot blitz", "wotb", "坦克世界", "闪电战")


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
class WindowInfo:
    title: str
    process: str | None = None
    pid: int | None = None
    rect: list[int] | None = None


@dataclass
class ProbeCapabilities:
    launch_steam: bool = False
    locate_window: bool = False
    focus_window: bool = False
    capture_window: bool = False
    click_window: bool = False
    type_text: bool = False


@dataclass
class ProbeReport:
    ok: bool
    preferred_control_path: str
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    os_name: str = ""
    os_version: str = ""
    python_version: str = ""
    is_windows: bool = False
    steam_installed: bool = False
    steam_executable: str | None = None
    steam_uri_supported: bool = False
    wotb_app_id_or_launch_target: str = STEAM_WOTB_APP_ID
    pywinauto_available: bool = False
    uia_available: bool = False
    win32gui_available: bool = False
    win32api_available: bool = False
    autohotkey_available: bool = False
    pillow_imagegrab_available: bool = False
    pyautogui_available: bool = False
    screenshot_available: bool = False
    active_windows: list[WindowInfo] = field(default_factory=list)
    candidate_game_windows: list[WindowInfo] = field(default_factory=list)
    capabilities: ProbeCapabilities = field(default_factory=ProbeCapabilities)


def module_available(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def command_available(name: str) -> bool:
    return shutil.which(name) is not None


def run_text(command: list[str]) -> str:
    try:
        result = subprocess.run(
            command,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()


def find_steam_executable(is_windows: bool) -> str | None:
    candidates: list[str] = []

    which_steam = shutil.which("steam.exe" if is_windows else "steam")
    if which_steam:
        candidates.append(which_steam)

    if is_windows:
        candidates.extend(
            [
                os.path.expandvars(r"%ProgramFiles(x86)%\Steam\steam.exe"),
                os.path.expandvars(r"%ProgramFiles%\Steam\steam.exe"),
            ]
        )
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                steam_path, _ = winreg.QueryValueEx(key, "SteamExe")
                candidates.append(str(steam_path))
        except OSError:
            pass
    else:
        candidates.extend(["/usr/bin/steam", "/usr/local/bin/steam"])

    for candidate in candidates:
        path = Path(candidate)
        if path.exists():
            return str(path)
    return None


def probe_steam_uri(is_windows: bool) -> bool:
    if is_windows:
        output = run_text(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                r"if (Test-Path Registry::HKEY_CLASSES_ROOT\steam) { 'steam-uri-ok' }",
            ]
        )
        return bool(output)
    return command_available("xdg-open") and bool(shutil.which("steam"))


def enumerate_windows_with_pygetwindow() -> list[WindowInfo]:
    if not module_available("pygetwindow"):
        return []
    try:
        import pygetwindow
    except Exception:
        return []

    windows: list[WindowInfo] = []
    for window in pygetwindow.getAllWindows():
        title = getattr(window, "title", "") or ""
        if not title.strip():
            continue
        rect = [
            int(getattr(window, "left", 0)),
            int(getattr(window, "top", 0)),
            int(getattr(window, "width", 0)),
            int(getattr(window, "height", 0)),
        ]
        windows.append(WindowInfo(title=title, rect=rect))
    return windows


def enumerate_windows_with_win32gui() -> list[WindowInfo]:
    if not module_available("win32gui"):
        return []
    try:
        import win32gui
        import win32process
    except Exception:
        return []

    windows: list[WindowInfo] = []

    def collect(hwnd: int, _: Any) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd).strip()
        if not title:
            return
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        windows.append(
            WindowInfo(
                title=title,
                pid=int(pid),
                rect=[int(left), int(top), int(right - left), int(bottom - top)],
            )
        )

    try:
        win32gui.EnumWindows(collect, None)
    except Exception:
        return []
    return windows


def enumerate_windows_fallback(is_windows: bool) -> list[WindowInfo]:
    if is_windows:
        output = run_text(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-Process | Where-Object {$_.MainWindowTitle} | Select-Object Id,ProcessName,MainWindowTitle | ConvertTo-Json -Compress",
            ]
        )
        if not output:
            return []
        try:
            parsed = json.loads(output)
        except json.JSONDecodeError:
            return []
        rows = parsed if isinstance(parsed, list) else [parsed]
        return [
            WindowInfo(
                title=str(row.get("MainWindowTitle", "")),
                process=str(row.get("ProcessName", "")),
                pid=int(row["Id"]) if row.get("Id") is not None else None,
            )
            for row in rows
            if row.get("MainWindowTitle")
        ]

    if command_available("wmctrl"):
        output = run_text(["wmctrl", "-lp"])
        windows = []
        for line in output.splitlines():
            parts = line.split(None, 4)
            if len(parts) == 5:
                windows.append(WindowInfo(title=parts[4], pid=int(parts[2]) if parts[2].isdigit() else None))
        return windows
    return []


def enumerate_windows(is_windows: bool) -> list[WindowInfo]:
    for provider in (enumerate_windows_with_win32gui, enumerate_windows_with_pygetwindow):
        windows = provider()
        if windows:
            return windows
    return enumerate_windows_fallback(is_windows)


def screenshot_available() -> tuple[bool, bool, bool]:
    pillow = module_available("PIL.ImageGrab")
    pyautogui = module_available("pyautogui")
    available = False

    if pillow:
        try:
            from PIL import ImageGrab

            image = ImageGrab.grab()
            available = image.width > 0 and image.height > 0
        except Exception:
            available = False

    if not available and pyautogui:
        try:
            import pyautogui as pag

            image = pag.screenshot()
            available = image.width > 0 and image.height > 0
        except Exception:
            available = False

    return available, pillow, pyautogui


def candidate_windows(windows: list[WindowInfo]) -> list[WindowInfo]:
    candidates = []
    for window in windows:
        text = f"{window.title} {window.process or ''}".lower()
        if any(keyword in text for keyword in WINDOW_KEYWORDS):
            candidates.append(window)
    return candidates


def choose_path(report: ProbeReport) -> None:
    caps = report.capabilities
    caps.launch_steam = report.steam_installed or report.steam_uri_supported
    caps.locate_window = bool(report.active_windows)
    caps.focus_window = report.is_windows and (report.win32gui_available or report.pywinauto_available)
    caps.capture_window = report.screenshot_available
    caps.click_window = report.is_windows and (
        report.win32api_available
        or report.pyautogui_available
        or report.pywinauto_available
        or report.autohotkey_available
    )
    caps.type_text = caps.click_window

    if not report.is_windows:
        report.blockers.append("M0 requires a Windows GUI host for Steam/WOTB automation.")
    if not caps.launch_steam:
        report.blockers.append("Steam launch path was not found.")
    if not caps.capture_window:
        report.blockers.append("No screenshot path is available.")

    if report.pywinauto_available and report.win32gui_available and caps.focus_window and caps.capture_window:
        report.preferred_control_path = "windows_ui"
    elif caps.capture_window and caps.click_window:
        report.preferred_control_path = "vision"
    else:
        report.preferred_control_path = "blocked"

    report.ok = report.preferred_control_path != "blocked"


def build_report() -> ProbeReport:
    enable_dpi_awareness()
    is_windows = platform.system().lower() == "windows"
    screenshot_ok, pillow_ok, pyautogui_ok = screenshot_available()
    windows = enumerate_windows(is_windows)

    report = ProbeReport(
        ok=False,
        preferred_control_path="blocked",
        os_name=platform.system(),
        os_version=platform.platform(),
        python_version=sys.version.split()[0],
        is_windows=is_windows,
        steam_executable=find_steam_executable(is_windows),
        steam_uri_supported=probe_steam_uri(is_windows),
        pywinauto_available=module_available("pywinauto"),
        uia_available=module_available("comtypes") or module_available("uiautomation"),
        win32gui_available=module_available("win32gui"),
        win32api_available=module_available("win32api") and module_available("win32con"),
        autohotkey_available=command_available("AutoHotkey.exe") or command_available("autohotkey"),
        pillow_imagegrab_available=pillow_ok,
        pyautogui_available=pyautogui_ok,
        screenshot_available=screenshot_ok,
        active_windows=windows,
        candidate_game_windows=candidate_windows(windows),
    )
    report.steam_installed = bool(report.steam_executable)
    choose_path(report)

    if not report.candidate_game_windows:
        report.warnings.append("No Steam/WOTB candidate window is currently visible.")
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe Windows GUI automation readiness for Steam WOTB recharge.")
    parser.add_argument("--output", help="Optional path to write the JSON probe report.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    report = build_report()
    payload = asdict(report)
    json_text = json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None)

    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json_text + "\n", encoding="utf-8")

    print(json_text)
    return 0 if report.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
