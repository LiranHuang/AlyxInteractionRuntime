from __future__ import annotations

import re
from typing import Any


def openclaw_readable_path(value: Any) -> str:
    """Return a path OpenClaw in WSL can read without changing native tool paths."""
    text = str(value or '').strip()
    if not text:
        return ''
    normalized = text.replace('\\', '/')
    drive_match = re.match(r'^([A-Za-z]):/(.+)$', normalized)
    if drive_match:
        drive, remainder = drive_match.groups()
        return f'/mnt/{drive.lower()}/{remainder}'
    return normalized if normalized.startswith(('/mnt/', '/home/')) else text


def windows_native_path(value: Any) -> str:
    """Return a Windows path for the Windows-side click executor."""
    text = str(value or '').strip()
    match = re.match(r'^/mnt/([A-Za-z])/(.+)$', text.replace('\\', '/'))
    if not match:
        return text
    drive, remainder = match.groups()
    return f'{drive.upper()}:\\{remainder.replace("/", chr(92))}'
