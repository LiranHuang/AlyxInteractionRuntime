from __future__ import annotations

import argparse
import json
import re
from typing import Any

from qq_agent_service.app.qqma_memory_v2.group_recent_context import get_group_recent_context
from qq_agent_service.app.qqma_memory_v2.message_ids import prompt_message_id
from qq_agent_service.app.qqma_memory_v2.user_recent_context import get_user_recent_context

DEFAULT_USER_RECENT_LIMIT = 8
DEFAULT_GROUP_RECENT_LIMIT = 16
DEFAULT_L1_SEGMENT_1_LENGTH = 4
DEFAULT_L1_SEGMENT_3_LENGTH = 4
DEFAULT_L1_INJECT_QUEUE_LENGTH = 20
MAX_ENTRY_TEXT_CHARS = 220
RESERVED_PROMPT_MARKERS = {
    '【记忆包】': '记忆包(历史发言)',
    '【单用户先前对话记录】': '单用户先前对话记录(历史发言)',
    '【临时记忆】': '临时记忆(历史发言)',
    '【稳定记忆】': '稳定记忆(历史发言)',
    '【长期记忆】': '长期记忆(历史发言)',
    'memory_packet': 'memory packet',
    'memory_injection_summary': 'memory injection summary',
    'short_term': 'short term',
    'mid_term': 'mid term',
    'long_term': 'long term',
}

def build_l1_packet(
    *,
    user_id: str | None,
    group_id: str | None,
    current_text: str = '',
    user_recent_limit: int = DEFAULT_USER_RECENT_LIMIT,
    group_recent_limit: int = DEFAULT_GROUP_RECENT_LIMIT,
) -> dict[str, Any]:
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    current_norm = _norm(current_text)
    user_ctx = get_user_recent_context(uid, limit=user_recent_limit)
    group_ctx = get_group_recent_context(gid, limit=group_recent_limit) if gid else {'enabled': False, 'group_id': '', 'path': '', 'entries': []}
    user_entries = _normalize_entries(
        user_ctx.get('entries') if isinstance(user_ctx, dict) else [],
        current_text_norm=current_norm,
        current_user_id=uid,
        current_group_id=gid,
        source='user_recent_context',
    )
    group_entries = _normalize_entries(
        group_ctx.get('entries') if isinstance(group_ctx, dict) else [],
        current_text_norm=current_norm,
        current_user_id=uid,
        current_group_id=gid,
        source='group_recent_context',
    )
    all_entries = _sorted_entries([*user_entries, *group_entries])
    l1_segments = build_l1_segments(all_entries)
    packet = {
        'schema_version': 'qqma_memory_v2_l1_packet_v1',
        'user_id': uid,
        'group_id': gid,
        'sources': {
            'user_recent_context': {
                'path': str(user_ctx.get('path') or '') if isinstance(user_ctx, dict) else '',
                'entries': len(user_entries),
            },
            'group_recent_context': {
                'path': str(group_ctx.get('path') or '') if isinstance(group_ctx, dict) else '',
                'entries': len(group_entries),
            },
        },
        'user_recent_context': user_entries,
        'group_recent_context': group_entries,
        'l1_segments': l1_segments,
    }
    return packet


def render_l1_packet(packet: dict[str, Any], *, recall_query: str = '') -> str:
    user_entries = packet.get('user_recent_context') if isinstance(packet.get('user_recent_context'), list) else []
    group_entries = packet.get('group_recent_context') if isinstance(packet.get('group_recent_context'), list) else []
    segments = packet.get('l1_segments') if isinstance(packet.get('l1_segments'), dict) else build_l1_segments(_sorted_entries([*user_entries, *group_entries]))
    inject_entries = segments.get('inject_messages') if isinstance(segments.get('inject_messages'), list) else []
    current_user_id = str(packet.get('user_id') or '')
    is_group = bool(str(packet.get('group_id') or ''))
    lines = ['【L1候选调试】']
    lines.append('近期群聊记录:' if is_group else '近期对话记录:')
    if inject_entries:
        lines.append('← 较早')
        for entry in inject_entries:
            lines.append(_render_l1_inject_entry(entry, current_user_id=current_user_id))
        lines.append('较新 →')
    else:
        lines.append('- 无')
    return '\n'.join(lines).strip()


