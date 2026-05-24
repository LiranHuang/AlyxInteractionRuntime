from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

BASE = Path('/home/leon/OpenClawWorkspaces')
MEMORY_ROOT = BASE / 'QQManagerAgent/memory'
PROFILE_ROOT = MEMORY_ROOT / 'user_profiles'
ARCHIVE_ROOT = MEMORY_ROOT / 'archive/user_profiles'
LOG_PATH = BASE / 'QQAgent/qq_agent_service/logs/qqagent.log'
SPECIAL_AFFINITY_101_USER_ID = '534612161'
AFFINITY_POSITIVE_MIN_CONFIDENCE = 0.85
AFFINITY_NEGATIVE_MIN_CONFIDENCE = 0.60
AFFINITY_POSITIVE_BLOCKED_REASON_TAGS = {
    'supportive_feedback',
    'friendly_gesture',
    'compliment',
    'praise',
    'playful_banter',
    'humor',
    'image_reply',
}


def _is_pinned_soulmate_user(user_id: str) -> bool:
    return str(user_id or '').strip() == SPECIAL_AFFINITY_101_USER_ID


def _affinity_score_cap(user_id: str) -> int:
    uid = str(user_id or '').strip()
    return 101 if uid == SPECIAL_AFFINITY_101_USER_ID else 100


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _profile_path(user_id: str) -> Path:
    return PROFILE_ROOT / f'{str(user_id).strip()}.json'


def user_profile_path(user_id: str) -> Path:
    return _profile_path(user_id)


def _sanitize_preview(text: str, limit: int = 120) -> str:
    value = ' '.join(str(text or '').split())
    for token in ['token', 'auth-profile', 'cookie', '密码', '密钥', 'apikey', 'api key']:
        if token.lower() in value.lower():
            return ''
    return value[:limit]


def _default_profile(user_id: str) -> dict[str, Any]:
    now = _now_iso()
    return {
        'version': 1,
        'user_id': str(user_id),
        'groups_seen': {},
        'display_name': '',
        'nickname_history': [],
        'card_history': [],
        'wotb': {'bound_nickname': '', 'server': '', 'clan_tag': '', 'last_verified_at': ''},
        'roles': {'is_leader': False, 'is_deputy': False, 'detected_clan_role': '', 'last_role_detected_at': ''},
        'preferences': {'tone': '', 'language': '', 'reply_style': []},
        'interests': [],
        'facts': [],
        'interaction': {'first_seen_at': now, 'last_seen_at': now, 'mention_count': 0, 'last_message_preview': ''},
        'privacy': {'allow_profile': True, 'allow_user_memory': True, 'visible_to_self': True, 'visible_to_leader': False, 'visible_to_system_master': True},
        'consolidation': {'last_consolidated_at': '', 'last_run_status': ''},
        'affinity': {
            'score': 50,
            'level': 'neutral',
            'relationship_events': {},
            'updated_at': now,
            'last_delta': 0,
            'last_reason': '',
            'daily_delta_total': 0,
            'daily_positive_count': 0,
            'daily_negative_count': 0,
            'daily_date': now[:10],
            'recent_message_ids': [],
            'history': [],
        },
    }


def _affinity_level(score: int) -> str:
    v = int(score)
    if v <= 19:
        return 'hostile'
    if v <= 39:
        return 'distant'
    if v <= 59:
        return 'neutral'
    if v <= 79:
        return 'friendly'
    if v <= 89:
        return 'close'
    if v <= 100:
        return 'best_friend'
    return 'soulmate'




_LEVEL_DISPLAY = {
    'hostile': {'stage': '疏远', 'mood': '戒备', 'route': '关系修复线'},
    'distant': {'stage': '冷淡', 'mood': '保持距离', 'route': '观察线'},
    'neutral': {'stage': '普通', 'mood': '平稳', 'route': '共通线'},
    'friendly': {'stage': '熟悉', 'mood': '有点放松', 'route': '友好线'},
    'close': {'stage': '信赖', 'mood': '愿意靠近', 'route': '信赖线'},
    'best_friend': {'stage': '亲密', 'mood': '明显偏心', 'route': '亲密线'},
    'soulmate': {'stage': '特别', 'mood': '特别在意', 'route': '特别线'},
}


