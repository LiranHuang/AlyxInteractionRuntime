from __future__ import annotations

from typing import Any
import re

from qq_agent_service.app.audit_logger import preview_text
from qq_agent_service.app.napcat_client import get_napcat_client


FORWARD_CARD_ID_RE = re.compile(r'(?:\[合并转发聊天记录卡片:[^\]]*?(?:id=)?|\[CQ:forward,id=)([A-Za-z0-9_-]{6,})')


def extract_forward_segment_ids(message_segments: list[dict[str, Any]] | None) -> list[str]:
    ids: list[str] = []
    for seg in message_segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'forward':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        fid = str(data.get('id') or data.get('resid') or data.get('message_id') or '').strip()
        if fid and fid not in ids:
            ids.append(fid)
    return ids


def _message_to_text(message: Any) -> str:
    if isinstance(message, str):
        return message.strip()
    if isinstance(message, list):
        parts: list[str] = []
        for item in message:
            if not isinstance(item, dict):
                continue
            data = item.get('data', {}) if isinstance(item.get('data'), dict) else {}
            typ = str(item.get('type') or '')
            if typ == 'text':
                parts.append(str(data.get('text') or ''))
            elif typ == 'at':
                name = str(data.get('name') or data.get('display') or data.get('qq') or '').strip()
                if name:
                    parts.append(f'@{name}')
            elif typ == 'image':
                parts.append('[图片]')
            elif typ == 'record':
                parts.append('[语音]')
            elif typ == 'file':
                parts.append('[文件]')
            elif data.get('text'):
                parts.append(str(data.get('text') or ''))
        return ''.join(parts).strip()
    if message is None:
        return ''
    return str(message).strip()


def _image_segments_from_message(message: Any) -> list[dict[str, Any]]:
    if not isinstance(message, list):
        return []
    out: list[dict[str, Any]] = []
    for item in message:
        if not isinstance(item, dict) or str(item.get('type') or '') != 'image':
            continue
        data = item.get('data', {}) if isinstance(item.get('data'), dict) else {}
        if data:
            out.append({'type': 'image', 'data': dict(data)})
    return out


def _nodes_from_response_body(body: dict[str, Any]) -> list[Any]:
    data = body.get('data') if isinstance(body, dict) else None
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ('messages', 'message', 'nodes', 'list'):
            value = data.get(key)
            if isinstance(value, list):
                return value
        nested = data.get('forward_msg')
        if isinstance(nested, dict):
            for key in ('messages', 'message', 'nodes', 'list'):
                value = nested.get(key)
                if isinstance(value, list):
                    return value
    return []


def normalize_forward_node(node: Any) -> dict[str, str]:
    if not isinstance(node, dict):
        return {'sender': '', 'user_id': '', 'time': '', 'text': ''}
    sender = node.get('sender') if isinstance(node.get('sender'), dict) else {}
    user_id = str(node.get('user_id') or sender.get('user_id') or sender.get('uin') or '').strip()
    sender_name = str(
        node.get('name')
        or node.get('nickname')
        or sender.get('card')
        or sender.get('nickname')
        or user_id
        or ''
    ).strip()
    content = node.get('message')
    if content is None:
        content = node.get('content')
    if content is None:
        content = node.get('raw_message')
    return {
        'sender': sender_name,
        'user_id': user_id,
        'time': str(node.get('time') or node.get('timestamp') or '').strip(),
        'text': preview_text(_message_to_text(content), 1000),
    }


def fetch_forward_record(forward_id: str | int, *, limit: int = 50) -> dict[str, Any]:
    fid = str(forward_id or '').strip()
    if not fid:
        return {'ok': False, 'forward_id': '', 'records': [], 'error': 'missing_forward_id'}
    res = get_napcat_client().get_forward_msg(fid)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    nodes = _nodes_from_response_body(body)
    selected_nodes = nodes[: max(0, int(limit or 0))]
    records = [normalize_forward_node(node) for node in selected_nodes]
    image_segments: list[dict[str, Any]] = []
    for node in selected_nodes:
        if not isinstance(node, dict):
            continue
        content = node.get('message')
        if content is None:
            content = node.get('content')
        image_segments.extend(_image_segments_from_message(content))
    return {
        'ok': bool(res.get('ok')),
        'forward_id': fid,
        'records': records,
        'image_segments': image_segments,
        'image_count': len(image_segments),
        'node_count': len(nodes),
        'truncated': len(nodes) > len(records),
        'error': str(res.get('error') or ''),
        'status_code': int(res.get('status_code') or 0),
    }


def extract_forward_ids_from_text(text: str | None) -> list[str]:
    ids: list[str] = []
    for match in FORWARD_CARD_ID_RE.finditer(str(text or '')):
        fid = str(match.group(1) or '').strip()
        if fid and fid not in ids:
            ids.append(fid)
    return ids


def fetch_forward_records_from_message(message_segments: list[dict[str, Any]] | None, *, text: str | None = None, limit_per_forward: int = 50) -> list[dict[str, Any]]:
    ids: list[str] = []
    for fid in extract_forward_segment_ids(message_segments):
        if fid not in ids:
            ids.append(fid)
    for fid in extract_forward_ids_from_text(text):
        if fid not in ids:
            ids.append(fid)
    return [fetch_forward_record(fid, limit=limit_per_forward) for fid in ids]


def fetch_forward_records_from_segments(message_segments: list[dict[str, Any]] | None, *, limit_per_forward: int = 50) -> list[dict[str, Any]]:
    return fetch_forward_records_from_message(message_segments, limit_per_forward=limit_per_forward)


def format_forward_records_for_observed(records: list[dict[str, Any]], *, max_chars: int = 6000) -> str:
    blocks: list[str] = []
    for item in records or []:
        if not isinstance(item, dict):
            continue
        fid = str(item.get('forward_id') or '').strip()
        recs = item.get('records') if isinstance(item.get('records'), list) else []
        if not recs:
            continue
        header = f'【合并转发聊天记录内容】{fid}' if fid else '【合并转发聊天记录内容】'
        lines = [header]
        for idx, rec in enumerate(recs, start=1):
            if not isinstance(rec, dict):
                continue
            sender = str(rec.get('sender') or rec.get('user_id') or '未知用户').strip() or '未知用户'
            uid = str(rec.get('user_id') or '').strip()
            text = str(rec.get('text') or '').strip()
            if not text:
                continue
            who = f'{sender}({uid})' if uid and uid != sender else sender
            lines.append(f'{idx}. {who}: {text}')
        if bool(item.get('truncated')):
            lines.append('……（后续记录已截断）')
        if len(lines) > 1:
            blocks.append('\n'.join(lines))
    out = '\n\n'.join(blocks).strip()
    limit = max(0, int(max_chars or 0))
    if limit and len(out) > limit:
        return out[:limit].rstrip() + '\n……（内容过长已截断）'
    return out


def image_segments_from_forward_results(records: list[dict[str, Any]], *, limit: int = 3) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    max_items = max(0, int(limit or 0))
    for item in records or []:
        if not isinstance(item, dict):
            continue
        for seg in item.get('image_segments') or []:
            if not isinstance(seg, dict):
                continue
            out.append(seg)
            if max_items and len(out) >= max_items:
                return out
    return out
