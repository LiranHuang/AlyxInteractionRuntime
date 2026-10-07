from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from qq_agent_service.app.config_service import PROJECT_ROOT, get_qqmanager_group_memory_root
from qq_agent_service.app.qqma_memory_v2.message_ids import prompt_message_id
from qq_agent_service.app.time_service import BEIJING_TZ

GROUP_MEMORY_ROOT = get_qqmanager_group_memory_root()
LOG_PATH = PROJECT_ROOT / 'qq_agent_service/logs/qqagent.log'

SENSITIVE_WORDS = ['密码', 'token', 'auth-profile', 'cookie', '密钥', 'apikey', 'api key', '登录码', '登录凭据', '2fa', '私钥', 'password']
ALLOWED_FILE_PATH_ROOTS = [Path('/home/leon/.openclaw/media/inbound').resolve()]
MAX_GROUP_MEMORY_TEXT_CHARS = 300


@dataclass
class GroupMemoryEntry:
    timestamp: str
    group_id: str
    user_id: str
    sender_card: str
    display_name: str
    nickname: str
    message_id: str
    source: str
    confidence: float
    text: str


def _now_label() -> str:
    return datetime.now(BEIJING_TZ).strftime('%Y-%m-%d %H:%M')


def _date_label(timestamp: str | None = None) -> str:
    value = str(timestamp or '').strip()
    m = re.match(r'^(\d{4}-\d{2}-\d{2})', value)
    if m:
        return m.group(1)
    return datetime.now(BEIJING_TZ).strftime('%Y-%m-%d')


def group_memory_path(group_id: str, day: str | None = None) -> Path:
    gid = re.sub(r'[^0-9A-Za-z_-]+', '_', str(group_id or 'unknown').strip() or 'unknown')[:80]
    return GROUP_MEMORY_ROOT / f'group_memory_{gid}_{_date_label(day)}.md'


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _has_sensitive(text: str) -> bool:
    value = str(text or '').lower()
    if any(k in value for k in [x.lower() for x in SENSITIVE_WORDS]):
        return True
    path_scrubbed = str(text or '')
    for match in re.findall(r'/home/[^\s，,;；)）\]}]+', path_scrubbed):
        try:
            candidate = Path(match).resolve()
            if any(candidate.is_relative_to(root) for root in ALLOWED_FILE_PATH_ROOTS):
                path_scrubbed = path_scrubbed.replace(match, '')
        except Exception:
            pass
    lowered_scrubbed = path_scrubbed.lower()
    if '/home/' in lowered_scrubbed or 'c:\\' in lowered_scrubbed or 'd:\\' in lowered_scrubbed:
        return True
    if re.search(r'[A-Za-z0-9+/]{80,}={0,2}', str(text or '')):
        return True
    return False


def sanitize_group_memory_text(text: str) -> tuple[str, bool]:
    value = ' '.join(str(text or '').split())
    if _has_sensitive(value):
        return '用户发送了一条包含敏感字段的消息，已跳过正文记录。', True
    return value, False


def parse_group_memory_entries(text: str, *, default_group_id: str = '') -> list[GroupMemoryEntry]:
    group_id = str(default_group_id or '').strip()
    entries: list[GroupMemoryEntry] = []
    cur: dict[str, Any] | None = None
    body: list[str] = []

    def flush() -> None:
        nonlocal cur, body, group_id
        if not isinstance(cur, dict):
            cur = None
            body = []
            return
        text_value = ' '.join([x.strip() for x in body if str(x or '').strip()]).strip()[:320]
        if text_value or cur.get('message_id'):
            entries.append(GroupMemoryEntry(
                timestamp=str(cur.get('timestamp') or '').strip(),
                group_id=str(cur.get('group_id') or group_id or 'unknown').strip() or 'unknown',
                user_id=str(cur.get('user_id') or '').strip(),
                sender_card=str(cur.get('sender_card') or '').strip(),
                display_name=str(cur.get('display_name') or '').strip(),
                nickname=str(cur.get('nickname') or '').strip(),
                message_id=prompt_message_id(cur.get('message_id')),
                source=str(cur.get('source') or '').strip(),
                confidence=float(cur.get('confidence', 0.0) or 0.0),
                text=text_value,
            ))
        cur = None
        body = []

    for raw in str(text or '').splitlines():
        line = str(raw or '').strip()
        if not line:
            continue
        if line.startswith('# group_memory'):
            continue
        if line.startswith('[group_id:') and line.endswith(']') and not cur:
            group_id = line[10:-1].strip() or group_id
            continue
        if line.startswith('### '):
            flush()
            cur = {'timestamp': line.replace('### ', '', 1).strip(), 'group_id': group_id, 'confidence': 0.0}
            body = []
            continue
        if line == '---':
            flush()
            continue
        if isinstance(cur, dict) and line.startswith('[') and line.endswith(']') and ':' in line:
            key, value = line[1:-1].split(':', 1)
            key = key.strip()
            value = value.strip()
            if key == 'confidence':
                try:
                    cur[key] = float(value)
                except Exception:
                    cur[key] = 0.0
            else:
                cur[key] = value
            continue
        if isinstance(cur, dict):
            body.append(line)
    flush()
    return entries


