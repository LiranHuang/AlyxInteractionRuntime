from __future__ import annotations

import fcntl
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]


def default_audit_path() -> Path:
    configured = str(os.environ.get('QQAGENT_AUDIT_PATH') or '').strip()
    return Path(configured) if configured else SERVICE_ROOT.parent / 'logs' / 'audit.jsonl'


AUDIT_PATH = default_audit_path()
SENSITIVE_KEYS = {'token', 'auth', 'authorization', 'auth_profile', 'auth-profile', 'cookie'}
_AUDIT_LOCK = threading.Lock()
_AUDIT_PROCESS_LOCK_PATH = AUDIT_PATH.with_suffix(AUDIT_PATH.suffix + '.lock')
_AUDIT_MAX_BYTES = max(1024 * 1024, int(os.environ.get('QQAGENT_AUDIT_MAX_BYTES', str(64 * 1024 * 1024))))
_AUDIT_BACKUP_COUNT = max(1, int(os.environ.get('QQAGENT_AUDIT_BACKUP_COUNT', '5')))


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


def read_tail_lines(path: Path, *, max_lines: int = 4000, max_bytes: int = 8 * 1024 * 1024) -> list[str]:
    """Read a bounded suffix from an append-only text log."""
    if not path.exists():
        return []
    chunks: list[bytes] = []
    line_count = 0
    bytes_read = 0
    with path.open('rb') as stream:
        stream.seek(0, os.SEEK_END)
        position = stream.tell()
        while position > 0 and line_count <= max_lines and bytes_read < max_bytes:
            chunk_size = min(64 * 1024, position, max_bytes - bytes_read)
            position -= chunk_size
            stream.seek(position)
            chunk = stream.read(chunk_size)
            chunks.append(chunk)
            bytes_read += len(chunk)
            line_count += chunk.count(b'\n')
    data = b''.join(reversed(chunks))
    if position > 0:
        boundary = data.find(b'\n')
        data = data[boundary + 1:] if boundary >= 0 else b''
    return data.decode('utf-8', errors='replace').splitlines()[-max_lines:]


def _rotate_if_needed_locked(incoming_bytes: int = 0) -> bool:
    try:
        current_size = AUDIT_PATH.stat().st_size
    except FileNotFoundError:
        return False
    if current_size + max(0, int(incoming_bytes)) <= _AUDIT_MAX_BYTES:
        return False
    oldest = AUDIT_PATH.with_name(f'{AUDIT_PATH.name}.{_AUDIT_BACKUP_COUNT}')
    oldest.unlink(missing_ok=True)
    for index in range(_AUDIT_BACKUP_COUNT - 1, 0, -1):
        source = AUDIT_PATH.with_name(f'{AUDIT_PATH.name}.{index}')
        if source.exists():
            os.replace(source, AUDIT_PATH.with_name(f'{AUDIT_PATH.name}.{index + 1}'))
    os.replace(AUDIT_PATH, AUDIT_PATH.with_name(f'{AUDIT_PATH.name}.1'))
    return True


def rotate_audit_log_if_needed() -> bool:
    """Rotate the canonical audit log under a process-safe lock."""
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _AUDIT_LOCK, _AUDIT_PROCESS_LOCK_PATH.open('a+', encoding='utf-8') as process_lock:
        fcntl.flock(process_lock.fileno(), fcntl.LOCK_EX)
        try:
            return _rotate_if_needed_locked()
        finally:
            fcntl.flock(process_lock.fileno(), fcntl.LOCK_UN)


def audit(event: str, **fields: Any) -> None:
    payload = redact_sensitive(fields)
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    record = {'event_type': str(event), 'timestamp_ms': _now_ms(), 'payload': payload}
    line = json.dumps(record, ensure_ascii=False) + '\n'
    with _AUDIT_LOCK, _AUDIT_PROCESS_LOCK_PATH.open('a+', encoding='utf-8') as process_lock:
        fcntl.flock(process_lock.fileno(), fcntl.LOCK_EX)
        try:
            _rotate_if_needed_locked(len(line.encode('utf-8')))
            with AUDIT_PATH.open('a', encoding='utf-8') as stream:
                stream.write(line)
        finally:
            fcntl.flock(process_lock.fileno(), fcntl.LOCK_UN)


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
    with _AUDIT_LOCK, _AUDIT_PROCESS_LOCK_PATH.open('a+', encoding='utf-8') as process_lock:
        fcntl.flock(process_lock.fileno(), fcntl.LOCK_EX)
        try:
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
        finally:
            fcntl.flock(process_lock.fileno(), fcntl.LOCK_UN)
    return {'removed': removed, 'kept': kept, 'bad_lines': bad_lines}