def build_l1_segments(
    entries: list[dict[str, str]],
    *,
    segment_1_length: int = DEFAULT_L1_SEGMENT_1_LENGTH,
    segment_3_length: int = DEFAULT_L1_SEGMENT_3_LENGTH,
    inject_queue_length: int = DEFAULT_L1_INJECT_QUEUE_LENGTH,
) -> dict[str, Any]:
    rows = _sorted_entries(entries)
    inject_count = max(1, int(inject_queue_length or DEFAULT_L1_INJECT_QUEUE_LENGTH))
    segment_1_count = max(1, int(segment_1_length or DEFAULT_L1_SEGMENT_1_LENGTH))
    segment_3_count = max(0, int(segment_3_length or DEFAULT_L1_SEGMENT_3_LENGTH))
    inject_messages = rows[-inject_count:]
    older = rows[:-len(inject_messages)] if inject_messages else rows
    segment_1 = inject_messages[-segment_1_count:]
    segment_2 = inject_messages[:-segment_1_count] if len(inject_messages) > segment_1_count else []
    segment_3 = older[-segment_3_count:] if segment_3_count else []
    return {
        'schema_version': 'qqma_l1_segmented_fifo_v1',
        'segment_1_latest': segment_1,
        'segment_2_main': segment_2,
        'segment_3_auxiliary': segment_3,
        'inject_messages': [*segment_2, *segment_1],
        'all_messages': [*segment_3, *segment_2, *segment_1],
        'limits': {
            'segment_1_length': segment_1_count,
            'segment_3_length': segment_3_count,
            'inject_queue_length': inject_count,
        },
    }


def _normalize_entries(
    entries: Any,
    *,
    current_text_norm: str,
    current_user_id: str,
    current_group_id: str,
    source: str,
) -> list[dict[str, str]]:
    rows = entries if isinstance(entries, list) else []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        text = _clean_text(raw.get('text'))
        if not text or _norm(text) == current_text_norm:
            continue
        role = str(raw.get('role') or '').strip().lower()[:20]
        uid = _safe_id(raw.get('user_id')) or current_user_id
        raw_scope = str(raw.get('scope') or '').strip().lower()
        if source == 'user_recent_context' and raw_scope == 'private':
            gid = ''
        else:
            gid = _safe_id(raw.get('group_id')) or (current_group_id if source == 'group_recent_context' else '')
        mid = prompt_message_id(raw.get('message_id'))
        key = (role, uid, gid, mid, _norm(text))
        if key in seen:
            continue
        seen.add(key)
        normalized = {
            'source': source,
            'ts': str(raw.get('ts') or '')[:40],
            'role': role or 'user',
            'user_id': uid,
            'user_name': _clean_identity(raw.get('user_name')),
            'nickname': _clean_identity(raw.get('nickname')),
            'display_name': _clean_identity(raw.get('display_name')),
            'sender_card': _clean_identity(raw.get('sender_card')),
            'aliases': _clean_aliases(raw.get('aliases')),
            'group_id': gid,
            'message_id': mid,
            'text': text,
        }
        source_facts = _clean_source_facts(raw.get('source_facts'), message_id=mid)
        if source_facts:
            normalized['source_facts'] = source_facts
        out.append(normalized)
    return out


def _render_entry(entry: dict[str, Any], *, include_user_id: bool, include_group_id: bool) -> str:
    role = str(entry.get('role') or 'user')
    uid = str(entry.get('user_id') or '')
    gid = str(entry.get('group_id') or '')
    mid = str(entry.get('message_id') or '')
    text = str(entry.get('text') or '')
    meta = '; '.join(item for item in (
        f'role={role}',
        f'user_id={uid}' if include_user_id and uid else '',
        f'user_name={_display_user_name(entry)}' if _display_user_name(entry) else '',
        f'group_id={gid}' if include_group_id and gid else '',
        f'message_id={mid}' if mid else '',
    ) if item)
    return f'- {meta}: {text}'