def _render_group_memory(group_id: str, entries: list[GroupMemoryEntry]) -> str:
    ordered = sorted(entries, key=lambda e: (e.timestamp, e.user_id, e.text))
    out = [
        '# group_memory',
        '',
        'Observed QQ group chat memory. Group id is encoded in the filename; each entry keeps only search-useful speaker fields.',
        '',
    ]
    for item in ordered:
        lines = [
            f'### {item.timestamp or _now_label()}',
            f'[user_id: {item.user_id}]',
        ]
        sender_card = str(item.sender_card or '').strip()
        display_name = str(item.display_name or '').strip()
        nickname = str(item.nickname or '').strip()
        message_id = str(item.message_id or '').strip()
        source = str(item.source or '').strip()
        if sender_card:
            lines.append(f'[sender_card: {sender_card}]')
        if display_name and display_name not in {sender_card, nickname}:
            lines.append(f'[display_name: {display_name}]')
        if nickname and nickname != sender_card:
            lines.append(f'[nickname: {nickname}]')
        if message_id:
            lines.append(f'[message_id: {message_id}]')
        if source:
            lines.append(f'[source: {source}]')
        if item.confidence:
            lines.append(f'[confidence: {item.confidence:.2f}]')
        out.extend(lines + [
            '',
            str(item.text or '').strip(),
            '',
            '---',
            '',
        ])
    return '\n'.join(out).strip() + '\n'


def _message_id_exists(path: Path, message_id: str) -> bool:
    if not message_id or not path.exists():
        return False
    try:
        return f'[message_id: {message_id}]' in path.read_text(encoding='utf-8', errors='ignore')
    except Exception:
        return False


def append_group_memory(
    group_id: str,
    user_id: str,
    text: str,
    *,
    sender_card: str = '',
    display_name: str = '',
    nickname: str = '',
    source: str = '',
    confidence: float = 0.8,
    message_id: str | None = None,
    timestamp: str | None = None,
    allow_missing_message_id: bool = False,
) -> bool:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if not gid or not uid:
        return False
    ts = str(timestamp or _now_label()).strip() or _now_label()
    path = group_memory_path(gid, ts)
    msg_id = prompt_message_id(message_id)
    if not msg_id and not allow_missing_message_id:
        _log('group_memory_write_skipped_missing_message_id', {
            'group_id': gid,
            'user_id': uid,
            'source': source,
            'migration_override': False,
        })
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding='utf-8', errors='ignore') if path.exists() else ''
    if msg_id and f'[message_id: {msg_id}]' in existing:
        _log('group_memory_write_duplicate', {'group_id': gid, 'user_id': uid, 'message_id': msg_id, 'source': source, 'path': str(path)})
        return False
    clean, sensitive = sanitize_group_memory_text(text)
    if sensitive:
        _log('group_memory_write_skipped_sensitive', {'group_id': gid, 'user_id': uid, 'message_id': msg_id, 'source': source})
        return False
    if len(clean) > MAX_GROUP_MEMORY_TEXT_CHARS:
        _log('group_memory_write_skipped_long', {'group_id': gid, 'user_id': uid, 'message_id': msg_id, 'source': source, 'chars': len(clean), 'max_chars': MAX_GROUP_MEMORY_TEXT_CHARS})
        return False
    if not clean or len(clean) <= 4:
        _log('group_memory_write_skipped_short', {'group_id': gid, 'user_id': uid, 'message_id': msg_id, 'source': source, 'chars': len(clean)})
        return False
    entries = parse_group_memory_entries(existing, default_group_id=gid)
    for entry in entries:
        if entry.user_id == uid and entry.timestamp == ts and entry.text == clean:
            _log('group_memory_write_duplicate', {'group_id': gid, 'user_id': uid, 'message_id': msg_id, 'source': source, 'path': str(path), 'match': 'timestamp_user_text'})
            return False
    entries.append(GroupMemoryEntry(
        timestamp=ts,
        group_id=gid,
        user_id=uid,
        sender_card=str(sender_card or '').strip()[:120],
        display_name=str(display_name or '').strip()[:120],
        nickname=str(nickname or '').strip()[:120],
        message_id=msg_id,
        source=str(source or '')[:40],
        confidence=max(0.0, min(1.0, float(confidence))),
        text=clean,
    ))
    path.write_text(_render_group_memory(gid, entries), encoding='utf-8')
    _log('group_memory_write_success', {'group_id': gid, 'user_id': uid, 'message_id': msg_id, 'source': source, 'chars': len(clean), 'path': path.name, 'sensitive': sensitive})
    return True


def load_group_memory_file(group_id: str, day: str | None = None) -> str:
    path = group_memory_path(group_id, day)
    if not path.exists():
        return ''
    return path.read_text(encoding='utf-8', errors='ignore')
