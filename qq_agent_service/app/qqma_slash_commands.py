from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from qq_agent_service.app.acl import is_system_master
from qq_agent_service.app.openclaw_persistent_backend import (
    OPENCLAW_QQMA_SESSIONS_PATH,
    SESSION_MAP_PATH,
    _cfg,
    _log,
    _probe_worker_health,
    _read_json,
    _reset_local_conversation,
    _session_key_for_conversation,
    _write_json,
    build_conversation_id,
)
from qq_agent_service.app.qqma_session_routes import session_key_for_route, upsert_route

SERVICE_ROOT = Path(__file__).resolve().parents[1]
PENDING_MODEL_SELECTION_PATH = SERVICE_ROOT / 'state' / 'qqma_slash_pending.json'
OPENCLAW_CONFIG_PATH = Path('/home/leon/.openclaw/openclaw.json')
OPENCLAW_BIN = '/home/leon/.npm-global/bin/openclaw'
PENDING_TTL_SECONDS = 120

SLASH_COMMANDS = {'/reset', '/new', '/models', '/status', '/restart'}

DEFAULT_MODELS = [
    'openai/gpt-5.5',
    'openai/gpt-5.4',
    'openai/gpt-5.4-mini',
    'openai/gpt-5.3-codex-spark',
]


def _available_models() -> list[str]:
    """Primary + fallbacks + models-map keys of the qqmanageragent agent config."""
    result: list[str] = []
    try:
        cfg = json.loads(OPENCLAW_CONFIG_PATH.read_text(encoding='utf-8'))
    except Exception:
        cfg = {}
    for agent in (cfg.get('agents', {}) or {}).get('list', []) or []:
        if not isinstance(agent, dict) or str(agent.get('id') or '') != 'qqmanageragent':
            continue
        model = agent.get('model') if isinstance(agent.get('model'), dict) else {}
        primary = str(model.get('primary') or '').strip()
        fallbacks = [str(x) for x in (model.get('fallbacks') or []) if str(x or '').strip()]
        models_map = agent.get('models') if isinstance(agent.get('models'), dict) else {}
        keys = [str(x) for x in models_map.keys() if str(x or '').strip()]
        for mid in [primary, *fallbacks, *keys]:
            if mid and mid not in result:
                result.append(mid)
        break
    return result or list(DEFAULT_MODELS)


def _current_session_key(scene: str, user_id: str | None, group_id: str | None) -> str:
    conversation_id = build_conversation_id(group_id, user_id)
    try:
        return _session_key_for_conversation(conversation_id, group_id, user_id, '')
    except Exception:
        return str((_cfg() or {}).get('default_session_key') or 'agent:qqmanageragent:main')


