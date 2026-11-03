from __future__ import annotations

from pathlib import Path
import mimetypes
import os
import re
import shutil
import time
import urllib.request
import uuid

from alyx_plugin_sdk.multimodal import IMAGE_TOOL_SOURCE_LIMIT

OPENCLAW_INBOUND_MEDIA_DIR = Path(os.getenv('OPENCLAW_MEDIA_INBOUND_DIR') or (Path.home() / '.openclaw/media/inbound')).expanduser()
MAX_INBOUND_IMAGE_BYTES = 10 * 1024 * 1024
OBSERVED_INBOUND_IMAGE_TTL_SECONDS = 24 * 60 * 60
OBSERVED_INBOUND_IMAGE_PREFIX = 'alyx-observed-'


QQ_STICKER_IMAGE_MARKER_KEYS = {
    'emoji_id',
    'emojiId',
    'emoji_package_id',
    'emojiPackageId',
    'key',
    'summary',
    'face_id',
    'faceId',
    'template_id',
    'templateId',
}
QQ_STICKER_IMAGE_SUBTYPES = {'sticker', 'emoji', 'mface', 'market_face', 'marketface', 'face'}


def _is_qq_sticker_image_data(data: dict | None) -> bool:
    if not isinstance(data, dict):
        return False
    for key in QQ_STICKER_IMAGE_MARKER_KEYS:
        if str(data.get(key, '') or '').strip():
            return True
    sub_type = str(data.get('sub_type', '') or data.get('subType', '') or data.get('subtype', '') or '').strip().lower()
    return sub_type in QQ_STICKER_IMAGE_SUBTYPES


def _is_transferable_qq_chat_image(data: dict | None, *, image_context: str = 'current_user_message') -> bool:
    if not isinstance(data, dict):
        return False
    usable_ref = bool(str(data.get('url', '') or data.get('path', '') or data.get('file', '') or '').strip())
    if image_context == 'forward_record_image' or _is_qq_sticker_image_data(data):
        return usable_ref
    return True


def has_qq_image(media: dict | None, message_segments: list[dict] | None) -> bool:
    return any(_is_transferable_qq_chat_image(item) for item in iter_image_candidates(media, message_segments))


def iter_image_candidates(media: dict | None, message_segments: list[dict] | None) -> list[dict]:
    candidates: list[dict] = []
    seen: set[str] = set()
    for item in list((media or {}).get('images', []) or []):
        if not isinstance(item, dict):
            continue
        key = str(sorted(item.items()))
        if key not in seen:
            seen.add(key)
            candidates.append(dict(item))
    for seg in message_segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'image':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        key = str(sorted(data.items()))
        if key not in seen:
            seen.add(key)
            candidates.append(dict(data))
    return candidates


def _guess_image_mime(name: str) -> str:
    mime, _ = mimetypes.guess_type(str(name or ''))
    if isinstance(mime, str) and mime.startswith('image/'):
        return mime
    return 'image/jpeg'


def _image_identity(path: Path, fallback_name: str = '') -> tuple[str, str]:
    """Return a MIME type and suffix that agree with the materialized bytes."""
    with path.open('rb') as image_file:
        header = image_file.read(16)
    if header.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg', '.jpg'
    if header.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png', '.png'
    if header.startswith((b'GIF87a', b'GIF89a')):
        return 'image/gif', '.gif'
    if header.startswith(b'RIFF') and header[8:12] == b'WEBP':
        return 'image/webp', '.webp'
    if header.startswith(b'BM'):
        return 'image/bmp', '.bmp'
    name = fallback_name or path.name
    suffix = Path(name).suffix.lower() or '.jpg'
    return _guess_image_mime(name), suffix