def _render_l1_inject_entry(entry: dict[str, Any], *, current_user_id: str) -> str:
    include_user_id = bool(str(entry.get('group_id') or ''))
    return _render_entry(entry, include_user_id=include_user_id, include_group_id=False)


def _sorted_entries(entries: list[dict[str, str]]) -> list[dict[str, str]]:
    return sorted(
        [entry for entry in entries if isinstance(entry, dict)],
        key=lambda entry: (
            str(entry.get('ts') or ''),
            str(entry.get('message_id') or ''),
            str(entry.get('user_id') or ''),
            str(entry.get('text') or ''),
        ),
    )


def _safe_id(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _clean_text(value: Any) -> str:
    text = ' '.join(str(value or '').split())
    text = _redact_paths(text)
    for marker, replacement in RESERVED_PROMPT_MARKERS.items():
        text = text.replace(marker, replacement)
    return text[:MAX_ENTRY_TEXT_CHARS]


def _clean_identity(value: Any) -> str:
    text = ' '.join(str(value or '').split())
    text = _redact_paths(text)
    return text[:80]


def _clean_aliases(value: Any) -> list[str]:
    aliases = value if isinstance(value, list) else []
    out: list[str] = []
    seen: set[str] = set()
    for item in aliases:
        text = _clean_identity(item)
        key = text.lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out[:8]


def _clean_source_facts(value: Any, *, message_id: str = '') -> list[dict[str, Any]]:
    rows = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    mid = prompt_message_id(message_id)
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        if str(raw.get('type') or '').strip() != 'qq_chat_image_path':
            continue
        path = str(raw.get('path') or '').strip()
        if not path:
            continue
        item = {
            'type': 'qq_chat_image_path',
            'index': int(raw.get('index') or 0),
            'path': path,
            'name': _clean_identity(raw.get('name')),
            'mimeType': _clean_identity(raw.get('mimeType') or raw.get('mime_type')),
            'mime_type': _clean_identity(raw.get('mime_type') or raw.get('mimeType')),
            'source': _clean_identity(raw.get('source')),
            'image_context': _clean_identity(raw.get('image_context') or 'group_context_memory'),
            'is_quoted_image': bool(raw.get('is_quoted_image', False)),
            'is_forward_record_image': bool(raw.get('is_forward_record_image', False)),
            'recent_context_scope': _clean_identity(raw.get('recent_context_scope') or ''),
        }
        source_mid = prompt_message_id(raw.get('source_message_id')) or mid
        if source_mid:
            item['source_message_id'] = source_mid
            item['media_ref'] = _clean_identity(raw.get('media_ref') or f"qq_image:{source_mid}:{item['index']}")
        out.append(item)
        if len(out) >= 4:
            break
    return out


def _display_user_name(entry: dict[str, Any]) -> str:
    for key in ('user_name', 'sender_card', 'display_name', 'nickname'):
        value = _clean_identity(entry.get(key))
        if value:
            return value
    return ''


def _norm(value: Any) -> str:
    text = ' '.join(str(value or '').split()).lower()
    return text.strip(' \t\r\n。！？!?.,，、；;：:')


def _redact_paths(text: str) -> str:
    value = str(text or '')
    value = re.sub(r'(?i)(?:[A-Z]:\\|/home/)[^\s，,;；)）\]}]+', '[path_redacted]', value)
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description='Build QQMA memory v2 L1 packet.')
    parser.add_argument('--user-id', required=True)
    parser.add_argument('--group-id', default='')
    parser.add_argument('--current-text', default='')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    packet = build_l1_packet(user_id=args.user_id, group_id=args.group_id, current_text=args.current_text)
    print(json.dumps(packet, ensure_ascii=False, indent=2) if args.json else render_l1_packet(packet))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
