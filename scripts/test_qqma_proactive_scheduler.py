#!/usr/bin/env python3
from __future__ import annotations

import json
import contextlib
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'qq_agent_service'))
sys.path.insert(0, str(ROOT))

from qq_agent_service.app import openclaw_persistent_backend
from qqa_core import build_default_plugin_host
from plugins.interaction_trigger import runtime as scheduler


def setup_function() -> None:
    # Unit fixtures declare an adapter identity explicitly; production uses the active adapter.
    scheduler._SELF_USER_IDS_PROVIDER = lambda: {'2267236706'}


setup_function()
from plugins.memory.l3_maintenance import L3Maintenance, L3_BUILD_PENDING_MIN_L2_ITEMS, L3_BUILD_PENDING_MAX_DELAY_SECONDS, L3_BUILD_PENDING_MAX_USERS_PER_DRAIN
from qq_agent_service.app import qqma_session_mirror
from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from qq_agent_service.app.message_ids import prompt_message_id


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


class _ArsenalCatalogTestService:
    """Plugin-owned catalog service fixture; never import the retired core flow."""

    @staticmethod
    def active_catalog_run_id() -> str:
        return ''

    @staticmethod
    def catalog_run_finalized(_run_id: str) -> bool:
        return False

    @staticmethod
    def successful_catalog_run_for_beijing_date(_date_key: str, **_window) -> str:
        return ''

    @staticmethod
    def start_catalog_update() -> dict:
        return {'started': False, 'submitted': False}

    def start_scheduled_catalog_update(self) -> dict:
        return self.start_catalog_update()


scheduler.arsenal_catalog_update_flow = _ArsenalCatalogTestService()
scheduler._ARSENAL_CATALOG_SERVICE = scheduler.arsenal_catalog_update_flow


class _PocketPalouTestService:
    """Plugin service fixture for proactive scheduler tests."""

    @staticmethod
    def legendary_announcement_tick() -> dict:
        return {'sent': 0}

    def process_legendary_announcement(self) -> dict:
        return self.legendary_announcement_tick()


_TEST_POCKET_PALOU_SERVICE = _PocketPalouTestService()
scheduler._POCKET_PALOU_SERVICE = _TEST_POCKET_PALOU_SERVICE


def _patch_noop_non_topic_ticks(stack: contextlib.ExitStack) -> None:
    stack.enter_context(Patch(scheduler, '_process_farm_crop_reminders', lambda data: data))
    stack.enter_context(Patch(scheduler, '_process_pocket_palou_work', lambda data: data))
    stack.enter_context(Patch(scheduler, '_process_pocket_palou_legendary', lambda data: data))
    stack.enter_context(Patch(scheduler, '_run_plugin_maintenance', lambda _name, _operation: {}))


def _test_memory_maintenance_service() -> SimpleNamespace:
    return SimpleNamespace(
        mark_l3_pending=lambda state, *, item, result, now, excluded_user_ids: L3Maintenance(excluded_user_ids).mark_pending(
            state, item=item, result=result, now=now,
        ),
        process_l3_drain=lambda data, _now, **_kwargs: (data, {'skipped': True, 'reason': 'test_no_l3_work'}),
        process_l2_lifecycle=lambda data, _now: (data, {'skipped': True}),
        process_reliability=lambda data, _now: (data, {'skipped': True}),
    )


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec='seconds')


def _recent(group_id: str = '1072756612', *, now: float = 10_000.0, old: bool = False, age_seconds: int | None = None) -> dict:
    base = now - (age_seconds if age_seconds is not None else (7200 if old else 120))
    return {
        'enabled': True,
        'group_id': group_id,
        'path': '/tmp/group_recent_context.md',
        'entries': [
            {'ts': _iso(base), 'role': 'user', 'user_id': '1001', 'text': '这车今天又被秒了', 'message_id': '9001'},
            {'ts': _iso(base + 30), 'role': 'user', 'user_id': '1002', 'text': '刚才那个话题还没说完 {sticker}', 'message_id': '9002'},
        ],
    }


def _user_recent(user_id: str = '534612161', *, now: float = 10_000.0) -> dict:
    return {
        'enabled': True,
        'user_id': user_id,
        'path': '/tmp/user_recent_context.md',
        'entries': [
            {'ts': _iso(now - 240), 'role': 'user', 'user_id': user_id, 'text': '我做记忆测试时希望先给结论', 'message_id': '81001'},
            {'ts': _iso(now - 180), 'role': 'assistant', 'user_id': '2267236706', 'text': '收到，我记录测试方向。', 'message_id': '81002'},
            {'ts': _iso(now - 120), 'role': 'user', 'user_id': user_id, 'text': '私聊稳定偏好也应该进入 L2 候选', 'message_id': '81003'},
        ],
    }


def test_proactive_tick_uses_single_3_minute_window() -> None:
    assert scheduler.PROACTIVE_TICK_WINDOW_SECONDS == 180
    assert scheduler.GROUP_TICK_PARTIAL_TIMEOUT_SECONDS == 180
    assert scheduler.GROUP_TICK_TIMEOUT_SEAL_REASON == 'timeout_3m'
    assert scheduler.MEMORY_BUILD_DRAIN_STEP_SECONDS == 60
    assert scheduler.MEMORY_BUILD_WAKE_WINDOW_SECONDS == 300
    assert scheduler.L1_RECENT_INGRESS_TRIGGER_MESSAGES == 5
    assert L3_BUILD_PENDING_MIN_L2_ITEMS == 5
    assert L3_BUILD_PENDING_MAX_DELAY_SECONDS == 600
    assert L3_BUILD_PENDING_MAX_USERS_PER_DRAIN == 3


def test_pocket_palou_automatic_announcements_can_be_disabled() -> None:
    calls: list[dict] = []
    scheduler._POCKET_PALOU_SERVICE = _TEST_POCKET_PALOU_SERVICE
    original_tick = _TEST_POCKET_PALOU_SERVICE.legendary_announcement_tick
    try:
        _TEST_POCKET_PALOU_SERVICE.legendary_announcement_tick = lambda: calls.append({}) or {'sent': 1}
        scheduler.configure({'pocket_palou_legendary_announcements_enabled': False})
        data: dict = {}
        assert scheduler._process_pocket_palou_legendary(data, now=10_000.0) is data
        assert calls == []
        assert 'pocket_palou_legendary' not in data
    finally:
        _TEST_POCKET_PALOU_SERVICE.legendary_announcement_tick = original_tick
        scheduler.configure({})


def test_proactive_plugin_configuration_is_loaded_before_the_scheduler_starts() -> None:
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    startup_start = source.index("async def _startup_plugin_lifecycle_coordinator()")
    startup_end = source.index("@app.on_event('shutdown')", startup_start)
    startup_source = source[startup_start:startup_end]
    assert "dispatch_configured_lifecycle('startup', 'startup.post_mirror')" in startup_source
    shutdown_source = source[source.index("async def _shutdown_plugin_lifecycle_coordinator()"):]
    assert shutdown_source.index('stop_qqma_mirror_listener()') < shutdown_source.index("dispatch_configured_lifecycle('shutdown', 'shutdown.post_mirror_stop')") < shutdown_source.index("audit('plugin_lifecycle_shutdown_complete'")


def test_proactive_plugin_manifest_disables_pocket_palou_announcements() -> None:
    calls: list[dict] = []
    original_tick = _TEST_POCKET_PALOU_SERVICE.legendary_announcement_tick
    try:
        _TEST_POCKET_PALOU_SERVICE.legendary_announcement_tick = lambda: calls.append({}) or {'sent': 1}
        host = build_default_plugin_host()
        assert host.get_service('interaction_trigger') is not None
        data: dict = {}
        assert scheduler._process_pocket_palou_legendary(data, now=10_000.0) is data
        assert calls == []
        assert 'pocket_palou_legendary' not in data
    finally:
        _TEST_POCKET_PALOU_SERVICE.legendary_announcement_tick = original_tick
        scheduler.configure({})


def test_arsenal_catalog_update_runs_once_at_beijing_1510() -> None:
    calls: list[dict] = []
    scheduler._ARSENAL_CATALOG_SERVICE = scheduler.arsenal_catalog_update_flow
    monday_1510_bj = datetime(2026, 7, 27, 7, 10, tzinfo=timezone.utc).timestamp()
    data: dict = {}
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': 'run-1', 'task_id': 'task-1', 'started': True, 'submitted': True}))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'catalog_run_finalized', lambda run_id: run_id == 'run-1'))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'active_catalog_run_id', lambda: ''))
        scheduler._process_arsenal_catalog_update(data, monday_1510_bj)
        scheduler._process_arsenal_catalog_update(data, monday_1510_bj + 60)
    assert len(calls) == 1
    assert data['arsenal_catalog_update']['last_started_run_key'] == '2026-07-27'
    assert data['arsenal_catalog_update']['last_start_result']['submitted'] is True


def test_arsenal_catalog_update_accepts_each_calendar_day() -> None:
    calls: list[dict] = []
    target_utc_times = [
        datetime(2026, 7, 27, 7, 10, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 7, 28, 7, 10, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 7, 29, 7, 10, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 7, 30, 7, 10, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 7, 31, 7, 10, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 8, 1, 7, 10, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 8, 2, 7, 10, tzinfo=timezone.utc).timestamp(),
    ]
    with Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': f'run-{len(calls)}', 'started': True}):
        for target_time in target_utc_times:
            scheduler._process_arsenal_catalog_update({}, target_time)
    assert len(calls) == 7


def test_arsenal_catalog_update_catches_up_after_beijing_17_on_target_day() -> None:
    calls: list[dict] = []
    monday_18_bj = datetime(2026, 7, 27, 10, 0, tzinfo=timezone.utc).timestamp()
    data: dict = {}
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': 'run-catchup', 'task_id': 'task-catchup', 'started': True, 'submitted': True}))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'catalog_run_finalized', lambda run_id: run_id == 'run-catchup'))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'active_catalog_run_id', lambda: ''))
        scheduler._process_arsenal_catalog_update(data, monday_18_bj)
        scheduler._process_arsenal_catalog_update(data, monday_18_bj + 60)
    assert len(calls) == 1
    assert data['arsenal_catalog_update']['last_started_run_key'] == '2026-07-27'


