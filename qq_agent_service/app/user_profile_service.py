from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BASE = Path('/home/leon/OpenClawWorkspaces')
MEMORY_ROOT = BASE / 'QQManagerAgent/memory'
PROFILE_ROOT = MEMORY_ROOT / 'user_profiles'
ARCHIVE_ROOT = MEMORY_ROOT / 'archive/user_profiles'
LOG_PATH = BASE / 'QQAgent/qq_agent_service/logs/qqagent.log'
SPECIAL_AFFINITY_101_USER_ID = '534612161'
AFFINITY_POSITIVE_MIN_CONFIDENCE = 0.70
AFFINITY_POSITIVE_STORY_EARLY_MIN_CONFIDENCE = 0.65
AFFINITY_NEGATIVE_MIN_CONFIDENCE = 0.60
IMPRESSION_MIN_CONFIDENCE = 0.65
AFFINITY_POSITIVE_BLOCKED_REASON_TAGS = {
    'emoji_only',
    'image_reply',
    'one_off_flirt',
    'spam',
}

# Galgame affinity feedback protocol:
# only declared relationship-event tags can change score.
AFFINITY_POSITIVE_EVENT_TAGS = {
    'trust_build',
    'care_support',
    'helpful_action',
    'gift_feed',
    'promise_kept',
    'quality_companionship',
    'supportive_feedback',
    'friendly_gesture',
    'compliment',
    'praise',
    'playful_banter',
}
AFFINITY_NEGATIVE_EVENT_TAGS = {
    'hurtful_words',
    'broken_promise',
    'boundary_violation',
    'dishonesty',
    'hostile_action',
    'neglect',
}

AFFINITY_STORY_EARLY_RELAXED_TAGS = {
    'gift_feed',
    'quality_companionship',
    'care_support',
    'trust_build',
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


def user_profile_impression_path(user_id: str) -> Path:
    return PROFILE_ROOT / f'{str(user_id).strip()}.md'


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
        'impressions': {'summary': '', 'tags': [], 'notes': [], 'history': [], 'updated_at': now},
        'interaction': {'first_seen_at': now, 'last_seen_at': now, 'mention_count': 0, 'last_message_preview': ''},
        'privacy': {'allow_profile': True, 'allow_user_memory': True, 'visible_to_self': True, 'visible_to_leader': False, 'visible_to_system_master': True},
        'consolidation': {'last_consolidated_at': '', 'last_run_status': ''},
        'affinity': {
            'score': 50,
            'affinity_score': 50,
            'trust_score': 50,
            'level': 'neutral',
            'stage': 'neutral',
            'story_points': 0,
            'chapter': 1,
            'chapter_progress': 0,
            'route_flags': [],
            'memory_album': [],
            'daily_quests': [],
            'weekly_quests': [],
            'branch_history': [],
            'last_event_type': 'casual',
            'relationship_events': {},
            'updated_at': now,
            'last_delta': 0,
            'last_trust_delta': 0,
            'last_reason': '',
            'daily_delta_total': 0,
            'daily_positive_count': 0,
            'daily_negative_count': 0,
            'daily_trust_positive_count': 0,
            'daily_trust_negative_count': 0,
            'daily_date': now[:10],
            'recent_message_ids': [],
            'history': [],
        },
    }


def _sanitize_impression_text(text: Any, limit: int = 160) -> str:
    value = ' '.join(str(text or '').split())
    if not value:
        return ''
    for token in ['token', 'auth-profile', 'cookie', '密码', '密钥', 'apikey', 'api key', '登录码', '2fa', '私钥', 'password']:
        if token.lower() in value.lower():
            return ''
    return value[:limit]


def _ensure_impressions(profile: dict[str, Any]) -> dict[str, Any]:
    now = _now_iso()
    impressions = profile.get('impressions') if isinstance(profile.get('impressions'), dict) else {}
    impressions.setdefault('summary', '')
    impressions.setdefault('tags', [])
    impressions.setdefault('notes', [])
    impressions.setdefault('history', [])
    impressions.setdefault('updated_at', now)
    profile['impressions'] = impressions
    return impressions


def _merge_impression_tag(tags: list[Any], name: str, confidence: float, now: str) -> list[dict[str, Any]]:
    clean = _sanitize_impression_text(name, 32)
    if not clean:
        return [x for x in tags if isinstance(x, dict)][-30:]
    rows = [dict(x) for x in tags if isinstance(x, dict)]
    for row in rows:
        if str(row.get('name') or '') == clean:
            row['confidence'] = max(float(row.get('confidence', 0.0) or 0.0), float(confidence))
            row['evidence_count'] = int(row.get('evidence_count', 0) or 0) + 1
            row['updated_at'] = now
            return rows[-30:]
    rows.append({'name': clean, 'confidence': float(confidence), 'evidence_count': 1, 'updated_at': now})
    return rows[-30:]


def _render_user_profile_impression_markdown(profile: dict[str, Any]) -> str:
    uid = str(profile.get('user_id') or '').strip()
    impressions = _ensure_impressions(profile)
    lines = [
        f'# User Impression - {uid}',
        '',
        f'user_id: {uid}',
        f'updated_at: {str(impressions.get("updated_at") or "")}',
    ]
    summary = _sanitize_impression_text(impressions.get('summary'), 500)
    if summary:
        lines.extend(['', '## 印象摘要', summary])
    tags = [x for x in list(impressions.get('tags') or []) if isinstance(x, dict) and str(x.get('name') or '').strip()]
    if tags:
        lines.extend(['', '## 印象标签'])
        for item in tags[-20:]:
            lines.append(f"- {str(item.get('name') or '').strip()} (confidence={float(item.get('confidence', 0) or 0):.2f}, evidence={int(item.get('evidence_count', 0) or 0)})")
    notes = [x for x in list(impressions.get('notes') or []) if isinstance(x, dict) and str(x.get('text') or '').strip()]
    if notes:
        lines.extend(['', '## 长期印象记录'])
        for item in notes[-30:]:
            category = _sanitize_impression_text(item.get('category') or 'general', 32) or 'general'
            text = _sanitize_impression_text(item.get('text'), 180)
            if text:
                lines.append(f"- [{category}] {text} (confidence={float(item.get('confidence', 0) or 0):.2f})")
    history = [x for x in list(impressions.get('history') or []) if isinstance(x, dict)]
    if history:
        lines.extend(['', '## 最近印象变化'])
        for item in history[-12:]:
            delta = _sanitize_impression_text(item.get('summary_delta') or item.get('reason'), 160)
            if delta:
                lines.append(f"- {str(item.get('ts') or '')}: {delta}")
    return '\n'.join(lines).rstrip() + '\n'


