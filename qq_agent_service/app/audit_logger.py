from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
AUDIT_PATH = SERVICE_ROOT.parent / 'logs' / 'audit.jsonl'
SENSITIVE_KEYS = {'token', 'auth', 'authorization', 'auth_profile', 'auth-profile', 'invite_code', 'leader_invite_code', 'deputy_invite_code', 'cookie'}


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


def audit(event: str, **fields: Any) -> None:
    payload = redact_sensitive(fields)
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': str(event), 'payload': payload}, ensure_ascii=False) + '\n')
