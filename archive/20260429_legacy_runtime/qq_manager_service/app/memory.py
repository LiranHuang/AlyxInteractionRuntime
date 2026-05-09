from __future__ import annotations

import json
from pathlib import Path

MEMORY_DIR = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/memory')
LONG_TERM_PATH = MEMORY_DIR / 'long_term_memory.json'
USER_PATH = MEMORY_DIR / 'user_profiles.json'
GROUP_PATH = MEMORY_DIR / 'group_summaries.json'
SENSITIVE_TERMS = ['密码', 'token', 'api key', 'apikey', '密钥', '地址', '/home/', '127.0.0.1', '端口', 'IP', 'ip']


def ensure_memory_files() -> None:
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    for path in [LONG_TERM_PATH, USER_PATH, GROUP_PATH]:
        if not path.exists():
            path.write_text('{}', encoding='utf-8')


def _load(path: Path) -> dict:
    ensure_memory_files()
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _save(path: Path, data: dict) -> None:
    ensure_memory_files()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _is_sensitive(text: str) -> bool:
    lowered = str(text or '')
    return any(term in lowered for term in SENSITIVE_TERMS)


def build_memory_context(user_id: str, group_id: str) -> dict:
    users = _load(USER_PATH)
    groups = _load(GROUP_PATH)
    conv = _load(LONG_TERM_PATH)
    return {
        'user_profile': str(users.get(user_id, '') or '')[:100],
        'group_summary': str(groups.get(group_id, '') or '')[:150],
        'recent_summary': str(conv.get(f'{group_id}:{user_id}', '') or '')[:150],
    }


def write_user_memory(user_id: str, text: str) -> tuple[bool, str]:
    if _is_sensitive(text):
        return False, 'sensitive_memory'
    users = _load(USER_PATH)
    users[user_id] = str(text).strip()[:300]
    _save(USER_PATH, users)
    return True, ''


def write_group_memory(group_id: str, text: str) -> tuple[bool, str]:
    if _is_sensitive(text):
        return False, 'sensitive_memory'
    groups = _load(GROUP_PATH)
    groups[group_id] = str(text).strip()[:400]
    _save(GROUP_PATH, groups)
    return True, ''


def update_recent_summary(group_id: str, user_id: str, turns: list[dict]) -> None:
    summary = '；'.join(str(item.get('content', '')).strip()[:40] for item in turns[-6:] if item.get('content'))[:150]
    conv = _load(LONG_TERM_PATH)
    conv[f'{group_id}:{user_id}'] = summary
    _save(LONG_TERM_PATH, conv)


def read_memory_reply(user_id: str, group_id: str) -> str:
    memory = build_memory_context(user_id, group_id)
    parts = [part for part in [memory['user_profile'], memory['group_summary'], memory['recent_summary']] if part]
    if not parts:
        return '我还没记住什么特别的喵。'
    return ('我记得的是：' + '；'.join(parts))[:120]
