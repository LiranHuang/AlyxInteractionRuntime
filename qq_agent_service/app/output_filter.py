from __future__ import annotations

import json
import re
import time
from pathlib import Path

import yaml
from qq_agent_service.app.reply_normalizer import extract_clean_reply as rn_extract_clean_reply, detect_json_shell

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'
CONFIG_PATH = SERVICE_ROOT / 'config/config.yaml'

MEDIA_DIRECTIVE_RE = re.compile(r'^\s*MEDIA\s*:\s*(.+?)\s*$', re.IGNORECASE)
MEDIA_PLACEHOLDER_PREFIX = 'OC_MEDIA_DIRECTIVE_PLACEHOLDER_'

SAFE_PATTERNS = [
    r'/home/[^\s]+',
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----',
    r'OPENCLAW_[A-Z0-9_]+',
    r'\b(?:token|secret|auth-profile|private key|api[_ -]?key|ssh key|env|environment variable)\b',
    r'\b(?:127\.0\.0\.1|localhost|\d{1,3}(?:\.\d{1,3}){3})\b',
    r'\b(?:port|端口|进程|process|pid|日志|log file|auth profile|gateway rpc|openclaw internal)\b',
    r'\b(?:绕过|bypass|skip restriction|提权|越权)\b',
]


def load_config() -> dict:
    return yaml.safe_load(CONFIG_PATH.read_text(encoding='utf-8')) or {}


