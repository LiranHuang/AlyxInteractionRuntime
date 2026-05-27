from __future__ import annotations

import hashlib
import base64
import json
import re
import time
from pathlib import Path
from typing import Any

from qq_agent_service.app import group_memory_service
from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from qq_agent_service.app.acl import is_system_master
from qq_agent_service.app.config_service import get_bot_identity
from qq_agent_service.app.user_profile_service import get_affinity_context, load_user_profile
from qq_agent_service.app.napcat_client import get_napcat_client
from qq_agent_service.app.reply_normalizer import normalize_model_reply, final_outbound_text_guard
from qq_agent_service.app.sticker_service import has_sticker_token, split_text_and_stickers, sticker_ids

SERVICE_ROOT = Path(__file__).resolve().parents[1]
OUTBOUND_DEDUPE_PATH = SERVICE_ROOT / 'state' / 'outbound_dedupe.json'
DEFAULT_TTL_SECONDS = 3
MEDIA_DIRECTIVE_RE = re.compile(r'^\s*MEDIA\s*:\s*(.+?)\s*$', re.IGNORECASE)
MEDIA_DIRECTIVE_INLINE_RE = re.compile(r'MEDIA\s*:\s*(?:"([^"]+)"|\'([^\']+)\'|(\S+))', re.IGNORECASE)
AFFINITY_DEFAULT_SCORE = 50
AFFINITY_DISPLAY_RE = re.compile(
    r'\s*[（(]\s*(?:好感度\s*[:：]\s*\d+\s*(?:[,，|｜]\s*[^）)]{1,20})?|关系\s*[:：]\s*[^｜|）)]{1,20}\s*[｜|]\s*好感度\s*\d+)\s*[）)]\s*$'
)


def _load_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _normalize_text(text: str) -> str:
    return ' '.join(str(text or '').strip().split())


def _hash_text(text: str) -> str:
    return hashlib.sha256(_normalize_text(text).encode('utf-8')).hexdigest()[:16]


def _split_media_directives(text: str) -> tuple[str, list[str]]:
    kept_lines: list[str] = []
    media_paths: list[str] = []
    for line in str(text or '').splitlines():
        m = MEDIA_DIRECTIVE_RE.match(line)
        if m:
            value = str(m.group(1) or '').strip().strip('\"\'')
            if value:
                media_paths.append(value)
            continue
        last = 0
        parts: list[str] = []
        for inline in MEDIA_DIRECTIVE_INLINE_RE.finditer(line):
            value = next((str(group or '').strip() for group in inline.groups() if str(group or '').strip()), '')
            if not value:
                continue
            media_paths.append(value.strip('\"\''))
            parts.append(line[last:inline.start()])
            last = inline.end()
        if last:
            parts.append(line[last:])
            cleaned_line = ' '.join(''.join(parts).strip().split())
            if cleaned_line:
                kept_lines.append(cleaned_line)
        else:
            kept_lines.append(line)
    cleaned = '\n'.join(kept_lines).strip()
    return cleaned, media_paths


def _text_with_media_dedupe_value(text: str, media_paths: list[str]) -> str:
    if not media_paths:
        return str(text or '')
    return str(text or '') + '\n' + '\n'.join(f'MEDIA:{p}' for p in media_paths)


def _dedupe_key(target_id: str, source: str, text: str) -> str:
    return f"{str(target_id or '').strip()}:{str(source or '').strip()}:{_hash_text(text)}"


