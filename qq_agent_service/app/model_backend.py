from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .reply_normalizer import final_outbound_text_guard, normalize_model_reply
from .config_service import load_runtime_config
from .air_task_runtime import get_air_task_runtime

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'

FALLBACK_REPLY = {
    'reply': '',
    'safety': 'ok',
    'reason': 'persistent_unavailable',
    'backend_used': 'persistent_session',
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
    return str((cfg.get('model_backend') or {}).get('mode') or 'persistent').strip().lower()


def uses_air_task_runtime() -> bool:
    return configured_backend_mode() == 'air_mcp'


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _normalize_safety(value: str) -> str:
    return 'refused' if str(value or '').strip().lower() == 'refused' else 'ok'


def _normalize_reply(reply: str, safety: str = 'ok', reason: str = '') -> dict[str, Any]:
    cleaned = final_outbound_text_guard(normalize_model_reply(reply))
    if not cleaned:
        return dict(FALLBACK_REPLY)
    return {
        'reply': cleaned,
        'safety': _normalize_safety(safety),
        'reason': str(reason or ''),
        'backend_used': 'persistent_session',
        'fallback_used': False,
    }


def _generic_api_fallback(error_type: str, error_message: str = '') -> dict[str, Any]:
    ret = dict(FALLBACK_REPLY)
    ret.update({
        'reason': 'generic_api_unavailable',
        'backend_used': 'generic_api',
        'error_type': str(error_type or 'generic_api_error'),
        'error_message': str(error_message or error_type or 'generic_api_error')[:300],
    })
    return ret


def _generic_api_request(payload: dict) -> dict[str, str]:
    if payload.get('image_tool_sources') or payload.get('attachments'):
        raise ValueError('generic_api_attachments_unsupported')
    current_text = str(payload.get('current_text') or payload.get('content') or '').strip()
    if not current_text:
        raise ValueError('generic_api_empty_message')
    context = {
        'scene': str(payload.get('scene') or ''),
        'task_type': str(payload.get('task_type') or 'chat'),
        'user_id': str(payload.get('user_id') or ''),
        'group_id': str(payload.get('group_id') or ''),
        'current_speaker': payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {},
        'quoted_context': str(payload.get('quoted_context') or '')[:2_000],
        'recent': list(payload.get('recent') or [])[-3:] if isinstance(payload.get('recent'), list) else [],
        'message': current_text,
    }
    return {
        'system_prompt': 'Reply helpfully to the QQ message. Use the supplied context, do not expose internal configuration, and keep the answer suitable for the current chat scene.',
        'user_prompt': json.dumps(context, ensure_ascii=False, default=str, separators=(',', ':'))[:16_000],
    }


def _generate_reply_via_generic_api(payload: dict, config: dict[str, Any]) -> dict[str, Any]:
    try:
        from .generic_api_provider import GenericAPIProviderError, generate_reply as generate_generic_reply

        reply = generate_generic_reply(_generic_api_request(payload), config)
        normalized = _normalize_reply(reply)
        normalized['backend_used'] = 'generic_api'
        normalized['fallback_used'] = False
        return normalized
    except Exception as exc:
        error_type = str(getattr(exc, 'code', '') or str(exc) or 'generic_api_error')[:120]
        return _generic_api_fallback(error_type)


def is_identity_or_persona_query(content: str) -> bool:
    text = str(content or '')
    keywords = ['你是谁', '你叫什么', '你是猫娘吗', 'LeonYellow是谁', 'LeonYellow 是谁', 'leonyellow是谁', '你和LeonYellow什么关系', '你和 LeonYellow 什么关系', '你和leonyellow什么关系', '你知道LeonYellow是谁吗', 'alyx是谁', 'Alyx是谁', 'Alyx 是谁', '你的主人是谁', '你主人是谁', '你的人设是什么', '你记得我吗', '你是LeonYellow的什么']
    return any(token in text for token in keywords)


def requires_web_lookup(content: str, task_type: str) -> bool:
    text = str(content or '')
    if task_type in {'knowledge_answer', 'knowledge_rewrite'}:
        return False
    if is_identity_or_persona_query(text):
        return False
    signals = ['今天', '现在', '实时', '最近', '最新', '火车', '公交', '路线', '班次', '延误', '天气', '新闻', '上映', '价格', '股票', '查一下', '搜一下', '联网']
    if any(token in text for token in signals):
        return True
    if task_type in {'technical', 'explain'}:
        return False
    return False


def needs_web_evidence(content: str) -> bool:
    return requires_web_lookup(content, 'chat')


def should_escalate_to_search(content: str, task_type: str) -> tuple[bool, str]:
    if not requires_web_lookup(content, task_type):
        return False, 'no_web_needed'
    return True, 'web_signal_detected'


def generate_reply(payload: dict, timeout_seconds: int) -> dict:
    task_type = str(payload.get('task_type', 'chat') or 'chat')
    cfg = load_config()
    mode = configured_backend_mode()
    if mode == 'air_mcp':
        delivery_context = payload.get('_air_delivery_context')
        if not isinstance(delivery_context, dict):
            return _generic_api_fallback('air_delivery_context_missing')
        try:
            submission = get_air_task_runtime().submit_model_task(payload, delivery_context)
        except Exception as exc:
            _log('air_task_submit_failed', {
                'task_type': task_type, 'error_type': exc.__class__.__name__,
                'error': str(exc)[:300],
            })
            return _generic_api_fallback('air_task_submit_failed', str(exc))
        return {
            'reply': '', 'safety': 'ok', 'reason': 'air_task_pending',
            'backend_used': 'air_mcp', 'fallback_used': False,
            'reply_suppressed': True, 'task_id': submission['task_id'],
            'session_key': submission['session_id'],
        }
    if mode == 'generic_api':
        generic_config = cfg.get('generic_api') if isinstance(cfg.get('generic_api'), dict) else {}
        return _generate_reply_via_generic_api(payload, generic_config)
    if mode != 'persistent':
        return _generic_api_fallback('unsupported_model_backend_mode')
    try:
        from .openclaw_persistent_backend import generate_reply_via_persistent_session

        reply = generate_reply_via_persistent_session(payload, timeout_seconds)
        if not isinstance(reply, dict):
            return dict(FALLBACK_REPLY)
        if bool(reply.get('reply_suppressed', False)):
            ret = dict(FALLBACK_REPLY)
            ret['reason'] = str(reply.get('reason') or 'submitted_to_qqma_session')
            for key in ['backend_used', 'fallback_used', 'profile', 'reply_raw', 'session_key', 'latest_assistant_timestamp', 'run_id', 'error_type', 'error_message', 'error_category']:
                if key in reply:
                    ret[key] = reply.get(key)
            return ret
        if isinstance(reply.get('reply'), str):
            normalized = _normalize_reply(str(reply.get('reply') or ''), str(reply.get('safety', 'ok') or 'ok'), str(reply.get('reason', '') or ''))
            for key in ['backend_used', 'fallback_used', 'tool_search_called', 'tool_fetch_called', 'urls_found', 'evidence_summary', 'profile', 'reply_raw', 'metadata', 'session_key', 'latest_assistant_timestamp', 'run_id']:
                if key in reply:
                    normalized[key] = reply.get(key)
            normalized.setdefault('backend_used', 'persistent_session')
            normalized.setdefault('fallback_used', False)
            return normalized
        return dict(FALLBACK_REPLY)
    except Exception as exc:
        error_type = str(getattr(exc, 'error_type', '') or '').strip()
        if not error_type:
            error_type = 'transport_error' if any(marker in str(exc).lower() for marker in ('connection', 'socket', 'econn', 'websocket', 'gateway')) else 'backend_error'
        error_message = str(getattr(exc, 'error_message', '') or str(exc))[:300]
        _log('llm_call_failed', {'task_type': task_type, 'backend': 'persistent', 'reason': exc.__class__.__name__, 'error_type': error_type, 'error': error_message})
        ret = dict(FALLBACK_REPLY)
        ret.update({'error_type': error_type, 'error_message': error_message})
        if error_type == 'dsh_submission_unconfirmed':
            ret['reason'] = 'dsh_submission_unconfirmed'
            ret['candidate_run_id'] = str(getattr(exc, 'candidate_run_id', '') or '')
            ret['session_key'] = str(getattr(exc, 'session_key', '') or '')
        return ret
