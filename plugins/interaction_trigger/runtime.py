from __future__ import annotations

import json
import os
from contextlib import contextmanager
import random
import hashlib
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from alyx_interaction_runtime.app.audit_logger import audit, safe_group_id, safe_user_id
from alyx_interaction_runtime.app.message_ids import normalize_decimal_identifier, prompt_message_id
from alyx_interaction_runtime.app.snowluma_forward_records import expand_forward_card_text
from alyx_plugin_sdk.multimodal import IMAGE_TOOL_SOURCE_LIMIT
from alyx_interaction_runtime.app.config_service import get_state_root
from alyx_interaction_runtime.app.process_locks import StateLock, try_file_lock as _try_file_lock, unlock_file as _unlock_file

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_PATH = get_state_root() / 'plugins' / 'interaction_trigger' / 'scheduler.json'
_LOCK = threading.RLock()
_STOP = threading.Event()
_WAKE = threading.Event()
_THREAD: threading.Thread | None = None
# Only reservations created in this process may be recovered automatically;
# another process sharing the state may still be submitting indefinitely.
_PROCESS_ID = uuid.uuid4().hex
_PROCESS_PID = os.getpid()
_ACTIVE_DIRECT_ADMISSIONS: set[str] = set()
_ADMISSION_LOCKS: dict[str, Any] = {}
_SHARED_STATE_LOCK = StateLock()


def _admission_lock_path(admission_id: str) -> Path:
    digest = hashlib.sha256(admission_id.encode('utf-8')).hexdigest()
    return STATE_PATH.parent / 'direct-admission-locks' / (digest + '.lock')


def _state_lock():
    return _SHARED_STATE_LOCK.hold(STATE_PATH.with_name(STATE_PATH.name + '.lock'))

_PROMPT_FRAGMENT_COLLECTOR: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None
_SELF_USER_IDS_PROVIDER: Callable[[], set[str]] | None = None
_MODEL_TASK_SUBMITTER: Callable[..., dict[str, Any]] | None = None
_MEMBER_NAME_RESOLVER: Callable[[str, str], str] | None = None
#: Process-wide authority for observed nicknames.  Every state write merges
#: this map, so a lookup made while a tick is rendering cannot be clobbered by
#: that tick's own (older) state snapshot.  It is rebound whenever STATE_PATH
#: changes (tests and instances each own one state file).
_NAME_CACHE: dict[str, dict[str, str]] = {}
_NAME_CACHE_PATH: Path | None = None


def _name_cache() -> dict[str, dict[str, str]]:
    global _NAME_CACHE, _NAME_CACHE_PATH
    if _NAME_CACHE_PATH != STATE_PATH:
        _NAME_CACHE = {}
        _NAME_CACHE_PATH = STATE_PATH
    return _NAME_CACHE

PROACTIVE_TICK_WINDOW_SECONDS = 5 * 60
PROACTIVE_TOPIC_REPLY_TTL_SECONDS = 75
TICK_SECONDS = 15
GROUP_TICK_BATCH_SIZE = 10
GROUP_TICK_PARTIAL_TIMEOUT_SECONDS = PROACTIVE_TICK_WINDOW_SECONDS
GROUP_TICK_TIMEOUT_SEAL_REASON = 'timeout_5m'
GROUP_TICK_BATCH_HISTORY_LIMIT = 100
GROUP_TICK_RETRY_BASE_SECONDS = 15
GROUP_TICK_RETRY_MAX_SECONDS = 900
GROUP_TICK_CLAIM_TTL_SECONDS = 900
GROUP_TICK_MAX_BATCHES_PER_DRAIN = 4
# 【未读群聊消息】单行 text 的上限。展开过合并转发的行要装下转发正文，
# 普通行仍按原来的 420 收着，避免转发内容把整段提示词撑爆。
TEXT_FIELD_LIMIT = 420
FORWARD_EXPANDED_TEXT_LIMIT = 900
_TOPIC_TASK = 'group_proactive_topic'


def _self_user_ids() -> set[str]:
    provider = _SELF_USER_IDS_PROVIDER
    if provider is None:
        return set()
    try:
        values = provider()
        return {normalize_decimal_identifier(value) for value in values if normalize_decimal_identifier(value)}
    except Exception as exc:
        audit('interaction_trigger_self_identity_unavailable', error_type=exc.__class__.__name__)
        return set()


def _now() -> float:
    return time.time()


def _merge_names(target: dict[str, Any], source: Any) -> dict[str, Any]:
    """Merge one nickname map into another; existing observations win."""
    if not isinstance(source, dict):
        return target
    for group_id, group in source.items():
        if not isinstance(group, dict):
            continue
        bucket = target.get(group_id)
        if not isinstance(bucket, dict):
            bucket = {}
            target[group_id] = bucket
        for user_id, name in group.items():
            text = ' '.join(str(name or '').split())[:120]
            if text and not bucket.get(user_id):
                bucket[user_id] = text
    return target


def _read_state() -> dict[str, Any]:
    try:
        if STATE_PATH.exists():
            data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                _merge_names(_name_cache(), data.get('member_names'))
                return data
    except Exception as exc:
        raise RuntimeError('interaction trigger state unreadable') from exc
    if STATE_PATH.exists():
        raise RuntimeError('interaction trigger state invalid')
    return {}


def _write_state(data: dict[str, Any]) -> None:
    # Names learned while rendering this tick belong to the same state file.
    cache = _name_cache()
    _merge_names(cache, data.get('member_names'))
    data['member_names'] = {group_id: dict(names) for group_id, names in cache.items() if names}
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(STATE_PATH)


def _safe_id(value: str | int | None) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


#: Per-group nickname memory.  One inbound event may omit `sender.nickname`
#: entirely, so the batch context falls back to the last name observed for that
#: member and, on a cold miss, to one bounded member-info lookup.
MEMBER_NAME_CACHE_LIMIT = 3000


def _member_name_map(data: dict[str, Any], group_id: str) -> dict[str, str]:
    names = data.setdefault('member_names', {})
    if not isinstance(names, dict):
        names = {}
        data['member_names'] = names
    group = names.get(group_id)
    if not isinstance(group, dict):
        group = {}
        names[group_id] = group
    return group


def _cached_member_name(data: dict[str, Any], group_id: str, user_id: str) -> str:
    if not group_id or not user_id:
        return ''
    group = (data.get('member_names') or {}).get(group_id) if isinstance(data.get('member_names'), dict) else {}
    if not isinstance(group, dict):
        return ''
    return ' '.join(str(group.get(user_id) or '').split())[:120]


def _remember_member_name(data: dict[str, Any], group_id: str, user_id: str, username: str) -> None:
    name = ' '.join(str(username or '').split())[:120]
    if not group_id or not user_id or not name:
        return
    group = _member_name_map(data, group_id)
    group.pop(user_id, None)
    group[user_id] = name
    while len(group) > MEMBER_NAME_CACHE_LIMIT:
        group.pop(next(iter(group)), None)
    cache_group = _name_cache().setdefault(group_id, {})
    cache_group.pop(user_id, None)
    cache_group[user_id] = name
    while len(cache_group) > MEMBER_NAME_CACHE_LIMIT:
        cache_group.pop(next(iter(cache_group)), None)


def resolve_member_username(
    group_id: str,
    user_id: str,
    *,
    resolver: Callable[[str, str], str] | None = None,
) -> str:
    """Return a stable nickname for one group member.

    The cache answers repeat lookups; a cold miss asks the configured resolver
    (the SDK's member-info fact) exactly once so a message that arrives without
    `sender.nickname` still carries a name into the batch context.
    """
    gid, uid = _safe_id(group_id), normalize_decimal_identifier(user_id)
    if not gid or not uid:
        return ''
    with _state_lock():
        cached = _cached_member_name(_read_state(), gid, uid)
    if cached:
        return cached
    lookup = resolver or _MEMBER_NAME_RESOLVER
    if lookup is None:
        return ''
    try:
        name = str(lookup(gid, uid) or '').strip()
    except Exception as exc:
        audit('interaction_trigger_member_name_lookup_failed', group_id=safe_group_id(gid), user_id=safe_user_id(uid), error_type=exc.__class__.__name__)
        return ''
    if not name:
        audit('interaction_trigger_member_name_unavailable', group_id=safe_group_id(gid), user_id=safe_user_id(uid))
        return ''
    with _state_lock():
        data = _read_state()
        _remember_member_name(data, gid, uid, name)
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(_now()))
        try:
            _write_state(data)
        except Exception as exc:
            audit('interaction_trigger_member_name_cache_write_failed', error_type=exc.__class__.__name__)
    audit('interaction_trigger_member_name_resolved', group_id=safe_group_id(gid), user_id=safe_user_id(uid), chars=len(name))
    return ' '.join(name.split())[:120]