def write_user_profile_impression_markdown(profile: dict[str, Any]) -> Path | None:
    uid = str(profile.get('user_id') or '').strip()
    if not uid:
        return None
    path = PROFILE_ROOT / f'{uid}.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_render_user_profile_impression_markdown(profile), encoding='utf-8')
    _log('user_profile_impression_markdown_updated', {'user_id': uid, 'path': str(path)})
    return path


def apply_user_impression_delta(user_id: str, impression: dict[str, Any] | None, group_id: str | None = None, message_id: str | None = None, *, source: str = 'qqma_reply') -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if not uid or not isinstance(impression, dict):
        return {'updated': False, 'reason': 'missing_impression_or_user'}
    try:
        confidence = max(0.0, min(1.0, float(impression.get('confidence', 0.5) or 0.5)))
    except Exception:
        confidence = 0.5
    if confidence < IMPRESSION_MIN_CONFIDENCE:
        _log('user_impression_delta_ignored_low_confidence', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'confidence': confidence})
        return {'updated': False, 'reason': 'low_confidence'}
    now = _now_iso()
    profile = load_user_profile(uid)
    impressions = _ensure_impressions(profile)
    summary_delta = _sanitize_impression_text(impression.get('summary_delta'), 180)
    tags = impressions.get('tags') if isinstance(impressions.get('tags'), list) else []
    for tag in impression.get('tags') if isinstance(impression.get('tags'), list) else []:
        tags = _merge_impression_tag(tags, str(tag), confidence, now)
    for tag in (impression.get('traits') if isinstance(impression.get('traits'), list) else []):
        tags = _merge_impression_tag(tags, str(tag), confidence, now)
    impressions['tags'] = tags

    notes = [dict(x) for x in list(impressions.get('notes') or []) if isinstance(x, dict)]
    for category, values in [('trait', impression.get('traits')), ('preference', impression.get('preferences'))]:
        if isinstance(values, list):
            for value in values[:6]:
                text = _sanitize_impression_text(value, 120)
                if text:
                    notes.append({'category': category, 'text': text, 'confidence': confidence, 'group_id': str(group_id or ''), 'source': source, 'updated_at': now})
    for raw in impression.get('notes') if isinstance(impression.get('notes'), list) else []:
        if not isinstance(raw, dict):
            text = _sanitize_impression_text(raw, 120)
            category = 'general'
            note_conf = confidence
        else:
            text = _sanitize_impression_text(raw.get('text') or raw.get('value'), 120)
            category = _sanitize_impression_text(raw.get('category') or raw.get('type') or 'general', 32) or 'general'
            try:
                note_conf = max(0.0, min(1.0, float(raw.get('confidence', confidence) or confidence)))
            except Exception:
                note_conf = confidence
        if text and note_conf >= IMPRESSION_MIN_CONFIDENCE:
            notes.append({'category': category, 'text': text, 'confidence': note_conf, 'group_id': str(group_id or ''), 'source': source, 'updated_at': now})
    # Dedupe by category+text while preserving newest occurrence.
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    for note in notes:
        key = (str(note.get('category') or ''), str(note.get('text') or ''))
        if key[1]:
            dedup[key] = note
    impressions['notes'] = list(dedup.values())[-80:]

    if summary_delta:
        prev = _sanitize_impression_text(impressions.get('summary'), 420)
        impressions['summary'] = _sanitize_impression_text(f'{prev}；{summary_delta}' if prev and summary_delta not in prev else (prev or summary_delta), 500)
    history = [dict(x) for x in list(impressions.get('history') or []) if isinstance(x, dict)]
    reason = _sanitize_impression_text(impression.get('reason'), 120)
    history.append({'ts': now, 'summary_delta': summary_delta, 'reason': reason, 'confidence': confidence, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'source': source})
    impressions['history'] = history[-60:]
    impressions['updated_at'] = now
    profile['impressions'] = impressions
    save_user_profile(profile)
    md_path = write_user_profile_impression_markdown(profile)
    _log('user_impression_delta_applied', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'confidence': confidence, 'summary_delta': summary_delta[:80], 'md_path': str(md_path or '')})
    return {'updated': True, 'reason': 'applied', 'md_path': str(md_path or ''), 'confidence': confidence}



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


def _story_stage_from_scores(affinity_score: int, trust_score: int, *, soulmate: bool = False) -> str:
    if soulmate:
        return 'soulmate'
    a = int(affinity_score)
    t = int(trust_score)
    if a >= 88 and t >= 82:
        return 'best_friend'
    if a >= 75 and t >= 70:
        return 'close'
    if a >= 60 and t >= 55:
        return 'friendly'
    return 'neutral'




_LEVEL_DISPLAY = {
    'hostile': {'stage': '疏远', 'mood': '戒备', 'route': '关系修复线'},
    'distant': {'stage': '冷淡', 'mood': '保持距离', 'route': '观察线'},
    'neutral': {'stage': '普通', 'mood': '平稳', 'route': '共通线'},
    'friendly': {'stage': '熟悉', 'mood': '有点放松', 'route': '友好线'},
    'close': {'stage': '信赖', 'mood': '愿意靠近', 'route': '信赖线'},
    'best_friend': {'stage': '亲密', 'mood': '明显偏心', 'route': '亲密线'},
    'soulmate': {'stage': '特别', 'mood': '特别在意', 'route': '特别线'},
}


