from __future__ import annotations

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, FileResponse
from pathlib import Path
import sys
import yaml
import json
from typing import Any

BASE = Path(__file__).resolve().parents[1]
LOG_PATH = BASE / 'logs/qqagent.log'
WEEKLY_REPORTS_DIR = BASE / 'state/weekly_reports'
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from qq_agent_service.app.router import handle_message
from qq_agent_service.app.security import ensure_safe_path
from qq_agent_service.app.reply_normalizer import normalize_outbound_reply
from qq_agent_service.app.outbound_service import (
    _filter_deliverable_media_paths,
    _split_media_directives,
    build_image_segment,
    build_reply_segments,
)
from qq_agent_service.app.sticker_service import has_sticker_token
from qq_agent_service.app.qq_at_mentions import has_qq_at
from qq_agent_service.app.openclaw_persistent_backend import load_config as load_runtime_config, _probe_worker_health
from qq_agent_service.app.inbound_dedupe_service import should_suppress_duplicate_inbound
from plugins.proactive import runtime as qqma_proactive_scheduler
from qq_agent_service.app import arsenal_catalog_update_recording, arsenal_catalog_update_runner
from qq_agent_service.app.qqma_recharge_action_payload import recharge_action_payload_from_request_body
from qq_agent_service.app.qqma_recharge_tool_runtime import run_recharge_tool_action
from qq_agent_service.app.qqma_session_mirror import notify_route_polling_activated
from qq_agent_service.app.qqma_source_reply_relay import forward_source_reply_event

CONFIG = yaml.safe_load((BASE / 'config/config.yaml').read_text(encoding='utf-8'))
ensure_safe_path(str(BASE))

app = FastAPI(title='QQAgent Isolated Service')


@app.on_event('startup')
async def _start_qqma_proactive_scheduler():
    qqma_proactive_scheduler.start()


@app.on_event('shutdown')
async def _stop_qqma_proactive_scheduler():
    qqma_proactive_scheduler.stop()


def _health_backend_summary() -> dict:
    cfg = load_runtime_config() or {}
    model_backend = cfg.get('model_backend', {}) if isinstance(cfg.get('model_backend'), dict) else {}
    persistent_backend = cfg.get('persistent_backend', {}) if isinstance(cfg.get('persistent_backend'), dict) else {}
    backend_mode = str(model_backend.get('mode', '') or '')
    worker_url = str(persistent_backend.get('worker_url', '') or '')
    worker_mode = str(persistent_backend.get('worker_mode', '') or '')
    persistent_enabled = bool(persistent_backend.get('enabled', False))
    worker = {
        'reachable': False,
        'status': 'not_checked',
        'gateway_client_ready': False,
        'last_error': None,
    }
    if persistent_enabled and worker_mode == 'server' and worker_url:
        try:
            probe = _probe_worker_health(worker_url, timeout_seconds=3)
            worker = {
                'reachable': bool(probe.get('reachable', False)),
                'status': str(probe.get('status', 'unknown') or 'unknown'),
                'gateway_client_ready': bool(probe.get('gateway_client_ready', False)),
                'last_error': str(probe.get('last_error', '') or '') or None,
            }
        except Exception as exc:
            worker = {
                'reachable': False,
                'status': 'unreachable',
                'gateway_client_ready': False,
                'last_error': f"{exc.__class__.__name__}: {str(exc)[:200]}",
            }
    degraded = False
    if backend_mode == 'persistent' and persistent_enabled and worker_mode == 'server':
        degraded = not bool(worker.get('reachable', False))
    return {
        'backend': {
            'mode': backend_mode,
            'persistent_enabled': persistent_enabled,
            'implementation': str(persistent_backend.get('implementation', '') or ''),
            'worker_mode': worker_mode,
            'worker_url': worker_url,
            'per_conversation_session': bool(persistent_backend.get('per_conversation_session', False)),
            'fallback_to_cli': bool(persistent_backend.get('fallback_to_cli', False)),
            'fallback_to_default_session': bool(persistent_backend.get('fallback_to_default_session', False)),
            'fallback_to_subprocess_worker': bool(persistent_backend.get('fallback_to_subprocess_worker', False)),
            'degraded': degraded,
        },
        'worker': worker,
    }