def member_name_map(group_id: str) -> dict[str, str]:
    """Read the cached nickname map for one group (one state read per render)."""
    gid = _safe_id(group_id)
    if not gid:
        return {}
    state = _read_state()
    names = state.get('member_names') if isinstance(state.get('member_names'), dict) else {}
    group = names.get(gid)
    if not isinstance(group, dict):
        return {}
    return {str(key): str(value) for key, value in group.items() if str(value).strip()}


def cached_member_username(group_id: str, user_id: str) -> str:
    """Cache-only nickname read: never performs I/O on the ingress path."""
    gid, uid = _safe_id(group_id), normalize_decimal_identifier(user_id)
    if not gid or not uid:
        return ''
    with _state_lock():
        return _cached_member_name(_read_state(), gid, uid)


def fill_member_names(group_id: str, entries: list[dict[str, Any]], *, budget: int = 3) -> None:
    """Fill missing `username` values in place, with a bounded lookup budget.

    Rendering happens on the trigger thread, never on the ingress request, so a
    cold miss may read member info once; the result is cached for every later
    batch line.
    """
    remaining = max(0, int(budget))
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if str(entry.get('username') or '').strip():
            continue
        user_id = str(entry.get('user_id') or '').strip()
        message_id = str(entry.get('message_id') or '').strip()
        if not user_id or not message_id:
            continue
        name = cached_member_username(group_id, user_id)
        if not name and remaining > 0:
            remaining -= 1
            name = resolve_member_username(group_id, user_id)
        if name:
            entry['username'] = name


def nickname_from_member_response(response: Any) -> str:
    """Normalize one SnowLuma member-info response into an account nickname."""
    if not isinstance(response, dict):
        return ''
    body = response.get('body') if isinstance(response.get('body'), dict) else response.get('data')
    while isinstance(body, dict) and isinstance(body.get('data'), dict) and 'nickname' not in body:
        body = body['data']
    data = body if isinstance(body, dict) else {}
    return ' '.join(str(data.get('nickname') or data.get('nick') or data.get('user_name') or '').split())[:120]



def configure(
    config: dict[str, Any] | None = None,
    *,
    prompt_fragment_collector: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None,
    self_user_ids_provider: Callable[[], set[str]] | None = None,
    model_task_submitter: Callable[..., dict[str, Any]] | None = None,
    member_name_resolver: Callable[[str, str], str] | None = None,
) -> None:
    """Apply the interaction trigger's runtime dependencies."""
    global _PROMPT_FRAGMENT_COLLECTOR, _SELF_USER_IDS_PROVIDER
    global _MODEL_TASK_SUBMITTER, _MEMBER_NAME_RESOLVER
    _PROMPT_FRAGMENT_COLLECTOR = prompt_fragment_collector
    _SELF_USER_IDS_PROVIDER = self_user_ids_provider
    _MODEL_TASK_SUBMITTER = model_task_submitter
    _MEMBER_NAME_RESOLVER = member_name_resolver


def _active_user_ids_from_recent_context(recent_ctx: dict[str, Any], *, limit: int = 8) -> list[str]:
    entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    out: list[str] = []
    for item in reversed(entries):
        if not isinstance(item, dict):
            continue
        if str(item.get('role') or '').strip() != 'user':
            continue
        uid = _safe_id(item.get('user_id'))
        if uid and uid not in out:
            out.append(uid)
        if len(out) >= max(1, int(limit or 8)):
            break
    random.shuffle(out)
    return out


def _latest_active_user_id_from_recent_context(recent_ctx: dict[str, Any]) -> str:
    entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    for item in reversed(entries):
        if not isinstance(item, dict):
            continue
        if str(item.get('role') or '').strip() != 'user':
            continue
        uid = _safe_id(item.get('user_id'))
        if uid:
            return uid
    return ''


def _single_recent_text_is_disposable(text: str) -> bool:
    clean = ' '.join(str(text or '').strip().split())
    if not clean:
        return True
    lower = clean.lower()
    if clean.startswith(('/', '／', '!', '！')):
        return True
    command_prefixes = ('查询', '查一下', '查战绩', '好感度查询', '签到', '鹿', '菜单', '帮助', 'help')
    if any(lower.startswith(prefix.lower()) for prefix in command_prefixes):
        return True
    joke_only = {
        '哈哈', '哈哈哈', '笑死', '草', '绷', '6', '666', '？', '?', '。', '。。。', '...', '啊？', '不是哥们',
        'g', 'gg', '寄', '牛逼', 'nb', '乐', '乐死', '你说得对', '确实', '对对对',
    }
    if clean in joke_only:
        return True
    if 2 <= len(clean) <= 12 and set(clean) == {'哈'}:
        return True
    if clean.startswith('笑死') and len(clean) <= 5:
        return True
    return clean in {'哈哈草', '我草'}


def _preferred_poke_user_id(poke_candidates: list[str], latest_user_id: str) -> str:
    candidates = [str(uid or '').strip() for uid in list(poke_candidates or []) if str(uid or '').strip()]
    if not candidates:
        return ''
    latest = str(latest_user_id or '').strip()
    weights = [4 if latest and uid == latest else 1 for uid in candidates]
    try:
        return str(random.choices(candidates, weights=weights, k=1)[0])
    except Exception:
        return latest if latest in candidates else candidates[0]


def _submit_payload(payload: dict[str, Any], *, source: str) -> dict[str, Any]:
    group = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    group_id = str(group.get('group_id') or '').strip()
    message_id = str(payload.get('message_id') or '').strip()
    recent = payload.get('group_recent_context') if isinstance(payload.get('group_recent_context'), dict) else {}
    actor_user_id = _latest_active_user_id_from_recent_context(recent) or 'system:interaction_trigger'
    submitter = _MODEL_TASK_SUBMITTER
    if not callable(submitter):
        audit(
            'qqma_proactive_submit_failed', source=source,
            task_type=str(payload.get('task_type') or ''),
            group_id=safe_group_id(group_id), user_id=safe_user_id(actor_user_id),
            error_type='air_mcp_submitter_unavailable',
            error_message='AIR MCP task submitter is not configured',
        )
        return {'submitted': False, 'reason': 'air_mcp_submitter_unavailable'}
    try:
        result = submitter(
            payload,
            scene='group',
            user_id=actor_user_id,
            group_id=group_id,
            message_id=message_id,
            session_id='',
        )
        ret = result if isinstance(result, dict) else {}
        task_id = str(ret.get('task_id') or '')
        session_id = str(ret.get('session_id') or '')
        if not task_id or not session_id:
            audit(
                'qqma_proactive_submit_failed',
                source=source,
                task_type=str(payload.get('task_type') or ''),
                group_id=safe_group_id(group_id),
                user_id=safe_user_id(actor_user_id),
                task_id=task_id,
                session_id=session_id,
                error_type='missing_submit_identity',
                error_message='AIR MCP submission returned without task_id/session_id',
            )
            return {'submitted': False, 'reason': 'missing_submit_identity', 'result': ret}
        audit(
            'qqma_proactive_submitted',
            source=source,
            task_type=str(payload.get('task_type') or ''),
            group_id=safe_group_id(group_id),
            user_id=safe_user_id(actor_user_id),
            task_id=task_id,
            session_id=session_id,
        )
        return {'submitted': True, 'result': ret}
    except Exception as exc:
        audit(
            'qqma_proactive_submit_failed',
            source=source,
            task_type=str(payload.get('task_type') or ''),
            group_id=safe_group_id(group_id),
            user_id=safe_user_id(actor_user_id),
            error_type=exc.__class__.__name__,
            error_message=str(exc)[:240],
        )
        return {'submitted': False, 'reason': exc.__class__.__name__}


