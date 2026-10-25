from __future__ import annotations

import hashlib
import base64
import fcntl
import json
import math
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from qq_agent_service.app.qqma_memory_v2 import group_memory
from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from qq_agent_service.app.config_service import get_bot_identity, group_message_access_decision
from qq_agent_service.app.user_profile_service import get_affinity_context, load_user_profile
from qq_agent_service.app.snowluma_client import get_snowluma_client
from qq_agent_service.app.qqbot_transport import message_transport, qqbot_reply_to_id
from qq_agent_service.app.qq_at_mentions import QQ_AT_RE
from qq_agent_service.app.reply_normalizer import normalize_outbound_reply, final_outbound_text_guard
from qq_agent_service.app.sticker_service import has_sticker_token, split_text_and_stickers, sticker_ids
from qq_agent_service.app.qqma_memory_v2.group_recent_context import record_group_recent_context
from qq_agent_service.app.state import append_turn
from qq_agent_service.app.qqma_memory_v2.user_recent_context import record_user_recent_context

SERVICE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SERVICE_ROOT.parent
SNOWLUMA_SHARED_MEDIA_ROOT = PROJECT_ROOT
SNOWLUMA_INLINE_MEDIA_MAX_BYTES = 0
OUTBOUND_DEDUPE_PATH = SERVICE_ROOT / 'state' / 'outbound_dedupe.json'
OUTBOUND_DEDUPE_LOCK_PATH = SERVICE_ROOT / 'state' / 'outbound_dedupe.lock'
QQMA_GROUP_SEND_IDEMPOTENCY_PATH = SERVICE_ROOT / 'state' / 'qqma_group_send_idempotency.json'
QQMA_GROUP_SEND_IDEMPOTENCY_LOCK_PATH = SERVICE_ROOT / 'state' / 'qqma_group_send_idempotency.lock'
OUTBOUND_MEDIA_CACHE_DIR = SERVICE_ROOT / 'state' / 'outbound_media_cache'
_OUTBOUND_DEDUPE_LOCK = threading.RLock()
DEFAULT_TTL_SECONDS = 3
FORWARD_NODE_MAX_CHARS = 1800
MEDIA_DIRECTIVE_RE = re.compile(r'^\s*MEDIA\s*:\s*(.+?)\s*$', re.IGNORECASE)
AUDIO_DIRECTIVE_RE = re.compile(r'^\s*AUDIO\s*:\s*(.+?)\s*$', re.IGNORECASE)
WINDOWS_DRIVE_PATH_RE = re.compile(r'^(?P<drive>[A-Za-z]):[\\/](?P<rest>.*)$')
AFFINITY_DISPLAY_RE = re.compile(
    r'\s*[（(]\s*(?:好感度\s*[:：]\s*(?:\d+|不可见)\s*(?:[,，|｜]\s*[^）)]{1,20})?|关系\s*[:：]\s*[^｜|）)]{1,20}\s*[｜|]\s*好感度\s*(?:\d+|不可见))\s*[）)](?:\s*今日\s*[+-]?\d+)?\s*$'
)
PRIVATE_OUTBOUND_CONTEXT_SENSITIVE_MARKERS = ('密码', 'token', 'auth-profile', 'cookie', '密钥', 'apikey', 'api key', '登录码', '登录凭据', '2fa', '私钥')


def _context_transport(context: dict[str, Any] | None) -> str:
    ctx = context if isinstance(context, dict) else {}
    current_turn = ctx.get('current_turn') if isinstance(ctx.get('current_turn'), dict) else {}
    value = ctx.get('transport') or current_turn.get('transport')
    transport = str(value or 'snowluma').strip().lower()
    return 'qqbot' if transport == 'qqbot' else 'snowluma'


