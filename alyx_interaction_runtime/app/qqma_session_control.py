from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from alyx_plugin_runtime import control_reservations

from alyx_interaction_runtime.app.acl import is_system_master
from alyx_interaction_runtime.app.audit_logger import audit
from alyx_interaction_runtime.app.config_service import (
    available_qqma_models,
    current_qqma_primary_model,
    get_state_root,
)
from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime
from alyx_interaction_runtime.app.snowluma_account_runtime import active_snowluma_account_id


PENDING_MODEL_SELECTION_PATH = get_state_root() / 'qqma_slash_pending.json'
PENDING_TTL_SECONDS = 120

SLASH_COMMANDS = frozenset({'/reset', '/new', '/models', '/status', '/stop', '/restart'})
# `/sl` was never a supported control command.  Retain an explicit silent
# tombstone so it cannot reach either the native control error path or QQMA.
DISABLED_SLASH_COMMANDS = frozenset({'/sl'})
RESET_ALIASES = {
    '重置本群上下文': 'group',
    '重置我的私聊上下文': 'private',
}
STATUS_ALIASES = frozenset({'查看系统状态'})
NATIVE_UNREAD_REPLIES = {
    '/status': '系统状态：动态信息 [redacted]',
    '/new': '已轮换会话：旧 [redacted]，新 [redacted]',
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


def _active_account_id() -> str:
    account_id = str(active_snowluma_account_id() or '').strip()
    if not account_id:
        raise RuntimeError('AIR account identity is not ready')
    return account_id


def _reset_current_conversation(conversation_id: str, group_id: str | None, user_id: str | None) -> dict[str, Any]:
    del group_id, user_id
    state = get_air_task_runtime().reset_conversation(_active_account_id(), conversation_id)
    return {'ok': True, **state}


def rotate_conversation_session(scene: str, user_id: str | None, group_id: str | None, lane: str = '', *, reset_reason: str) -> tuple[str, str]:
    del scene, reset_reason
    conversation_id = build_conversation_id(group_id, user_id, lane)
    state = get_air_task_runtime().rotate_conversation(_active_account_id(), conversation_id)
    return str(state.get('previous_session_id') or ''), str(state['session_id'])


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


def _set_session_model(conversation_id: str, model_id: str) -> tuple[bool, str]:
    state = get_air_task_runtime().set_conversation_model(
        _active_account_id(), conversation_id, model_id,
    )
    _log('qqma_slash_model_switched', {
        'session_key': str(state['session_id']),
        'model': model_id,
        'scope': 'air_conversation',
    })
    return True, ''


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


def _status_reply(scene: str, user_id: str | None, group_id: str | None) -> str:
    del scene
    conversation_id = build_conversation_id(group_id, user_id)
    status = get_air_task_runtime().conversation_status(_active_account_id(), conversation_id)
    current = str(status.get('model_override') or current_qqma_primary_model() or '默认')
    lines = [
        f'session: {status["session_id"]}',
        f'会话代次: {status["generation"]}',
        f'上下文重置次数: {status["reset_revision"]}',
        f'当前会话模型: {current}',
        f'可用模型: {", ".join(_available_models())}',
        f'适配器: {status.get("adapter_id") or "未绑定"}',
        f'后端会话: {status.get("backend_session_id") or "未绑定"}',
        f'运行中任务: {status.get("active_tasks", 0)}',
    ]
    return '\n'.join(lines)


def _restart_adapter_notice() -> str:
    _log('air_external_adapter_restart_not_owned', {})
    return 'AIR 不直接重启外部模型适配器喵。'


def _stop_current_session(scene: str, user_id: str | None, group_id: str | None) -> str:
    del scene
    conversation_id = build_conversation_id(group_id, user_id)
    result = get_air_task_runtime().stop_conversation(_active_account_id(), conversation_id)
    aborted = int(result.get('cancelled_tasks') or 0) > 0
    _log('qqma_slash_stop_completed', {
        'session_key': str(result['session_id']),
        'aborted': aborted,
        'cancelled_tasks': int(result.get('cancelled_tasks') or 0),
    })
    return '已停止当前会话。' if aborted else '当前没有正在运行的任务。'


def _maybe_apply_pending_model(scene: str, user_id: str | None, group_id: str | None, text: str) -> tuple[bool, str]:
    del scene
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
    conversation_id = build_conversation_id(group_id, user_id)
    ok, restart_reply = _set_session_model(conversation_id, models[idx])
    if ok:
        suffix = restart_reply or '下一条消息起生效。'
        return True, f'已将当前 AIR 会话模型切换为 {models[idx]} 喵。{suffix}'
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
    if text in STATUS_ALIASES:
        if not is_system_master(user_id):
            _log('qqma_session_control_denied', {'command': text, 'user_id': str(user_id or ''), 'group_id': str(group_id or '')})
            return True, '该指令仅限主人使用喵。', 'master_required', None
        return True, _status_reply(scene, user_id, group_id), 'status', None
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
        return True, _restart_adapter_notice(), 'restart', None
    return False, '', 'not_session_control'



def handle_qqma_session_control(
    *,
    scene: str,
    user_id: str | None,
    group_id: str | None,
    content: str,
    message_id: str,
    transport: str,
) -> dict[str, Any] | None:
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
        result = {'outcome': 'handled', 'reply': reply, 'reason': reason}
        # Only exact native commands receive a source-generated, fixed projection.
        # In particular, the command parser accepts arguments and @ suffixes, but
        # those inputs are never safe to project. No reply text is parsed here.
        if content in NATIVE_UNREAD_REPLIES and reason == content[1:]:
            result['unread_projection'] = {'command': content, 'reply': NATIVE_UNREAD_REPLIES[content]}
        return result

    if handled:
        return {'outcome': 'failed', 'error': 'session_control_unavailable'}
    if reserved_input or _is_registered_slash_command(content):
        return {'outcome': 'failed', 'error': 'session_control_unavailable'}
    return None
