from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse
from typing import Any
import json
import shutil
import imghdr

import httpx
import yaml

from qq_agent_service.skills.weekly_legion_report import _extract_images, validate_weekly_report_image

BASE = Path(__file__).resolve().parents[2]
STATE_DIR = BASE / 'qq_agent_service' / 'state' / 'image_source_tests'
LOG_PATH = BASE / 'qq_agent_service' / 'logs' / 'qqagent.log'
NAPCAT_CFG = yaml.safe_load((BASE / 'config' / 'adapters' / 'napcat.yaml').read_text(encoding='utf-8')) or {}
# test-only constant for debug skill trigger; not used by production feature gates.
TEST_GROUP_ID = '1072756612'
KEYWORDS = ('原图测试', '图片源测试', 'image source test')
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024


def _log(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _collect_image_like_segments(media: dict[str, Any], segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()

    for item in _extract_images(media, segments):
        key = json.dumps(item, ensure_ascii=False, sort_keys=True)
        if key not in seen:
            seen.add(key)
            candidates.append(item)

    for seg in segments:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get('type') or '')
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        if seg_type in {'image', 'file'} and isinstance(data, dict):
            key = json.dumps({'type': seg_type, 'data': data}, ensure_ascii=False, sort_keys=True)
            if key not in seen:
                seen.add(key)
                enriched = dict(data)
                enriched.setdefault('_segment_type', seg_type)
                candidates.append(enriched)

    files = media.get('files', []) if isinstance(media.get('files'), list) else []
    for item in files:
        if not isinstance(item, dict):
            continue
        key = json.dumps({'type': 'file', 'data': item}, ensure_ascii=False, sort_keys=True)
        if key not in seen:
            seen.add(key)
            enriched = dict(item)
            enriched.setdefault('_segment_type', 'file')
            candidates.append(enriched)

    return candidates


def _is_trigger(text: str, ctx: dict) -> bool:
    group_id = str(ctx.get('group_id', '') or '').strip()
    if group_id != TEST_GROUP_ID:
        return False
    raw_text = str(ctx.get('raw_text', '') or text or ctx.get('content', '')).strip()
    clean_text = str(text or ctx.get('content', '')).strip()
    haystack = f'{raw_text}\n{clean_text}'.lower()
    if not any(k.lower() in haystack for k in KEYWORDS):
        return False
    segments = ctx.get('message_segments', []) or []
    media = ctx.get('media') if isinstance(ctx.get('media'), dict) else {}
    candidates = _collect_image_like_segments(media, segments)
    return bool(candidates)


def _napcat_headers() -> tuple[str, dict[str, str]]:
    cfg = (NAPCAT_CFG.get('napcat', {}) if isinstance(NAPCAT_CFG, dict) else {}) or {}
    api_base = str(cfg.get('api_base', 'http://127.0.0.1:3001')).rstrip('/')
    auth = cfg.get('auth', {}) if isinstance(cfg.get('auth'), dict) else {}
    headers = {}
    if auth.get('enabled') and auth.get('token'):
        headers[str(auth.get('header_name', 'Authorization'))] = str(auth.get('token'))
    return api_base, headers


def _sanitize_segment(seg: dict[str, Any]) -> dict[str, Any]:
    url = str(seg.get('url', '') or '')
    parsed = urlparse(url) if url else None
    return {
        'segment_type': str(seg.get('_segment_type', '') or ''),
        'file': str(seg.get('file', '') or '')[:120],
        'url_present': bool(url),
        'url_domain': parsed.netloc if parsed else '',
        'file_id_present': bool(seg.get('file_id')),
        'path_present': bool(seg.get('path')),
        'file_size': str(seg.get('file_size', '') or ''),
        'sub_type': str(seg.get('sub_type', '') or seg.get('subType', '') or ''),
        'summary': str(seg.get('summary', '') or '')[:80],
        'width': str(seg.get('width', '') or ''),
        'height': str(seg.get('height', '') or ''),
    }


def _safe_ext_from_url(url: str) -> str:
    try:
        ext = Path(urlparse(url).path).suffix.lower()
    except Exception:
        ext = ''
    return ext if ext in {'.jpg', '.jpeg', '.png', '.webp'} else '.jpg'


def _probe_image(path: Path) -> dict[str, Any]:
    try:
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
            fmt = str(im.format or '').lower() or (imghdr.what(path) or '')
        return {'width': int(w), 'height': int(h), 'file_size_kb': round(path.stat().st_size / 1024, 1), 'format': fmt}
    except Exception as exc:
        return {'width': 0, 'height': 0, 'file_size_kb': round(path.stat().st_size / 1024, 1) if path.exists() else 0, 'format': '', 'error': exc.__class__.__name__}


def _download_url(url: str, out_path: Path) -> tuple[bool, str]:
    try:
        with httpx.Client(timeout=20, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            content = resp.content
            if len(content) > MAX_DOWNLOAD_BYTES:
                return False, 'file_too_large'
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(content)
        return True, ''
    except Exception as exc:
        return False, exc.__class__.__name__


def _copy_path(src: str, out_path: Path) -> tuple[bool, str]:
    try:
        p = Path(str(src or '')).resolve()
        if not p.exists() or not p.is_file():
            return False, 'path_not_found'
        out_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, out_path)
        return True, ''
    except Exception as exc:
        return False, exc.__class__.__name__


def _call_napcat(api: str, payload: dict[str, Any]) -> dict[str, Any]:
    api_base, headers = _napcat_headers()
    try:
        with httpx.Client(timeout=15) as client:
            resp = client.post(api_base + api, json=payload, headers=headers)
            data = resp.json()
        return {'http_ok': resp.status_code == 200, 'status_code': resp.status_code, 'body': data}
    except Exception as exc:
        return {'http_ok': False, 'status_code': 0, 'body': {'status': 'failed', 'message': exc.__class__.__name__}}


def _compare_ocr(path: Path) -> dict[str, Any]:
    result = validate_weekly_report_image(str(path))
    top = result.get('top_member') if isinstance(result.get('top_member'), dict) else {}
    return {
        'progress': result.get('detected_progress') or None,
        'top_member': top.get('name') or None,
        'top_member_confidence': top.get('confidence') or None,
        'ocr_quality_note': result.get('reason') or result.get('image_validation_status') or '',
    }


def try_handle(content: str, context: dict | None = None) -> dict | None:
    ctx = context or {}
    if not _is_trigger(content, ctx):
        return None

    segments = ctx.get('message_segments', []) or []
    media = ctx.get('media') if isinstance(ctx.get('media'), dict) else {}
    candidates = _collect_image_like_segments(media, segments)
    image = candidates[0] if candidates else {}
    msg_id = str(ctx.get('message_id', '') or 'unknown')
    metadata = ctx.get('metadata') if isinstance(ctx.get('metadata'), dict) else {}
    raw_message_id = str(metadata.get('raw_message_id', '') or '').strip()
    group_id = str(ctx.get('group_id', '') or '')
    user_id = str(ctx.get('user_id', '') or '')
    test_dir = STATE_DIR / msg_id
    test_dir.mkdir(parents=True, exist_ok=True)

    raw_segment = _sanitize_segment(image)
    _log('image_source_test_captured', {
        'message_id': msg_id,
        'group_id': group_id,
        'user_id': user_id,
        'raw_image_segment': raw_segment,
        'candidate_count': len(candidates),
        'payload_shape': {
            'message_segments_types': [str((seg or {}).get('type', '')) for seg in segments if isinstance(seg, dict)],
            'media_keys': sorted(list(media.keys())) if isinstance(media, dict) else [],
            'media_images_count': len(media.get('images', [])) if isinstance(media.get('images'), list) else 0,
            'media_files_count': len(media.get('files', [])) if isinstance(media.get('files'), list) else 0,
        },
    })

    results: list[dict[str, Any]] = []
    ocr_comparison: list[dict[str, Any]] = []
    segment_probe = None
    best_source = 'none'
    better_found = False

    seg_url = str(image.get('url', '') or '')
    seg_file = str(image.get('file', '') or '')
    seg_path = str(image.get('path', '') or '')

    if seg_url.startswith('http://') or seg_url.startswith('https://'):
        out = test_dir / f'segment_url{_safe_ext_from_url(seg_url)}'
        ok, err = _download_url(seg_url, out)
        info = {'source': 'segment_url', 'success': ok, 'better_than_segment_url': False, 'error': err}
        if ok:
            info.update(_probe_image(out))
            segment_probe = dict(info)
            ocr = _compare_ocr(out)
            ocr_comparison.append({'source': 'segment_url', **ocr})
        results.append(info)

    if seg_path:
        out = test_dir / f'segment_path{Path(seg_path).suffix.lower() or ".jpg"}'
        ok, err = _copy_path(seg_path, out)
        info = {'source': 'segment_path', 'success': ok, 'better_than_segment_url': False, 'error': err}
        if ok:
            info.update(_probe_image(out))
            if segment_probe and (info.get('file_size_kb', 0) > segment_probe.get('file_size_kb', 0) or info.get('width', 0) > segment_probe.get('width', 0) or info.get('height', 0) > segment_probe.get('height', 0)):
                info['better_than_segment_url'] = True
                better_found = True
                best_source = 'segment_path'
            ocr = _compare_ocr(out)
            ocr_comparison.append({'source': 'segment_path', **ocr})
        results.append(info)

    get_msg_result = None
    msg_seg = None
    if raw_message_id.isdigit():
        get_msg_result = _call_napcat('/get_msg', {'message_id': int(raw_message_id)})
        body = get_msg_result.get('body', {}) if isinstance(get_msg_result.get('body'), dict) else {}
        data = body.get('data', {}) if isinstance(body.get('data'), dict) else {}
        message_list = data.get('message', []) if isinstance(data.get('message'), list) else []
        for seg in message_list:
            if isinstance(seg, dict) and seg.get('type') == 'image':
                msg_seg = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
                break
    if msg_seg:
        msg_url = str(msg_seg.get('url', '') or '')
        if msg_url.startswith('http://') or msg_url.startswith('https://'):
            out = test_dir / f'get_msg_url{_safe_ext_from_url(msg_url)}'
            ok, err = _download_url(msg_url, out)
            info = {'source': 'get_msg_url', 'success': ok, 'better_than_segment_url': False, 'error': err}
            if ok:
                info.update(_probe_image(out))
                if segment_probe and (info.get('file_size_kb', 0) > segment_probe.get('file_size_kb', 0) or info.get('width', 0) > segment_probe.get('width', 0) or info.get('height', 0) > segment_probe.get('height', 0)):
                    info['better_than_segment_url'] = True
                    better_found = True
                    best_source = 'get_msg_url'
                ocr = _compare_ocr(out)
                ocr_comparison.append({'source': 'get_msg_url', **ocr})
            results.append(info)

    probe_file = str((msg_seg or {}).get('file') or seg_file or '')
    if probe_file:
        gi = _call_napcat('/get_image', {'file': probe_file})
        gi_data = gi.get('body', {}).get('data', {}) if isinstance(gi.get('body'), dict) and isinstance(gi.get('body').get('data'), dict) else {}
        candidate = str(gi_data.get('file') or gi_data.get('path') or gi_data.get('url') or '')
        info = {'source': 'get_image', 'success': False, 'better_than_segment_url': False, 'error': ''}
        if candidate.startswith('http://') or candidate.startswith('https://'):
            out = test_dir / f'get_image{_safe_ext_from_url(candidate)}'
            ok, err = _download_url(candidate, out)
            info['success'] = ok
            info['error'] = err
            if ok:
                info.update(_probe_image(out))
                if segment_probe and (info.get('file_size_kb', 0) > segment_probe.get('file_size_kb', 0) or info.get('width', 0) > segment_probe.get('width', 0) or info.get('height', 0) > segment_probe.get('height', 0)):
                    info['better_than_segment_url'] = True
                    better_found = True
                    best_source = 'get_image'
                ocr = _compare_ocr(out)
                ocr_comparison.append({'source': 'get_image', **ocr})
        elif candidate:
            out = test_dir / f'get_image{Path(candidate).suffix.lower() or ".jpg"}'
            ok, err = _copy_path(candidate, out)
            info['success'] = ok
            info['error'] = err
            if ok:
                info.update(_probe_image(out))
                if segment_probe and (info.get('file_size_kb', 0) > segment_probe.get('file_size_kb', 0) or info.get('width', 0) > segment_probe.get('width', 0) or info.get('height', 0) > segment_probe.get('height', 0)):
                    info['better_than_segment_url'] = True
                    better_found = True
                    best_source = 'get_image'
                ocr = _compare_ocr(out)
                ocr_comparison.append({'source': 'get_image', **ocr})
        else:
            info['error'] = str((gi.get('body', {}) or {}).get('message', '') or 'no_candidate')[:80]
        results.append(info)

        gf = _call_napcat('/get_file', {'file': probe_file})
        gf_data = gf.get('body', {}).get('data', {}) if isinstance(gf.get('body'), dict) and isinstance(gf.get('body').get('data'), dict) else {}
        candidate = str(gf_data.get('file') or gf_data.get('path') or gf_data.get('url') or '')
        info = {'source': 'get_file', 'success': False, 'better_than_segment_url': False, 'error': ''}
        if candidate.startswith('http://') or candidate.startswith('https://'):
            out = test_dir / f'get_file{_safe_ext_from_url(candidate)}'
            ok, err = _download_url(candidate, out)
            info['success'] = ok
            info['error'] = err
            if ok:
                info.update(_probe_image(out))
                if segment_probe and (info.get('file_size_kb', 0) > segment_probe.get('file_size_kb', 0) or info.get('width', 0) > segment_probe.get('width', 0) or info.get('height', 0) > segment_probe.get('height', 0)):
                    info['better_than_segment_url'] = True
                    better_found = True
                    best_source = 'get_file'
                ocr = _compare_ocr(out)
                ocr_comparison.append({'source': 'get_file', **ocr})
        elif candidate:
            out = test_dir / f'get_file{Path(candidate).suffix.lower() or ".jpg"}'
            ok, err = _copy_path(candidate, out)
            info['success'] = ok
            info['error'] = err
            if ok:
                info.update(_probe_image(out))
                if segment_probe and (info.get('file_size_kb', 0) > segment_probe.get('file_size_kb', 0) or info.get('width', 0) > segment_probe.get('width', 0) or info.get('height', 0) > segment_probe.get('height', 0)):
                    info['better_than_segment_url'] = True
                    better_found = True
                    best_source = 'get_file'
                ocr = _compare_ocr(out)
                ocr_comparison.append({'source': 'get_file', **ocr})
        else:
            info['error'] = str((gf.get('body', {}) or {}).get('message', '') or 'no_candidate')[:80]
        results.append(info)

    summary_path = test_dir / 'result.json'
    summary = {
        'message_id': msg_id,
        'raw_message_id': raw_message_id,
        'group_id': group_id,
        'user_id': user_id,
        'raw_image_segment': raw_segment,
        'payload_shapes': {
            'message_segments_types': [str((seg or {}).get('type', '')) for seg in segments if isinstance(seg, dict)],
            'media_keys': sorted(list(media.keys())) if isinstance(media, dict) else [],
            'media_images_count': len(media.get('images', [])) if isinstance(media.get('images'), list) else 0,
            'media_files_count': len(media.get('files', [])) if isinstance(media.get('files'), list) else 0,
            'candidate_count': len(candidates),
        },
        'sources_tested': results,
        'better_source_found': better_found,
        'best_source': best_source,
        'ocr_comparison': ocr_comparison,
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    _log('image_source_test_result', {
        'message_id': msg_id,
        'group_id': group_id,
        'sources_tested': results,
        'better_source_found': better_found,
        'best_source': best_source,
    })

    best = next((x for x in results if x.get('source') == best_source), None)
    tested_real_sources = [x for x in results if x.get('source') in {'segment_url', 'get_msg_url', 'get_image', 'get_file', 'download_file', 'segment_path'}]
    if better_found and best:
        reply = f"这张图能拿到更清晰来源喵：分辨率 {best.get('width', 0)}x{best.get('height', 0)}，大小 {best.get('file_size_kb', 0)}KB，后续周报会优先使用这个来源。"
    elif tested_real_sources:
        reply = '这张图目前只能拿到压缩图源喵，后续最高贡献识别可能不稳定，建议用原图或文件形式发送。'
    else:
        reply = '我没能从 NapCat 取到更高清图源喵。'
    return {'handled': True, 'reply': reply}
