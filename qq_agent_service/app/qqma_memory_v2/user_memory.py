from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from qq_agent_service.app.config_service import get_qqmanager_memory_root
from qq_agent_service.app.qqma_memory_v2.group_memory import parse_group_memory_entries
from qq_agent_service.app.qqma_memory_v2.message_ids import prompt_message_id

SENSITIVE_MARKERS = (
    '密码',
    'token',
    'auth-profile',
    'cookie',
    '密钥',
    'apikey',
    'api key',
    '登录码',
    '登录凭据',
    '2fa',
    '私钥',
    'password',
)
MAX_TEXT_CHARS = 320
MAX_REBUILD_FILES = 5000


@dataclass(frozen=True)
class UserMemoryEntry:
    timestamp: str
    user_id: str
    group_id: str
    message_id: str
    source: str
    confidence: float
    text: str


def user_memory_root() -> Path:
    return get_qqmanager_memory_root() / 'user_memory'


def user_memory_path(user_id: str) -> Path:
    uid = _safe_id(user_id) or 'unknown'
    return user_memory_root() / f'{uid}.md'


def _safe_id(value: str | None) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _now_label() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def has_sensitive_memory_text(text: str) -> bool:
    """Canonical fail-closed predicate for durable conversational memory."""
    lowered = str(text or '').lower()
    if any(marker.lower() in lowered for marker in SENSITIVE_MARKERS):
        return True
    if '/home/' in lowered or 'c:\\' in lowered or 'd:\\' in lowered:
        return True
    return bool(re.search(r'[A-Za-z0-9+/]{80,}={0,2}', str(text or '')))


def _has_sensitive(text: str) -> bool:
    return has_sensitive_memory_text(text)


def _clean_text(text: str | None) -> str:
    value = ' '.join(str(text or '').split())
    if not value or _has_sensitive(value):
        return ''
    return value[:MAX_TEXT_CHARS]


def parse_user_memory(text: str, *, default_user_id: str = '') -> list[UserMemoryEntry]:
    uid = _safe_id(default_user_id)
    current: dict[str, Any] | None = None
    body: list[str] = []
    entries: list[UserMemoryEntry] = []

    def flush() -> None:
        nonlocal current, body
        if not isinstance(current, dict):
            current = None
            body = []
            return
        clean = _clean_text(' '.join(item.strip() for item in body if item.strip()))
        if clean or current.get('message_id'):
            entries.append(UserMemoryEntry(
                timestamp=str(current.get('timestamp') or '').strip(),
                user_id=_safe_id(str(current.get('user_id') or uid)),
                group_id=_safe_id(str(current.get('group_id') or 'private')) or 'private',
                message_id=prompt_message_id(current.get('message_id')),
                source=str(current.get('source') or '').strip()[:80],
                confidence=max(0.0, min(1.0, float(current.get('confidence', 0.0) or 0.0))),
                text=clean,
            ))
        current = None
        body = []

    for raw in str(text or '').splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith('# user_memory_v2'):
            continue
        if line.startswith('[user_id:') and line.endswith(']') and current is None:
            uid = _safe_id(line[9:-1])
            continue
        if line.startswith('### '):
            flush()
            current = {
                'timestamp': line.replace('### ', '', 1).strip(),
                'user_id': uid,
                'group_id': 'private',
                'message_id': '',
                'source': '',
                'confidence': 0.0,
            }
            body = []
            continue
        if line == '---':
            flush()
            continue
        if isinstance(current, dict) and line.startswith('[') and line.endswith(']') and ':' in line:
            key, value = line[1:-1].split(':', 1)
            key = key.strip()
            value = value.strip()
            if key == 'confidence':
                try:
                    current[key] = float(value)
                except Exception:
                    current[key] = 0.0
            else:
                current[key] = value
            continue
        if isinstance(current, dict):
            body.append(line)
    flush()
    return entries


def render_user_memory(user_id: str, entries: Iterable[UserMemoryEntry]) -> str:
    uid = _safe_id(user_id)
    ordered = sorted(
        (entry for entry in entries if _safe_id(entry.user_id) == uid and entry.text),
        key=lambda item: (item.timestamp, item.group_id, item.message_id, item.text),
    )
    lines = [
        '# user_memory_v2',
        f'[user_id: {uid}]',
        '',
        'Cross-group and private utterance memory for one QQ user. Source for L2 extraction only; never inject this file directly into QQMA prompt.',
        '',
    ]
    for entry in ordered:
        lines.extend([
            f'### {entry.timestamp or _now_label()}',
            f'[user_id: {uid}]',
            f'[group_id: {entry.group_id or "private"}]',
        ])
        if entry.message_id:
            lines.append(f'[message_id: {entry.message_id}]')
        if entry.source:
            lines.append(f'[source: {entry.source}]')
        lines.append(f'[confidence: {max(0.0, min(1.0, entry.confidence)):.2f}]')
        lines.extend(['', entry.text, '', '---', ''])
    return '\n'.join(lines).rstrip() + '\n'