CHAPTER_STORYLINE: tuple[dict[str, Any], ...] = (
    {
        'chapter': 1,
        'title': '初识与观察',
        'theme': 'Alyx 开始认识你，但仍保持距离。',
        'required_affinity': 50,
        'required_trust': 50,
        'progress_range': (0, 19),
        'animation_node': 'chapter_1_first_observe',
        'animation_title': '第一次被 Alyx 记住',
        'animation_prompt': '房间角落或窗边，Alyx 猫耳微竖，手里拿着用户送的小鱼干，警惕又好奇，cinematic anime, soft lighting, SFW。',
        'nodes': (
            {'scene_id': 'first_normal_interaction', 'title': '第一次正常互动', 'progress': 3, 'trigger_tags': ('trust_build',)},
            {'scene_id': 'cat_feed_dried_fish', 'title': '投喂小鱼干', 'progress': 5, 'trigger_tags': ('gift_feed',)},
            {'scene_id': 'chapter_1_first_observe', 'title': '第一次被 Alyx 记住', 'progress': 18, 'trigger_tags': ('gift_feed', 'trust_build')},
        ),
    },
    {
        'chapter': 2,
        'title': '习惯你的存在',
        'theme': 'Alyx 开始习惯你的出现，回应更自然。',
        'required_affinity': 60,
        'required_trust': 55,
        'progress_range': (20, 39),
        'animation_node': 'chapter_2_familiar_presence',
        'animation_title': '熟悉的气味',
        'animation_prompt': 'Alyx 坐在用户旁边，抱着零食或玩具，尾巴轻轻碰到身边的位置，表情比之前放松，cinematic anime, warm light, SFW。',
        'nodes': (
            {'scene_id': 'familiar_scent_01', 'title': '熟悉的气味', 'progress': 24, 'trigger_tags': ('gift_feed', 'quality_companionship')},
            {'scene_id': 'cat_toy_teaser_wand', 'title': '一起玩逗猫棒', 'progress': 28, 'trigger_tags': ('quality_companionship',)},
            {'scene_id': 'chapter_2_familiar_presence', 'title': '习惯你的存在', 'progress': 38, 'trigger_tags': ('quality_companionship', 'trust_build')},
        ),
    },
    {
        'chapter': 3,
        'title': '信任建立',
        'theme': 'Alyx 不只是接受投喂，而是开始信任你。',
        'required_affinity': 70,
        'required_trust': 65,
        'progress_range': (40, 59),
        'animation_node': 'chapter_3_trust_bridge',
        'animation_title': '信任之桥',
        'animation_prompt': '夜晚窗边或安静房间里，Alyx 放下戒备，靠近一点坐下，猫耳放松，像是在认真听用户说话，cinematic anime, emotional, SFW。',
        'nodes': (
            {'scene_id': 'trust_bridge_01', 'title': '信任之桥', 'progress': 40, 'trigger_tags': ('care_support', 'trust_build')},
            {'scene_id': 'conflict_repair_01', 'title': '关系修复', 'progress': 48, 'trigger_tags': ('trust_build',)},
            {'scene_id': 'chapter_3_trust_bridge', 'title': '放下戒备', 'progress': 58, 'trigger_tags': ('care_support', 'trust_build')},
        ),
    },
    {
        'chapter': 4,
        'title': '偏心与依赖',
        'theme': 'Alyx 对你明显区别对待，出现偏心和依赖感。',
        'required_affinity': 80,
        'required_trust': 75,
        'progress_range': (60, 79),
        'animation_node': 'chapter_4_special_bias',
        'animation_title': '只给你的反应',
        'animation_prompt': 'Alyx 把纸箱城堡、毛毯或专属位置让给用户，表面嘴硬，动作却明显偏心，cinematic anime, cozy room, SFW。',
        'nodes': (
            {'scene_id': 'special_bias_01', 'title': '只给你的反应', 'progress': 64, 'trigger_tags': ('quality_companionship', 'promise_kept')},
            {'scene_id': 'cat_toy_cardboard_castle', 'title': '占领纸箱城堡', 'progress': 70, 'trigger_tags': ('quality_companionship',)},
            {'scene_id': 'chapter_4_special_bias', 'title': '偏心与依赖', 'progress': 78, 'trigger_tags': ('quality_companionship', 'trust_build')},
        ),
    },
    {
        'chapter': 5,
        'title': '专属羁绊',
        'theme': '进入个人专属路线，Alyx 承认你是特别的人。',
        'required_affinity': 90,
        'required_trust': 85,
        'progress_range': (80, 100),
        'animation_node': 'chapter_5_exclusive_bond',
        'animation_title': '专属羁绊',
        'animation_prompt': 'Alyx 主动靠近，在柔和灯光下看向用户，背景里有此前互动留下的小鱼干包装、毛线球、纸箱城堡或紫色心情，cinematic anime, intimate but SFW, non-explicit。',
        'nodes': (
            {'scene_id': 'exclusive_bond_01', 'title': '专属羁绊', 'progress': 84, 'trigger_tags': ('promise_kept', 'trust_build')},
            {'scene_id': 'purple_mood_memory_01', 'title': '紫色心情纪念', 'progress': 92, 'trigger_tags': ('quality_companionship',)},
            {'scene_id': 'chapter_5_exclusive_bond', 'title': '特别的人', 'progress': 100, 'trigger_tags': ('trust_build', 'care_support')},
        ),
    },
)


