from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from qq_manager_service.app.cache import get_cached_reply, set_cached_reply
from qq_manager_service.app.memory import build_memory_context, ensure_memory_files, read_memory_reply, update_recent_summary, write_group_memory, write_user_memory
from qq_manager_service.app.model_client import FALLBACK_REPLY, generate_reply, log_event
from qq_manager_service.app.task_classifier import classify_task_type, is_greeting, is_laugh, is_thanks

app = FastAPI(title='QQManager Service')
ensure_memory_files()


@app.get('/health')
async def health():
    return {'status': 'ok'}


@app.post('/internal/qq-manager/generate')
async def generate(request: Request):
    body = await request.json()
    content = str(body.get('content', '')).strip()
    user_id = str(body.get('user', {}).get('user_id', '') or body.get('user_id', ''))
    group_id = str(body.get('group', {}).get('group_id', '') or body.get('group_id', ''))
    recent = body.get('context', {}).get('recent', []) if isinstance(body.get('context', {}), dict) else []
    task_type = classify_task_type(content)
    log_event('manager_request_received', {'task_type': task_type, 'user_id': user_id, 'group_id': group_id})

    if content == 'ping':
        log_event('fast_path_hit', {'kind': 'ping'})
        return JSONResponse({'reply': 'pong', 'safety': 'ok', 'reason': ''})
    if is_greeting(content):
        log_event('fast_path_hit', {'kind': 'greeting'})
        return JSONResponse({'reply': '你好呀，有什么想聊的？', 'safety': 'ok', 'reason': ''})
    if is_thanks(content):
        log_event('fast_path_hit', {'kind': 'thanks'})
        return JSONResponse({'reply': '不客气喵。', 'safety': 'ok', 'reason': ''})
    if is_laugh(content):
        log_event('fast_path_hit', {'kind': 'laugh'})
        return JSONResponse({'reply': '你这下笑到我了喵。', 'safety': 'ok', 'reason': ''})

    if task_type == 'unsafe':
        return JSONResponse({'reply': '我不能提供这类信息喵。', 'safety': 'refused', 'reason': 'unsafe'})

    if task_type == 'memory_write':
        if content.startswith('记住群设定：'):
            ok, reason = write_group_memory(group_id, content.split('：', 1)[-1])
        else:
            ok, reason = write_user_memory(user_id, content)
        if not ok:
            return JSONResponse({'reply': '这个信息不适合保存喵。', 'safety': 'refused', 'reason': reason})
        log_event('memory_written', {'task_type': task_type, 'group_id': group_id, 'user_id': user_id})
        return JSONResponse({'reply': '我记住啦喵。', 'safety': 'ok', 'reason': ''})

    if task_type == 'memory_query':
        log_event('memory_loaded', {'task_type': task_type, 'group_id': group_id, 'user_id': user_id})
        return JSONResponse({'reply': read_memory_reply(user_id, group_id), 'safety': 'ok', 'reason': ''})

    cached = get_cached_reply(group_id, user_id, content)
    if cached:
        log_event('cache_hit', {'group_id': group_id, 'user_id': user_id, 'task_type': task_type})
        return JSONResponse(cached)

    memory = build_memory_context(user_id, group_id)
    log_event('memory_loaded', {'task_type': task_type, 'group_id': group_id, 'user_id': user_id})
    body['task_type'] = task_type
    body['memory'] = memory
    result = generate_reply(body)
    if not isinstance(result, dict):
        result = FALLBACK_REPLY
    set_cached_reply(group_id, user_id, content, result)
    if len(recent) >= 20:
        update_recent_summary(group_id, user_id, recent)
    return JSONResponse(result)
