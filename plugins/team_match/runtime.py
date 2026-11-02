from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml
from alyx_plugin_sdk import FrameworkBridge

from alyx_interaction_runtime.app.acl import is_leader_or_above
from alyx_interaction_runtime.app.config_service import get_feature_config, get_service_log_root, get_state_root
from alyx_interaction_runtime.app.group_registry import get_group_config, get_groups_for_feature, is_feature_enabled
from alyx_interaction_runtime.app.snowluma_account_runtime import bot_user_ids, is_bot_user_id
from plugins.group_card_audit.runtime import parse_group_card

BOT_QQ_ID = '2267236706'  # Legacy public constant; runtime checks use is_bot_user_id().
_FRAMEWORK_BRIDGE: FrameworkBridge | None = None


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('team match framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


def send_group_segments(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _framework_bridge().send_group_segments(*args, **kwargs)

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
LOG_PATH = get_service_log_root() / 'alyx.log'
CONFIG_PATH = SERVICE_ROOT / 'config/config.yaml'
STATE_DIR = get_state_root() / 'plugins' / 'team_match'
PENDING_CONFIRM_PATH = STATE_DIR / 'pending_confirm.json'
ACTIVE_REQUESTS_PATH = STATE_DIR / 'active_requests.json'
PASSIVE_CANDIDATES_PATH = STATE_DIR / 'passive_candidates.json'
SEEN_MESSAGES_PATH = STATE_DIR / 'seen_messages.json'
MATCH_HISTORY_PATH = STATE_DIR / 'match_history.jsonl'
TICK_LOCK_PATH = STATE_DIR / 'tick.lock'
TEAM_MATCH_LOCK_PATH = STATE_DIR / 'team_match.lock'
TICK_STATUS_PATH = STATE_DIR / 'tick_status.json'
OUTBOUND_DEDUPE_PATH = STATE_DIR / 'outbound_dedupe.json'
OUTBOUND_URL = 'http://127.0.0.1:18910/api/v1/messages/send'
SYSTEMD_TIMER_NAME = 'alyx-team-match-tick.timer'

TRIGGER_TERMS = [
    '有人组队吗', '有无组队', '求组队', '有没有人组队', '有一起玩的吗', '有没有一起玩的', '谁来组队', '来人组队',
    '缺队友', '找队友', '来组队', '开组', '我要组队', '我想组队', '帮我匹配队友', '帮我找队友', '匹配队友', '组队匹配',
    '排位缺人', '匹配缺人', '双排来人', '三排来人', 'team up', 'duo', 'squad',
]
NEGATIVE_TERMS = ['不组', '不想组', '别组', '不要组队', '昨天', '之前', '以后再说', '不找了', '不想打', '昨天组队', '组队机制', '没人组队也行']
TEAM_CANCEL_PHRASES = {'取消组队', '停止组队', '取消匹配', '停止匹配', '取消组队匹配', '停止组队匹配', '取消我的组队匹配'}
TEAM_NEGATIVE_PHRASES = {
    '不需要组队', '不用组队', '不想组队', '不要组队', '不找队友', '不需要匹配', '不用匹配',
    '不需要你帮我匹配', '不用你帮我匹配', '不需要取消也不需要组队',
}
TEAM_NEGATORS = ('不', '不用', '不需要', '不想', '不要', '取消', '停止', '不找')
TEAM_TARGETS = ('组队', '匹配', '找队友')
STRONG_CONFIRM_WORDS = {'帮我匹配', '开始匹配', '确认组队', '需要匹配', '我要匹配', '帮我找队友'}
WEAK_CONFIRM_WORDS = {'好', '要', '可以', '匹配', '来', 'ok', 'yes', '行'}
CANCEL_WORDS = {'不用', '不用了', '不用了谢谢', '谢谢不用', '算了', '取消', '取消组队', '不匹配', '别发', '停止', '不找了'}
JOIN_WORDS = {'我来', '+1', '1', '我也组', '邀我', '拉我', '带我', '加我', '组我', '算我一个', '我也来', '来组队'}
SHORT_JOIN_WORDS = {'+1', '1'}
JOIN_NEGATIVE_HINTS = {'不', '别', '不要', '不想', '算了'}
JOIN_TARGET_HINTS = {'来', '组', '邀', '拉', '加', '带'}
CANCEL_COMMANDS = {'取消匹配', '取消组队', '取消组队匹配', '停止匹配', '停止组队匹配', '已取消匹配', '不找了'}
STATUS_COMMANDS = {'查看组队匹配状态'}
CLEAR_COMMANDS = {'清空组队匹配状态'}
TEAM_MATCH_BOT_TEMPLATE_SNIPPETS = [
    '需要我帮你匹配队友吗',
    '告诉我你想组队的模式和车级',
    '正在找队友喵',
    '有人一起组队吗？想加入可以发',
    '你们刚才都在找队友',
    '可以一起组队喵',
    '已开始帮你匹配队友',
    '这轮组队寻呼已结束',
    '你当前没有正在进行的组队匹配',
]


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _ensure_state_dir() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def _load_config() -> dict[str, Any]:
    return {'team_match': get_feature_config('team_match')}


def _cfg() -> dict[str, Any]:
    data = _load_config()
    return (data.get('team_match', {}) if isinstance(data, dict) else {}) or {}


def _allowed_groups() -> set[str]:
    return {str(x).strip() for x in get_groups_for_feature('team_match') if str(x).strip()}


def _enabled_for_group(group_id: str | None) -> bool:
    gid = str(group_id or '').strip()
    cfg = _cfg()
    if not bool(cfg.get('enabled', False)):
        return False
    return is_feature_enabled(gid, 'team_match')


def _minutes(name: str, default: int) -> int:
    try:
        return int(_cfg().get(name, default) or default)
    except Exception:
        return default


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat()


def _parse_iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value or ''))
    except Exception:
        return None


def _key(group_id: str | None, user_id: str | None) -> str:
    return f'{str(group_id or "").strip()}:{str(user_id or "").strip()}'


def _load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_json(path: Path, data: dict[str, Any]) -> None:
    _ensure_state_dir()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _load_tick_status() -> dict[str, Any]:
    return _load_json(TICK_STATUS_PATH)


def _save_tick_status(data: dict[str, Any]) -> None:
    _save_json(TICK_STATUS_PATH, data)


def _load_pending() -> dict[str, Any]:
    return _load_json(PENDING_CONFIRM_PATH)


def _save_pending(data: dict[str, Any]) -> None:
    _save_json(PENDING_CONFIRM_PATH, data)


def _load_active() -> dict[str, Any]:
    return _load_json(ACTIVE_REQUESTS_PATH)


def _save_active(data: dict[str, Any]) -> None:
    _save_json(ACTIVE_REQUESTS_PATH, data)


def _load_passive() -> dict[str, Any]:
    return _load_json(PASSIVE_CANDIDATES_PATH)


def _save_passive(data: dict[str, Any]) -> None:
    _save_json(PASSIVE_CANDIDATES_PATH, data)


def _load_seen_messages() -> dict[str, Any]:
    return _load_json(SEEN_MESSAGES_PATH)


def _save_seen_messages(data: dict[str, Any]) -> None:
    _save_json(SEEN_MESSAGES_PATH, data)


def _load_outbound_dedupe() -> dict[str, Any]:
    return _load_json(OUTBOUND_DEDUPE_PATH)


def _save_outbound_dedupe(data: dict[str, Any]) -> None:
    _save_json(OUTBOUND_DEDUPE_PATH, data)


def _normalize_reply_text(text: str) -> str:
    return ' '.join(str(text or '').strip().lower().split())


def _outbound_dedupe_key(group_id: str, user_id: str, send_source: str, text: str) -> str:
    if str(send_source or '').strip() == 'confirm_prompt':
        return f"{str(group_id or '').strip()}:{str(user_id or '').strip()}:confirm_prompt"
    return f"{str(group_id or '').strip()}:{str(user_id or '').strip()}:{str(send_source or '').strip()}:{_normalize_reply_text(text)}"


def _should_suppress_outbound_duplicate(group_id: str, user_id: str, send_source: str, text: str, ttl_seconds: int = 600) -> bool:
    if send_source != 'confirm_prompt' or not user_id:
        return False
    key = _outbound_dedupe_key(group_id, user_id, send_source, text)
    data = _load_outbound_dedupe()
    now = _now()
    changed = False
    for k, v in list(data.items()):
        ts = _parse_iso(str((v or {}).get('sent_at') or '')) if isinstance(v, dict) else None
        if (not ts) or (now - ts).total_seconds() > ttl_seconds:
            data.pop(k, None)
            changed = True
    item = data.get(key) if isinstance(data.get(key), dict) else {}
    ts = _parse_iso(str(item.get('sent_at') or '')) if item else None
    if ts and (now - ts).total_seconds() <= ttl_seconds:
        if changed:
            _save_outbound_dedupe(data)
        return True
    data[key] = {
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'send_source': str(send_source or ''),
        'text_norm': _normalize_reply_text(text),
        'sent_at': _iso(now),
    }
    _save_outbound_dedupe(data)
    return False