def _set_session_model(session_key: str, model_id: str) -> bool:
    provider, _, model = str(model_id or '').partition('/')
    if not model:
        provider, model = 'openai', str(model_id or '').strip()
    if not model:
        return False
    sessions = _read_json(OPENCLAW_QQMA_SESSIONS_PATH)
    entry = sessions.get(session_key) if isinstance(sessions.get(session_key), dict) else {'label': session_key}
    entry = dict(entry)
    entry['label'] = str(entry.get('label') or session_key)
    entry['model'] = model
    entry['modelProvider'] = provider
    entry['modelOverride'] = model
    entry['providerOverride'] = provider
    entry['modelOverrideSource'] = 'user'
    entry['updatedAt'] = int(time.time() * 1000)
    sessions[session_key] = entry
    OPENCLAW_QQMA_SESSIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OPENCLAW_QQMA_SESSIONS_PATH.with_suffix(OPENCLAW_QQMA_SESSIONS_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps(sessions, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(OPENCLAW_QQMA_SESSIONS_PATH)
    _log('qqma_slash_model_switched', {'session_key': session_key, 'provider': provider, 'model': model})
    return True


def _rotate_session(scene: str, user_id: str | None, group_id: str | None, lane: str = '') -> tuple[str, str]:
    conversation_id = build_conversation_id(group_id, user_id, lane)
    data = _read_json(SESSION_MAP_PATH)
    previous = data.get(conversation_id) if isinstance(data.get(conversation_id), dict) else {}
    previous_key = str(previous.get('session_key') or '')
    reset_generation = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + f'-{int(time.time() * 1000) % 1000000:06d}'
    new_key = session_key_for_route(conversation_id, reset_generation)
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    data[conversation_id] = {
        'session_key': new_key,
        'scope': 'group' if str(group_id or '').strip() else 'private',
        'group_id': str(group_id or ''),
        'user_id': '' if str(group_id or '').strip() else str(user_id or ''),
        'created_at': str(previous.get('created_at') or now),
        'updated_at': now,
        'reset_generation': reset_generation,
        'previous_session_key': previous_key,
        'reset_at': now,
        'reset_reason': 'qqma_slash_new',
    }
    _write_json(SESSION_MAP_PATH, data)
    upsert_route(scene=scene, group_id=group_id, user_id=user_id, session_id=new_key, lane=lane)
    _log('qqma_slash_session_rotated', {
        'conversation_id': conversation_id,
        'previous_session_key': previous_key,
        'session_key': new_key,
        'lane': str(lane or ''),
    })
    return previous_key, new_key


def _store_pending_models(conversation_id: str, models: list[str]) -> None:
    data = _read_json(PENDING_MODEL_SELECTION_PATH)
    data[conversation_id] = {
        'models': models,
        'expires_at': int(time.time()) + PENDING_TTL_SECONDS,
    }
    _write_json(PENDING_MODEL_SELECTION_PATH, data)


def _pop_pending_models(conversation_id: str) -> dict[str, Any] | None:
    data = _read_json(PENDING_MODEL_SELECTION_PATH)
    entry = data.pop(conversation_id, None)
    if entry is None:
        return None
    _write_json(PENDING_MODEL_SELECTION_PATH, data)
    return entry if isinstance(entry, dict) else None


def _status_reply(scene: str, user_id: str | None, group_id: str | None) -> str:
    session_key = _current_session_key(scene, user_id, group_id)
    sessions = _read_json(OPENCLAW_QQMA_SESSIONS_PATH)
    entry = sessions.get(session_key) if isinstance(sessions.get(session_key), dict) else {}
    current = str(entry.get('modelOverride') or entry.get('model') or '')
    worker_url = str((_cfg() or {}).get('worker_url', 'http://127.0.0.1:18916') or 'http://127.0.0.1:18916')
    worker = _probe_worker_health(worker_url, timeout_seconds=4)
    lines = [
        f'session: {session_key}',
        f'当前模型: {current or "默认"}',
        f'可用模型: {", ".join(_available_models())}',
        f'worker: {worker.get("status") or "unknown"}',
        f'gateway_client_ready: {bool(worker.get("gateway_client_ready", False))}',
    ]
    if worker.get('last_error'):
        lines.append(f'worker_error: {str(worker.get("last_error"))[:200]}')
    return '\n'.join(lines)


def _restart_gateway() -> str:
    try:
        subprocess.Popen(
            [OPENCLAW_BIN, 'gateway', 'restart'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _log('qqma_slash_gateway_restart_triggered', {})
        return '已触发 Gateway 重启喵。'
    except Exception as exc:
        _log('qqma_slash_gateway_restart_failed', {'error_type': exc.__class__.__name__, 'error': str(exc)[:200]})
        return f'触发 Gateway 重启失败：{exc.__class__.__name__}: {str(exc)[:160]}'


def _maybe_apply_pending_model(scene: str, user_id: str | None, group_id: str | None, text: str) -> tuple[bool, str]:
    if not is_system_master(user_id):
        return False, ''
    if not re.fullmatch(r'\d{1,2}', str(text or '').strip()):
        return False, ''
    conversation_id = build_conversation_id(group_id, user_id)
    pending = _pop_pending_models(conversation_id)
    if not pending:
        return False, ''
    models = [str(x) for x in (pending.get('models') or []) if str(x or '').strip()]
    idx = int(text.strip()) - 1
    if idx < 0 or idx >= len(models):
        return True, '数字超出范围，请重新发送 /models 查看可用模型喵。'
    session_key = _current_session_key(scene, user_id, group_id)
    if _set_session_model(session_key, models[idx]):
        return True, f'已将当前会话模型切换为 {models[idx]} 喵。'
    return True, '切换模型失败，请稍后重试喵。'


def maybe_handle_slash_command(*, scene: str, user_id: str | None, group_id: str | None, content: str, message_id: str = '') -> tuple[bool, str]:
    text = str(content or '').strip()
    if not text.startswith('/'):
        return _maybe_apply_pending_model(scene, user_id, group_id, text)
    cmd, _, _rest = text.partition(' ')
    cmd = cmd.lower()
    if cmd not in SLASH_COMMANDS:
        return False, ''
    if not is_system_master(user_id):
        _log('qqma_slash_denied', {'command': cmd, 'user_id': str(user_id or ''), 'group_id': str(group_id or '')})
        return True, '该指令仅限主人使用喵。'
    conversation_id = build_conversation_id(group_id, user_id)
    _log('qqma_slash_command', {
        'command': cmd,
        'scene': str(scene or ''),
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
        'conversation_id': conversation_id,
        'message_id': str(message_id or ''),
    })
    if cmd == '/reset':
        _reset_local_conversation(conversation_id)
        return True, '已重置当前会话上下文喵。'
    if cmd == '/new':
        previous_key, new_key = _rotate_session(scene, user_id, group_id)
        return True, f'已轮换绑定 session：\n旧: {previous_key or "无"}\n新: {new_key}'
    if cmd == '/models':
        models = _available_models()
        _store_pending_models(conversation_id, models)
        lines = ['当前可用模型（回复数字切换，2分钟内有效）：']
        lines.extend(f'{i + 1}. {model}' for i, model in enumerate(models))
        lines.append('请直接回复数字喵。')
        return True, '\n'.join(lines)
    if cmd == '/status':
        return True, _status_reply(scene, user_id, group_id)
    if cmd == '/restart':
        return True, _restart_gateway()
    return False, ''
