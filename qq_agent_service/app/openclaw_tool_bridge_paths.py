from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any


def _configured_windows_path(text: str) -> str:
    normalized = text.replace('\\', '/')
    mappings = (
        ('/opt/alyx/artifacts', str(os.environ.get('ALYX_WINDOWS_ARTIFACT_ROOT') or '').strip()),
        ('/opt/alyx', str(os.environ.get('ALYX_WINDOWS_REPO_ROOT') or '').strip()),
    )
    for source, target in mappings:
        if not target or (normalized != source and not normalized.startswith(source + '/')):
            continue
        suffix = normalized[len(source):].lstrip('/')
        return str(Path(target) / Path(suffix)) if suffix else str(Path(target))
    return ''


def openclaw_readable_path(value: Any) -> str:
    """Return a model-readable path without changing the native artifact owner."""
    text = str(value or '').strip()
    if not text:
        return ''
    normalized = text.replace('\\', '/')
    if normalized.startswith('/opt/alyx/'):
        return normalized
    drive_match = re.match(r'^([A-Za-z]):/(.+)$', normalized)
    if drive_match:
        drive, remainder = drive_match.groups()
        return f'/mnt/{drive.lower()}/{remainder}'
    return normalized if normalized.startswith(('/mnt/', '/home/')) else text


def windows_native_path(value: Any) -> str:
    """Return a Windows path for the Windows-side click executor."""
    text = str(value or '').strip()
    configured = _configured_windows_path(text)
    if configured:
        return configured
    match = re.match(r'^/mnt/([A-Za-z])/(.+)$', text.replace('\\', '/'))
    if not match:
        return text
    drive, remainder = match.groups()
    return f'{drive.upper()}:\\{remainder.replace("/", chr(92))}'