def test_arsenal_catalog_update_failed_start_retries_without_marking_day_complete() -> None:
    calls: list[dict] = []
    monday_17_bj = datetime(2026, 7, 27, 9, 0, tzinfo=timezone.utc).timestamp()
    data: dict = {}

    def fake_start() -> dict:
        calls.append({})
        if len(calls) == 1:
            return {'started': False, 'submitted': False, 'reason': 'missing_credentials'}
        return {'run_id': 'run-retry', 'task_id': 'task-retry', 'started': True, 'submitted': True}

    with Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', fake_start):
        with contextlib.ExitStack() as stack:
            stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'catalog_run_finalized', lambda run_id: run_id == 'run-retry'))
            stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'active_catalog_run_id', lambda: ''))
            scheduler._process_arsenal_catalog_update(data, monday_17_bj)
            scheduler._process_arsenal_catalog_update(data, monday_17_bj + scheduler.ARSENAL_CATALOG_UPDATE_RETRY_SECONDS - 1)
            scheduler._process_arsenal_catalog_update(data, monday_17_bj + scheduler.ARSENAL_CATALOG_UPDATE_RETRY_SECONDS)

    assert len(calls) == 2
    state = data['arsenal_catalog_update']
    assert state['last_started_run_key'] == '2026-07-27'
    assert state['last_start_result']['started'] is True
    assert 'last_failure_result' not in state


def test_arsenal_catalog_update_incomplete_inactive_run_retries_without_success_marker() -> None:
    calls: list[dict] = []
    monday_17_bj = datetime(2026, 7, 27, 9, 0, tzinfo=timezone.utc).timestamp()
    data = {
        'arsenal_catalog_update': {
            'last_attempt_at': monday_17_bj,
            'last_attempt_run_key': '2026-07-27',
            'last_started_run_key': '2026-07-27',
            'last_start_result': {'run_id': 'run-stale', 'started': True, 'submitted': True},
        }
    }

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'catalog_run_finalized', lambda run_id: False))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'active_catalog_run_id', lambda: ''))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': 'run-retry', 'started': True, 'submitted': True}))
        scheduler._process_arsenal_catalog_update(data, monday_17_bj + scheduler.ARSENAL_CATALOG_UPDATE_RETRY_SECONDS - 1)
        scheduler._process_arsenal_catalog_update(data, monday_17_bj + scheduler.ARSENAL_CATALOG_UPDATE_RETRY_SECONDS)

    assert len(calls) == 1
    state = data['arsenal_catalog_update']
    assert state['last_incomplete_result']['run_id'] == 'run-stale'
    assert state['last_incomplete_result']['reason'] == 'catalog_run_not_finalized_and_not_active_retry_due'
    assert state['last_started_run_key'] == '2026-07-27'
    assert state['last_start_result']['run_id'] == 'run-retry'


def test_arsenal_catalog_update_adopts_same_day_success_instead_of_retrying_stale_run() -> None:
    calls: list[dict] = []
    monday_17_bj = datetime(2026, 7, 27, 9, 0, tzinfo=timezone.utc).timestamp()
    data = {
        'arsenal_catalog_update': {
            'last_attempt_at': monday_17_bj,
            'last_attempt_run_key': '2026-07-27',
            'last_started_run_key': '2026-07-27',
            'last_start_result': {'run_id': 'run-stale', 'started': True, 'submitted': True},
            'last_incomplete_result': {'run_id': 'run-stale'},
            'retry_needed': True,
        }
    }

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'successful_catalog_run_for_beijing_date', lambda date_key, **window: 'run-success' if date_key == '2026-07-27' and window == {'not_before_hour': 15, 'not_before_minute': 10} else ''))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': 'run-duplicate', 'started': True}))
        scheduler._process_arsenal_catalog_update(data, monday_17_bj + scheduler.ARSENAL_CATALOG_UPDATE_RETRY_SECONDS)

    assert calls == []
    state = data['arsenal_catalog_update']
    assert state['last_started_run_key'] == '2026-07-27'
    assert state['last_start_result'] == {
        'run_id': 'run-success',
        'started': True,
        'submitted': True,
        'reason': 'adopted_same_day_post_schedule_successful_run',
        'schedule_window_qualified': True,
    }
    assert 'last_incomplete_result' not in state
    assert 'retry_needed' not in state


def test_arsenal_catalog_update_adopts_same_day_success_after_stale_marker_was_cleared() -> None:
    calls: list[dict] = []
    monday_17_bj = datetime(2026, 7, 27, 9, 0, tzinfo=timezone.utc).timestamp()
    data = {
        'arsenal_catalog_update': {
            'last_attempt_at': monday_17_bj - scheduler.ARSENAL_CATALOG_UPDATE_RETRY_SECONDS,
            'last_attempt_run_key': '2026-07-27',
            'last_incomplete_result': {'run_id': 'run-stale'},
        }
    }

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'successful_catalog_run_for_beijing_date', lambda date_key, **window: 'run-success' if date_key == '2026-07-27' and window == {'not_before_hour': 15, 'not_before_minute': 10} else ''))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': 'run-duplicate', 'started': True}))
        scheduler._process_arsenal_catalog_update(data, monday_17_bj)

    assert calls == []
    state = data['arsenal_catalog_update']
    assert state['last_start_result']['run_id'] == 'run-success'
    assert state['last_started_run_key'] == '2026-07-27'
    assert 'last_incomplete_result' not in state


def test_arsenal_catalog_update_ignores_success_before_schedule_window() -> None:
    calls: list[dict] = []
    monday_16_bj = datetime(2026, 7, 27, 8, 0, tzinfo=timezone.utc).timestamp()
    data = {
        'arsenal_catalog_update': {
            'last_started_run_key': '2026-07-27',
            'last_start_result': {
                'run_id': 'arsenal-catalog-update-20260726T211000Z',
                'started': True,
                'submitted': True,
                'reason': 'adopted_same_day_successful_run',
            },
        }
    }

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'active_catalog_run_id', lambda: ''))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'catalog_run_finalized', lambda run_id: True))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'successful_catalog_run_for_beijing_date', lambda date_key, **window: ''))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {
            'run_id': 'arsenal-catalog-update-20260727T080000Z',
            'task_id': 'arsenal-catalog-update-20260727T080000Z',
            'started': True,
            'submitted': True,
        }))
        scheduler._process_arsenal_catalog_update(data, monday_16_bj)

    assert len(calls) == 1
    state = data['arsenal_catalog_update']
    assert state['last_ignored_pre_schedule_success'] == {
        'run_id': 'arsenal-catalog-update-20260726T211000Z',
        'reason': 'successful_run_began_before_schedule_window',
    }
    assert state['last_started_run_key'] == '2026-07-27'
    assert state['last_start_result']['run_id'] == 'arsenal-catalog-update-20260727T080000Z'


def test_arsenal_catalog_update_incomplete_active_run_blocks_duplicate_start() -> None:
    calls: list[dict] = []
    monday_17_bj = datetime(2026, 7, 27, 9, 0, tzinfo=timezone.utc).timestamp()
    data = {
        'arsenal_catalog_update': {
            'last_attempt_at': monday_17_bj,
            'last_attempt_run_key': '2026-07-27',
            'last_started_run_key': '2026-07-27',
            'last_start_result': {'run_id': 'run-active', 'started': True, 'submitted': True},
        }
    }

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'catalog_run_finalized', lambda run_id: False))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'active_catalog_run_id', lambda: 'run-active'))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': 'run-duplicate', 'started': True}))
        scheduler._process_arsenal_catalog_update(data, monday_17_bj + scheduler.ARSENAL_CATALOG_UPDATE_RETRY_SECONDS)

    assert calls == []
    assert data['arsenal_catalog_update']['last_started_run_key'] == '2026-07-27'
    assert 'last_incomplete_result' not in data['arsenal_catalog_update']


def test_arsenal_catalog_update_ignores_legacy_false_success_marker() -> None:
    calls: list[dict] = []
    monday_18_bj = datetime(2026, 7, 27, 10, 0, tzinfo=timezone.utc).timestamp()
    data = {
        'arsenal_catalog_update': {
            'last_started_run_key': '2026-07-27T17',
            'last_start_result': {'started': False, 'submitted': False, 'reason': 'missing_credentials'},
        }
    }
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': 'run-recovered', 'started': True}))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'catalog_run_finalized', lambda run_id: run_id == 'run-recovered'))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'active_catalog_run_id', lambda: ''))
        scheduler._process_arsenal_catalog_update(data, monday_18_bj)
    assert len(calls) == 1
    assert data['arsenal_catalog_update']['last_started_run_key'] == '2026-07-27'


def test_arsenal_catalog_update_does_not_run_before_beijing_1510() -> None:
    calls: list[dict] = []
    monday_before_1510_bj = datetime(2026, 7, 27, 7, 9, 59, tzinfo=timezone.utc).timestamp()
    with Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'started': True}):
        scheduler._process_arsenal_catalog_update({}, monday_before_1510_bj)
    assert calls == []


def test_arsenal_catalog_update_force_request_uses_canonical_scheduler_path() -> None:
    calls: list[dict] = []
    tuesday_15_bj = datetime(2026, 7, 28, 5, 0, tzinfo=timezone.utc).timestamp()
    data = {
        'arsenal_catalog_update': {
            'force_request_id': 'credential-validation-20260825',
            'force_requested_at': tuesday_15_bj,
        }
    }
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': 'run-forced', 'started': True}))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'catalog_run_finalized', lambda run_id: run_id == 'run-forced'))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'active_catalog_run_id', lambda: ''))
        scheduler._process_arsenal_catalog_update(data, tuesday_15_bj)
        scheduler._process_arsenal_catalog_update(data, tuesday_15_bj + 60)
    assert len(calls) == 1
    state = data['arsenal_catalog_update']
    assert state['last_started_run_key'] == 'force:credential-validation-20260825'
    assert 'force_request_id' not in state
    assert 'force_requested_at' not in state


