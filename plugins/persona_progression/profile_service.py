from __future__ import annotations

from copy import deepcopy
from typing import Any


class PersonaProfileService:
    """Persona-plugin-owned implementation of the public profile contract."""

    def display_name_for_user(self, *, user_id: str, group_id: str = '', include_nickname: bool = False) -> str:
        from plugins.persona_progression.profile_state import load_user_profile
        uid = str(user_id or '').strip()
        if not uid:
            return ''
        profile = load_user_profile(uid)
        groups = profile.get('groups_seen') if isinstance(profile.get('groups_seen'), dict) else {}
        seen = groups.get(str(group_id)) if group_id else None
        candidates = []
        if isinstance(seen, dict):
            candidates.extend(seen.get(key) for key in (('last_card', 'display_name', 'nickname') if include_nickname else ('last_card', 'display_name')))
        candidates.extend(profile.get(key) for key in (('display_name', 'nickname') if include_nickname else ('display_name',)))
        for key in ('card_history', 'nickname_history'):
            history = profile.get(key)
            if isinstance(history, list):
                candidates.extend(reversed(history))
        for value in candidates:
            text = str(value or '').strip()
            if text and text != uid:
                return text[:40]
        return ''

    def affinity_status_text(self, *, user_id: str, include_score: bool = False, display_name: str = '') -> str:
        from plugins.persona_progression.profile_state import get_affinity_status_text
        return get_affinity_status_text(user_id, include_score=include_score, display_name=display_name)

    def memory_album_text(self, *, user_id: str) -> str:
        from plugins.persona_progression.profile_state import get_memory_album_text
        return get_memory_album_text(user_id)

    def weekly_settlement_text(self, *, user_id: str) -> str:
        from plugins.persona_progression.profile_state import get_weekly_settlement_text
        return get_weekly_settlement_text(user_id)

    def is_affinity_external_query_protected(self, *, user_id: str) -> bool:
        from plugins.persona_progression.profile_state import is_affinity_external_query_protected
        return bool(is_affinity_external_query_protected(user_id))

    def current_affinity_score(self, *, user_id: str) -> int:
        from plugins.persona_progression.profile_state import get_affinity_context, load_user_profile
        return int(get_affinity_context(load_user_profile(user_id)).get('score', 50) or 50)

    def current_affinity_level(self, *, user_id: str) -> str:
        from plugins.persona_progression.profile_state import get_affinity_context, load_user_profile
        return str(get_affinity_context(load_user_profile(user_id)).get('level') or 'neutral')

    def set_affinity_score(self, *, user_id: str, score: Any, reason: str = '', operator_user_id: str | None = None) -> dict[str, Any]:
        from plugins.persona_progression.profile_state import set_affinity_score
        return set_affinity_score(user_id, score, reason=reason, operator_user_id=operator_user_id)

    def reset_affinity(self, *, user_id: str, reason: str = '', operator_user_id: str | None = None) -> dict[str, Any]:
        from plugins.persona_progression.profile_state import reset_affinity
        return reset_affinity(user_id, reason=reason, operator_user_id=operator_user_id)

    def chapter_unlock_notice_text(self, *, user_id: str, affinity_ret: dict[str, Any] | None = None) -> str:
        from plugins.persona_progression.profile_state import get_chapter_unlock_notice_text
        return get_chapter_unlock_notice_text(user_id, affinity_ret if isinstance(affinity_ret, dict) else {})

    def cutscene_story_context(self, *, user_id: str) -> dict[str, Any]:
        from plugins.persona_progression.profile_state import get_affinity_context, load_user_profile
        affinity = get_affinity_context(load_user_profile(user_id))
        storyline = affinity.get('storyline') if isinstance(affinity.get('storyline'), dict) else {}
        return {'storyline': deepcopy(storyline), 'chapter_progress': deepcopy(affinity.get('chapter_progress'))}

    def update_user_seen(self, *, user_id: str, group_id: str | None, display_name: str = '', card: str = '', message_preview: str = '') -> dict[str, Any]:
        from plugins.persona_progression.profile_state import update_user_seen
        return update_user_seen(user_id, group_id, display_name=display_name, card=card, message_preview=message_preview)

    def link_user_external_identity(self, *, user_id: str, provider: str, external_id: str, display_name: str = '', aliases: list[str] | None = None, group_id: str = '') -> dict[str, Any]:
        from plugins.persona_progression.profile_state import link_user_external_identity
        return link_user_external_identity(user_id, provider=provider, external_id=external_id, display_name=display_name, aliases=aliases, group_id=group_id)

    def set_user_external_identity(self, *, user_id: str, provider: str, external_id: str, aliases: list[str] | None = None, group_id: str = '') -> dict[str, Any]:
        from plugins.persona_progression.profile_state import set_user_external_identity
        return set_user_external_identity(user_id, provider=provider, external_id=external_id, aliases=aliases, group_id=group_id)

    def unlink_user_external_identity(self, *, user_id: str, provider: str, external_id: str = '') -> dict[str, Any]:
        from plugins.persona_progression.profile_state import unlink_user_external_identity
        return unlink_user_external_identity(user_id, provider=provider, external_id=external_id)

    def get_user_external_identity(self, *, user_id: str, provider: str, external_id: str = '') -> dict[str, Any] | None:
        from plugins.persona_progression.profile_state import get_user_external_identity
        return get_user_external_identity(user_id, provider=provider, external_id=external_id)

    def build_qqma_identity_augmentation(self, *, user_id: str, group_id: str, current_text: str, task_type: str) -> dict[str, Any]:
        from plugins.persona_progression.profile_state import get_affinity_context, load_user_profile, summarize_user_profile
        requested_user_id = str(user_id or '').strip()
        if not requested_user_id:
            return {}
        profile = load_user_profile(requested_user_id)
        profile = profile if isinstance(profile, dict) else {}
        if str(profile.get('user_id') or requested_user_id).strip() != requested_user_id:
            return {}
        profile_summary = summarize_user_profile(
            profile, include_private=True, current_text=current_text, task_type=task_type, group_id=group_id,
        ) if profile else ''
        profile_items = profile.get('profile_items') if isinstance(profile.get('profile_items'), list) else []
        affinity = get_affinity_context(profile) if profile else {'score': 50, 'level': 'neutral'}
        return {
            'user_id': requested_user_id,
            'augmentation': {
                'enabled': True, 'user_id': requested_user_id, 'profile_summary': str(profile_summary or ''),
                'profile_items': deepcopy(profile_items), 'affinity': deepcopy(affinity) if isinstance(affinity, dict) else {},
            },
        }

    def apply_affinity_delta(
        self, *, user_id: str, delta: Any, confidence: Any, reason_tag: str, reason: str,
        group_id: str | None = None, message_id: str | None = None, event_type: str = 'casual',
        delta_affinity: Any = None, delta_trust: Any = 0, scene_id: str = '', branch_flag: str = '',
        chapter_progress_delta: Any = None, key_memory: Any = '', key_memories: Any = None,
        item_changes: Any = None, chapter_unlock: Any = None,
    ) -> dict[str, Any]:
        from plugins.persona_progression.profile_state import apply_affinity_delta
        return apply_affinity_delta(
            user_id=user_id, delta=delta, confidence=confidence, reason_tag=reason_tag, reason=reason,
            group_id=group_id, message_id=message_id, event_type=event_type, delta_affinity=delta_affinity,
            delta_trust=delta_trust, scene_id=scene_id, branch_flag=branch_flag,
            chapter_progress_delta=chapter_progress_delta, key_memory=key_memory, key_memories=key_memories,
            item_changes=item_changes, chapter_unlock=chapter_unlock,
        )