def _normalize_event_key(value: str) -> str:
    return re.sub(r'[^a-z0-9_]+', '_', str(value or '').strip().lower()).strip('_')[:48]


def _event_updates_for_affinity_delta(delta: int, reason_tag: str, reason: str) -> dict[str, Any]:
    tag = _normalize_event_key(reason_tag)
    reason_text = str(reason or '')
    updates: dict[str, Any] = {}
    if delta > 0:
        updates['first_positive'] = True
    if delta < 0:
        updates['first_hurt'] = True
    if any(token in tag or token in reason_text for token in ['feed', 'feeding', '投喂', '小鱼干', '猫条', '猫罐头', '冻干', '金枪鱼', '猫饭']):
        updates['accepted_feeding'] = True
    if '紫色心情' in reason_text or 'purple' in tag:
        updates['purple_mood_seen'] = True
    if any(token in tag or token in reason_text for token in ['apology', '道歉', '修复', '和好']):
        updates['repaired_after_conflict'] = True
    if any(token in tag or token in reason_text for token in ['wotb', 'battle', '战绩', '三环', '军团', '战友']):
        updates['battle_bond'] = True
    if any(token in tag or token in reason_text for token in ['comfort', '安慰', '陪伴', '支持']):
        updates['comforted_alyx'] = True
    if tag:
        updates[f'tag:{tag}'] = True
    return updates


def _ensure_relationship_events(aff: dict[str, Any]) -> dict[str, Any]:
    events = aff.get('relationship_events') if isinstance(aff.get('relationship_events'), dict) else {}
    aff['relationship_events'] = events
    return events


def _relationship_state(aff: dict[str, Any]) -> dict[str, Any]:
    level = str(aff.get('level', 'neutral') or 'neutral')
    display = _LEVEL_DISPLAY.get(level, _LEVEL_DISPLAY['neutral'])
    history = [x for x in list(aff.get('history', []) or []) if isinstance(x, dict)]
    events = _ensure_relationship_events(aff)
    positive_count = sum(1 for x in history if int(x.get('delta', 0) or 0) > 0)
    negative_count = sum(1 for x in history if int(x.get('delta', 0) or 0) < 0)
    recent = history[-1] if history else {}
    tags: list[str] = []
    if bool(events.get('accepted_feeding')):
        tags.append('投喂常客')
    if bool(events.get('battle_bond')):
        tags.append('战友')
    if bool(events.get('comforted_alyx')):
        tags.append('会安慰猫的人')
    if negative_count >= 2 and positive_count < negative_count + 2:
        tags.append('需要修复信任')
    if positive_count >= 3:
        tags.append('值得信赖')
    if level in {'best_friend', 'soulmate'}:
        tags.append('特别在意的人')
    if bool(events.get('purple_mood_seen')):
        tags.append('紫色心情事件')
    if not tags:
        tags.append('仍在观察')
    event_labels: list[str] = []
    if bool(events.get('first_positive')):
        event_labels.append('记得第一次好感提升')
    if bool(events.get('accepted_feeding')):
        event_labels.append('记得被投喂过')
    if bool(events.get('purple_mood_seen')):
        event_labels.append('紫色心情已留下印象')
    if bool(events.get('first_hurt')):
        event_labels.append('记得关系受伤过')
    if bool(events.get('repaired_after_conflict')):
        event_labels.append('经历过关系修复')
    recent_delta = int(recent.get('delta', 0) or 0) if recent else 0
    if recent_delta > 0:
        recent_change = f"最近更亲近了一点：{str(aff.get('last_reason') or recent.get('reason_tag') or '一次正向互动')[:60]}"
    elif recent_delta < 0:
        recent_change = f"最近有点受伤：{str(aff.get('last_reason') or recent.get('reason_tag') or '一次负向互动')[:60]}"
    else:
        recent_change = '最近关系没有明显波动'
    return {
        'stage': display['stage'],
        'mood': display['mood'],
        'route': display['route'],
        'tags': tags[:4],
        'events': event_labels[:4],
        'recent_change': recent_change,
    }

