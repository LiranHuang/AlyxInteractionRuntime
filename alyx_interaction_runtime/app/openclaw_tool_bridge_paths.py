from __future__ import annotations

import platform
import re
from pathlib import Path
from typing import Any


def _instance_wire_path(text: str) -> str:
    normalized = text.replace('\\', '/')
    mappings = (('/var/lib/alyx/artifacts', '@artifact:'),)
    for source, prefix in mappings:
        if normalized != source and not normalized.startswith(source + '/'):
            continue
        suffix = normalized[len(source):].lstrip('/')
        return f'{prefix}{suffix}'
    return ''


def openclaw_readable_path(value: Any) -> str:
    """Return a model-readable path without changing the native artifact owner."""
    text = str(value or '').strip()
    if not text:
        return ''
    normalized = text.replace('\\', '/')
    if normalized.startswith(('/opt/alyx/', '/var/lib/alyx/')):
        return normalized
    drive_match = re.match(r'^([A-Za-z]):/(.+)$', normalized)
    if drive_match:
        if platform.system() == 'Windows':
            return text
        drive, remainder = drive_match.groups()
        return f'/mnt/{drive.lower()}/{remainder}'
    return normalized if normalized.startswith(('/mnt/', '/home/')) else text


def windows_native_path(value: Any) -> str:
    """Return a Windows path for the Windows-side click executor."""
    text = str(value or '').strip()
    token = _instance_wire_path(text)
    if token:
        return token
    match = re.match(r'^/mnt/([A-Za-z])/(.+)$', text.replace('\\', '/'))
    if not match:
        return text
    drive, remainder = match.groups()
    return f'{drive.upper()}:\\{remainder.replace("/", chr(92))}'
