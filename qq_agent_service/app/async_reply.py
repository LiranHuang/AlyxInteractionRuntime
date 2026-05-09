from __future__ import annotations

import json
import threading
import time
from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path
from collections import defaultdict

import httpx
import yaml

from qq_agent_service.app.manager_core import classify_task_type, generate_reply as generate_inprocess_reply, get_fast_path_reply, is_greeting, is_persona_question, _normalize_command_text
from qq_agent_service.app.output_filter import prepare_reply
from qq_agent_service.app.state import append_turn, conversation_key, get_recent

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'
CONFIG_PATH = SERVICE_ROOT / 'config/config.yaml'
_LOCK = threading.Lock()
_RUNNING: dict[str, int] = defaultdict(int)
_FUTURES: dict[str, Future] = {}


def load_config() -> dict:
    return yaml.safe_load(CONFIG_PATH.read_text(encoding='utf-8')) or {}


def _log(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _sanitize_reply(text: str, task_type: str = 'chat', content: str = '', scene: str = 'private') -> dict:
    return prepare_reply(text, task_type=task_type, content=content, scene=scene)


def _conversation_id(user_id: str | None, group_id: str | None) -> str:
    return conversation_key(user_id, group_id)


def should_defer_llm(content: str, task_type: str, cache_hit: bool, fast_path_hit: bool, skill_hit: bool) -> tuple[bool, str]:
    normalized = _normalize_command_text(content)
    if fast_path_hit:
        return False, 'fast_path'
    if skill_hit:
        return False, 'skill_hit'
    if is_greeting(content):
        return False, 'fast_path_greeting'
    if len(normalized) < 12 and task_type not in {'persona', 'technical', 'analysis', 'summary', 'explain'} and not is_persona_question(content):
        return False, 'short_message'
    if task_type in {'chat_long', 'explain', 'analysis', 'summary', 'technical'}:
        return True, 'task_type'
    long_trigger = int((load_config().get('reply_policy', {}) or {}).get('long_answer_trigger_chars', 12))
    if task_type == 'chat' and len(normalized) >= long_trigger:
        return True, 'long_chat'
    return False, 'default'


def should_async(scene: str, content: str, user_id: str | None, group_id: str | None, skip_cache: bool = False) -> tuple[bool, str, str, bool]:
    cfg = load_config()
    async_cfg = cfg.get('async_reply', {}) or {}
    if not async_cfg.get('enabled', False):
        return False, '', '', False
    task_type = classify_task_type(content)
    if is_persona_question(content):
        return False, 'persona', _conversation_id(user_id, group_id), False
    fast_reply, _ = get_fast_path_reply(content)
    fast_path_hit = fast_reply is not None
    cache_hit = False
    decision, reason = should_defer_llm(content, task_type, cache_hit=cache_hit, fast_path_hit=fast_path_hit, skill_hit=False)
    _log('should_defer_llm', {'task_type': task_type, 'decision': decision, 'reason': reason, 'fast_path_hit': fast_path_hit, 'cache_hit': None, 'cache': 'disabled'})
    if fast_path_hit:
        _log('defer_skipped_fast_path', {'task_type': task_type, 'reason': reason})
    return decision, task_type, _conversation_id(user_id, group_id), False


def try_acquire(conversation_id: str) -> bool:
    max_running = int((load_config().get('async_reply', {}) or {}).get('max_concurrent_per_conversation', 1) or 1)
    if max_running < 1:
        max_running = 1
    with _LOCK:
        current = int(_RUNNING.get(conversation_id, 0) or 0)
        if current >= max_running:
            return False
        _RUNNING[conversation_id] = current + 1
        return True


def register_future(conversation_id: str, future: Future) -> None:
    with _LOCK:
        _FUTURES[conversation_id] = future


def release(conversation_id: str) -> None:
    with _LOCK:
        current = int(_RUNNING.get(conversation_id, 0) or 0)
        if current <= 1:
            _RUNNING.pop(conversation_id, None)
        else:
            _RUNNING[conversation_id] = current - 1
        if conversation_id not in _RUNNING:
            _FUTURES.pop(conversation_id, None)


def _send_outbound(scene: str, user_id: str, group_id: str, message_id: str, reply: str, task_type: str) -> None:
    cfg = load_config()
    outbound_url = str((cfg.get('bridge', {}) or {}).get('outbound_url', 'http://127.0.0.1:18910/api/v1/messages/send'))
    target = group_id if scene == 'group' else user_id
    prepared = _sanitize_reply(reply, task_type, content=reply, scene=scene)
    segments = prepared.get('segments', []) or [prepared.get('reply', '')]
    with httpx.Client(timeout=30) as client:
        for idx, segment in enumerate(segments):
            formatted_reply = str(segment or '').strip()
            if scene == 'group' and str(user_id or '').strip() and idx == 0:
                formatted_reply = f'@{str(user_id).strip()} {formatted_reply}'
            payload = {
                'message_id': f'async-{message_id}-{idx+1}',
                'direction': 'outbound',
                'channel': 'qq_group_default' if scene == 'group' else 'qq_friend_default',
                'target': str(target),
                'content_type': 'text',
                'content': formatted_reply,
                'timestamp': datetime.now(timezone.utc).isoformat(),
            }
            resp = client.post(outbound_url, json=payload)
            resp.raise_for_status()
            if idx + 1 < len(segments):
                time.sleep(0.7)


def _worker(scene: str, user_id: str, group_id: str, content: str, message_id: str, conversation_id: str, task_type: str) -> dict:
    started = time.time()
    fallback_used = None
    backend_used = 'cli'
    try:
        _log('async_reply_started', {'message_id': message_id, 'conversation_id': conversation_id, 'task_type': task_type, 'cache_hit': None, 'cache': 'disabled'})
        recent = get_recent(user_id, group_id, limit=3)
        reply, events = generate_inprocess_reply(content=content, recent=recent, user_id=str(user_id or ''), group_id=str(group_id or ''))
        for event in events:
            _log(event.get('event_type', 'unknown'), event.get('payload', {}))
        append_turn(user_id, group_id, 'assistant', reply)
        elapsed_ms = int((time.time() - started) * 1000)
        prepared = _sanitize_reply(reply, task_type, content=content, scene=scene)
        result = {
            'reply': str(prepared.get('reply', '') or ''),
            'segments': prepared.get('segments', []),
            'elapsed_ms': elapsed_ms,
            'backend_used': backend_used,
            'cache_hit': None,
            'fallback_used': fallback_used,
            'task_type': task_type,
        }
        return result
    except Exception as exc:
        elapsed_ms = int((time.time() - started) * 1000)
        _log('async_reply_failed', {'message_id': message_id, 'conversation_id': conversation_id, 'elapsed_ms': elapsed_ms, 'backend_used': backend_used, 'cache_hit': None, 'cache': 'disabled', 'fallback_used': fallback_used, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:500]})
        raise


