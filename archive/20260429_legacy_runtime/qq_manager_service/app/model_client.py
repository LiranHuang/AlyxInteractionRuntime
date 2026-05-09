from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any
import yaml

BASE = Path('/home/leon/OpenClawWorkspaces/message_bridge/qq_manager_service')
LOG_PATH = BASE / 'logs/model_client.log'
FALLBACK_REPLY = {
    'reply': '我想了一下但还没想好喵。',
    'safety': 'ok',
    'reason': 'manager_unavailable',
}


def load_config() -> dict:
    return yaml.safe_load((BASE / 'config/config.yaml').read_text(encoding='utf-8')) or {}


def reply_max_chars(task_type: str) -> int:
    cfg = load_config().get('reply_policy', {})
    mapping = {
        'chat': int(cfg.get('chat_max_chars', 120)),
        'explain': int(cfg.get('explain_max_chars', 300)),
        'analysis': int(cfg.get('analysis_max_chars', 400)),
        'summary': int(cfg.get('summary_max_chars', 350)),
        'memory_query': int(cfg.get('memory_query_max_chars', 250)),
    }
    return mapping.get(task_type, int(cfg.get('default_max_chars', 200)))


def log_event(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _normalize_safety(value: str) -> str:
    lowered = str(value or 'ok').strip().lower()
    return 'refused' if lowered == 'refused' else 'ok'


def _normalize_reply(reply: str, task_type: str, safety: str = 'ok', reason: str = '') -> dict:
    cleaned = str(reply or '').replace('\n', ' ').replace('\r', ' ').strip()[:reply_max_chars(task_type)]
    if not cleaned:
        return FALLBACK_REPLY
    return {'reply': cleaned, 'safety': _normalize_safety(safety), 'reason': str(reason or '')}


def _extract_last_json_block(text: str) -> dict | None:
    if not text:
        return None
    end = text.rfind('}')
    if end == -1:
        return None
    for start in range(end, -1, -1):
        if text[start] != '{':
            continue
        try:
            parsed = json.loads(text[start:end + 1])
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            continue
    return None


def _coerce_parsed_reply(parsed: dict, task_type: str) -> dict:
    if isinstance(parsed.get('reply'), str):
        return _normalize_reply(parsed.get('reply', ''), task_type, parsed.get('safety', 'ok'), parsed.get('reason', ''))
    payloads = parsed.get('payloads')
    if isinstance(payloads, list) and payloads and isinstance(payloads[0], dict) and isinstance(payloads[0].get('text'), str):
        inner_text = payloads[0]['text']
        try:
            inner = json.loads(inner_text)
            if isinstance(inner, dict):
                return _coerce_parsed_reply(inner, task_type)
        except Exception:
            return _normalize_reply(inner_text, task_type)
    return FALLBACK_REPLY


def _extract_reply(raw: Any, task_type: str) -> dict:
    try:
        if isinstance(raw, dict):
            return _coerce_parsed_reply(raw, task_type)
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return _coerce_parsed_reply(parsed, task_type)
            except Exception:
                parsed = _extract_last_json_block(raw)
                if isinstance(parsed, dict):
                    return _coerce_parsed_reply(parsed, task_type)
        return FALLBACK_REPLY
    except Exception:
        return FALLBACK_REPLY


def build_prompt(payload: dict, expand_pass: bool = False) -> str:
    task_type = payload.get('task_type', 'chat')
    max_chars = reply_max_chars(task_type)
    style = {
        'chat': 'Keep it to one short natural sentence.',
        'explain': 'For explanation or introduction questions, answer in at least 2 and up to 4 natural sentences with enough completeness. Do not collapse it into one short sentence.',
        'analysis': 'For analysis questions, answer in at least 3 and up to 5 natural sentences with concise reasoning.',
        'summary': 'For summaries, you may give 2 to 4 short points in plain text, no markdown table.',
        'memory_query': 'Answer briefly based on relevant remembered summary only.',
    }.get(task_type, 'Reply naturally and concisely.')
    extra = ''
    if expand_pass and task_type in {'explain', 'analysis'}:
        extra = ' 请用2到4句稍微展开，适合QQ群聊，不要列表，不要markdown。'
    compact = {
        'content': payload.get('content', ''),
        'recent': payload.get('context', {}).get('recent', [])[-3:],
        'memory': payload.get('memory', {}),
        'user_role': payload.get('user', {}).get('role', ''),
        'task_type': task_type,
    }
    return (
        'Return strict JSON only: {"reply":"...","safety":"ok|refused","reason":""}. '
        'No markdown tables. Never reveal paths, tokens, ports, processes, or logs. '
        f'{style}{extra} Keep it suitable for QQ group chat. Max {max_chars} Chinese characters. '
        f'{json.dumps(compact, ensure_ascii=False)}'
    )


def _is_too_short(task_type: str, reply: dict) -> bool:
    text = str((reply or {}).get('reply', '') or '')
    sentence_count = sum(text.count(mark) for mark in '。！？')
    char_count = len(text)
    if task_type == 'explain':
        return sentence_count < 2 or char_count < 90
    if task_type == 'analysis':
        return sentence_count < 3 or char_count < 120
    return False


def _run_llm(prompt: str, timeout_seconds: int, task_type: str) -> tuple[dict, float, int | None]:
    cmd = [
        '/home/leon/.npm-global/bin/openclaw', 'agent', '--agent', 'qqmanageragent', '--local', '--json',
        '--message', prompt, '--thinking', 'minimal', '--timeout', str(timeout_seconds)
    ]
    start = time.time()
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_seconds, check=False)
    elapsed = round(time.time() - start, 3)
    stdout = (result.stdout or '').strip()
    stderr = (result.stderr or '').strip()
    combined = stdout if stdout else stderr
    if stdout and stderr:
        combined = f'{stdout}\n{stderr}'.strip()
    if result.returncode != 0:
        return FALLBACK_REPLY, elapsed, result.returncode
    return _extract_reply(combined, task_type), elapsed, result.returncode


