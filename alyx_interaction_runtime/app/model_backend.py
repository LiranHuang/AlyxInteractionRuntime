from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .config_service import get_service_log_root, load_runtime_config
from .air_task_runtime import get_air_task_runtime

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = get_service_log_root() / 'alyx.log'

AIR_FAILURE_REPLY = {
    'reply': '',
    'safety': 'ok',
    'reason': 'air_mcp_unavailable',
    'backend_used': 'air_mcp',
    'fallback_used': False,
    'reply_suppressed': True,
}


def load_config() -> dict:
    return load_runtime_config()


def configured_backend_mode() -> str:
    override = os.environ.get('ALYX_MODEL_BACKEND_MODE', '').strip().lower()
    if override:
        return override
    cfg = load_config()
    return str((cfg.get('model_backend') or {}).get('mode') or 'air_mcp').strip().lower()


def uses_air_task_runtime() -> bool:
    return configured_backend_mode() == 'air_mcp'


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _air_failure(error_type: str, error_message: str = '') -> dict[str, Any]:
    result = dict(AIR_FAILURE_REPLY)
    result.update({
        'reason': str(error_type or 'air_mcp_unavailable'),
        'error_type': str(error_type or 'air_mcp_unavailable'),
        'error_message': str(error_message or error_type or 'air_mcp_unavailable')[:300],
    })
    return result


def generate_reply(payload: dict, timeout_seconds: int) -> dict:
    del timeout_seconds
    task_type = str(payload.get('task_type', 'chat') or 'chat')
    mode = configured_backend_mode()
    if mode != 'air_mcp':
        _log('model_backend_rejected', {'task_type': task_type, 'mode': mode, 'required': 'air_mcp'})
        return _air_failure('air_mcp_required')
    delivery_context = payload.get('_air_delivery_context')
    if not isinstance(delivery_context, dict):
        return _air_failure('air_delivery_context_missing')
    try:
        admission_id = str(payload.get('_air_admission_id') or '').strip()
        if admission_id:
            submission = get_air_task_runtime().submit_model_task(payload, delivery_context, admission_id=admission_id)
        else:
            submission = get_air_task_runtime().submit_model_task(payload, delivery_context)
    except Exception as exc:
        _log('air_task_submit_failed', {
            'task_type': task_type, 'error_type': exc.__class__.__name__,
            'error': str(exc)[:300],
        })
        return _air_failure('air_task_submit_failed', str(exc))
    return {
        'reply': '', 'safety': 'ok', 'reason': 'air_task_pending',
        'backend_used': 'air_mcp', 'fallback_used': False,
        'reply_suppressed': True, 'task_id': submission['task_id'],
        'session_key': submission['session_id'],
    }