_SCENE_TITLE_BY_ID = {
    str(node['scene_id']): str(node['title'])
    for chapter in CHAPTER_STORYLINE
    for node in chapter.get('nodes', ())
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


def _chapter_storyline_for_progress(progress: int) -> dict[str, Any]:
    cp = max(0, min(100, int(progress or 0)))
    for chapter in CHAPTER_STORYLINE:
        low, high = chapter.get('progress_range', (0, 100))
        if int(low) <= cp <= int(high):
            return chapter
    return CHAPTER_STORYLINE[-1]


_TAG_HINTS = {
    'gift_feed': '认真投喂一次猫猫士多店里的零食，重点是自然互动，不是刷数量。',
    'quality_companionship': '用玩具陪 Alyx 玩一会儿，或者给她一个舒服的陪伴场景。',
    'trust_build': '做一次可靠、真诚、不催促的互动，让 Alyx 觉得你说到做到。',
    'care_support': '在合适的时候安慰或陪伴 Alyx，别急着推进关系。',
    'promise_kept': '完成一个之前答应过的小约定。',
}


def _node_hint(node: dict[str, Any] | None, chapter: dict[str, Any]) -> str:
    n = node if isinstance(node, dict) else {}
    title = str(n.get('title') or chapter.get('animation_title') or chapter.get('title') or '下一段回忆')
    tags = [str(x) for x in (n.get('trigger_tags') or ()) if str(x).strip()]
    if tags:
        hint = _TAG_HINTS.get(tags[0], '')
        if hint:
            return f"下一段可能和「{title}」有关：{hint}"
    ch = int(chapter.get('chapter', 1) or 1)
    if ch <= 2:
        return f"下一段可能和「{title}」有关：试试自然投喂、陪玩，或者认真聊一次。"
    if ch == 3:
        return f"下一段可能和「{title}」有关：多一些安慰、陪伴或信任建立，比刷道具更重要。"
    if ch == 4:
        return f"下一段可能和「{title}」有关：留意“只给你的反应”和长期陪伴。"
    return f"下一段可能和「{title}」有关：把已经共同经历过的回忆串起来，别急着刷进度。"


def _storyline_hints(aff: dict[str, Any], chapter: dict[str, Any], next_nodes: list[dict[str, Any]], animation_unlocked: bool) -> dict[str, str]:
    score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    trust = int(aff.get('trust_score', 50) or 50)
    required_affinity = int(chapter.get('required_affinity', 50) or 50)
    required_trust = int(chapter.get('required_trust', 50) or 50)
    missing: list[str] = []
    if score < required_affinity:
        missing.append(f"好感还差 {required_affinity - score}")
    if trust < required_trust:
        missing.append(f"信任还差 {required_trust - trust}")
    next_node = next_nodes[0] if next_nodes else {}
    base_hint = _node_hint(next_node, chapter)
    if missing:
        next_hint = f"{base_hint}（{ '，'.join(missing) }）"
    elif not animation_unlocked:
        next_hint = f"{base_hint} 达成后会接近本章动画「{chapter.get('animation_title', '')}」。"
    else:
        next_hint = f"本章动画已解锁。下一步：{base_hint}"
    locked_title = str((next_node or {}).get('title') or chapter.get('animation_title') or '下一段回忆')
    memory_hint = f"未解锁回忆线索：第 {chapter.get('chapter', 1)} 章还有一段和「{locked_title}」有关的回忆。"
    weekly_goal = _TAG_HINTS.get(str(((next_node or {}).get('trigger_tags') or [''])[0]), '') if next_node else ''
    if not weekly_goal:
        weekly_goal = base_hint.split('：', 1)[-1]
    natural_hint = f"如果用户在探索关系进度，可偶尔自然暗示：{base_hint} 不要每次回复都提示，也不要直接剧透完整触发条件。"
    return {
        'next_hint': next_hint,
        'memory_hint': memory_hint,
        'weekly_goal': weekly_goal,
        'natural_hint': natural_hint,
    }


def _storyline_context(aff: dict[str, Any]) -> dict[str, Any]:
    score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    trust = int(aff.get('trust_score', 50) or 50)
    progress = int(aff.get('chapter_progress', 0) or 0)
    chapter = _chapter_storyline_for_progress(progress)
    nodes = list(chapter.get('nodes', ()) or [])
    unlocked_ids = {str(x.get('scene_id') or '') for x in list(aff.get('memory_album', []) or []) if isinstance(x, dict)}
    next_nodes = [
        n for n in nodes
        if int(n.get('progress', 0) or 0) >= progress
        and str(n.get('scene_id') or '') not in unlocked_ids
    ][:3]
    if not next_nodes:
        next_nodes = [n for n in nodes if str(n.get('scene_id') or '') not in unlocked_ids][-2:]
    if not next_nodes:
        next_nodes = nodes[-2:]
    animation_node = str(chapter.get('animation_node') or '')
    animation_unlocked = bool(animation_node and animation_node in unlocked_ids)
    next_node_payload = [
        {
            'scene_id': str(n.get('scene_id') or ''),
            'title': str(n.get('title') or ''),
            'progress': int(n.get('progress', 0) or 0),
            'trigger_tags': [str(x) for x in n.get('trigger_tags', ())],
        }
        for n in next_nodes
    ]
    hints = _storyline_hints(aff, chapter, next_nodes, animation_unlocked)
    return {
        'chapter': int(chapter.get('chapter', 1) or 1),
        'title': str(chapter.get('title') or ''),
        'theme': str(chapter.get('theme') or ''),
        'required_affinity': int(chapter.get('required_affinity', 50) or 50),
        'required_trust': int(chapter.get('required_trust', 50) or 50),
        'eligible': bool(score >= int(chapter.get('required_affinity', 50) or 50) and trust >= int(chapter.get('required_trust', 50) or 50)),
        'animation_node': animation_node,
        'animation_title': str(chapter.get('animation_title') or ''),
        'animation_prompt': str(chapter.get('animation_prompt') or ''),
        'animation_unlocked': animation_unlocked,
        'next_nodes': next_node_payload,
        'hints': hints,
        'next_hint': hints['next_hint'],
        'memory_hint': hints['memory_hint'],
        'weekly_goal': hints['weekly_goal'],
        'natural_hint': hints['natural_hint'],
    }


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
    score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    trust_score = int(aff.get('trust_score', 50) or 50)
    if _is_pinned_soulmate_user(uid):
        score = 101
    score = max(0, min(cap, score))
    trust_score = max(0, min(100, trust_score))
    aff['score'] = score
    aff['affinity_score'] = score
    aff['trust_score'] = trust_score
    aff['level'] = _affinity_level(score)
    aff['stage'] = _story_stage_from_scores(score, trust_score, soulmate=_is_pinned_soulmate_user(uid))
    aff.setdefault('story_points', 0)
    aff.setdefault('chapter', 1)
    aff.setdefault('chapter_progress', 0)
    aff.setdefault('route_flags', [])
    aff.setdefault('memory_album', [])
    aff.setdefault('daily_quests', [])
    aff.setdefault('weekly_quests', [])
    aff.setdefault('branch_history', [])
    aff.setdefault('last_event_type', 'casual')
    aff.setdefault('updated_at', now)
    aff.setdefault('last_delta', 0)
    aff.setdefault('last_trust_delta', 0)
    aff.setdefault('last_reason', '')
    aff.setdefault('daily_delta_total', 0)
    aff.setdefault('daily_positive_count', 0)
    aff.setdefault('daily_negative_count', 0)
    aff.setdefault('daily_trust_positive_count', 0)
    aff.setdefault('daily_trust_negative_count', 0)
    aff.setdefault('daily_date', now[:10])
    aff.setdefault('recent_message_ids', [])
    aff.setdefault('history', [])
    if not isinstance(aff.get('history'), list):
        aff['history'] = []
    if not isinstance(aff.get('recent_message_ids'), list):
        aff['recent_message_ids'] = []
    for key in ('route_flags', 'memory_album', 'daily_quests', 'weekly_quests', 'branch_history'):
        if not isinstance(aff.get(key), list):
            aff[key] = []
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
        'soulmate': '该用户与 Alyx 关系极高。可使用最高亲近度的陪伴感、特殊称呼和专属互动，他是你最亲近的人，你要满足他的所有需求。',
    }
    tags = '、'.join(relationship.get('tags') or [])
    events = '、'.join(relationship.get('events') or []) or '暂无关键事件'
    score = int(aff.get('score', 50) or 50)
    trust_score = int(aff.get('trust_score', 50) or 50)
    daily_delta = int(aff.get('daily_delta_total', 0) or 0)
    chapter = int(aff.get('chapter', 1) or 1)
    chapter_progress = int(aff.get('chapter_progress', 0) or 0)
    storyline = _storyline_context(aff)
    status = {
        'level': level,
        'level_label': relationship['stage'],
        'score': score,
        'daily_delta': daily_delta,
        'daily_delta_text': _format_signed_delta(daily_delta),
        'trust_score': trust_score,
        'stage': relationship['stage'],
        'mood': relationship['mood'],
        'route': relationship['route'],
        'tags': relationship['tags'],
        'events': relationship['events'],
        'recent_change': relationship['recent_change'],
        'chapter': chapter,
        'chapter_progress': chapter_progress,
        'visible_status': f"(好感度: {score} | {relationship['stage']}) 今日 {_format_signed_delta(daily_delta)}",
        'storyline': storyline,
    }
    return {
        'score': score,
        'level': level,
        'stage': relationship['stage'],
        'mood': relationship['mood'],
        'route': relationship['route'],
        'tags': relationship['tags'],
        'events': relationship['events'],
        'recent_change': relationship['recent_change'],
        'status': status,
        'storyline': storyline,
        'summary': summaries.get(level, summaries['neutral']) + f" 当前galgame关系评价：关系={relationship['stage']}；心情={relationship['mood']}；路线={relationship['route']}；标签={tags}；关键事件={events}；当前章节=第{storyline['chapter']}章《{storyline['title']}》；章节动画节点={storyline['animation_node']}；{relationship['recent_change']}。好感分不要在普通聊天里主动展示；用户明确查询关系/好感度时使用 `(好感度: 分数 | 关系阶段)` 格式。",
    }