def load_user_memory(user_id: str) -> list[UserMemoryEntry]:
    path = user_memory_path(user_id)
    if not path.exists():
        return []
    return parse_user_memory(path.read_text(encoding='utf-8', errors='ignore'), default_user_id=user_id)


def save_user_memory(user_id: str, entries: Iterable[UserMemoryEntry]) -> Path:
    path = user_memory_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_user_memory(user_id, _dedupe(entries)), encoding='utf-8')
    return path


def append_user_memory(
    user_id: str,
    text: str,
    *,
    group_id: str | None = None,
    message_id: str | None = None,
    source: str = 'live_capture',
    confidence: float = 0.8,
    timestamp: str | None = None,
) -> bool:
    uid = _safe_id(user_id)
    clean = _clean_text(text)
    if not uid or not clean:
        return False
    entries = load_user_memory(uid)
    item = UserMemoryEntry(
        timestamp=str(timestamp or _now_label()),
        user_id=uid,
        group_id=_safe_id(group_id) or 'private',
        message_id=prompt_message_id(message_id),
        source=str(source or 'live_capture').strip()[:80],
        confidence=max(0.0, min(1.0, float(confidence))),
        text=clean,
    )
    before = len(_dedupe(entries))
    save_user_memory(uid, [*entries, item])
    after = len(load_user_memory(uid))
    return after > before


def rebuild_user_memory_from_group_memory(
    user_id: str,
    *,
    group_ids: Iterable[str] | None = None,
    max_files: int = MAX_REBUILD_FILES,
) -> dict[str, Any]:
    uid = _safe_id(user_id)
    if not uid:
        return {'ok': False, 'reason': 'missing_user_id'}
    allowed_groups = {_safe_id(group_id) for group_id in group_ids or [] if _safe_id(group_id)}
    root = get_qqmanager_memory_root() / 'group_memory'
    files = sorted(root.glob('group_memory_*.md'))[:max(1, int(max_files or MAX_REBUILD_FILES))]
    matched: list[UserMemoryEntry] = []
    for path in files:
        try:
            text = path.read_text(encoding='utf-8', errors='ignore')
        except Exception:
            continue
        for entry in parse_group_memory_entries(text):
            if _safe_id(entry.user_id) != uid:
                continue
            gid = _safe_id(entry.group_id) or 'unknown'
            if allowed_groups and gid not in allowed_groups:
                continue
            clean = _clean_text(entry.text)
            if not clean:
                continue
            matched.append(UserMemoryEntry(
                timestamp=entry.timestamp,
                user_id=uid,
                group_id=gid,
                message_id=entry.message_id,
                source=f'group_memory:{path.name}'[:80],
                confidence=max(0.0, min(1.0, entry.confidence or 0.8)),
                text=clean,
            ))
    existing = load_user_memory(uid)
    output = save_user_memory(uid, [*existing, *matched])
    return {
        'ok': True,
        'user_id': uid,
        'files_scanned': len(files),
        'entries_matched': len(matched),
        'entries_total': len(load_user_memory(uid)),
        'path': str(output),
    }


def _dedupe(entries: Iterable[UserMemoryEntry]) -> list[UserMemoryEntry]:
    seen: set[tuple[str, str, str, str]] = set()
    out: list[UserMemoryEntry] = []
    for entry in entries:
        key = (
            _safe_id(entry.user_id),
            _safe_id(entry.group_id) or 'private',
            str(entry.message_id or '').strip(),
            ' '.join(str(entry.text or '').split()).lower(),
        )
        if key in seen or not key[0] or not key[3]:
            continue
        seen.add(key)
        out.append(entry)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description='Generate or append QQMA memory v2 user memory.')
    parser.add_argument('--user-id', required=True)
    parser.add_argument('--rebuild-from-group-memory', action='store_true')
    parser.add_argument('--append-text', default='')
    parser.add_argument('--group-id', default='')
    parser.add_argument('--message-id', default='')
    parser.add_argument('--source', default='manual')
    args = parser.parse_args()
    if args.rebuild_from_group_memory:
        print(json.dumps(rebuild_user_memory_from_group_memory(args.user_id), ensure_ascii=False, indent=2))
        return 0
    if args.append_text:
        ok = append_user_memory(args.user_id, args.append_text, group_id=args.group_id, message_id=args.message_id, source=args.source)
        print(json.dumps({'ok': ok, 'path': str(user_memory_path(args.user_id))}, ensure_ascii=False, indent=2))
        return 0 if ok else 1
    print(json.dumps({'ok': True, 'path': str(user_memory_path(args.user_id)), 'entries': len(load_user_memory(args.user_id))}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