def test_obsolete_user_followup_state_is_purged_without_submit() -> None:
    calls: list[dict] = []
    now = {'value': 10_000.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text(
            '{"followups":{"1072756612:534612161":{"group_id":"1072756612","user_id":"534612161","message_id":"m-old","current_text":"旧主动对话","scheduled_at":5000,"due_at":5180,"expires_at":8600}},"activity":{"1072756612:534612161":{"last_message_at":5000}},"groups":{"1072756612":{"next_topic_probe_at":1}}}',
            encoding='utf-8',
        )
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        stack.enter_context(Patch(scheduler, '_run_plugin_maintenance', lambda _name, _operation: {}))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()
        data = json.loads(state_path.read_text(encoding='utf-8'))

    assert 'followups_submitted' not in result
    assert calls == []
    assert 'followups' not in data
    assert 'activity' not in data
    assert 'groups' not in data
    assert 'group_user_followup' not in data


def test_group_tick_payload_exposes_selected_recent_context_image_refs() -> None:
    recent = _recent('1072756612')
    recent['entries'][0]['text'] = '图片:[media_ref=qq_image:9001:0]'
    recent['entries'][0]['source_facts'] = [{
        'type': 'qq_chat_image_path',
        'index': 0,
        'path': '/tmp/qqma-proactive-image.jpg',
        'name': 'qqma-proactive-image.jpg',
        'mimeType': 'image/jpeg',
        'image_context': 'group_context_memory',
        'source_message_id': '9001',
        'media_ref': 'qq_image:9001:0',
    }]

    payload = scheduler._topic_payload('1072756612', recent)
    assert 'source_facts' not in payload
    assert 'image_tool_required' not in payload
    assert 'image_content_review_scope' not in payload
    assert 'recent_image_tool_available' not in payload['group_proactive_topic']
    assert 'available_recent_images' not in payload['current_user_message']
    assert '/tmp/qqma-proactive-image.jpg' not in payload['current_user_message']

    from qqa_plugin_sdk import PluginServices
    from plugins.memory.plugin import MemoryPlugin
    packet = {
            'prompt_text': '【临时记忆】\n- source=group_recent_context: [图片 media_ref=qq_image:9001:0 source_message_id=9001]\n【稳定记忆】\n- 无\n【长期记忆】\n- 无',
            'l1_injected_message_ids': ['9001'],
            'l1_injected_message_refs': [{
                'message_id': '9001',
                'ts': '1970-01-01T02:44:40+00:00',
                'role': 'user',
                'user_id': '1001',
                'group_id': '1072756612',
                'text': '[图片 media_ref=qq_image:9001:0 source_message_id=9001]',
            }],
            'l1_image_source_facts': [{
                'type': 'qq_chat_image_path',
                'index': 0,
                'path': '/tmp/qqma-proactive-image.jpg',
                'source_message_id': '9001',
                'media_ref': 'qq_image:9001:0',
            }],
        }
    service = SimpleNamespace(assemble_tick_prompt=lambda **_kwargs: packet, mark_l1_prompt_injected=lambda **_kwargs: None)
    contribution = MemoryPlugin(services=PluginServices(memory=service)).qqma_prompt_contributions(payload)
    payload['plugin_prompt_fragments'] = [{**item, 'owner': 'memory', 'manifest_position': 0} for item in contribution['fragments']]
    payload['source_facts'] = contribution['source_facts']
    req = openclaw_persistent_backend._build_worker_request(
        payload, 45, 'agent:qqmanageragent:proactive-image-test', False, 'test', {'timeout_seconds': 45},
    )
    assert req['source_facts'][0]['path'] == '/tmp/qqma-proactive-image.jpg'
    assert req['image_input_mode'] == 'image_tool'
    assert req['image_tool_sources'][0]['media_ref'] == 'qq_image:9001:0'
    assert '/tmp/qqma-proactive-image.jpg' not in req['message']
    assert '图片:[media_ref=' not in req['message']
    assert '[图片 media_ref=qq_image:9001:0 source_message_id=9001]' in req['message']


def test_topic_delivery_policy_reaches_recorded_turn(monkeypatch) -> None:
    from qq_agent_service.app import plugin_dispatch

    monkeypatch.setattr(scheduler, '_PROMPT_FRAGMENT_COLLECTOR', None)
    payload = scheduler._topic_payload('10002', {'batch_id': 'batch1', 'batch_message_ids': ['123456']})
    recorded = []
    activations = []
    monkeypatch.setattr(openclaw_persistent_backend, '_cfg', lambda: {'worker_mode': 'server', 'worker_url': 'http://worker'})
    monkeypatch.setattr(openclaw_persistent_backend, '_run_server_worker', lambda *_args: {'ok': True, 'reply_suppressed': True, 'run_id': 'run1'})
    monkeypatch.setattr(openclaw_persistent_backend, '_pin_configured_group_session_model', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(openclaw_persistent_backend, 'record_turn', lambda **kwargs: recorded.append(kwargs))
    monkeypatch.setattr(openclaw_persistent_backend, 'ensure_bound_group_session_observed', lambda **_kwargs: None)
    monkeypatch.setattr(openclaw_persistent_backend, 'activate_route_polling', lambda **kwargs: activations.append(kwargs))
    monkeypatch.setattr(qqma_session_mirror, 'notify_route_polling_activated', lambda: None)
    monkeypatch.setattr(openclaw_persistent_backend, '_log', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(plugin_dispatch, 'emit_plugin_event', lambda *_args, **_kwargs: [])
    result = openclaw_persistent_backend.generate_reply_via_persistent_session(payload, 1)
    assert result['reply_suppressed'] is True
    assert len(recorded) == 1 and recorded[0]['reply_delivery']['final_reply_only'] is True
    assert qqma_session_mirror._turn_delivery_policy(recorded[0])['suppress_terminal_failure_notice'] is True
    assert qqma_session_mirror._turn_requires_final_reply_only(recorded[0])
    assert recorded[0]['reply_delivery']['freshness_ttl_seconds'] == 75
    assert activations[0]['timeout_ms'] == 75_000
    assert qqma_session_mirror._reply_freshness_ttl_ms(recorded[0]) == 75_000
    assert qqma_session_mirror._reply_freshness_ttl_ms({'task_type': 'group_proactive_topic'}) == 0


def test_tick_freshness_start_is_plugin_owned(monkeypatch) -> None:
    monkeypatch.setattr(scheduler, '_now', lambda: 1785662937.546)
    monkeypatch.setattr(scheduler, '_PROMPT_FRAGMENT_COLLECTOR', None)
    payload = scheduler._topic_payload('10002', {})
    start = payload['reply_delivery']['freshness_started_at_ms']
    assert start == 1_785_662_937_546
    assert payload['message_id'] == f'proactive-topic-10002-{start}'
    assert qqma_session_mirror._turn_submitted_at_ms({'reply_delivery': payload['reply_delivery'], 'submitted_at_ms': start + 9000}) == start
    assert qqma_session_mirror._turn_submitted_at_ms({'task_type': 'group_proactive_topic', 'inbound_message_id': payload['message_id'], 'submitted_at_ms': start + 9000}) == start + 9000
    batch = scheduler._topic_payload('10002', {'batch_id': 'sealed-batch'})
    assert 'freshness_started_at_ms' not in batch['reply_delivery']


def test_topic_payload_uses_stable_sealed_batch_random_gate() -> None:
    active_recent = _recent('1072756612')
    active_recent['batch_id'] = 'qqma-g10-1072756612-test-2'
    active_recent['batch_message_ids'] = ['9001', '9002']
    active = scheduler._topic_payload('1072756612', active_recent)
    active_again = scheduler._topic_payload('1072756612', active_recent)
    assert active['reply_delivery']['final_reply_only'] is True
    assert active['reply_delivery']['quote_from_metadata_message_id'] is True
    assert active['reply_delivery']['quote_metadata_with_at'] is True
    assert not openclaw_persistent_backend._requires_final_reply_only({'task_type': 'group_proactive_topic'})
    assert openclaw_persistent_backend._requires_final_reply_only({'source_facts': [{'type': 'qq_chat_image_path', 'path': '/tmp/image.jpg'}]})
    assert not qqma_session_mirror._turn_requires_final_reply_only({'task_type': 'group_proactive_topic'})
    assert qqma_session_mirror._turn_requires_final_reply_only({'reply_delivery': active['reply_delivery']})

    active_topic = active['group_proactive_topic']
    assert active['reply_delivery']['_air_delivery_policy']['suppress_terminal_failure_notice'] is True
    assert active_topic['decision_mode'] == 'sealed_batch_pseudorandom_topic_gate'
    assert 0.5 < active_topic['topic_reply_roll'] <= 1.0
    assert active_topic['topic_reply_mode'] == 'active_topic_reply'
    assert active_topic['topic_reply_modality_owner'] == 'independent_reply_strategy'
    assert active_topic['topic_reply_roll'] == active_again['group_proactive_topic']['topic_reply_roll']
    assert '必须选择话题动作并实际回复' in active['current_user_message']
    assert '遵循独立的【本轮回复策略】通用回复方式随机数' in active['current_user_message']
    assert '主动话题回复优先调用 Alyx 语音技能' not in active['current_user_message']
    assert '优先静默只观察群动态' not in active['current_user_message']
    assert 'action_weights' not in active_topic

    observe_recent = _recent('1072756612')
    observe_recent['batch_id'] = 'qqma-g10-1072756612-test-0'
    observe_recent['batch_message_ids'] = ['9001', '9002']
    observe = scheduler._topic_payload('1072756612', observe_recent)
    observe_topic = observe['group_proactive_topic']
    assert observe['reply_delivery']['_air_delivery_policy']['suppress_terminal_failure_notice'] is True

    assert 0.0 <= observe_topic['topic_reply_roll'] <= 0.5
    assert observe_topic['topic_reply_mode'] == 'observe'
    assert '观察群动态，不因随机机制主动发起或接续话题' in observe['current_user_message']
    assert '否则 reply 必须精确写 NO_REPLY' in observe['current_user_message']


def test_tick_prompt_contract_is_plugin_owned_through_actual_topic_payload() -> None:
    from qqa_plugin_sdk import PluginContext
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
    from qq_agent_service.app.plugin_dispatch import collect_qqma_prompt_fragments
    instance = InteractionTriggerPlugin()
    class Runtime:
        def qqma_prompt_contributors(self):
            return [{'plugin': 'interaction_trigger', 'operation': 'interaction_trigger.qqma_prompt_fragments.v1', 'enabled': True, 'manifest_position': 0}]
        def dispatch_named_legacy(self, name, content, context):
            assert name == 'interaction_trigger'
            return instance.on_message(PluginContext.from_legacy(content, context)).to_legacy()
    recent = _recent('1072756612')
    recent['batch_id'] = 'qqma-g10-1072756612-test-2'
    recent['batch_message_ids'] = ['9001', '9002']
    with Patch(scheduler, '_PROMPT_FRAGMENT_COLLECTOR', lambda payload: collect_qqma_prompt_fragments(payload, runtime=Runtime())):
        payload = scheduler._topic_payload('1072756612', recent)
    fragments = payload['plugin_prompt_fragments']
    assert [(f['owner'], f['slot']) for f in fragments] == [('interaction_trigger', 'tick_contract'), ('interaction_trigger', 'reply_strategy')]
    rendered = openclaw_persistent_backend._message_text_for_payload(payload)
    assert rendered.count('【QQA主动协作任务】') == 1
    assert [b['block_id'] for b in payload['_prompt_plan']['blocks']].count('plugin:reply_strategy') == 1
    assert rendered.index('【QQA主动协作任务】') < rendered.index('【本轮回复策略】') < rendered.index('【当前任务消息】')


def test_weekly_user_asset_tax_runs_once_per_week_without_model_submit() -> None:
    calls: list[str] = []

    class FakeEconomy:
        def __init__(self) -> None:
            self.last_week_id = ''

        @staticmethod
        def current_user_asset_tax_week_id():
            return '2026-W28'

        @staticmethod
        def settle_weekly_user_asset_tax(week_id):
            calls.append(week_id)
            return {'ok': True, 'week_id': week_id, 'taxed_count': 2, 'skipped_count': 0, 'total_tax': 15}

        def run_weekly_user_asset_tax(self):
            week_id = self.current_user_asset_tax_week_id()
            if self.last_week_id == week_id:
                return {'ok': True, 'week_id': week_id, 'skipped': True}
            result = self.settle_weekly_user_asset_tax(week_id)
            if result.get('ok'):
                self.last_week_id = week_id
            return result

    fake_economy = FakeEconomy()
    with Patch(scheduler, '_ECONOMY_SERVICE', fake_economy):
        first = scheduler._run_plugin_maintenance(
            'economy.weekly_user_asset_tax.v1', scheduler._economy_service().run_weekly_user_asset_tax
        )
        second = scheduler._run_plugin_maintenance(
            'economy.weekly_user_asset_tax.v1', scheduler._economy_service().run_weekly_user_asset_tax
        )

    assert calls == ['2026-W28']
    assert first['total_tax'] == 15
    assert second['skipped'] is True


def test_mirror_ignores_reply_delivery_mentions_without_json_user() -> None:
    mention_ids = qqma_session_mirror._mention_user_ids(
        {'id': 'out1'},
        {'group_id': '1072756612'},
        {},
        {'speaker_user_id': 'speaker-should-not-win', 'reply_delivery': {'mention_user_ids': ['534612161'], 'mention_sender': True}},
    )
    assert mention_ids == []

    metadata_ids = qqma_session_mirror._mention_user_ids(
        {'id': 'out2'},
        {'group_id': '1072756612'},
        {'user_id': '10002'},
        {'speaker_user_id': '', 'reply_delivery': {'mention_from_metadata_user_id': True}},
    )
    assert metadata_ids == ['10002']


def test_mirror_accepts_only_allowed_proactive_poke_candidate() -> None:
    turn = {'task_type': 'group_proactive_topic', 'reply_delivery': {'allow_poke': True, 'poke_user_ids': ['1001', '1002']}}
    from plugins.interaction_trigger.plugin import _proactive_poke_decision
    ok = _proactive_poke_decision('POKE', {'user_id': '1002'}, turn)
    assert ok['requested'] is True
    assert ok['user_id'] == '1002'
    invalid = _proactive_poke_decision('POKE', {'user_id': '9999'}, turn)
    assert invalid['requested'] is True
    assert invalid['user_id'] == ''
    assert invalid['reason'] == 'user_id_not_in_poke_candidates'
    text_reply = _proactive_poke_decision('接一下刚才的话题', {'user_id': '1002'}, turn)
    assert text_reply['requested'] is False


def test_preferred_poke_user_weights_latest_speaker() -> None:
    captured: dict[str, list] = {}

    def fake_choices(candidates, weights=None, k=1):
        captured['candidates'] = list(candidates)
        captured['weights'] = list(weights or [])
        captured['k'] = [k]
        return ['1002']

    with Patch(scheduler.random, 'choices', fake_choices):
        preferred = scheduler._preferred_poke_user_id(['1001', '1002'], '1002')

    assert preferred == '1002'
    assert captured['candidates'] == ['1001', '1002']
    assert captured['weights'] == [1, 4]
    assert captured['k'] == [1]


def test_memory_build_evidence_normalizer_preserves_short_numeric_ids() -> None:
    normalized = normalize_model_reply_with_metadata({
        'reply': '知道了',
        'memory_build_evidence': {
            'subject_user_id': '343282863',
            'group_id': '1072756612',
            'evidence_message_ids': ['1999397264', 'qqa-in-bad'],
            'confidence': 0.91,
            'reason': '用户表达了稳定偏好',
        },
    })
    evidence = normalized['metadata']['memory_build_evidence']
    assert evidence['subject_user_id'] == '343282863'
    assert evidence['group_id'] == '1072756612'
    assert evidence['evidence_message_ids'] == ['1999397264', 'qqa-in-bad']
    assert evidence['confidence'] == 0.91


def test_private_direct_memory_build_contract_and_enqueue() -> None:
    payload = {
        'message_id': '1825072663',
        'current_speaker': {'user_id': '534612161', 'group_id': ''},
        'group': {'group_id': ''},
        'reply_delivery': {'direct_bot_mention': False},
    }
    from plugins.memory.plugin import MemoryPlugin
    lines = MemoryPlugin._memory_build_lines(payload, payload['current_speaker'])
    text = '\n'.join(lines)
    assert text.count('【记忆构建】') == 1
    assert 'memory_build_evidence' in text and '534612161' in text and '1825072663' in text

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        ret = scheduler.evaluate_memory_build_trigger(
            {
                'source_kind': 'model_final',
                'subtype': 'private_direct_reply',
                'evidence': {'subject_user_id': '534612161', 'group_id': '', 'evidence_message_ids': ['1825072663'], 'confidence': 0.9},
                'reply_text': '收到',
                'route_scene': 'private',
            },
            now=1000.0,
        )
        state = json.loads(state_path.read_text(encoding='utf-8'))
    assert ret['enqueued'] == 1
    assert ':534612161' in state['memory_build']['queue']
    queued = state['memory_build']['queue'][':534612161']
    assert queued['source_kind'] == 'model_final'
    assert queued['subtype'] == 'private_direct_reply'


def test_proactive_tick_memory_build_contract_and_enqueue_are_disabled() -> None:
    payload = {
        'task_type': 'group_proactive_topic',
        'group': {'group_id': '111840729'},
        'group_proactive_topic': {'poke_candidates': ['1535228564']},
    }
    from plugins.memory.plugin import MemoryPlugin
    assert MemoryPlugin._memory_build_lines(payload, {}) == []

    evidence = {'candidate_user_id': '1535228564', 'group_id': '111840729', 'evidence_message_ids': ['1105581681'], 'confidence': 0.99}
    ret = scheduler.evaluate_memory_build_trigger(
        {
            'source_kind': 'model_final',
            'subtype': 'tick_candidate',
            'evidence': evidence,
            'reply_text': '接一下话题',
            'task_type': 'group_proactive_topic',
            'route_scene': 'group',
            'group_id': '111840729',
        },
        now=1000.0,
    )
    assert ret['enqueued'] == 0 and ret['reason'] == 'invalid_subtype'

    calls: list[dict] = []
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler, 'evaluate_memory_build_trigger', lambda signal: calls.append(signal) or {'enqueued': 1}))
        openclaw_persistent_backend._enqueue_memory_build_from_metadata(
            {'memory_build_evidence': evidence},
            {'task_type': 'group_proactive_topic', 'group': {'group_id': '111840729'}},
            reply_text='接一下话题',
        )
        qqma_session_mirror._enqueue_memory_build_from_output(
            {'memory_build_evidence': evidence},
            {'scene': 'group', 'group_id': '111840729'},
            {'task_type': 'group_proactive_topic'},
            reply_text='接一下话题',
            output_is_interim=False,
        )
    assert calls == []


def test_memory_build_framework_publishes_model_final_event() -> None:
    from qq_agent_service.app import plugin_dispatch

    calls: list[tuple[str, dict]] = []
    original_backend_emit = plugin_dispatch.emit_plugin_event
    original_mirror_emit = qqma_session_mirror.emit_plugin_event

    def emit(event_type: str, payload: dict) -> list:
        calls.append((event_type, payload))
        return []

    evidence = {
        'subject_user_id': '534612161',
        'group_id': '',
        'evidence_message_ids': ['1825072663'],
        'confidence': 0.9,
    }
    plugin_dispatch.emit_plugin_event = emit
    qqma_session_mirror.emit_plugin_event = emit
    try:
        openclaw_persistent_backend._enqueue_memory_build_from_metadata(
            {'memory_build_evidence': evidence},
            {'current_speaker': {'user_id': '534612161', 'group_id': ''}, 'group': {'group_id': ''}},
            reply_text='收到',
        )
        qqma_session_mirror._enqueue_memory_build_from_output(
            {'memory_build_evidence': evidence},
            {'route_key': 'r1', 'scene': 'private', 'group_id': '', 'user_id': '534612161'},
            {}, reply_text='收到', output_is_interim=False,
        )
        assert [item[0] for item in calls] == [
            'air.model_final.v1',
            'air.model_final.v1',
        ]
        assert all(item[1]['metadata']['memory_build_evidence'] == evidence for item in calls)
        assert calls[0][1]['origin'] == 'persistent_backend'
        assert calls[1][1]['origin'] == 'session_mirror'

        calls.clear()
        qqma_session_mirror.emit_plugin_event = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('event unavailable'))
        qqma_session_mirror._enqueue_memory_build_from_output(
            {'memory_build_evidence': evidence},
            {'route_key': 'r1', 'scene': 'private', 'group_id': '', 'user_id': '534612161'},
            {}, reply_text='收到', output_is_interim=False,
        )
        assert calls == []
    finally:
        plugin_dispatch.emit_plugin_event = original_backend_emit
        qqma_session_mirror.emit_plugin_event = original_mirror_emit