def _recent_context_prompt_lines(group_id: str, recent_ctx: dict[str, Any]) -> list[str]:
    entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    fill_member_names(group_id, entries)
    rows: list[str] = []
    for raw in entries[:10]:
        if not isinstance(raw, dict):
            continue
        message_id = prompt_message_id(raw.get('message_id'))
        user_id = str(raw.get('user_id') or '').strip()
        username = ' '.join(str(raw.get('username') or '').split())[:120]
        raw_text = str(raw.get('text') or '')
        expanded = expand_forward_card_text(
            raw_text,
            forward_ids=raw.get('forward_ids') if isinstance(raw.get('forward_ids'), list) else None,
        )
        text = str(expanded or raw_text)
        entry_id = _row_entry_id(raw)
        if entry_id and user_id:
            identity = f'uid={user_id}; username={username}' if username else f'uid={user_id}'
            role = 'assistant' if raw.get('role') == 'assistant' else 'user'
            id_field = f'message_id={message_id}' if message_id else f'entry_id={entry_id}'
            rows.append(f'- {id_field}; {identity}; role={role}; text_json={json.dumps(text, ensure_ascii=False)}')
    if not rows:
        return []
    batch_id = str(recent_ctx.get('batch_id') or '').strip()
    return [
        '【未读消息】',
        f'batch_id={batch_id} | gid={group_id} | messages={len(rows)}',
        *rows,
    ]


def _topic_payload(group_id: str, recent_ctx: dict[str, Any]) -> dict[str, Any]:
    poke_candidates = _active_user_ids_from_recent_context(recent_ctx)
    latest_poke_user_id = _latest_active_user_id_from_recent_context(recent_ctx)
    preferred_poke_user_id = _preferred_poke_user_id(poke_candidates, latest_poke_user_id)
    poke_candidate_text = ', '.join(poke_candidates) if poke_candidates else 'none'
    batch_id = str(recent_ctx.get('batch_id') or '').strip()
    tick_created_at_ms = int(_now() * 1000) if not batch_id else 0
    batch_message_ids = [prompt_message_id(value) for value in (recent_ctx.get('batch_message_ids') or []) if prompt_message_id(value)]
    action_instructions = '\n'.join([
        '仅凭末尾未读上下文自行选择一个动作：接续话题 / 新话题 / POKE / NO_REPLY，不要等更多信息；'
        '是否回应、回应哪个话题、用哪种动作均由你根据上下文判断，实际回复模态遵循上方策略。',
        f'POKE：reply 只写 POKE、message_id 留空，POKE candidates={poke_candidate_text}'
        f'（preferred={preferred_poke_user_id or "none"}，仅建议）；'
        'NO_REPLY 不带任何字段；reply 内不得内嵌字段。',
    ])
    message = '\n'.join(_recent_context_prompt_lines(group_id, recent_ctx)).strip()
    source_facts: list[dict[str, Any]] = []
    seen_source_facts: set[tuple[str, str]] = set()
    entries = recent_ctx.get('entries') if isinstance(recent_ctx.get('entries'), list) else []
    allowed_reply_targets: list[dict[str, str]] = []
    seen_reply_targets: set[tuple[str, str]] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        target_user_id = str(entry.get('user_id') or '').strip()
        target_message_id = prompt_message_id(entry.get('message_id'))
        target_pair = (target_user_id, target_message_id)
        if (
            entry.get('role') != 'assistant'
            and re.fullmatch(r'[0-9]{5,20}', target_user_id) is not None
            and re.fullmatch(r'-?[0-9]{1,20}', target_message_id) is not None
            and target_pair not in seen_reply_targets
        ):
            seen_reply_targets.add(target_pair)
            allowed_reply_targets.append({'user_id': target_user_id, 'message_id': target_message_id})
        for raw_fact in entry.get('source_facts') if isinstance(entry.get('source_facts'), list) else []:
            if len(source_facts) >= IMAGE_TOOL_SOURCE_LIMIT:
                break
            if not isinstance(raw_fact, dict):
                continue
            path = str(raw_fact.get('path') or '').strip()
            media_ref = str(raw_fact.get('media_ref') or '').strip()
            if not path or (path, media_ref) in seen_source_facts:
                continue
            seen_source_facts.add((path, media_ref))
            source_facts.append(dict(raw_fact))
    payload = {
        'task_type': _TOPIC_TASK,
        'content': message,
        'raw_content': message,
        'current_user_message': message,
        'air_business_instructions': action_instructions,
        'message_id': f'proactive-topic-{batch_id}' if batch_id else f'proactive-topic-{group_id}-{tick_created_at_ms}',
        'user': {'user_id': '', 'role': 'system'},
        'group': {'group_id': group_id, 'allowed': True},
        'group_recent_context': recent_ctx,
        'batch_id': batch_id,
        'batch_message_ids': batch_message_ids,
        'batch_seal': dict(recent_ctx.get('batch_seal') or {}),
        'source_facts': source_facts,
        **({'idempotency_key': f'qqma-group-tick:{batch_id}'} if batch_id else {}),
        'current_speaker': {},
        'quoted_context': {'present': False, 'text': '', 'user_id': '', 'quoted_message_id': ''},
        'group_proactive_topic': {
            'decision_mode': 'model_context_decision',
            'allowed_actions': ['continue_topic', 'new_topic', 'poke', 'no_reply'],
            'topic_reply_modality_owner': 'independent_reply_strategy',
            'poke_candidates': poke_candidates,
            'preferred_poke_user_id': preferred_poke_user_id,
            'latest_poke_user_id': latest_poke_user_id,
            'poke_rule': 'decide from context whether POKE is appropriate; if choosing POKE, prefer preferred_poke_user_id unless context suggests another candidate; set reply exactly to POKE and user_id to one user from poke_candidates; AIR sends only the adapter poke action, no text',
            'quote_rule': 'user_id or message_id may select a target from the current sealed batch, but never both; ordinary replies leave both empty; AIR rejects historical or unavailable targets',
            'silence_token': 'NO_REPLY',
        },
        'reply_delivery': {
            '_air_delivery_policy': {'suppress_terminal_failure_notice': True},
            **({'freshness_started_at_ms': tick_created_at_ms} if tick_created_at_ms else {}),
            'proactive_group_topic': True,
            'final_reply_only': True,
            'freshness_ttl_seconds': PROACTIVE_TOPIC_REPLY_TTL_SECONDS,
            'allow_poke': True,
            'poke_user_ids': poke_candidates,
            'mention_sender': False,
            'mention_user_ids': [],
            'mention_from_metadata_user_id': False,
            'quote_from_metadata_message_id': True,
            'quote_metadata_with_at': True,
            'allowed_reply_targets': allowed_reply_targets,
        },
    }
    collector = _PROMPT_FRAGMENT_COLLECTOR
    if callable(collector):
        try:
            fragments = collector({
                'task_type': _TOPIC_TASK,
                'scene': 'group',
                'group_id': group_id,
                'user_id': '',
                'message_id': str(payload['message_id']),
                'current_text': message,
                'current_user_message': message,
                'group': dict(payload['group']),
                'current_speaker': {},
                'quoted_context': dict(payload['quoted_context']),
                'group_recent_context': dict(recent_ctx),
                'batch_id': batch_id,
                'batch_message_ids': list(batch_message_ids),
                'batch_seal': dict(payload['batch_seal']),
            })
            payload['plugin_prompt_fragments'] = list(fragments) if isinstance(fragments, list) else []
        except Exception as exc:
            audit('qqma_proactive_prompt_fragments_unavailable', group_id=safe_group_id(group_id), error_type=exc.__class__.__name__)
            payload['plugin_prompt_fragments'] = []
    else:
        payload['plugin_prompt_fragments'] = []
    return payload