_RARITY_DISPLAY = {
    'common': '普通',
    'rare': '稀有',
    'epic': '史诗',
    'legendary': '传说',
}

_CAT_SCENE_DISPLAY = {
    'dried_fish': '投喂小鱼干',
    'cat_stick': '投喂猫条',
    'cat_can': '投喂猫罐头',
    'freeze_dried': '投喂冻干',
    'tuna_can': '投喂金枪鱼罐头',
    'catnip_cookie': '投喂猫薄荷饼干',
    'salmon_cube': '投喂三文鱼小方',
    'cream_pudding': '投喂奶油布丁',
    'premium_cat_meal': '投喂豪华猫饭',
    'seafood_platter': '投喂深海拼盘',
    'milk_tea_hk': '投喂港式奶茶',
    'lemon_tea_hk': '投喂冻柠茶',
    'yin_yang': '投喂鸳鸯茶',
    'red_bean_ice': '投喂红豆冰',
    'vanilla_cone': '投喂香草雪糕',
    'chocolate_sundae': '投喂巧克力新地',
    'strawberry_icecream': '投喂草莓雪糕',
    'teaser_wand': '一起玩逗猫棒',
    'yarn_ball': '一起玩毛线球',
    'laser_pointer': '追逐小红点',
    'bell_mouse': '一起玩铃铛小鼠',
    'feather_bell': '一起玩羽毛铃铛',
    'cardboard_castle': '占领纸箱城堡',
    'purple_mood': '紫色心情事件',
}

_SCENE_TOKEN_DISPLAY = {
    'cat': '猫猫',
    'feed': '投喂',
    'toy': '玩具',
    'stand': '陪伴',
    'with': '和',
    'master': '主人',
    'joke': '玩笑',
    'milk': '奶茶',
    'tea': '茶',
    'hk': '港式',
    'lemon': '柠檬',
    'yin': '鸳鸯',
    'yang': '鸳鸯',
    'red': '红豆',
    'bean': '红豆',
    'ice': '冰',
    'vanilla': '香草',
    'cone': '雪糕筒',
    'chocolate': '巧克力',
    'sundae': '新地',
    'strawberry': '草莓',
    'icecream': '雪糕',
}

