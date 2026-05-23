from __future__ import annotations

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, FileResponse
from pathlib import Path
import sys
import yaml
import json

BASE = Path(__file__).resolve().parents[1]
LOG_PATH = BASE / 'logs/qqagent.log'
WEEKLY_REPORTS_DIR = BASE / 'state/weekly_reports'
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from qq_agent_service.app.router import handle_message
from qq_agent_service.app.security import ensure_safe_path
from qq_agent_service.app.reply_normalizer import normalize_outbound_reply
from qq_agent_service.app.openclaw_persistent_backend import load_config as load_runtime_config, _probe_worker_health

CONFIG = yaml.safe_load((BASE / 'config/config.yaml').read_text(encoding='utf-8'))
ensure_safe_path(str(BASE))

app = FastAPI(title='QQAgent Isolated Service')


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
    mention = str(display_name or '').strip() or str(user_id or '').strip()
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
        if debug_backend:
            log_event('debug_backend_requested', {'debug_backend': debug_backend, 'message_id': str(body.get('message_id', '') or ''), 'debug_sync': debug_sync, 'debug_skip_cache': debug_skip_cache, 'debug_force_persistent_fail': debug_force_persistent_fail})
        reply, audit_events = handle_message(scene, user_id, group_id, content, str(body.get('message_id', '') or ''), debug_backend, debug_sync, debug_skip_cache, display_name=display_name, raw_text=str(body.get('raw_content', '') or ''), media=(body.get('media') if isinstance(body.get('media'), dict) else {}), message_segments=(body.get('message_segments') if isinstance(body.get('message_segments'), list) else []), timestamp=str(body.get('timestamp', '') or ''), debug_force_persistent_fail=debug_force_persistent_fail, sender_card=str(body.get('sender_card', '') or ''), nickname=str(body.get('nickname', '') or ''), sender_role=str(body.get('sender_role', '') or body.get('group_role', '') or ''))
        for event in audit_events:
            if isinstance(event, dict) and 'event_type' in event:
                log_event(event.get('event_type', 'unknown'), event.get('payload', {}))
        task_type = _guess_task_type(content)
        normalized = normalize_outbound_reply(reply)
        if bool(normalized.get('no_reply', False)):
            return JSONResponse({'reply': '', 'segments': [], 'task_type': task_type})
        final_reply = _format_group_reply(normalized.get('reply', ''), user_id, scene, display_name)
        final_reply = str(final_reply).strip()
        if not final_reply:
            return JSONResponse({'reply': '', 'segments': [], 'task_type': task_type})
        return JSONResponse({'reply': final_reply, 'segments': [final_reply], 'task_type': task_type})
    except Exception as exc:
        log_event('qqagent_handler_exception', {'exception_type': exc.__class__.__name__, 'error_preview': str(exc)[:500]})
        return JSONResponse({'reply': '这个我现在不太确定喵。'})
