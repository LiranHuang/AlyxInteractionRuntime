from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

BASE = Path('/home/leon/OpenClawWorkspaces')
MEMORY_ROOT = BASE / 'QQManagerAgent/memory'
USER_MEMORY_ROOT = MEMORY_ROOT / 'user_memories'
ARCHIVE_ROOT = MEMORY_ROOT / 'archive/user_memories'
LOG_PATH = BASE / 'QQAgent/qq_agent_service/logs/qqagent.log'

SENSITIVE_WORDS = ['密码', 'token', 'auth-profile', 'cookie', '密钥', 'apikey', 'api key', '登录码', '登录凭据', '2fa', '私钥']


def _now_label() -> str:
    return datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')


def _path(user_id: str) -> Path:
    return USER_MEMORY_ROOT / f'{str(user_id).strip()}.md'


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _has_sensitive(text: str) -> bool:
    value = str(text or '').lower()
    if any(k in value for k in [x.lower() for x in SENSITIVE_WORDS]):
        return True
    if '/home/' in value or 'c:\\' in value or 'd:\\' in value:
        return True
    if re.search(r'[A-Za-z0-9+/]{80,}={0,2}', str(text or '')):
        return True
    return False


def _sanitize_text(text: str) -> tuple[str, bool]:
    value = ' '.join(str(text or '').split())
    if _has_sensitive(value):
        return '用户发送了一条包含敏感字段的消息，已跳过正文记录。', True
    return value[:280], False


def _message_id_exists(path: Path, message_id: str) -> bool:
    if not message_id or not path.exists():
        return False
    try:
        return f'[message_id: {message_id}]' in path.read_text(encoding='utf-8', errors='ignore')
    except Exception:
        return False


def parse_user_memory_entries(text: str, *, default_user_id: str = '') -> list[dict[str, Any]]:
    lines = str(text or '').splitlines()
    entries: list[dict[str, Any]] = []
    current_group = 'unknown'
    current_entry: dict[str, Any] | None = None
    body_lines: list[str] = []
    file_user_id = str(default_user_id or '').strip()

    def _finalize() -> None:
        nonlocal current_entry, body_lines
        if not isinstance(current_entry, dict):
            current_entry = None
            body_lines = []
            return
        item = dict(current_entry)
        item['text'] = ' '.join([x.strip() for x in body_lines if str(x or '').strip()]).strip()[:320]
        item['preview'] = str(item.get('text') or '')[:140]
        item['group_id'] = str(item.get('group_id') or current_group or 'unknown').strip() or 'unknown'
        item['user_id'] = str(item.get('user_id') or file_user_id).strip()
        item['timestamp'] = str(item.get('timestamp') or '').strip()
        item['message_id'] = str(item.get('message_id') or '').strip()
        item['source'] = str(item.get('source') or '').strip()
        item['confidence'] = float(item.get('confidence', 0.0) or 0.0)
        if item.get('timestamp') or item.get('message_id') or item.get('text'):
            entries.append(item)
        current_entry = None
        body_lines = []

    for raw in lines:
        line = str(raw or '').strip()
        if not line:
            continue
        if line == '---':
            _finalize()
            continue
        if line.startswith('# user_memory'):
            continue
        if line.startswith('[user_id:') and line.endswith(']') and not current_entry:
            file_user_id = line[9:-1].strip()
            continue
        if line.startswith('## group:'):
            current_group = line.replace('## group:', '', 1).strip() or 'unknown'
            continue
        if line.startswith('### '):
            _finalize()
            current_entry = {
                'timestamp': line.replace('### ', '', 1).strip(),
                'group_id': current_group,
                'user_id': file_user_id,
                'message_id': '',
                'source': '',
                'confidence': 0.0,
                'visibility': '',
            }
            body_lines = []
            continue
        if line.startswith('[') and line.endswith(']') and ':' in line and isinstance(current_entry, dict):
            k, v = line[1:-1].split(':', 1)
            key = k.strip()
            value = v.strip()
            if key == 'group_id':
                current_entry['group_id'] = value or current_group
            elif key == 'user_id':
                current_entry['user_id'] = value or file_user_id
            elif key == 'message_id':
                current_entry['message_id'] = value
            elif key == 'source':
                current_entry['source'] = value
            elif key == 'confidence':
                try:
                    current_entry['confidence'] = float(value)
                except Exception:
                    current_entry['confidence'] = 0.0
            elif key == 'visibility':
                current_entry['visibility'] = value
            continue
        if isinstance(current_entry, dict):
            body_lines.append(line)

    _finalize()
    return entries