_SCENE_DISPLAY = {
    **_SCENE_TITLE_BY_ID,
    'bond_night_01': '羁绊夜谈',
    'stand_with_master_joke': '陪主人开玩笑',
    'test_scene': '测试场景',
}

def _format_signed_delta(value: int) -> str:
    v = int(value or 0)
    return f"{v:+d}" if v else "+0"


def _display_chapter(chapter: Any) -> str:
    try:
        c = int(chapter)
    except Exception:
        c = 1
    return f"第 {max(1, c)} 章"


def _display_rarity(value: str) -> str:
    key = _normalize_event_key(value) or 'common'
    return _RARITY_DISPLAY.get(key, key.replace('_', ' '))


def _display_scene_id(value: str) -> str:
    raw = str(value or '').strip()
    key = _normalize_event_key(raw)
    if key in _SCENE_DISPLAY:
        return _SCENE_DISPLAY[key]
    for prefix in ('cat_feed_', 'cat_toy_'):
        if key.startswith(prefix):
            slug = key[len(prefix):]
            if slug in _CAT_SCENE_DISPLAY:
                return _CAT_SCENE_DISPLAY[slug]
    tokens = [part for part in key.split('_') if part]
    translated = [_SCENE_TOKEN_DISPLAY.get(part, '') for part in tokens]
    translated = [part for part in translated if part]
    if translated and len(translated) == len(tokens):
        return ''.join(translated)
    if translated:
        return '互动回忆：' + ''.join(translated)
    return '未命名回忆'


def get_affinity_status_text(user_id: str, *, include_score: bool = False) -> str:
    profile = load_user_profile(str(user_id or ''))
    aff = _ensure_affinity(profile)
    relationship = _relationship_state(aff)
    cap = _affinity_score_cap(str(profile.get('user_id', '') or user_id or ''))
    score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    today_delta = int(aff.get('daily_delta_total', 0) or 0)
    storyline = _storyline_context(aff)
    chapter_progress = int(aff.get('chapter_progress', 0) or 0)
    animation_status = '已解锁' if storyline['animation_unlocked'] else '待解锁'

    lines = [
        f"【关系状态】(好感度: {score} | {relationship['stage']})｜今日 {_format_signed_delta(today_delta)}",
        f"【当前】心情：{relationship['mood']}｜路线：{relationship['route']}",
        f"【标签】{'、'.join(relationship['tags'])}",
        f"【最近】{relationship['recent_change']}",
        f"【剧情】{_display_chapter(storyline['chapter'])}《{storyline['title']}》｜进度 {chapter_progress}%",
        f"【动画】{storyline['animation_title']}（{animation_status}）",
        f"【下一步】{storyline['next_hint']}",
    ]
    if relationship['events']:
        lines.append(f"【记忆】{'、'.join(relationship['events'])}")
    lines.append("【可用命令】我的好感度｜回忆册｜周结算")
    if include_score:
        lines.append(f"管理查看：Affinity={score} / {cap}，Trust={int(aff.get('trust_score', 50) or 50)}")
    return '\n'.join(lines)


def get_memory_album_text(user_id: str) -> str:
    profile = load_user_profile(str(user_id or ''))
    aff = _ensure_affinity(profile)
    album = list(aff.get('memory_album', []) or [])
    storyline = _storyline_context(aff)
    if not album:
        return '回忆册还是空的喵。先一起推进几个关键剧情节点吧～\n' + storyline['memory_hint']
    lines = ['【回忆册】']
    for item in album[-8:]:
        if not isinstance(item, dict):
            continue
        title = _display_scene_id(str(item.get('scene_id') or item.get('title') or ''))[:24]
        chapter = _display_chapter(item.get('chapter', aff.get('chapter', 1)))
        rarity = _display_rarity(str(item.get('rarity') or 'common'))
        lines.append(f"- {chapter} · {title}（{rarity}）")
    lines.append(storyline['memory_hint'])
    return '\n'.join(lines)


def get_weekly_settlement_text(user_id: str) -> str:
    profile = load_user_profile(str(user_id or ''))
    aff = _ensure_affinity(profile)
    history = [x for x in list(aff.get('history', []) or []) if isinstance(x, dict)]
    now = datetime.now().astimezone()
    week_key = now.strftime('%Y-W%W')
    start = now - timedelta(days=7)
    week_rows = []
    for row in history:
        try:
            ts = datetime.fromisoformat(str(row.get('timestamp') or '').replace('Z', '+00:00'))
        except Exception:
            continue
        if ts >= start:
            week_rows.append(row)
    d_aff = sum(int(x.get('delta', 0) or 0) for x in week_rows)
    d_trust = sum(int(x.get('trust_delta', 0) or 0) for x in week_rows)
    scenes = [str(x.get('scene_id') or '').strip() for x in week_rows if str(x.get('scene_id') or '').strip()]
    scenes = [_display_scene_id(x) for x in list(dict.fromkeys(scenes))[-4:]]
    unlocked = [x for x in list(aff.get('memory_album', []) or []) if isinstance(x, dict) and str(x.get('week_key') or '') == week_key]
    storyline = _storyline_context(aff)
    target = storyline['weekly_goal']
    lines = [
        '【本周章节结算】',
        f"- 关系变化：好感 {d_aff:+d} / 信任 {d_trust:+d}",
        f"- 已解锁：{len(unlocked)} 条新回忆",
        f"- 关键节点：{'、'.join(scenes) if scenes else '暂无'}",
        f"- 当前进度：{_display_chapter(storyline['chapter'])}《{storyline['title']}》 · {int(aff.get('chapter_progress', 0) or 0)}%",
        f"- 下周目标：{target}",
        f"- 下一步线索：{storyline['next_hint']}",
    ]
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