def _seen_key(group_id: str, message_id: str) -> str:
    return f"{str(group_id or '').strip()}:{str(message_id or '').strip()}"


def _seen_message_exists(group_id: str, message_id: str) -> bool:
    if not message_id:
        return False
    return _seen_key(group_id, message_id) in _load_seen_messages()


def _mark_seen_message(group_id: str, message_id: str, user_id: str) -> None:
    if not message_id:
        return
    seen = _load_seen_messages()
    seen[_seen_key(group_id, message_id)] = {'group_id': group_id, 'message_id': message_id, 'user_id': user_id, 'seen_at': _iso()}
    if len(seen) > 5000:
        keys = sorted(seen.keys(), key=lambda k: str((seen.get(k) or {}).get('seen_at') or ''))
        for k in keys[:len(seen) - 5000]:
            seen.pop(k, None)
    _save_seen_messages(seen)


def _acquire_team_lock() -> tuple[bool, int | None]:
    _ensure_state_dir()
    try:
        fd = os.open(str(TEAM_MATCH_LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode('utf-8'))
        return True, fd
    except FileExistsError:
        return False, None


def _release_team_lock(fd: int | None) -> None:
    try:
        if fd is not None:
            os.close(fd)
    except Exception:
        pass
    try:
        if TEAM_MATCH_LOCK_PATH.exists():
            TEAM_MATCH_LOCK_PATH.unlink()
    except Exception:
        pass


def _append_history(entry: dict[str, Any]) -> None:
    _ensure_state_dir()
    with MATCH_HISTORY_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')


def _history_entries() -> list[dict[str, Any]]:
    if not MATCH_HISTORY_PATH.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in MATCH_HISTORY_PATH.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except Exception:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def _cleanup_expired() -> dict[str, int]:
    now = _now()
    counts = {'pending_confirm': 0, 'active_requests': 0, 'passive_candidates': 0}
    for loader, saver in [(_load_pending, _save_pending), (_load_active, _save_active), (_load_passive, _save_passive)]:
        data = loader()
        changed = False
        label = 'pending_confirm'
        if loader is _load_active:
            label = 'active_requests'
        elif loader is _load_passive:
            label = 'passive_candidates'
        for key, item in list(data.items()):
            expires_at = _parse_iso(str((item or {}).get('expires_at') or ''))
            if expires_at and now > expires_at:
                data.pop(key, None)
                changed = True
                counts[label] += 1
        if changed:
            saver(data)
    return counts


def _recent_history(minutes: int, *, event_types: set[str] | None = None, group_id: str = '', user_id: str = '', pair_key: str = '') -> list[dict[str, Any]]:
    cutoff = _now() - timedelta(minutes=minutes)
    result: list[dict[str, Any]] = []
    for item in _history_entries():
        created = _parse_iso(str(item.get('created_at') or ''))
        if not created or created < cutoff:
            continue
        if event_types and str(item.get('event') or '') not in event_types:
            continue
        if group_id and str(item.get('group_id') or '') != group_id:
            continue
        if user_id and str(item.get('user_id') or '') != user_id:
            continue
        if pair_key and str(item.get('pair_key') or '') != pair_key:
            continue
        result.append(item)
    return result


def _pair_key(group_id: str, user_a: str, user_b: str) -> str:
    a, b = sorted([str(user_a or ''), str(user_b or '')])
    return f'{group_id}:{a}:{b}'


def _group_message_cooldown_hit(group_id: str) -> bool:
    return False


def _user_cooldown_hit(group_id: str, user_id: str) -> bool:
    return False


def _recent_confirm_prompt_sent(group_id: str, user_id: str) -> bool:
    return False


def _pair_recent(group_id: str, user_a: str, user_b: str) -> bool:
    return bool(_recent_history(_minutes('match_window_minutes', 60), event_types={'pair'}, pair_key=_pair_key(group_id, user_a, user_b)))


def _timer_enabled() -> bool:
    home = Path(os.path.expanduser('~'))
    return (home / '.config/systemd/user/timers.target.wants' / SYSTEMD_TIMER_NAME).exists()


def _compute_next_due_invite_at(group_id: str | None = None) -> str:
    now = _now()
    interval = _minutes('invite_interval_minutes', 3)
    max_invites = int(_cfg().get('max_invites_per_request', 5) or 5)
    candidates: list[datetime] = []
    for item in _load_active().values():
        item_group_id = str(item.get('group_id') or '').strip()
        if group_id and item_group_id != str(group_id).strip():
            continue
        if item_group_id not in _allowed_groups():
            continue
        expires_at = _parse_iso(str(item.get('expires_at') or ''))
        if expires_at and expires_at <= now:
            continue
        invite_count = int(item.get('invite_count', 0) or 0)
        if invite_count >= max_invites:
            continue
        last_invite_at = _parse_iso(str(item.get('last_invite_at') or ''))
        due_at = last_invite_at + timedelta(minutes=interval) if last_invite_at else now
        if expires_at and due_at > expires_at:
            continue
        candidates.append(due_at)
    if not candidates:
        return ''
    return min(candidates).isoformat()


def _send_group_text(group_id: str, text: str, mention_user_ids: list[str] | None = None, *, dry_run: bool = False, send_source: str = 'unknown', user_id: str = '', message_id: str = '', state_key: str = '') -> bool:
    if _should_suppress_outbound_duplicate(group_id, user_id, send_source, text, ttl_seconds=600):
        _log('team_match_outbound_duplicate_suppressed', {
            'send_source': str(send_source or 'unknown'),
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
            'state_key': str(state_key or ''),
            'text_preview': str(text or '')[:120],
        })
        return True
    _log('team_match_outbound_prepared', {
        'send_source': str(send_source or 'unknown'),
        'group_id': str(group_id or ''),
        'user_id': str(user_id or ''),
        'message_id': str(message_id or ''),
        'state_key': str(state_key or ''),
        'text_preview': str(text or '')[:120],
        'dry_run': bool(dry_run),
    })
    if dry_run:
        return True
    mention_ids = [str(x) for x in (mention_user_ids or []) if str(x).strip()]
    segments: list[dict[str, Any]] = []
    for idx, uid in enumerate(mention_ids):
        segments.append({'type': 'at', 'data': {'qq': uid}})
        if idx < len(mention_ids) - 1:
            segments.append({'type': 'text', 'data': {'text': ' '}})
    content_text = str(text or '').strip()
    if content_text:
        segments.append({'type': 'text', 'data': {'text': f' {content_text}' if mention_ids else content_text}})
    res = send_group_segments(group_id, segments, source=f'team_match_{str(send_source or "unknown")}')
    return bool(res.get('success', False))


def _clean_text(content: str) -> str:
    return ' '.join(str(content or '').strip().lower().split())


def _legion_code_from_text(content: str) -> str:
    text = str(content or '').strip()
    m = re.match(r'^([A-Za-z])\s*团', text, flags=re.IGNORECASE)
    if not m:
        return ''
    return f'{m.group(1).upper()}团'


def _strip_leading_legion_prefix(content: str) -> str:
    return re.sub(r'^[A-Za-z]\s*团\s*', '', str(content or '').strip(), count=1, flags=re.IGNORECASE).strip()


def _is_division_prefixed_team_request(content: str) -> bool:
    if not _legion_code_from_text(content):
        return False
    rest = _clean_text(_strip_leading_legion_prefix(content))
    return rest in {'组队', '来组队', '找队友', '开黑', '双排', '三排', '匹配'}


def is_team_match_bot_template(content: str) -> bool:
    text = str(content or '').strip()
    if not text:
        return False
    return any(snippet in text for snippet in TEAM_MATCH_BOT_TEMPLATE_SNIPPETS)


def _is_self_message(user_id: str, context: dict[str, Any] | None = None) -> bool:
    ctx = context or {}
    uid = str(user_id or '').strip()
    self_id = str(ctx.get('self_id') or '').strip()
    sender = ctx.get('sender') if isinstance(ctx.get('sender'), dict) else {}
    sender_user_id = str(sender.get('user_id') or sender.get('id') or '').strip()
    source = str(ctx.get('source') or ctx.get('message_source') or '').strip().lower()
    if uid and is_bot_user_id(uid):
        return True
    if uid and self_id and uid == self_id:
        return True
    if sender_user_id and is_bot_user_id(sender_user_id):
        return True
    if source == 'outbound_echo':
        return True
    return False


def _clean_user_text_for_team_match(content: str, context: dict[str, Any] | None = None) -> str:
    text = str(content or '').strip()
    ctx = context or {}
    quoted = ctx.get('quoted_message') if isinstance(ctx.get('quoted_message'), dict) else {}
    quoted_text = str(quoted.get('text') or ctx.get('quoted_text') or '').strip()
    stripped = text
    if quoted_text and quoted_text in stripped:
        stripped = stripped.replace(quoted_text, ' ')
    stripped = re.sub(r'\[CQ:reply,[^\]]*\]', ' ', stripped)
    stripped = re.sub(r'^>.*$', ' ', stripped, flags=re.MULTILINE)
    for snippet in TEAM_MATCH_BOT_TEMPLATE_SNIPPETS:
        if snippet in stripped:
            stripped = stripped.replace(snippet, ' ')
    stripped = ' '.join(stripped.split()).strip()
    if stripped != text:
        _log('team_match_quote_removed', {'content_preview': text[:120], 'clean_content_preview': stripped[:120]})
    _log('team_match_clean_user_text', {'content_preview': text[:120], 'clean_content_preview': stripped[:120]})
    return stripped


def is_team_request_message(content: str) -> bool:
    text = _clean_text(content)
    if not text:
        return False
    if _is_division_prefixed_team_request(content):
        return True
    if any(term in text for term in NEGATIVE_TERMS):
        return False
    if any(k in text for k in ['platoon', '组队胜率', '组排胜率', '组队数据', '组排数据']):
        return False
    if any(k in text for k in ['胜率', '数据', '战绩', '统计', '分析', '查看', '看一下', '查一下', '查', '评价', '怎么样', '会怎么样']) and any(t in text for t in ['组队', '组排', 'platoon']):
        return False
    if any(p in text for p in [
        '组队会怎么样', '组队怎么样', '组队好不好', '组队行不行', '组队合适吗', '组队强不强', '组队怎么打',
        '组队思路', '组队建议', '组队需要注意', '评价', '分析', '讲讲', '说说',
    ]):
        return False
    if re.search(r'(跟|和)\s*(@?\S+)?\s*组队', text):
        if any(q in text for q in ['怎么样', '会怎么样', '好不好', '行不行', '合适吗', '强不强', '怎么打', '思路', '建议', '注意']):
            return False
    if text in {'组队', '一起', '匹配', '玩', '来'}:
        return False
    return any(term in text for term in [item.lower() for item in TRIGGER_TERMS])


def is_team_match_keyword_message(content: str, context: dict[str, Any] | None = None) -> bool:
    """Return True for non-mutating team-match keyword hits that should be reviewed by QQMA."""
    text = _clean_text(content)
    if not text or is_team_match_bot_template(str(content or '')):
        return False
    ctx = context or {}
    group_id = str(ctx.get('group_id') or '').strip()
    user_id = str(ctx.get('user_id') or '').strip()
    active_exists = bool(
        group_id
        and (
            bool(_active_requests_for_group(group_id, user_id))
            or bool(_load_pending().get(_key(group_id, user_id)))
            or bool(_load_passive().get(_key(group_id, user_id)))
        )
    )
    if is_team_request_message(text):
        return True
    if _is_division_prefixed_team_request(content):
        return True
    if text in {item.lower() for item in CANCEL_COMMANDS | STATUS_COMMANDS | CLEAR_COMMANDS}:
        return True
    if text in {'组队', '找队友', '开黑', '双排', '三排', '来组队', '组队匹配'}:
        return True
    join_hit, _ = _is_join_candidate_message(text, has_active_request=active_exists)
    if join_hit:
        return True
    if active_exists and (_is_confirm_message(text) or _has_team_cancel_intent(text) or _has_team_negative_intent(text)):
        return True
    return False


def _is_strong_confirm_message(content: str) -> bool:
    text = _clean_text(content)
    return text in {item.lower() for item in STRONG_CONFIRM_WORDS}


def _is_weak_confirm_message(content: str) -> bool:
    text = _clean_text(content)
    return text in {item.lower() for item in WEAK_CONFIRM_WORDS}


def _is_short_weak_confirm_message(content: str) -> bool:
    text = _clean_text(content)
    if text not in {item.lower() for item in WEAK_CONFIRM_WORDS}:
        return False
    return len(text) <= 6 and (' ' not in text)


def _is_pending_confirm_related_message(content: str) -> tuple[bool, str, str, str]:
    text = _clean_text(content)
    if not text:
        return False, '', '', ''
    mode, tier = _extract_mode_tier(text)
    strong_ok = _is_strong_confirm_message(text)
    weak_ok = _is_short_weak_confirm_message(text)
    if strong_ok:
        return True, mode, tier, 'strong_confirm'
    if weak_ok:
        return True, mode, tier, 'weak_confirm_short'
    if mode:
        return True, mode, tier, 'mode_or_tier'
    if tier and any(k in text for k in ['组队', '匹配', '排位', '娱乐']):
        return True, mode, tier, 'tier_with_team_semantics'
    return False, '', '', 'unrelated_to_team_confirm'


def _is_confirm_message(content: str) -> bool:
    return _is_strong_confirm_message(content) or _is_weak_confirm_message(content)


def _is_reply_to_confirm_prompt(context: dict[str, Any] | None = None) -> bool:
    ctx = context or {}
    quoted = ctx.get('quoted_message') if isinstance(ctx.get('quoted_message'), dict) else {}
    qtext = str(quoted.get('text') or ctx.get('quoted_text') or '').strip()
    return '需要我帮你匹配队友吗' in qtext


def _is_cancel_message(content: str) -> bool:
    text = _clean_text(content)
    return text in {item.lower() for item in CANCEL_WORDS}


def _is_join_message(content: str) -> bool:
    text = _clean_text(content)
    return text in {item.lower() for item in JOIN_WORDS}


def _has_join_negative_guard(content: str) -> bool:
    text = _clean_text(content)
    if not text:
        return False
    if any(neg in text for neg in JOIN_NEGATIVE_HINTS) and any(t in text for t in JOIN_TARGET_HINTS):
        return True
    return False


def _is_join_candidate_message(content: str, *, has_active_request: bool) -> tuple[bool, str]:
    text = _clean_text(content)
    if not text:
        return False, ''
    if any(k in text for k in ['platoon', '组队胜率', '组排胜率', '组队数据', '组排数据', '胜率', '数据', '战绩', '统计', '分析', '查看', '看一下', '查一下', '查', '评价', '怎么样', '会怎么样']):
        return False, ''
    if any(p in text for p in ['会怎么样', '怎么样', '好不好', '行不行', '怎么打', '建议', '思路', '注意', '我来看看', '来了但是不组', '不来', '不组', '别邀我']):
        return False, ''
    if re.search(r'(跟|和)\s*(@?\S+)?\s*组队', text):
        return False, ''
    if _has_join_negative_guard(text):
        return False, ''
    normalized = text.lower()
    join_words = {item.lower() for item in JOIN_WORDS}
    if normalized in join_words:
        if normalized in {w.lower() for w in SHORT_JOIN_WORDS} and not has_active_request:
            return False, ''
        return True, normalized
    if has_active_request and normalized in {'来组队', '我来组队', '一起组队'}:
        return True, normalized
    return False, ''


def _has_team_negative_intent(content: str) -> bool:
    text = _clean_text(content)
    if not text:
        return False
    if any(p in text for p in TEAM_NEGATIVE_PHRASES):
        return True
    for neg in TEAM_NEGATORS:
        for tgt in TEAM_TARGETS:
            if re.search(rf'{re.escape(neg)}.{0,8}{re.escape(tgt)}', text):
                return True
            if re.search(rf'{re.escape(tgt)}.{0,8}{re.escape(neg)}', text):
                return True
    return False


def _has_team_cancel_intent(content: str) -> bool:
    text = _clean_text(content)
    if not text:
        return False
    if any(p in text for p in TEAM_CANCEL_PHRASES):
        return True
    return bool(re.search(r'(取消|停止).{0,8}(组队|匹配|找队友)', text))


def _sender_card_from_context(ctx: dict[str, Any] | None) -> str:
    c = ctx or {}
    for key in ('sender_card', 'display_name', 'nickname'):
        value = str(c.get(key) or '').strip()
        if value:
            return value
    return ''


def _requester_display_name(item: dict[str, Any], user_id: str = '') -> str:
    for key in ('sender_card', 'display_name', 'nickname'):
        value = str((item or {}).get(key) or '').strip()
        if value:
            return value
    return str(user_id or (item or {}).get('user_id') or '').strip()


def _extract_mode_tier(content: str) -> tuple[str, str]:
    raw = str(content or '').strip()
    text = raw.lower()
    mode = ''
    tier = ''
    if any(k in text for k in ['排位', 'rating', 'rank']):
        mode = '排位模式'
    elif any(k in text for k in ['娱乐', 'fun']):
        mode = '娱乐模式'
    elif any(k in text for k in ['匹配', '随机', '标准']):
        mode = '匹配模式'

    m_num = re.search(r'([1-9]|10)\s*级', text)
    if not m_num:
        m_num = re.search(r'(?:t|tier)\s*([1-9]|10)', text)
    if not m_num:
        m_num = re.search(r'\b(10|[1-9])\b', text)
    if not m_num:
        m_cn = re.search(r'([一二三四五六七八九十])\s*级', raw)
        if m_cn:
            cn = str(m_cn.group(1) or '')
            cn_map = {'一': '1', '二': '2', '三': '3', '四': '4', '五': '5', '六': '6', '七': '7', '八': '8', '九': '9', '十': '10'}
            value = cn_map.get(cn, '')
            if value:
                tier = f"{value}级"
    if not tier:
        mx = re.search(r'\b[xX]\s*级\b', raw)
        if mx:
            tier = '10级'
    if m_num:
        tier = f"{m_num.group(1)}级"

    return mode, tier


def _active_invite_text(item: dict[str, Any]) -> str:
    count = int(item.get('invite_count', 0) or 0)
    max_invites = int(_cfg().get('max_invites_per_request', 5) or 5)
    nth = f'（第 {count + 1}/{max_invites} 次）' if count > 0 else ''
    display_name = _requester_display_name(item)
    prefix = f'{display_name} ' if display_name else ''
    lines = [f'{prefix}正在找队友喵{nth}']
    mode = str(item.get('preferred_mode') or item.get('mode') or '').strip()
    tier = str(item.get('preferred_tier') or item.get('tier') or '').strip()
    legion = str(item.get('legion_code') or item.get('division') or '').strip()
    if mode:
        lines.append(f'模式：{mode}')
    if tier:
        lines.append(f'车级：{tier}')
    if legion:
        lines.append(f'分团：{legion}')
    lines.append('想加入可回复：我来 / 邀我 / 拉我 / +1')
    return '\n'.join(lines)


def _initial_confirm_invite_text(item: dict[str, Any], user_id: str) -> str:
    max_invites = int(_cfg().get('max_invites_per_request', 5) or 5)
    interval = int(_cfg().get('invite_interval_minutes', 3) or 3)
    display_name = _requester_display_name(item, user_id)
    prefix = f'{display_name} ' if display_name else ''
    lines = [f'{prefix}已开始帮你匹配队友喵']
    mode = str(item.get('preferred_mode') or item.get('mode') or '').strip()
    tier = str(item.get('preferred_tier') or item.get('tier') or '').strip()
    legion = str(item.get('legion_code') or item.get('division') or '').strip()
    if mode:
        lines.append(f'模式：{mode}')
    if tier:
        lines.append(f'车级：{tier}')
    if legion:
        lines.append(f'分团：{legion}')
    lines.append(f'频率：每 {interval} 分钟寻呼一次，最多 {max_invites} 次')
    lines.append('想加入可回复：我来 / 邀我 / 拉我 / +1')
    return '\n'.join(lines)


def _make_active_request(group_id: str, user_id: str, mode: str, tier: str, legion: str, *, now_iso: str | None = None, sender_card: str = '') -> dict[str, Any]:
    stamp = now_iso or _iso()
    return {
        'group_id': group_id,
        'user_id': user_id,
        'created_at': stamp,
        'last_invite_at': stamp,
        'invite_count': 1,
        'expires_at': _iso(_now() + timedelta(minutes=_minutes('request_ttl_minutes', 30))),
        'sender_card': str(sender_card or '').strip(),
        'display_name': str(sender_card or '').strip(),
        'preferred_mode': mode,
        'preferred_tier': tier,
        'mode': mode,
        'tier': tier,
        'division': legion,
        'legion_code': legion,
    }


def _join_success_text(request: dict[str, Any], request_user_id: str, join_user_id: str) -> str:
    lines = ['匹配成功喵，可以互相拉一下。']
    mode = str(request.get('preferred_mode') or request.get('mode') or '').strip()
    tier = str(request.get('preferred_tier') or request.get('tier') or '').strip()
    legion = str(request.get('legion_code') or request.get('division') or '').strip()
    if mode:
        lines.append(f'模式：{mode}')
    if tier:
        lines.append(f'车级：{tier}')
    if legion:
        lines.append(f'分团：{legion}')
    return '\n'.join(lines)


def _active_requests_for_group(group_id: str, user_id: str) -> list[dict[str, Any]]:
    now = _now()
    rows = []
    for item in _load_active().values():
        if str(item.get('group_id') or '') != group_id:
            continue
        owner = str(item.get('user_id') or '')
        if not owner or owner == user_id:
            continue
        expires_at = _parse_iso(str(item.get('expires_at') or ''))
        if expires_at and expires_at < now:
            continue
        rows.append(item)
    rows.sort(key=lambda x: str(x.get('created_at') or ''), reverse=True)
    return rows


def _extract_non_bot_mentions(context: dict[str, Any] | None, exclude_ids: set[str] | None = None) -> list[str]:
    ctx = context or {}
    excludes = set(exclude_ids or set())
    excludes.update(bot_user_ids())
    result: list[str] = []
    for seg in (ctx.get('message_segments') or []):
        if not isinstance(seg, dict):
            continue
        if str(seg.get('type') or '') != 'at':
            continue
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        q = str(data.get('qq') or '').strip()
        if q and q not in excludes:
            result.append(q)
    return result

def _legion_code_from_context(ctx: dict[str, Any] | None) -> str:
    c = ctx or {}
    text_legion = _legion_code_from_text(str(c.get('content') or c.get('raw_text') or ''))
    if text_legion:
        return text_legion
    for k in ('sender_card', 'display_name', 'nickname'):
        v = str(c.get(k) or '').strip()
        if not v:
            continue
        try:
            parsed = parse_group_card(v)
        except Exception:
            parsed = {}
        division = str((parsed or {}).get('division') or '').strip()
        if division:
            return division
        compact = re.match(r'^([A-Za-z])\s*团', v, flags=re.IGNORECASE)
        if compact:
            return f'{compact.group(1).upper()}团'
        head = v.split()[0].strip()
        if head.endswith('团') and 1 <= len(head) <= 8:
            return head
    return ''


def _remove_user_state(group_id: str, user_id: str) -> None:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    key = _key(gid, uid)
    pending = _load_pending()
    active = _load_active()
    passive = _load_passive()

    def _purge(data: dict[str, Any]) -> int:
        removed = 0
        if key in data:
            data.pop(key, None)
            removed += 1
        for k, v in list(data.items()):
            if not isinstance(v, dict):
                continue
            if str(v.get('group_id') or '').strip() == gid and str(v.get('user_id') or '').strip() == uid:
                data.pop(k, None)
                removed += 1
        return removed

    removed_pending = _purge(pending)
    removed_active = _purge(active)
    removed_passive = _purge(passive)
    _save_pending(pending)
    _save_active(active)
    _save_passive(passive)
    _log('team_match_state_cleaned', {
        'group_id': gid,
        'user_id': uid,
        'removed_pending': removed_pending,
        'removed_active': removed_active,
        'removed_passive': removed_passive,
    })


def _find_other_passive(group_id: str, user_id: str) -> dict[str, Any] | None:
    now = _now()
    candidates = []
    for item in _load_passive().values():
        if str(item.get('group_id') or '') != group_id or str(item.get('user_id') or '') == user_id:
            continue
        expires_at = _parse_iso(str(item.get('expires_at') or ''))
        if expires_at and expires_at < now:
            continue
        candidates.append(item)
    candidates.sort(key=lambda x: str(x.get('created_at') or ''))
    return candidates[0] if candidates else None


def _notify_pair(group_id: str, user_a: str, user_b: str, *, dry_run: bool = False, reason: str = 'passive_pair') -> bool:
    if _pair_recent(group_id, user_a, user_b):
        _log('team_match_trigger_ignored', {'group_id': group_id, 'user_id': user_a, 'matched_user_id': user_b, 'trigger_reason': 'pair_recent'})
        return False
    request = _load_active().get(_key(group_id, user_a)) if reason == 'active_join' else None
    text = '你们刚才都在找队友，可以一起组队喵。' if reason == 'passive_pair' else _join_success_text(request or {}, user_a, user_b)
    ok = _send_group_text(group_id, text, [user_a, user_b], dry_run=dry_run, send_source='passive_pair_notify', user_id=user_a, state_key=_key(group_id, user_a))
    if ok:
        _append_history({'event': 'pair', 'created_at': _iso(), 'group_id': group_id, 'user_id': user_a, 'matched_user_id': user_b, 'pair_key': _pair_key(group_id, user_a, user_b), 'reason': reason})
        _append_history({'event': 'outbound', 'created_at': _iso(), 'group_id': group_id, 'user_id': user_a, 'matched_user_id': user_b, 'reason': reason})
        _log('team_match_pair_found', {'group_id': group_id, 'user_id': user_a, 'matched_user_id': user_b, 'trigger_reason': reason})
        _log('team_match_pair_notified', {'group_id': group_id, 'user_id': user_a, 'matched_user_id': user_b, 'trigger_reason': reason})
        _remove_user_state(group_id, user_a)
        _remove_user_state(group_id, user_b)
        remaining = []
        for item in _load_active().values():
            if not isinstance(item, dict):
                continue
            gid = str(item.get('group_id') or '').strip()
            uid = str(item.get('user_id') or '').strip()
            if gid == str(group_id or '').strip() and uid in {str(user_a or '').strip(), str(user_b or '').strip()}:
                remaining.append(uid)
        if remaining:
            _log('team_match_pair_cleanup_incomplete', {'group_id': group_id, 'user_a': user_a, 'user_b': user_b, 'remaining_active_users': sorted(set(remaining))})
    return ok


def _reconcile_active_after_tick(initial_active: dict[str, Any], tick_active: dict[str, Any], removed_keys: set[str]) -> dict[str, Any]:
    latest = _load_active()
    if not isinstance(latest, dict):
        latest = {}
    for key, value in tick_active.items():
        if key in latest:
            latest[key] = value
    for key in removed_keys:
        latest.pop(key, None)
    return latest


def team_match_tick(*, dry_run: bool = False) -> dict[str, Any]:
    started_at = _iso()
    _log('team_match_tick_started', {'started_at': started_at, 'dry_run': dry_run})
    expired = _cleanup_expired()
    expired_cleaned = sum(expired.values())
    if expired_cleaned:
        _log('team_match_tick_expired_cleaned', {'started_at': started_at, 'expired': expired, 'expired_cleaned': expired_cleaned})
    now = _now()
    interval = _minutes('invite_interval_minutes', 3)
    max_invites = int(_cfg().get('max_invites_per_request', 5) or 5)
    active = _load_active()
    initial_active = dict(active)
    due_invites = 0
    sent = 0
    failed = 0
    active_groups = {str(item.get('group_id') or '').strip() for item in active.values() if isinstance(item, dict)}
    for group_id in sorted(active_groups):
        if not _enabled_for_group(group_id):
            for item in active.values():
                if str((item or {}).get('group_id') or '').strip() == group_id:
                    _log('team_match_tick_group_not_allowed', {'group_id': group_id, 'user_id': str((item or {}).get('user_id') or '')})
    removed_keys: set[str] = set()
    for key, item in list(active.items()):
        if not isinstance(item, dict):
            continue
        group_id = str(item.get('group_id') or '').strip()
        user_id = str(item.get('user_id') or '').strip()
        if not _enabled_for_group(group_id):
            continue
        invite_count = int(item.get('invite_count', 0) or 0)
        expires_at = _parse_iso(str(item.get('expires_at') or ''))
        if expires_at and expires_at <= now:
            active.pop(key, None)
            removed_keys.add(key)
            expired_cleaned += 1
            _log('team_match_tick_request_expired', {'group_id': group_id, 'user_id': user_id, 'invite_count': invite_count, 'max_invites': max_invites, 'last_invite_at': str(item.get('last_invite_at') or ''), 'next_due_invite_at': '', 'now': _iso(now), 'due': False, 'reason': 'expired'})
            continue
        if invite_count >= max_invites:
            active.pop(key, None)
            removed_keys.add(key)
            expired_cleaned += 1
            _log('team_match_tick_max_invites_reached', {'group_id': group_id, 'user_id': user_id, 'invite_count': invite_count, 'max_invites': max_invites, 'last_invite_at': str(item.get('last_invite_at') or ''), 'next_due_invite_at': '', 'now': _iso(now), 'due': False, 'reason': 'max_reached'})
            continue
        last_invite_at = _parse_iso(str(item.get('last_invite_at') or ''))
        created_at = _parse_iso(str(item.get('created_at') or ''))
        base_time = last_invite_at or created_at
        next_due = (base_time + timedelta(minutes=interval)) if base_time else now
        due = now >= next_due
        _log('team_match_tick_active_request_checked', {
            'group_id': group_id,
            'user_id': user_id,
            'invite_count': invite_count,
            'max_invites': max_invites,
            'last_invite_at': str(item.get('last_invite_at') or ''),
            'next_due_invite_at': _iso(next_due),
            'now': _iso(now),
            'due': due,
            'reason': 'due' if due else 'not_due',
        })
        if not due:
            _log('team_match_tick_invite_not_due', {'group_id': group_id, 'user_id': user_id, 'invite_count': invite_count, 'max_invites': max_invites, 'last_invite_at': str(item.get('last_invite_at') or ''), 'next_due_invite_at': _iso(next_due), 'now': _iso(now), 'due': False, 'reason': 'not_due'})
            continue
        if _group_message_cooldown_hit(group_id):
            _log('team_match_tick_invite_blocked_by_cooldown', {'group_id': group_id, 'user_id': user_id, 'invite_count': invite_count, 'max_invites': max_invites, 'last_invite_at': str(item.get('last_invite_at') or ''), 'next_due_invite_at': _iso(next_due), 'now': _iso(now), 'due': True, 'reason': 'cooldown'})
            continue
        due_invites += 1
        _log('team_match_tick_due_invite_found', {'group_id': group_id, 'user_id': user_id, 'invite_count': invite_count, 'max_invites': max_invites, 'last_invite_at': str(item.get('last_invite_at') or ''), 'next_due_invite_at': _iso(next_due), 'now': _iso(now), 'due': True, 'reason': 'due', 'dry_run': dry_run})
        ok = _send_group_text(group_id, _active_invite_text(item), [], dry_run=dry_run, send_source='active_tick_invite', user_id=user_id, state_key=key)
        if ok:
            item['last_invite_at'] = _iso()
            item['invite_count'] = invite_count + 1
            active[key] = item
            sent += 1
            _append_history({'event': 'outbound', 'created_at': _iso(), 'group_id': group_id, 'user_id': user_id, 'reason': 'active_invite', 'invite_count': item['invite_count']})
            _log('team_match_tick_invite_sent', {'group_id': group_id, 'user_id': user_id, 'invite_count': item['invite_count'], 'max_invites': max_invites, 'last_invite_at': str(item.get('last_invite_at') or ''), 'next_due_invite_at': _iso(_parse_iso(str(item.get('last_invite_at') or '')) + timedelta(minutes=interval)) if _parse_iso(str(item.get('last_invite_at') or '')) else '', 'now': _iso(now), 'due': True, 'reason': 'sent', 'dry_run': dry_run})
        else:
            failed += 1
            _log('team_match_tick_invite_failed', {'group_id': group_id, 'user_id': user_id, 'invite_count': invite_count + 1, 'dry_run': dry_run})
    reconciled_active = _reconcile_active_after_tick(initial_active, active, removed_keys)
    _save_active(reconciled_active)
    summary = {
        'active_count': len(reconciled_active),
        'due_invites': due_invites,
        'sent': sent,
        'failed': failed,
        'expired_cleaned': expired_cleaned,
        'last_tick_at': _iso(),
        'next_due_invite_at': _compute_next_due_invite_at(),
        'timer_enabled': _timer_enabled(),
    }
    _save_tick_status(summary)
    _log('team_match_tick_summary', summary)
    _log('team_match_tick_finished', {'started_at': started_at, **summary})
    return summary


def maybe_process_team_match_due_tasks(context: dict[str, Any] | None = None) -> None:
    ctx = context or {}
    group_id = str(ctx.get('group_id') or '').strip()
    if not _enabled_for_group(group_id):
        return
    dry_run = bool(ctx.get('dry_run', False))
    _cleanup_expired()
    if _group_message_cooldown_hit(group_id):
        return
    now = _now()
    pending = _load_pending()
    for key, item in list(pending.items()):
        if str(item.get('group_id') or '') != group_id:
            continue
        if item.get('confirm_prompt_sent') or item.get('prompt_sent'):
            continue
        expires_at = _parse_iso(str(item.get('expires_at') or ''))
        if expires_at and expires_at < now:
            pending.pop(key, None)
            continue
        user_id = str(item.get('user_id') or '')
        if _recent_confirm_prompt_sent(group_id, user_id):
            item['prompt_sent'] = True
            item['prompt_sent_at'] = _iso()
            item['confirm_prompt_sent'] = True
            item['confirm_prompt_sent_at'] = _iso()
            item['confirm_prompt_message_id'] = str(item.get('message_id') or '')
            pending[key] = item
            _save_pending(pending)
            _log('team_match_confirm_prompt_deduped', {'group_id': group_id, 'user_id': user_id, 'reason': 'recent_confirm_prompt'})
            return
        if _user_cooldown_hit(group_id, user_id):
            _log('team_match_rate_limited', {'group_id': group_id, 'user_id': user_id, 'cooldown_reason': 'user_before_confirm'})
            return
        if _group_message_cooldown_hit(group_id):
            _log('team_match_group_cooldown_skip_prompt', {'group_id': group_id, 'user_id': user_id})
            return
        latest_pending = _load_pending()
        latest_item = latest_pending.get(key) if isinstance(latest_pending.get(key), dict) else None
        if not isinstance(latest_item, dict):
            return
        if latest_item.get('confirm_prompt_sent') or latest_item.get('prompt_sent'):
            _log('team_match_confirm_prompt_already_sent_skip', {'group_id': group_id, 'user_id': user_id, 'message_id': str(latest_item.get('message_id') or '')})
            return

        # lifecycle idempotency: mark sent BEFORE outbound to prevent race/duplicate send
        latest_item['prompt_sent'] = True
        latest_item['prompt_sent_at'] = _iso()
        latest_item['confirm_prompt_sent'] = True
        latest_item['confirm_prompt_sent_at'] = _iso()
        latest_item['confirm_prompt_message_id'] = str(latest_item.get('message_id') or '')
        latest_pending[key] = latest_item
        _save_pending(latest_pending)

        ok = _send_group_text(group_id, '需要我帮你匹配队友吗？告诉我你想组队的模式和车级：匹配模式 / 排位模式 / 娱乐模式和几级车？', [user_id], dry_run=dry_run, send_source='confirm_prompt', user_id=user_id, state_key=key, message_id=str(latest_item.get('message_id') or ''))
        if ok:
            _append_history({'event': 'outbound', 'created_at': _iso(), 'group_id': group_id, 'user_id': user_id, 'reason': 'confirm_prompt'})
            _log('team_match_confirm_prompt_sent', {'group_id': group_id, 'user_id': user_id})
        else:
            _log('team_match_confirm_prompt_send_failed_after_marked', {'group_id': group_id, 'user_id': user_id, 'message_id': str(latest_item.get('message_id') or '')})
        return


def observe_non_at_group_message(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ctx = context or {}
    group_id = str(ctx.get('group_id') or '').strip()
    user_id = str(ctx.get('user_id') or '').strip()
    if _is_self_message(user_id, ctx):
        _log('team_match_self_message_ignored', {'group_id': group_id, 'user_id': user_id, 'message_id': str(ctx.get('message_id') or '')})
        return None
    if not _enabled_for_group(group_id) or not user_id or is_bot_user_id(user_id):
        return None
    dry_run = bool(ctx.get('dry_run', False))
    _cleanup_expired()
    raw_text = str(content or '').strip()
    if is_team_match_bot_template(raw_text):
        _log('team_match_bot_template_ignored', {'group_id': group_id, 'user_id': user_id, 'message_id': str(ctx.get('message_id') or ''), 'content_preview': raw_text[:120]})
        return None
    text = _clean_user_text_for_team_match(raw_text, ctx)
    if not text:
        return None
    if is_team_match_bot_template(text):
        _log('team_match_bot_template_ignored', {'group_id': group_id, 'user_id': user_id, 'message_id': str(ctx.get('message_id') or ''), 'content_preview': text[:120]})
        return None
    message_id = str(ctx.get('message_id') or '').strip()

    locked, lock_fd = _acquire_team_lock()
    if not locked:
        _log('team_match_lock_skip', {'group_id': group_id, 'user_id': user_id, 'message_id': message_id})
        return {'handled': True, 'action': 'lock_skip'}

    try:
        if message_id and _seen_message_exists(group_id, message_id):
            _log('team_match_duplicate_message_skipped', {'group_id': group_id, 'user_id': user_id, 'message_id': message_id})
            return {'handled': True, 'action': 'duplicate_message'}

        pending = _load_pending()
        active = _load_active()
        passive = _load_passive()
        key = _key(group_id, user_id)

        cancel_intent = _has_team_cancel_intent(text) or _is_cancel_message(text)
        negative_intent = _has_team_negative_intent(text)
        if cancel_intent:
            _log('team_match_cancel_intent_detected', {'group_id': group_id, 'user_id': user_id, 'content_preview': text[:120], 'reason': 'cancel_intent'})
        elif negative_intent:
            _log('team_match_negative_intent_detected', {'group_id': group_id, 'user_id': user_id, 'content_preview': text[:120], 'reason': 'negative_intent'})

        if cancel_intent or negative_intent:
            if key in pending or key in active or key in passive:
                _remove_user_state(group_id, user_id)
                if cancel_intent and not _group_message_cooldown_hit(group_id):
                    _send_group_text(group_id, '好的，已取消这次组队匹配喵。', [user_id], dry_run=dry_run, send_source='cancel', user_id=user_id, state_key=key, message_id=message_id)
                    _append_history({'event': 'outbound', 'created_at': _iso(), 'group_id': group_id, 'user_id': user_id, 'reason': 'cancel'})
                _log('team_match_cancelled', {'group_id': group_id, 'user_id': user_id, 'reason': 'cancel_intent' if cancel_intent else 'negative_intent'})
                return {'handled': True, 'action': 'cancelled'}
            _log('team_match_trigger_suppressed_negative', {'group_id': group_id, 'user_id': user_id, 'content_preview': text[:120], 'reason': 'cancel_intent' if cancel_intent else 'negative_intent'})
            return {'handled': False, 'action': 'suppressed_negative'}

        active_candidates = _active_requests_for_group(group_id, user_id)
        join_candidate, join_trigger_word = _is_join_candidate_message(text, has_active_request=bool(active_candidates))
        if _has_join_negative_guard(text):
            _log('team_match_join_rejected_negative', {'group_id': group_id, 'join_user_id': user_id, 'request_user_id': '', 'trigger_word': '', 'active_request_count': len(active_candidates)})
            return {'handled': False, 'action': 'join_rejected_negative'}
        if join_candidate:
            _log('team_match_join_candidate_detected', {'group_id': group_id, 'join_user_id': user_id, 'request_user_id': '', 'trigger_word': join_trigger_word, 'active_request_count': len(active_candidates)})
            if not active_candidates:
                _log('team_match_join_rejected_no_active_request', {'group_id': group_id, 'join_user_id': user_id, 'request_user_id': '', 'trigger_word': join_trigger_word, 'active_request_count': 0})
            else:
                mention_targets = _extract_non_bot_mentions(ctx, exclude_ids={user_id})
                selected: dict[str, Any] | None = None
                if len(active_candidates) == 1:
                    selected = active_candidates[0]
                elif mention_targets:
                    selected = next((x for x in active_candidates if str(x.get('user_id') or '') in set(mention_targets)), None)
                    if selected is None:
                        _log('team_match_active_join_ambiguous', {'group_id': group_id, 'join_user_id': user_id, 'request_user_id': '', 'trigger_text': text[:80], 'active_request_count': len(active_candidates), 'decision': 'ambiguous'})
                        return {'handled': True, 'action': 'active_join_ambiguous', 'reply': '现在有多个组队请求喵，请回复“我来 @发起人”。'}
                else:
                    _log('team_match_active_join_ambiguous', {'group_id': group_id, 'join_user_id': user_id, 'request_user_id': '', 'trigger_text': text[:80], 'active_request_count': len(active_candidates), 'decision': 'ambiguous'})
                    return {'handled': True, 'action': 'active_join_ambiguous', 'reply': '现在有多个组队请求喵，请回复“我来 @发起人”。'}

                if selected:
                    owner_id = str(selected.get('user_id') or '')
                    if owner_id == user_id:
                        _log('team_match_active_join_skipped_self', {'group_id': group_id, 'join_user_id': user_id, 'request_user_id': owner_id, 'trigger_text': text[:80], 'active_request_count': len(active_candidates), 'decision': 'self_skip'})
                        return {'handled': True, 'action': 'active_join_self_skip', 'reply': '你已经在找队友中了喵。'}
                    _log('team_match_active_join_candidate_detected', {'group_id': group_id, 'join_user_id': user_id, 'request_user_id': owner_id, 'trigger_text': text[:80], 'active_request_count': len(active_candidates), 'decision': 'matched'})
                    ok = _notify_pair(group_id, owner_id, user_id, dry_run=dry_run, reason='active_join')
                    if ok:
                        _log('team_match_join_accepted', {'group_id': group_id, 'join_user_id': user_id, 'request_user_id': owner_id, 'trigger_word': join_trigger_word, 'active_request_count': len(active_candidates)})
                        _log('team_match_active_join_matched', {'group_id': group_id, 'join_user_id': user_id, 'request_user_id': owner_id, 'trigger_text': text[:80], 'active_request_count': len(active_candidates), 'decision': 'matched'})
                        _log('team_match_new_request_suppressed_by_active_match', {'group_id': group_id, 'join_user_id': user_id, 'request_user_id': owner_id, 'trigger_text': text[:80], 'active_request_count': len(active_candidates), 'decision': 'matched'})
                        return {'handled': True, 'action': 'active_join'}

        if key in pending:
            item_existing = pending.get(key) if isinstance(pending.get(key), dict) else {}
            item_existing['last_seen_at'] = _iso()
            if text:
                item_existing['content'] = text[:120]
            pending[key] = item_existing
            _save_pending(pending)
            _log('team_match_pending_confirm_exists_skip_prompt', {'group_id': group_id, 'user_id': user_id, 'message_id': message_id})
            accepted, mode, tier, accept_reason = _is_pending_confirm_related_message(text)
            reply_ctx_ok = _is_reply_to_confirm_prompt(ctx)
            if is_team_match_bot_template(raw_text) or is_team_match_bot_template(text):
                _log('team_match_confirm_rejected_bot_template', {'group_id': group_id, 'user_id': user_id, 'message_id': message_id, 'content_preview': raw_text[:120]})
                return {'handled': True, 'action': 'confirm_rejected_bot_template'}
            if accepted:
                pending.pop(key, None)
                _save_pending(pending)
                legion = _legion_code_from_text(text) or _legion_code_from_context(ctx)
                _log('team_match_parse_mode_tier', {'group_id': group_id, 'user_id': user_id, 'mode': mode, 'tier': tier, 'division': legion, 'raw_content': text[:200]})
                now_iso = _iso()
                active[key] = _make_active_request(group_id, user_id, mode, tier, legion, now_iso=now_iso, sender_card=_sender_card_from_context(ctx))
                passive.pop(key, None)
                _save_active(active)
                _save_passive(passive)
                _append_history({'event': 'outbound', 'created_at': _iso(), 'group_id': group_id, 'user_id': user_id, 'reason': 'confirmed_ack'})
                _log('team_match_confirmed', {'group_id': group_id, 'user_id': user_id, 'mode': mode, 'tier': tier})
                _log('team_match_active_created', {'group_id': group_id, 'user_id': user_id, 'mode': mode, 'tier': tier, 'division': legion, 'raw_content': text[:200], 'invite_count': 1, 'last_invite_at': now_iso})
                _log('team_match_confirm_accepted', {'group_id': group_id, 'user_id': user_id, 'content': text[:80], 'has_pending_confirm': True, 'is_reply_to_confirm_prompt': _is_reply_to_confirm_prompt(ctx), 'decision': 'accepted', 'accept_reason': accept_reason})
                if not _group_message_cooldown_hit(group_id):
                    merged_text = _initial_confirm_invite_text(active[key], user_id)
                    _send_group_text(group_id, merged_text, [], dry_run=dry_run, send_source='status', user_id=user_id, state_key=key, message_id=message_id)
                    _append_history({'event': 'outbound', 'created_at': _iso(), 'group_id': group_id, 'user_id': user_id, 'reason': 'active_invite', 'invite_count': 1})
                    _log('team_match_initial_invite_sent', {'group_id': group_id, 'user_id': user_id, 'invite_count': 1, 'dry_run': dry_run})
                return {'handled': True, 'action': 'confirmed'}
            _log('team_match_pending_confirm_ignored_unrelated', {'group_id': group_id, 'user_id': user_id, 'content_preview': text[:120], 'reason': 'unrelated_to_team_confirm'})
            _log('team_match_pending_confirm_exists_no_prompt', {'group_id': group_id, 'user_id': user_id, 'message_id': message_id})
            return {'handled': False, 'action': 'pending_exists_no_prompt'}

        if key in passive and key not in pending and key not in active:
            passive.pop(key, None)
            _save_passive(passive)
            _log('team_match_orphan_passive_cleared', {'group_id': group_id, 'user_id': user_id, 'message_id': message_id})

        if _is_weak_confirm_message(text):
            _log('team_match_weak_confirm_ignored_no_pending', {'group_id': group_id, 'user_id': user_id, 'content': text[:80], 'has_pending_confirm': False, 'is_reply_to_confirm_prompt': _is_reply_to_confirm_prompt(ctx), 'decision': 'ignored'})
            return {'handled': False, 'action': 'weak_confirm_ignored_no_pending'}

        if _is_strong_confirm_message(text):
            _log('team_match_confirm_rejected_no_context', {'group_id': group_id, 'user_id': user_id, 'content': text[:80], 'has_pending_confirm': False, 'is_reply_to_confirm_prompt': _is_reply_to_confirm_prompt(ctx), 'decision': 'ignored'})
            if not _group_message_cooldown_hit(group_id):
                _send_group_text(group_id, '你想组队的话，请告诉我模式和车级喵。', [user_id], dry_run=dry_run, send_source='status', user_id=user_id, state_key=key, message_id=message_id)
            return {'handled': True, 'action': 'confirm_without_pending_guided'}

        if _is_join_message(text) and (key in _load_active() or key in _load_pending() or key in _load_passive()):
            if not _group_message_cooldown_hit(group_id):
                _send_group_text(group_id, '你已经在找队友中了喵。', [user_id], dry_run=dry_run, send_source='status', user_id=user_id, state_key=key, message_id=message_id)
            _log('team_match_self_join_rejected', {'group_id': group_id, 'user_id': user_id})
            return {'handled': True, 'action': 'self_join_rejected'}

        if not is_team_request_message(text):
            if message_id:
                _mark_seen_message(group_id, message_id, user_id)
            _log('team_match_trigger_ignored', {'group_id': group_id, 'user_id': user_id, 'trigger_reason': 'not_team_request'})
            return {'handled': False, 'action': 'not_team_request', 'reply': ''}

        _log('team_match_trigger_detected', {'group_id': group_id, 'user_id': user_id, 'trigger_reason': 'rule_match'})

        other = _find_other_passive(group_id, user_id)
        if other:
            other_user_id = str(other.get('user_id') or '')
            if other_user_id and other_user_id != user_id:
                ok = _notify_pair(group_id, other_user_id, user_id, dry_run=dry_run, reason='passive_pair')
                if ok:
                    return {'handled': True, 'action': 'passive_pair'}

        if key in pending:
            _log('team_match_pending_confirm_exists_skip_prompt', {'group_id': group_id, 'user_id': user_id, 'message_id': message_id})
            return {'handled': True, 'action': 'pending_exists_skip_prompt'}
        if key in active or key in passive or _user_cooldown_hit(group_id, user_id):
            _log('team_match_rate_limited', {'group_id': group_id, 'user_id': user_id, 'cooldown_reason': 'user'})
            if key in active:
                msg = '你已经在匹配中喵，发“取消匹配/取消组队”可结束当前匹配。'
            else:
                msg = '你当前已有组队状态喵，先“取消匹配/取消组队”再重新发起。'
            if not _group_message_cooldown_hit(group_id):
                _send_group_text(group_id, msg, [user_id], dry_run=dry_run, send_source='status', user_id=user_id, state_key=key, message_id=message_id)
            return {'handled': True, 'action': 'rate_limited'}

        if _group_message_cooldown_hit(group_id):
            _log('team_match_group_cooldown_skip_prompt', {'group_id': group_id, 'user_id': user_id, 'message_id': message_id})
            return {'handled': True, 'action': 'group_cooldown_skip_prompt'}

        pending[key] = {
            'group_id': group_id,
            'user_id': user_id,
            'message_id': message_id,
            'content': text[:120],
            'created_at': _iso(),
            'expires_at': _iso(_now() + timedelta(minutes=5)),
            'prompt_sent': False,
            'confirm_prompt_sent': False,
            'confirm_prompt_sent_at': '',
            'confirm_prompt_message_id': '',
            'last_seen_at': _iso(),
        }
        passive[key] = {
            'group_id': group_id,
            'user_id': user_id,
            'content': text[:120],
            'created_at': _iso(),
            'expires_at': _iso(_now() + timedelta(minutes=_minutes('request_ttl_minutes', 30))),
        }
        _save_pending(pending)
        _save_passive(passive)
        if message_id:
            _mark_seen_message(group_id, message_id, user_id)
        _append_history({'event': 'trigger', 'created_at': _iso(), 'group_id': group_id, 'user_id': user_id, 'reason': 'team_request'})
        _log('team_match_passive_candidate_added', {'group_id': group_id, 'user_id': user_id})
        maybe_process_team_match_due_tasks(ctx)
        return {'handled': True, 'action': 'pending_created'}
    finally:
        _release_team_lock(lock_fd)


def start_matching_direct(content: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Direct QQMA-owned entrypoint for starting team matching without keyword heuristics."""
    ctx = context or {}
    group_id = str(ctx.get('group_id') or '').strip()
    user_id = str(ctx.get('user_id') or '').strip()
    if str(ctx.get('scene') or '') != 'group' or not _enabled_for_group(group_id) or not user_id:
        return {'handled': False, 'action': 'not_available', 'reply': ''}
    if _is_self_message(user_id, ctx):
        _log('team_match_self_message_ignored', {'group_id': group_id, 'user_id': user_id, 'message_id': str(ctx.get('message_id') or ''), 'source': 'qqma_direct'})
        return {'handled': False, 'action': 'self_message', 'reply': ''}

    dry_run = bool(ctx.get('dry_run', False))
    message_id = str(ctx.get('message_id') or '').strip()
    raw_text = str(content or ctx.get('content') or '').strip()
    text = _clean_user_text_for_team_match(raw_text, ctx)
    mode, tier = _extract_mode_tier(text)
    legion = _legion_code_from_text(text) or _legion_code_from_context(ctx)
    _cleanup_expired()

    locked, lock_fd = _acquire_team_lock()
    if not locked:
        _log('team_match_lock_skip', {'group_id': group_id, 'user_id': user_id, 'message_id': message_id, 'source': 'qqma_direct'})
        return {'handled': True, 'action': 'lock_skip', 'reply': ''}

    try:
        key = _key(group_id, user_id)
        pending = _load_pending()
        active = _load_active()
        passive = _load_passive()

        if key in active:
            _log('team_match_direct_start_existing_active', {'group_id': group_id, 'user_id': user_id, 'message_id': message_id})
            return {'handled': True, 'action': 'already_active', 'reply': '你已经在匹配中喵，发“取消匹配/取消组队”可结束当前匹配。'}

        other = _find_other_passive(group_id, user_id)
        if other:
            other_user_id = str(other.get('user_id') or '')
            if other_user_id and other_user_id != user_id:
                ok = _notify_pair(group_id, other_user_id, user_id, dry_run=dry_run, reason='passive_pair')
                if ok:
                    if message_id:
                        _mark_seen_message(group_id, message_id, user_id)
                    _log('team_match_direct_start_matched_passive', {'group_id': group_id, 'user_id': user_id, 'matched_user_id': other_user_id, 'message_id': message_id})
                    return {'handled': True, 'action': 'passive_pair', 'reply': ''}

        pending.pop(key, None)
        passive.pop(key, None)
        now_iso = _iso()
        active[key] = _make_active_request(group_id, user_id, mode, tier, legion, now_iso=now_iso, sender_card=_sender_card_from_context(ctx))
        _save_pending(pending)
        _save_active(active)
        _save_passive(passive)
        if message_id:
            _mark_seen_message(group_id, message_id, user_id)
        _append_history({'event': 'trigger', 'created_at': _iso(), 'group_id': group_id, 'user_id': user_id, 'reason': 'qqma_direct_start'})
        _log('team_match_direct_start_created', {'group_id': group_id, 'user_id': user_id, 'mode': mode, 'tier': tier, 'division': legion, 'raw_content': text[:200], 'invite_count': 1, 'last_invite_at': now_iso, 'message_id': message_id})
        if not _group_message_cooldown_hit(group_id):
            ok = _send_group_text(group_id, _initial_confirm_invite_text(active[key], user_id), [], dry_run=dry_run, send_source='qqma_direct_start', user_id=user_id, state_key=key, message_id=message_id)
            if ok:
                _append_history({'event': 'outbound', 'created_at': _iso(), 'group_id': group_id, 'user_id': user_id, 'reason': 'active_invite', 'invite_count': 1})
                _log('team_match_direct_start_invite_sent', {'group_id': group_id, 'user_id': user_id, 'invite_count': 1, 'dry_run': dry_run})
        return {'handled': True, 'action': 'direct_started', 'reply': ''}
    finally:
        _release_team_lock(lock_fd)


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    ctx = context or {}
    group_id = str(ctx.get('group_id') or '').strip()
    user_id = str(ctx.get('user_id') or '').strip()
    if str(ctx.get('scene') or '') != 'group' or not _enabled_for_group(group_id):
        return None
    text = str(content or '').strip()
    if _is_self_message(user_id, ctx):
        _log('team_match_self_message_ignored', {'group_id': group_id, 'user_id': user_id, 'message_id': str(ctx.get('message_id') or '')})
        return None
    if is_team_match_bot_template(text):
        _log('team_match_bot_template_ignored', {'group_id': group_id, 'user_id': user_id, 'message_id': str(ctx.get('message_id') or ''), 'content_preview': text[:120]})
        return None
    _cleanup_expired()
    if text in CANCEL_COMMANDS:
        key = _key(group_id, user_id)
        if key not in _load_pending() and key not in _load_active() and key not in _load_passive():
            return {'handled': True, 'reply': '你当前没有正在进行的组队匹配喵。'}
        _remove_user_state(group_id, user_id)
        return {'handled': True, 'reply': '好的，已取消这次组队匹配喵。'}
    if text in STATUS_COMMANDS:
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '查看组队匹配状态仅限团长及以上使用喵。'}
        pending_count = len(_load_pending())
        active_count = len(_load_active())
        passive_count = len(_load_passive())
        recent_pairs = len(_recent_history(_minutes('match_window_minutes', 60), event_types={'pair'}, group_id=group_id))
        tick_status = _load_tick_status()
        timer_enabled = '是' if _timer_enabled() else '否'
        last_tick_at = str(tick_status.get('last_tick_at') or '暂无')
        next_due_invite_at = str(tick_status.get('next_due_invite_at') or _compute_next_due_invite_at() or '暂无')
        return {'handled': True, 'reply': f'组队匹配状态喵：\ntimer_enabled：{timer_enabled}\nlast_tick_at：{last_tick_at}\npending_confirm：{pending_count}\nactive_requests：{active_count}\npassive_candidates：{passive_count}\nnext_due_invite_at：{next_due_invite_at}\n最近匹配次数：{recent_pairs}'}
    if text in CLEAR_COMMANDS:
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '清空组队匹配状态仅限团长及以上使用喵。'}
        _save_pending({})
        _save_active({})
        _save_passive({})
        _log('team_match_state_cleaned', {'group_id': group_id, 'user_id': user_id, 'cleared_all': True})
        return {'handled': True, 'reply': '已清空当前组队匹配状态喵。'}

    # Allow @Alyx messages to drive team_match progression as well.
    key = _key(group_id, user_id)
    mode, tier = _extract_mode_tier(text)
    pending_exists = key in _load_pending()

    cancel_intent = _has_team_cancel_intent(text) or _is_cancel_message(text)
    negative_intent = _has_team_negative_intent(text)
    if cancel_intent or negative_intent:
        reason = 'cancel_intent' if cancel_intent else 'negative_intent'
        _log('team_match_cancel_intent_detected' if cancel_intent else 'team_match_negative_intent_detected', {
            'group_id': group_id,
            'user_id': user_id,
            'content_preview': text[:120],
            'reason': reason,
        })
        if key not in _load_pending() and key not in _load_active() and key not in _load_passive():
            _log('team_match_cancel_no_active_state', {'group_id': group_id, 'user_id': user_id, 'content_preview': text[:120], 'reason': reason})
            _log('team_match_trigger_suppressed_negative', {'group_id': group_id, 'user_id': user_id, 'content_preview': text[:120], 'reason': reason})
            return {'handled': True, 'reply': '你当前没有正在进行的组队匹配喵。'}
        _remove_user_state(group_id, user_id)
        _log('team_match_cancelled', {'group_id': group_id, 'user_id': user_id, 'reason': reason})
        return {'handled': True, 'reply': '好的，已取消这次组队匹配喵。'}

    if _is_division_prefixed_team_request(text):
        return start_matching_direct(text, ctx)

    if text and (
        is_team_request_message(text)
        or _is_confirm_message(text)
        or _is_join_message(text)
        or (pending_exists and (mode or tier))
    ):
        handled = observe_non_at_group_message(text, ctx)
        if isinstance(handled, dict) and handled.get('handled'):
            return handled
    return None
