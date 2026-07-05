#!/usr/bin/env python3
"""Canonical window placement helpers for Steam WOTB automation."""

from __future__ import annotations

import os
import platform
from typing import Any


DEFAULT_TARGET_MONITOR = 'primary'
TARGET_MONITOR_ENV = 'STEAM_WOTB_TARGET_MONITOR'


def _monitor_rect_size(record: dict[str, Any]) -> tuple[int, int]:
    left, top, right, bottom = record['work_rect']
    return max(0, int(right) - int(left)), max(0, int(bottom) - int(top))


def _select_target_monitor(records: list[dict[str, Any]], target: str | None = None) -> dict[str, Any] | None:
    if not records:
        return None
    key = (target or os.environ.get(TARGET_MONITOR_ENV) or DEFAULT_TARGET_MONITOR).strip().lower()
    if key in {'', 'primary', 'builtin', 'internal', 'laptop'}:
        for record in records:
            if record.get('primary'):
                return record
        return records[0]
    if key in {'smallest', 'min'}:
        return min(records, key=lambda record: _monitor_rect_size(record)[0] * _monitor_rect_size(record)[1])
    if key in {'largest', 'max'}:
        return max(records, key=lambda record: _monitor_rect_size(record)[0] * _monitor_rect_size(record)[1])
    if key == 'leftmost':
        return min(records, key=lambda record: int(record['work_rect'][0]))
    if key == 'rightmost':
        return max(records, key=lambda record: int(record['work_rect'][0]))
    for record in records:
        name = str(record.get('device') or '').lower()
        if key and key in name:
            return record
    return None


def windows_monitor_records() -> list[dict[str, Any]]:
    if platform.system().lower() != 'windows':
        return []
    try:
        import win32api
        import win32con
    except Exception:
        return []
    records: list[dict[str, Any]] = []
    try:
        monitors = win32api.EnumDisplayMonitors()
    except Exception:
        return []
    for monitor in monitors:
        handle = monitor[0]
        try:
            info = win32api.GetMonitorInfo(handle)
        except Exception:
            continue
        monitor_rect = [int(value) for value in info.get('Monitor', (0, 0, 0, 0))]
        work_rect = [int(value) for value in info.get('Work', monitor_rect)]
        records.append({
            'device': str(info.get('Device') or ''),
            'monitor_rect': monitor_rect,
            'work_rect': work_rect,
            'primary': bool(int(info.get('Flags') or 0) & win32con.MONITORINFOF_PRIMARY),
        })
    return records


def ensure_window_on_target_monitor(hwnd: int | None, *, target: str | None = None) -> dict[str, Any]:
    if platform.system().lower() != 'windows' or not hwnd:
        return {'moved': False, 'reason': 'not_windows_or_no_window'}
    try:
        import win32con
        import win32gui
    except Exception as exc:
        return {'moved': False, 'reason': f'win32_unavailable:{exc.__class__.__name__}'}

    monitors = windows_monitor_records()
    selected = _select_target_monitor(monitors, target)
    if not selected:
        return {'moved': False, 'reason': 'target_monitor_not_found', 'target': target or os.environ.get(TARGET_MONITOR_ENV) or DEFAULT_TARGET_MONITOR}

    left, top, right, bottom = [int(value) for value in win32gui.GetWindowRect(hwnd)]
    width = max(1, right - left)
    height = max(1, bottom - top)
    work_left, work_top, work_right, work_bottom = selected['work_rect']
    work_width = max(1, int(work_right) - int(work_left))
    work_height = max(1, int(work_bottom) - int(work_top))
    center_x = left + width // 2
    center_y = top + height // 2
    already_on_target = work_left <= center_x <= work_right and work_top <= center_y <= work_bottom
    fits_target = width <= work_width and height <= work_height
    if already_on_target and fits_target:
        return {'moved': False, 'reason': 'already_on_target_monitor', 'target_monitor': selected}

    new_width = min(width, work_width)
    new_height = min(height, work_height)
    win32gui.SetWindowPos(
        hwnd,
        win32con.HWND_NOTOPMOST,
        int(work_left),
        int(work_top),
        int(new_width),
        int(new_height),
        win32con.SWP_NOZORDER | win32con.SWP_SHOWWINDOW,
    )
    return {
        'moved': True,
        'reason': 'placed_on_target_monitor',
        'target_monitor': selected,
        'from_rect': [left, top, width, height],
        'to_rect': [int(work_left), int(work_top), int(new_width), int(new_height)],
    }
