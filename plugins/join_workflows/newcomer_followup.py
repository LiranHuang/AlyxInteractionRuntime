from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from alyx_interaction_runtime.app.runtime_paths import state_root
from typing import Any

from alyx_plugin_sdk import FrameworkBridge

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_PATH = state_root() / 'join_request' / 'newcomer_followups.json'
FOLLOWUP_TTL_SECONDS = 24 * 60 * 60
NEWCOMER_NON_AT_MAX_SUBMISSIONS = 5
NEWCOMER_LOW_SIGNAL_PATTERN = re.compile(r'^(好|好的?|(好滴)+|好嘞|嗯|哦|行|草|笑死|哈哈+|hhh+|6+|来了|在|不是|没有|可以|谢谢|谢了|收到|ok|OK|牛逼|nb|乐)$', re.I)
_FRAMEWORK_BRIDGE: FrameworkBridge | None = None


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('join workflows newcomer follow-up framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


def _read_state() -> dict[str, Any]:
    try:
        if STATE_PATH.exists():
            data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}
    return {}


def _write_state(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(STATE_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(STATE_PATH)


def _key(group_id: str | int | None, user_id: str | int | None) -> str:
    return f'{str(group_id or "").strip()}:{str(user_id or "").strip()}'


def _prune(state: dict[str, Any], now_ts: float | None = None) -> dict[str, Any]:
    now = float(now_ts or time.time())
    out: dict[str, Any] = {}
    for key, item in state.items():
        if not isinstance(item, dict):
            continue
        expires_at = float(item.get('expires_at') or 0)
        if expires_at > now:
            out[str(key)] = item
    return out


def activate(group_id: str | int | None, user_id: str | int | None, *, welcome_sent_at: float | None = None) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if not gid or not uid:
        return {}
    now = float(welcome_sent_at or time.time())
    state = _prune(_read_state(), now)
    item = {
        'group_id': gid,
        'user_id': uid,
        'created_at': now,
        'expires_at': now + FOLLOWUP_TTL_SECONDS,
    }
    state[_key(gid, uid)] = item
    _write_state(state)
    return item


def active_item(group_id: str | int | None, user_id: str | int | None, *, now_ts: float | None = None) -> dict[str, Any] | None:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if not gid or not uid:
        return None
    now = float(now_ts or time.time())
    raw_state = _read_state()
    state = _prune(raw_state, now)
    if len(state) != len(raw_state):
        _write_state(state)
    item = state.get(_key(gid, uid))
    return item if isinstance(item, dict) else None


def _should_submit_newcomer_non_at(text: str, item: dict[str, Any], *, now_ts: float | None = None) -> tuple[bool, str]:
    clean = re.sub(r'\s+', ' ', str(text or '').strip())
    if not clean:
        return False, 'empty_text'
    if NEWCOMER_LOW_SIGNAL_PATTERN.fullmatch(clean):
        return False, 'low_signal_short_ack'
    now = float(now_ts or time.time())
    submitted_count = int((item or {}).get('submitted_count') or 0)
    if submitted_count >= NEWCOMER_NON_AT_MAX_SUBMISSIONS:
        return False, 'max_submissions_reached'
    return True, 'active_newcomer_followup'


def _mark_newcomer_non_at_submitted(group_id: str, user_id: str, *, now_ts: float | None = None) -> None:
    now = float(now_ts or time.time())
    state = _prune(_read_state(), now)
    key = _key(group_id, user_id)
    item = state.get(key)
    if not isinstance(item, dict):
        return
    item['last_submitted_at'] = now
    item['submitted_count'] = int(item.get('submitted_count') or 0) + 1
    state[key] = item
    _write_state(state)


def _payload_base(*, task_type: str, group_id: str, user_id: str, content: str, message_id: str = '', recent: list[dict] | None = None, current_speaker: dict[str, Any] | None = None) -> dict[str, Any]:
    speaker = current_speaker if isinstance(current_speaker, dict) else {
        'user_id': user_id,
        'group_id': group_id,
        'display_name': user_id,
        'card': '',
        'nickname': '',
        'roles': ['user'],
    }
    display_name = str(speaker.get('display_name') or speaker.get('card') or speaker.get('nickname') or user_id)
    base_payload = {
        'message_id': str(message_id or ''),
        'user': {'user_id': user_id, 'role': 'user'},
        'group': {'group_id': group_id, 'allowed': True},
        'newcomer_followup': {
            'enabled': True,
            'ttl_hours': 24,
            'route': 'bound_group_session',
        },
    }
    payload, _ = _framework_bridge().build_qqma_prompt_payload(
        base_payload=base_payload,
        task_type=task_type,
        current_text=content,
        raw_content=content,
        user_id=user_id,
        group_id=group_id,
        display_name=display_name,
        sender_card=str(speaker.get('card') or ''),
        nickname=str(speaker.get('nickname') or ''),
        current_speaker=speaker,
        recent=list(recent or []),
        quoted_context_obj={'present': False, 'text': ''},
        quoted_context='',
    )
    return payload


def submit_join_notice(*, group_id: str, user_id: str, event_id: str, welcome_text: str = '', join_request_comment: str = '', recent: list[dict] | None = None) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    mid = str(event_id or '').strip()
    if not gid or not uid or not mid:
        return {'submitted': False, 'reason': 'missing_group_user_or_event'}
    activate(gid, uid)
    if gid == '894271601':
        card_hint = '军团+游戏昵称'
        content = (
            f'系统通知：新成员 @{uid} 刚加入外部群 {gid}。'
            f'请 Alyx 在本群绑定的 QQMA session 里主动跟进新人入群，语气可爱亲切，可以轻量使用“喵～”“哦”等语气词，简短欢迎、提醒修改群名片为“{card_hint}”，告诉新人如果已正式进团就按图中二维码提示申请主群，并补一句“需要氪金可以私聊我哦”；不要解释群号展示规则，不要额外转述二维码信息，并邀请新人有问题直接说。'
        )
    else:
        card_hint = 'x团+【个性名】+游戏昵称'
        content = (
            f'系统通知：新成员 @{uid} 刚加入群 {gid}。'
            f'请 Alyx 在本群绑定的 QQMA session 里主动跟进新人入群，简短欢迎、提醒修改群名片为“{card_hint}”，补一句“需要氪金可以私聊我哦”，并邀请新人有问题直接说。'
        )
    if welcome_text:
        content += f'\nAIR已经发送的欢迎语：{welcome_text}'
    remark = re.sub(r'\s+', ' ', str(join_request_comment or '').strip())
    if remark:
        content += f'\n入群申请备注（仅供理解新人来意，不要原文复述或泄露不必要隐私）：{remark[:300]}'
    payload = _payload_base(task_type='newcomer_joined', group_id=gid, user_id=uid, content=content, message_id=mid, recent=recent or [])
    result = _framework_bridge().submit_air_model_task(
        payload, scene='group', user_id=uid, group_id=gid, message_id=mid,
    )
    return {'submitted': True, 'result': result, 'session_key': str((result or {}).get('session_id') or '') if isinstance(result, dict) else ''}


def submit_newcomer_non_at_message(*, group_id: str, user_id: str, text: str, message_id: str = '', recent: list[dict] | None = None, current_speaker: dict[str, Any] | None = None) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    clean = str(text or '').strip()
    item = active_item(gid, uid)
    if not item:
        return {'submitted': False, 'reason': 'not_active_newcomer'}
    should_submit, reason = _should_submit_newcomer_non_at(clean, item)
    if not should_submit:
        return {'submitted': False, 'reason': reason}
    seed = str(message_id or hashlib.sha256(
        f'{gid}\0{uid}\0{float(item.get("created_at") or 0)}\0{int(item.get("submitted_count") or 0)}\0{clean}'.encode('utf-8'),
    ).hexdigest())
    payload = _payload_base(task_type='newcomer_group_chat', group_id=gid, user_id=uid, content=clean, message_id=seed, recent=recent or [], current_speaker=current_speaker)
    payload['observed_subsession_lane'] = 'observed_newcomer_' + hashlib.sha256(seed.encode('utf-8')).hexdigest()[:8]
    payload['newcomer_followup']['route'] = 'short_lived_observed_subsession'
    payload['newcomer_followup']['short_lifecycle'] = {'enabled': True, 'ttl_seconds': 180, 'writeback': 'group_memory_and_turn_correlation_only'}
    result = _framework_bridge().submit_air_model_task(
        payload, scene='group', user_id=uid, group_id=gid, message_id=seed,
    )
    _mark_newcomer_non_at_submitted(gid, uid)
    return {'submitted': True, 'result': result, 'session_key': str((result or {}).get('session_id') or '') if isinstance(result, dict) else '', 'expires_at': item.get('expires_at'), 'reason': reason}