def test_l1_recent_enqueue_is_generic_and_not_topic_keyword_bound() -> None:
    ctx = {
        'entries': [
            {'role': 'user', 'user_id': '534612161', 'message_id': '1631356133', 'text': '今天 L1 recent 包还是没进候选池'},
            {'role': 'assistant', 'user_id': '2267236706', 'message_id': '1631356134', 'text': '我看一下触发链路。'},
            {'role': 'user', 'user_id': '1677023143', 'message_id': '901982512', 'text': '通用 recent 到 L2 候选应该不靠主题关键词'},
        ],
    }
    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', lambda: SimpleNamespace(get_group_recent_context=lambda **_kwargs: ctx)))
        ret = scheduler.evaluate_memory_build_trigger(
            {
                'source_kind': 'recent_observation',
                'subtype': 'ingress_recent',
                'route_scene': 'group',
                'source_scope': 'group_recent_context',
                'group_id': '1138387946',
                'user_id': '1677023143',
                'message_id': '896368229',
                'text': '这条新消息应该触发 L2 candidate 写入评估',
            },
            now=1000.0,
        )
        state = json.loads(state_path.read_text(encoding='utf-8'))
    assert ret['enqueued'] == 0
    assert ret['skipped'] is True
    assert 'memory_build' not in state