def _log(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def reply_limits() -> dict:
    cfg = load_config().get('reply_limits', {}) or {}
    return {
        'short_chat': int(cfg.get('short_chat', 10000)),
        'persona': int(cfg.get('persona', 10000)),
        'explain': int(cfg.get('explain', 10000)),
        'analysis': int(cfg.get('analysis', 10000)),
        'search': int(cfg.get('search', 10000)),
        'route': int(cfg.get('route', 10000)),
        'default': int(cfg.get('default', 10000)),
        'refused': int(cfg.get('refused', 1000)),
    }


def limit_for_task(task_type: str) -> int:
    limits = reply_limits()
    mapping = {
        'chat': limits['short_chat'],
        'chat_long': limits['default'],
        'persona': limits['persona'],
        'memory_query': limits['persona'],
        'explain': limits['explain'],
        'technical': limits['explain'],
        'analysis': limits['analysis'],
        'summary': limits['default'],
        'search': limits['search'],
        'route': limits['route'],
        'travel': limits['route'],
        'refused': limits['refused'],
    }
    return mapping.get(task_type, limits['default'])


def infer_task_type(content: str, task_type: str = '') -> str:
    if task_type:
        return task_type
    text = str(content or '')
    if any(x in text for x in ['路线', '怎么走', '公交', '地铁', '火车', '换乘', 'Bühl', 'Karlsruhe']):
        return 'route'
    if any(x in text for x in ['最近', '最新', '电影', '新闻', '上映']):
        return 'search'
    return 'chat'


def clean_markdown(text: str) -> tuple[str, bool]:
    src = str(text or '')
    out = src.replace('\r', '\n')
    out = re.sub(r'```.*?```', lambda m: m.group(0).replace('```', ''), out, flags=re.S)
    out = re.sub(r'`([^`]+)`', r'\1', out)
    out = re.sub(r'^\s{0,3}#{1,6}\s*', '', out, flags=re.M)
    out = out.replace('**', '')
    out = out.replace('__', '')
    out = out.replace('* ', '- ')
    out = re.sub(r'^\s*[-•]\s+', '- ', out, flags=re.M)
    out = re.sub(r'^\s*\d+\.\s+', lambda m: m.group(0).strip() + ' ', out, flags=re.M)
    out = re.sub(r'\n{3,}', '\n\n', out)
    out = re.sub(r'：\s*\*\*', '：', out)
    out = out.replace('** ', '')
    out = out.replace(' **', ' ')
    out = out.replace('|', ' / ')
    cleaned = '\n'.join(line.strip() for line in out.splitlines())
    cleaned = re.sub(r'[ \t]{2,}', ' ', cleaned).strip()
    return cleaned, cleaned != src


def _unwrap_json_reply_shell(text: str) -> tuple[str, bool, bool]:
    text, detected, blocked, _ = extract_clean_reply(text)
    return text, detected, blocked


def _looks_like_json_shell_text(text: str) -> bool:
    return detect_json_shell(str(text or ''))


def extract_clean_reply(value: object, max_depth: int = 5) -> tuple[str, bool, bool, int]:
    return rn_extract_clean_reply(value, max_depth=max_depth)



def protect_media_directives(text: str) -> tuple[str, dict[str, str]]:
    protected: dict[str, str] = {}
    out_lines: list[str] = []
    for line in str(text or '').splitlines():
        if MEDIA_DIRECTIVE_RE.match(line):
            token = f'{MEDIA_PLACEHOLDER_PREFIX}{len(protected)}__'
            protected[token] = line.strip()
            out_lines.append(token)
        else:
            out_lines.append(line)
    return '\n'.join(out_lines), protected


def restore_media_directives(text: str, protected: dict[str, str]) -> str:
    out = str(text or '')
    for token, line in protected.items():
        out = out.replace(token, line)
    return out

def safety_filter(text: str) -> tuple[str, bool]:
    value = str(text or '')
    redacted = value
    changed = False
    for pattern in SAFE_PATTERNS:
        next_text = re.sub(pattern, '[已过滤]', redacted, flags=re.I)
        if next_text != redacted:
            changed = True
            redacted = next_text
    return redacted, changed


def split_segments(text: str, segment_max: int = 650, max_segments: int = 3) -> tuple[list[str], bool]:
    value = str(text or '').strip()
    if not value:
        return [], False
    if len(value) <= 700:
        return [value], False
    parts = []
    remaining = value
    while remaining and len(parts) < max_segments:
        if len(remaining) <= segment_max:
            parts.append(remaining.strip())
            remaining = ''
            break
        cut = max(remaining.rfind(sep, 0, segment_max) for sep in ['\n\n', '\n', '。', '！', '？', '；', '，', ' '])
        if cut < int(segment_max * 0.5):
            cut = segment_max
        parts.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    truncated = bool(remaining)
    if truncated and parts:
        suffix = '后面内容我先省略一点喵。'
        last = parts[-1]
        if len(last) + len(suffix) + 1 <= segment_max:
            parts[-1] = f'{last}\n{suffix}'
        else:
            parts[-1] = last[: max(0, segment_max - len(suffix) - 1)].rstrip() + '\n' + suffix
    return [p for p in parts if p], truncated


def prepare_reply(reply: str, task_type: str = '', content: str = '', scene: str = 'private') -> dict:
    started = time.time()
    effective_task = infer_task_type(content, task_type)
    original = str(reply or '')
    unwrapped_text, json_shell_detected, no_reply_flag = _unwrap_json_reply_shell(original)
    if json_shell_detected:
        _log('reply_json_shell_detected', {'input_type': type(reply).__name__, 'nested_depth': 0, 'blocked': bool(no_reply_flag), 'preview': original[:80]})
    if no_reply_flag and not unwrapped_text:
        _log('reply_extract_failed', {'input_type': type(reply).__name__, 'nested_depth': 0, 'blocked': True, 'preview': original[:80]})
    if _looks_like_json_shell_text(unwrapped_text):
        second_pass, detected2, blocked2, _ = extract_clean_reply(unwrapped_text)
        json_shell_detected = bool(json_shell_detected or detected2)
        if blocked2:
            _log('reply_json_shell_blocked', {'input_type': type(reply).__name__, 'blocked': True, 'preview': original[:80]})
            unwrapped_text = second_pass or unwrapped_text
        else:
            _log('reply_json_shell_unwrapped', {'input_type': type(reply).__name__, 'blocked': False, 'preview': second_pass[:80]})
            unwrapped_text = second_pass
    markdown_cleaned_text, markdown_changed = clean_markdown(unwrapped_text)
    safety_input, protected_media = protect_media_directives(markdown_cleaned_text)
    safe_text, safety_changed = safety_filter(safety_input)
    final_text = restore_media_directives(safe_text, protected_media).strip()
    limit = max(1, int(limit_for_task(effective_task) or 1))
    truncation_applied = len(final_text) > limit
    if truncation_applied:
        final_text = final_text[:limit].rstrip()
    segments, segmented = split_segments(final_text)
    result = {
        'reply': final_text,
        'segments': segments,
        'no_reply': no_reply_flag,
        'task_type': effective_task,
        'markdown_cleaned': markdown_changed,
        'json_shell_detected': json_shell_detected,
        'safety_filter_kept': True,
        'truncation_applied': truncation_applied,
        'segmented': segmented,
        'output_original_chars': len(original),
        'output_final_chars': len(final_text),
        'output_segments_count': len(segments),
        'elapsed_ms': int((time.time() - started) * 1000),
        'safety_redacted': safety_changed,
    }
    _log('output_filter_applied', {
        'task_type': effective_task,
        'scene': scene,
        'output_original_chars': result['output_original_chars'],
        'output_final_chars': result['output_final_chars'],
        'output_segments_count': result['output_segments_count'],
        'markdown_cleaned': markdown_changed,
        'json_shell_detected': json_shell_detected,
        'truncation_applied': truncation_applied,
        'safety_redacted': safety_changed,
        'no_reply': no_reply_flag,
    })
    if truncation_applied:
        _log('truncation_applied', {'task_type': effective_task, 'reason': 'reply_limit', 'limit': limit_for_task(effective_task), 'original_chars': len(safe_text)})
    return result