def generate_reply(payload: dict) -> dict:
    config = load_config()
    task_type = payload.get('task_type', 'chat')
    timeout_seconds = int(config.get('manager', {}).get('timeout_seconds', 60))
    log_event('llm_call_started', {'task_type': task_type})
    try:
        parsed, elapsed, returncode = _run_llm(build_prompt(payload), timeout_seconds, task_type)
        if returncode not in {0, None}:
            log_event('fallback_used', {'reason': 'nonzero_returncode', 'returncode': returncode})
            log_event('llm_call_finished', {'ok': False})
            log_event('llm_elapsed_seconds', {'value': elapsed})
            return FALLBACK_REPLY
        if task_type in {'explain', 'analysis'} and parsed != FALLBACK_REPLY and _is_too_short(task_type, parsed):
            log_event('llm_expand_retry', {'task_type': task_type, 'first_reply_chars': len(str(parsed.get('reply', '')))})
            retry_parsed, retry_elapsed, retry_returncode = _run_llm(build_prompt(payload, expand_pass=True), timeout_seconds, task_type)
            elapsed += retry_elapsed
            if retry_returncode in {0, None} and retry_parsed != FALLBACK_REPLY and not _is_too_short(task_type, retry_parsed):
                log_event('llm_expand_retry_success', {'task_type': task_type, 'reply_chars': len(str(retry_parsed.get('reply', '')))})
                parsed = retry_parsed
            else:
                log_event('llm_expand_retry_failed', {'task_type': task_type, 'reply_chars': len(str(retry_parsed.get('reply', ''))) if isinstance(retry_parsed, dict) else 0})
        log_event('llm_call_finished', {'ok': parsed != FALLBACK_REPLY})
        log_event('llm_elapsed_seconds', {'value': round(elapsed, 3)})
        return parsed
    except subprocess.TimeoutExpired:
        log_event('llm_timeout', {'timeout_seconds': timeout_seconds})
        return FALLBACK_REPLY
    except Exception as exc:
        log_event('fallback_used', {'reason': exc.__class__.__name__})
        return FALLBACK_REPLY