def test_inbound_activity_enqueues_l1_candidate_every_five_group_messages() -> None:
    ctx = {
        'entries': [
            {'role': 'user', 'user_id': '534612161', 'message_id': '1631356131', 'text': '第一条旧稳定偏好'},
            {'role': 'user', 'user_id': '534612161', 'message_id': '1631356132', 'text': '第二条旧稳定偏好'},
            {'role': 'user', 'user_id': '534612161', 'message_id': '1631356133', 'text': '第三条稳定偏好'},
            {'role': 'user', 'user_id': '1677023143', 'message_id': '901982512', 'text': '第四条稳定偏好'},
            {'role': 'assistant', 'user_id': '2267236706', 'message_id': '901982513', 'text': '收到'},
        ],
    }
    now = {'value': 1000.0}
    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', lambda: SimpleNamespace(get_group_recent_context=lambda **_kwargs: ctx)))
        for offset in range(4):
            scheduler.record_inbound_activity(
                route_scene='group',
                group_id='1138387946',
                user_id='1677023143',
                message_id=str(896368220 + offset),
                text=f'还不到触发阈值 {offset}',
            )
            now['value'] += 1
        state_before = json.loads(state_path.read_text(encoding='utf-8'))
        scheduler.record_inbound_activity(
            route_scene='group',
            group_id='1138387946',
            user_id='1677023143',
            message_id='896368229',
            text='第五条入站消息应该触发 L2 candidate 写入评估',
        )
        state_after = json.loads(state_path.read_text(encoding='utf-8'))

    assert 'memory_build' not in state_before
    assert 'memory_build' not in state_after


def test_qqbot_opaque_message_ids_trigger_recent_memory_build() -> None:
    native_ids = [f'ROBOT1.0_memory-build-{index}' for index in range(5)]
    ctx = {
        'entries': [
            {
                'role': 'user',
                'user_id': '1677023143',
                'message_id': prompt_message_id(native_id),
                'text': f'QQBot recent 稳定事实 {index}',
            }
            for index, native_id in enumerate(native_ids)
        ],
    }
    now = {'value': 1000.0}
    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', lambda: SimpleNamespace(get_group_recent_context=lambda **_kwargs: ctx)))
        for native_id in native_ids:
            scheduler.record_inbound_activity(
                route_scene='group',
                group_id='1138387946',
                user_id='1677023143',
                message_id=native_id,
                text='QQBot recent 稳定事实',
            )
            now['value'] += 1
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert 'memory_build' not in state


def test_l2_source_stream_reads_explicit_group_and_user_recent_context() -> None:
    from plugins.memory import build_l2_memory as l2_builder

    group_mid = prompt_message_id('ROBOT1.0_group-source')
    private_mid = prompt_message_id('ROBOT1.0_private-source')
    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        stack.enter_context(Patch(l2_builder, 'get_qqmanager_memory_root', lambda: Path(td)))
        stack.enter_context(Patch(l2_builder, 'get_group_recent_context', lambda gid, limit=80: {
            'entries': [{'ts': _iso(900.0), 'role': 'user', 'user_id': '1001', 'group_id': gid, 'message_id': group_mid, 'text': '群内稳定事实'}],
        }))
        stack.enter_context(Patch(l2_builder, 'get_user_recent_context', lambda uid, limit=80: {
            'entries': [{'ts': _iso(901.0), 'role': 'user', 'user_id': uid, 'scope': 'private', 'group_id': '', 'message_id': private_mid, 'text': '私聊稳定事实'}],
        }))
        group_turns = list(l2_builder._iter_source_turns(
            user_id=None,
            group_id='1072756612',
            max_source_files=1,
            include_group_recent=True,
            source_message_ids={group_mid},
        ))
        private_turns = list(l2_builder._iter_source_turns(
            user_id='1001',
            group_id='private',
            max_source_files=1,
            include_user_recent=True,
            source_message_ids={private_mid},
        ))

    assert [(row.source_type, row.message_id) for row in group_turns] == [('group_recent_context', group_mid.replace(':', ''))]
    assert [(row.source_type, row.message_id) for row in private_turns] == [('user_recent_context', private_mid.replace(':', ''))]


def test_l1_recent_candidate_keeps_latest_five_evidence_messages() -> None:
    ctx = {
        'entries': [
            {'role': 'user', 'user_id': '1001', 'message_id': str(7000 + idx), 'text': f'稳定偏好 {idx}'}
            for idx in range(6)
        ],
    }
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', lambda: SimpleNamespace(get_group_recent_context=lambda **_kwargs: ctx)))
        items = scheduler._l1_recent_memory_build_candidate(
            group_id='1138387946',
            user_id='1001',
            message_id='7005',
            text='稳定偏好 5',
        )
    assert len(items) == 1
    assert items[0]['evidence_message_ids'] == ['7001', '7002', '7003', '7004', '7005']


def test_recent_memory_build_skips_when_memory_plugin_disabled() -> None:
    from qqa_plugin_sdk import PluginServices

    services = PluginServices(service_lookup=lambda _name: None)
    with Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', services.memory_service), Patch(scheduler, 'audit', lambda *_args, **_kwargs: None):
        assert scheduler._l1_recent_memory_build_candidate(
            group_id='1138387946', user_id='1001', message_id='7005', text='需要记住的内容',
        ) == []
        assert scheduler._l1_private_recent_memory_build_candidate(
            user_id='1001', message_id='7005', text='需要记住的内容',
        ) == []


def test_proactive_plugin_does_not_enqueue_when_memory_disabled() -> None:
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
    from qqa_plugin_sdk import PluginServices

    plugin = InteractionTriggerPlugin(services=PluginServices(service_lookup=lambda _name: None))
    with Patch(scheduler, 'evaluate_memory_build_trigger', lambda _payload: (_ for _ in ()).throw(AssertionError('must not enqueue'))):
        result = plugin.evaluate_memory_build_trigger({'source_kind': 'model_final'})
    assert result == {'enqueued': 0, 'skipped': True, 'reason': 'memory_plugin_disabled'}


def test_memory_builds_do_not_bypass_disabled_memory_plugin() -> None:
    from qqa_plugin_sdk import PluginServices
    from plugins.memory import build_l2_memory as l2_builder

    services = PluginServices(service_lookup=lambda _name: None)
    calls = []
    with Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', services.memory_service), Patch(l2_builder, 'build_l2_memory', lambda **kwargs: calls.append(kwargs)):
        for build in (
            lambda: scheduler._run_group_batch_l2({'group_id': 'g1', 'message_ids': ['1'], 'messages': []}),
            lambda: scheduler._run_triggered_memory_build({'subject_user_id': '1001', 'group_id': 'g1'}),
        ):
            try:
                build()
            except RuntimeError:
                pass
            else:
                raise AssertionError('disabled memory must make the build unavailable')
    assert calls == []


def test_proactive_setup_uses_enabled_memory_service(monkeypatch) -> None:
    from plugins.memory import group_recent_context
    from plugins.memory.service import MemoryPluginService
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
    from qqa_plugin_sdk import PluginServices

    service = MemoryPluginService()
    monkeypatch.setattr(group_recent_context, 'get_group_recent_context', lambda group_id, *, limit: {
        'entries': [{'role': 'user', 'user_id': '1001', 'message_id': '7005', 'text': '要保留的内容'}],
    })
    for name in (
        '_MEMORY_SERVICE_PROVIDER', '_PROMPT_FRAGMENT_COLLECTOR', '_ARSENAL_CATALOG_SERVICE',
        '_ARSENAL_RECHARGE_SERVICE', '_ECONOMY_SERVICE', '_FARM_SERVICE', '_POCKET_PALOU_SERVICE',
        '_DAILY_WELFARE_SERVICE', '_MODERATION_SERVICE', '_POCKET_PALOU_LEGENDARY_ANNOUNCEMENTS_ENABLED',
    ):
        monkeypatch.setattr(scheduler, name, getattr(scheduler, name))
    dependencies = object()
    services = PluginServices(framework=SimpleNamespace(self_user_ids=lambda: {'2267236706'}), service_lookup=lambda name: service if name == 'memory' else dependencies)
    InteractionTriggerPlugin(services=services).setup(services)
    candidate = scheduler._l1_recent_memory_build_candidate(
        group_id='1138387946', user_id='1001', message_id='7005', text='要保留的内容',
    )
    assert candidate and candidate[0]['evidence_message_ids'] == ['7005']


def test_private_inbound_activity_enqueues_private_l1_candidate_every_five_messages() -> None:
    now = {'value': 1000.0}
    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', lambda: SimpleNamespace(get_user_recent_context=lambda *, user_id, limit: _user_recent(user_id, now=now['value']))))
        for offset in range(5):
            scheduler.record_inbound_activity(
                route_scene='private',
                group_id='',
                user_id='534612161',
                message_id=str(81010 + offset),
                text=f'私聊入站消息 {offset}',
            )
            now['value'] += 1
        state = json.loads(state_path.read_text(encoding='utf-8'))

    queued = state['memory_build']['queue'][':534612161']
    assert queued['source_kind'] == 'recent_observation'
    assert queued['subtype'] == 'l1_private_recent_candidate'
    assert queued['source_scope'] == 'user_recent_context'
    assert queued['route_scene'] == 'private'
    assert queued['evidence_message_ids'] == ['81001', '81003', '81014']


def test_memory_prompt_default_l3_auto_recalls_when_payload_has_no_recalled_l3() -> None:
    captured: dict[str, object] = {}

    def fake_assemble(**kwargs):
        captured.update(kwargs)
        return {'prompt_text': '【临时记忆】\n- 无\n【稳定记忆】\n- 无\n【长期记忆】\n- z', 'front_prompt': {'owner': 'assemble_front_prompt'}}

    payload = {
        'current_speaker': {'user_id': '534612161', 'group_id': ''},
        'group': {'group_id': ''},
    }
    from qqa_plugin_sdk import PluginServices
    from plugins.memory.plugin import MemoryPlugin
    service = SimpleNamespace(assemble_front_prompt=lambda **kwargs: fake_assemble(**kwargs))
    payload['current_text'] = '我现在这条消息你能看到什么记忆'
    result = MemoryPlugin(services=PluginServices(memory=service)).qqma_prompt_contributions(payload)
    lines = [line for fragment in result['fragments'] for line in fragment['lines']]

    assert captured['user_id'] == '534612161'
    assert captured['group_id'] == ''
    assert captured['recalled_l3'] is None
    assert '【证据】' not in lines
    assert lines.count('【临时记忆】') == 1
    assert lines.count('【稳定记忆】') == 1
    assert lines.count('【长期记忆】') == 1


