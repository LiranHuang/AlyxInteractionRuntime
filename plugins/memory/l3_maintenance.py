"""Memory-owned bounded L3 profile and knowledge-graph maintenance."""
from __future__ import annotations

from typing import Any
from alyx_interaction_runtime.app.audit_logger import audit, safe_group_id, safe_user_id
from alyx_interaction_runtime.app.message_ids import normalize_decimal_identifier

L3_BUILD_PENDING_MIN_L2_ITEMS = 5
L3_BUILD_PENDING_MAX_DELAY_SECONDS = 600
L3_BUILD_PENDING_MAX_USERS_PER_DRAIN = 3


class L3Maintenance:
    def __init__(self, excluded_user_ids: set[str]) -> None:
        self.excluded_user_ids = excluded_user_ids

    def _string_ids(self, values: Any) -> list[str]:
        raw_values = values if isinstance(values, list) else []
        out: list[str] = []
        for value in raw_values:
            sid = normalize_decimal_identifier(value)
            if sid and sid not in out and sid not in self.excluded_user_ids:
                out.append(sid)
        return out


    def mark_pending(self, state: dict[str, Any], *, item: dict[str, Any], result: dict[str, Any], now: float) -> None:
        l2_inserted = int(result.get('l2_inserted') or 0)
        if l2_inserted <= 0:
            return
        l2_result = result.get('l2') if isinstance(result.get('l2'), dict) else {}
        user_ids = self._string_ids(l2_result.get('touched_subject_user_ids'))
        group_ids = self._string_ids(l2_result.get('touched_group_ids'))
        fallback_uid = normalize_decimal_identifier(item.get('subject_user_id'))
        fallback_gid = normalize_decimal_identifier(item.get('group_id'))
        if not user_ids and fallback_uid and fallback_uid not in self.excluded_user_ids:
            user_ids.append(fallback_uid)
        if not group_ids and fallback_gid:
            group_ids.append(fallback_gid)
        pending = state.get('l3_pending') if isinstance(state.get('l3_pending'), dict) else {}
        pending_users = self._string_ids(pending.get('user_ids'))
        pending_groups = self._string_ids(pending.get('group_ids'))
        for uid in user_ids:
            if uid not in pending_users:
                pending_users.append(uid)
        for gid in group_ids:
            if gid not in pending_groups:
                pending_groups.append(gid)
        pending['user_ids'] = pending_users[:50]
        pending['group_ids'] = pending_groups[:50]
        pending['pending_l2_items'] = int(pending.get('pending_l2_items') or 0) + l2_inserted
        pending['first_pending_at'] = float(pending.get('first_pending_at') or now)
        pending['last_pending_at'] = now
        pending.setdefault('next_due_at', now + L3_BUILD_PENDING_MAX_DELAY_SECONDS)
        state['l3_pending'] = pending


    def process_drain(self, data: dict[str, Any], now: float) -> tuple[dict[str, Any], dict[str, Any]]:
        from plugins.memory.build_l2_memory import (
            l3_consumer_backlog,
            pending_l3_group_profile_work,
        )

        state = data.get('memory_build') if isinstance(data.get('memory_build'), dict) else {}
        pending = state.get('l3_pending') if isinstance(state.get('l3_pending'), dict) else {}
        ledger = l3_consumer_backlog()
        ledger_pending = ledger.get('pending') if isinstance(ledger.get('pending'), list) else []
        profile_ledger_pending = [
            row for row in ledger_pending
            if isinstance(row, dict) and row.get('consumer') == 'profile_abstractor'
        ]
        saved_user_ids = pending.get('user_ids') if isinstance(pending.get('user_ids'), list) else []
        user_ids = self._string_ids([*saved_user_ids, *[
            row.get('subject_user_id')
            for row in profile_ledger_pending
        ]])
        pending_l2_items = max(int(pending.get('pending_l2_items') or 0), sum(
            int(row.get('count') or 0)
            for row in profile_ledger_pending
            if isinstance(row, dict)
        ))
        if pending_l2_items <= 0:
            if pending:
                state.pop('l3_pending', None)
                if state:
                    data['memory_build'] = state
                else:
                    data.pop('memory_build', None)
            return data, {'skipped': True, 'reason': 'no_l3_pending'}
        next_due_at = float(pending.get('next_due_at') or 0.0)
        if pending_l2_items < L3_BUILD_PENDING_MIN_L2_ITEMS and next_due_at > now:
            return data, {
                'skipped': True,
                'reason': 'l3_pending_not_due',
                'pending_l2_items': pending_l2_items,
                'next_due_at': next_due_at,
            }

        # A bounded exact queue lookup is only needed for a drain that is already
        # due.  More importantly, retries must retain the same due window after a
        # group-only failure instead of being selected again on the next scheduler
        # tick.
        group_work = pending_l3_group_profile_work(
            max_groups=1,
            max_facts_per_group=24,
        )

        from plugins.memory.build_l3_user_profile import (
            build_l3_group_profiles,
            build_l3_user_profiles_batch,
            refresh_l3_kg_from_l2,
        )

        built_users = 0
        built_groups = 0
        results: dict[str, Any] = {}
        processed_user_ids: list[str] = []
        for _ in range(max(1, L3_BUILD_PENDING_MAX_USERS_PER_DRAIN)):
            if not user_ids:
                break
            processed_user_ids.append(user_ids.pop(0))
        if processed_user_ids:
            user_result = build_l3_user_profiles_batch(
                user_ids=processed_user_ids,
                excluded_user_ids=self.excluded_user_ids,
                max_users=L3_BUILD_PENDING_MAX_USERS_PER_DRAIN,
                min_l2_items=1,
                max_l2_items_per_user=24,
                max_llm_calls=1,
                timeout_seconds=120,
                refresh_kg=False,
            )
            if not bool(user_result.get('ok')):
                user_ids = processed_user_ids + user_ids
            else:
                built_users += int(user_result.get('users_built') or 0)
                retry_user_ids = self._string_ids(user_result.get('failed_user_ids'))
                if retry_user_ids:
                    user_ids = retry_user_ids + user_ids
            results['users'] = user_result

        processed_group_id = ''
        # User and group profiles consume the same profile_abstractor ledger rows.
        # If group work waits for a user-free drain, the user builder clears the
        # ledger first and the saved group queue is never materialized.
        if group_work:
            next_group_work = group_work[0] if isinstance(group_work[0], dict) else {}
            # ``safe_group_id`` is an audit-log redactor.  Runtime queue keys must
            # retain the canonical ID or the constrained builder cannot find its
            # exact L2 facts.
            live_group_ids = self._string_ids([next_group_work.get('group_id')])
            processed_group_id = live_group_ids[0] if live_group_ids else ''
            raw_fact_ids = next_group_work.get('fact_ids') if isinstance(next_group_work.get('fact_ids'), list) else []
            required_group_fact_ids = list(dict.fromkeys(str(value).strip() for value in raw_fact_ids if str(value).strip()))
        else:
            required_group_fact_ids = []
        if processed_group_id and required_group_fact_ids:
            try:
                group_result = build_l3_group_profiles(
                    group_id=processed_group_id,
                    max_groups=1,
                    min_l2_items=1,
                    max_l2_items_per_group=24,
                    max_llm_calls=1,
                    timeout_seconds=120,
                    refresh_kg=False,
                    required_group_fact_ids=required_group_fact_ids,
                )
            except Exception as exc:
                group_result = {
                    'ok': False,
                    'error_type': exc.__class__.__name__,
                    'error_message': str(exc)[:240],
                    'groups_built': 0,
                }
                audit(
                    'qqma_l3_group_profile_drain_failed',
                    group_id=safe_group_id(processed_group_id),
                    error_type=exc.__class__.__name__,
                    error_message=str(exc)[:240],
                )
            results['group'] = group_result
            built_groups = int(group_result.get('groups_built') or 0)
        l2_kg_result = refresh_l3_kg_from_l2(
            max_items=20,
            only_pending=True,
            mark_processed=True,
            timeout_seconds=300,
        )
        kg_result = {
            'profile_rebuild': {'skipped': True, 'reason': 'daily_full_rebuild_removed'},
            'direct_l2': l2_kg_result,
        }
        pending['user_ids'] = user_ids
        remaining_group_work = pending_l3_group_profile_work(
            max_groups=1,
            max_facts_per_group=24,
        )
        pending['group_ids'] = self._string_ids([
            item.get('group_id')
            for item in remaining_group_work
            if isinstance(item, dict)
        ])
        remaining_group_items = sum(
            len(item.get('fact_ids') or [])
            for item in remaining_group_work
            if isinstance(item, dict)
        )
        pending['pending_l2_items'] = max(len(user_ids), remaining_group_items)
        if user_ids or remaining_group_items:
            pending['next_due_at'] = now + L3_BUILD_PENDING_MAX_DELAY_SECONDS
        else:
            pending.pop('next_due_at', None)
            pending.pop('first_pending_at', None)
        pending['last_drain_at'] = now
        state['l3_pending'] = pending
        state['last_l3_result'] = {
            'processed': True,
            'user_ids': processed_user_ids,
            'group_id': processed_group_id,
            'users_built': built_users,
            'groups_built': built_groups,
            'kg': kg_result,
            **results,
        }
        data['memory_build'] = state
        audit(
            'qqma_l3_build_pending_drained',
            user_id=safe_user_id(','.join(processed_user_ids)),
            group_id=safe_group_id(processed_group_id),
            users_built=built_users,
            groups_built=built_groups,
        )
        return data, state['last_l3_result']
