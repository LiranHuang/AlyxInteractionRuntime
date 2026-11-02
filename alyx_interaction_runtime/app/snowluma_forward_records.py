from __future__ import annotations

from typing import Any
import re

from alyx_interaction_runtime.app.audit_logger import preview_text
from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client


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
            elif typ == 'forward':
                fid = str(data.get('id') or data.get('resid') or data.get('message_id') or '').strip()
                title = str(data.get('title') or data.get('summary') or data.get('desc') or data.get('text') or '').strip()
                label = title or (f'id={fid}' if fid else '合并转发')
                parts.append(f'[合并转发聊天记录卡片:{label}]')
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


def _embedded_forward_sources_from_message(message: Any) -> list[dict[str, Any]]:
    if not isinstance(message, list):
        return []
    out: list[dict[str, Any]] = []
    for item in message:
        if not isinstance(item, dict) or str(item.get('type') or '') != 'forward':
            continue
        data = item.get('data', {}) if isinstance(item.get('data'), dict) else {}
        fid = str(data.get('id') or data.get('resid') or data.get('message_id') or '').strip()
        content = data.get('content')
        if isinstance(content, list):
            out.append({'forward_id': fid, 'nodes': content})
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


def _message_content_from_node(node: dict[str, Any]) -> Any:
    content = node.get('message')
    if content is None:
        content = node.get('content')
    if content is None:
        content = node.get('raw_message')
    return content


def _forward_ids_from_message(message: Any) -> list[str]:
    ids: list[str] = []
    if isinstance(message, list):
        for fid in extract_forward_segment_ids(message):
            if fid not in ids:
                ids.append(fid)
    for fid in extract_forward_ids_from_text(_message_to_text(message)):
        if fid not in ids:
            ids.append(fid)
    return ids


def normalize_forward_node(node: Any) -> dict[str, Any]:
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
    content = _message_content_from_node(node)
    return {
        'sender': sender_name,
        'user_id': user_id,
        'time': str(node.get('time') or node.get('timestamp') or '').strip(),
        'text': preview_text(_message_to_text(content), 1000),
        'nested_forward_ids': _forward_ids_from_message(content),
    }


def _forward_record_from_nodes(
    fid: str,
    nodes: list[Any],
    *,
    ok: bool,
    error: str = '',
    status_code: int = 0,
    limit: int = 50,
    max_depth: int = 2,
    _depth: int = 0,
    _visited: set[str] | None = None,
) -> dict[str, Any]:
    selected_nodes = nodes[: max(0, int(limit or 0))]
    records = [normalize_forward_node(node) for node in selected_nodes]
    image_segments: list[dict[str, Any]] = []
    for record, node in zip(records, selected_nodes):
        if not isinstance(node, dict):
            continue
        content = _message_content_from_node(node)
        image_segments.extend(_image_segments_from_message(content))
        nested_results: list[dict[str, Any]] = []
        if _depth < max(0, int(max_depth or 0)):
            embedded_by_id = {
                str(item.get('forward_id') or '').strip(): item.get('nodes')
                for item in _embedded_forward_sources_from_message(content)
                if str(item.get('forward_id') or '').strip() and isinstance(item.get('nodes'), list)
            }
            for nested_fid in record.get('nested_forward_ids') or []:
                nested_nodes = embedded_by_id.get(str(nested_fid or '').strip())
                if isinstance(nested_nodes, list):
                    nested_result = _forward_record_from_nodes(
                        str(nested_fid),
                        nested_nodes,
                        ok=True,
                        limit=limit,
                        max_depth=max_depth,
                        _depth=_depth + 1,
                        _visited=_visited,
                    )
                else:
                    nested_result = fetch_forward_record(nested_fid, limit=limit, max_depth=max_depth, _depth=_depth + 1, _visited=_visited)
                if nested_result.get('records'):
                    nested_results.append(nested_result)
                    image_segments.extend(nested_result.get('image_segments') or [])
        if nested_results:
            record['nested_forward_records'] = nested_results
    return {
        'ok': bool(ok),
        'forward_id': fid,
        'records': records,
        'image_segments': image_segments,
        'image_count': len(image_segments),
        'node_count': len(nodes),
        'truncated': len(nodes) > len(records),
        'error': str(error or ''),
        'status_code': int(status_code or 0),
    }