def test_memory_build_enqueue_is_event_driven_and_drains_one_item() -> None:
    now = {'value': 10_000.0}
    builds: list[dict] = []

    def fake_build(item):
        builds.append(item)
        return {
            'ok': True,
            'l2_inserted': 1,
            'l2': {'touched_subject_user_ids': ['1001'], 'touched_group_ids': ['1072756612']},
            'l3': {'skipped': True, 'reason': 'phase13_l3_pending_async'},
        }

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_run_plugin_maintenance', lambda _name, _operation: {}))
        stack.enter_context(Patch(scheduler, '_run_triggered_memory_build', fake_build))
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', _test_memory_maintenance_service))
        _patch_noop_non_topic_ticks(stack)

        idle = scheduler.run_once()
        state_after_idle = json.loads(state_path.read_text(encoding='utf-8'))
        low = scheduler.evaluate_memory_build_trigger(
            {
                'source_kind': 'model_final',
                'subtype': 'active_mention_reply',
                'evidence': {'subject_user_id': '1001', 'group_id': '1072756612', 'evidence_message_ids': ['9001'], 'confidence': 0.5},
                'reply_text': '收到',
                'route_scene': 'group',
            },
            now=now['value'],
        )
        high = scheduler.evaluate_memory_build_trigger(
            {
                'source_kind': 'model_final',
                'subtype': 'active_mention_reply',
                'evidence': {'subject_user_id': '1001', 'group_id': '1072756612', 'evidence_message_ids': ['9001'], 'confidence': 0.9},
                'reply_text': '收到',
                'route_scene': 'group',
            },
            now=now['value'],
        )
        drained = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert idle['memory_build']['reason'] == 'inactive_empty_queue'
    assert 'memory_build' not in state_after_idle
    assert low['enqueued'] == 0
    assert high['enqueued'] == 0
    assert builds == []
    assert 'memory_build' not in state


def test_memory_build_drain_persists_zero_write_audit_history() -> None:
    now = {'value': 10_000.0}

    def fake_build(item):
        return {
            'ok': True,
            'l2_inserted': 0,
            'l2': {
                'items_written': 0,
                'quality_gate_seen': 2,
                'quality_gate_accepted': 0,
                'quality_gate_rejected': 2,
                'quality_gate_reject_reasons': {'short_lived': 1, 'missing_stable_fact': 1},
                'llm_memories_seen': 2,
                'llm_memories_accepted': 0,
                'llm_memories_rejected': 0,
            },
            'l3': {'skipped': True, 'reason': 'phase13_l3_pending_async'},
        }

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text(
            json.dumps({
                'memory_build': {
                    'queue': {
                        ':534612161': {
                            'subject_user_id': '534612161',
                            'group_id': '',
                            'source_kind': 'recent_observation',
                            'subtype': 'l1_private_recent_candidate',
                            'source_scope': 'user_recent_context',
                            'route_scene': 'private',
                            'evidence_message_ids': ['1804314533', '62580747'],
                            'confidence': 0.9,
                            'first_enqueued_at': now['value'] - 1,
                            'last_enqueued_at': now['value'] - 1,
                            'attempts': 0,
                        },
                    },
                    'wake_until_at': now['value'] + 300,
                    'next_drain_at': now['value'],
                    'wake_processed_count': 0,
                },
            }),
            encoding='utf-8',
        )
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_run_plugin_maintenance', lambda _name, _operation: {}))
        stack.enter_context(Patch(scheduler, '_run_triggered_memory_build', fake_build))
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', _test_memory_maintenance_service))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    entry = state['memory_build']['history'][-1]
    assert result['memory_build']['processed'] is True
    assert result['memory_build']['l2_inserted'] == 0
    assert entry['subtype'] == 'l1_private_recent_candidate'
    assert entry['route_scene'] == 'private'
    assert entry['subject_user_id'] == '534612161'
    assert entry['evidence_message_ids'] == ['1804314533', '62580747']
    assert entry['quality_gate_seen'] == 2
    assert entry['quality_gate_rejected'] == 2
    assert entry['quality_gate_reject_reasons'] == {'short_lived': 1, 'missing_stable_fact': 1}
    assert state['memory_build']['queue'] == {}
    assert 'l3_pending' not in state['memory_build']


def test_memory_build_keeps_queue_when_l3_pending_registration_fails() -> None:
    now = 10_000.0
    data = {'memory_build': {
        'queue': {'g1:1001': {'subject_user_id': '1001', 'group_id': 'g1', 'attempts': 0}},
        'wake_until_at': now + 300, 'next_drain_at': now, 'wake_processed_count': 0,
    }}

    def fail_mark(*_args, **_kwargs):
        raise RuntimeError('pending registration failed')

    with Patch(scheduler, '_run_triggered_memory_build', lambda _item: {'ok': True, 'l2_inserted': 1}), \
         Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', lambda: SimpleNamespace(mark_l3_pending=fail_mark)), \
         Patch(scheduler, 'audit', lambda *_args, **_kwargs: None):
        updated, result = scheduler._process_memory_build_drain(data, now)
    assert result['processed'] is False
    assert 'g1:1001' in updated['memory_build']['queue']
    assert updated['memory_build']['queue']['g1:1001']['backoff_until_at'] > now


def test_memory_plugin_owns_l3_pending_and_excludes_bot_identity() -> None:
    from plugins.memory.service import MemoryPluginService

    state = {}
    MemoryPluginService().mark_l3_pending(
        state,
        item={'subject_user_id': '1001', 'group_id': '1072756612'},
        result={'l2_inserted': 2, 'l2': {
            'touched_subject_user_ids': ['2267236706', '1001', '1001'],
            'touched_group_ids': ['1072756612'],
        }},
        now=1000,
        excluded_user_ids={'2267236706'},
    )
    assert state['l3_pending']['user_ids'] == ['1001']
    assert state['l3_pending']['group_ids'] == ['1072756612']
    assert state['l3_pending']['pending_l2_items'] == 2
    assert state['l3_pending']['next_due_at'] == 1000 + L3_BUILD_PENDING_MAX_DELAY_SECONDS


def test_memory_service_l3_drain_skips_without_profile_backlog() -> None:
    from plugins.memory.service import MemoryPluginService
    from plugins.memory import build_l2_memory as l2_builder

    with Patch(l2_builder, 'l3_consumer_backlog', lambda: {'pending': []}):
        data, result = MemoryPluginService().process_l3_drain({'memory_build': {}}, 1000, excluded_user_ids=set())
    assert data == {'memory_build': {}}
    assert result == {'skipped': True, 'reason': 'no_l3_pending'}


def test_memory_service_owns_l2_lifecycle_and_due_window() -> None:
    from plugins.memory.service import MemoryPluginService, L2_LIFECYCLE_MAINTENANCE_INTERVAL_SECONDS
    from plugins.memory import build_l2_memory as l2_builder
    from plugins.memory import build_l3_user_profile as l3_builder

    calls = []
    data = {'memory_build': {'l2_lifecycle': {'last_run_at': 1000}}}
    service = MemoryPluginService(identity_provider=lambda: {'999999999'})
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(l2_builder, 'run_l2_dream_maintenance', lambda **kwargs: calls.append('l2') or {'ok': True}))
        stack.enter_context(Patch(l3_builder, 'retire_l3_profile_items_without_active_evidence', lambda: calls.append('profiles') or {'ok': True}))
        stack.enter_context(Patch(l3_builder, 'refresh_l3_kg_from_l2', lambda **kwargs: calls.append(('kg', kwargs)) or {'ok': True}))
        data, early = service.process_l2_lifecycle(data, 1001)
        assert early['reason'] == 'l2_lifecycle_not_due'
        assert calls == []
        due_at = 1000 + L2_LIFECYCLE_MAINTENANCE_INTERVAL_SECONDS
        data, result = service.process_l2_lifecycle(data, due_at)
    assert calls[:2] == ['l2', 'profiles']
    assert calls[2][1] == {'max_items': 1, 'only_pending': True, 'mark_processed': True, 'mode': 'deterministic_debug'}
    assert result == {'l2': {'ok': True}, 'profiles': {'ok': True}, 'kg': {'ok': True}}
    assert data['memory_build']['l2_lifecycle']['last_run_at'] == due_at


def test_memory_service_reliability_due_windows_and_failure_retry() -> None:
    import plugins.memory.service as memory_service
    from plugins.memory import reliability_controls

    calls = []
    service = memory_service.MemoryPluginService(identity_provider=lambda: {'999999999'})
    data = {}
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(memory_service, 'audit', lambda *_args, **_kwargs: None))
        stack.enter_context(Patch(reliability_controls, 'collect_daily_audit', lambda *, now, excluded_user_ids: calls.append(now) or {'run_id': 'daily'}))
        stack.enter_context(Patch(reliability_controls, 'run_weekly_quality_dry_run', lambda *, now, excluded_user_ids: {'run_id': 'weekly'}))
        stack.enter_context(Patch(reliability_controls, 'run_monthly_shadow_recovery', lambda *, now: {'run_id': 'monthly'}))
        data, first = service.process_reliability(data, 1000)
        assert first['daily']['run_id'] == 'daily'
        assert first['weekly_quality_dry_run']['reason'] == 'initialized_waiting_for_due'
        data, early = service.process_reliability(data, 1001)
        assert early['daily']['reason'] == 'not_due'
        assert calls == [1000]

        def fail_daily(*, now, excluded_user_ids):
            raise RuntimeError('controlled failure')

        stack.enter_context(Patch(reliability_controls, 'collect_daily_audit', fail_daily))
        data, failed = service.process_reliability(data, 1000 + memory_service.MEMORY_RELIABILITY_DAILY_INTERVAL_SECONDS)
        data, long_due = service.process_reliability(data, 1000 + memory_service.MEMORY_RELIABILITY_MONTHLY_INTERVAL_SECONDS)
    assert failed['daily']['error_type'] == 'RuntimeError'
    assert data['memory_reliability']['daily']['last_run_at'] == 1000
    assert long_due['weekly_quality_dry_run']['run_id'] == 'weekly'
    assert long_due['monthly_shadow_recovery']['run_id'] == 'monthly'


