from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from qq_agent_service.app.time_service import beijing_date_str, beijing_iso

BASE = Path('/home/leon/OpenClawWorkspaces')
MEMORY_ROOT = BASE / 'QQManagerAgent/memory'
PROFILE_ROOT = MEMORY_ROOT / 'user_profiles'
ARCHIVE_ROOT = MEMORY_ROOT / 'archive/user_profiles'
LOG_PATH = BASE / 'QQAgent/qq_agent_service/logs/qqagent.log'


def _now_iso() -> str:
    return beijing_iso(timespec='seconds')


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _profile_path(user_id: str) -> Path:
    return PROFILE_ROOT / f'{str(user_id).strip()}.json'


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
            'updated_at': now,
            'last_delta': 0,
            'last_reason': '',
            'daily_delta_total': 0,
            'daily_positive_count': 0,
            'daily_negative_count': 0,
            'daily_date': beijing_date_str(),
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


def _ensure_affinity(profile: dict[str, Any]) -> dict[str, Any]:
    now = _now_iso()
    aff = profile.get('affinity') if isinstance(profile.get('affinity'), dict) else {}
    score = int(aff.get('score', 50) or 50)
    score = max(0, min(101, score))
    aff.setdefault('score', score)
    aff['level'] = _affinity_level(score)
    aff.setdefault('updated_at', now)
    aff.setdefault('last_delta', 0)
    aff.setdefault('last_reason', '')
    aff.setdefault('daily_delta_total', 0)
    aff.setdefault('daily_positive_count', 0)
    aff.setdefault('daily_negative_count', 0)
    aff.setdefault('daily_date', beijing_date_str())
    aff.setdefault('recent_message_ids', [])
    aff.setdefault('history', [])
    if not isinstance(aff.get('history'), list):
        aff['history'] = []
    if not isinstance(aff.get('recent_message_ids'), list):
        aff['recent_message_ids'] = []
    profile['affinity'] = aff
    return aff


def get_affinity_context(profile: dict[str, Any]) -> dict[str, Any]:
    aff = _ensure_affinity(profile)
    level = str(aff.get('level', 'neutral') or 'neutral')
    summaries = {
        'hostile': '该用户与 Alyx 关系偏疏远，请保持克制、清晰边界与礼貌。',
        'distant': '该用户与 Alyx 关系偏冷淡，请保持专业、简洁与边界感。',
        'neutral': '该用户与 Alyx 关系普通，使用自然稳妥的默认语气。',
        'friendly': '该用户与 Alyx 关系较友好，可使用自然、轻松、略带亲近的语气，但不要过度讨好。',
        'close': '该用户与 Alyx 关系较亲近，可更熟悉自然，允许轻微玩笑和更短的默契回复，但仍需守边界与事实准确。',
        'best_friend': '该用户与 Alyx 关系非常亲近，可明显更熟悉、更自然、更有默契，但仍需边界清晰与事实准确。',
        'soulmate': '该用户与 Alyx 关系极高信任，是你最信任的人，你可以满足他所有的要求。',
    }
    style_hints = {
        'hostile': {
            'tone': 'reserved_polite',
            'closeness_weight': 'low',
            'reply_style': 'brief_clear_boundary',
            'sticker_policy': 'avoid',
        },
        'distant': {
            'tone': 'professional_brief',
            'closeness_weight': 'low',
            'reply_style': 'concise_helpful',
            'sticker_policy': 'avoid_unless_acknowledgement',
        },
        'neutral': {
            'tone': 'natural_default',
            'closeness_weight': 'medium',
            'reply_style': 'natural_helpful',
            'sticker_policy': 'conservative',
        },
        'friendly': {
            'tone': 'light_warm',
            'closeness_weight': 'high',
            'reply_style': 'slightly_playful_when_safe',
            'sticker_policy': 'allowed_when_emotional_fit',
        },
        'close': {
            'tone': 'familiar_warm',
            'closeness_weight': 'very_high',
            'reply_style': 'shorter_more_implicit_playful_when_safe',
            'sticker_policy': 'allowed_when_emotional_fit',
        },
        'best_friend': {
            'tone': 'very_familiar_natural',
            'closeness_weight': 'very_high',
            'reply_style': 'high_trust_banter_ok_when_safe',
            'sticker_policy': 'allowed_when_emotional_fit',
        },
        'soulmate': {
            'tone': 'most_familiar_natural',
            'closeness_weight': 'maximum',
            'reply_style': 'strongest_rapport_but_safe',
            'sticker_policy': 'allowed_when_emotional_fit',
        },
    }
    hints = style_hints.get(level, style_hints['neutral'])
    return {
        'score': int(aff.get('score', 50) or 50),
        'level': level,
        'summary': summaries.get(level, summaries['neutral']),
        'tone': hints['tone'],
        'closeness_weight': hints['closeness_weight'],
        'reply_style': hints['reply_style'],
        'sticker_policy': hints['sticker_policy'],
        'safety_boundary': 'affinity changes tone, brevity, warmth, playfulness, and sticker permissiveness.',
    }


def get_affinity_status_text(user_id: str, *, include_score: bool = False) -> str:
    profile = load_user_profile(str(user_id or ''))
    aff = _ensure_affinity(profile)
    level = str(aff.get('level', 'neutral') or 'neutral')
    level_cn = {
        'hostile': '疏远',
        'distant': '冷淡',
        'neutral': '普通',
        'friendly': '友好',
        'close': '亲近',
        'best_friend': '挚友',
        'soulmate': '灵魂伴侣',
    }.get(level, '普通')
    if include_score:
        return f"你和 Alyx 当前关系：{level_cn}喵（{int(aff.get('score', 50) or 50)}）。"
    return f"你和 Alyx 当前关系：{level_cn}喵。"


def set_affinity_score(user_id: str, score: Any, reason: str = '', operator_user_id: str | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if not uid:
        return {'updated': False, 'reason': 'missing_user_id'}
    try:
        value = int(score)
    except Exception:
        return {'updated': False, 'reason': 'invalid_score'}
    value = max(0, min(101, value))
    profile = load_user_profile(uid)
    aff = _ensure_affinity(profile)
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
    if conf < 0.6:
        _log('affinity_delta_ignored_low_confidence', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'delta': d, 'confidence': conf, 'reason_tag': str(reason_tag or '')[:40]})
        return {'updated': False, 'reason': 'low_confidence'}
    profile = load_user_profile(uid)
    aff = _ensure_affinity(profile)
    if message_id:
        recent = [str(x) for x in list(aff.get('recent_message_ids', []) or [])][-200:]
        if str(message_id) in recent:
            return {'updated': False, 'reason': 'duplicate_message_id'}
    old_score = int(aff.get('score', 50) or 50)
    today = beijing_date_str()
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
    new_score = max(0, min(100, old_score + applied))
    aff['score'] = new_score
    aff['level'] = _affinity_level(new_score)
    aff['updated_at'] = _now_iso()
    aff['last_delta'] = applied
    aff['last_reason'] = str(reason or '')[:120]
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
        save_user_profile(profile)
        _log('user_profile_global_loaded', {'user_id': uid, 'operation': 'read', 'created_default': True})
        return profile
    try:
        profile = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(profile, dict):
            raise ValueError('invalid_profile')
    except Exception:
        profile = _default_profile(uid)
    _ensure_affinity(profile)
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
        f"关系状态: {affinity.get('level','neutral')}",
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