def _safe_inbound_image_name(message_id: str, index: int, suffix: str) -> str:
    stem = re.sub(r'[^A-Za-z0-9_.-]+', '-', str(message_id or '').strip())[:80].strip('.-')
    observed_cache = stem.startswith('observed-')
    if observed_cache:
        stem = stem[len('observed-'):].strip('.-')
    if not stem:
        stem = f'img-{uuid.uuid4().hex[:8]}'
    suffix = suffix.lower() if suffix else '.jpg'
    if suffix not in {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.heic', '.heif'}:
        suffix = '.jpg'
    prefix = OBSERVED_INBOUND_IMAGE_PREFIX if observed_cache else 'alyx-'
    return f'{prefix}{stem}---image-{index}{suffix}'


def _openclaw_inbound_image_path(message_id: str, index: int, suffix: str) -> Path:
    OPENCLAW_INBOUND_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    return OPENCLAW_INBOUND_MEDIA_DIR / _safe_inbound_image_name(message_id, index, suffix)


def _prune_observed_inbound_images(now: float | None = None) -> tuple[int, int]:
    base = OPENCLAW_INBOUND_MEDIA_DIR
    if not base.exists() or not base.is_dir():
        return 0, 0
    cutoff = float(now if now is not None else time.time()) - OBSERVED_INBOUND_IMAGE_TTL_SECONDS
    removed = 0
    removed_bytes = 0
    for path in base.glob(f'{OBSERVED_INBOUND_IMAGE_PREFIX}*'):
        try:
            if not path.is_file() or path.stat().st_mtime >= cutoff:
                continue
            size = path.stat().st_size
            path.unlink()
            removed += 1
            removed_bytes += size
        except FileNotFoundError:
            continue
        except OSError:
            continue
    return removed, removed_bytes


def _materialize_openclaw_inbound_image(source_path: Path, message_id: str, index: int) -> tuple[str, str]:
    _, suffix = _image_identity(source_path, source_path.name)
    out_path = _openclaw_inbound_image_path(message_id, index, suffix)
    if source_path.resolve() != out_path.resolve():
        shutil.copyfile(source_path, out_path)
    return str(out_path.resolve()), out_path.name


def _download_inbound_image(url: str, message_id: str, index: int) -> tuple[str, str]:
    url_name = Path(url.split('?', 1)[0]).name
    provisional_suffix = Path(url_name).suffix.lower() or '.jpg'
    out_path = _openclaw_inbound_image_path(message_id, index, provisional_suffix)
    req = urllib.request.Request(url, headers={'User-Agent': 'AlyxInteractionRuntime/1.0'})
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            with out_path.open('wb') as f:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_INBOUND_IMAGE_BYTES:
                        raise ValueError('image_too_large')
                    f.write(chunk)
        _, detected_suffix = _image_identity(out_path, url_name)
        final_path = _openclaw_inbound_image_path(message_id, index, detected_suffix)
        if final_path != out_path:
            out_path.replace(final_path)
        return str(final_path.resolve()), final_path.name
    except Exception:
        out_path.unlink(missing_ok=True)
        raise


def prepare_inbound_image_sources(media: dict | None, message_segments: list[dict] | None, message_id: str, *, image_context: str = 'current_user_message') -> tuple[list[dict], list[dict]]:
    image_sources: list[dict] = []
    audit: list[dict] = []
    if str(message_id or '').startswith('observed-'):
        removed_count, removed_bytes = _prune_observed_inbound_images()
        if removed_count:
            audit.append({'source': 'ttl_cleanup', 'name': OBSERVED_INBOUND_IMAGE_PREFIX, 'mime_type': '', 'file_id_present': False, 'note': 'observed_inbound_image_ttl_24h', 'removed_count': removed_count, 'removed_bytes': removed_bytes, 'image_context': image_context})
    for idx, item in enumerate(iter_image_candidates(media, message_segments)):
        raw_url = str(item.get('url', '') or '').strip()
        raw_path = str(item.get('path', '') or item.get('file', '') or '').strip()
        raw_file_id = str(item.get('file_id', '') or '').strip()
        chosen_path = ''
        source = ''
        note = ''
        if not _is_transferable_qq_chat_image(item, image_context=image_context):
            audit.append({
                'source': 'skipped',
                'name': Path(raw_path or raw_url).name[:120],
                'mime_type': '',
                'file_id_present': bool(raw_file_id),
                'note': 'qq_sticker_image_skipped',
                'image_context': image_context,
                'is_quoted_image': image_context == 'quoted_message',
                'is_forward_record_image': image_context == 'forward_record_image',
            })
            continue
        if raw_path:
            candidate = Path(raw_path)
            if candidate.exists() and candidate.is_file():
                chosen_path, _ = _materialize_openclaw_inbound_image(candidate, message_id, idx)
                source = 'openclaw_inbound_media'
            else:
                note = 'local_path_missing'
        if not chosen_path and raw_url.startswith(('http://', 'https://')):
            try:
                chosen_path, _ = _download_inbound_image(raw_url, message_id, idx)
                source = 'downloaded_url'
            except Exception as exc:
                note = exc.__class__.__name__ if exc.__class__.__name__ != 'ValueError' else str(exc)
        if chosen_path:
            path_obj = Path(chosen_path)
            mime_type, _ = _image_identity(path_obj, path_obj.name)
            image_sources.append({
                'type': 'qq_chat_image_path',
                'index': idx,
                'path': chosen_path,
                'name': path_obj.name,
                'mimeType': mime_type,
                'mime_type': mime_type,
                'source': source,
                'image_context': image_context,
                'is_quoted_image': image_context == 'quoted_message',
                'is_forward_record_image': image_context == 'forward_record_image',
            })
            audit.append({'source': source, 'name': path_obj.name, 'mime_type': mime_type, 'file_id_present': bool(raw_file_id), 'image_context': image_context, 'is_quoted_image': image_context == 'quoted_message', 'is_forward_record_image': image_context == 'forward_record_image'})
        else:
            audit.append({'source': source or 'unresolved', 'name': Path(raw_path or raw_url).name[:120], 'mime_type': '', 'file_id_present': bool(raw_file_id), 'note': note or ('file_id_only' if raw_file_id else 'no_usable_image_ref')})
    return image_sources[:IMAGE_TOOL_SOURCE_LIMIT], audit