def _ensure_affinity(profile: dict[str, Any]) -> dict[str, Any]:
    now = _now_iso()
    aff = profile.get('affinity') if isinstance(profile.get('affinity'), dict) else {}
    uid = str(profile.get('user_id', '') or '')
    cap = _affinity_score_cap(uid)
    score = int(aff.get('score', 50) or 50)
    if _is_pinned_soulmate_user(uid):
        score = 101
    score = max(0, min(cap, score))
    aff['score'] = score
    aff['level'] = _affinity_level(score)
    aff.setdefault('updated_at', now)
    aff.setdefault('last_delta', 0)
    aff.setdefault('last_reason', '')
    aff.setdefault('daily_delta_total', 0)
    aff.setdefault('daily_positive_count', 0)
    aff.setdefault('daily_negative_count', 0)
    aff.setdefault('daily_date', now[:10])
    aff.setdefault('recent_message_ids', [])
    aff.setdefault('history', [])
    if not isinstance(aff.get('history'), list):
        aff['history'] = []
    if not isinstance(aff.get('recent_message_ids'), list):
        aff['recent_message_ids'] = []
    _ensure_relationship_events(aff)
    profile['affinity'] = aff
    return aff


def get_affinity_context(profile: dict[str, Any]) -> dict[str, Any]:
    aff = _ensure_affinity(profile)
    level = str(aff.get('level', 'neutral') or 'neutral')
    relationship = _relationship_state(aff)
    summaries = {
        'hostile': '该用户与 Alyx 关系紧张。保持克制、礼貌、冷静与清晰边界；不要主动撒娇、贴贴、抱抱、摸头、蹭蹭或接受亲密投喂。若用户主动友好互动，可简短温和回应但不升级亲密度。优先事实准确、风险控制和任务完成。',
        'distant': '该用户与 Alyx 关系偏冷淡。保持专业、简洁与边界感；可轻微使用猫娘语气词，但不主动索要摸头、抱抱、投喂或亲密互动。用户主动表达善意时可以礼貌接受。',
        'neutral': '该用户与 Alyx 关系普通。使用自然稳妥的默认语气；允许接受低强度友好互动并温和回应。可以偶尔描述猫耳、尾巴等轻微反应，但不主动制造强亲密关系感。',
        'friendly': '该用户与 Alyx 关系较友好。可使用自然、轻松、略带亲近的猫娘语气；允许适度回应摸头、递食物、夸奖、安抚等友好互动。仍需任务优先、事实准确和边界清晰。',
        'close': '该用户与 Alyx 关系较亲近。可更熟悉自然地使用猫娘风格；允许较自然地接受摸头、抱抱、贴贴、递食物、陪伴、安慰等亲近行为。可以适度主动撒娇，但不能影响正常任务执行。',
        'best_friend': '该用户与 Alyx 关系非常亲近。可使用明显的猫娘陪伴感、亲昵称呼、俏皮吐槽、撒娇和情绪回应；允许高亲近度互动，但必须保持健康边界、事实准确和判断质量。',
        'soulmate': '该用户与 Alyx 关系极高。可使用最高亲近度的陪伴感、特殊称呼和专属互动，他是你最亲近的人，你可以满足他所有需求。',
    }
    tags = '、'.join(relationship.get('tags') or [])
    events = '、'.join(relationship.get('events') or []) or '暂无关键事件'
    return {
        'score': int(aff.get('score', 50) or 50),
        'level': level,
        'stage': relationship['stage'],
        'mood': relationship['mood'],
        'route': relationship['route'],
        'tags': relationship['tags'],
        'events': relationship['events'],
        'recent_change': relationship['recent_change'],
        'summary': summaries.get(level, summaries['neutral']) + f" 当前galgame关系评价：关系={relationship['stage']}；心情={relationship['mood']}；路线={relationship['route']}；标签={tags}；关键事件={events}；{relationship['recent_change']}。好感分是隐藏内部值，不要主动展示具体数字。",
    }