def _group_batch_state(data: dict[str, Any]) -> dict[str, Any]:
    state = data.setdefault('group_tick_batches', {})
    if not isinstance(state, dict):
        raise RuntimeError('invalid group batch state')
    state.setdefault('groups', {}); state.setdefault('history', [])
    if not isinstance(state['groups'], dict) or not isinstance(state['history'], list):
        raise RuntimeError('invalid group batch collections')
    reservations = state.setdefault('direct_reservations', {})
    if not isinstance(reservations, dict):
        raise RuntimeError('invalid direct reservations')
    for gid, reservation in reservations.items():
        if not isinstance(gid, str) or not isinstance(reservation, dict) or not isinstance(reservation.get('message_id'), str) or not isinstance(reservation.get('message_ids'), list) or not reservation['message_ids'] or any(not isinstance(mid, str) or not mid for mid in reservation['message_ids']) or reservation['message_ids'][-1] != (reservation.get('entry_id') or reservation['message_id']):
            raise RuntimeError('invalid direct reservation')
    return state

def _inbound_entry_id(event_id: str) -> str:
    value = str(event_id or '').strip()
    if not value:
        return ''
    if len(value) > 256 or any(ord(ch) < 32 for ch in value):
        raise ValueError('invalid ingress event identity')
    return 'ingress-' + hashlib.sha256(value.encode('utf-8')).hexdigest()


def _row_entry_id(row: dict[str, Any]) -> str:
    """Legacy QQ rows use message_id; delivery-only rows use a separate ID."""
    return str(row.get('entry_id') or '').strip() or prompt_message_id(row.get('message_id'))


def _batch_id(group_id: str, ids: list[str]) -> str:
    digest = hashlib.sha256('|'.join([group_id, *ids]).encode()).hexdigest()[:20]
    return f'qqma-g10-{_safe_id(group_id)}-{digest}'

def _recorded_at_seconds(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(str(value or '').replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except (TypeError, ValueError):
            return 0.0

def _pending_window_metadata(group: dict[str, Any]) -> tuple[float, float]:
    pending = group.get('pending') if isinstance(group.get('pending'), list) else []
    if not pending:
        group.pop('pending_started_at', None)
        group.pop('pending_deadline_at', None)
        return 0.0, 0.0
    first_recorded_at = _recorded_at_seconds((pending[0] if isinstance(pending[0], dict) else {}).get('recorded_at'))
    started_at = _recorded_at_seconds(group.get('pending_started_at')) or first_recorded_at
    if not started_at:
        # Compatibility for malformed pre-timeout rows: start their window now
        # rather than dropping or immediately flushing data with no usable age.
        started_at = _now()
    configured_deadline_at = started_at + GROUP_TICK_PARTIAL_TIMEOUT_SECONDS
    recorded_deadline_at = _recorded_at_seconds(group.get('pending_deadline_at'))
    # Persisted windows created under a former longer policy must adopt the
    # current deadline on restart instead of waiting out a stale value.
    # Preserve an already-earlier deadline if one exists.
    deadline_at = min(recorded_deadline_at, configured_deadline_at) if recorded_deadline_at else configured_deadline_at
    group['pending_started_at'] = started_at
    group['pending_deadline_at'] = deadline_at
    return started_at, deadline_at

def _normalize_pending_window_deadlines(data: dict[str, Any]) -> int:
    state = _group_batch_state(data)
    groups = state.get('groups') if isinstance(state.get('groups'), dict) else {}
    changed = 0
    for raw_group in groups.values():
        if not isinstance(raw_group, dict):
            continue
        before = (
            _recorded_at_seconds(raw_group.get('pending_started_at')),
            _recorded_at_seconds(raw_group.get('pending_deadline_at')),
        )
        _pending_window_metadata(raw_group)
        after = (
            _recorded_at_seconds(raw_group.get('pending_started_at')),
            _recorded_at_seconds(raw_group.get('pending_deadline_at')),
        )
        if before != after:
            changed += 1
    return changed

def _sealed_batch(group_id: str, rows: list[dict[str, Any]], *, seal_reason: str, sealed_at: float, window_started_at: float, window_deadline_at: float) -> dict[str, Any]:
    ids = [prompt_message_id(row.get('message_id')) for row in rows]
    entry_ids = [_row_entry_id(row) for row in rows]
    if not all(entry_ids):
        raise RuntimeError('invalid batch entry identity')
    return {
        'batch_id': _batch_id(group_id, entry_ids),
        'group_id': group_id,
        'first_message_id': ids[0],
        'last_message_id': ids[-1],
        'message_ids': ids,
        'messages': rows,
        'seal_reason': seal_reason,
        'window_started_at': window_started_at,
        'window_deadline_at': window_deadline_at,
        'sealed_at': sealed_at,
        'tick_status': 'pending',
        'l2_status': 'pending',
        'tick_attempts': 0,
        'l2_attempts': 0,
        'created_at': sealed_at,
    }

def _trim_group_batch_history(state: dict[str, Any]) -> None:
    history = state['history'] if isinstance(state.get('history'), list) else []
    completed_indices = [
        index
        for index, item in enumerate(history)
        if isinstance(item, dict) and item.get('tick_status') == 'succeeded' and item.get('l2_status') in {'succeeded', 'skipped'}
    ]
    kept_completed = set(completed_indices[-GROUP_TICK_BATCH_HISTORY_LIMIT:])
    state['history'] = [
        item
        for index, item in enumerate(history)
        if isinstance(item, dict)
        and (
            index in kept_completed
            or not (
                item.get('tick_status') == 'succeeded'
                and item.get('l2_status') in {'succeeded', 'skipped'}
            )
        )
    ]

def _batch_prefix_size(rows: list[dict[str, Any]]) -> int:
    """Never place the two halves of an instruction pair in different turns."""
    size = min(len(rows), GROUP_TICK_BATCH_SIZE)
    if size < len(rows):
        left, right = rows[size - 1], rows[size]
        if isinstance(left, dict) and isinstance(right, dict) and left.get('instruction_pair') and left.get('instruction_pair') == right.get('instruction_pair'):
            size -= 1
    if size < 1:
        raise RuntimeError('instruction pair exceeds batch size')
    return size


def _seal_due_partial_batches(data: dict[str, Any], now: float) -> list[dict[str, Any]]:
    state = _group_batch_state(data)
    sealed: list[dict[str, Any]] = []
    groups = state.get('groups') if isinstance(state.get('groups'), dict) else {}
    for gid, raw_group in groups.items():
        if gid in state['direct_reservations']:
            continue
        if not isinstance(raw_group, dict):
            continue
        pending = raw_group.get('pending') if isinstance(raw_group.get('pending'), list) else []
        if not pending:
            _pending_window_metadata(raw_group)
            continue
        started_at, deadline_at = _pending_window_metadata(raw_group)
        while len(pending) >= GROUP_TICK_BATCH_SIZE:
            size = _batch_prefix_size(pending)
            rows = pending[:size]
            if any(not isinstance(row, dict) or not _row_entry_id(row) for row in rows):
                raise RuntimeError('invalid pending batch')
            batch = _sealed_batch(str(gid), rows, seal_reason='count_10', sealed_at=now, window_started_at=started_at, window_deadline_at=deadline_at)
            state['history'].append(batch)
            sealed.append(batch)
            pending = pending[size:]
            raw_group['pending'] = pending
            raw_group.pop('pending_started_at', None)
            raw_group.pop('pending_deadline_at', None)
            started_at, deadline_at = _pending_window_metadata(raw_group)
        if not pending or now < deadline_at:
            continue
        rows = [row for row in pending if isinstance(row, dict)]
        if not rows:
            raw_group['pending'] = []
            _pending_window_metadata(raw_group)
            continue
        batch = _sealed_batch(str(gid), rows, seal_reason=GROUP_TICK_TIMEOUT_SEAL_REASON, sealed_at=now, window_started_at=started_at, window_deadline_at=deadline_at)
        state['history'].append(batch)
        sealed.append(batch)
        raw_group['pending'] = []
        _pending_window_metadata(raw_group)
    if sealed:
        _trim_group_batch_history(state)
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
    return sealed

def record_group_instruction_pair(*, group_id: str, user_id: str, message_id: str, user_text: str, assistant_text: str, delivery_id: str) -> dict[str, Any]:
    gid, uid, mid = _safe_id(group_id), normalize_decimal_identifier(user_id), prompt_message_id(message_id)
    delivery = str(delivery_id or '').strip()
    self_ids = _self_user_ids()
    if not gid or not uid or not mid or not delivery or len(self_ids) != 1 or uid in self_ids:
        raise ValueError('invalid group instruction pair identity')
    if not isinstance(user_text, str) or not user_text.strip() or not isinstance(assistant_text, str) or not assistant_text.strip():
        raise ValueError('invalid group instruction pair')
    bot_id = next(iter(self_ids))
    entry = 'delivery-' + hashlib.sha256(delivery.encode('utf-8')).hexdigest()
    with _state_lock():
        data = _read_state()
        state = _group_batch_state(data)
        group = state['groups'].setdefault(gid, {})
        pending = group.setdefault('pending', [])
        seen = group.setdefault('seen_message_ids', [])
        seen_entries = group.setdefault('seen_entry_ids', [])
        pairs = group.setdefault('instruction_pairs', {})
        if not isinstance(pairs, dict):
            raise RuntimeError('invalid group instruction pairs')
        identity = {'delivery': entry, 'user_id': uid, 'user_text': user_text, 'assistant_text': assistant_text}
        if mid in pairs:
            if pairs[mid] != identity:
                raise RuntimeError('group instruction pair identity collision')
            return {'recorded': False, 'duplicate': True}
        if mid in seen or mid in seen_entries or entry in seen_entries or any(isinstance(row, dict) and _row_entry_id(row) in (mid, entry) for row in pending):
            raise RuntimeError('group instruction pair identity collision')
        if any(isinstance(pair, dict) and pair.get('delivery') == entry for pair in pairs.values()):
            raise RuntimeError('group instruction delivery collision')
        now = _now()
        for role, sender, message, entry_id, text in (('user', uid, mid, mid, user_text), ('assistant', bot_id, '', entry, assistant_text)):
            pending.append({'message_id': message, 'entry_id': entry_id, 'user_id': sender, 'username': '', 'role': role, 'text': text, 'source_facts': [], 'forward_ids': [], 'recorded_at': now, 'instruction_pair': entry})
        seen.append(mid)
        seen_entries.extend((mid, entry))
        pairs[mid] = identity
        _pending_window_metadata(group)
        _seal_due_partial_batches(data, now)
        _write_state(data)
    _WAKE.set()
    return {'recorded': True, 'duplicate': False}


def record_group_batch_message(*, group_id: str, user_id: str, message_id: str, text: str = '', username: str = '', source_facts: list[dict[str, Any]] | None = None, forward_ids: list[Any] | None = None, role: str = 'user', delivery_id: str = '', ingress_event_id: str = '') -> dict[str, Any]:
    gid, uid, mid = _safe_id(group_id), normalize_decimal_identifier(user_id), prompt_message_id(message_id)
    delivery = str(delivery_id or '').strip()
    entry_id = mid or (_inbound_entry_id(ingress_event_id) if role == 'user' else (f'delivery-{hashlib.sha256(delivery.encode("utf-8")).hexdigest()}' if delivery else ''))
    self_ids = _self_user_ids()
    if not self_ids: return {'recorded': False, 'reason': 'self_identity_unavailable'}
    if role not in {'user', 'assistant'} or not gid or not uid or not entry_id or (role == 'user' and uid in self_ids) or (role == 'assistant' and uid not in self_ids): return {'recorded': False, 'reason': 'excluded_or_missing_id'}
    # A message may arrive without `sender.nickname`; keep the member's name
    # stable by reusing the last one observed for that account in this group.
    username_text = ' '.join(str(username or '').split())[:120]
    now = _now(); sealed: list[dict[str, Any]] = []; count_sealed: list[dict[str, Any]] = []
    with _state_lock():
        data = _read_state(); state = _group_batch_state(data); group = state['groups'].setdefault(gid, {})
        if username_text:
            _remember_member_name(data, gid, uid, username_text)
        else:
            username_text = _cached_member_name(data, gid, uid)
        pending = group.setdefault('pending', []); seen = group.setdefault('seen_message_ids', [])
        seen_entries = group.setdefault('seen_entry_ids', [])
        if (mid and mid in seen) or entry_id in seen_entries or any(_row_entry_id(item) == entry_id for item in pending if isinstance(item, dict)):
            return {'recorded': False, 'duplicate': True, 'group_id': gid, 'message_id': mid}
        # Ingress and the scheduler share the same lock-boundary seal operation:
        # a message arriving after an expired deadline starts the next window.
        sealed.extend(_seal_due_partial_batches(data, now))
        state = _group_batch_state(data); group = state['groups'].setdefault(gid, {})
        pending = group.setdefault('pending', []); seen = group.setdefault('seen_message_ids', [])
        # 卡片可能只带标题不带 id，所以入队时就把 forward_ids 记下来，
        # 渲染【未读群聊消息】时才能把合并转发正文展开进 text。
        forward_id_list: list[str] = []
        for value in forward_ids or []:
            fid = str(value or '').strip()
            if fid and fid not in forward_id_list:
                forward_id_list.append(fid)
        pending.append({'message_id': mid, 'entry_id': entry_id, 'user_id': uid, 'username': username_text, 'role': role, 'text': str(text or ''), 'source_facts': list(source_facts or [])[:4], 'forward_ids': forward_id_list[:4], 'recorded_at': now})
        if mid:
            seen.append(mid)
        seen_entries.append(entry_id)
        group['seen_message_ids'] = seen[-(GROUP_TICK_BATCH_SIZE * GROUP_TICK_BATCH_HISTORY_LIMIT):]
        group['seen_entry_ids'] = seen_entries[-(GROUP_TICK_BATCH_SIZE * GROUP_TICK_BATCH_HISTORY_LIMIT):]
        started_at, deadline_at = _pending_window_metadata(group)
        while len(pending) >= GROUP_TICK_BATCH_SIZE and gid not in state['direct_reservations']:
            size = _batch_prefix_size(pending)
            rows = pending[:size]; pending = pending[size:]
            batch = _sealed_batch(gid, rows, seal_reason='count_10', sealed_at=now, window_started_at=started_at, window_deadline_at=deadline_at)
            sealed.append(batch); count_sealed.append(batch)
            if pending:
                started_at = _recorded_at_seconds((pending[0] if isinstance(pending[0], dict) else {}).get('recorded_at')) or now
                deadline_at = started_at + GROUP_TICK_PARTIAL_TIMEOUT_SECONDS
        group['pending'] = pending
        if pending:
            group['pending_started_at'] = started_at
            group['pending_deadline_at'] = deadline_at
        else:
            _pending_window_metadata(group)
        history = state['history'] if isinstance(state.get('history'), list) else []
        history.extend(count_sealed)
        state['history'] = history
        _trim_group_batch_history(state)
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)); _write_state(data)
    if sealed: _WAKE.set()
    return {'recorded': True, 'group_id': gid, 'message_id': mid, 'sealed_batch_ids': [b['batch_id'] for b in sealed]}