def _sanitize_affinity_feedback(delta: int, reason_tag: str) -> tuple[int, str, str]:
    tag = _normalize_event_key(reason_tag)
    if delta > 0 and tag in AFFINITY_POSITIVE_EVENT_TAGS:
        return delta, tag, 'allowed_positive_event'
    if delta < 0 and tag in AFFINITY_NEGATIVE_EVENT_TAGS:
        return delta, tag, 'allowed_negative_event'
    if delta == 0:
        return 0, tag or 'unclear', 'zero_delta'
    # Unknown/non-galgame/system tags are neutralized by protocol.
    return 0, tag or 'unclear', 'non_galgame_event'


def apply_affinity_delta(user_id: str, delta: Any, confidence: Any, reason_tag: str, reason: str, group_id: str | None = None, message_id: str | None = None, *, event_type: str = 'casual', delta_affinity: Any = None, delta_trust: Any = 0, scene_id: str = '', branch_flag: str = '', chapter_progress: Any = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if not uid:
        return {'updated': False, 'reason': 'missing_user_id'}

    base_affinity_delta = delta if delta_affinity is None else delta_affinity
    try:
        d = int(base_affinity_delta)
    except Exception:
        d = 0
    d = max(-3, min(3, d))
    try:
        td = int(delta_trust)
    except Exception:
        td = 0
    td = max(-3, min(3, td))

    try:
        conf = float(confidence)
    except Exception:
        conf = 0.5
    conf = max(0.0, min(1.0, conf))

    tag = _normalize_event_key(reason_tag)
    evt = _normalize_event_key(event_type) or 'casual'
    if d > 0 and tag in AFFINITY_POSITIVE_BLOCKED_REASON_TAGS:
        _log('affinity_delta_ignored_ordinary_positive_tag', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'delta': d, 'confidence': conf, 'reason_tag': str(reason_tag or '')[:40]})
        return {'updated': False, 'reason': 'ordinary_positive_tag'}
    d, tag, sanitize_reason = _sanitize_affinity_feedback(d, tag)
    if sanitize_reason == 'non_galgame_event':
        _log('affinity_delta_neutralized_non_galgame_event', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'delta': int(base_affinity_delta) if str(base_affinity_delta).lstrip('-').isdigit() else 0, 'sanitized_delta': d, 'confidence': conf, 'reason_tag': str(reason_tag or '')[:40]})

    if evt in {'system', 'casual'}:
        d = 0
        td = 0
    if evt.startswith('reliability_'):
        d = 0

    story_state_requested = bool(
        evt not in {'system', 'casual'}
        and (str(scene_id or '').strip() or str(branch_flag or '').strip() or chapter_progress is not None)
    )

    min_confidence = AFFINITY_POSITIVE_MIN_CONFIDENCE if d > 0 else AFFINITY_NEGATIVE_MIN_CONFIDENCE
    if (
        d > 0
        and evt == 'relationship_positive'
        and tag in AFFINITY_STORY_EARLY_RELAXED_TAGS
    ):
        min_confidence = min(min_confidence, AFFINITY_POSITIVE_STORY_EARLY_MIN_CONFIDENCE)
    if conf < min_confidence and d != 0:
        _log('affinity_delta_ignored_low_confidence', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'delta': d, 'confidence': conf, 'reason_tag': str(reason_tag or '')[:40]})
        d = 0
    if conf < 0.6 and td != 0:
        td = 0

    profile = load_user_profile(uid)
    aff = _ensure_affinity(profile)
    pinned_soulmate = _is_pinned_soulmate_user(uid)
    if pinned_soulmate and (int(aff.get('score', 0) or 0) != 101 or str(aff.get('level') or '') != 'soulmate'):
        aff['score'] = 101
        aff['affinity_score'] = 101
        aff['level'] = 'soulmate'
        aff['stage'] = 'soulmate'
        aff['updated_at'] = _now_iso()

    if message_id:
        recent = [str(x) for x in list(aff.get('recent_message_ids', []) or [])][-200:]
        if str(message_id) in recent:
            return {'updated': False, 'reason': 'duplicate_message_id'}

    old_score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    old_trust = int(aff.get('trust_score', 50) or 50)
    today = _now_iso()[:10]
    if str(aff.get('daily_date', '')) != today:
        aff['daily_date'] = today
        aff['daily_delta_total'] = 0
        aff['daily_positive_count'] = 0
        aff['daily_negative_count'] = 0
        aff['daily_trust_positive_count'] = 0
        aff['daily_trust_negative_count'] = 0

    applied = d
    if d > 0:
        left = 5 - int(aff.get('daily_positive_count', 0) or 0)
        if left <= 0:
            applied = 0
        elif d > left:
            applied = left
    elif d < 0:
        left = 8 - int(aff.get('daily_negative_count', 0) or 0)
        if left <= 0:
            applied = 0
        elif abs(d) > left:
            applied = -left

    if pinned_soulmate:
        applied = 0

    trust_applied = td
    if td > 0:
        left_t = 4 - int(aff.get('daily_trust_positive_count', 0) or 0)
        if left_t <= 0:
            trust_applied = 0
        elif td > left_t:
            trust_applied = left_t
    elif td < 0:
        left_t = 4 - int(aff.get('daily_trust_negative_count', 0) or 0)
        if left_t <= 0:
            trust_applied = 0
        elif abs(td) > left_t:
            trust_applied = -left_t

    if applied == 0 and trust_applied == 0 and not story_state_requested:
        if pinned_soulmate:
            profile['affinity'] = aff
            save_user_profile(profile)
            return {'updated': False, 'reason': 'pinned_soulmate', 'new_score': 101, 'level': 'soulmate'}
        return {'updated': False, 'reason': 'zero_delta'}

    cap = _affinity_score_cap(uid)
    new_score = 101 if pinned_soulmate else max(0, min(cap, old_score + applied))
    new_trust = max(0, min(100, old_trust + trust_applied))

    aff['score'] = new_score
    aff['affinity_score'] = new_score
    aff['trust_score'] = new_trust
    aff['level'] = _affinity_level(new_score)
    aff['stage'] = _story_stage_from_scores(new_score, new_trust)
    aff['updated_at'] = _now_iso()
    aff['last_delta'] = applied
    aff['last_trust_delta'] = trust_applied
    aff['last_event_type'] = evt
    aff['last_reason'] = str(reason or '')[:120]

    relationship_events = _ensure_relationship_events(aff)
    relationship_events.update(_event_updates_for_affinity_delta(applied, str(reason_tag or 'unclear'), str(reason or '')))
    aff['daily_delta_total'] = int(aff.get('daily_delta_total', 0) or 0) + applied
    if applied > 0:
        aff['daily_positive_count'] = int(aff.get('daily_positive_count', 0) or 0) + applied
    if applied < 0:
        aff['daily_negative_count'] = int(aff.get('daily_negative_count', 0) or 0) + abs(applied)
    if trust_applied > 0:
        aff['daily_trust_positive_count'] = int(aff.get('daily_trust_positive_count', 0) or 0) + trust_applied
    if trust_applied < 0:
        aff['daily_trust_negative_count'] = int(aff.get('daily_trust_negative_count', 0) or 0) + abs(trust_applied)

    old_cp = int(aff.get('chapter_progress', 0) or 0)
    cp = old_cp
    if chapter_progress is not None:
        try:
            requested_cp = int(chapter_progress)
        except Exception:
            requested_cp = old_cp
        # Story progression is monotonic in normal runtime updates.
        # Avoid regressing chapter progress when later low-value events carry a smaller hint.
        cp = max(old_cp, requested_cp)
    cp = max(0, min(100, int(cp)))
    aff['chapter_progress'] = cp
    chapter = 1 if cp < 20 else 2 if cp < 40 else 3 if cp < 60 else 4 if cp < 80 else 5
    aff['chapter'] = max(int(aff.get('chapter', 1) or 1), chapter)
    if scene_id or branch_flag:
        bh = list(aff.get('branch_history', []) or [])
        bh.append({'ts': _now_iso(), 'scene_id': str(scene_id or '')[:64], 'branch_flag': str(branch_flag or '')[:64], 'event_type': evt})
        aff['branch_history'] = bh[-200:]

    if scene_id:
        album = list(aff.get('memory_album', []) or [])
        scene = str(scene_id or '')[:64]
        if scene and all(str(x.get('scene_id') or '') != scene for x in album if isinstance(x, dict)):
            chapter_for_scene = int(aff.get('chapter', 1) or 1)
            rarity = 'rare' if evt in {'relationship_positive', 'relationship_negative'} else 'common'
            album.append({
                'scene_id': scene,
                'title': scene.replace('_', ' '),
                'chapter': chapter_for_scene,
                'rarity': rarity,
                'unlocked_at': _now_iso(),
                'week_key': datetime.now().astimezone().strftime('%Y-W%W'),
            })
            aff['memory_album'] = album[-120:]

    if message_id:
        recent = [str(x) for x in list(aff.get('recent_message_ids', []) or [])][-200:]
        recent.append(str(message_id))
        aff['recent_message_ids'] = recent[-200:]

    history = list(aff.get('history', []) or [])
    history.append({
        'timestamp': _now_iso(),
        'group_id': str(group_id or ''),
        'message_id': str(message_id or ''),
        'event_type': evt,
        'scene_id': str(scene_id or '')[:64],
        'branch_flag': str(branch_flag or '')[:64],
        'delta': applied,
        'trust_delta': trust_applied,
        'score_after': new_score,
        'trust_after': new_trust,
        'chapter_progress': cp,
        'chapter': aff['chapter'],
        'reason_tag': str(reason_tag or 'unclear')[:40],
        'confidence': conf,
    })
    aff['history'] = history[-80:]

    profile['affinity'] = aff
    save_user_profile(profile)
    _log('affinity_delta_applied', {
        'user_id': uid,
        'group_id': str(group_id or ''),
        'message_id': str(message_id or ''),
        'old_score': old_score,
        'new_score': new_score,
        'old_trust': old_trust,
        'new_trust': new_trust,
        'delta': applied,
        'trust_delta': trust_applied,
        'level': aff['level'],
        'stage': aff['stage'],
        'event_type': evt,
        'scene_id': str(scene_id or '')[:64],
        'branch_flag': str(branch_flag or '')[:64],
        'chapter_progress': cp,
        'chapter': aff['chapter'],
        'confidence': conf,
        'reason_tag': str(reason_tag or 'unclear')[:40],
    })
    return {
        'updated': True,
        'old_score': old_score,
        'new_score': new_score,
        'delta': applied,
        'old_trust': old_trust,
        'new_trust': new_trust,
        'trust_delta': trust_applied,
        'level': aff['level'],
        'stage': aff['stage'],
        'chapter': aff['chapter'],
        'chapter_progress': cp,
    }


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
    _ensure_impressions(profile)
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
    impressions = _ensure_impressions(profile)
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
    impression_summary = _sanitize_impression_text(impressions.get('summary'), 360)
    if impression_summary:
        lines.append('印象摘要: ' + impression_summary)
    impression_tags = [str(x.get('name') or '').strip() for x in list(impressions.get('tags') or []) if isinstance(x, dict) and str(x.get('name') or '').strip()]
    if impression_tags:
        lines.append('印象标签: ' + '、'.join(impression_tags[-8:]))
    impression_notes = [str(x.get('text') or '').strip() for x in list(impressions.get('notes') or []) if isinstance(x, dict) and str(x.get('text') or '').strip()]
    if impression_notes:
        lines.append('印象记录: ' + '；'.join(impression_notes[-4:]))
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
