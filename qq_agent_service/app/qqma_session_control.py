from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from qqa_core import control_reservations

from qq_agent_service.app.acl import is_system_master
from qq_agent_service.app.audit_logger import audit
from qq_agent_service.app.config_service import (
    active_agent_session_key,
    available_qqma_models,
    current_qqma_primary_model,
    get_active_agent_sessions_path,
    get_openclaw_cli_path,
    set_qqma_primary_model,
    set_session_model_override,
)


SERVICE_ROOT = Path(__file__).resolve().parents[1]
QQAGENT_ROOT = SERVICE_ROOT.parent
PENDING_MODEL_SELECTION_PATH = SERVICE_ROOT / 'state' / 'qqma_slash_pending.json'
OPENCLAW_QQMA_SESSIONS_PATH = get_active_agent_sessions_path()
OPENCLAW_BIN = str(get_openclaw_cli_path())
PENDING_TTL_SECONDS = 120

SLASH_COMMANDS = frozenset({'/reset', '/new', '/models', '/status', '/stop', '/restart'})
# `/sl` was never a supported control command.  Retain an explicit silent
# tombstone so it cannot reach either the native control error path or QQMA.
DISABLED_SLASH_COMMANDS = frozenset({'/sl'})
RESET_ALIASES = {
    '重置本群上下文': 'group',
    '重置我的私聊上下文': 'private',
}


def _log(event_type: str, payload: dict[str, Any]) -> None:
    audit(str(event_type), **dict(payload))


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def build_conversation_id(group_id: str | None, user_id: str | None, lane: str = '') -> str:
    group = str(group_id or '').strip()
    user = str(user_id or '').strip()
    clean_lane = str(lane or '').strip().replace(':', '_')
    suffix = f':{clean_lane}' if clean_lane else ''
    return f'group:{group}{suffix}' if group else f'private:{user or "unknown"}{suffix}'


def _legacy_session_function(name: str):
    from qq_agent_service.app import openclaw_persistent_backend

    return getattr(openclaw_persistent_backend, name)


def _cfg() -> dict[str, Any]:
    return dict(_legacy_session_function('_cfg')())


def _probe_worker_health(worker_url: str, timeout_seconds: int = 5) -> dict[str, Any]:
    return dict(_legacy_session_function('_probe_worker_health')(worker_url, timeout_seconds=timeout_seconds))


def _session_key_for_conversation(conversation_id: str, group_id: str | None, user_id: str | None, lane: str = '') -> str:
    return str(_legacy_session_function('_session_key_for_conversation')(conversation_id, group_id, user_id, lane))


def _reset_current_conversation(conversation_id: str, group_id: str | None, user_id: str | None) -> dict[str, Any]:
    return dict(_legacy_session_function('_reset_current_conversation')(conversation_id, group_id, user_id))


def rotate_conversation_session(scene: str, user_id: str | None, group_id: str | None, lane: str = '', *, reset_reason: str) -> tuple[str, str]:
    return tuple(_legacy_session_function('rotate_conversation_session')(
        scene, user_id, group_id, lane, reset_reason=reset_reason,
    ))


def _normalized_slash_command(content: str) -> str:
    """Return the normalized first slash token, or an empty string."""
    text = str(content or '').strip()
    if not text.startswith('/'):
        return ''
    return text.partition(' ')[0].lower().split('@', 1)[0]


def _is_registered_slash_command(content: str) -> bool:
    """Recognize only native commands that must remain fail-closed."""
    return _normalized_slash_command(content) in SLASH_COMMANDS


def _is_disabled_slash_command(content: str) -> bool:
    """Recognize explicitly retired commands that must be silently consumed."""
    return _normalized_slash_command(content) in DISABLED_SLASH_COMMANDS


def is_disabled_qqma_session_control_input(content: str) -> bool:
    """Expose the native, side-effect-free disabled-command check to ingress."""
    return _is_disabled_slash_command(content)


def _available_models() -> list[str]:
    return available_qqma_models()


def _current_session_key(scene: str, user_id: str | None, group_id: str | None) -> str:
    conversation_id = build_conversation_id(group_id, user_id)
    try:
        return _session_key_for_conversation(conversation_id, group_id, user_id, '')
    except Exception:
        return active_agent_session_key('main')


def _set_session_model(session_key: str, model_id: str) -> tuple[bool, str]:
    pin_ok = set_session_model_override(session_key, model_id, source='user')
    primary_ok = set_qqma_primary_model(model_id)
    restart_reply = _restart_gateway() if primary_ok else ''
    _log('qqma_slash_model_switched', {
        'session_key': session_key,
        'model': model_id,
        'pin_ok': pin_ok,
        'primary_ok': primary_ok,
        'scope': 'qqmanageragent_default',
    })
    return bool(pin_ok and primary_ok), restart_reply


def _rotate_session(scene: str, user_id: str | None, group_id: str | None, lane: str = '') -> tuple[str, str]:
    return rotate_conversation_session(scene, user_id, group_id, lane, reset_reason='qqma_slash_new')