def _format_group_reply(reply: str, user_id: str, scene: str, display_name: str = '') -> str:
    text = str(reply or '').strip()
    if scene != 'group':
        return text
    if has_qq_at(text):
        return text
    mention = str(user_id or '').strip()
    if not mention:
        return text
    if text.startswith(f'@{mention} '):
        return text
    return f'@{mention} {text}'


def _guess_task_type(content: str) -> str:
    text = str(content or '')
    if any(x in text for x in ['路线', '怎么走', '公交', '地铁', '火车', '换乘', 'Bühl', 'Karlsruhe']):
        return 'route'
    if any(x in text for x in ['最近', '最新', '电影', '新闻', '上映', '查一下', '搜一下', '联网']):
        return 'search'
    if any(x in text for x in ['解释', '是什么', '什么意思', '区别', '为什么']):
        return 'explain'
    if any(x in text for x in ['分析', '建议', '怎么看']):
        return 'analysis'
    if any(x in text for x in ['你是谁', '你叫什么', '你记得我吗', '关系']):
        return 'persona'
    return 'chat'


def _bridge_reply_payload(reply: str, *, scene: str, user_id: str, display_name: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
    ctx = dict(context or {})
    ctx.setdefault('user_id', str(user_id or ''))
    ctx.setdefault('display_name', str(display_name or ''))
    raw_reply = str(reply or '').strip()
    text_body, media_paths = _split_media_directives(raw_reply)
    has_stickers = has_sticker_token(text_body)
    if not media_paths:
        if has_stickers:
            is_group = scene == 'group'
            sticker_segments = build_reply_segments(
                text_body,
                source='bridge_sticker_reply_mixed',
                context=ctx,
                mention_user_ids=[str(user_id or '').strip()] if is_group and str(user_id or '').strip() else [],
                mention_sender=False,
                target_id=str(ctx.get('group_id') or ctx.get('user_id') or ''),
                is_group=is_group,
            )
            segments = _bridge_normalize_image_segments(sticker_segments, source='bridge_sticker_reply_mixed')
            reply_text = _bridge_text_from_segments(segments)
            return {'reply': reply_text, 'segments': segments}
        final_reply = _format_group_reply(raw_reply, user_id, scene, display_name)
        final_reply = str(final_reply).strip()
        return {'reply': final_reply, 'segments': [final_reply] if final_reply else []}

    media_paths = _filter_deliverable_media_paths(
        media_paths,
        source='bridge_inbound',
        target_id=str(ctx.get('group_id') or ctx.get('user_id') or ''),
        is_group=scene == 'group',
    )
    segments: list[dict] = []
    if text_body:
        if scene == 'group':
            if str(user_id or '').strip():
                segments.append({'type': 'at', 'data': {'qq': str(user_id or '').strip()}})
                segments.append({'type': 'text', 'data': {'text': f' {text_body}'}})
            else:
                segments.append({'type': 'text', 'data': {'text': _format_group_reply(text_body, user_id, scene, display_name)}})
        else:
            segments.append({'type': 'text', 'data': {'text': text_body}})
    for path in media_paths:
        image_seg, _ = build_image_segment(
            path,
            source='bridge_inbound',
            log_event='bridge_media_segment_normalized',
        )
        segments.append(image_seg)
    reply_text = _format_group_reply(text_body, user_id, scene, display_name) if text_body else ''
    return {'reply': reply_text, 'segments': segments}


def _bridge_normalize_image_segments(segments: list[dict[str, Any]], *, source: str) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for seg in list(segments or []):
        if not isinstance(seg, dict):
            continue
        if str(seg.get('type') or '').strip().lower() != 'image':
            normalized.append(seg)
            continue
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        image_seg, _ = build_image_segment(
            str(data.get('file') or ''),
            source=source,
            log_event='bridge_sticker_segment_normalized',
        )
        normalized.append(image_seg)
    return normalized


def _bridge_text_from_segments(segments: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for seg in list(segments or []):
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get('type') or '').strip().lower()
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        if seg_type == 'at':
            qq = str(data.get('qq') or '').strip()
            if qq:
                parts.append(f'@{qq}')
        elif seg_type == 'text':
            text = str(data.get('text') or '').strip()
            if text:
                parts.append(text)
    return ' '.join(' '.join(parts).split()).strip()


def log_event(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


@app.get('/health')
async def health():
    try:
        summary = _health_backend_summary()
    except Exception as exc:
        log_event('health_summary_failed', {'exception_type': exc.__class__.__name__, 'error_preview': str(exc)[:300]})
        summary = {
            'backend': {
                'mode': str(((CONFIG.get('model_backend') or {}) if isinstance(CONFIG.get('model_backend'), dict) else {}).get('mode', '') or ''),
                'persistent_enabled': bool(((CONFIG.get('persistent_backend') or {}) if isinstance(CONFIG.get('persistent_backend'), dict) else {}).get('enabled', False)),
                'implementation': str(((CONFIG.get('persistent_backend') or {}) if isinstance(CONFIG.get('persistent_backend'), dict) else {}).get('implementation', '') or ''),
                'worker_mode': str(((CONFIG.get('persistent_backend') or {}) if isinstance(CONFIG.get('persistent_backend'), dict) else {}).get('worker_mode', '') or ''),
                'worker_url': str(((CONFIG.get('persistent_backend') or {}) if isinstance(CONFIG.get('persistent_backend'), dict) else {}).get('worker_url', '') or ''),
                'per_conversation_session': bool(((CONFIG.get('persistent_backend') or {}) if isinstance(CONFIG.get('persistent_backend'), dict) else {}).get('per_conversation_session', False)),
                'fallback_to_cli': bool(((CONFIG.get('persistent_backend') or {}) if isinstance(CONFIG.get('persistent_backend'), dict) else {}).get('fallback_to_cli', False)),
                'fallback_to_default_session': bool(((CONFIG.get('persistent_backend') or {}) if isinstance(CONFIG.get('persistent_backend'), dict) else {}).get('fallback_to_default_session', False)),
                'fallback_to_subprocess_worker': bool(((CONFIG.get('persistent_backend') or {}) if isinstance(CONFIG.get('persistent_backend'), dict) else {}).get('fallback_to_subprocess_worker', False)),
                'degraded': True,
            },
            'worker': {
                'reachable': False,
                'status': 'unreachable',
                'gateway_client_ready': False,
                'last_error': 'health_summary_failed',
            },
        }
    return {'ok': True, 'status': 'ok', 'service': 'qq_agent_service', **summary}


@app.post('/internal/qqma-recharge-action')
async def internal_qqma_recharge_action(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    action = str(body.get('action') or '').strip()
    if not action:
        raise HTTPException(status_code=400, detail='missing_action')
    payload = recharge_action_payload_from_request_body(body)
    log_event('internal_qqma_recharge_action_ingress', {
        'action': action,
        'body_keys': sorted(str(key) for key in body.keys()),
        'has_payload': isinstance(body.get('payload'), dict),
        'payload_keys': sorted(str(key) for key in (body.get('payload') or {}).keys()) if isinstance(body.get('payload'), dict) else [],
        'has_input': isinstance(body.get('input'), dict),
        'input_keys': sorted(str(key) for key in (body.get('input') or {}).keys()) if isinstance(body.get('input'), dict) else [],
        'has_arguments': isinstance(body.get('arguments'), dict),
        'arguments_keys': sorted(str(key) for key in (body.get('arguments') or {}).keys()) if isinstance(body.get('arguments'), dict) else [],
        'normalized_payload_keys': sorted(str(key) for key in payload.keys()),
    })
    try:
        result = run_recharge_tool_action(action, payload)
    except Exception as exc:
        log_event('internal_qqma_recharge_action_failed', {
            'action': action,
            'exception_type': exc.__class__.__name__,
            'error_preview': str(exc)[:300],
        })
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    return {'ok': True, 'result': result}


@app.post('/internal/qqma-source-reply-event')
async def internal_qqma_source_reply_event(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    persistent_cfg = (CONFIG.get('persistent_backend', {}) or {}) if isinstance(CONFIG, dict) else {}
    worker_url = str(persistent_cfg.get('worker_url') or 'http://127.0.0.1:18916')
    try:
        result = forward_source_reply_event(body, worker_url)
        notify_route_polling_activated()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        log_event('internal_qqma_source_reply_relay_failed', {
            'exception_type': exc.__class__.__name__,
            'error_preview': str(exc)[:300],
            'run_id': str(body.get('run_id') or body.get('runId') or '')[:200],
            'tool_call_id': str(body.get('tool_call_id') or body.get('toolCallId') or '')[:200],
        })
        raise HTTPException(status_code=502, detail='worker_source_reply_relay_failed')
    log_event('internal_qqma_source_reply_relayed', {
        'duplicate': bool(result.get('duplicate')),
        'run_id': str(body.get('run_id') or body.get('runId') or '')[:200],
        'tool_call_id': str(body.get('tool_call_id') or body.get('toolCallId') or '')[:200],
        'text_chars': len(str(body.get('text') or body.get('message') or '')),
    })
    return result


@app.post('/internal/recording-product')
async def internal_recording_product(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        payload = body if isinstance(body, dict) else {}
        reason = str(payload.get('reason') or '').strip()
        if not reason:
            raise ValueError('arsenal_catalog_action requires non-empty reason')
        payload['reason'] = reason
        result = arsenal_catalog_update_recording.record_product(payload)
        result = arsenal_catalog_update_runner.recording_product_tool_result(result)
        run_id = str(payload.get('run_id') or result.get('run_id') or '').strip()
        if run_id:
            paths = arsenal_catalog_update_runner.artifact_paths(run_id)
            arsenal_catalog_update_runner._append_command_history(
                paths,
                {'action': 'recording_product', 'agent_decision': payload, 'reason': reason},
                result,
            )
    except Exception as exc:
        log_event('internal_recording_product_failed', {
            'exception_type': exc.__class__.__name__,
            'error_preview': str(exc)[:300],
        })
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    log_event('internal_recording_product_finished', {
        'ok': bool(result.get('ok')),
        'recorded': bool(result.get('recorded')),
        'run_id': str(result.get('run_id') or ''),
        'source_category': str(result.get('source_category') or ''),
        'reason': str(result.get('reason') or ''),
    })
    return {'ok': bool(result.get('ok')), 'result': result}


@app.post('/internal/arsenal-catalog-action')
async def internal_arsenal_catalog_action(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    action = str(body.get('action') or '').strip()
    if not action:
        raise HTTPException(status_code=400, detail='missing_action')
    try:
        result = arsenal_catalog_update_runner.run_catalog_action(action, body)
    except Exception as exc:
        log_event('internal_arsenal_catalog_action_failed', {
            'action': action,
            'exception_type': exc.__class__.__name__,
            'error_preview': str(exc)[:300],
        })
        raise HTTPException(status_code=500, detail=str(exc)[:300])
    log_event('internal_arsenal_catalog_action_finished', {
        'action': action,
        'ok': bool(result.get('ok')),
        'run_id': str(result.get('run_id') or ''),
        'status': str(result.get('status') or ''),
        'terminal': bool(result.get('terminal')),
    })
    return {'ok': bool(result.get('ok')), 'result': result}


@app.post('/internal/arsenal-catalog-start')
async def internal_arsenal_catalog_start(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        result = arsenal_catalog_update_runner.start_catalog_update_from_forced_request(
            nonce=str(body.get('nonce') or ''),
            run_id=str(body.get('run_id') or ''),
            wait_launch_seconds=int(body.get('wait_launch_seconds') or 90),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    log_event('internal_arsenal_catalog_start_finished', {
        'started': bool(result.get('started')),
        'run_id': str(result.get('run_id') or ''),
        'reason': str(result.get('reason') or ''),
    })
    return {'ok': bool(result.get('started')), 'result': result}


@app.post('/internal/arsenal-catalog-resume')
async def internal_arsenal_catalog_resume(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='invalid_json')
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail='invalid_json')
    try:
        result = arsenal_catalog_update_runner.resume_catalog_session(
            str(body.get('run_id') or ''),
            timeout_seconds=int(body.get('timeout_seconds') or 12),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    log_event('internal_arsenal_catalog_resume_finished', {
        'submitted': bool(result.get('submitted')),
        'run_id': str(result.get('run_id') or ''),
        'reason': str(result.get('reason') or ''),
    })
    return {'ok': bool(result.get('submitted')), 'result': result}




@app.get('/static/weekly_reports/{file_path:path}')
async def static_weekly_report(file_path: str):
    try:
        candidate = (WEEKLY_REPORTS_DIR / str(file_path or '')).resolve()
        candidate.relative_to(WEEKLY_REPORTS_DIR.resolve())
        if not candidate.exists() or not candidate.is_file():
            raise HTTPException(status_code=404, detail='not_found')
        return FileResponse(candidate)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=403, detail='forbidden')


@app.post('/plugins/webhooks/bridge-inbound')
async def bridge_inbound(request: Request):
    try:
        body = await request.json()
        content = str(body.get('content', '')).strip()
        user_id = str(body.get('user_id', '') or '')
        group_id = str(body.get('group_id', '') or '')
        channel = str(body.get('channel', 'qq') or 'qq')
        scene = 'group' if group_id else 'private'
        display_name = str(body.get('display_name', '') or '').strip()

        debug_backend = str(body.get('debug_backend', '') or '').strip().lower()
        if debug_backend not in {'persistent', 'cli'}:
            debug_backend = ''
        debug_sync = bool(body.get('debug_sync', False))
        debug_skip_cache = bool(body.get('debug_skip_cache', False))
        debug_force_persistent_fail = bool(body.get('debug_force_persistent_fail', False)) and str(body.get('source', '') or '') == 'test'
        message_id = str(body.get('message_id', '') or '')
        if should_suppress_duplicate_inbound(scene=scene, user_id=user_id, group_id=group_id, message_id=message_id, content=content):
            return JSONResponse({'reply': '', 'segments': [], 'task_type': _guess_task_type(content), 'duplicate_suppressed': True})
        if debug_backend:
            log_event('debug_backend_requested', {'debug_backend': debug_backend, 'message_id': message_id, 'debug_sync': debug_sync, 'debug_skip_cache': debug_skip_cache, 'debug_force_persistent_fail': debug_force_persistent_fail})
        reply, audit_events = handle_message(scene, user_id, group_id, content, message_id, debug_backend, debug_sync, debug_skip_cache, display_name=display_name, raw_text=str(body.get('raw_content', '') or ''), media=(body.get('media') if isinstance(body.get('media'), dict) else {}), message_segments=(body.get('message_segments') if isinstance(body.get('message_segments'), list) else []), timestamp=str(body.get('timestamp', '') or ''), debug_force_persistent_fail=debug_force_persistent_fail, sender_card=str(body.get('sender_card', '') or ''), nickname=str(body.get('nickname', '') or ''), sender_role=str(body.get('sender_role', '') or body.get('group_role', '') or ''), ingress_started_at=float(body.get('_ingress_started_at') or 0.0))
        for event in audit_events:
            if isinstance(event, dict) and 'event_type' in event:
                log_event(event.get('event_type', 'unknown'), event.get('payload', {}))
        task_type = _guess_task_type(content)
        normalized = normalize_outbound_reply(reply)
        if bool(normalized.get('no_reply', False)):
            return JSONResponse({'reply': '', 'segments': [], 'task_type': task_type})
        bridge_payload = _bridge_reply_payload(
            str(normalized.get('reply', '') or ''),
            scene=scene,
            user_id=user_id,
            display_name=display_name,
            context={
                'user_id': user_id,
                'group_id': group_id,
                'display_name': display_name,
                'sender_card': str(body.get('sender_card', '') or ''),
                'nickname': str(body.get('nickname', '') or ''),
                'inbound_message_id': message_id,
            },
        )
        if not bridge_payload.get('reply') and not bridge_payload.get('segments'):
            return JSONResponse({'reply': '', 'segments': [], 'task_type': task_type})
        return JSONResponse({'reply': bridge_payload.get('reply', ''), 'segments': bridge_payload.get('segments', []), 'task_type': task_type})
    except Exception as exc:
        log_event('qqagent_handler_exception', {'exception_type': exc.__class__.__name__, 'error_preview': str(exc)[:500]})
        return JSONResponse({'reply': '这个我现在不太确定喵。'})
