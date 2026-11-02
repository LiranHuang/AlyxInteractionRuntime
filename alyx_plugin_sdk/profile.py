from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ProfileService(Protocol):
    """Transport-neutral profile-state contract exposed to plugins."""

    def affinity_status_text(
        self,
        *,
        user_id: str,
        include_score: bool = False,
        display_name: str = '',
    ) -> str: ...

    def memory_album_text(self, *, user_id: str) -> str: ...

    def weekly_settlement_text(self, *, user_id: str) -> str: ...

    def is_affinity_external_query_protected(self, *, user_id: str) -> bool: ...

    def current_affinity_score(self, *, user_id: str) -> int: ...

    def current_affinity_level(self, *, user_id: str) -> str: ...

    def set_affinity_score(
        self,
        *,
        user_id: str,
        score: Any,
        reason: str = '',
        operator_user_id: str | None = None,
    ) -> dict[str, Any]: ...

    def reset_affinity(
        self,
        *,
        user_id: str,
        reason: str = '',
        operator_user_id: str | None = None,
    ) -> dict[str, Any]: ...

    def chapter_unlock_notice_text(
        self,
        *,
        user_id: str,
        affinity_ret: dict[str, Any] | None = None,
    ) -> str: ...

    def cutscene_story_context(self, *, user_id: str) -> dict[str, Any]: ...

    def update_user_seen(
        self,
        *,
        user_id: str,
        group_id: str | None,
        display_name: str = '',
        card: str = '',
        message_preview: str = '',
    ) -> dict[str, Any]: ...

    def link_user_external_identity(
        self,
        *,
        user_id: str,
        provider: str,
        external_id: str,
        display_name: str = '',
        aliases: list[str] | None = None,
        group_id: str = '',
    ) -> dict[str, Any]: ...

    def set_user_external_identity(
        self,
        *,
        user_id: str,
        provider: str,
        external_id: str,
        aliases: list[str] | None = None,
        group_id: str = '',
    ) -> dict[str, Any]: ...

    def unlink_user_external_identity(
        self,
        *,
        user_id: str,
        provider: str,
        external_id: str = '',
    ) -> dict[str, Any]: ...

    def get_user_external_identity(
        self,
        *,
        user_id: str,
        provider: str,
        external_id: str = '',
    ) -> dict[str, Any] | None: ...

    def build_qqma_identity_augmentation(
        self,
        *,
        user_id: str,
        group_id: str,
        current_text: str,
        task_type: str,
    ) -> dict[str, Any]: ...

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
    ) -> dict[str, Any]: ...
