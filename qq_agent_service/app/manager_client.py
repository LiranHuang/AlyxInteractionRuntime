from __future__ import annotations

import json
from pathlib import Path
import httpx
import yaml

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = SERVICE_ROOT / 'logs/manager_client.log'
FALLBACK_REPLY = {'reply': '这个我现在不太确定喵。'}

KNOWLEDGE_QUERY_KEYWORDS = (
    '知识库', '文献库', '档案库', '铁血', '铁血军团', '铁血编年史', '2025军团发展战略',
    '铁血信条', '分团', '战团', '梯队', '版本', '2024'
)


def reply_max_chars(task_type: str) -> int:
    cfg = load_config().get('reply_policy', {}) or {}
    mapping = {
        'chat': int(cfg.get('chat_max_chars', 160)),
        'chat_long': int(cfg.get('explain_max_chars', 700)),
        'explain': int(cfg.get('explain_max_chars', 700)),
        'analysis': int(cfg.get('analysis_max_chars', 700)),
        'summary': int(cfg.get('summary_max_chars', 600)),
        'search': int(cfg.get('explain_max_chars', 700)),
    }
    return mapping.get(task_type, int(cfg.get('default_max_chars', 160)))


def manager_settings() -> dict:
    config = load_config()
    manager_cfg = config.get('manager', {})
    return {
        'enabled': bool(manager_cfg.get('enabled', False)),
        'endpoint': str(manager_cfg.get('endpoint', '')).strip(),
        'timeout_seconds': int(manager_cfg.get('timeout_seconds', 30)),
    }


def load_config() -> dict:
    return yaml.safe_load((BASE / 'config/config.yaml').read_text(encoding='utf-8'))


def _is_knowledge_query(content: str) -> bool:
    text = str(content or '').strip()
    return bool(text) and any(keyword in text for keyword in KNOWLEDGE_QUERY_KEYWORDS)


def classify_task_type(content: str) -> str:
    text = (content or '').strip()
    if not text:
        return 'unknown'
    if _is_knowledge_query(text):
        return 'knowledge_native'
    web_signals = ['今天', '现在', '实时', '最近', '最新', '火车', '公交', '路线', '班次', '延误', '天气', '新闻', '上映', '价格', '股票', '查一下', '搜一下', '联网']
    if any(token in text for token in web_signals):
        return 'search'
    if text.startswith('/summarize') or '总结' in text:
        return 'summary'
    if any(x in text for x in ['为什么', '怎么', '啥意思', '解释']):
        return 'explain'
    if any(x in text for x in ['分析', '怎么看', '判断']):
        return 'analysis'
    return 'chat'


def build_manager_payload(content: str, recent: list[dict], user_id: str, role: str, group_id: str, allowed: bool) -> dict:
    return {
        'content': content,
        'context': {'recent': recent[-3:], 'summary': ''},
        'user': {'user_id': user_id, 'role': role},
        'group': {'group_id': group_id, 'allowed': allowed},
        'task_type': classify_task_type(content),
    }


def filter_manager_output(raw) -> dict:
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(parsed, dict):
            return FALLBACK_REPLY
        reply = str(parsed.get('reply', '')).replace('\n', ' ').replace('\r', ' ').strip()
        if not reply:
            return FALLBACK_REPLY
        task_type = str(parsed.get('task_type') or 'chat')
        reply = reply[:reply_max_chars(task_type)]
        return {'reply': reply}
    except Exception:
        return FALLBACK_REPLY


def _log(event_type: str, payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def call_manager_agent(payload: dict) -> dict:
    settings = manager_settings()
    endpoint = settings['endpoint']
    timeout_seconds = settings['timeout_seconds']
    enabled = settings['enabled']
    if not enabled or not endpoint:
        _log('manager_call_failed', {'manager_enabled': enabled, 'endpoint': endpoint, 'exception_type': 'disabled_or_missing_endpoint', 'timeout_seconds': timeout_seconds})
        return FALLBACK_REPLY
    _log('manager_call_started', {'manager_enabled': enabled, 'endpoint': endpoint, 'timeout_seconds': timeout_seconds, 'payload_keys': list(payload.keys())})
    try:
        with httpx.Client(timeout=timeout_seconds) as client:
            resp = client.post(endpoint, json=payload)
            body_preview = (resp.text or '')[:500]
            resp.raise_for_status()
            data = resp.json()
            _log('manager_call_success', {'manager_enabled': enabled, 'endpoint': endpoint, 'timeout_seconds': timeout_seconds, 'status_code': resp.status_code, 'response_body_preview': body_preview, 'reply': data.get('reply', '') if isinstance(data, dict) else ''})
            return data
    except Exception as exc:
        _log('manager_call_failed', {'manager_enabled': enabled, 'endpoint': endpoint, 'exception_type': exc.__class__.__name__, 'error_preview': str(exc)[:500], 'timeout_seconds': timeout_seconds})
        return FALLBACK_REPLY