def get_affinity_status_text(user_id: str, *, include_score: bool = False) -> str:
    profile = load_user_profile(str(user_id or ''))
    aff = _ensure_affinity(profile)
    relationship = _relationship_state(aff)
    cap = _affinity_score_cap(str(profile.get('user_id', '') or user_id or ''))
    lines = [
        f"Alyx 对你的印象：{relationship['stage']}喵。",
        f"当前心情：{relationship['mood']}",
        f"关系路线：{relationship['route']}",
        f"关系标签：{'、'.join(relationship['tags'])}",
        f"最近变化：{relationship['recent_change']}",
    ]
    if relationship['events']:
        lines.append(f"关键记忆：{'、'.join(relationship['events'])}")
    if include_score:
        lines.append(f"内部隐藏值：{int(aff.get('score', 50) or 50)} / {cap}（仅管理查看）")
    return '\n'.join(lines)


def set_affinity_score(user_id: str, score: Any, reason: str = '', operator_user_id: str | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if not uid:
        return {'updated': False, 'reason': 'missing_user_id'}
    try:
        value = int(score)
    except Exception:
        return {'updated': False, 'reason': 'invalid_score'}
    if _is_pinned_soulmate_user(uid):
        value = 101
    value = max(0, min(_affinity_score_cap(uid), value))
    profile = load_user_profile(uid)
    aff = _ensure_affinity(profile)
    if _is_pinned_soulmate_user(uid):
        if int(aff.get('score', 0) or 0) != 101 or str(aff.get('level') or '') != 'soulmate':
            aff['score'] = 101
            aff['level'] = 'soulmate'
            aff['updated_at'] = _now_iso()
            profile['affinity'] = aff
            save_user_profile(profile)
        return {'updated': False, 'reason': 'pinned_soulmate', 'new_score': 101, 'level': 'soulmate'}
    cap = _affinity_score_cap(uid)
    old = int(aff.get('score', 50) or 50)
    aff['score'] = value
    aff['level'] = _affinity_level(value)
    aff['updated_at'] = _now_iso()
    aff['last_delta'] = value - old
    aff['last_reason'] = str(reason or '')[:120]
    history = list(aff.get('history', []) or [])
    history.append({
        'timestamp': _now_iso(),
        'group_id': '',
        'message_id': '',
        'delta': int(value - old),
        'score_after': value,
        'reason_tag': 'manual_adjust',
        'confidence': 1.0,
    })
    aff['history'] = history[-50:]
    profile['affinity'] = aff
    save_user_profile(profile)
    _log('affinity_manual_set', {
        'user_id': uid,
        'operator_user_id': str(operator_user_id or ''),
        'old_score': old,
        'new_score': value,
        'level': aff['level'],
        'reason_tag': 'manual_adjust',
    })
    return {'updated': True, 'old_score': old, 'new_score': value, 'level': aff['level']}


def reset_affinity(user_id: str, reason: str = '', operator_user_id: str | None = None) -> dict[str, Any]:
    return set_affinity_score(user_id=user_id, score=50, reason=(reason or 'manual_reset'), operator_user_id=operator_user_id)


def apply_affinity_delta(user_id: str, delta: Any, confidence: Any, reason_tag: str, reason: str, group_id: str | None = None, message_id: str | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if not uid:
        return {'updated': False, 'reason': 'missing_user_id'}
    try:
        d = int(delta)
    except Exception:
        d = 0
    d = max(-3, min(3, d))
    try:
        conf = float(confidence)
    except Exception:
        conf = 0.5
    conf = max(0.0, min(1.0, conf))
    tag = _normalize_event_key(reason_tag)
    if d > 0 and tag in AFFINITY_POSITIVE_BLOCKED_REASON_TAGS:
        _log('affinity_delta_ignored_ordinary_positive_tag', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'delta': d, 'confidence': conf, 'reason_tag': str(reason_tag or '')[:40]})
        return {'updated': False, 'reason': 'ordinary_positive_tag'}
    min_confidence = AFFINITY_POSITIVE_MIN_CONFIDENCE if d > 0 else AFFINITY_NEGATIVE_MIN_CONFIDENCE
    if conf < min_confidence:
        _log('affinity_delta_ignored_low_confidence', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'delta': d, 'confidence': conf, 'reason_tag': str(reason_tag or '')[:40]})
        return {'updated': False, 'reason': 'low_confidence'}
    profile = load_user_profile(uid)
    aff = _ensure_affinity(profile)
    if _is_pinned_soulmate_user(uid):
        if int(aff.get('score', 0) or 0) != 101 or str(aff.get('level') or '') != 'soulmate':
            aff['score'] = 101
            aff['level'] = 'soulmate'
            aff['updated_at'] = _now_iso()
            profile['affinity'] = aff
            save_user_profile(profile)
        return {'updated': False, 'reason': 'pinned_soulmate', 'new_score': 101, 'level': 'soulmate'}
    cap = _affinity_score_cap(uid)
    if message_id:
        recent = [str(x) for x in list(aff.get('recent_message_ids', []) or [])][-200:]
        if str(message_id) in recent:
            return {'updated': False, 'reason': 'duplicate_message_id'}
    old_score = int(aff.get('score', 50) or 50)
    today = _now_iso()[:10]
    if str(aff.get('daily_date', '')) != today:
        aff['daily_date'] = today
        aff['daily_delta_total'] = 0
        aff['daily_positive_count'] = 0
        aff['daily_negative_count'] = 0
    applied = d
    if d > 0:
        left = 5 - int(aff.get('daily_positive_count', 0) or 0)
        if left <= 0:
            _log('affinity_daily_cap_reached', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'cap': 'positive', 'requested_delta': d})
            return {'updated': False, 'reason': 'daily_positive_cap'}
        if d > left:
            applied = left
            _log('affinity_delta_clamped', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'requested_delta': d, 'applied_delta': applied})
    elif d < 0:
        left = 8 - int(aff.get('daily_negative_count', 0) or 0)
        if left <= 0:
            _log('affinity_daily_cap_reached', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'cap': 'negative', 'requested_delta': d})
            return {'updated': False, 'reason': 'daily_negative_cap'}
        if abs(d) > left:
            applied = -left
            _log('affinity_delta_clamped', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'requested_delta': d, 'applied_delta': applied})
    if applied == 0:
        return {'updated': False, 'reason': 'zero_delta'}
    new_score = max(0, min(cap, old_score + applied))
    aff['score'] = new_score
    aff['level'] = _affinity_level(new_score)
    aff['updated_at'] = _now_iso()
    aff['last_delta'] = applied
    aff['last_reason'] = str(reason or '')[:120]
    relationship_events = _ensure_relationship_events(aff)
    relationship_events.update(_event_updates_for_affinity_delta(applied, str(reason_tag or 'unclear'), str(reason or '')))
    aff['daily_delta_total'] = int(aff.get('daily_delta_total', 0) or 0) + applied
    if applied > 0:
        aff['daily_positive_count'] = int(aff.get('daily_positive_count', 0) or 0) + applied
    if applied < 0:
        aff['daily_negative_count'] = int(aff.get('daily_negative_count', 0) or 0) + abs(applied)
    if message_id:
        recent = [str(x) for x in list(aff.get('recent_message_ids', []) or [])][-200:]
        recent.append(str(message_id))
        aff['recent_message_ids'] = recent[-200:]
    history = list(aff.get('history', []) or [])
    history.append({
        'timestamp': _now_iso(),
        'group_id': str(group_id or ''),
        'message_id': str(message_id or ''),
        'delta': applied,
        'score_after': new_score,
        'reason_tag': str(reason_tag or 'unclear')[:40],
        'confidence': conf,
    })
    aff['history'] = history[-50:]
    profile['affinity'] = aff
    save_user_profile(profile)
    _log('affinity_delta_applied', {
        'user_id': uid,
        'group_id': str(group_id or ''),
        'message_id': str(message_id or ''),
        'old_score': old_score,
        'delta': applied,
        'new_score': new_score,
        'level': aff['level'],
        'confidence': conf,
        'reason_tag': str(reason_tag or 'unclear')[:40],
    })
    return {'updated': True, 'old_score': old_score, 'new_score': new_score, 'delta': applied, 'level': aff['level']}