def test_triggered_memory_build_does_not_run_l3_synchronously() -> None:
    from plugins.memory import build_l2_memory as l2_builder
    from plugins.memory import build_l3_user_profile as l3_builder
    from plugins.memory.service import MemoryPluginService

    l2_calls: list[dict] = []
    l3_calls: list[dict] = []

    def fake_l2(**kwargs):
        l2_calls.append(kwargs)
        return {'ok': True, 'items_written': 2}

    def fake_l3(**kwargs):
        l3_calls.append(kwargs)
        return {'ok': True, 'users_built': 1, 'profile_items_accepted': 3}

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', MemoryPluginService))
        stack.enter_context(Patch(l2_builder, 'build_l2_memory', fake_l2))
        stack.enter_context(Patch(l3_builder, 'build_l3_user_profiles', fake_l3))
        result = scheduler._run_triggered_memory_build({
            'subject_user_id': '1001',
            'group_id': '1072756612',
            'evidence_message_ids': ['9001'],
            'confidence': 0.9,
        })

    assert result['ok'] is True
    assert result['l2_inserted'] == 2
    assert l2_calls[0]['user_id'] == '1001'
    assert l2_calls[0]['group_id'] == '1072756612'
    assert l2_calls[0]['include_group_recent'] is False
    assert l2_calls[0]['staging'] is False
    assert l2_calls[0]['source_message_ids'] == ['9001']
    assert 'llm_chunk_size' not in l2_calls[0]
    assert 'llm_context_turns' not in l2_calls[0]
    assert l2_calls[0]['max_llm_calls'] == 1
    assert l3_calls == []
    assert result['l3']['reason'] == 'phase13_l3_pending_async'


def test_l3_pending_drains_after_l2_tick_and_refreshes_kg_once() -> None:
    from plugins.memory import build_l2_memory as l2_builder
    from plugins.memory import build_l3_user_profile as l3_builder

    now = {'value': 10_000.0}
    user_calls: list[dict] = []
    group_calls: list[dict] = []
    kg_calls: list[dict] = []
    l2_kg_calls: list[dict] = []
    group_work_pending = {'value': True}

    def fake_user_batch(**kwargs):
        user_calls.append(kwargs)
        return {'ok': True, 'users_built': 3, 'profile_items_accepted': 6, 'failed_user_ids': []}

    def fake_group(**kwargs):
        group_calls.append(kwargs)
        group_work_pending['value'] = False
        return {'ok': True, 'groups_built': 1, 'profile_items_accepted': 1}

    def fake_group_work(**_kwargs):
        if not group_work_pending['value']:
            return []
        return [{'group_id': '1072756612', 'fact_ids': ['l2_group_a', 'l2_group_b']}]

    def fake_kg(**kwargs):
        kg_calls.append(kwargs)
        return {'ok': True, 'nodes': 3, 'edges': 2}

    def fake_l2_kg(**kwargs):
        l2_kg_calls.append(kwargs)
        return {'ok': True, 'processed': 5, 'failed': 0, 'nodes': 9, 'edges': 12}

    data = {
        'memory_build': {
            'queue': {},
            'l3_pending': {
                'user_ids': ['1001', '1002', '1003', '1004'],
                'group_ids': ['1072756612'],
                'pending_l2_items': 5,
                'first_pending_at': now['value'] - 60,
                'last_pending_at': now['value'] - 30,
                'next_due_at': now['value'] + 600,
            },
        },
    }
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(l2_builder, 'l3_consumer_backlog', lambda: {'pending': [
            {'consumer': 'profile_abstractor', 'subject_user_id': '1001', 'group_id': '1072756612', 'count': 2},
            {'consumer': 'profile_abstractor', 'subject_user_id': '1002', 'group_id': '1072756612', 'count': 1},
            {'consumer': 'profile_abstractor', 'subject_user_id': '1003', 'group_id': '1072756612', 'count': 1},
            {'consumer': 'profile_abstractor', 'subject_user_id': '1004', 'group_id': '1072756612', 'count': 1},
        ]}))
        stack.enter_context(Patch(l2_builder, 'pending_l3_group_profile_work', fake_group_work))
        stack.enter_context(Patch(l3_builder, 'build_l3_user_profiles_batch', fake_user_batch))
        stack.enter_context(Patch(l3_builder, 'build_l3_group_profiles', fake_group))
        stack.enter_context(Patch(l3_builder, 'rebuild_l3_kg', fake_kg))
        stack.enter_context(Patch(l3_builder, 'refresh_l3_kg_from_l2', fake_l2_kg))
        data, result = L3Maintenance(scheduler._self_user_ids()).process_drain(data, now['value'])

    assert result['processed'] is True
    assert result['users_built'] == 3
    assert result['groups_built'] == 1, result
    assert len(user_calls) == 1
    assert user_calls[0]['user_ids'] == ['1001', '1002', '1003']
    assert user_calls[0]['max_llm_calls'] == 1
    assert user_calls[0]['refresh_kg'] is False
    assert len(group_calls) == 1
    assert group_calls[0]['group_id'] == '1072756612'
    assert group_calls[0]['required_group_fact_ids'] == ['l2_group_a', 'l2_group_b']
    assert group_calls[0]['max_groups'] == 1
    assert group_calls[0]['refresh_kg'] is False
    assert kg_calls == []
    assert len(l2_kg_calls) == 1
    assert l2_kg_calls[0]['only_pending'] is True
    assert l2_kg_calls[0]['mark_processed'] is True
    assert result['kg']['direct_l2']['processed'] == 5
    pending = data['memory_build']['l3_pending']
    assert pending['user_ids'] == ['1004']
    assert pending['group_ids'] == []
    assert pending['pending_l2_items'] == 1


def test_l3_group_profile_success_is_not_reinvoked_on_next_drain() -> None:
    from plugins.memory import build_l2_memory as l2_builder
    from plugins.memory import build_l3_user_profile as l3_builder

    now = 10_000.0
    group_calls: list[dict] = []
    group_work_pending = {'value': True}
    data = {'memory_build': {'l3_pending': {
        'user_ids': [], 'group_ids': ['1072756612'], 'pending_l2_items': 1, 'next_due_at': 0,
    }}}

    def fake_group_work(**_kwargs):
        if not group_work_pending['value']:
            return []
        return [{'group_id': '1072756612', 'fact_ids': ['l2_group_a']}]

    def fake_group(**kwargs):
        group_calls.append(kwargs)
        group_work_pending['value'] = False
        return {'ok': True, 'groups_built': 1}

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(l2_builder, 'l3_consumer_backlog', lambda: {'pending': ([
            {'consumer': 'profile_abstractor', 'subject_user_id': '', 'group_id': '1072756612', 'count': 1},
        ] if group_work_pending['value'] else [])}))
        stack.enter_context(Patch(l2_builder, 'pending_l3_group_profile_work', fake_group_work))
        stack.enter_context(Patch(l3_builder, 'build_l3_group_profiles', fake_group))
        stack.enter_context(Patch(l3_builder, 'refresh_l3_kg_from_l2', lambda **_kwargs: {'ok': True, 'processed': 0, 'failed': 0}))
        data, first = L3Maintenance(scheduler._self_user_ids()).process_drain(data, now)
        data, second = L3Maintenance(scheduler._self_user_ids()).process_drain(data, now + scheduler.TICK_SECONDS)

    assert first['processed'] is True
    assert second == {'skipped': True, 'reason': 'no_l3_pending'}
    assert len(group_calls) == 1
    assert 'l3_pending' not in data.get('memory_build', {})


def test_l3_group_profile_exception_is_deferred_until_next_due_window() -> None:
    from plugins.memory import build_l2_memory as l2_builder
    from plugins.memory import build_l3_user_profile as l3_builder

    now = 20_000.0
    group_calls: list[dict] = []
    group_work_calls: list[dict] = []
    data = {'memory_build': {'l3_pending': {
        'user_ids': [], 'group_ids': ['1072756612'], 'pending_l2_items': 1, 'next_due_at': 0,
    }}}

    def fake_group_work(**kwargs):
        group_work_calls.append(kwargs)
        return [{'group_id': '1072756612', 'fact_ids': ['l2_group_failed']}]

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(l2_builder, 'l3_consumer_backlog', lambda: {'pending': [
            {'consumer': 'profile_abstractor', 'subject_user_id': '', 'group_id': '1072756612', 'count': 1},
        ]}))
        stack.enter_context(Patch(l2_builder, 'pending_l3_group_profile_work', fake_group_work))
        def raise_group_failure(**kwargs):
            group_calls.append(kwargs)
            raise RuntimeError('controlled_group_profile_failure')

        stack.enter_context(Patch(l3_builder, 'build_l3_group_profiles', raise_group_failure))
        stack.enter_context(Patch(l3_builder, 'refresh_l3_kg_from_l2', lambda **_kwargs: {'ok': True, 'processed': 0, 'failed': 0}))
        data, first = L3Maintenance(scheduler._self_user_ids()).process_drain(data, now)
        data, second = L3Maintenance(scheduler._self_user_ids()).process_drain(data, now + scheduler.TICK_SECONDS)

    pending = data['memory_build']['l3_pending']
    assert first['processed'] is True
    assert first['group']['error_type'] == 'RuntimeError'
    assert second['reason'] == 'l3_pending_not_due'
    assert len(group_calls) == 1
    assert len(group_work_calls) == 2
    assert pending['group_ids'] == ['1072756612']
    assert pending['pending_l2_items'] == 1
    assert pending['next_due_at'] == now + L3_BUILD_PENDING_MAX_DELAY_SECONDS


def test_l3_group_profile_ignores_knowledge_graph_only_backlog() -> None:
    from plugins.memory import build_l2_memory as l2_builder

    group_work_calls: list[dict] = []
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(l2_builder, 'l3_consumer_backlog', lambda: {'pending': [
            {'consumer': 'knowledge_graph_extractor', 'subject_user_id': '', 'group_id': '1072756612', 'count': 9},
        ]}))
        stack.enter_context(Patch(l2_builder, 'pending_l3_group_profile_work', lambda **kwargs: group_work_calls.append(kwargs) or []))
        data, result = L3Maintenance(scheduler._self_user_ids()).process_drain({'memory_build': {}}, 30_000.0)

    assert result == {'skipped': True, 'reason': 'no_l3_pending'}
    assert data == {'memory_build': {}}
    assert group_work_calls == []