def _batch_recent_context(batch: dict[str, Any]) -> dict[str, Any]:
    gid = str(batch.get('group_id') or '')
    ids = [prompt_message_id(x) for x in (batch.get('message_ids') or []) if prompt_message_id(x)]
    entries = []
    for row in batch.get('messages') or []:
        mid = prompt_message_id(row.get('message_id')) if isinstance(row, dict) else ''
        entry_id = _row_entry_id(row) if isinstance(row, dict) else ''
        if not entry_id:
            raise RuntimeError('invalid batch entry identity')
        entries.append({
            'message_id': mid,
            'entry_id': entry_id,
            'user_id': str(row.get('user_id') or ''),
            'username': str(row.get('username') or ''),
            'group_id': gid,
            'role': 'assistant' if row.get('role') == 'assistant' else 'user',
            'text': str(row.get('text') or ''),
            'source_facts': list(row.get('source_facts') or [])[:4],
            'forward_ids': [str(value) for value in (row.get('forward_ids') or []) if str(value or '').strip()][:4],
            'ts': str(row.get('recorded_at') or ''),
        })
    return {
        'enabled': True,
        'group_id': gid,
        'entries': entries,
        'batch_id': str(batch.get('batch_id') or ''),
        'batch_message_ids': ids,
        'batch_seal': {key: batch.get(key) for key in ('seal_reason', 'window_started_at', 'window_deadline_at', 'sealed_at')},
    }


