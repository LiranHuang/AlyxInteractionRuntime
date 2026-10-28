from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


def resolve_l2_access_scope(*, current_user_id: str, resolved_subject_user_ids: list[str] | None, group_id: str = '') -> dict[str, Any]:
    """Canonical memory-plugin access contract for L2 evidence retrieval."""
    current = str(current_user_id or '').strip()
    resolved = []
    for raw in resolved_subject_user_ids or []:
        value = str(raw or '').strip()
        if value and value != current and value not in resolved:
            resolved.append(value)
    return {
        'current_user_id': current,
        'resolved_target_user_ids': resolved[:6],
        'group_id': str(group_id or '').strip(),
    }


@runtime_checkable
class MemoryService(Protocol):
    """Transport-neutral memory contract exposed to plugins."""

    def get_group_recent_context(self, *, group_id: str, limit: int) -> dict[str, Any]: ...

    def get_user_recent_context(self, *, user_id: str, limit: int) -> dict[str, Any]: ...

    def build_group_batch_l2(self, *, batch: dict[str, Any]) -> dict[str, Any]: ...

    def build_triggered_l2(self, *, item: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]: ...

    def mark_l3_pending(self, state: dict[str, Any], *, item: dict[str, Any], result: dict[str, Any], now: float, excluded_user_ids: set[str]) -> None: ...

    def process_l3_drain(self, data: dict[str, Any], now: float, *, excluded_user_ids: set[str]) -> tuple[dict[str, Any], dict[str, Any]]: ...

    def process_l2_lifecycle(self, data: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]: ...

    def process_reliability(self, data: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]: ...

    def assemble_unread_instruction_prompt(self, *, user_id: str) -> dict[str, Any]: ...

    def consume_instruction_prompt(self, *, user_id: str, packet: dict[str, Any]) -> dict[str, int]: ...

    def status(self) -> dict[str, Any]: ...

    def inspect_l2(
        self,
        *,
        user_id: str = '',
        group_id: str = '',
        status: str = 'active',
        limit: int = 20,
    ) -> dict[str, Any]: ...

    def recall_l2(
        self,
        *,
        user_id: str,
        group_id: str = '',
        query: str,
        top_k: int = 8,
        min_score: float = 0.0,
    ) -> dict[str, Any]: ...

    def recall_l3(
        self,
        *,
        user_id: str = '',
        group_id: str = '',
        query: str = '',
        top_k: int = 5,
    ) -> dict[str, Any]: ...

    def get_possible_scenes(
        self,
        *,
        user_id: str = '',
        group_id: str = '',
    ) -> list[dict[str, Any]]: ...

    def update_possible_scene(
        self,
        *,
        user_id: str = '',
        group_id: str = '',
        scene: dict[str, Any] | None = None,
        source_message_id: str = '',
    ) -> dict[str, Any]: ...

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
        assistant_user_id: str = '',
    ) -> dict[str, Any]: ...

    def assemble_tick_prompt(
        self,
        *,
        group_id: str,
        group_recent_context: dict[str, Any] | None = None,
        candidate_user_ids: list[str] | None = None,
        current_text: str = '',
        task_type: str = 'group_proactive_topic',
        batch_message_ids: list[str] | None = None,
    ) -> dict[str, Any]: ...

    def mark_l1_prompt_injected(
        self,
        *,
        user_id: str,
        group_id: str,
        injected_ids: dict[str, Any] | None = None,
        injected_refs: dict[str, Any] | None = None,
    ) -> dict[str, int]: ...

    def daily_audit(self, *, now: float) -> dict[str, Any]: ...