def test_l3_saved_queue_drains_after_profile_ledger_is_consumed() -> None:
    from plugins.memory import build_l2_memory as l2_builder
    from plugins.memory import build_l3_user_profile as l3_builder

    user_calls: list[dict] = []
    group_calls: list[dict] = []
    data = {'memory_build': {'l3_pending': {
        'user_ids': ['1004'],
        'group_ids': ['1072756612'],
        'pending_l2_items': 1,
        'next_due_at': 0,
    }}}
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(l2_builder, 'l3_consumer_backlog', lambda: {'pending': []}))
        stack.enter_context(Patch(l2_builder, 'pending_l3_group_profile_work', lambda **_kwargs: []))
        stack.enter_context(Patch(l3_builder, 'build_l3_user_profiles_batch', lambda **kwargs: user_calls.append(kwargs) or {'ok': True, 'users_built': 1, 'failed_user_ids': []}))
        stack.enter_context(Patch(l3_builder, 'build_l3_group_profiles', lambda **kwargs: group_calls.append(kwargs) or {'ok': True, 'groups_built': 0}))
        stack.enter_context(Patch(l3_builder, 'refresh_l3_kg_from_l2', lambda **kwargs: {'ok': True, 'processed': 0, 'failed': 0}))
        data, result = L3Maintenance(scheduler._self_user_ids()).process_drain(data, 20_000.0)

    assert result['processed'] is True
    assert user_calls[0]['user_ids'] == ['1004']
    assert group_calls == []
    pending = data['memory_build']['l3_pending']
    assert pending['user_ids'] == []
    assert pending['group_ids'] == []
    assert pending['pending_l2_items'] == 0


def test_l1_recent_triggered_build_uses_group_memory_scope() -> None:
    from plugins.memory import build_l2_memory as l2_builder
    from plugins.memory import build_l3_user_profile as l3_builder
    from plugins.memory.service import MemoryPluginService

    l2_calls: list[dict] = []

    def fake_l2(**kwargs):
        l2_calls.append(kwargs)
        return {'ok': True, 'items_written': 1}

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', MemoryPluginService))
        stack.enter_context(Patch(l2_builder, 'build_l2_memory', fake_l2))
        stack.enter_context(Patch(l3_builder, 'build_l3_user_profiles', lambda **kwargs: {'ok': True, 'users_built': 1}))
        result = scheduler._run_triggered_memory_build({
            'subject_user_id': '1677023143',
            'group_id': '1138387946',
            'source_kind': 'recent_observation',
            'subtype': 'l1_recent_candidate',
            'evidence_message_ids': ['1631356133', '901982512', '896368229'],
            'confidence': 0.91,
        })

    assert result['ok'] is True
    assert l2_calls[0]['user_id'] is None
    assert l2_calls[0]['group_id'] == '1138387946'
    assert l2_calls[0]['include_group_recent'] is True
    assert l2_calls[0]['include_user_recent'] is False
    assert l2_calls[0]['source_message_ids'] == ['1631356133', '901982512', '896368229']
    assert l2_calls[0]['staging'] is False
    assert 'llm_chunk_size' not in l2_calls[0]
    assert 'llm_context_turns' not in l2_calls[0]


def test_recent_observation_has_no_hard_coded_active_topic_policy() -> None:
    source = Path(scheduler.__file__).read_text(encoding='utf-8')
    assert ('ACTIVE_' + 'TOPIC_' + 'KEYWORDS') not in source
    assert 'active_topic_recent' not in source
    assert "l1_recent_candidate" in source


def test_private_triggered_memory_build_uses_private_source_scope() -> None:
    from plugins.memory import build_l2_memory as l2_builder
    from plugins.memory import build_l3_user_profile as l3_builder
    from plugins.memory.service import MemoryPluginService

    l2_calls: list[dict] = []

    def fake_l2(**kwargs):
        l2_calls.append(kwargs)
        return {'ok': True, 'items_written': 0}

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', MemoryPluginService))
        stack.enter_context(Patch(l2_builder, 'build_l2_memory', fake_l2))
        stack.enter_context(Patch(l3_builder, 'build_l3_user_profiles', lambda **kwargs: {'ok': True}))
        result = scheduler._run_triggered_memory_build({
            'subject_user_id': '534612161',
            'group_id': '',
            'source': 'l1_private_recent_candidate',
            'evidence_message_ids': ['546879007'],
            'confidence': 0.9,
        })

    assert result['ok'] is True
    assert l2_calls[0]['user_id'] == '534612161'
    assert l2_calls[0]['group_id'] == 'private'
    assert l2_calls[0]['staging'] is False
    assert l2_calls[0]['include_group_recent'] is False
    assert l2_calls[0]['include_user_recent'] is True
    assert l2_calls[0]['source_message_ids'] == ['546879007']


def test_memory_build_cooldown_merges_without_immediate_rebuild() -> None:
    now = {'value': 20_000.0}
    builds: list[dict] = []

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text(
            json.dumps({
                'memory_build': {
                    'queue': {},
                    'cooldowns': {'1072756612:1001': now['value'] + 900},
                },
            }),
            encoding='utf-8',
        )
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_run_plugin_maintenance', lambda _name, _operation: {}))
        stack.enter_context(Patch(scheduler, '_run_triggered_memory_build', lambda item: builds.append(item) or {'ok': True, 'l2_inserted': 1}))
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', _test_memory_maintenance_service))
        _patch_noop_non_topic_ticks(stack)

        ret = scheduler.evaluate_memory_build_trigger(
            {
                'source_kind': 'model_final',
                'subtype': 'active_mention_reply',
                'evidence': {'subject_user_id': '1001', 'group_id': '1072756612', 'evidence_message_ids': ['9002'], 'confidence': 0.95},
                'reply_text': '收到',
                'route_scene': 'group',
            },
            now=now['value'],
        )
        drained = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert ret['enqueued'] == 0
    assert builds == []
    assert 'memory_build' not in state or '1072756612:1001' not in state.get('memory_build', {}).get('queue', {})


def test_memory_build_new_event_resets_exhausted_wake_window() -> None:
    now = {'value': 30_000.0}
    builds: list[dict] = []

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text(
            json.dumps({
                'memory_build': {
                    'queue': {
                        '1072756612:1001': {
                            'subject_user_id': '1001',
                            'group_id': '1072756612',
                            'source_kind': 'recent_observation',
                            'subtype': 'l1_recent_candidate',
                            'source_scope': 'group_recent_context',
                            'route_scene': 'group',
                            'evidence_message_ids': ['9001'],
                            'confidence': 0.9,
                            'first_enqueued_at': now['value'] - 3600,
                            'last_enqueued_at': now['value'] - 3600,
                            'attempts': 0,
                        },
                    },
                    'wake_until_at': 0.0,
                    'next_drain_at': now['value'] - 3600,
                    'wake_processed_count': scheduler.MEMORY_BUILD_MAX_PER_WAKE,
                },
            }),
            encoding='utf-8',
        )
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_run_plugin_maintenance', lambda _name, _operation: {}))
        stack.enter_context(Patch(scheduler, '_run_triggered_memory_build', lambda item: builds.append(item) or {'ok': True, 'l2_inserted': 1}))
        stack.enter_context(Patch(scheduler, '_MEMORY_SERVICE_PROVIDER', _test_memory_maintenance_service))
        _patch_noop_non_topic_ticks(stack)

        ret = scheduler.evaluate_memory_build_trigger(
            {
                'source_kind': 'model_final',
                'subtype': 'active_mention_reply',
                'evidence': {'subject_user_id': '1001', 'group_id': '1072756612', 'evidence_message_ids': ['9002'], 'confidence': 0.9},
                'route_scene': 'group',
                'reply_text': '收到',
            },
            now=now['value'],
        )
        drained = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert ret['enqueued'] == 0
    assert builds == []
    assert state['memory_build']['queue']['1072756612:1001']['evidence_message_ids'] == ['9001']


if __name__ == '__main__':
    test_proactive_tick_uses_single_3_minute_window()
    test_pocket_palou_automatic_announcements_can_be_disabled()
    test_arsenal_catalog_update_runs_once_at_beijing_1510()
    test_arsenal_catalog_update_accepts_each_calendar_day()
    test_arsenal_catalog_update_catches_up_after_beijing_17_on_target_day()
    test_arsenal_catalog_update_failed_start_retries_without_marking_day_complete()
    test_arsenal_catalog_update_incomplete_inactive_run_retries_without_success_marker()
    test_arsenal_catalog_update_incomplete_active_run_blocks_duplicate_start()
    test_arsenal_catalog_update_ignores_legacy_false_success_marker()
    test_arsenal_catalog_update_does_not_run_before_beijing_1510()
    test_arsenal_catalog_update_force_request_uses_canonical_scheduler_path()
    test_obsolete_user_followup_state_is_purged_without_submit()
    test_group_tick_payload_exposes_selected_recent_context_image_refs()
    test_topic_payload_uses_stable_sealed_batch_random_gate()
    test_weekly_user_asset_tax_runs_once_per_week_without_model_submit()
    test_mirror_ignores_reply_delivery_mentions_without_json_user()
    test_mirror_accepts_only_allowed_proactive_poke_candidate()
    test_preferred_poke_user_weights_latest_speaker()
    test_memory_build_evidence_normalizer_preserves_short_numeric_ids()
    test_private_direct_memory_build_contract_and_enqueue()
    test_proactive_tick_memory_build_contract_and_enqueue_are_disabled()
    test_memory_build_framework_uses_named_proactive_operation()
    test_l1_recent_enqueue_is_generic_and_not_topic_keyword_bound()
    test_inbound_activity_enqueues_l1_candidate_every_five_group_messages()
    test_qqbot_opaque_message_ids_trigger_recent_memory_build()
    test_l2_source_stream_reads_explicit_group_and_user_recent_context()
    test_private_inbound_activity_enqueues_private_l1_candidate_every_five_messages()
    test_memory_prompt_default_l3_auto_recalls_when_payload_has_no_recalled_l3()
    test_memory_build_enqueue_is_event_driven_and_drains_one_item()
    test_memory_build_drain_persists_zero_write_audit_history()
    test_triggered_memory_build_does_not_run_l3_synchronously()
    test_l3_pending_drains_after_l2_tick_and_refreshes_kg_once()
    test_l3_group_profile_success_is_not_reinvoked_on_next_drain()
    test_l3_group_profile_exception_is_deferred_until_next_due_window()
    test_l3_group_profile_ignores_knowledge_graph_only_backlog()
    test_l3_saved_queue_drains_after_profile_ledger_is_consumed()
    test_l1_recent_triggered_build_uses_group_memory_scope()
    test_recent_observation_has_no_hard_coded_active_topic_policy()
    test_private_triggered_memory_build_uses_private_source_scope()
    test_memory_build_cooldown_merges_without_immediate_rebuild()
    test_memory_build_new_event_resets_exhausted_wake_window()
    print('OK: QQMA proactive scheduler verified')