def _store_pending_models(conversation_id: str, models: list[str]) -> int:
    expires_at = int(time.time()) + PENDING_TTL_SECONDS
    data = _read_json(PENDING_MODEL_SELECTION_PATH)
    data[conversation_id] = {
        'models': models,
        'expires_at': expires_at,
    }
    _write_json(PENDING_MODEL_SELECTION_PATH, data)
    return expires_at


def _pop_pending_models(conversation_id: str) -> dict[str, Any] | None:
    data = _read_json(PENDING_MODEL_SELECTION_PATH)
    entry = data.pop(conversation_id, None)
    if entry is None:
        return None
    _write_json(PENDING_MODEL_SELECTION_PATH, data)
    return entry if isinstance(entry, dict) else None


def _gateway_session_model(session_key: str) -> str:
    key = str(session_key or '').strip()
    if not key:
        return ''
    try:
        proc = subprocess.run(
            [
                OPENCLAW_BIN,
                'gateway',
                'call',
                'sessions.get',
                '--params',
                json.dumps({'key': key, 'limit': 1}, separators=(',', ':')),
                '--json',
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        response = json.loads(proc.stdout or '{}')
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return ''
    if proc.returncode != 0 or not isinstance(response, dict):
        return ''
    messages = response.get('messages')
    if not isinstance(messages, list):
        return ''
    for message in reversed(messages):
        if not isinstance(message, dict) or str(message.get('role') or '') != 'assistant':
            continue
        model = str(message.get('model') or '').strip()
        provider = str(message.get('provider') or '').strip()
        if model:
            return f'{provider}/{model}' if provider else model
    return ''


def _status_reply(scene: str, user_id: str | None, group_id: str | None) -> str:
    session_key = _current_session_key(scene, user_id, group_id)
    sessions = _read_json(OPENCLAW_QQMA_SESSIONS_PATH)
    entry = sessions.get(session_key) if isinstance(sessions.get(session_key), dict) else {}
    current = current_qqma_primary_model()
    session_pin = str(entry.get('modelOverride') or entry.get('model') or '')
    realtime_model = _gateway_session_model(session_key)
    worker_url = str((_cfg() or {}).get('worker_url', 'http://127.0.0.1:18916') or 'http://127.0.0.1:18916')
    worker = _probe_worker_health(worker_url, timeout_seconds=4)
    lines = [
        f'session: {session_key}',
        f'当前QQMA默认模型: {current or "默认"}',
        f'当前会话实时模型: {realtime_model or session_pin or "无"}',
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


def _stop_current_session(scene: str, user_id: str | None, group_id: str | None) -> str:
    session_key = _current_session_key(scene, user_id, group_id)
    worker_url = str((_cfg() or {}).get('worker_url', 'http://127.0.0.1:18916') or 'http://127.0.0.1:18916').rstrip('/')
    payload = json.dumps({'session_key': session_key, 'reason': 'qqma_slash_stop'}, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        f'{worker_url}/abort',
        data=payload,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            result = json.loads(response.read().decode('utf-8') or '{}')
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        _log('qqma_slash_stop_failed', {
            'session_key': session_key,
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:200],
        })
        return '停止失败，worker 没接住。'
    aborted = bool(result.get('aborted', False))
    _log('qqma_slash_stop_completed', {
        'session_key': session_key,
        'aborted': aborted,
        'run_ids': list(result.get('run_ids') or [])[:10],
    })
    return '已停止当前会话。' if aborted else '当前没有正在运行的任务。'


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
    ok, restart_reply = _set_session_model(session_key, models[idx])
    if ok:
        suffix = 'Gateway 正在重启以应用新默认模型。' if restart_reply else '请稍后用 /restart 应用新默认模型。'
        return True, f'已将 QQMA 默认模型切换为 {models[idx]} 喵。{suffix}'
    return True, '切换模型失败，请稍后重试喵。'


def _pending_model_reservation(expires_at: int) -> dict[str, Any]:
    """Return opaque tokens consumed by the native pending selector."""
    return {
        'tokens': [str(value) for value in range(10)] + [f'{value:02d}' for value in range(100)],
        'expires_at': int(expires_at),
    }


def _reset_command_result(
    *,
    user_id: str | None,
    reset_group_id: str,
    command: str,
    success_reply: str,
) -> tuple[bool, str, str, None]:
    conversation_id = build_conversation_id(reset_group_id, user_id)
    _log('conversation_reset_requested', {'conversation_id': conversation_id, 'command': command})
    reset_state = _reset_current_conversation(conversation_id, reset_group_id, user_id)
    if not bool(reset_state.get('ok')):
        return True, '重置失败，当前会话未改动喵。', 'reset', None
    _log('conversation_reset_done', {
        'conversation_id': conversation_id,
        **reset_state,
    })
    return True, success_reply, 'reset', None


def _handle_command(*, scene: str, user_id: str | None, group_id: str | None, content: str, message_id: str = '') -> tuple[bool, str, str, dict[str, Any] | None]:
    """Return ``(handled, reply, reason, reservation)`` for the native owner path."""
    text = str(content or '').strip()
    reset_scope = RESET_ALIASES.get(text)
    if reset_scope:
        if not is_system_master(user_id):
            _log('qqma_session_control_denied', {'command': text, 'user_id': str(user_id or ''), 'group_id': str(group_id or '')})
            return True, '这个重置指令暂时只给主人开放喵。', 'master_required', None
        reset_group_id = str(group_id or '') if reset_scope == 'group' else ''
        return _reset_command_result(
            user_id=user_id,
            reset_group_id=reset_group_id,
            command=text,
            success_reply='这个上下文我先帮你清掉了喵。',
        )
    if not text.startswith('/'):
        handled, reply = _maybe_apply_pending_model(scene, user_id, group_id, text)
        return handled, reply, 'pending_model_selection' if handled else 'not_session_control', None
    if not _is_registered_slash_command(text):
        return False, '', 'not_session_control', None
    cmd = _normalized_slash_command(text)
    if not is_system_master(user_id):
        _log('qqma_slash_denied', {'command': cmd, 'user_id': str(user_id or ''), 'group_id': str(group_id or '')})
        return True, '该指令仅限主人使用喵。', 'master_required', None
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
        return _reset_command_result(
            user_id=user_id,
            reset_group_id=str(group_id or ''),
            command=cmd,
            success_reply='已重置当前会话上下文喵。',
        )
    if cmd == '/new':
        previous_key, new_key = _rotate_session(scene, user_id, group_id)
        return True, f'已轮换绑定 session：\n旧: {previous_key or "无"}\n新: {new_key}', 'new', None
    if cmd == '/models':
        models = _available_models()
        if not models:
            return True, '当前 QQMA 配置没有可用模型 allowlist。', 'models_empty', None
        expires_at = _store_pending_models(conversation_id, models)
        lines = ['当前可用模型（回复数字切换，2分钟内有效）：']
        lines.extend(f'{i + 1}. {model}' for i, model in enumerate(models))
        lines.append('请直接回复数字喵。')
        return True, '\n'.join(lines), 'models', _pending_model_reservation(expires_at)
    if cmd == '/status':
        return True, _status_reply(scene, user_id, group_id), 'status', None
    if cmd == '/stop':
        return True, _stop_current_session(scene, user_id, group_id), 'stop', None
    if cmd == '/restart':
        return True, _restart_gateway(), 'restart', None
    return False, '', 'not_session_control'



def handle_qqma_session_control(
    *,
    scene: str,
    user_id: str | None,
    group_id: str | None,
    content: str,
    message_id: str,
    transport: str,
) -> dict[str, str] | None:
    """Handle native QQMA control input before ordinary model routing.

    This is the single framework boundary for command grammar and the opaque
    pending-model reservation. It returns None only for ordinary, unreserved
    content that may proceed to QQMA.
    """
    reservation_identity = {
        'namespace': 'native.qqma_session_control',
        'transport': str(transport or ''),
        'scene': str(scene or ''),
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
    }
    legacy_reservation_identity = {
        # Reservations produced before native ownership used this namespace.
        # They can remain live for at most the generic five-minute TTL, and
        # must stay fail-closed until then rather than leaking a numeric model
        # choice to normal QQMA routing.
        **reservation_identity,
        'namespace': 'qqma_session_control',
    }
    if is_disabled_qqma_session_control_input(content):
        return {'outcome': 'suppressed', 'reason': 'disabled_command'}
    reserved_input = (
        control_reservations.matches(content, **reservation_identity)
        or control_reservations.matches(content, **legacy_reservation_identity)
    )
    try:
        handled, reply, reason, reservation = _handle_command(
            scene=str(scene or ''),
            user_id=str(user_id or ''),
            group_id=str(group_id or ''),
            content=str(content or ''),
            message_id=str(message_id or ''),
        )
    except Exception as exc:
        _log(
            'qqma_session_control_failed',
            {'error_type': exc.__class__.__name__, 'message_id': str(message_id or '')},
        )
        handled, reply, reason, reservation = False, '', '', None

    if handled and isinstance(reply, str) and reply.strip() and isinstance(reason, str) and reason:
        if reservation is not None and not control_reservations.record(reservation, **reservation_identity):
            return {'outcome': 'failed', 'error': 'session_control_unavailable'}
        if reserved_input:
            control_reservations.clear_matching(content, **reservation_identity)
            control_reservations.clear_matching(content, **legacy_reservation_identity)
        return {'outcome': 'handled', 'reply': reply, 'reason': reason}

    if handled:
        return {'outcome': 'failed', 'error': 'session_control_unavailable'}
    if reserved_input or _is_registered_slash_command(content):
        return {'outcome': 'failed', 'error': 'session_control_unavailable'}
    return None