def _render_user_memory(user_id: str, entries: list[dict[str, Any]]) -> str:
    uid = str(user_id or '').strip()
    group_order: list[str] = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in entries:
        gid = str(item.get('group_id') or 'unknown').strip() or 'unknown'
        if gid not in grouped:
            grouped[gid] = []
            group_order.append(gid)
        grouped[gid].append(item)

    out: list[str] = ['# user_memory', f'[user_id: {uid}]', '']
    for gid in group_order:
        out.append(f'## group: {gid}')
        out.append('')
        for item in grouped.get(gid, []):
            ts = str(item.get('timestamp') or _now_label()).strip()
            msg_id = str(item.get('message_id') or '').strip()
            source = str(item.get('source') or '')[:40]
            conf = max(0.0, min(1.0, float(item.get('confidence', 0.0) or 0.0)))
            visibility = str(item.get('visibility') or 'self/system').strip() or 'self/system'
            text = str(item.get('text') or '').strip()
            out.extend([
                f'### {ts}',
                f'[message_id: {msg_id}]',
                f'[source: {source}]',
                f'[confidence: {conf:.2f}]',
                f'[visibility: {visibility}]',
                '',
                text,
                '',
                '---',
                '',
            ])
    return '\n'.join(out).strip() + '\n'


def append_user_memory(user_id: str, text: str, *, group_id: str | None = None, source: str = '', confidence: float = 0.8, message_id: str | None = None, visibility: str = 'self/system') -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    gid = str(group_id or 'private').strip() or 'private'
    path = _path(uid)
    path.parent.mkdir(parents=True, exist_ok=True)
    msg_id = str(message_id or '').strip()
    if msg_id and _message_id_exists(path, msg_id):
        _log('user_memory_global_write_duplicate', {'user_id': uid, 'group_id': gid, 'message_id': msg_id, 'source': source, 'operation': 'write'})
        return False
    clean, sensitive = _sanitize_text(text)
    if not clean:
        _log('user_memory_global_write_skipped_short', {'user_id': uid, 'group_id': gid, 'message_id': msg_id, 'source': source, 'chars': 0})
        return False
    _log('user_memory_global_write_started', {'user_id': uid, 'group_id': gid, 'message_id': msg_id, 'source': source, 'chars': len(clean)})

    existing_text = path.read_text(encoding='utf-8', errors='ignore') if path.exists() else ''
    entries = parse_user_memory_entries(existing_text, default_user_id=uid)
    existing_groups = {str(x.get('group_id') or 'unknown').strip() or 'unknown' for x in entries}
    if gid not in existing_groups:
        _log('user_memory_group_section_created', {'user_id': uid, 'group_id': gid, 'source': source})

    entries.append({
        'user_id': uid,
        'group_id': gid,
        'timestamp': _now_label(),
        'message_id': msg_id,
        'source': str(source or '')[:40],
        'confidence': max(0.0, min(1.0, float(confidence))),
        'visibility': visibility,
        'text': clean,
    })

    path.write_text(_render_user_memory(uid, entries), encoding='utf-8')
    if sensitive:
        _log('user_memory_sensitive_skipped', {'user_id': uid, 'group_id': gid, 'message_id': msg_id, 'source': source})
    _log('user_memory_global_write_success', {'user_id': uid, 'group_id': gid, 'message_id': msg_id, 'source': source, 'chars': len(clean)})
    return True


def load_user_memory_file(user_id: str) -> str:
    path = _path(user_id)
    if not path.exists():
        return ''
    return path.read_text(encoding='utf-8', errors='ignore')


def get_recent_user_memories(user_id: str, limit: int = 5) -> list[dict[str, Any]]:
    text = load_user_memory_file(user_id)
    if not text:
        return []
    rows = parse_user_memory_entries(text, default_user_id=str(user_id or ''))
    out = rows[-max(1, int(limit)):]
    _log('user_memory_retrieved', {'user_id': str(user_id), 'operation': 'read', 'count': len(out)})
    return out[::-1]


def search_user_memory(user_id: str, query: str, limit: int = 5) -> list[dict[str, Any]]:
    q = str(query or '').strip().lower()
    rows = get_recent_user_memories(user_id, limit=50)
    if not q:
        return rows[:max(1, int(limit))]
    return [r for r in rows if q in str(r.get('preview', '')).lower()][:max(1, int(limit))]


def archive_user_memory(user_id: str) -> bool:
    path = _path(user_id)
    if not path.exists():
        return False
    ts = datetime.now().astimezone().strftime('%Y%m%d_%H%M%S')
    dst = ARCHIVE_ROOT / f'{str(user_id)}.{ts}.md'
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dst)
    _log('user_memory_archived', {'user_id': str(user_id), 'operation': 'archive'})
    return True


def clear_user_memory(user_id: str) -> bool:
    path = _path(user_id)
    if not path.exists():
        return False
    archive_user_memory(user_id)
    path.write_text('', encoding='utf-8')
    _log('user_memory_archived', {'user_id': str(user_id), 'operation': 'clear'})
    return True


def build_user_memory_context(user_id: str, limit: int = 5) -> list[str]:
    return [str(x.get('preview') or '')[:140] for x in get_recent_user_memories(user_id, limit=limit) if str(x.get('preview') or '').strip()]