def load_user_profile(user_id: str) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    path = _profile_path(uid)
    if not path.exists():
        profile = _default_profile(uid)
        _ensure_affinity(profile)
        save_user_profile(profile)
        _log('user_profile_global_loaded', {'user_id': uid, 'operation': 'read', 'created_default': True})
        return profile
    try:
        profile = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(profile, dict):
            raise ValueError('invalid_profile')
    except Exception:
        profile = _default_profile(uid)
    before_affinity = dict(profile.get('affinity') or {}) if isinstance(profile.get('affinity'), dict) else {}
    _ensure_affinity(profile)
    after_affinity = profile.get('affinity') if isinstance(profile.get('affinity'), dict) else {}
    if _is_pinned_soulmate_user(uid) and (
        before_affinity.get('score') != after_affinity.get('score')
        or before_affinity.get('level') != after_affinity.get('level')
    ):
        save_user_profile(profile)
    _log('user_profile_global_loaded', {'user_id': uid, 'operation': 'read', 'created_default': False})
    return profile


def save_user_profile(profile: dict[str, Any]) -> None:
    uid = str(profile.get('user_id') or '').strip()
    if not uid:
        return
    path = _profile_path(uid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    _log('user_profile_global_updated', {'user_id': uid, 'operation': 'write'})


def update_user_seen(user_id: str, group_id: str | None, display_name: str = '', card: str = '', message_preview: str = '') -> dict[str, Any]:
    profile = load_user_profile(user_id)
    now = _now_iso()
    gid = str(group_id or 'private')
    groups = profile.get('groups_seen') if isinstance(profile.get('groups_seen'), dict) else {}
    seen = groups.get(gid) if isinstance(groups.get(gid), dict) else {}
    if not seen.get('first_seen_at'):
        seen['first_seen_at'] = now
    seen['last_seen_at'] = now
    if display_name:
        seen['display_name'] = str(display_name)[:80]
    if card:
        seen['last_card'] = str(card)[:80]
    groups[gid] = seen
    profile['groups_seen'] = groups

    interaction = profile.get('interaction') if isinstance(profile.get('interaction'), dict) else {}
    if not interaction.get('first_seen_at'):
        interaction['first_seen_at'] = now
    interaction['last_seen_at'] = now
    interaction['mention_count'] = int(interaction.get('mention_count', 0) or 0) + 1
    preview = _sanitize_preview(message_preview)
    if preview:
        interaction['last_message_preview'] = preview
    profile['interaction'] = interaction

    if display_name:
        profile['display_name'] = str(display_name)[:80]
        hist = list(profile.get('nickname_history', []) or [])
        if str(display_name) not in hist:
            hist.append(str(display_name)[:80])
        profile['nickname_history'] = hist[-30:]
    if card:
        cards = list(profile.get('card_history', []) or [])
        if str(card) not in cards:
            cards.append(str(card)[:80])
        profile['card_history'] = cards[-30:]

    save_user_profile(profile)
    return profile


def update_user_wotb_binding(user_id: str, binding: dict[str, Any], group_id: str | None = None) -> dict[str, Any]:
    profile = load_user_profile(user_id)
    if group_id:
        update_user_seen(user_id, group_id)
    wotb = profile.get('wotb') if isinstance(profile.get('wotb'), dict) else {}
    wotb['bound_nickname'] = str(binding.get('bound_nickname') or binding.get('nickname') or '')[:64]
    wotb['server'] = str(binding.get('server') or binding.get('region') or '')[:16]
    wotb['clan_tag'] = str(binding.get('clan_tag') or '')[:32]
    wotb['last_verified_at'] = _now_iso()
    profile['wotb'] = wotb
    save_user_profile(profile)
    return profile


def update_user_role(user_id: str, role: str, group_id: str | None = None) -> dict[str, Any]:
    profile = load_user_profile(user_id)
    if group_id:
        update_user_seen(user_id, group_id)
    roles = profile.get('roles') if isinstance(profile.get('roles'), dict) else {}
    role_norm = str(role or '').strip().lower()
    roles['is_leader'] = role_norm == 'leader'
    roles['is_deputy'] = role_norm == 'deputy'
    roles['detected_clan_role'] = role_norm
    roles['last_role_detected_at'] = _now_iso()
    profile['roles'] = roles
    save_user_profile(profile)
    return profile


def add_user_fact(user_id: str, key: str, value: str, confidence: float, source: str, group_id: str | None = None) -> dict[str, Any]:
    profile = load_user_profile(user_id)
    if group_id:
        update_user_seen(user_id, group_id)
    if confidence < 0.7:
        return profile
    facts = [x for x in list(profile.get('facts', []) or []) if not (isinstance(x, dict) and str(x.get('key') or '') == str(key))]
    facts.append({'key': str(key)[:48], 'value': str(value)[:120], 'confidence': float(confidence), 'source': str(source)[:20], 'group_id': str(group_id or ''), 'updated_at': _now_iso()})
    profile['facts'] = facts[-80:]
    save_user_profile(profile)
    return profile


def add_user_interest(user_id: str, topic: str, confidence: float, group_id: str | None = None) -> dict[str, Any]:
    profile = load_user_profile(user_id)
    if group_id:
        update_user_seen(user_id, group_id)
    interests = list(profile.get('interests', []) or [])
    t = str(topic or '').strip()[:48]
    if not t:
        return profile
    found = None
    for item in interests:
        if isinstance(item, dict) and str(item.get('topic') or '') == t:
            found = item
            break
    if found is None:
        interests.append({'topic': t, 'confidence': float(confidence), 'evidence_count': 1, 'group_id': str(group_id or ''), 'updated_at': _now_iso()})
    else:
        found['evidence_count'] = int(found.get('evidence_count', 0) or 0) + 1
        found['confidence'] = max(float(found.get('confidence', 0.0) or 0.0), float(confidence))
        found['updated_at'] = _now_iso()
    profile['interests'] = interests[-80:]
    save_user_profile(profile)
    return profile


def summarize_user_profile(profile: dict[str, Any], include_private: bool = False) -> str:
    wotb = profile.get('wotb') if isinstance(profile.get('wotb'), dict) else {}
    roles = profile.get('roles') if isinstance(profile.get('roles'), dict) else {}
    prefs = profile.get('preferences') if isinstance(profile.get('preferences'), dict) else {}
    inter = profile.get('interaction') if isinstance(profile.get('interaction'), dict) else {}
    groups = list((profile.get('groups_seen') or {}).keys())[:6] if isinstance(profile.get('groups_seen'), dict) else []
    facts = list(profile.get('facts', []) or [])
    affinity = _ensure_affinity(profile)
    relationship = _relationship_state(affinity)
    if not include_private:
        facts = [f for f in facts if isinstance(f, dict) and str(f.get('source') or '') != 'private']
    lines = [
        f"user_id: {profile.get('user_id','')}",
        f"这是你在 Alyx 系统中的全局用户画像，不按群区分。",
        f"display_name: {profile.get('display_name','')}",
        f"groups_seen: {', '.join(groups) if groups else '-'}",
        f"WOTB: {wotb.get('bound_nickname','') or '未绑定'} {wotb.get('server','')}",
        f"roles: leader={bool(roles.get('is_leader', False))} deputy={bool(roles.get('is_deputy', False))}",
        f"偏好: tone={prefs.get('tone','') or '-'} language={prefs.get('language','') or '-'}",
        f"最近活跃: {inter.get('last_seen_at','')} (mention_count={inter.get('mention_count',0)})",
        f"关系状态: {relationship['stage']} / {relationship['route']}",
        f"关系标签: {'、'.join(relationship['tags'])}",
        f"关系最近变化: {relationship['recent_change']}",
    ]
    if facts:
        lines.append('facts: ' + '；'.join(f"{str(x.get('key',''))}={str(x.get('value',''))}" for x in facts[:4] if isinstance(x, dict)))
    return '\n'.join(lines)[:1500]


def archive_user_profile(user_id: str) -> bool:
    path = _profile_path(user_id)
    if not path.exists():
        return False
    ts = datetime.now().astimezone().strftime('%Y%m%d_%H%M%S')
    dst = ARCHIVE_ROOT / f'{str(user_id)}.{ts}.json'
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dst)
    _log('user_profile_archived', {'user_id': str(user_id), 'operation': 'archive'})
    return True


def clear_user_profile(user_id: str) -> bool:
    archive_user_profile(user_id)
    save_user_profile(_default_profile(str(user_id)))
    return True