def fetch_forward_record(forward_id: str | int, *, limit: int = 50, max_depth: int = 2, _depth: int = 0, _visited: set[str] | None = None) -> dict[str, Any]:
    fid = str(forward_id or '').strip()
    if not fid:
        return {'ok': False, 'forward_id': '', 'records': [], 'error': 'missing_forward_id'}
    visited = _visited if _visited is not None else set()
    if fid in visited:
        return {'ok': False, 'forward_id': fid, 'records': [], 'error': 'recursive_forward_skipped'}
    visited.add(fid)
    res = get_snowluma_client().get_forward_msg(fid)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    nodes = _nodes_from_response_body(body)
    return _forward_record_from_nodes(
        fid,
        nodes,
        ok=bool(res.get('ok')),
        error=str(res.get('error') or ''),
        status_code=int(res.get('status_code') or 0),
        limit=limit,
        max_depth=max_depth,
        _depth=_depth,
        _visited=visited,
    )


def extract_forward_ids_from_text(text: str | None) -> list[str]:
    ids: list[str] = []
    for match in FORWARD_CARD_ID_RE.finditer(str(text or '')):
        fid = str(match.group(1) or '').strip()
        if fid and fid not in ids:
            ids.append(fid)
    return ids


def fetch_forward_records_from_message(message_segments: list[dict[str, Any]] | None, *, text: str | None = None, limit_per_forward: int = 50, max_depth: int = 2) -> list[dict[str, Any]]:
    ids: list[str] = []
    for fid in extract_forward_segment_ids(message_segments):
        if fid not in ids:
            ids.append(fid)
    for fid in extract_forward_ids_from_text(text):
        if fid not in ids:
            ids.append(fid)
    return [fetch_forward_record(fid, limit=limit_per_forward, max_depth=max_depth) for fid in ids]


def fetch_forward_records_from_segments(message_segments: list[dict[str, Any]] | None, *, limit_per_forward: int = 50, max_depth: int = 2) -> list[dict[str, Any]]:
    return fetch_forward_records_from_message(message_segments, limit_per_forward=limit_per_forward, max_depth=max_depth)


def _append_forward_record_lines(lines: list[str], records: list[dict[str, Any]], *, indent: str = '') -> None:
    for item in records or []:
        if not isinstance(item, dict):
            continue
        fid = str(item.get('forward_id') or '').strip()
        recs = item.get('records') if isinstance(item.get('records'), list) else []
        if not recs:
            continue
        header = f'【合并转发聊天记录内容】{fid}' if fid else '【合并转发聊天记录内容】'
        lines.append(f'{indent}{header}')
        for idx, rec in enumerate(recs, start=1):
            if not isinstance(rec, dict):
                continue
            sender = str(rec.get('sender') or rec.get('user_id') or '未知用户').strip() or '未知用户'
            uid = str(rec.get('user_id') or '').strip()
            text = str(rec.get('text') or '').strip()
            who = f'{sender}({uid})' if uid and uid != sender else sender
            if text:
                lines.append(f'{indent}{idx}. {who}: {text}')
            nested = rec.get('nested_forward_records') if isinstance(rec.get('nested_forward_records'), list) else []
            if nested:
                _append_forward_record_lines(lines, nested, indent=f'{indent}  ')
        if bool(item.get('truncated')):
            lines.append(f'{indent}……（后续记录已截断）')


def format_forward_records_for_observed(records: list[dict[str, Any]], *, max_chars: int = 6000) -> str:
    blocks: list[str] = []
    for item in records or []:
        if not isinstance(item, dict):
            continue
        lines: list[str] = []
        _append_forward_record_lines(lines, [item])
        if lines:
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
