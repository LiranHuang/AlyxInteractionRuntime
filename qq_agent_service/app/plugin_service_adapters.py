from __future__ import annotations

from typing import Any


class EconomyServiceAdapter:
    """QQA implementation of the public economy service contract."""

    def wallet(self, user_id: str) -> dict[str, Any]:
        from qq_agent_service.app.merit_wallet import get_wallet
        return get_wallet(user_id)

    def grant_merit(
        self,
        user_id: str,
        amount: int,
        reason: str,
        operator_user_id: str | None = None,
        *,
        tx_type: str = 'grant',
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        from qq_agent_service.app.merit_wallet import grant_merit
        return grant_merit(user_id, amount, reason, operator_user_id, tx_type=tx_type)

    def deduct_merit(
        self,
        user_id: str,
        amount: int,
        reason: str,
        operator_user_id: str | None = None,
        *,
        tx_type: str = 'deduct',
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        from qq_agent_service.app.merit_wallet import deduct_merit
        return deduct_merit(user_id, amount, reason, operator_user_id, tx_type=tx_type)

    def item_changes(
        self,
        user_id: str,
        *,
        adds: dict[str, int] | None = None,
        removes: dict[str, int] | None = None,
        source: str = '',
        reason: str = '',
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from qq_agent_service.app import asset_service
        from qq_agent_service.app.user_warehouse import item_category, item_label
        return asset_service.apply_item_changes(
            user_id,
            adds=adds,
            removes=removes,
            source=source,
            reason=reason,
            meta=meta,
            label_fn=item_label,
            category_fn=item_category,
        )

    def merit_item_transaction(
        self,
        user_id: str,
        *,
        merit_delta: int = 0,
        lifetime_earned_delta: int = 0,
        lifetime_spent_delta: int = 0,
        item_adds: dict[str, int] | None = None,
        item_removes: dict[str, int] | None = None,
        reason: str,
        tx_type: str = 'asset_transaction',
        operator_user_id: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        from qq_agent_service.app import asset_service
        from qq_agent_service.app.user_warehouse import item_category, item_label
        return asset_service.merit_item_transaction(
            user_id,
            merit_delta=merit_delta,
            lifetime_earned_delta=lifetime_earned_delta,
            lifetime_spent_delta=lifetime_spent_delta,
            item_adds=item_adds,
            item_removes=item_removes,
            reason=reason,
            tx_type=tx_type,
            operator_user_id=operator_user_id,
            label_fn=item_label,
            category_fn=item_category,
        )


class MemoryServiceAdapter:
    """QQA implementation of the public memory service contract."""

    def status(self) -> dict[str, Any]:
        from qq_agent_service.app.qqma_memory_v2.build_l2_memory import memory_v2_status
        return memory_v2_status()

    def inspect_l2(self, *, user_id: str = '', group_id: str = '', status: str = 'active', limit: int = 20) -> dict[str, Any]:
        from qq_agent_service.app.qqma_memory_v2.build_l2_memory import inspect_l2_memory
        return inspect_l2_memory(user_id=user_id or None, group_id=group_id or None, status=status, limit=limit)

    def recall_l2(self, *, user_id: str, group_id: str = '', query: str, top_k: int = 8, min_score: float = 0.0) -> dict[str, Any]:
        from qq_agent_service.app.qqma_memory_v2.recall_l2_memory import debug_recall_l2_memory
        return debug_recall_l2_memory(user_id=user_id, group_id=group_id, query=query, top_k=top_k, min_score=min_score)

    def recall_l3(self, *, user_id: str = '', group_id: str = '', query: str = '', top_k: int = 5) -> dict[str, Any]:
        from qq_agent_service.app.qqma_memory_v2.recall_l3_user_profile import debug_recall_l3_profile
        return debug_recall_l3_profile(user_id=user_id, group_id=group_id, query=query, top_k=top_k)

    def get_possible_scenes(self, *, user_id: str = '', group_id: str = '') -> list[dict[str, Any]]:
        from qq_agent_service.app.qqma_memory_v2.build_l1_packet import get_possible_scenes
        scenes = get_possible_scenes(user_id=user_id, group_id=group_id)
        return [dict(scene) for scene in scenes if isinstance(scene, dict)] if isinstance(scenes, list) else []

    def update_possible_scene(
        self,
        *,
        user_id: str = '',
        group_id: str = '',
        scene: dict[str, Any] | None = None,
        source_message_id: str = '',
    ) -> dict[str, Any]:
        from qq_agent_service.app.qqma_memory_v2.build_l1_packet import update_possible_scene
        return update_possible_scene(
            user_id=user_id,
            group_id=group_id,
            scene=scene,
            source_message_id=source_message_id,
        )

    def assemble_front_prompt(
        self,
        *,
        user_id: str,
        group_id: str = '',
        current_text: str = '',
        subject_context_text: str = '',
        current_speaker: dict[str, Any] | None = None,
        user_profile_context: dict[str, Any] | None = None,
        recalled_l2: list[dict[str, Any]] | None = None,
        recalled_l3: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import assemble_front_prompt
        return assemble_front_prompt(
            user_id=user_id,
            group_id=group_id,
            current_text=current_text,
            subject_context_text=subject_context_text,
            current_speaker=current_speaker or {},
            user_profile_context=user_profile_context or {},
            recalled_l2=recalled_l2,
            recalled_l3=recalled_l3,
        )

    def assemble_tick_prompt(
        self,
        *,
        group_id: str,
        group_recent_context: dict[str, Any] | None = None,
        candidate_user_ids: list[str] | None = None,
        current_text: str = '',
        task_type: str = 'group_proactive_topic',
        batch_message_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        from qq_agent_service.app.qqma_memory_v2.assemble_qqma_tick_memory_prompt import assemble_qqma_tick_memory_prompt
        return assemble_qqma_tick_memory_prompt(
            group_id=group_id,
            group_recent_context=group_recent_context,
            candidate_user_ids=candidate_user_ids,
            current_text=current_text,
            task_type=task_type,
            batch_message_ids=batch_message_ids or ((group_recent_context or {}).get('batch_message_ids') if isinstance(group_recent_context, dict) else None),
        )

    def mark_l1_prompt_injected(
        self,
        *,
        user_id: str,
        group_id: str,
        injected_ids: dict[str, Any] | None = None,
        injected_refs: dict[str, Any] | None = None,
    ) -> dict[str, int]:
        from qq_agent_service.app.qqma_memory_v2.prompt_injection_consumption import mark_l1_prompt_injected_everywhere
        return mark_l1_prompt_injected_everywhere(
            user_id=user_id,
            group_id=group_id,
            injected_ids=injected_ids,
            injected_refs=injected_refs,
        )

    def daily_audit(self, *, now: float) -> dict[str, Any]:
        from qq_agent_service.app.qqma_memory_v2.reliability_controls import collect_daily_audit
        return collect_daily_audit(now=now)


class ProfileServiceAdapter:
    """QQA implementation of the public profile-state service contract."""

    def affinity_status_text(
        self,
        *,
        user_id: str,
        include_score: bool = False,
        display_name: str = '',
    ) -> str:
        from qq_agent_service.app.user_profile_service import get_affinity_status_text
        return get_affinity_status_text(
            user_id,
            include_score=include_score,
            display_name=display_name,
        )

    def memory_album_text(self, *, user_id: str) -> str:
        from qq_agent_service.app.user_profile_service import get_memory_album_text
        return get_memory_album_text(user_id)

    def weekly_settlement_text(self, *, user_id: str) -> str:
        from qq_agent_service.app.user_profile_service import get_weekly_settlement_text
        return get_weekly_settlement_text(user_id)

    def is_affinity_external_query_protected(self, *, user_id: str) -> bool:
        from qq_agent_service.app.user_profile_service import is_affinity_external_query_protected
        return bool(is_affinity_external_query_protected(user_id))

    def current_affinity_score(self, *, user_id: str) -> int:
        from qq_agent_service.app.user_profile_service import get_affinity_context, load_user_profile
        profile = load_user_profile(user_id)
        affinity = get_affinity_context(profile)
        return int(affinity.get('score', 50) or 50)

    def current_affinity_level(self, *, user_id: str) -> str:
        from qq_agent_service.app.user_profile_service import get_affinity_context, load_user_profile
        profile = load_user_profile(user_id)
        affinity = get_affinity_context(profile)
        return str(affinity.get('level') or 'neutral')

    def set_affinity_score(
        self,
        *,
        user_id: str,
        score: Any,
        reason: str = '',
        operator_user_id: str | None = None,
    ) -> dict[str, Any]:
        from qq_agent_service.app.user_profile_service import set_affinity_score
        return set_affinity_score(
            user_id,
            score,
            reason=reason,
            operator_user_id=operator_user_id,
        )

    def reset_affinity(
        self,
        *,
        user_id: str,
        reason: str = '',
        operator_user_id: str | None = None,
    ) -> dict[str, Any]:
        from qq_agent_service.app.user_profile_service import reset_affinity
        return reset_affinity(
            user_id,
            reason=reason,
            operator_user_id=operator_user_id,
        )

    def chapter_unlock_notice_text(
        self,
        *,
        user_id: str,
        affinity_ret: dict[str, Any] | None = None,
    ) -> str:
        from qq_agent_service.app.user_profile_service import get_chapter_unlock_notice_text
        return get_chapter_unlock_notice_text(user_id, affinity_ret if isinstance(affinity_ret, dict) else {})

    def cutscene_story_context(self, *, user_id: str) -> dict[str, Any]:
        from copy import deepcopy
        from qq_agent_service.app.user_profile_service import get_affinity_context, load_user_profile
        affinity = get_affinity_context(load_user_profile(user_id))
        storyline = affinity.get('storyline') if isinstance(affinity.get('storyline'), dict) else {}
        return {
            'storyline': deepcopy(storyline),
            'chapter_progress': deepcopy(affinity.get('chapter_progress')),
        }

    def update_user_seen(
        self,
        *,
        user_id: str,
        group_id: str | None,
        display_name: str = '',
        card: str = '',
        message_preview: str = '',
    ) -> dict[str, Any]:
        from qq_agent_service.app.user_profile_service import update_user_seen
        return update_user_seen(
            user_id,
            group_id,
            display_name=display_name,
            card=card,
            message_preview=message_preview,
        )

    def update_wotb_binding_projection(
        self,
        *,
        user_id: str,
        bound_nickname: str,
        server: str,
        clan_tag: str,
        group_id: str | None,
    ) -> dict[str, Any]:
        from qq_agent_service.app.user_profile_service import update_user_wotb_binding
        return update_user_wotb_binding(
            user_id,
            {
                'bound_nickname': bound_nickname,
                'server': server,
                'clan_tag': clan_tag,
            },
            group_id=group_id,
        )

    def build_qqma_identity_augmentation(
        self,
        *,
        user_id: str,
        group_id: str,
        current_text: str,
        task_type: str,
    ) -> dict[str, Any]:
        from copy import deepcopy
        from qq_agent_service.app.user_profile_service import (
            get_affinity_context,
            load_user_profile,
            summarize_user_profile,
        )

        requested_user_id = str(user_id or '').strip()
        if not requested_user_id:
            return {}
        profile = load_user_profile(requested_user_id)
        profile = profile if isinstance(profile, dict) else {}
        loaded_user_id = str(profile.get('user_id') or requested_user_id).strip()
        if loaded_user_id != requested_user_id:
            return {}
        profile_summary = summarize_user_profile(
            profile,
            include_private=True,
            current_text=current_text,
            task_type=task_type,
            group_id=group_id,
        ) if profile else ''
        profile_items = profile.get('profile_items') if isinstance(profile.get('profile_items'), list) else []
        affinity = get_affinity_context(profile) if profile else {'score': 50, 'level': 'neutral'}
        return {
            'user_id': requested_user_id,
            'augmentation': {
                'enabled': True,
                'user_id': requested_user_id,
                'profile_summary': str(profile_summary or ''),
                'profile_items': deepcopy(profile_items),
                'affinity': deepcopy(affinity) if isinstance(affinity, dict) else {},
            },
        }

    def apply_affinity_delta(
        self,
        *,
        user_id: str,
        delta: Any,
        confidence: Any,
        reason_tag: str,
        reason: str,
        group_id: str | None = None,
        message_id: str | None = None,
        event_type: str = 'casual',
        delta_affinity: Any = None,
        delta_trust: Any = 0,
        scene_id: str = '',
        branch_flag: str = '',
        chapter_progress_delta: Any = None,
        key_memory: Any = '',
        key_memories: Any = None,
        item_changes: Any = None,
        chapter_unlock: Any = None,
    ) -> dict[str, Any]:
        from qq_agent_service.app.user_profile_service import apply_affinity_delta
        return apply_affinity_delta(
            user_id=user_id,
            delta=delta,
            confidence=confidence,
            reason_tag=reason_tag,
            reason=reason,
            group_id=group_id,
            message_id=message_id,
            event_type=event_type,
            delta_affinity=delta_affinity,
            delta_trust=delta_trust,
            scene_id=scene_id,
            branch_flag=branch_flag,
            chapter_progress_delta=chapter_progress_delta,
            key_memory=key_memory,
            key_memories=key_memories,
            item_changes=item_changes,
            chapter_unlock=chapter_unlock,
        )