def _thread_runner(future: Future, scene: str, user_id: str, group_id: str, content: str, message_id: str, conversation_id: str, task_type: str) -> None:
    try:
        result = _worker(scene, user_id, group_id, content, message_id, conversation_id, task_type)
        future.set_result(result)
    except Exception as exc:
        if not future.done():
            future.set_exception(exc)
    finally:
        release(conversation_id)


def start_async_reply(scene: str, user_id: str, group_id: str, content: str, message_id: str, conversation_id: str, task_type: str) -> Future:
    future: Future = Future()
    register_future(conversation_id, future)
    t = threading.Thread(target=_thread_runner, args=(future, scene, user_id, group_id, content, message_id, conversation_id, task_type), daemon=True)
    t.start()
    return future


def wait_briefly_or_defer(scene: str, user_id: str, group_id: str, content: str, message_id: str, conversation_id: str, task_type: str) -> tuple[bool, dict | None]:
    cfg = load_config()
    delay_seconds = float((cfg.get('async_reply', {}) or {}).get('placeholder_delay_seconds', 5))
    future = start_async_reply(scene, user_id, group_id, content, message_id, conversation_id, task_type)
    try:
        result = future.result(timeout=delay_seconds)
        append_turn(user_id, group_id, 'assistant', result.get('reply', ''))
        _log('async_reply_completed', {'message_id': message_id, 'conversation_id': conversation_id, 'elapsed_ms': result.get('elapsed_ms'), 'backend_used': result.get('backend_used'), 'cache_hit': None, 'cache': 'disabled', 'fallback_used': result.get('fallback_used'), 'return_mode': 'sync_within_delay'})
        return True, result
    except TimeoutError:
        _log('defer_wait_timeout', {'message_id': message_id, 'conversation_id': conversation_id, 'defer_task_type': task_type, 'placeholder_delay_seconds': delay_seconds})
        return False, None
    except Exception:
        return False, None


def send_deferred_result(scene: str, user_id: str, group_id: str, message_id: str, conversation_id: str, task_type: str) -> None:
    with _LOCK:
        future = _FUTURES.get(conversation_id)
    if not future:
        return
    def _sender() -> None:
        try:
            result = future.result()
            reply = str(result.get('reply', '') or '')
            append_turn(user_id, group_id, 'assistant', reply)
            _send_outbound(scene, user_id, group_id, message_id, reply, task_type)
            _log('async_reply_completed', {'message_id': message_id, 'conversation_id': conversation_id, 'elapsed_ms': result.get('elapsed_ms'), 'backend_used': result.get('backend_used'), 'cache_hit': None, 'cache': 'disabled', 'fallback_used': result.get('fallback_used'), 'return_mode': 'deferred'})
            _log('async_reply_sent', {'message_id': message_id, 'conversation_id': conversation_id, 'elapsed_ms': result.get('elapsed_ms'), 'backend_used': result.get('backend_used'), 'cache_hit': None, 'cache': 'disabled', 'fallback_used': result.get('fallback_used')})
        except Exception as exc:
            _log('async_reply_send_failed', {'message_id': message_id, 'conversation_id': conversation_id, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:500]})
    threading.Thread(target=_sender, daemon=True).start()
