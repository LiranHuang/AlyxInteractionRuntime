from __future__ import annotations

from typing import Any, Callable

from qq_agent_service.app.audit_logger import audit

L2_LIFECYCLE_MAINTENANCE_INTERVAL_SECONDS = 21600
MEMORY_RELIABILITY_DAILY_INTERVAL_SECONDS = 86400
MEMORY_RELIABILITY_WEEKLY_INTERVAL_SECONDS = 7 * MEMORY_RELIABILITY_DAILY_INTERVAL_SECONDS
MEMORY_RELIABILITY_MONTHLY_INTERVAL_SECONDS = 30 * MEMORY_RELIABILITY_DAILY_INTERVAL_SECONDS


class MemoryPluginService:
    """Memory plugin's implementation of the public memory-service contract."""

    def __init__(self, scope_enabled: Callable[[str], bool] | None = None, identity_provider: Callable[[], set[str]] | None = None) -> None:
        self._scope_enabled = scope_enabled
        self._identity_provider = identity_provider

    def _self_user_ids(self) -> frozenset[str]:
        if self._identity_provider is None:
            return frozenset()
        try:
            return frozenset(self._identity_provider())
        except RuntimeError:
            return frozenset()

    def scope_enabled(self, group_id: str) -> bool:
        return bool(self._scope_enabled is not None and self._scope_enabled(str(group_id or '')))

    def get_group_recent_context(self, *, group_id: str, limit: int) -> dict[str, Any]:
        from plugins.memory.group_recent_context import get_group_recent_context
        return get_group_recent_context(group_id, limit=limit)

    def get_user_recent_context(self, *, user_id: str, limit: int) -> dict[str, Any]:
        from plugins.memory.user_recent_context import get_user_recent_context
        return get_user_recent_context(user_id, limit=limit)

    def mark_l3_pending(self, state: dict[str, Any], *, item: dict[str, Any], result: dict[str, Any], now: float, excluded_user_ids: set[str]) -> None:
        from plugins.memory.l3_maintenance import L3Maintenance
        L3Maintenance(excluded_user_ids).mark_pending(state, item=item, result=result, now=now)

    def process_l3_drain(self, data: dict[str, Any], now: float, *, excluded_user_ids: set[str]) -> tuple[dict[str, Any], dict[str, Any]]:
        from plugins.memory.l3_maintenance import L3Maintenance
        return L3Maintenance(excluded_user_ids).process_drain(data, now)

    def assemble_unread_instruction_prompt(self, *, user_id: str) -> dict[str, Any]:
        from plugins.memory.assemble_qqma_memory_prompt import assemble_unread_instruction_temporary_memory_prompt
        return assemble_unread_instruction_temporary_memory_prompt(user_id=user_id)

    def consume_instruction_prompt(self, *, user_id: str, packet: dict[str, Any]) -> dict[str, int]:
        from plugins.memory.prompt_injection_consumption import mark_front_prompt_packet_injected
        return mark_front_prompt_packet_injected(user_id=user_id, group_id='', packet=packet)

    def build_group_batch_l2(self, *, batch: dict[str, Any]) -> dict[str, Any]:
        from plugins.memory.build_l2_memory import build_l2_memory
        return build_l2_memory(
            excluded_user_ids=self._self_user_ids(),
            group_id=str(batch.get('group_id') or ''), max_source_files=120, max_items=5,
            replace_scope=False, extraction_mode='summarizer', staging=False, llm_chunk_size=5,
            max_llm_calls=4, summarizer_timeout_seconds=120,
            source_message_ids=list(batch.get('message_ids') or []),
            source_records=list(batch.get('messages') or []),
        )

    def build_triggered_l2(self, *, item: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
        from qq_agent_service.app.message_ids import prompt_message_id
        from plugins.memory.build_l2_memory import build_l2_memory

        uid = str(item.get('subject_user_id') or '').strip()
        gid = str(item.get('group_id') or '').strip()
        build_gid = 'private' if bool(policy.get('private_group_fallback')) and not gid else gid
        build_uid = None if str(policy.get('build_user_scope') or '') == 'group' else uid
        source_message_ids = [prompt_message_id(mid) for mid in (item.get('evidence_message_ids') or []) if prompt_message_id(mid)]
        result = build_l2_memory(
            excluded_user_ids=self._self_user_ids(),
            user_id=build_uid, group_id=build_gid, max_source_files=80, max_items=5,
            replace_scope=False, extraction_mode='summarizer', staging=False, max_llm_calls=1,
            summarizer_timeout_seconds=120,
            include_group_recent=bool(policy.get('include_group_recent')) and bool(build_gid and build_gid != 'private'),
            include_user_recent=bool(policy.get('include_user_recent')) and bool(build_uid),
            source_message_ids=source_message_ids,
        )
        return {
            'ok': bool(result.get('ok')), 'reason': str(result.get('reason') or ''), 'l2': result,
            'l3': {'skipped': True, 'reason': 'phase13_l3_pending_async'},
            'l2_inserted': int(result.get('items_written') or 0),
        }

    def status(self) -> dict[str, Any]:
        from plugins.memory.build_l2_memory import memory_v2_status
        return memory_v2_status(excluded_user_ids=self._self_user_ids())

    def inspect_l2(self, *, user_id: str = '', group_id: str = '', status: str = 'active', limit: int = 20) -> dict[str, Any]:
        from plugins.memory.build_l2_memory import inspect_l2_memory
        return inspect_l2_memory(user_id=user_id or None, group_id=group_id or None, status=status, limit=limit)

    def recall_l2(self, *, user_id: str, group_id: str = '', query: str, top_k: int = 8, min_score: float = 0.0) -> dict[str, Any]:
        from plugins.memory.recall_l2_memory import debug_recall_l2_memory
        return debug_recall_l2_memory(user_id=user_id, group_id=group_id, query=query, top_k=top_k, min_score=min_score)

    def recall_l3(self, *, user_id: str = '', group_id: str = '', query: str = '', top_k: int = 5) -> dict[str, Any]:
        from plugins.memory.recall_l3_user_profile import debug_recall_l3_profile
        return debug_recall_l3_profile(user_id=user_id, group_id=group_id, query=query, top_k=top_k)

    def get_possible_scenes(self, *, user_id: str = '', group_id: str = '') -> list[dict[str, Any]]:
        from plugins.memory.build_l1_packet import get_possible_scenes
        scenes = get_possible_scenes(user_id=user_id, group_id=group_id)
        return [dict(scene) for scene in scenes if isinstance(scene, dict)] if isinstance(scenes, list) else []

    def update_possible_scene(self, *, user_id: str = '', group_id: str = '', scene: dict[str, Any] | None = None, source_message_id: str = '') -> dict[str, Any]:
        from plugins.memory.build_l1_packet import update_possible_scene
        return update_possible_scene(user_id=user_id, group_id=group_id, scene=scene, source_message_id=source_message_id)

    def assemble_front_prompt(
        self, *, user_id: str, group_id: str = '', current_text: str = '', subject_context_text: str = '',
        current_speaker: dict[str, Any] | None = None, user_profile_context: dict[str, Any] | None = None,
        recalled_l2: list[dict[str, Any]] | None = None, recalled_l3: list[dict[str, Any]] | None = None,
        assistant_user_id: str = '',
    ) -> dict[str, Any]:
        from plugins.memory.assemble_qqma_memory_prompt import assemble_front_prompt
        return assemble_front_prompt(
            user_id=user_id, group_id=group_id, current_text=current_text, subject_context_text=subject_context_text,
            current_speaker=current_speaker or {}, user_profile_context=user_profile_context or {},
            recalled_l2=recalled_l2, recalled_l3=recalled_l3, assistant_user_id=assistant_user_id,
        )

    def assemble_tick_prompt(
        self, *, group_id: str, group_recent_context: dict[str, Any] | None = None,
        candidate_user_ids: list[str] | None = None, current_text: str = '', task_type: str = 'group_proactive_topic',
        batch_message_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        from plugins.memory.assemble_qqma_tick_memory_prompt import assemble_qqma_tick_memory_prompt
        return assemble_qqma_tick_memory_prompt(
            group_id=group_id, group_recent_context=group_recent_context, candidate_user_ids=candidate_user_ids,
            current_text=current_text, task_type=task_type,
            batch_message_ids=batch_message_ids or ((group_recent_context or {}).get('batch_message_ids') if isinstance(group_recent_context, dict) else None),
        )

    def mark_l1_prompt_injected(self, *, user_id: str, group_id: str, injected_ids: dict[str, Any] | None = None, injected_refs: dict[str, Any] | None = None) -> dict[str, int]:
        from plugins.memory.prompt_injection_consumption import mark_l1_prompt_injected_everywhere
        return mark_l1_prompt_injected_everywhere(user_id=user_id, group_id=group_id, injected_ids=injected_ids, injected_refs=injected_refs)

    def daily_audit(self, *, now: float) -> dict[str, Any]:
        from plugins.memory.reliability_controls import collect_daily_audit
        return collect_daily_audit(now=now, excluded_user_ids=self._self_user_ids())

    def process_l2_lifecycle(self, data: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]:
        state = data.get('memory_build') if isinstance(data.get('memory_build'), dict) else {}
        lifecycle = state.get('l2_lifecycle') if isinstance(state.get('l2_lifecycle'), dict) else {}
        last_run_at = float(lifecycle.get('last_run_at') or 0.0)
        if not last_run_at:
            return data, {'skipped': True, 'reason': 'l2_lifecycle_not_initialized'}
        if now - last_run_at < L2_LIFECYCLE_MAINTENANCE_INTERVAL_SECONDS:
            return data, {'skipped': True, 'reason': 'l2_lifecycle_not_due'}
        from plugins.memory.build_l2_memory import run_l2_dream_maintenance
        from plugins.memory.build_l3_user_profile import (
            refresh_l3_kg_from_l2,
            retire_l3_profile_items_without_active_evidence,
        )

        self_ids = self._self_user_ids()
        if not self_ids:
            return data, {'ok': False, 'reason': 'self_identity_unavailable'}
        l2_result = run_l2_dream_maintenance(excluded_user_ids=self_ids)
        profile_result = retire_l3_profile_items_without_active_evidence()
        kg_result = refresh_l3_kg_from_l2(
            max_items=1,
            only_pending=True,
            mark_processed=True,
            mode='deterministic_debug',
        )
        lifecycle = {
            'last_run_at': now,
            'last_result': {
                'l2': l2_result,
                'profiles': profile_result,
                'kg': kg_result,
            },
        }
        state['l2_lifecycle'] = lifecycle
        data['memory_build'] = state
        return data, lifecycle['last_result']

    def process_reliability(self, data: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]:
        """Memory-owned observability and shadow checks; never mutate production memory."""
        from plugins.memory import reliability_controls

        state = data.get('memory_reliability') if isinstance(data.get('memory_reliability'), dict) else {}
        result: dict[str, Any] = {}
        controls = (
            ('daily', MEMORY_RELIABILITY_DAILY_INTERVAL_SECONDS, reliability_controls.collect_daily_audit),
            ('weekly_quality_dry_run', MEMORY_RELIABILITY_WEEKLY_INTERVAL_SECONDS, reliability_controls.run_weekly_quality_dry_run),
            ('monthly_shadow_recovery', MEMORY_RELIABILITY_MONTHLY_INTERVAL_SECONDS, reliability_controls.run_monthly_shadow_recovery),
        )
        for name, interval, runner in controls:
            item = state.get(name) if isinstance(state.get(name), dict) else {}
            last_run_at = float(item.get('last_run_at') or 0.0)
            if not last_run_at and name != 'daily':
                state[name] = {'last_run_at': now, 'last_result': {'skipped': True, 'reason': 'initialized_waiting_for_due'}}
                result[name] = state[name]['last_result']
                continue
            if last_run_at and now - last_run_at < interval:
                result[name] = {'skipped': True, 'reason': 'not_due'}
                continue
            try:
                if name in {'daily', 'weekly_quality_dry_run'}:
                    self_ids = self._self_user_ids()
                    if not self_ids:
                        result[name] = {'ok': False, 'reason': 'self_identity_unavailable'}
                        continue
                    report = runner(now=now, excluded_user_ids=self_ids)
                else:
                    report = runner(now=now)
                state[name] = {'last_run_at': now, 'last_result': report}
                result[name] = report
                audit('qqma_memory_reliability_control_completed', control=name, run_id=str(report.get('run_id') or ''), warning_count=len(report.get('warnings') or []), report_path=str(report.get('report_path') or ''))
            except Exception as exc:
                result[name] = {'ok': False, 'error_type': exc.__class__.__name__, 'error_message': str(exc)[:240]}
                audit('qqma_memory_reliability_control_failed', control=name, error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        data['memory_reliability'] = state
        return data, result
