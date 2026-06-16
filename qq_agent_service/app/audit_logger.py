from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
AUDIT_PATH = SERVICE_ROOT.parent / 'logs' / 'audit.jsonl'
SENSITIVE_KEYS = {'token', 'auth', 'authorization', 'auth_profile', 'auth-profile', 'cookie'}
_AUDIT_LOCK = threading.Lock()


def preview_text(text: Any, max_len: int = 120) -> str:
    value = str(text or '')
    value = re.sub(r'\s+', ' ', value).strip()
    return value[:max_len]


def safe_user_id(value: Any) -> str:
    s = str(value or '').strip()
    return s[-6:] if s.isdigit() and len(s) > 6 else s


def safe_group_id(value: Any) -> str:
    s = str(value or '').strip()
    return s[-6:] if s.isdigit() and len(s) > 6 else s


def redact_sensitive(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            kl = str(k or '').strip().lower()
            if kl in SENSITIVE_KEYS or 'token' in kl or 'cookie' in kl or 'auth' == kl:
                out[k] = '[REDACTED]'
                continue
            out[k] = redact_sensitive(v)
        return out
    if isinstance(value, list):
        return [redact_sensitive(x) for x in value[:30]]
    if isinstance(value, str):
        s = value
        if len(s) > 1500:
            s = s[:1500] + '...'
        if 'auth-profile' in s.lower() or 'token=' in s.lower() or 'authorization:' in s.lower():
            return '[REDACTED_TEXT]'
        if s.startswith('data:') and 'base64,' in s:
            return '[BASE64_REDACTED]'
        if len(s) > 200 and re.fullmatch(r'[A-Za-z0-9+/=\s]+', s):
            return '[LONG_BASE64_LIKE_REDACTED]'
        if '<html' in s.lower() and len(s) > 200:
            return preview_text(s, 200)
        return s
    return value


def _now_ms() -> int:
    return int(time.time() * 1000)


def audit(event: str, **fields: Any) -> None:
    payload = redact_sensitive(fields)
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    record = {'event_type': str(event), 'timestamp_ms': _now_ms(), 'payload': payload}
    with _AUDIT_LOCK:
        with AUDIT_PATH.open('a', encoding='utf-8') as f:
            f.write(json.dumps(record, ensure_ascii=False) + '\n')


def cleanup_audit_events(event_types: set[str], *, retention_seconds: int = 86_400, drop_legacy_without_timestamp: bool = False) -> dict[str, int]:
    """Remove expired audit lines for selected event types only.

    Audit is append-only by default. This helper is the single retention owner for
    noisy polling events; it never deletes unrelated audit events.
    """
    selected = {str(x).strip() for x in event_types if str(x).strip()}
    if not selected or not AUDIT_PATH.exists():
        return {'removed': 0, 'kept': 0, 'bad_lines': 0}
    cutoff_ms = _now_ms() - max(1, int(retention_seconds or 86_400)) * 1000
    tmp_path = AUDIT_PATH.with_suffix(AUDIT_PATH.suffix + '.tmp')
    removed = 0
    kept = 0
    bad_lines = 0
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _AUDIT_LOCK:
        with AUDIT_PATH.open('r', encoding='utf-8', errors='replace') as src, tmp_path.open('w', encoding='utf-8') as dst:
            for line in src:
                raw = line.rstrip('\n')
                if not raw:
                    continue
                try:
                    entry = json.loads(raw)
                except Exception:
                    bad_lines += 1
                    dst.write(line)
                    kept += 1
                    continue
                event = str(entry.get('event_type') or '').strip()
                if event not in selected:
                    dst.write(line)
                    kept += 1
                    continue
                ts = entry.get('timestamp_ms')
                try:
                    ts_ms = int(ts)
                except Exception:
                    if drop_legacy_without_timestamp:
                        removed += 1
                        continue
                    dst.write(line)
                    kept += 1
                    continue
                if ts_ms < cutoff_ms:
                    removed += 1
                    continue
                dst.write(line)
                kept += 1
        os.replace(tmp_path, AUDIT_PATH)
    return {'removed': removed, 'kept': kept, 'bad_lines': bad_lines}