def _outbound_message_transport(target_id: str, *, is_group: bool, context: dict[str, Any] | None = None) -> tuple[str, Any]:
    # Keep outbound_service as the only transport selector. Passing the
    # existing Snowluma owner also preserves test/runtime dependency injection.
    return message_transport(
        target_id,
        is_group=is_group,
        snowluma_client=get_snowluma_client(),
        transport=_context_transport(context),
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


def _split_media_directives(text: str) -> tuple[str, list[str], list[str]]:
    kept_lines: list[str] = []
    media_paths: list[str] = []
    audio_paths: list[str] = []
    for line in str(text or '').splitlines():
        media_match = MEDIA_DIRECTIVE_RE.match(line)
        audio_match = AUDIO_DIRECTIVE_RE.match(line)
        if media_match or audio_match:
            match = media_match or audio_match
            value = str(match.group(1) or '').strip().strip('\"\'')
            if value:
                (media_paths if media_match else audio_paths).append(value)
            continue
        kept_lines.append(line)
    if audio_paths:
        # Voice replies remain transport-only, so prose/affinity/mentions stay
        # suppressed. Images are independent transport directives, however,
        # and must not be discarded merely because AUDIO is also present.
        return '', media_paths, audio_paths
    cleaned = '\n'.join(kept_lines).strip()
    return cleaned, media_paths, audio_paths


def _same_media_reference(raw: str, deliverable: str) -> bool:
    left = str(raw or '').strip().strip('\"\'')
    right = str(deliverable or '').strip().strip('\"\'')
    if left == right:
        return True
    if left.startswith(('http://', 'https://')) or right.startswith(('http://', 'https://')):
        return False
    try:
        return _local_media_candidate_path(left) == _local_media_candidate_path(right)
    except Exception:
        return False


def _ordered_media_directive_segments(text: str, media_paths: list[str], audio_paths: list[str]) -> list[dict[str, Any]]:
    remaining = {
        'image': list(media_paths or []),
        'record': list(audio_paths or []),
    }
    ordered: list[dict[str, Any]] = []
    for line in str(text or '').splitlines():
        media_match = MEDIA_DIRECTIVE_RE.match(line)
        audio_match = AUDIO_DIRECTIVE_RE.match(line)
        if not media_match and not audio_match:
            continue
        kind = 'image' if media_match else 'record'
        match = media_match or audio_match
        raw = str(match.group(1) or '').strip().strip('\"\'')
        candidates = remaining[kind]
        matched_index = next(
            (index for index, candidate in enumerate(candidates) if _same_media_reference(raw, candidate)),
            -1,
        )
        if matched_index < 0:
            continue
        path = candidates.pop(matched_index)
        ordered.append({'type': kind, 'data': {'file': path}})
    return ordered


def _aggregate_sequential_media_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    if not results:
        return {'success': False, 'skipped': True, 'reason': 'empty_parts'}
    delivered = sum(1 for result in results if bool(result.get('success')))
    if delivered == len(results):
        combined = dict(results[-1])
        combined['success'] = True
    else:
        failed = next((result for result in results if not bool(result.get('success'))), results[-1])
        combined = dict(failed)
        combined['success'] = False
        if delivered:
            combined['partial_delivery'] = True
            combined['delivery_status'] = 'partial'
    combined['sequential_media_delivery'] = True
    combined['media_part_count'] = len(results)
    combined['delivered_part_count'] = delivered
    return combined


def _text_with_media_dedupe_value(text: str, media_paths: list[str], audio_paths: list[str] | None = None) -> str:
    directives = [f'MEDIA:{path}' for path in media_paths]
    directives.extend(f'AUDIO:{path}' for path in list(audio_paths or []))
    if not directives:
        return str(text or '')
    return str(text or '') + '\n' + '\n'.join(directives)


def _local_media_candidate_path(raw_path: str) -> Path:
    value = str(raw_path or '').strip().strip('"\'')
    if value.startswith('file://'):
        value = value.removeprefix('file://')
    match = WINDOWS_DRIVE_PATH_RE.match(value)
    if match:
        drive = str(match.group('drive') or '').lower()
        rest = str(match.group('rest') or '').replace('\\', '/')
        return (Path('/mnt') / drive / rest).resolve()
    return Path(value).expanduser().resolve()


def _filter_deliverable_media_paths(media_paths: list[str], *, source: str = '', target_id: str = '', is_group: bool = False) -> list[str]:
    deliverable: list[str] = []
    for raw in list(media_paths or []):
        path = str(raw or '').strip()
        if not path:
            continue
        if path.startswith('http://') or path.startswith('https://'):
            deliverable.append(path)
            continue
        try:
            candidate = _local_media_candidate_path(path)
            if candidate.exists() and candidate.is_file():
                deliverable.append(str(candidate))
                continue
        except Exception:
            pass
        audit(
            'outbound_media_path_missing_skipped',
            source=str(source or ''),
            group_id=safe_group_id(target_id) if is_group else '',
            user_id='' if is_group else safe_user_id(target_id),
            media_path=preview_text(path, 200),
        )
    return deliverable


def _base64_local_media_for_outbound(candidate: Path, *, source: str = '') -> tuple[str, int]:
    """Return an original-byte image payload independent of Snowluma file mounts."""
    resolved = candidate.resolve()
    raw = resolved.read_bytes()
    audit(
        'outbound_local_media_base64_encoded',
        source=str(source or ''),
        original_path=preview_text(str(resolved), 200),
        file_size=len(raw),
    )
    return f"base64://{base64.b64encode(raw).decode('ascii')}", len(raw)


def _snowluma_local_media_for_outbound(candidate: Path, *, source: str = '') -> tuple[str, int]:
    """Return one container-readable file URI for every local Snowluma image."""
    resolved = candidate.resolve()
    file_size = int(resolved.stat().st_size)
    shared_root = SNOWLUMA_SHARED_MEDIA_ROOT.resolve()
    try:
        resolved.relative_to(shared_root)
        staged = resolved
    except ValueError:
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()[:20]
        suffix = resolved.suffix.lower() or '.bin'
        OUTBOUND_MEDIA_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        staged = (OUTBOUND_MEDIA_CACHE_DIR / f'{digest}{suffix}').resolve()
        if not staged.exists() or int(staged.stat().st_size) != file_size:
            shutil.copyfile(resolved, staged)
    file_uri = staged.as_uri()
    audit(
        'outbound_local_media_file_uri_prepared',
        source=str(source or ''),
        original_path=preview_text(str(resolved), 200),
        shared_path=preview_text(str(staged), 200),
        file_size=file_size,
    )
    return file_uri, file_size


def _dedupe_key(target_id: str, source: str, text: str) -> str:
    return f"{str(target_id or '').strip()}:{str(source or '').strip()}:{_hash_text(text)}"


def _dedupe_suppressed_result(source: str) -> dict[str, Any]:
    # QQMA treats suppression as non-delivery so its run remains retryable/observable.
    return {'success': str(source or '').strip() != 'qqma_session_mirror', 'skipped': True, 'reason': 'duplicate_suppressed'}


def _dedupe_text_for_context(text: str, source: str, context: dict[str, Any] | None) -> str:
    """Partition QQMA outputs by stable output id while preserving other semantics."""
    if str(source or '').strip() != 'qqma_session_mirror':
        return text
    output_id = str((context or {}).get('output_id') or '').strip()
    return f'{text}\n[qqma_output_id:{output_id}]' if output_id else text


def _dedupe_entry_ts(entry: Any) -> float:
    if isinstance(entry, dict):
        try:
            return float(entry.get('ts', 0) or 0)
        except Exception:
            return 0
    try:
        return float(entry or 0)
    except Exception:
        return 0


def _dedupe_state(ttl_seconds: int = DEFAULT_TTL_SECONDS) -> tuple[dict[str, Any], float]:
    now = time.time()
    data = _load_json(OUTBOUND_DEDUPE_PATH, {})
    data = data if isinstance(data, dict) else {}
    changed = False
    for k in list(data.keys()):
        entry = data.get(k)
        expires_at = 0.0
        if isinstance(entry, dict):
            try:
                expires_at = float(entry.get('expires_at', 0) or 0)
            except Exception:
                expires_at = 0.0
        ts = _dedupe_entry_ts(entry)
        expired = now > expires_at if expires_at > 0 else now - ts > max(1, ttl_seconds)
        if expired:
            data.pop(k, None)
            changed = True
    if changed:
        _save_json(OUTBOUND_DEDUPE_PATH, data)
    return data, now


def _dedupe_should_suppress(target_id: str, source: str, text: str, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> tuple[bool, str]:
    key = _dedupe_key(target_id, source, text)
    with _OUTBOUND_DEDUPE_LOCK:
        data, now = _dedupe_state(ttl_seconds)
        ts = _dedupe_entry_ts(data.get(key))
    return bool(ts and now - ts <= max(1, ttl_seconds)), key


def _dedupe_claim_or_suppress(target_id: str, source: str, text: str, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> tuple[bool, str]:
    key = _dedupe_key(target_id, source, text)
    with _OUTBOUND_DEDUPE_LOCK:
        data, now = _dedupe_state(ttl_seconds)
        ts = _dedupe_entry_ts(data.get(key))
        if ts and now - ts <= max(1, ttl_seconds):
            return False, key
        data[key] = {'ts': now, 'status': 'pending', 'message_id': ''}
        _save_json(OUTBOUND_DEDUPE_PATH, data)
        return True, key


def _dedupe_mark_sent(target_id: str, source: str, text: str, ttl_seconds: int = DEFAULT_TTL_SECONDS, message_id: str = '', is_group: bool = False) -> str:
    key = _dedupe_key(target_id, source, text)
    current_message_id = str(message_id or '').strip()
    duplicate_message_id = ''
    with _OUTBOUND_DEDUPE_LOCK:
        data, now = _dedupe_state(ttl_seconds)
        previous = data.get(key) if isinstance(data.get(key), dict) else {}
        previous_message_id = str((previous or {}).get('message_id') or '').strip() if isinstance(previous, dict) else ''
        previous_status = str((previous or {}).get('status') or '').strip() if isinstance(previous, dict) else ''
        if previous_status == 'sent' and previous_message_id and current_message_id and previous_message_id != current_message_id:
            duplicate_message_id = current_message_id
            data[key] = {'ts': _dedupe_entry_ts(previous) or now, 'status': 'sent', 'message_id': previous_message_id}
        else:
            data[key] = {'ts': now, 'status': 'sent', 'message_id': current_message_id}
        _save_json(OUTBOUND_DEDUPE_PATH, data)
    if duplicate_message_id:
        _recall_duplicate_message(duplicate_message_id, source=source, target_id=target_id, is_group=is_group, reason='post_send_duplicate_detected')
    return key


def _dedupe_release_claim(target_id: str, source: str, text: str, key: str, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> None:
    expected = key or _dedupe_key(target_id, source, text)
    with _OUTBOUND_DEDUPE_LOCK:
        data, _now = _dedupe_state(ttl_seconds)
        entry = data.get(expected)
        if isinstance(entry, dict) and str(entry.get('status') or '') == 'pending':
            data.pop(expected, None)
            _save_json(OUTBOUND_DEDUPE_PATH, data)


def _dedupe_mark_delivery_unknown(target_id: str, source: str, text: str, key: str, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> None:
    expected = key or _dedupe_key(target_id, source, text)
    with _OUTBOUND_DEDUPE_LOCK:
        data, now = _dedupe_state(ttl_seconds)
        entry = data.get(expected)
        if isinstance(entry, dict) and str(entry.get('status') or '') in {'pending', 'delivery_unknown'}:
            data[expected] = {'ts': now, 'status': 'delivery_unknown', 'message_id': str(entry.get('message_id') or '')}
            _save_json(OUTBOUND_DEDUPE_PATH, data)


def _exact_text_sha256(text: str) -> str:
    return hashlib.sha256(str(text).encode('utf-8')).hexdigest()


def _qqma_group_send_storage_key(idempotency_key: str) -> str:
    return hashlib.sha256(str(idempotency_key).encode('utf-8')).hexdigest()


def _load_qqma_group_send_state() -> dict[str, Any]:
    path = QQMA_GROUP_SEND_IDEMPOTENCY_PATH
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise RuntimeError('qqma_group_send_idempotency_state_corrupt') from exc
    if not isinstance(value, dict):
        raise RuntimeError('qqma_group_send_idempotency_state_corrupt')
    return value


def _save_qqma_group_send_state(data: dict[str, Any]) -> None:
    path = QQMA_GROUP_SEND_IDEMPOTENCY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    encoded = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        with temporary.open('x', encoding='utf-8') as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _qqma_group_send_state_corrupt() -> None:
    raise RuntimeError('qqma_group_send_idempotency_state_corrupt')


def _validate_qqma_group_send_result(storage_key: str, entry: dict[str, Any]) -> None:
    result = entry.get('result')
    if not isinstance(result, dict):
        _qqma_group_send_state_corrupt()
    status = entry['status']
    if status == 'pending':
        if result or entry['message_id']:
            _qqma_group_send_state_corrupt()
        return
    required_fields = {
        'success', 'outcome', 'delivery_status', 'reason', 'group_id',
        'idempotency_key', 'text_sha256', 'deduplicated', 'retry_safe',
        'message_id', 'transport', 'status_code', 'retcode',
    }
    if set(result) != required_fields:
        _qqma_group_send_state_corrupt()
    if not isinstance(result['success'], bool):
        _qqma_group_send_state_corrupt()
    if result['outcome'] != status:
        _qqma_group_send_state_corrupt()
    expected_delivery = {'sent': 'success', 'delivery_unknown': 'unknown', 'failed': 'failed'}[status]
    if result['delivery_status'] != expected_delivery or result['success'] != (status == 'sent'):
        _qqma_group_send_state_corrupt()
    if not isinstance(result['reason'], str) or result['transport'] not in {'snowluma', 'qqbot'}:
        _qqma_group_send_state_corrupt()
    if result['group_id'] != entry['group_id'] or result['text_sha256'] != entry['text_sha256']:
        _qqma_group_send_state_corrupt()
    if (
        not isinstance(result['idempotency_key'], str)
        or not re.fullmatch(r'[A-Za-z0-9._:-]{16,128}', result['idempotency_key'])
        or _qqma_group_send_storage_key(result['idempotency_key']) != storage_key
    ):
        _qqma_group_send_state_corrupt()
    if result['deduplicated'] is not False or result['retry_safe'] is not False:
        _qqma_group_send_state_corrupt()
    if result['message_id'] != entry['message_id']:
        _qqma_group_send_state_corrupt()
    if not isinstance(result['message_id'], str):
        _qqma_group_send_state_corrupt()
    if isinstance(result['status_code'], bool) or not isinstance(result['status_code'], int) or result['status_code'] < 0:
        _qqma_group_send_state_corrupt()
    if result['retcode'] is not None and (isinstance(result['retcode'], bool) or not isinstance(result['retcode'], (int, str))):
        _qqma_group_send_state_corrupt()


def _validate_qqma_group_send_state(data: dict[str, Any]) -> None:
    required_fields = {'ts', 'status', 'message_id', 'group_id', 'text_sha256', 'result'}
    for storage_key, entry in data.items():
        if not isinstance(storage_key, str) or not re.fullmatch(r'[a-f0-9]{64}', storage_key):
            _qqma_group_send_state_corrupt()
        if not isinstance(entry, dict) or set(entry) != required_fields:
            _qqma_group_send_state_corrupt()
        timestamp = entry['ts']
        if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp) or timestamp <= 0:
            _qqma_group_send_state_corrupt()
        if entry['status'] not in {'pending', 'sent', 'delivery_unknown', 'failed'}:
            _qqma_group_send_state_corrupt()
        if not isinstance(entry['message_id'], str):
            _qqma_group_send_state_corrupt()
        if not isinstance(entry['group_id'], str) or not re.fullmatch(r'[1-9]\d{4,19}', entry['group_id']):
            _qqma_group_send_state_corrupt()
        if not isinstance(entry['text_sha256'], str) or not re.fullmatch(r'[a-f0-9]{64}', entry['text_sha256']):
            _qqma_group_send_state_corrupt()
        _validate_qqma_group_send_result(storage_key, entry)


def _qqma_group_send_claim(
    group_id: str,
    text: str,
    idempotency_key: str,
) -> dict[str, Any]:
    storage_key = _qqma_group_send_storage_key(idempotency_key)
    text_sha256 = _exact_text_sha256(text)
    group = str(group_id or '').strip()
    QQMA_GROUP_SEND_IDEMPOTENCY_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _OUTBOUND_DEDUPE_LOCK:
        with QQMA_GROUP_SEND_IDEMPOTENCY_LOCK_PATH.open('a+b') as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            try:
                data = _load_qqma_group_send_state()
                now = time.time()
                _validate_qqma_group_send_state(data)
                existing = data.get(storage_key) if isinstance(data.get(storage_key), dict) else None
                if existing:
                    same_payload = (
                        str(existing.get('group_id') or '') == group
                        and str(existing.get('text_sha256') or '') == text_sha256
                    )
                    if not same_payload:
                        return {
                            'decision': 'conflict',
                            'idempotency_key': idempotency_key,
                            'text_sha256': text_sha256,
                        }
                    result = existing.get('result') if isinstance(existing.get('result'), dict) else {}
                    return {
                        'decision': 'duplicate',
                        'idempotency_key': idempotency_key,
                        'text_sha256': text_sha256,
                        'status': str(existing.get('status') or 'pending'),
                        'result': dict(result),
                    }
                data[storage_key] = {
                    'ts': now,
                    'status': 'pending',
                    'message_id': '',
                    'group_id': group,
                    'text_sha256': text_sha256,
                    'result': {},
                }
                _save_qqma_group_send_state(data)
                return {
                    'decision': 'claimed',
                    'idempotency_key': idempotency_key,
                    'text_sha256': text_sha256,
                }
            finally:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def _qqma_group_send_finish(
    idempotency_key: str,
    result: dict[str, Any],
) -> None:
    storage_key = _qqma_group_send_storage_key(idempotency_key)
    QQMA_GROUP_SEND_IDEMPOTENCY_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _OUTBOUND_DEDUPE_LOCK:
        with QQMA_GROUP_SEND_IDEMPOTENCY_LOCK_PATH.open('a+b') as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            try:
                data = _load_qqma_group_send_state()
                now = time.time()
                _validate_qqma_group_send_state(data)
                entry = data.get(storage_key) if isinstance(data.get(storage_key), dict) else {}
                if not entry:
                    return
                outcome = str(result.get('outcome') or 'failed')
                entry.update({
                    'ts': now,
                    'status': outcome,
                    'message_id': str(result.get('message_id') or ''),
                    'result': dict(result),
                })
                data[storage_key] = entry
                _save_qqma_group_send_state(data)
            finally:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def _sendmsg_timeout_detail(result: dict[str, Any] | None) -> bool:
    if not isinstance(result, dict):
        return False
    body = result.get('body') if isinstance(result.get('body'), dict) else {}
    detail = ' '.join(
        str(value or '').strip().lower()
        for value in (
            result.get('message'),
            result.get('wording'),
            body.get('message'),
            body.get('wording'),
            body.get('error'),
        )
        if str(value or '').strip()
    )
    return 'sendmsg' in detail and ('onmsginfolistupdate' in detail or 'ntevent' in detail or 'timeout' in detail)


def _snowluma_delivery_status_unknown(result: dict[str, Any] | None, *, is_group: bool = False) -> bool:
    if not isinstance(result, dict) or bool(result.get('success')) or bool(result.get('ok')):
        return False
    error = str(result.get('error') or '').strip().lower()
    if error in {'temporary_private_no_viable_group', 'temporary_private_unsupported'}:
        return False
    try:
        status_code = int(result.get('status_code') or 0)
    except Exception:
        status_code = 0
    if status_code == 0:
        return True
    if error in {'exception', 'timeout', 'transport_error'}:
        return True
    if _sendmsg_timeout_detail(result):
        return True
    # Snowluma can complete the HTTP call but return a failed sendMsg result such
    # as an NTEvent onMsgInfoListUpdate timeout. The message may already have
    # reached QQ, so preserve the claim and avoid immediate duplicate sends.
    return False


def _snowluma_sendmsg_timeout_false_negative(result: dict[str, Any] | None) -> bool:
    if not isinstance(result, dict) or bool(result.get('success')) or bool(result.get('ok')):
        return False
    body = result.get('body') if isinstance(result.get('body'), dict) else {}
    try:
        status_code = int(result.get('status_code') or 0)
    except Exception:
        status_code = 0
    retcode = result.get('retcode') if result.get('retcode') is not None else body.get('retcode')
    status = str(result.get('status') if result.get('status') is not None else body.get('status') or '').strip().lower()
    try:
        retcode_int = int(retcode)
    except Exception:
        retcode_int = -1
    return status_code == 200 and retcode_int == 200 and status == 'failed' and _sendmsg_timeout_detail(result)


def _private_send_requires_friend(result: dict[str, Any] | None) -> bool:
    if not isinstance(result, dict) or bool(result.get('success')) or bool(result.get('ok')):
        return False
    body = result.get('body') if isinstance(result.get('body'), dict) else {}
    detail = ' '.join(
        str(value or '').strip()
        for value in (
            result.get('message'),
            result.get('wording'),
            result.get('error'),
            body.get('message'),
            body.get('wording'),
            body.get('error'),
        )
        if str(value or '').strip()
    )
    return '请先添加对方为好友' in detail or 'result=16' in detail or 'verify identify fail' in detail.lower()


def _temporary_private_group_candidates(client: Any, user_id: str, context: dict[str, Any] | None) -> list[str]:
    ctx = context if isinstance(context, dict) else {}
    candidates: list[str] = []
    def append_candidate(value: Any) -> None:
        gid = str(value or '').strip()
        if gid and gid not in candidates:
            candidates.append(gid)

    for value in (ctx.get('temporary_group_id'), ctx.get('group_id'), ctx.get('source_group_id')):
        append_candidate(value)
    try:
        from qq_agent_service.app.group_registry import get_groups_for_feature, get_official_groups
        for gid in get_official_groups():
            append_candidate(gid)
        for gid in get_groups_for_feature('chat_gate'):
            append_candidate(gid)
    except Exception as exc:
        audit('temporary_private_registry_groups_failed', user_id=safe_user_id(user_id), error_type=exc.__class__.__name__)
    call_api = getattr(client, 'call_api', None)
    if not callable(call_api):
        return candidates
    try:
        response = call_api('get_group_list', {}, timeout=8, expected_generation=_snowluma_expected_generation(context))
    except TypeError:
        response = call_api('get_group_list', {}, timeout=8)
    except Exception as exc:
        audit('temporary_private_group_list_failed', user_id=safe_user_id(user_id), error_type=exc.__class__.__name__)
        return candidates
    body = response.get('body') if isinstance(response, dict) and isinstance(response.get('body'), dict) else {}
    groups = body.get('data') if isinstance(body.get('data'), list) else []
    for row in groups:
        if not isinstance(row, dict):
            continue
        append_candidate(row.get('group_id'))
    return candidates


def _user_is_viable_temporary_group_member(client: Any, group_id: str, user_id: str, context: dict[str, Any] | None) -> bool:
    try:
        if hasattr(client, 'get_group_member_info'):
            response = client.get_group_member_info(group_id, user_id, no_cache=False)
        else:
            response = client.call_api(
                'get_group_member_info',
                {'group_id': int(group_id), 'user_id': int(user_id), 'no_cache': False},
                timeout=8,
                expected_generation=_snowluma_expected_generation(context),
            )
    except TypeError:
        try:
            response = client.call_api('get_group_member_info', {'group_id': int(group_id), 'user_id': int(user_id), 'no_cache': False}, timeout=8)
        except Exception:
            return False
    except Exception:
        return False
    body = response.get('body') if isinstance(response, dict) and isinstance(response.get('body'), dict) else {}
    data = body.get('data') if isinstance(body.get('data'), dict) else {}
    if not bool(response.get('ok')) or not data:
        return False
    if str(data.get('user_id') or '').strip() != str(user_id or '').strip():
        return False
    return bool(str(data.get('nickname') or data.get('card') or '').strip() or int(data.get('join_time') or 0) > 0)


def _send_temporary_private_message(client: Any, user_id: str, message: Any, context: dict[str, Any] | None) -> dict[str, Any]:
    if not hasattr(client, 'call_api'):
        return {'ok': False, 'status_code': 0, 'body': {'error': 'temporary_private_unsupported'}, 'error': 'temporary_private_unsupported', 'duration_ms': 0}
    message_payload = message if isinstance(message, list) else str(message or '')
    message_preview = _segments_text(message_payload) if isinstance(message_payload, list) else str(message_payload)
    send_timeout = 60 if isinstance(message_payload, list) else 20
    for group_id in _temporary_private_group_candidates(client, user_id, context):
        if not _user_is_viable_temporary_group_member(client, group_id, user_id, context):
            continue
        audit('temporary_private_send_attempt', user_id=safe_user_id(user_id), group_id=safe_group_id(group_id), message_preview=preview_text(message_preview, 120))
        payload = {'user_id': int(user_id), 'group_id': int(group_id), 'message': message_payload}
        try:
            response = client.call_api('send_private_msg', payload, timeout=send_timeout, expected_generation=_snowluma_expected_generation(context))
        except TypeError:
            response = client.call_api('send_private_msg', payload, timeout=send_timeout)
        if bool(response.get('ok')):
            audit('temporary_private_send_result', user_id=safe_user_id(user_id), group_id=safe_group_id(group_id), ok=True)
            return response
        if _snowluma_delivery_status_unknown(response):
            audit(
                'temporary_private_send_delivery_unknown',
                user_id=safe_user_id(user_id),
                group_id=safe_group_id(group_id),
                error=preview_text(str(response.get('error') or ''), 120),
            )
            return response
        body = response.get('body') if isinstance(response, dict) and isinstance(response.get('body'), dict) else {}
        audit(
            'temporary_private_send_failed',
            user_id=safe_user_id(user_id),
            group_id=safe_group_id(group_id),
            status_code=int(response.get('status_code') or 0) if isinstance(response, dict) else 0,
            retcode=body.get('retcode') if isinstance(body, dict) else None,
            wording=preview_text(body.get('wording', '') if isinstance(body, dict) else '', 120),
        )
    return {'ok': False, 'status_code': 0, 'body': {'error': 'temporary_private_no_viable_group'}, 'error': 'temporary_private_no_viable_group', 'duration_ms': 0}


def _finalize_dedupe_after_failed_send(result: dict[str, Any], target_id: str, source: str, text: str, key: str, *, ttl_seconds: int, is_group: bool) -> dict[str, Any]:
    if _snowluma_delivery_status_unknown(result, is_group=is_group):
        _dedupe_mark_delivery_unknown(target_id, source, text, key, ttl_seconds=ttl_seconds)
        result['delivery_status'] = 'unknown'
        result['delivery_status_unknown'] = True
        audit(
            'outbound_delivery_status_unknown_claim_preserved',
            source=str(source or ''),
            group_id=safe_group_id(target_id) if is_group else '',
            user_id='' if is_group else safe_user_id(target_id),
            dedupe_key=key,
            status_code=int(result.get('status_code') or 0),
            message_preview=preview_text(text, 120),
        )
        return result
    _dedupe_release_claim(target_id, source, text, key, ttl_seconds=ttl_seconds)
    return result


def _recall_duplicate_message(message_id: str, *, source: str = '', target_id: str = '', is_group: bool = False, reason: str = 'duplicate_detected') -> bool:
    mid = str(message_id or '').strip()
    if not mid:
        audit('outbound_duplicate_recall_skipped', source=str(source or ''), group_id=safe_group_id(target_id) if is_group else '', user_id='' if is_group else safe_user_id(target_id), reason='missing_message_id')
        return False
    try:
        transport_name, transport_client = _outbound_message_transport(target_id, is_group=is_group)
        res = (
            transport_client.delete_msg(
                mid,
                group_id=target_id if is_group else '',
                user_id='' if is_group else target_id,
            )
            if transport_name == 'qqbot'
            else transport_client.delete_msg(mid)
        )
        ok = bool(res.get('ok'))
        audit('outbound_duplicate_recall_result', source=str(source or ''), group_id=safe_group_id(target_id) if is_group else '', user_id='' if is_group else safe_user_id(target_id), message_id=mid, transport=transport_name, ok=ok, status_code=int(res.get('status_code') or 0), reason=reason)
        return ok
    except Exception as exc:
        audit('outbound_duplicate_recall_failed', source=str(source or ''), group_id=safe_group_id(target_id) if is_group else '', user_id='' if is_group else safe_user_id(target_id), message_id=mid, error_type=exc.__class__.__name__, reason=reason)
        return False


def _prepare_text(text: str, source: str) -> str:
    normalized = normalize_outbound_reply(text)
    if bool(normalized.get('no_reply')):
        audit(
            'outbound_silence_token_suppressed',
            source=str(source or ''),
            json_shell_detected=bool(normalized.get('json_shell_detected')),
        )
        return ''
    guarded = final_outbound_text_guard(str(normalized.get('reply') or ''))
    return guarded


def _strip_affinity_display(text: str) -> str:
    return AFFINITY_DISPLAY_RE.sub('', str(text or '').strip()).rstrip()


def _affinity_display_for_reply(*, target_id: str = '', is_group: bool = False, context: dict[str, Any] | None = None) -> str:
    ctx = context or {}
    if not bool(ctx.get('qqma_reply')) or bool(ctx.get('suppress_affinity_display')):
        return ''
    change = ctx.get('affinity_change') if isinstance(ctx.get('affinity_change'), dict) else {}
    if not bool(change.get('updated')):
        return ''
    try:
        affinity_delta = int(change.get('delta', 0) or 0)
        trust_delta = int(change.get('trust_delta', 0) or 0)
        progress_delta = int(change.get('chapter_progress_delta', 0) or 0)
    except (TypeError, ValueError):
        return ''
    if not any((affinity_delta, trust_delta, progress_delta)):
        return ''
    uid = _reply_user_id(target_id, is_group, ctx)
    if not uid:
        return ''
    try:
        profile = load_user_profile(uid)
        aff = get_affinity_context(profile if isinstance(profile, dict) else {'user_id': uid})
        status = aff.get('status') if isinstance(aff.get('status'), dict) else {}
        lines: list[str] = []
        if affinity_delta:
            score = str(status.get('score_display') or status.get('score') or '').strip()
            stage = str(status.get('stage') or '').strip()
            if score and stage:
                lines.append(f'(好感度: {score} {affinity_delta:+d} | {stage})')
        if trust_delta:
            lines.append(f"(信任度: {int(status.get('trust_score', 0) or 0)} {trust_delta:+d})")
        if progress_delta:
            lines.append(f"(剧情进度: {int(status.get('chapter_progress', 0) or 0)}% {progress_delta:+d}%)")
        return '\n'.join(lines)
    except Exception as exc:
        audit('outbound_affinity_display_load_failed', source=str(ctx.get('source') or ''), user_id=safe_user_id(uid), error_type=exc.__class__.__name__)
        return ''


def _append_affinity_display(text: str, *, target_id: str = '', is_group: bool = False, context: dict[str, Any] | None = None) -> str:
    body = _strip_affinity_display(text)
    if not body.strip():
        return body
    display = _affinity_display_for_reply(target_id=target_id, is_group=is_group, context=context)
    if not display:
        return body
    return f"{body.rstrip()}\n{display}"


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
    m = re.match(r'^@(?![1-9]\d{4,11}(?:\s|$))[^\s]{1,40}\s+', s)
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


def _append_text_with_group_at_directives(
    segments: list[dict[str, Any]],
    text: str,
    seen_mentions: set[str],
) -> list[str]:
    value = str(text or '')
    text_mentions: list[str] = []
    pos = 0
    matches = sorted(list(QQ_AT_RE.finditer(value)), key=lambda m: m.start())
    for match in matches:
        if match.start() < pos:
            continue
        if match.start() > pos:
            segments.append({'type': 'text', 'data': {'text': value[pos:match.start()]}})
        uid = str(match.group(1) or '').strip()
        if uid and uid not in seen_mentions:
            segments.append({'type': 'at', 'data': {'qq': uid}})
            seen_mentions.add(uid)
        if uid and uid not in text_mentions:
            text_mentions.append(uid)
        pos = match.end()
    if pos < len(value):
        segments.append({'type': 'text', 'data': {'text': value[pos:]}})
    return text_mentions


def _append_exact_text_with_group_at_directives(
    segments: list[dict[str, Any]],
    text: str,
) -> list[str]:
    value = str(text)
    mentions: list[str] = []
    pos = 0
    for match in QQ_AT_RE.finditer(value):
        if match.start() > pos:
            segments.append({'type': 'text', 'data': {'text': value[pos:match.start()]}})
        uid = str(match.group(1) or '')
        segments.append({'type': 'at', 'data': {'qq': uid}})
        mentions.append(uid)
        pos = match.end()
    if pos < len(value):
        segments.append({'type': 'text', 'data': {'text': value[pos:]}})
    return mentions


def _elapsed_since_ingress_ms(context: dict[str, Any] | None) -> int | None:
    ctx = context or {}
    try:
        started = float(ctx.get('_ingress_started_at') or 0.0)
    except Exception:
        started = 0.0
    if started <= 0:
        return None
    return int((time.time() - started) * 1000)


def _result_payload(source: str, success: bool, body: dict[str, Any], status_code: int, target_id: str, is_group: bool, message: str, context: dict[str, Any] | None = None, *, transport: str = '', outbound_elapsed_ms: int | None = None, transport_duration_ms: int | None = None) -> dict[str, Any]:
    ctx = context or {}
    payload = {
        'success': bool(success),
        'status_code': int(status_code or 0),
        'retcode': (body or {}).get('retcode') if isinstance(body, dict) else None,
        'status': (body or {}).get('status') if isinstance(body, dict) else None,
        'message': preview_text((body or {}).get('message', '') if isinstance(body, dict) else '', 120),
        'wording': preview_text((body or {}).get('wording', '') if isinstance(body, dict) else '', 120),
        'error': preview_text((body or {}).get('error', '') if isinstance(body, dict) else '', 120),
        'source': str(source or ''),
        'group_id': safe_group_id(target_id) if is_group else '',
        'user_id': '' if is_group else safe_user_id(target_id),
        'message_preview': preview_text(message, 120),
        'message_chars': len(str(message or '')),
        'message_id': _outbound_message_id(body),
        'session_id': str(ctx.get('session_id') or ''),
        'output_id': str(ctx.get('output_id') or ''),
        'inbound_message_id': str(ctx.get('inbound_message_id') or ''),
        'trace_id': str(ctx.get('trace_id') or ((ctx.get('current_turn') or {}).get('trace_id') if isinstance(ctx.get('current_turn'), dict) else '') or ''),
        'non_at_handler': str(ctx.get('non_at_handler') or ''),
        'handler_elapsed_ms': int(ctx.get('_handler_elapsed_ms') or 0),
        'elapsed_since_ingress_ms': _elapsed_since_ingress_ms(context),
        'transport': str(transport or ''),
        'outbound_elapsed_ms': outbound_elapsed_ms,
        'transport_duration_ms': transport_duration_ms,
    }
    # Compatibility is limited to the real legacy runtime. SnowLuma results must
    # never be mislabeled with a Snowluma-specific duration field.
    if str(transport or '').strip().lower() == 'snowluma':
        payload['snowluma_duration_ms'] = transport_duration_ms
    return payload


def _normalize_delivery_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return payload
    if _snowluma_sendmsg_timeout_false_negative(payload):
        payload['success'] = True
        payload['delivery_status'] = 'unknown'
        payload['delivery_status_unknown'] = True
        payload['delivery_status_reason'] = 'snowluma_sendmsg_timeout_false_negative'
        return payload
    if bool(payload.get('success')):
        payload['delivery_status'] = 'success'
        payload['delivery_status_unknown'] = False
    else:
        payload['delivery_status'] = 'failed'
        payload['delivery_status_unknown'] = False
    return payload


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
    if bool(ctx.get('suppress_quote')):
        return ''
    for value in (
        ctx.get('quote_message_id'),
        ctx.get('inbound_message_id'),
        ((ctx.get('current_turn') or {}).get('inbound_message_id') if isinstance(ctx.get('current_turn'), dict) else ''),
    ):
        msg_id = str(value or '').strip()
        if msg_id and msg_id.isdigit():
            return msg_id
    return ''


def _snowluma_expected_generation(context: dict[str, Any] | None) -> int | None:
    """Bind an inbound reply to the Snowluma account generation that received it."""
    ctx = context or {}
    value = ctx.get('snowluma_account_generation')
    if value is None:
        current_turn = ctx.get('current_turn') if isinstance(ctx.get('current_turn'), dict) else {}
        value = current_turn.get('snowluma_account_generation')
    if value is None or str(value).strip() == '':
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _prepend_quote_segment_if_needed(segments: list[dict[str, Any]], context: dict[str, Any] | None) -> list[dict[str, Any]]:
    quote_id = _quote_message_id_from_context(context)
    if not quote_id:
        return list(segments or [])
    for seg in list(segments or []):
        if isinstance(seg, dict) and str(seg.get('type') or '').strip().lower() == 'reply':
            return list(segments or [])
    return [{'type': 'reply', 'data': {'id': str(quote_id)}}] + list(segments or [])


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
        group_memory.append_group_memory(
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
    try:
        record_group_recent_context(gid, bot_user_id, role='assistant', text=clean, message_id=str(body.get('message_id') or ''))
        audit('group_recent_context_outbound_written', source=str(source or ''), group_id=safe_group_id(gid), bot_user_id=safe_user_id(bot_user_id), message_preview=preview_text(clean, 120))
    except Exception as exc:
        audit('group_recent_context_outbound_write_failed', source=str(source or ''), group_id=safe_group_id(gid), error_type=exc.__class__.__name__, message_preview=preview_text(clean, 120))


def _write_private_outbound_context(user_id: str, text: str, *, body: dict[str, Any], source: str, context: dict[str, Any] | None) -> None:
    uid = str(user_id or '').strip()
    clean = ' '.join(str(text or '').split()).strip()
    if not uid or not clean:
        return
    lowered = clean.lower()
    if any(marker.lower() in lowered for marker in PRIVATE_OUTBOUND_CONTEXT_SENSITIVE_MARKERS):
        audit('private_outbound_context_write_skipped_sensitive', source=str(source or ''), user_id=safe_user_id(uid), message_preview=preview_text(clean, 120))
        return
    message_id = _outbound_message_id(body)
    try:
        append_turn(uid, '', 'assistant', clean)
    except Exception as exc:
        audit('private_conversation_outbound_write_failed', source=str(source or ''), user_id=safe_user_id(uid), error_type=exc.__class__.__name__, message_preview=preview_text(clean, 120))
    try:
        record_user_recent_context(
            uid,
            group_id='',
            scene='private',
            role='assistant',
            text=clean,
            message_id=message_id,
            instruction_interaction=str(source or '').strip().startswith('ironblood_arsenal'),
        )
        audit('private_recent_context_outbound_written', source=str(source or ''), user_id=safe_user_id(uid), message_preview=preview_text(clean, 120), message_id=message_id)
    except Exception as exc:
        audit('private_recent_context_outbound_write_failed', source=str(source or ''), user_id=safe_user_id(uid), error_type=exc.__class__.__name__, message_preview=preview_text(clean, 120))


def build_image_segment(
    image_url_or_path: str,
    *,
    source: str = '',
    log_event: str = 'outbound_image_segment_normalized',
    encode_local: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    file_value = str(image_url_or_path or '').strip()
    payload_type = 'unknown'
    file_size = 0
    exists = False
    if file_value.startswith('http://') or file_value.startswith('https://'):
        payload_type = 'url'
    else:
        try:
            candidate = _local_media_candidate_path(file_value)
            exists = candidate.exists() and candidate.is_file()
            if exists:
                file_size = int(candidate.stat().st_size)
                if encode_local:
                    file_value, file_size = _snowluma_local_media_for_outbound(candidate, source=source)
                    payload_type = 'file_uri'
                else:
                    file_value = str(candidate)
                    payload_type = 'local_path'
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
    resolved_mentions = _resolve_mentions(context, mention_user_ids, mention_sender)
    seen_mentions = set(resolved_mentions)
    text_mentions: list[str] = []
    for uid in resolved_mentions:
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
                if is_group:
                    for uid in _append_text_with_group_at_directives(segments, value, seen_mentions):
                        if uid not in text_mentions:
                            text_mentions.append(uid)
                else:
                    segments.append({'type': 'text', 'data': {'text': value}})
                text_count += 1
    audit('outbound_sticker_reply_segments_built', source=str(source or ''), sticker_count=sticker_count, text_segment_count=text_count, segment_count=len(segments), sticker_ids=sticker_ids()[:20], affinity_level=affinity_level, text_mention_user_ids=text_mentions[:8])
    return segments


def send_group_reply(group_id: str, text: str, *, source: str = '', context: dict[str, Any] | None = None, dedupe_ttl_seconds: int = DEFAULT_TTL_SECONDS, mention_user_ids: list[str] | None = None, mention_sender: bool = False) -> dict[str, Any]:
    prepared = _prepare_text(str(text or ''), source)
    if not prepared:
        return {'success': False, 'skipped': True, 'reason': 'empty'}
    text_body, media_paths, audio_paths = _split_media_directives(prepared)
    if not audio_paths:
        text_body = _append_affinity_display(text_body, target_id=str(group_id or ''), is_group=True, context=context)
    dedupe_text_body = _dedupe_text_for_context(text_body, source, context)
    if media_paths or audio_paths:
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
        dedupe_value = _dedupe_text_for_context(_text_with_media_dedupe_value(text_body, media_paths, audio_paths), source, context)
        claimed, key = _dedupe_claim_or_suppress(str(group_id or ''), str(source or ''), dedupe_value, ttl_seconds=dedupe_ttl_seconds)
        if not claimed:
            audit('outbound_duplicate_suppressed', source=str(source or ''), group_id=safe_group_id(group_id), dedupe_key=key, message_preview=preview_text(text_body, 120), media_count=len(media_paths), audio_count=len(audio_paths))
            return _dedupe_suppressed_result(source)
        media_paths = _filter_deliverable_media_paths(media_paths, source=source, target_id=str(group_id or ''), is_group=True)
        audio_paths = _filter_deliverable_media_paths(audio_paths, source=source, target_id=str(group_id or ''), is_group=True)
        segments = []
        if text_body:
            segments.extend(
                build_reply_segments(
                    text_body,
                    source=source or 'group_media_reply_mixed',
                    context=context,
                    mention_user_ids=mention_user_ids,
                    mention_sender=mention_sender,
                    target_id=str(group_id or ''),
                    is_group=True,
                )
            )
        if media_paths and audio_paths:
            segments.extend(_ordered_media_directive_segments(prepared, media_paths, audio_paths))
        else:
            segments.extend({'type': 'image', 'data': {'file': path}} for path in media_paths)
            segments.extend({'type': 'record', 'data': {'file': path}} for path in audio_paths)
        if not segments:
            _dedupe_release_claim(str(group_id or ''), str(source or ''), dedupe_value, key, ttl_seconds=dedupe_ttl_seconds)
            return {'success': False, 'skipped': True, 'reason': 'empty_parts'}
        audit('outbound_media_directive_reply_send', source=str(source or ''), group_id=safe_group_id(group_id), media_count=len(media_paths), audio_count=len(audio_paths), segment_count=len(segments), message_preview=preview_text(text_body, 120))
        if (mention_user_ids or mention_sender) and not text_body and not audio_paths:
            prefix_segments = build_reply_segments(
                '',
                source=source or 'group_media_reply_mixed',
                context=context,
                mention_user_ids=mention_user_ids,
                mention_sender=mention_sender,
                target_id=str(group_id or ''),
                is_group=True,
            )
            segments = prefix_segments + segments
        if media_paths and audio_paths:
            part_context = {**(context or {}), 'suppress_quote': True}
            part_results: list[dict[str, Any]] = []
            for part_index, segment in enumerate(segments, start=1):
                audit(
                    'outbound_media_directive_part_send',
                    source=str(source or ''),
                    group_id=safe_group_id(group_id),
                    part_index=part_index,
                    part_count=len(segments),
                    media_type=str(segment.get('type') or ''),
                )
                part_results.append(
                    send_group_segments(
                        group_id,
                        [segment],
                        source=source or 'group_media_reply_mixed',
                        context=part_context,
                    )
                )
            result = _aggregate_sequential_media_results(part_results)
        else:
            result = send_group_segments(group_id, segments, source=source or 'group_media_reply_mixed', context=context)
        if bool(result.get('success')):
            _dedupe_mark_sent(str(group_id or ''), str(source or ''), dedupe_value, ttl_seconds=dedupe_ttl_seconds, is_group=True)
        elif bool(result.get('partial_delivery')):
            _dedupe_mark_delivery_unknown(str(group_id or ''), str(source or ''), dedupe_value, key, ttl_seconds=dedupe_ttl_seconds)
            audit('outbound_partial_media_delivery_claim_preserved', source=str(source or ''), group_id=safe_group_id(group_id), delivered_part_count=int(result.get('delivered_part_count') or 0), media_part_count=int(result.get('media_part_count') or 0))
        else:
            result = _finalize_dedupe_after_failed_send(result, str(group_id or ''), str(source or ''), dedupe_value, key, ttl_seconds=dedupe_ttl_seconds, is_group=True)
        return result
    if not reply_has_sticker_tokens(text_body):
        return send_group_text(group_id, text_body, source=source, context=context, dedupe_ttl_seconds=dedupe_ttl_seconds, mention_user_ids=mention_user_ids, mention_sender=mention_sender, strip_affinity_display=False)
    if not str(text_body or '').strip():
        return {'success': False, 'skipped': True, 'reason': 'empty'}
    claimed, key = _dedupe_claim_or_suppress(str(group_id or ''), str(source or ''), dedupe_text_body, ttl_seconds=dedupe_ttl_seconds)
    if not claimed:
        audit('outbound_duplicate_suppressed', source=str(source or ''), group_id=safe_group_id(group_id), dedupe_key=key, message_preview=preview_text(text_body, 120))
        return _dedupe_suppressed_result(source)
    segments = build_reply_segments(text_body, source=source or 'group_sticker_reply_mixed', context=context, mention_user_ids=mention_user_ids, mention_sender=mention_sender, target_id=str(group_id or ''), is_group=True)
    if not segments:
        _dedupe_release_claim(str(group_id or ''), str(source or ''), dedupe_text_body, key, ttl_seconds=dedupe_ttl_seconds)
        return {'success': False, 'skipped': True, 'reason': 'empty_parts'}
    audit('outbound_mixed_sticker_reply_send', source=str(source or ''), group_id=safe_group_id(group_id), segment_count=len(segments), message_preview=preview_text(text_body, 120))
    result = send_group_segments(group_id, segments, source=source or 'group_sticker_reply_mixed', context=context)
    if bool(result.get('success')):
        _dedupe_mark_sent(str(group_id or ''), str(source or ''), dedupe_text_body, ttl_seconds=dedupe_ttl_seconds, is_group=True)
    else:
        result = _finalize_dedupe_after_failed_send(result, str(group_id or ''), str(source or ''), dedupe_text_body, key, ttl_seconds=dedupe_ttl_seconds, is_group=True)
    return result


def _normalize_outbound_segments(segments: list[dict[str, Any]], *, source: str = '', drop_at_segments: bool = False) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for seg in list(segments or []):
        if not isinstance(seg, dict):
            continue
        st = str(seg.get('type') or '').strip().lower()
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        if st in {'image', 'record'}:
            media_input = str(data.get('file') or '')
            if media_input.startswith(('http://', 'https://', 'base64://', 'file://')):
                media_seg = {'type': st, 'data': {'file': media_input}}
            else:
                candidate = _local_media_candidate_path(media_input)
                if candidate.exists() and candidate.is_file():
                    file_value, file_size = _snowluma_local_media_for_outbound(candidate, source=source or 'outbound_segments')
                    media_seg = {'type': st, 'data': {'file': file_value}}
                    audit(
                        'outbound_media_segment_normalized',
                        source=str(source or 'outbound_segments'),
                        media_type=st,
                        media_path=preview_text(media_input, 200),
                        media_exists=True,
                        file_size=file_size,
                        media_payload_type='file_uri',
                        media_payload_preview=preview_text(file_value, 80),
                    )
                else:
                    media_seg = {'type': st, 'data': {'file': media_input}}
            normalized.append(media_seg)
        elif not (drop_at_segments and st == 'at'):
            normalized.append(seg)
    return normalized


def send_private_segments(user_id: str, segments: list[dict[str, Any]], *, source: str = '', context: dict[str, Any] | None = None) -> dict[str, Any]:
    transport_name, client = _outbound_message_transport(user_id, is_group=False, context=context)
    normalized = list(segments or []) if transport_name == 'qqbot' else _normalize_outbound_segments(segments, source=source or 'private_segments', drop_at_segments=True)
    audit('outbound_private_segments_send_attempt', source=str(source or ''), user_id=safe_user_id(user_id), message_preview='[segments]', message_chars=len(normalized))
    res = client.send_private_segments(user_id, normalized, reply_to_id=qqbot_reply_to_id(context)) if transport_name == 'qqbot' else client.send_private_segments(user_id, normalized, expected_generation=_snowluma_expected_generation(context))
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    payload = _normalize_delivery_payload(_result_payload(source, bool(res.get('ok')), body, int(res.get('status_code') or 0), str(user_id or ''), False, '[segments]', context=context, transport=transport_name, transport_duration_ms=int(res.get('duration_ms') or 0)))
    payload['transport'] = transport_name
    ok = bool(payload.get('success'))
    audit('outbound_private_segments_send_result' if ok else 'outbound_private_segments_send_failed', **payload)
    if not ok and transport_name != 'qqbot' and _private_send_requires_friend(payload):
        temp_res = _send_temporary_private_message(client, str(user_id or ''), normalized, context)
        temp_body = temp_res.get('body') if isinstance(temp_res.get('body'), dict) else {}
        temp_payload = _normalize_delivery_payload(_result_payload(source, bool(temp_res.get('ok')), temp_body, int(temp_res.get('status_code') or 0), str(user_id or ''), False, '[segments]', context=context, transport=transport_name, transport_duration_ms=int(temp_res.get('duration_ms') or 0)))
        temp_payload['transport'] = transport_name
        temp_payload['delivery_route'] = 'temporary_private'
        temp_payload['direct_private_failed_requires_friend'] = True
        temp_ok = bool(temp_payload.get('success'))
        audit('outbound_temporary_private_segments_result' if temp_ok else 'outbound_temporary_private_segments_failed', **temp_payload)
        if temp_ok:
            _write_private_outbound_context(user_id, _segments_text(normalized), body=temp_body, source=source, context=context)
            return temp_payload
        temp_payload['direct_private_failure'] = payload
        return temp_payload
    if ok:
        _write_private_outbound_context(user_id, _segments_text(normalized), body=body, source=source, context=context)
    return payload


def send_private_file(user_id: str, file_path: str | Path, *, name: str = '', source: str = '', context: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        candidate = Path(file_path).resolve()
    except Exception:
        audit('outbound_private_file_path_invalid', source=str(source or ''), user_id=safe_user_id(user_id), file_path=preview_text(str(file_path or ''), 200))
        return {'success': False, 'skipped': True, 'reason': 'invalid_file_path'}
    if not candidate.exists() or not candidate.is_file():
        audit('outbound_private_file_path_missing', source=str(source or ''), user_id=safe_user_id(user_id), file_path=preview_text(str(candidate), 200))
        return {'success': False, 'skipped': True, 'reason': 'missing_file_path'}
    upload_name = str(name or candidate.name).strip() or candidate.name
    transport_name, client = _outbound_message_transport(user_id, is_group=False, context=context)
    if transport_name == 'qqbot':
        file_ref = str(candidate)
        file_size = int(candidate.stat().st_size)
        file_payload_type = 'local_path'
    else:
        file_ref, file_size = _base64_local_media_for_outbound(candidate, source=source)
        file_payload_type = 'base64'
    audit('outbound_private_file_upload_attempt', source=str(source or ''), user_id=safe_user_id(user_id), file_name=preview_text(upload_name, 120), file_path=preview_text(str(candidate), 200), file_size=int(file_size), file_payload_type=file_payload_type, transport=transport_name)
    res = client.upload_private_file(user_id, file_ref, upload_name)
    ok = bool(res.get('ok'))
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    payload = _normalize_delivery_payload(_result_payload(source, ok, body, int(res.get('status_code') or 0), str(user_id or ''), False, '[file]', context=context, transport=transport_name, transport_duration_ms=int(res.get('duration_ms') or 0)))
    payload['transport'] = transport_name
    payload['file_path'] = str(candidate)
    payload['file_name'] = upload_name
    audit('outbound_private_file_upload_result' if ok else 'outbound_private_file_upload_failed', **payload)
    return payload


def _forward_text_nodes(title: str, text: str, *, node_max_chars: int = FORWARD_NODE_MAX_CHARS) -> list[dict[str, Any]]:
    heading = str(title or '文档').strip() or '文档'
    body = str(text or '').strip()
    if not body:
        body = '（空文档）'
    chunks: list[str] = []
    current = ''
    limit = max(200, int(node_max_chars or FORWARD_NODE_MAX_CHARS))
    for paragraph in body.splitlines():
        line = paragraph.rstrip()
        candidate = f'{current}\n{line}' if current else line
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(line) > limit:
            chunks.append(line[:limit])
            line = line[limit:]
        current = line
    if current:
        chunks.append(current)
    nodes: list[dict[str, Any]] = []
    total = len(chunks)
    for idx, chunk in enumerate(chunks, start=1):
        prefix = f'【{heading}】'
        if total > 1:
            prefix += f'\n({idx}/{total})'
        nodes.append({'type': 'node', 'data': {'name': 'Alyx', 'uin': '2267236706', 'content': f'{prefix}\n\n{chunk}'}})
    return nodes


def send_private_forward_text(user_id: str, title: str, text: str, *, source: str = '', context: dict[str, Any] | None = None) -> dict[str, Any]:
    nodes = _forward_text_nodes(title, text)
    audit('outbound_private_forward_text_attempt', source=str(source or ''), user_id=safe_user_id(user_id), title=preview_text(title, 120), node_count=len(nodes), text_chars=len(str(text or '')))
    transport_name, client = _outbound_message_transport(user_id, is_group=False, context=context)
    res = client.send_private_forward_msg(user_id, nodes)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    payload = _normalize_delivery_payload(_result_payload(source, bool(res.get('ok')), body, int(res.get('status_code') or 0), str(user_id or ''), False, '[private_forward_text]', context=context, transport=transport_name, transport_duration_ms=int(res.get('duration_ms') or 0)))
    payload['transport'] = transport_name
    ok = bool(payload.get('success'))
    payload['node_count'] = len(nodes)
    payload['title'] = str(title or '').strip()
    audit('outbound_private_forward_text_result' if ok else 'outbound_private_forward_text_failed', **payload)
    return payload


def send_private_reply(user_id: str, text: str, *, source: str = '', context: dict[str, Any] | None = None, dedupe_ttl_seconds: int = DEFAULT_TTL_SECONDS) -> dict[str, Any]:
    prepared = _prepare_text(str(text or ''), source)
    if not prepared:
        return {'success': False, 'skipped': True, 'reason': 'empty'}
    text_body, media_paths, audio_paths = _split_media_directives(prepared)
    if not audio_paths:
        text_body = _append_affinity_display(text_body, target_id=str(user_id or ''), is_group=False, context=context)
    dedupe_text_body = _dedupe_text_for_context(text_body, source, context)
    if media_paths or audio_paths:
        dedupe_value = _dedupe_text_for_context(_text_with_media_dedupe_value(text_body, media_paths, audio_paths), source, context)
        claimed, key = _dedupe_claim_or_suppress(str(user_id or ''), str(source or ''), dedupe_value, ttl_seconds=dedupe_ttl_seconds)
        if not claimed:
            audit('outbound_duplicate_suppressed', source=str(source or ''), user_id=safe_user_id(user_id), dedupe_key=key, message_preview=preview_text(text_body, 120), media_count=len(media_paths), audio_count=len(audio_paths))
            return _dedupe_suppressed_result(source)
        media_paths = _filter_deliverable_media_paths(media_paths, source=source, target_id=str(user_id or ''), is_group=False)
        audio_paths = _filter_deliverable_media_paths(audio_paths, source=source, target_id=str(user_id or ''), is_group=False)
        if not media_paths and not audio_paths and text_body:
            result = send_private_text(user_id, text_body, source=source, context=context, dedupe_ttl_seconds=dedupe_ttl_seconds, strip_affinity_display=False)
            if bool(result.get('success')):
                _dedupe_mark_sent(str(user_id or ''), str(source or ''), dedupe_value, ttl_seconds=dedupe_ttl_seconds, is_group=False)
            else:
                result = _finalize_dedupe_after_failed_send(result, str(user_id or ''), str(source or ''), dedupe_value, key, ttl_seconds=dedupe_ttl_seconds, is_group=False)
            return result
        segments = build_reply_segments(text_body, source=source or 'private_media_reply_mixed', context=context, target_id=str(user_id or ''), is_group=False) if text_body else []
        if media_paths and audio_paths:
            segments.extend(_ordered_media_directive_segments(prepared, media_paths, audio_paths))
        else:
            for path in media_paths:
                segments.append({'type': 'image', 'data': {'file': path}})
            for path in audio_paths:
                segments.append({'type': 'record', 'data': {'file': path}})
        if not segments:
            _dedupe_release_claim(str(user_id or ''), str(source or ''), dedupe_value, key, ttl_seconds=dedupe_ttl_seconds)
            return {'success': False, 'skipped': True, 'reason': 'empty_parts'}
        audit('outbound_private_media_directive_reply_send', source=str(source or ''), user_id=safe_user_id(user_id), media_count=len(media_paths), audio_count=len(audio_paths), segment_count=len(segments), message_preview=preview_text(text_body, 120))
        if media_paths and audio_paths:
            part_results: list[dict[str, Any]] = []
            for part_index, segment in enumerate(segments, start=1):
                audit(
                    'outbound_private_media_directive_part_send',
                    source=str(source or ''),
                    user_id=safe_user_id(user_id),
                    part_index=part_index,
                    part_count=len(segments),
                    media_type=str(segment.get('type') or ''),
                )
                part_results.append(
                    send_private_segments(
                        user_id,
                        [segment],
                        source=source or 'private_media_reply_mixed',
                        context=context,
                    )
                )
            result = _aggregate_sequential_media_results(part_results)
        else:
            result = send_private_segments(user_id, segments, source=source or 'private_media_reply_mixed', context=context)
        if bool(result.get('success')):
            _dedupe_mark_sent(str(user_id or ''), str(source or ''), dedupe_value, ttl_seconds=dedupe_ttl_seconds, is_group=False)
        elif bool(result.get('partial_delivery')):
            _dedupe_mark_delivery_unknown(str(user_id or ''), str(source or ''), dedupe_value, key, ttl_seconds=dedupe_ttl_seconds)
            audit('outbound_private_partial_media_delivery_claim_preserved', source=str(source or ''), user_id=safe_user_id(user_id), delivered_part_count=int(result.get('delivered_part_count') or 0), media_part_count=int(result.get('media_part_count') or 0))
        else:
            result = _finalize_dedupe_after_failed_send(result, str(user_id or ''), str(source or ''), dedupe_value, key, ttl_seconds=dedupe_ttl_seconds, is_group=False)
        return result
    if not reply_has_sticker_tokens(text_body):
        return send_private_text(user_id, text_body, source=source, context=context, dedupe_ttl_seconds=dedupe_ttl_seconds, strip_affinity_display=False)
    if not str(text_body or '').strip():
        return {'success': False, 'skipped': True, 'reason': 'empty'}
    claimed, key = _dedupe_claim_or_suppress(str(user_id or ''), str(source or ''), dedupe_text_body, ttl_seconds=dedupe_ttl_seconds)
    if not claimed:
        audit('outbound_duplicate_suppressed', source=str(source or ''), user_id=safe_user_id(user_id), dedupe_key=key, message_preview=preview_text(text_body, 120))
        return _dedupe_suppressed_result(source)
    segments = build_reply_segments(text_body, source=source or 'private_sticker_reply_mixed', context=context, target_id=str(user_id or ''), is_group=False)
    if not segments:
        _dedupe_release_claim(str(user_id or ''), str(source or ''), dedupe_text_body, key, ttl_seconds=dedupe_ttl_seconds)
        return {'success': False, 'skipped': True, 'reason': 'empty_parts'}
    audit('outbound_private_mixed_sticker_reply_send', source=str(source or ''), user_id=safe_user_id(user_id), segment_count=len(segments), message_preview=preview_text(text_body, 120))
    result = send_private_segments(user_id, segments, source=source or 'private_sticker_reply_mixed', context=context)
    if bool(result.get('success')):
        _dedupe_mark_sent(str(user_id or ''), str(source or ''), dedupe_text_body, ttl_seconds=dedupe_ttl_seconds, is_group=False)
    else:
        result = _finalize_dedupe_after_failed_send(result, str(user_id or ''), str(source or ''), dedupe_text_body, key, ttl_seconds=dedupe_ttl_seconds, is_group=False)
    return result


def send_group_text(group_id: str, text: str, *, source: str = '', context: dict[str, Any] | None = None, dedupe_ttl_seconds: int = DEFAULT_TTL_SECONDS, mention_user_ids: list[str] | None = None, mention_sender: bool = False, strip_affinity_display: bool = True) -> dict[str, Any]:
    allowed, deny_reason = group_message_access_decision(group_id)
    if not allowed:
        audit('outbound_group_message_access_denied', source=str(source or ''), group_id=safe_group_id(group_id), reason=deny_reason)
        return {'success': False, 'skipped': True, 'reason': deny_reason, 'delivery_status': 'blocked'}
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
    dedupe_prepared = _dedupe_text_for_context(prepared, source, context)
    if stripped:
        audit('outbound_plain_at_prefix_stripped', source=str(source or ''), group_id=safe_group_id(group_id), plain_at_prefix_stripped=True, text_preview=preview_text(prepared, 120))
    audit('outbound_mentions_resolved', source=str(source or ''), group_id=safe_group_id(group_id), mention_user_ids=resolved_mentions[:8], mention_sender=bool(mention_sender), text_preview=preview_text(prepared, 120))
    if not str(prepared or '').strip():
        audit('outbound_empty_skipped', source=str(source or ''), group_id=safe_group_id(group_id))
        return {'success': False, 'skipped': True, 'reason': 'empty'}
    claimed, key = _dedupe_claim_or_suppress(str(group_id or ''), str(source or ''), dedupe_prepared, ttl_seconds=dedupe_ttl_seconds)
    if not claimed:
        audit('outbound_duplicate_suppressed', source=str(source or ''), group_id=safe_group_id(group_id), dedupe_key=key, message_preview=preview_text(prepared, 120), recall_attempted=False)
        return _dedupe_suppressed_result(source)
    segments: list[dict[str, Any]] = []
    seen_mentions = set(resolved_mentions)
    for uid in resolved_mentions:
        segments.append({'type': 'at', 'data': {'qq': str(uid)}})
        segments.append({'type': 'text', 'data': {'text': ' '}})
    text_mentions: list[str] = []
    if prepared:
        text_mentions = _append_text_with_group_at_directives(segments, prepared, seen_mentions)
    use_segments = len(resolved_mentions) > 0 or len(text_mentions) > 0
    quote_id = _quote_message_id_from_context(context)
    if quote_id and not use_segments:
        use_segments = True
    elapsed_since_ingress_ms = _elapsed_since_ingress_ms(context)
    if use_segments:
        segments = _prepend_quote_segment_if_needed(segments, context)
        audit('outbound_segments_send_attempt', source=str(source or ''), group_id=safe_group_id(group_id), mention_user_ids=resolved_mentions[:8], text_mention_user_ids=text_mentions[:8], mention_sender=bool(mention_sender), text_preview=preview_text(prepared, 120), quote_message_id=quote_id, inbound_message_id=str((context or {}).get('inbound_message_id') or ''), non_at_handler=str((context or {}).get('non_at_handler') or ''), elapsed_since_ingress_ms=elapsed_since_ingress_ms, handler_elapsed_ms=int((context or {}).get('_handler_elapsed_ms') or 0))
    else:
        audit('outbound_send_attempt', source=str(source or ''), group_id=safe_group_id(group_id), message_preview=preview_text(prepared, 120), message_chars=len(prepared), inbound_message_id=str((context or {}).get('inbound_message_id') or ''), non_at_handler=str((context or {}).get('non_at_handler') or ''), elapsed_since_ingress_ms=elapsed_since_ingress_ms, handler_elapsed_ms=int((context or {}).get('_handler_elapsed_ms') or 0))
    outbound_started_at = time.time()
    transport_name, client = _outbound_message_transport(group_id, is_group=True, context=context)
    reply_to_id = qqbot_reply_to_id(context)
    if use_segments:
        res = client.send_group_segments(group_id, segments, reply_to_id=reply_to_id) if transport_name == 'qqbot' else client.send_group_segments(group_id, segments, expected_generation=_snowluma_expected_generation(context))
    else:
        res = client.send_group_msg(group_id, prepared, reply_to_id=reply_to_id) if transport_name == 'qqbot' else client.send_group_msg(group_id, prepared, expected_generation=_snowluma_expected_generation(context))
    outbound_elapsed_ms = int((time.time() - outbound_started_at) * 1000)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    status_code = int(res.get('status_code') or 0)
    payload = _normalize_delivery_payload(_result_payload(source, bool(res.get('ok')), body, status_code, str(group_id or ''), True, prepared, context=context, transport=transport_name, outbound_elapsed_ms=outbound_elapsed_ms, transport_duration_ms=int(res.get('duration_ms') or 0)))
    ok = bool(payload.get('success'))
    audit(('outbound_segments_send_result' if use_segments else 'outbound_send_result') if ok else 'outbound_send_failed', **payload)
    if ok:
        _dedupe_mark_sent(str(group_id or ''), str(source or ''), dedupe_prepared, ttl_seconds=dedupe_ttl_seconds, message_id=_outbound_message_id(body), is_group=True)
        _write_group_outbound_memory(group_id, _segments_text(segments) if use_segments else prepared, body=body, source=source, context=context)
    else:
        payload = _finalize_dedupe_after_failed_send(payload, str(group_id or ''), str(source or ''), dedupe_prepared, key, ttl_seconds=dedupe_ttl_seconds, is_group=True)
    return payload


def send_group_text_exact(
    group_id: str,
    text: str,
    *,
    idempotency_key: str,
    authorization_reason: str = '',
) -> dict[str, Any]:
    """Send one exact text message under durable caller idempotency.

    This controlled lane intentionally skips reply normalization, affinity
    manipulation, and plain-@ prefix stripping. Valid @QQ tokens still become
    native mention segments, and this module remains the sole transport owner.
    """
    source = 'qqma_group_send_tool'
    group = str(group_id or '').strip()
    key = str(idempotency_key or '').strip()
    reason = str(authorization_reason or '').strip()
    allowed, deny_reason = group_message_access_decision(group)
    if not allowed:
        result = {
            'success': False,
            'outcome': 'blocked',
            'delivery_status': 'blocked',
            'reason': str(deny_reason or 'group_not_allowed'),
            'group_id': group,
            'idempotency_key': key,
            'text_sha256': _exact_text_sha256(text) if isinstance(text, str) else '',
            'deduplicated': False,
            'retry_safe': False,
            'message_id': '',
            'transport': '',
        }
        audit('qqma_group_send_blocked', source=source, group_id=safe_group_id(group), reason=result['reason'])
        return result
    if not isinstance(text, str) or not text.strip():
        return {
            'success': False,
            'outcome': 'blocked',
            'delivery_status': 'blocked',
            'reason': 'empty_text',
            'group_id': group,
            'idempotency_key': key,
            'text_sha256': '',
            'deduplicated': False,
            'retry_safe': False,
            'message_id': '',
            'transport': '',
        }

    claim = _qqma_group_send_claim(group, text, key)
    text_sha256 = str(claim.get('text_sha256') or _exact_text_sha256(text))
    if claim.get('decision') == 'conflict':
        return {
            'success': False,
            'outcome': 'blocked',
            'delivery_status': 'blocked',
            'reason': 'idempotency_conflict',
            'group_id': group,
            'idempotency_key': key,
            'text_sha256': text_sha256,
            'deduplicated': False,
            'retry_safe': False,
            'message_id': '',
            'transport': '',
        }
    if claim.get('decision') == 'duplicate':
        previous = claim.get('result') if isinstance(claim.get('result'), dict) else {}
        previous_outcome = str(previous.get('outcome') or claim.get('status') or 'delivery_unknown')
        confirmed = previous_outcome in {'sent', 'deduplicated'} and str(previous.get('delivery_status') or '') == 'success'
        duplicate = {
            **previous,
            'success': confirmed,
            'outcome': 'deduplicated' if confirmed else previous_outcome,
            'group_id': group,
            'idempotency_key': key,
            'text_sha256': text_sha256,
            'deduplicated': True,
            'retry_safe': False,
            'reason': 'duplicate_suppressed' if confirmed else str(previous.get('reason') or 'prior_outcome_not_confirmed'),
        }
        audit(
            'qqma_group_send_deduplicated',
            source=source,
            group_id=safe_group_id(group),
            outcome=str(duplicate.get('outcome') or ''),
            delivery_status=str(duplicate.get('delivery_status') or ''),
            message_id=str(duplicate.get('message_id') or ''),
        )
        return duplicate

    segments: list[dict[str, Any]] = []
    text_mentions = _append_exact_text_with_group_at_directives(segments, text)
    use_segments = bool(text_mentions)
    context = {
        'qqma_group_send': True,
        'authorization_reason': reason[:500],
        'suppress_affinity_display': True,
        'suppress_quote': True,
    }
    audit(
        'qqma_group_send_attempt',
        source=source,
        group_id=safe_group_id(group),
        idempotency_key_hash=hashlib.sha256(key.encode('utf-8')).hexdigest()[:16],
        text_sha256=text_sha256,
        message_chars=len(text),
        mention_user_ids=text_mentions[:8],
        authorization_reason=preview_text(reason, 200),
    )
    outbound_started_at = time.time()
    transport_name, client = _outbound_message_transport(group, is_group=True, context=context)
    try:
        if use_segments:
            response = client.send_group_segments(group, segments, expected_generation=_snowluma_expected_generation(context)) if transport_name != 'qqbot' else client.send_group_segments(group, segments, reply_to_id='')
        else:
            response = client.send_group_msg(group, text, expected_generation=_snowluma_expected_generation(context)) if transport_name != 'qqbot' else client.send_group_msg(group, text, reply_to_id='')
    except Exception as exc:
        result = {
            'success': False,
            'outcome': 'delivery_unknown',
            'delivery_status': 'unknown',
            'reason': 'transport_exception',
            'group_id': group,
            'idempotency_key': key,
            'text_sha256': text_sha256,
            'deduplicated': False,
            'retry_safe': False,
            'message_id': '',
            'transport': transport_name,
            'status_code': 0,
            'retcode': None,
        }
        _qqma_group_send_finish(key, result)
        audit(
            'qqma_group_send_result',
            source=source,
            group_id=safe_group_id(group),
            outcome='delivery_unknown',
            delivery_status='unknown',
            message_id='',
            transport=transport_name,
            error_type=exc.__class__.__name__,
        )
        return result
    elapsed_ms = int((time.time() - outbound_started_at) * 1000)
    body = response.get('body') if isinstance(response.get('body'), dict) else {}
    payload = _normalize_delivery_payload(_result_payload(
        source,
        bool(response.get('ok')),
        body,
        int(response.get('status_code') or 0),
        group,
        True,
        text,
        context=context,
        transport=transport_name,
        outbound_elapsed_ms=elapsed_ms,
        transport_duration_ms=int(response.get('duration_ms') or 0),
    ))
    if transport_name != 'qqbot' and _snowluma_delivery_status_unknown(response, is_group=True):
        payload['success'] = False
        payload['delivery_status'] = 'unknown'
        payload['delivery_status_unknown'] = True
        payload['delivery_status_reason'] = 'snowluma_delivery_outcome_unknown'
    delivery_status = str(payload.get('delivery_status') or 'failed')
    if delivery_status == 'success' and bool(payload.get('success')):
        outcome = 'sent'
        confirmed_success = True
        reason_code = ''
    elif delivery_status == 'unknown' or bool(payload.get('delivery_status_unknown')):
        outcome = 'delivery_unknown'
        confirmed_success = False
        reason_code = str(payload.get('delivery_status_reason') or 'delivery_unknown')
    else:
        outcome = 'failed'
        confirmed_success = False
        reason_code = str(payload.get('error') or payload.get('wording') or payload.get('message') or 'delivery_failed')
    result = {
        'success': confirmed_success,
        'outcome': outcome,
        'delivery_status': delivery_status,
        'reason': reason_code,
        'group_id': group,
        'idempotency_key': key,
        'text_sha256': text_sha256,
        'deduplicated': False,
        'retry_safe': False,
        'message_id': str(payload.get('message_id') or ''),
        'transport': transport_name,
        'status_code': int(payload.get('status_code') or 0),
        'retcode': payload.get('retcode'),
    }
    _qqma_group_send_finish(key, result)
    audit(
        'qqma_group_send_result',
        source=source,
        group_id=safe_group_id(group),
        outcome=outcome,
        delivery_status=delivery_status,
        message_id=str(result.get('message_id') or ''),
        transport=transport_name,
    )
    if confirmed_success:
        _write_group_outbound_memory(group, text, body=body, source=source, context=context)
    return result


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
    dedupe_prepared = _dedupe_text_for_context(prepared, source, context)
    if not str(prepared or '').strip():
        audit('outbound_empty_skipped', source=str(source or ''), user_id=safe_user_id(user_id))
        return {'success': False, 'skipped': True, 'reason': 'empty'}
    claimed, key = _dedupe_claim_or_suppress(str(user_id or ''), str(source or ''), dedupe_prepared, ttl_seconds=dedupe_ttl_seconds)
    if not claimed:
        audit('outbound_duplicate_suppressed', source=str(source or ''), user_id=safe_user_id(user_id), dedupe_key=key, message_preview=preview_text(prepared, 120), recall_attempted=False)
        return _dedupe_suppressed_result(source)
    audit('outbound_send_attempt', source=str(source or ''), user_id=safe_user_id(user_id), message_preview=preview_text(prepared, 120), message_chars=len(prepared), inbound_message_id=str((context or {}).get('inbound_message_id') or ''), elapsed_since_ingress_ms=_elapsed_since_ingress_ms(context))
    outbound_started_at = time.time()
    transport_name, client = _outbound_message_transport(user_id, is_group=False, context=context)
    res = client.send_private_msg(user_id, prepared, reply_to_id=qqbot_reply_to_id(context)) if transport_name == 'qqbot' else client.send_private_msg(user_id, prepared, expected_generation=_snowluma_expected_generation(context))
    outbound_elapsed_ms = int((time.time() - outbound_started_at) * 1000)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    status_code = int(res.get('status_code') or 0)
    payload = _normalize_delivery_payload(_result_payload(source, bool(res.get('ok')), body, status_code, str(user_id or ''), False, prepared, context=context, transport=transport_name, outbound_elapsed_ms=outbound_elapsed_ms, transport_duration_ms=int(res.get('duration_ms') or 0)))
    ok = bool(payload.get('success'))
    audit('outbound_send_result' if ok else 'outbound_send_failed', **payload)
    if not ok and transport_name != 'qqbot' and _private_send_requires_friend(payload):
        temp_started_at = time.time()
        temp_res = _send_temporary_private_message(client, str(user_id or ''), prepared, context)
        temp_elapsed_ms = int((time.time() - temp_started_at) * 1000)
        temp_body = temp_res.get('body') if isinstance(temp_res.get('body'), dict) else {}
        temp_payload = _normalize_delivery_payload(_result_payload(source, bool(temp_res.get('ok')), temp_body, int(temp_res.get('status_code') or 0), str(user_id or ''), False, prepared, context=context, transport=transport_name, outbound_elapsed_ms=temp_elapsed_ms, transport_duration_ms=int(temp_res.get('duration_ms') or 0)))
        temp_payload['delivery_route'] = 'temporary_private'
        temp_payload['direct_private_failed_requires_friend'] = True
        temp_ok = bool(temp_payload.get('success'))
        audit('outbound_temporary_private_result' if temp_ok else 'outbound_temporary_private_failed', **temp_payload)
        if temp_ok:
            _dedupe_mark_sent(str(user_id or ''), str(source or ''), dedupe_prepared, ttl_seconds=dedupe_ttl_seconds, message_id=_outbound_message_id(temp_body), is_group=False)
            _write_private_outbound_context(user_id, prepared, body=temp_body, source=source, context=context)
            return temp_payload
        temp_payload['direct_private_failure'] = payload
        payload = temp_payload
    if ok:
        _dedupe_mark_sent(str(user_id or ''), str(source or ''), dedupe_prepared, ttl_seconds=dedupe_ttl_seconds, message_id=_outbound_message_id(body), is_group=False)
        _write_private_outbound_context(user_id, prepared, body=body, source=source, context=context)
    else:
        payload = _finalize_dedupe_after_failed_send(payload, str(user_id or ''), str(source or ''), dedupe_prepared, key, ttl_seconds=dedupe_ttl_seconds, is_group=False)
    return payload


def send_group_segments(group_id: str, segments: list[dict[str, Any]], *, source: str = '', context: dict[str, Any] | None = None) -> dict[str, Any]:
    allowed, deny_reason = group_message_access_decision(group_id)
    if not allowed:
        audit('outbound_group_message_access_denied', source=str(source or ''), group_id=safe_group_id(group_id), reason=deny_reason)
        return {'success': False, 'skipped': True, 'reason': deny_reason, 'delivery_status': 'blocked'}
    transport_name, client = _outbound_message_transport(group_id, is_group=True, context=context)
    segments = list(segments or []) if transport_name == 'qqbot' else _normalize_outbound_segments(segments, source=source or 'outbound_segments', drop_at_segments=False)
    has_audio = any(
        isinstance(segment, dict)
        and str(segment.get('type') or '').strip().lower() in {'record', 'voice', 'audio'}
        for segment in segments
    )
    if transport_name != 'qqbot' and not has_audio:
        segments = _prepend_quote_segment_if_needed(segments, context)
    elif has_audio and _quote_message_id_from_context(context):
        audit(
            'outbound_group_audio_quote_suppressed',
            source=str(source or ''),
            group_id=safe_group_id(group_id),
            transport=transport_name,
        )
    audit('outbound_send_attempt', source=str(source or ''), group_id=safe_group_id(group_id), message_preview='[segments]', message_chars=len(list(segments or [])), inbound_message_id=str((context or {}).get('inbound_message_id') or ''), elapsed_since_ingress_ms=_elapsed_since_ingress_ms(context))
    outbound_started_at = time.time()
    reply_to_id = '' if has_audio else qqbot_reply_to_id(context)
    res = client.send_group_segments(group_id, segments, reply_to_id=reply_to_id) if transport_name == 'qqbot' else client.send_group_segments(group_id, segments, expected_generation=_snowluma_expected_generation(context))
    outbound_elapsed_ms = int((time.time() - outbound_started_at) * 1000)
    body = res.get('body') if isinstance(res.get('body'), dict) else {}
    payload = _normalize_delivery_payload(_result_payload(source, bool(res.get('ok')), body, int(res.get('status_code') or 0), str(group_id or ''), True, '[segments]', context=context, transport=transport_name, outbound_elapsed_ms=outbound_elapsed_ms, transport_duration_ms=int(res.get('duration_ms') or 0)))
    if transport_name != 'qqbot' and _snowluma_delivery_status_unknown(res, is_group=True):
        payload['delivery_status'] = 'unknown'
        payload['delivery_status_unknown'] = True
        audit(
            'outbound_group_segments_delivery_unknown',
            source=str(source or ''),
            group_id=safe_group_id(group_id),
            status_code=int(res.get('status_code') or 0),
            error=preview_text(str(res.get('error') or ''), 120),
        )
    ok = bool(payload.get('success'))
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
    image_seg, _ = build_image_segment(
        str(image_url_or_path or ''),
        source=source or 'outbound_image',
        encode_local=False,
    )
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
    image_seg, meta = build_image_segment(
        str(image_url_or_path or ''),
        source=source or 'outbound_mixed',
        encode_local=False,
    )
    segments = [
        {'type': 'text', 'data': {'text': str(prepared).strip() + '\n'}},
        image_seg,
    ]
    audit('outbound_mixed_payload_preview', source=str(source or ''), group_id=safe_group_id(group_id), message_segment_count=2, image_payload_type=meta.get('image_payload_type', ''), image_payload_preview=meta.get('image_payload_preview', ''))
    return send_group_segments(group_id, segments, source=source or 'outbound_mixed', context=context)