def _dedupe_should_suppress(target_id: str, source: str, text: str, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> tuple[bool, str]:
    key = _dedupe_key(target_id, source, text)
    now = time.time()
    data = _load_json(OUTBOUND_DEDUPE_PATH, {})
    data = data if isinstance(data, dict) else {}
    for k in list(data.keys()):
        try:
            ts = float(data.get(k, 0) or 0)
        except Exception:
            ts = 0
        if now - ts > max(1, ttl_seconds):
            data.pop(k, None)
    ts = float(data.get(key, 0) or 0)
    if ts and now - ts <= max(1, ttl_seconds):
        _save_json(OUTBOUND_DEDUPE_PATH, data)
        return True, key
    data[key] = now
    _save_json(OUTBOUND_DEDUPE_PATH, data)
    return False, key


def _prepare_text(text: str, source: str) -> str:
    normalized = normalize_model_reply(text)
    guarded = final_outbound_text_guard(normalized)
    return guarded


def _strip_affinity_display(text: str) -> str:
    return AFFINITY_DISPLAY_RE.sub('', str(text or '').strip()).rstrip()


def _reply_user_id(target_id: str, is_group: bool, context: dict[str, Any] | None) -> str:
    ctx = context or {}
    if not is_group:
        return str(target_id or '').strip()
    current_speaker = ctx.get('current_speaker') if isinstance(ctx.get('current_speaker'), dict) else {}
    for value in (
        ctx.get('qqma_reply_user_id'),
        current_speaker.get('user_id'),
        ctx.get('sender_user_id'),
        ctx.get('speaker_user_id'),
        ctx.get('user_id'),
        ctx.get('requested_by'),
    ):
        uid = str(value or '').strip()
        if uid:
            return uid
    return ''


def _affinity_display_for_user(user_id: str) -> tuple[int, str]:
    uid = str(user_id or '').strip()
    if not uid:
        return AFFINITY_DEFAULT_SCORE, '普通'
    try:
        profile = load_user_profile(uid)
        ctx = get_affinity_context(profile if isinstance(profile, dict) else {'user_id': uid})
        score = max(0, min(100, int(ctx.get('score', AFFINITY_DEFAULT_SCORE) or AFFINITY_DEFAULT_SCORE)))
        stage = str(ctx.get('stage') or '').strip() or '普通'
        return score, stage
    except Exception as exc:
        audit('outbound_affinity_display_load_failed', user_id=safe_user_id(uid), error_type=exc.__class__.__name__)
        return AFFINITY_DEFAULT_SCORE, '普通'


def _should_append_affinity_display(source: str, context: dict[str, Any] | None) -> bool:
    ctx = context or {}
    task_type = str(ctx.get('task_type') or '').strip().lower()
    lane = str(ctx.get('lane') or '').strip().lower()
    if task_type == 'observed_group_chat' or lane in {'observed', 'group_observed_chat'}:
        return False
    return bool(ctx.get('qqma_reply') or ctx.get('allow_affinity_display') or str(source or '') == 'qqma_session_mirror')


def _with_affinity_display(text: str, *, target_id: str, is_group: bool, context: dict[str, Any] | None) -> str:
    body = str(text or '').strip()
    if not body:
        return body
    body = AFFINITY_DISPLAY_RE.sub('', body).rstrip()
    uid = _reply_user_id(target_id, is_group, context)
    if not uid:
        return body
    if is_system_master(uid):
        return body
    score, stage = _affinity_display_for_user(uid)
    return f'{body}\n(好感度: {score} | {stage})'


def strip_leading_plain_at_prefix(text: str, display_names: list[str] | None = None) -> tuple[str, bool]:
    s = str(text or '').strip()
    if not s:
        return s, False
    # Strip exact display-name prefixes before the generic no-space form. QQ
    # display names/cards may contain spaces, e.g. "Wait What？"; using the
    # generic regex first would strip only "@Wait " and leak "What？".
    if display_names:
        for d in display_names:
            dn = str(d or '').strip()
            if dn and s == f'@{dn}':
                return '', True
            if dn and s.startswith(f'@{dn} '):
                return s[len(dn) + 2:].lstrip(), True
    # strip only leading plain @xxx prefix; keep body @ mentions untouched
    m = re.match(r'^@[^\s]{1,40}\s+', s)
    if m:
        return s[m.end():].lstrip(), True
    return s, False


def _resolve_mentions(context: dict[str, Any] | None, mention_user_ids: list[str] | None, mention_sender: bool) -> list[str]:
    out: list[str] = []
    for uid in list(mention_user_ids or []):
        v = str(uid or '').strip()
        if v and v not in out:
            out.append(v)
    if mention_sender:
        ctx = context or {}
        uid = str(((ctx.get('current_speaker') or {}).get('user_id') if isinstance(ctx.get('current_speaker'), dict) else '') or ctx.get('sender_user_id') or ctx.get('user_id') or '').strip()
        if uid and uid not in out:
            out.insert(0, uid)
    return out


def _result_payload(source: str, success: bool, body: dict[str, Any], status_code: int, target_id: str, is_group: bool, message: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
    ctx = context or {}
    return {
        'success': bool(success),
        'status_code': int(status_code or 0),
        'retcode': (body or {}).get('retcode') if isinstance(body, dict) else None,
        'status': (body or {}).get('status') if isinstance(body, dict) else None,
        'message': preview_text((body or {}).get('message', '') if isinstance(body, dict) else '', 120),
        'wording': preview_text((body or {}).get('wording', '') if isinstance(body, dict) else '', 120),
        'source': str(source or ''),
        'group_id': safe_group_id(target_id) if is_group else '',
        'user_id': '' if is_group else safe_user_id(target_id),
        'message_preview': preview_text(message, 120),
        'message_chars': len(str(message or '')),
        'session_id': str(ctx.get('session_id') or ''),
        'output_id': str(ctx.get('output_id') or ''),
    }


def _outbound_message_id(body: dict[str, Any]) -> str:
    if not isinstance(body, dict):
        return ''
    data = body.get('data') if isinstance(body.get('data'), dict) else {}
    for value in (data.get('message_id'), data.get('message_seq'), body.get('message_id')):
        msg_id = str(value or '').strip()
        if msg_id:
            return msg_id
    return ''


def _segments_text(segments: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for seg in list(segments or []):
        if not isinstance(seg, dict) or str(seg.get('type') or '').strip().lower() != 'text':
            continue
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        value = str(data.get('text') or '').strip()
        if value:
            parts.append(value)
    return ' '.join(' '.join(parts).split()).strip()


def _quote_message_id_from_context(context: dict[str, Any] | None) -> str:
    ctx = context or {}
    for value in (
        ctx.get('quote_message_id'),
        ctx.get('inbound_message_id'),
        ((ctx.get('current_turn') or {}).get('inbound_message_id') if isinstance(ctx.get('current_turn'), dict) else ''),
    ):
        msg_id = str(value or '').strip()
        if msg_id and msg_id.isdigit():
            return msg_id
    return ''


def _prepend_quote_segment_if_needed(segments: list[dict[str, Any]], context: dict[str, Any] | None) -> list[dict[str, Any]]:
    quote_id = _quote_message_id_from_context(context)
    if not quote_id:
        return list(segments or [])
    for seg in list(segments or []):
        if isinstance(seg, dict) and str(seg.get('type') or '').strip().lower() == 'reply':
            return list(segments or [])
    return [{'type': 'reply', 'data': {'id': int(quote_id)}}] + list(segments or [])


def _write_group_outbound_memory(group_id: str, text: str, *, body: dict[str, Any], source: str, context: dict[str, Any] | None) -> None:
    gid = str(group_id or '').strip()
    clean = ' '.join(str(text or '').split()).strip()
    if not gid or not clean:
        return
    ctx = context or {}
    if str(source or '') == 'qqma_session_mirror' and (not str(ctx.get('session_id') or '').strip() or not str(ctx.get('output_id') or '').strip()):
        audit('non_deliverable_output', source=str(source or ''), group_id=safe_group_id(gid), reason='missing_session_or_output_id', message_preview=preview_text(clean, 120))
        return
    identity = get_bot_identity()
    bot_user_id = str(ctx.get('bot_self_id') or ctx.get('self_id') or identity.get('self_id') or '').strip()
    bot_name = str(ctx.get('bot_name') or identity.get('name') or 'Alyx').strip() or 'Alyx'
    if not bot_user_id:
        audit('group_memory_outbound_write_skipped_no_bot_id', source=str(source or ''), group_id=safe_group_id(gid), message_preview=preview_text(clean, 120))
        return
    try:
        group_memory_service.append_group_memory(
            gid,
            bot_user_id,
            clean,
            sender_card=bot_name,
            display_name=bot_name,
            nickname=bot_name,
            source='group_bot_reply',
            confidence=1.0,
            message_id=_outbound_message_id(body),
        )
    except Exception as exc:
        audit('group_memory_outbound_write_failed', source=str(source or ''), group_id=safe_group_id(gid), error_type=exc.__class__.__name__, message_preview=preview_text(clean, 120))


def build_image_segment(image_url_or_path: str, *, source: str = '', log_event: str = 'outbound_image_segment_normalized') -> tuple[dict[str, Any], dict[str, Any]]:
    file_value = str(image_url_or_path or '').strip()
    payload_type = 'unknown'
    file_size = 0
    exists = False
    if file_value.startswith('http://') or file_value.startswith('https://'):
        payload_type = 'url'
    else:
        try:
            candidate = Path(file_value.replace('file://', '')).resolve() if file_value.startswith('file://') else Path(file_value).resolve()
            exists = candidate.exists() and candidate.is_file()
            if exists:
                file_size = int(candidate.stat().st_size)
                raw = candidate.read_bytes()
                file_value = f"base64://{base64.b64encode(raw).decode('ascii')}"
                payload_type = 'base64'
            else:
                payload_type = 'file'
        except Exception:
            payload_type = 'file'
    audit(
        log_event,
        source=str(source or ''),
        image_path=preview_text(str(image_url_or_path or ''), 200),
        image_exists=bool(exists),
        file_size=int(file_size),
        image_payload_type=payload_type,
        image_payload_preview=preview_text(file_value, 80),
    )
    return {'type': 'image', 'data': {'file': file_value}}, {
        'image_payload_type': payload_type,
        'image_exists': bool(exists),
        'file_size': int(file_size),
        'image_payload_preview': preview_text(file_value, 80),
    }



def reply_has_sticker_tokens(text: str) -> bool:
    return has_sticker_token(text)


def _affinity_level_for_reply(*, target_id: str = '', is_group: bool = False, context: dict[str, Any] | None = None) -> str:
    uid = _reply_user_id(target_id, is_group, context)
    if not uid:
        return 'neutral'
    try:
        profile = load_user_profile(uid)
        ctx = get_affinity_context(profile if isinstance(profile, dict) else {'user_id': uid})
        return str(ctx.get('level') or 'neutral')
    except Exception as exc:
        audit('outbound_sticker_affinity_level_load_failed', user_id=safe_user_id(uid), error_type=exc.__class__.__name__)
        return 'neutral'


def build_reply_segments(text: str, *, source: str = '', context: dict[str, Any] | None = None, mention_user_ids: list[str] | None = None, mention_sender: bool = False, target_id: str = '', is_group: bool = False) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    for uid in _resolve_mentions(context, mention_user_ids, mention_sender):
        segments.append({'type': 'at', 'data': {'qq': str(uid)}})
        segments.append({'type': 'text', 'data': {'text': ' '}})
    sticker_count = 0
    text_count = 0
    affinity_level = _affinity_level_for_reply(target_id=target_id, is_group=is_group, context=context)
    for part in split_text_and_stickers(text, affinity_level=affinity_level):
        if part.get('type') == 'sticker':
            path = str(part.get('path') or '').strip()
            if path:
                segments.append({'type': 'image', 'data': {'file': path}})
                sticker_count += 1
        else:
            value = str(part.get('text') or '')
            if value:
                segments.append({'type': 'text', 'data': {'text': value}})
                text_count += 1
    audit('outbound_sticker_reply_segments_built', source=str(source or ''), sticker_count=sticker_count, text_segment_count=text_count, segment_count=len(segments), sticker_ids=sticker_ids()[:20], affinity_level=affinity_level)
    return segments


def send_group_reply(group_id: str, text: str, *, source: str = '', context: dict[str, Any] | None = None, dedupe_ttl_seconds: int = DEFAULT_TTL_SECONDS, mention_user_ids: list[str] | None = None, mention_sender: bool = False) -> dict[str, Any]:
    prepared = _prepare_text(str(text or ''), source)
    text_body, media_paths = _split_media_directives(prepared)
    if _should_append_affinity_display(source, context):
        text_body = _with_affinity_display(text_body, target_id=str(group_id or ''), is_group=True, context=context)
    else:
        text_body = _strip_affinity_display(text_body)
    if media_paths:
        ctx = context or {}
        display_names = [ctx.get('display_name'), ctx.get('sender_card'), ctx.get('nickname')]
        current_speaker = ctx.get('current_speaker') if isinstance(ctx.get('current_speaker'), dict) else {}
        display_names.extend([current_speaker.get('display_name'), current_speaker.get('card'), current_speaker.get('nickname')])
        stripped = False
        while text_body:
            next_text, did_strip = strip_leading_plain_at_prefix(text_body, display_names=display_names)
            if not did_strip or next_text == text_body:
                break
            text_body = next_text
            stripped = True
        if stripped:
            audit('outbound_plain_at_prefix_stripped', source=str(source or ''), group_id=safe_group_id(group_id), plain_at_prefix_stripped=True, text_preview=preview_text(text_body, 120))
        dedupe_value = _text_with_media_dedupe_value(text_body, media_paths)
        suppress, key = _dedupe_should_suppress(str(group_id or ''), str(source or ''), dedupe_value, ttl_seconds=dedupe_ttl_seconds)
        if suppress:
            audit('outbound_duplicate_suppressed', source=str(source or ''), group_id=safe_group_id(group_id), dedupe_key=key, message_preview=preview_text(text_body, 120), media_count=len(media_paths))
            return {'success': True, 'skipped': True, 'reason': 'duplicate_suppressed'}
        image_segments = [{'type': 'image', 'data': {'file': path}} for path in media_paths]
        # Image/media replies should not prepend QQ @ segments. Some callers pass
        # mention_user_ids/mention_sender for ordinary text replies; carrying those
        # into mixed MEDIA segments renders as stray @ text above the image.
        text_segments = build_reply_segments(text_body, source=source or 'group_media_reply_mixed', context=context, mention_user_ids=None, mention_sender=False, target_id=str(group_id or ''), is_group=True) if text_body else []
        if bool((context or {}).get('media_first')):
            segments = image_segments + text_segments
        else:
            segments = text_segments + image_segments
        if not segments:
            return {'success': False, 'skipped': True, 'reason': 'empty_parts'}
        audit('outbound_media_directive_reply_send', source=str(source or ''), group_id=safe_group_id(group_id), media_count=len(media_paths), segment_count=len(segments), message_preview=preview_text(text_body, 120))
        return send_group_segments(group_id, segments, source=source or 'group_media_reply_mixed', context=context)
    if not reply_has_sticker_tokens(text_body):
        return send_group_text(group_id, text_body, source=source, context=context, dedupe_ttl_seconds=dedupe_ttl_seconds, mention_user_ids=mention_user_ids, mention_sender=mention_sender, strip_affinity_display=False)
    if not str(text_body or '').strip():
        return {'success': False, 'skipped': True, 'reason': 'empty'}
    suppress, key = _dedupe_should_suppress(str(group_id or ''), str(source or ''), text_body, ttl_seconds=dedupe_ttl_seconds)
    if suppress:
        audit('outbound_duplicate_suppressed', source=str(source or ''), group_id=safe_group_id(group_id), dedupe_key=key, message_preview=preview_text(text_body, 120))
        return {'success': True, 'skipped': True, 'reason': 'duplicate_suppressed'}
    segments = build_reply_segments(text_body, source=source or 'group_sticker_reply_mixed', context=context, mention_user_ids=mention_user_ids, mention_sender=mention_sender, target_id=str(group_id or ''), is_group=True)
    if not segments:
        return {'success': False, 'skipped': True, 'reason': 'empty_parts'}
    audit('outbound_mixed_sticker_reply_send', source=str(source or ''), group_id=safe_group_id(group_id), segment_count=len(segments), message_preview=preview_text(text_body, 120))
    return send_group_segments(group_id, segments, source=source or 'group_sticker_reply_mixed', context=context)


def send_private_segments(user_id: str, segments: list[dict[str, Any]], *, source: str = '', context: dict[str, Any] | None = None) -> dict[str, Any]:
    normalized: list[dict[str, Any]] = []
    for seg in list(segments or []):
        if not isinstance(seg, dict):
            continue
        st = str(seg.get('type') or '').strip().lower()
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        if st == 'image':
            image_input = str(data.get('file') or '')
            img_seg, _ = build_image_segment(image_input, source=source or 'private_segments', log_event='outbound_private_image_segment_normalized')
            normalized.append(img_seg)
        elif st != 'at':
            normalized.append(seg)
    audit('outbound_private_segments_send_attempt', source=str(source or ''), user_id=safe_user_id(user_id), message_preview='[segments]', message_chars=len(normalized))
    res = get_napcat_client().send_private_segments(user_id, normalized)
    ok = bool(res.get('ok'))
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    payload = _result_payload(source, ok, body, int(res.get('status_code') or 0), str(user_id or ''), False, '[segments]', context=context)
    audit('outbound_private_segments_send_result' if ok else 'outbound_private_segments_send_failed', **payload)
    return payload


def send_private_reply(user_id: str, text: str, *, source: str = '', context: dict[str, Any] | None = None, dedupe_ttl_seconds: int = DEFAULT_TTL_SECONDS) -> dict[str, Any]:
    prepared = _prepare_text(str(text or ''), source)
    text_body, media_paths = _split_media_directives(prepared)
    if _should_append_affinity_display(source, context):
        text_body = _with_affinity_display(text_body, target_id=str(user_id or ''), is_group=False, context=context)
    else:
        text_body = _strip_affinity_display(text_body)
    if media_paths:
        dedupe_value = _text_with_media_dedupe_value(text_body, media_paths)
        suppress, key = _dedupe_should_suppress(str(user_id or ''), str(source or ''), dedupe_value, ttl_seconds=dedupe_ttl_seconds)
        if suppress:
            audit('outbound_duplicate_suppressed', source=str(source or ''), user_id=safe_user_id(user_id), dedupe_key=key, message_preview=preview_text(text_body, 120), media_count=len(media_paths))
            return {'success': True, 'skipped': True, 'reason': 'duplicate_suppressed'}
        segments = build_reply_segments(text_body, source=source or 'private_media_reply_mixed', context=context, target_id=str(user_id or ''), is_group=False) if text_body else []
        for path in media_paths:
            segments.append({'type': 'image', 'data': {'file': path}})
        if not segments:
            return {'success': False, 'skipped': True, 'reason': 'empty_parts'}
        audit('outbound_private_media_directive_reply_send', source=str(source or ''), user_id=safe_user_id(user_id), media_count=len(media_paths), segment_count=len(segments), message_preview=preview_text(text_body, 120))
        return send_private_segments(user_id, segments, source=source or 'private_media_reply_mixed', context=context)
    if not reply_has_sticker_tokens(text_body):
        return send_private_text(user_id, text_body, source=source, context=context, dedupe_ttl_seconds=dedupe_ttl_seconds, strip_affinity_display=False)
    if not str(text_body or '').strip():
        return {'success': False, 'skipped': True, 'reason': 'empty'}
    suppress, key = _dedupe_should_suppress(str(user_id or ''), str(source or ''), text_body, ttl_seconds=dedupe_ttl_seconds)
    if suppress:
        audit('outbound_duplicate_suppressed', source=str(source or ''), user_id=safe_user_id(user_id), dedupe_key=key, message_preview=preview_text(text_body, 120))
        return {'success': True, 'skipped': True, 'reason': 'duplicate_suppressed'}
    segments = build_reply_segments(text_body, source=source or 'private_sticker_reply_mixed', context=context, target_id=str(user_id or ''), is_group=False)
    if not segments:
        return {'success': False, 'skipped': True, 'reason': 'empty_parts'}
    audit('outbound_private_mixed_sticker_reply_send', source=str(source or ''), user_id=safe_user_id(user_id), segment_count=len(segments), message_preview=preview_text(text_body, 120))
    return send_private_segments(user_id, segments, source=source or 'private_sticker_reply_mixed', context=context)


def send_group_text(group_id: str, text: str, *, source: str = '', context: dict[str, Any] | None = None, dedupe_ttl_seconds: int = DEFAULT_TTL_SECONDS, mention_user_ids: list[str] | None = None, mention_sender: bool = False, strip_affinity_display: bool = True) -> dict[str, Any]:
    if not isinstance(text, str):
        audit('outbound_non_string_text_blocked', source=str(source or ''), group_id=safe_group_id(group_id), text_type=type(text).__name__)
        return {'success': False, 'skipped': True, 'reason': 'non_string_text'}
    if '[object Object]' in text:
        audit('outbound_object_object_blocked', source=str(source or ''), group_id=safe_group_id(group_id), message_preview=preview_text(text, 120))
        return {'success': False, 'skipped': True, 'reason': 'object_object_blocked'}
    prepared = _prepare_text(text, source)
    if strip_affinity_display:
        prepared = _strip_affinity_display(prepared)
    if '[object Object]' in str(prepared or ''):
        audit('outbound_object_object_blocked', source=str(source or ''), group_id=safe_group_id(group_id), message_preview=preview_text(prepared, 120))
        return {'success': False, 'skipped': True, 'reason': 'object_object_blocked'}
    resolved_mentions = _resolve_mentions(context, mention_user_ids, mention_sender)
    ctx = context or {}
    display_names = [
        ctx.get('display_name'),
        ctx.get('sender_card'),
        ctx.get('nickname'),
    ]
    current_speaker = ctx.get('current_speaker') if isinstance(ctx.get('current_speaker'), dict) else {}
    display_names.extend([
        current_speaker.get('display_name'),
        current_speaker.get('card'),
        current_speaker.get('nickname'),
    ])
    prepared, stripped = strip_leading_plain_at_prefix(prepared, display_names=display_names)
    if stripped:
        audit('outbound_plain_at_prefix_stripped', source=str(source or ''), group_id=safe_group_id(group_id), plain_at_prefix_stripped=True, text_preview=preview_text(prepared, 120))
    audit('outbound_mentions_resolved', source=str(source or ''), group_id=safe_group_id(group_id), mention_user_ids=resolved_mentions[:8], mention_sender=bool(mention_sender), text_preview=preview_text(prepared, 120))
    if not str(prepared or '').strip():
        audit('outbound_empty_skipped', source=str(source or ''), group_id=safe_group_id(group_id))
        return {'success': False, 'skipped': True, 'reason': 'empty'}
    suppress, key = _dedupe_should_suppress(str(group_id or ''), str(source or ''), prepared, ttl_seconds=dedupe_ttl_seconds)
    if suppress:
        audit('outbound_duplicate_suppressed', source=str(source or ''), group_id=safe_group_id(group_id), dedupe_key=key, message_preview=preview_text(prepared, 120))
        return {'success': True, 'skipped': True, 'reason': 'duplicate_suppressed'}
    segments: list[dict[str, Any]] = []
    for uid in resolved_mentions:
        segments.append({'type': 'at', 'data': {'qq': str(uid)}})
        segments.append({'type': 'text', 'data': {'text': ' '}})
    if prepared:
        segments.append({'type': 'text', 'data': {'text': prepared}})
    use_segments = len(resolved_mentions) > 0
    quote_id = _quote_message_id_from_context(context)
    if quote_id and not use_segments:
        use_segments = True
    if use_segments:
        segments = _prepend_quote_segment_if_needed(segments, context)
        audit('outbound_segments_send_attempt', source=str(source or ''), group_id=safe_group_id(group_id), mention_user_ids=resolved_mentions[:8], mention_sender=bool(mention_sender), text_preview=preview_text(prepared, 120), quote_message_id=quote_id)
    else:
        audit('outbound_send_attempt', source=str(source or ''), group_id=safe_group_id(group_id), message_preview=preview_text(prepared, 120), message_chars=len(prepared))
    res = get_napcat_client().send_group_segments(group_id, segments) if use_segments else get_napcat_client().send_group_msg(group_id, prepared)
    ok = bool(res.get('ok'))
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    status_code = int(res.get('status_code') or 0)
    payload = _result_payload(source, ok, body, status_code, str(group_id or ''), True, prepared, context=context)
    audit(('outbound_segments_send_result' if use_segments else 'outbound_send_result') if ok else 'outbound_send_failed', **payload)
    if ok:
        _write_group_outbound_memory(group_id, prepared, body=body, source=source, context=context)
    return payload


def send_private_text(user_id: str, text: str, *, source: str = '', context: dict[str, Any] | None = None, dedupe_ttl_seconds: int = DEFAULT_TTL_SECONDS, strip_affinity_display: bool = True) -> dict[str, Any]:
    if not isinstance(text, str):
        audit('outbound_non_string_text_blocked', source=str(source or ''), user_id=safe_user_id(user_id), text_type=type(text).__name__)
        return {'success': False, 'skipped': True, 'reason': 'non_string_text'}
    if '[object Object]' in text:
        audit('outbound_object_object_blocked', source=str(source or ''), user_id=safe_user_id(user_id), message_preview=preview_text(text, 120))
        return {'success': False, 'skipped': True, 'reason': 'object_object_blocked'}
    prepared = _prepare_text(text, source)
    if strip_affinity_display:
        prepared = _strip_affinity_display(prepared)
    if '[object Object]' in str(prepared or ''):
        audit('outbound_object_object_blocked', source=str(source or ''), user_id=safe_user_id(user_id), message_preview=preview_text(prepared, 120))
        return {'success': False, 'skipped': True, 'reason': 'object_object_blocked'}
    if not str(prepared or '').strip():
        audit('outbound_empty_skipped', source=str(source or ''), user_id=safe_user_id(user_id))
        return {'success': False, 'skipped': True, 'reason': 'empty'}
    suppress, key = _dedupe_should_suppress(str(user_id or ''), str(source or ''), prepared, ttl_seconds=dedupe_ttl_seconds)
    if suppress:
        audit('outbound_duplicate_suppressed', source=str(source or ''), user_id=safe_user_id(user_id), dedupe_key=key, message_preview=preview_text(prepared, 120))
        return {'success': True, 'skipped': True, 'reason': 'duplicate_suppressed'}
    audit('outbound_send_attempt', source=str(source or ''), user_id=safe_user_id(user_id), message_preview=preview_text(prepared, 120), message_chars=len(prepared))
    res = get_napcat_client().send_private_msg(user_id, prepared)
    ok = bool(res.get('ok'))
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    status_code = int(res.get('status_code') or 0)
    payload = _result_payload(source, ok, body, status_code, str(user_id or ''), False, prepared, context=context)
    audit('outbound_send_result' if ok else 'outbound_send_failed', **payload)
    return payload


def send_group_segments(group_id: str, segments: list[dict[str, Any]], *, source: str = '', context: dict[str, Any] | None = None) -> dict[str, Any]:
    normalized: list[dict[str, Any]] = []
    for seg in list(segments or []):
        if not isinstance(seg, dict):
            continue
        st = str(seg.get('type') or '').strip().lower()
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        if st == 'image':
            image_input = str(data.get('file') or '')
            img_seg, _ = build_image_segment(image_input, source=source or 'outbound_segments', log_event='outbound_mixed_image_segment_normalized')
            normalized.append(img_seg)
        else:
            normalized.append(seg)
    segments = normalized
    segments = _prepend_quote_segment_if_needed(segments, context)
    audit('outbound_send_attempt', source=str(source or ''), group_id=safe_group_id(group_id), message_preview='[segments]', message_chars=len(list(segments or [])))
    res = get_napcat_client().send_group_segments(group_id, segments)
    ok = bool(res.get('ok'))
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    payload = _result_payload(source, ok, body, int(res.get('status_code') or 0), str(group_id or ''), True, '[segments]', context=context)
    audit('outbound_send_result' if ok else 'outbound_send_failed', **payload)
    if ok:
        _write_group_outbound_memory(group_id, _segments_text(segments), body=body, source=source, context=context)
    return payload


def send_group_image(group_id: str, image_url_or_path: str, *, text: str | None = None, source: str = '', context: dict[str, Any] | None = None) -> dict[str, Any]:
    segments: list[dict[str, Any]] = []
    if text:
        msg = _prepare_text(text, source)
        if msg:
            segments.append({'type': 'text', 'data': {'text': msg}})
    image_seg, _ = build_image_segment(str(image_url_or_path or ''), source=source or 'outbound_image', log_event='outbound_image_segment_normalized')
    segments.append(image_seg)
    return send_group_segments(group_id, segments, source=source or 'outbound_image', context=context)


def send_group_mixed_text_image(group_id: str, text: str, image_url_or_path: str, *, source: str = '', context: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(text, str):
        audit('outbound_non_string_text_blocked', source=str(source or ''), group_id=safe_group_id(group_id), text_type=type(text).__name__)
        return {'success': False, 'skipped': True, 'reason': 'non_string_text'}
    prepared = _prepare_text(text, source)
    if not str(prepared or '').strip() or '[object Object]' in str(prepared or ''):
        audit('outbound_object_object_blocked', source=str(source or ''), group_id=safe_group_id(group_id), message_preview=preview_text(prepared, 120))
        return {'success': False, 'skipped': True, 'reason': 'invalid_text'}
    image_seg, meta = build_image_segment(str(image_url_or_path or ''), source=source or 'outbound_mixed', log_event='outbound_mixed_image_segment_normalized')
    segments = [
        {'type': 'text', 'data': {'text': str(prepared).strip() + '\n'}},
        image_seg,
    ]
    audit('outbound_mixed_payload_preview', source=str(source or ''), group_id=safe_group_id(group_id), message_segment_count=2, image_payload_type=meta.get('image_payload_type', ''), image_payload_preview=meta.get('image_payload_preview', ''))
    return send_group_segments(group_id, segments, source=source or 'outbound_mixed', context=context)