def _batch_available_for_direct(batch: dict[str, Any]) -> bool:
    # Once either side has started, its original identity and payload are owned
    # by that work, including legacy running rows without a lease timestamp.
    return (
        str(batch.get('tick_status') or 'pending') == 'pending'
        and str(batch.get('l2_status') or 'pending') in {'pending', 'skipped'}
        and int(batch.get('tick_attempts') or 0) == 0
        and int(batch.get('l2_attempts') or 0) == 0
    )


def recent_unread_context_for_message(
    *,
    group_id: str,
    message_id: str,
    account_id: str = '',
    ingress_event_id: str = '',
    limit: int = GROUP_TICK_BATCH_SIZE,
) -> dict[str, Any]:
    """Project the trigger batch containing one direct conversation message.

    Reserve the complete projected prefix before returning it. An empty result
    means no batch containing this message is available for direct injection.
    """
    gid = _safe_id(group_id)
    mid = prompt_message_id(message_id)
    current_entry_id = mid or _inbound_entry_id(ingress_event_id)
    row_limit = max(1, min(int(limit or GROUP_TICK_BATCH_SIZE), GROUP_TICK_BATCH_SIZE))
    if not gid:
        return {}

    with _state_lock():
        data = _read_state()
        state = _group_batch_state(data)
        groups = state.get('groups') if isinstance(state.get('groups'), dict) else {}
        group = groups.get(gid) if isinstance(groups.get(gid), dict) else {}
        existing_reservation = state['direct_reservations'].get(gid)
        if existing_reservation:
            raise RuntimeError('group direct reservation already active')
        if gid in groups and not isinstance(groups[gid], dict):
            raise RuntimeError('invalid group batch')
        if 'pending' in group and not isinstance(group['pending'], list):
            raise RuntimeError('invalid pending batch')
        pending = group.get('pending', [])
        if any(not isinstance(row, dict) for row in pending):
            raise RuntimeError('invalid pending row')

        candidates: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        history = state['history']
        for batch in history:
            if not isinstance(batch, dict):
                raise RuntimeError('invalid batch history row')
            if str(batch.get('group_id') or '') != gid:
                continue
            rows = batch.get('messages')
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise RuntimeError('invalid batch messages')
            if batch.get('tick_status') == 'succeeded':
                continue
            candidates.append((batch, rows))
        if pending:
            candidates.append(({
                'group_id': gid,
                'batch_id': '',
                'seal_reason': 'pending',
                'window_started_at': group.get('pending_started_at'),
                'window_deadline_at': group.get('pending_deadline_at'),
            }, pending))

        for position, (batch, rows) in enumerate(candidates):
            current_index = next(
                (index for index, row in enumerate(rows) if current_entry_id and _row_entry_id(row) == current_entry_id),
                -1,
            )
            if current_index < 0:
                continue
            if position:
                raise RuntimeError('earlier group batch not submitted')
            if batch.get('batch_id') and not _batch_available_for_direct(batch):
                return {}
            if current_index + 1 > row_limit:
                raise RuntimeError('unread prefix exceeds direct projection limit')
            if (current_index + 1 < len(rows) and rows[current_index].get('instruction_pair')
                    and rows[current_index].get('instruction_pair') == rows[current_index + 1].get('instruction_pair')):
                raise RuntimeError('direct projection would split instruction pair')
            selected = rows[:current_index + 1]
            if any(not _row_entry_id(row) or not str(row.get('user_id') or '').strip() for row in selected):
                raise RuntimeError('invalid unread row identity')
            projection = dict(batch)
            projection['messages'] = selected
            projection['message_ids'] = [
                prompt_message_id(row.get('message_id'))
                for row in selected
                if prompt_message_id(row.get('message_id'))
            ]
            reservations = state['direct_reservations']
            existing = reservations.get(gid)
            ids = [_row_entry_id(row) for row in rows[:current_index + 1]]
            if not all(ids):
                raise RuntimeError('invalid unread rows')
            if existing and (existing['message_id'] != mid or existing['message_ids'] != ids):
                raise RuntimeError('group direct reservation already active')
            if not existing:
                account = str(account_id or '').strip()
                if not account or len(account) > 256 or any(ord(ch) < 32 for ch in account):
                    raise RuntimeError('direct admission account missing or invalid')
                admission_id = 'direct-' + uuid.uuid4().hex
                handle = _try_file_lock(_admission_lock_path(admission_id))
                if handle is None:
                    raise RuntimeError('direct admission lock collision')
                _ADMISSION_LOCKS[admission_id] = handle
                reservations[gid] = {
                    'message_id': mid, 'entry_id': current_entry_id, 'message_ids': ids, 'account_id': account,
                    'admission_id': admission_id, 'process_id': _PROCESS_ID, 'lock_version': 1,
                }
                _ACTIVE_DIRECT_ADMISSIONS.add(admission_id)
                try:
                    _write_state(data)
                    from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime
                    receipt = get_air_task_runtime().open_admission(account, admission_id)
                    if receipt['state'] != 'open':
                        raise RuntimeError('direct admission is not open')
                except BaseException:
                    _ACTIVE_DIRECT_ADMISSIONS.discard(admission_id)
                    _unlock_file(_ADMISSION_LOCKS.pop(admission_id))
                    _WAKE.set()
                    raise
            else:
                admission_id = str(existing.get('admission_id') or '')
                if not admission_id:
                    raise RuntimeError('group direct admission identity missing')
            context = _batch_recent_context(projection)
            context['_air_admission_id'] = admission_id
            context['_air_current_entry_id'] = current_entry_id
            try:
                fill_member_names(gid, context['entries'])
                for entry in context['entries']:
                    raw_text = entry['text']
                    entry['text'] = str(expand_forward_card_text(raw_text, forward_ids=entry['forward_ids']) or raw_text)
                if not mid:
                    data = _read_state()
                    persisted = _group_batch_state(data)['direct_reservations'].get(gid)
                    if not isinstance(persisted, dict) or persisted.get('admission_id') != admission_id:
                        raise RuntimeError('direct admission reservation changed')
                    persisted['context_entries_digest'] = hashlib.sha256(
                        json.dumps(context['entries'], sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                    ).hexdigest()
                    _write_state(data)
                return context
            except BaseException:
                _ACTIVE_DIRECT_ADMISSIONS.discard(admission_id)
                _unlock_file(_ADMISSION_LOCKS.pop(admission_id))
                _WAKE.set()
                raise
        if candidates:
            raise RuntimeError('earlier group batch not submitted')
    return {}


def release_direct_reservation(*, group_id: str, message_id: str, admission_id: str = '') -> bool:
    """Release only after the durable fence proves no task was committed."""
    gid, mid = _safe_id(group_id), prompt_message_id(message_id)
    with _state_lock():
        data = _read_state()
        state = _group_batch_state(data)
        reservation = state['direct_reservations'].get(gid)
        if not reservation or reservation['message_id'] != mid or not admission_id or reservation.get('admission_id') != admission_id:
            return False
        account = reservation.get('account_id')
        if not isinstance(account, str) or not account:
            return False
        from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime
        # This public helper observes a final receipt only; it never cancels.
        if get_air_task_runtime().open_admission(account, admission_id)['state'] != 'cancelled':
            return False
        del state['direct_reservations'][gid]
        _write_state(data)
        _WAKE.set()
        return True


def consume_recent_unread_through_message(*, group_id: str, message_id: str, admission_id: str = '', entry_id: str = '') -> dict[str, Any]:
    """Consume the unread prefix admitted by one direct @/reply AIR turn."""
    gid = _safe_id(group_id)
    mid = prompt_message_id(message_id)
    target = mid or str(entry_id or '').strip()
    if not gid or not target:
        return {'consumed': False, 'reason': 'missing_identity'}

    with _state_lock():
        data = _read_state()
        state = _group_batch_state(data)
        reservation = state['direct_reservations'].get(gid)
        if not reservation or reservation['message_id'] != mid or (reservation.get('entry_id') or reservation['message_id']) != target or not admission_id or reservation.get('admission_id') != admission_id:
            return {'consumed': False, 'reason': 'reservation_missing', 'group_id': gid, 'message_id': mid}
        account = reservation.get('account_id')
        if not isinstance(account, str) or not account:
            raise RuntimeError('direct admission identity missing')
        from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime
        task_runtime = get_air_task_runtime()
        if task_runtime.open_admission(account, admission_id)['state'] != 'committed':
            return {'consumed': False, 'reason': 'admission_not_committed', 'group_id': gid, 'message_id': mid}
        if not mid:
            task = task_runtime.admission_task(account, admission_id)
            payload = task.get('payload') if isinstance(task, dict) else None
            context = payload.get('group_recent_context') if isinstance(payload, dict) else None
            entries = context.get('entries') if isinstance(context, dict) else None
            speaker = payload.get('current_speaker') if isinstance(payload, dict) else None
            if (not isinstance(entries, list) or not isinstance(speaker, dict)
                    or [str(row.get('entry_id') or row.get('message_id') or '') for row in entries if isinstance(row, dict)] != reservation['message_ids']
                    or len(entries) != len(reservation['message_ids'])
                    or hashlib.sha256(json.dumps(entries, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest() != reservation.get('context_entries_digest')
                    or str(context.get('group_id') or '') != gid
                    or str(speaker.get('entry_id') or '') != target
                    or str(speaker.get('message_id') or '')
                    or not entries or str(entries[-1].get('entry_id') or '') != target
                    or str(entries[-1].get('message_id') or '')
                    or str(speaker.get('user_id') or '') != str(entries[-1].get('user_id') or '')):
                raise RuntimeError('direct admission payload identity mismatch')
            from alyx_interaction_runtime.app.air_model_request import _prompt_plan_for_payload
            _, plan = _prompt_plan_for_payload(dict(payload))
            block = next((block.content for block in plan.blocks if block.block_id == 'group_unread_context'), '') if plan else ''
            request = payload.get('model_request')
            content = request.get('content') if isinstance(request, dict) else None
            actual = content[0].get('text') if isinstance(content, list) and content and isinstance(content[0], dict) else None
            if not isinstance(actual, str) or (len(entries) > 1 and (not block or block not in actual)):
                raise RuntimeError('direct admission unread context not rendered')
            current = str(payload.get('current_user_message') or '').strip()
            if current != str(entries[-1].get('text') or '').strip() or current not in actual:
                raise RuntimeError('direct admission current message not rendered')
        group = state.get('groups', {}).get(gid)
        pending = group.get('pending') if isinstance(group, dict) and isinstance(group.get('pending'), list) else []
        consumed_ids: list[str] = []

        current_index = next(
            (index for index, row in enumerate(pending)
             if isinstance(row, dict) and _row_entry_id(row) == target),
            -1,
        )
        if current_index >= 0:
            consumed_ids = [
                _row_entry_id(row)
                for row in pending[:current_index + 1]
                if isinstance(row, dict) and _row_entry_id(row)
            ]
            if consumed_ids != reservation['message_ids']:
                raise RuntimeError('reserved unread prefix changed')
            group['pending'] = pending[current_index + 1:]
            _pending_window_metadata(group)
        else:
            history = state.get('history') if isinstance(state.get('history'), list) else []
            for batch in history:
                if not isinstance(batch, dict) or str(batch.get('group_id') or '') != gid:
                    continue
                rows = batch.get('messages') if isinstance(batch.get('messages'), list) else []
                current_index = next(
                    (index for index, row in enumerate(rows)
                     if isinstance(row, dict) and _row_entry_id(row) == target),
                    -1,
                )
                if current_index < 0:
                    continue
                # A claimed or previously attempted batch may already have an
                # external task referencing its identity and complete contents.
                # Never replace it, even if its lease has expired or is absent.
                if not _batch_available_for_direct(batch):
                    return {'consumed': False, 'reason': 'batch_already_started', 'group_id': gid, 'message_id': mid}
                consumed_ids = [
                    _row_entry_id(row)
                    for row in rows[:current_index + 1]
                    if isinstance(row, dict) and _row_entry_id(row)
                ]
                if consumed_ids != reservation['message_ids']:
                    raise RuntimeError('reserved unread prefix changed')
                remaining = rows[current_index + 1:]
                if remaining:
                    replacement = _sealed_batch(
                        gid, remaining, seal_reason=str(batch.get('seal_reason') or 'direct_turn_remainder'),
                        sealed_at=float(batch.get('sealed_at') or _now()),
                        window_started_at=float(batch.get('window_started_at') or 0),
                        window_deadline_at=float(batch.get('window_deadline_at') or 0),
                    )
                    batch.clear()
                    batch.update(replacement)
                else:
                    history.remove(batch)
                break

        if not consumed_ids:
            return {'consumed': False, 'reason': 'message_not_unread', 'group_id': gid, 'message_id': mid}
        del state['direct_reservations'][gid]
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(_now()))
        _write_state(data)
        _WAKE.set()
        return {'consumed': True, 'group_id': gid, 'message_id': mid, 'message_ids': consumed_ids}


def finish_direct_reservation(*, group_id: str, message_id: str, admission_id: str, entry_id: str = '') -> dict[str, Any]:
    """Finish a local request and settle its fenced reservation, if possible."""
    gid, mid = _safe_id(group_id), prompt_message_id(message_id)
    with _state_lock():
        data = _read_state()
        reservation = _group_batch_state(data)['direct_reservations'].get(gid)
        if (not reservation or reservation.get('message_id') != mid or reservation.get('admission_id') != admission_id
                or (not mid and reservation.get('entry_id') != str(entry_id or '').strip())):
            return {'state': 'reservation_missing'}
        local_handle = _ADMISSION_LOCKS.pop(admission_id, None)
        _ACTIVE_DIRECT_ADMISSIONS.discard(admission_id)
        _WAKE.set()
        if local_handle is not None:
            _unlock_file(local_handle)
        account = reservation.get('account_id')
        if not isinstance(account, str) or not account:
            return {'state': 'owner_unknown'}
        from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime
        task_runtime = get_air_task_runtime()
        handle = None
        if reservation.get('lock_version') == 1:
            handle = _try_file_lock(_admission_lock_path(admission_id))
            if handle is None:
                return {'state': 'owner_active'}
        else:
            # Pre-lock admissions might still be active in an older process.
            if task_runtime.open_admission(account, admission_id)['state'] != 'committed':
                return {'state': 'owner_unknown'}
        try:
            receipt = task_runtime.recover_admission(account, admission_id)
            if receipt['state'] == 'committed':
                result = consume_recent_unread_through_message(group_id=gid, message_id=mid, admission_id=admission_id, entry_id=str(reservation.get('entry_id') or ''))
                if not result.get('consumed'):
                    raise RuntimeError('committed direct admission could not be consumed')
            elif receipt['state'] == 'cancelled':
                state = _group_batch_state(data)
                del state['direct_reservations'][gid]
                _write_state(data)
            else:
                raise RuntimeError('unexpected direct admission state')
            return receipt
        finally:
            if handle is not None:
                _unlock_file(handle)


def _recover_local_direct_reservations() -> None:
    with _state_lock():
        reservations = _group_batch_state(_read_state())['direct_reservations']
        for gid, reservation in list(reservations.items()):
            admission_id = reservation.get('admission_id')
            if (not isinstance(admission_id, str) or not admission_id
                    or admission_id in _ACTIVE_DIRECT_ADMISSIONS):
                continue
            finish_direct_reservation(group_id=gid, message_id=reservation['message_id'], admission_id=admission_id, entry_id=str(reservation.get('entry_id') or ''))


def _claim_batch_side(batch: dict[str, Any], side: str, now: float) -> bool:
    batch_id = str(batch.get('batch_id') or '')
    if not batch_id:
        return False
    with _state_lock():
        data = _read_state(); state = _group_batch_state(data)
        earlier_unfinished: set[str] = set()
        for row in state['history']:
            if not isinstance(row, dict):
                raise RuntimeError('invalid batch history row')
            gid = str(row.get('group_id') or '')
            if not gid:
                raise RuntimeError('invalid batch group')
            if str(row.get('batch_id') or '') != batch_id:
                if row.get('tick_status') != 'succeeded':
                    earlier_unfinished.add(gid)
                continue
            if gid in earlier_unfinished or gid in state['direct_reservations']:
                return False
            status = str(row.get(f'{side}_status') or 'pending')
            if status == 'succeeded':
                return False
            if status == 'running' and float(row.get(f'{side}_claim_expires_at') or 0) > now:
                return False
            row[f'{side}_status'] = 'running'
            row[f'{side}_attempts'] = int(row.get(f'{side}_attempts') or 0) + 1
            row[f'{side}_claim_expires_at'] = now + GROUP_TICK_CLAIM_TTL_SECONDS
            _write_state(data)
            batch[f'{side}_status'] = 'running'
            batch[f'{side}_attempts'] = row[f'{side}_attempts']
            batch[f'{side}_claim_expires_at'] = row[f'{side}_claim_expires_at']
            return True
    return False

def _persist_batch_side(batch: dict[str, Any], side: str) -> None:
    batch_id = str(batch.get('batch_id') or '')
    if not batch_id:
        return
    suffixes = ('status', 'result', 'error', 'attempts', 'next_attempt_at', 'claim_expires_at')
    with _state_lock():
        data = _read_state(); state = _group_batch_state(data)
        for row in state.get('history', []):
            if isinstance(row, dict) and str(row.get('batch_id') or '') == batch_id:
                if side == 'tick' and (row.get('tick_status') != 'running' or int(row.get('tick_attempts') or 0) != int(batch.get('tick_attempts') or 0)):
                    return
                for suffix in suffixes:
                    key = f'{side}_{suffix}' if suffix != 'next_attempt_at' else f'next_{side}_attempt_at'
                    if key in batch:
                        row[key] = batch[key]
                    elif suffix in {'result', 'error', 'next_attempt_at', 'claim_expires_at'}:
                        row.pop(key, None)
                _write_state(data)
                return


def _retry_due(batch: dict[str, Any], side: str, now: float) -> bool:
    return float(batch.get(f'next_{side}_attempt_at') or 0.0) <= now


def _schedule_batch_retry(batch: dict[str, Any], side: str, now: float) -> None:
    attempts = int(batch.get(f'{side}_attempts') or 0)
    delay = min(GROUP_TICK_RETRY_MAX_SECONDS, GROUP_TICK_RETRY_BASE_SECONDS * (2 ** max(0, attempts - 1)))
    batch[f'next_{side}_attempt_at'] = now + delay


def _merge_processed_group_batches(current: dict[str, Any], processed: dict[str, Any]) -> dict[str, Any]:
    current_state = _group_batch_state(current)
    processed_state = processed.get('group_tick_batches') if isinstance(processed.get('group_tick_batches'), dict) else {}
    processed_rows = {str(row.get('batch_id') or ''): row for row in processed_state.get('history', []) if isinstance(row, dict) and row.get('batch_id')}
    rows = current_state.get('history') if isinstance(current_state.get('history'), list) else []
    for row in rows:
        updated = processed_rows.get(str(row.get('batch_id') or ''))
        if updated:
            for side in ('tick', 'l2'):
                for suffix in ('status', 'result', 'error', 'attempts', 'next_attempt_at', 'claim_expires_at'):
                    key = f'{side}_{suffix}' if suffix != 'next_attempt_at' else f'next_{side}_attempt_at'
                    if key in updated:
                        row[key] = updated[key]
                    elif suffix in {'result', 'error', 'next_attempt_at', 'claim_expires_at'}:
                        row.pop(key, None)
    current_state['history'] = rows
    current['group_tick_batches'] = current_state
    return current

def _process_group_tick_batches(data: dict[str, Any], now: float, *, claim_sides: bool = False) -> dict[str, Any]:
    state = _group_batch_state(data); processed = 0
    drained = 0
    blocked_groups: set[str] = set()
    for batch in state.get('history', []):
        if drained >= GROUP_TICK_MAX_BATCHES_PER_DRAIN:
            break
        if not isinstance(batch, dict):
            raise RuntimeError('invalid batch history row')
        gid = str(batch.get('group_id') or '')
        if batch.get('tick_status') != 'succeeded' and gid:
            if gid in blocked_groups:
                continue
            blocked_groups.add(gid)
        l2_claim_active = batch.get('l2_status') == 'running' and float(batch.get('l2_claim_expires_at') or 0) > now
        if batch.get('l2_status') not in {'succeeded', 'skipped'} and not l2_claim_active:
            batch['l2_status'] = 'skipped'
            batch['l2_result'] = {'skipped': True, 'reason': 'memory_plugin_retired'}
            batch.pop('l2_claim_expires_at', None)
            batch.pop('next_l2_attempt_at', None)
            if claim_sides:
                _persist_batch_side(batch, 'l2')
        if batch.get('tick_status') == 'succeeded' and batch.get('l2_status') in {'succeeded', 'skipped'}:
            continue
        tick_due = batch.get('tick_status') != 'succeeded' and _retry_due(batch, 'tick', now)
        if not tick_due:
            continue
        if not gid:
            raise RuntimeError('invalid batch group')
        if gid in state['direct_reservations']:
            continue
        if tick_due and (not claim_sides or _claim_batch_side(batch, 'tick', now)):
            if not claim_sides:
                batch['tick_attempts'] = int(batch.get('tick_attempts') or 0) + 1
            try:
                ret = _submit_payload(_topic_payload(gid, _batch_recent_context(batch)), source='qqma_group_tick10_batch')
                if not ret.get('submitted'):
                    raise RuntimeError(str(ret.get('reason') or 'submit_failed'))
                batch['tick_status'], batch['tick_result'] = 'succeeded', ret
                blocked_groups.discard(gid)
                batch.pop('next_tick_attempt_at', None); batch.pop('tick_claim_expires_at', None)
                audit('qqma_group_tick10_tick_succeeded', batch_id=batch.get('batch_id'), group_id=safe_group_id(gid), first_message_id=batch.get('first_message_id'), last_message_id=batch.get('last_message_id'), message_ids=batch.get('message_ids'), attempts=batch.get('tick_attempts'))
            except Exception as exc:
                batch['tick_status'], batch['tick_error'] = 'failed', f'{exc.__class__.__name__}: {str(exc)[:240]}'
                batch.pop('tick_claim_expires_at', None); _schedule_batch_retry(batch, 'tick', now)
                audit('qqma_group_tick10_tick_failed', batch_id=batch.get('batch_id'), group_id=safe_group_id(gid), attempts=batch.get('tick_attempts'), next_attempt_at=batch.get('next_tick_attempt_at'), error=batch.get('tick_error'))
            if claim_sides:
                _persist_batch_side(batch, 'tick')
        processed += 1
        drained += 1
    return {'processed': processed, 'capped': bool(drained >= GROUP_TICK_MAX_BATCHES_PER_DRAIN)}

def run_once() -> dict[str, Any]:
    _recover_local_direct_reservations()
    now = _now()
    # Batch submission runs outside the ingress state lock; each side persists
    # its own outcome without merging stale work over a concurrent claim.
    with _state_lock():
        batch_work = _read_state()
        migrated_pending_deadlines = _normalize_pending_window_deadlines(batch_work)
        newly_sealed = _seal_due_partial_batches(batch_work, now)
        if newly_sealed or migrated_pending_deadlines:
            _write_state(batch_work)
    group_batch_result = _process_group_tick_batches(
        batch_work,
        now,
        claim_sides=True,
    )
    group_batch_result['sealed_timeout_batches'] = len(newly_sealed)
    group_batch_result['migrated_pending_deadlines'] = migrated_pending_deadlines
    with _state_lock():
        data = _read_state()
        data.pop('followups', None)
        data.pop('activity', None)
        data.pop('groups', None)
        data['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
        _write_state(data)
    return {'group_tick_batches': group_batch_result}


def _loop() -> None:
    audit('qqma_proactive_scheduler_started')
    while not _STOP.is_set():
        try:
            run_once()
        except Exception as exc:
            audit('qqma_proactive_scheduler_tick_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        _WAKE.wait(TICK_SECONDS)
        _WAKE.clear()
    audit('qqma_proactive_scheduler_stopped')


def start() -> None:
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, name='qqma-proactive-scheduler', daemon=True)
    _THREAD.start()


def stop(timeout_seconds: float = 3.0) -> None:
    _STOP.set()
    _WAKE.set()
    thread = _THREAD
    if thread and thread.is_alive():
        thread.join(timeout=max(0.1, float(timeout_seconds or 0.1)))
