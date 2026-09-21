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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'qq_agent_service'))
sys.path.insert(0, str(ROOT))

from qq_agent_service.app import openclaw_persistent_backend
from plugins.proactive import runtime as scheduler
from qq_agent_service.app import qqma_session_mirror
from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from qq_agent_service.app.qqma_memory_v2.message_ids import prompt_message_id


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


def _patch_noop_non_topic_ticks(stack: contextlib.ExitStack) -> None:
    stack.enter_context(Patch(scheduler, '_process_pocket_palou_work', lambda data: data))
    stack.enter_context(Patch(scheduler, '_process_pocket_palou_legendary', lambda data: data))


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


def _recent_with_latest_message(message_id: str, group_id: str = '1072756612', *, now: float = 10_000.0) -> dict:
    ctx = _recent(group_id, now=now)
    ctx['entries'][-1]['message_id'] = str(message_id)
    return ctx


def _recent_one_user_message(group_id: str = '1072756612', *, now: float = 10_000.0) -> dict:
    return {
        'enabled': True,
        'group_id': group_id,
        'path': '/tmp/group_recent_context.md',
        'entries': [
            {'ts': _iso(now - 120), 'role': 'user', 'user_id': '1001', 'text': '哪个军团活跃高点B团没啥活跃', 'message_id': '9001'},
        ],
    }


def _recent_latest_user_already_answered(group_id: str = '1072756612', *, now: float = 10_000.0) -> dict:
    return {
        'enabled': True,
        'group_id': group_id,
        'path': '/tmp/group_recent_context.md',
        'entries': [
            {'ts': _iso(now - 180), 'role': 'user', 'user_id': '534612161', 'text': '@Alyx 有什么早间新闻', 'message_id': '1316'},
            {'ts': _iso(now - 120), 'role': 'assistant', 'user_id': '2267236706', 'text': '主人，早间新闻简版喵：AP 最新头条...', 'message_id': '3077'},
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


def test_topic_probe_interval_is_15_to_30_minutes_and_recent_window_stays_30_minutes() -> None:
    assert scheduler.TOPIC_PROBE_MIN_SECONDS == 900
    assert scheduler.TOPIC_PROBE_MAX_SECONDS == 1800
    assert scheduler.TOPIC_RECENT_WINDOW_SECONDS == 1800
    assert scheduler.MEMORY_BUILD_DRAIN_STEP_SECONDS == 60
    assert scheduler.MEMORY_BUILD_WAKE_WINDOW_SECONDS == 300
    assert scheduler.L1_RECENT_INGRESS_TRIGGER_MESSAGES == 5
    assert scheduler.L3_BUILD_PENDING_MIN_L2_ITEMS == 5
    assert scheduler.L3_BUILD_PENDING_MAX_DELAY_SECONDS == 600
    assert scheduler.L3_BUILD_PENDING_MAX_USERS_PER_DRAIN == 3


def test_arsenal_catalog_update_runs_once_at_beijing_17_on_monday_to_friday() -> None:
    calls: list[dict] = []
    monday_17_bj = datetime(2026, 7, 27, 9, 0, tzinfo=timezone.utc).timestamp()
    data: dict = {}
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': 'run-1', 'task_id': 'task-1', 'started': True, 'submitted': True}))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'catalog_run_finalized', lambda run_id: run_id == 'run-1'))
        stack.enter_context(Patch(scheduler.arsenal_catalog_update_flow, 'active_catalog_run_id', lambda: ''))
        scheduler._process_arsenal_catalog_update(data, monday_17_bj)
        scheduler._process_arsenal_catalog_update(data, monday_17_bj + 60)
    assert len(calls) == 1
    assert data['arsenal_catalog_update']['last_started_run_key'] == '2026-07-27'
    assert data['arsenal_catalog_update']['last_start_result']['submitted'] is True


def test_arsenal_catalog_update_accepts_each_configured_weekday() -> None:
    calls: list[dict] = []
    target_utc_times = [
        datetime(2026, 7, 27, 9, 0, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 7, 28, 9, 0, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 7, 29, 9, 0, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 7, 30, 9, 0, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 7, 31, 9, 0, tzinfo=timezone.utc).timestamp(),
    ]
    with Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': f'run-{len(calls)}', 'started': True}):
        for target_time in target_utc_times:
            scheduler._process_arsenal_catalog_update({}, target_time)
    assert len(calls) == 5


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
    assert state['last_failure_result']['reason'] == 'missing_credentials'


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
    assert state['last_incomplete_result']['reason'] == 'catalog_run_not_finalized_and_not_active'
    assert state['last_started_run_key'] == '2026-07-27'
    assert state['last_start_result']['run_id'] == 'run-retry'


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


def test_arsenal_catalog_update_does_not_run_outside_beijing_17_target_days() -> None:
    calls: list[dict] = []
    monday_16_bj = datetime(2026, 7, 27, 8, 0, tzinfo=timezone.utc).timestamp()
    saturday_17_bj = datetime(2026, 8, 1, 9, 0, tzinfo=timezone.utc).timestamp()
    with Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'started': True}):
        scheduler._process_arsenal_catalog_update({}, monday_16_bj)
        scheduler._process_arsenal_catalog_update({}, saturday_17_bj)
    assert calls == []


def test_arsenal_catalog_update_force_request_uses_canonical_scheduler_path() -> None:
    calls: list[dict] = []
    tuesday_15_bj = datetime(2026, 7, 28, 7, 0, tzinfo=timezone.utc).timestamp()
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
            '{"followups":{"1072756612:534612161":{"group_id":"1072756612","user_id":"534612161","message_id":"m-old","current_text":"旧主动对话","scheduled_at":5000,"due_at":5180,"expires_at":8600}},"activity":{"1072756612:534612161":{"last_message_at":5000}}}',
            encoding='utf-8',
        )
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: []))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()
        data = state_path.read_text(encoding='utf-8')

    assert 'followups_submitted' not in result
    assert calls == []
    assert 'followups' not in data
    assert 'activity' not in data
    assert 'group_user_followup' not in data


def test_topic_probe_uses_group_recent_context_and_allows_metadata_mention() -> None:
    calls: list[dict] = []
    now = {'value': 1000.0}

    def fake_reply(payload, timeout_seconds=30):
        calls.append({'payload': payload, 'timeout_seconds': timeout_seconds})
        return {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test', 'run_id': 'run-topic'}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{"groups":{"1072756612":{"next_topic_probe_at":1}}}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: ['1072756612']))
        stack.enter_context(Patch(scheduler, 'is_feature_enabled', lambda gid, feature: True))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', fake_reply))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert result['topic_probes_submitted'] == 1
    assert state['groups']['1072756612']['last_topic_probe_activity_marker'] == 'message:9002'
    payload = calls[0]['payload']
    assert payload['task_type'] == 'group_proactive_topic'
    assert payload['reply_delivery']['mention_from_metadata_user_id'] is False
    assert payload['reply_delivery']['quote_from_metadata_message_id'] is True
    assert payload['reply_delivery']['freshness_ttl_seconds'] == 75
    assert 'quote_from_metadata_user_id' not in payload['reply_delivery']
    assert payload['reply_delivery']['allow_poke'] is True
    assert sorted(payload['reply_delivery']['poke_user_ids']) == ['1001', '1002']
    assert payload['group_proactive_topic']['action_weights'] == {
        'continue_topic': 1,
        'new_topic': 1,
        'poke': 1,
        'no_reply': 1,
    }
    assert sorted(payload['group_proactive_topic']['poke_candidates']) == ['1001', '1002']
    assert payload['group_proactive_topic']['latest_poke_user_id'] == '1002'
    assert payload['group_proactive_topic']['preferred_poke_user_id'] in {'1001', '1002'}
    assert payload['group_proactive_topic']['decision_mode'] == 'topic_poke_or_silent_then_topic_subtype'
    assert 'choose one top-level action from topic_action, POKE, and NO_REPLY' in payload['group_proactive_topic']['poke_rule']
    assert 'if choosing topic_action, then choose continue_topic or new_topic' in payload['group_proactive_topic']['poke_rule']
    assert 'POKE' in payload['current_user_message']
    assert '一级三选一：话题动作 / POKE / NO_REPLY' in payload['current_user_message']
    assert '若选话题动作，再二选一' in payload['current_user_message']
    assert '接旧话题时 user_id 必须填对应 QQ user_id，message_id 必须填回复内容实际回答的那条源群消息 message_id' in payload['current_user_message']
    assert '不要默认填最近一条附和/补充消息' in payload['current_user_message']
    assert '开新话题 user_id 和 message_id 留空' in payload['current_user_message']
    assert '运行层引用该 message_id 发送' not in payload['current_user_message']
    assert '运行层只发送 NapCat 拍一拍' not in payload['current_user_message']
    assert '对 HHC、Alyx 或群友的明确言语攻击/辱骂/恶意嘲讽，如果还没有回复过则必须回复' not in payload['current_user_message']
    assert '不得选择 NO_REPLY 或 POKE' not in payload['current_user_message']
    assert 'sharp-tongue 嘴炮语气' not in payload['current_user_message']
    assert '恶意嘲讽，必须回复' not in payload['current_user_message']
    assert '在没有合适的接旧话题、开新话题操作时，在 POKE 和 NO_REPLY 两者间随机选择' not in payload['current_user_message']
    assert '判断是否有一个还没有自然收口的话题值得 Alyx 继续追问、扩展或轻轻接话' not in payload['current_user_message']
    assert 'POKE 优先于 NO_REPLY' not in payload['current_user_message']
    assert '动作权重相等' not in payload['current_user_message']
    assert '不要优先偏向 POKE' not in payload['current_user_message']
    assert '更高权重动作' not in payload['current_user_message']
    assert '优先随机轻拍' not in payload['current_user_message']
    assert 'action_weights:' not in payload['current_user_message']
    assert 'preferred_poke_user_id:' in payload['current_user_message']

    fake_tick_prompt = '\n'.join([
        '【短期记忆】',
        '- role=user; user_id=1001; message_id=9001: 这车今天又被秒了',
        '- role=user; user_id=1002; message_id=9002: 刚才那个话题还没说完 {sticker}',
        '【稳定记忆】',
        '- subject_user_id=1002; confidence=0.90; score=0.70: 群里最近在聊接旧话题',
        '【长期记忆】',
        '- subject_user_id=1002; type=preferences; confidence=0.88; score=0.60: 该用户常接着未完话题继续聊',
    ])
    with Patch(openclaw_persistent_backend, 'assemble_qqma_tick_memory_prompt', lambda **kwargs: {'prompt_text': fake_tick_prompt}):
        message_text_for_payload = openclaw_persistent_backend._message_text_for_payload(payload)
    assert '{sticker}' in message_text_for_payload
    assert message_text_for_payload.count('【QQMA群管上下文】') == 1
    assert '只处理与 Alyx、HHC、群友或群秩序直接相关的明确事件' in message_text_for_payload
    assert '如果有上述言语攻击的行为则使用毒舌技能回击' in message_text_for_payload
    assert message_text_for_payload.count('毒舌技能回击') == 1
    assert '警告只说边界和后果，不讲大道理' in message_text_for_payload
    assert 'sharp-tongue 嘴炮语气' not in message_text_for_payload
    assert '旁听规则:' not in message_text_for_payload
    prompt = payload['current_user_message']
    assert 'QQA 主动找话题 tick' in prompt
    assert '每次只能选择一个动作' in prompt
    assert 'reply 必须精确写 POKE' in prompt
    assert '一级三选一：话题动作 / POKE / NO_REPLY' in prompt
    assert '若选话题动作，再二选一' in prompt
    assert '接旧话题时 user_id 必须填对应 QQ user_id，message_id 必须填回复内容实际回答的那条源群消息 message_id' in prompt
    assert '不要默认填最近一条附和/补充消息' in prompt
    assert '开新话题 user_id 和 message_id 留空' in prompt

    assert '在没有合适的接旧话题、开新话题操作时，在 POKE 和 NO_REPLY 两者间随机选择' not in prompt
    assert '判断是否有一个还没有自然收口的话题值得 Alyx 继续追问、扩展或轻轻接话' not in prompt
    assert 'POKE 优先于 NO_REPLY' not in prompt
    assert '权重相等' not in prompt
    assert '不要优先偏向 POKE' not in prompt
    assert 'poke 权重高于' not in prompt
    assert '30 分钟内的群消息' in payload['current_user_message']
    assert '1 小时内的群消息' not in payload['current_user_message']
    assert 'user_id 必须填' in prompt
    assert '优先静默只观察群动态，非必要不回复，reply 必须是 NO_REPLY' in prompt
    assert '无合适插话、无可拍候选' not in prompt
    assert '运行层引用该 message_id 发送' not in prompt
    assert '引用该用户最新群消息发送' not in prompt
    assert '不会 @ 用户' not in prompt
    assert '真实 @ segment' not in prompt
    assert '【证据】' not in message_text_for_payload
    assert message_text_for_payload.count('【短期记忆】') == 1
    assert message_text_for_payload.count('【稳定记忆】') == 1
    assert message_text_for_payload.count('【长期记忆】') == 1
    assert '【记忆包】' not in message_text_for_payload
    assert 'short_term.group_recent_context:' not in message_text_for_payload
    assert 'short_term.group_topic_chain:' not in message_text_for_payload
    assert '【群聊上下文】' not in message_text_for_payload
    assert message_text_for_payload.index('【当前任务消息】') < message_text_for_payload.index('【短期记忆】') < message_text_for_payload.index('【稳定记忆】') < message_text_for_payload.index('【长期记忆】')
    assert '【QQA主动协作任务】' in message_text_for_payload
    assert message_text_for_payload.count('【猫娘发言提醒】') == 0
    assert payload['current_user_message'].rstrip() in message_text_for_payload
    assert 'group_recent_turns' not in message_text_for_payload
    assert '近期群上下文：' not in message_text_for_payload
    assert 'message_id=9001' in message_text_for_payload
    assert 'message_id=9002' in message_text_for_payload
    assert '【记忆构建触发评估】' not in message_text_for_payload
    assert 'memory_build_evidence' not in message_text_for_payload
    assert '低于 0.84' not in message_text_for_payload


def test_topic_probe_skips_groups_without_chat_gate() -> None:
    calls: list[dict] = []
    now = {'value': 1000.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{"groups":{"1138387946":{"next_topic_probe_at":1}}}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: ['1138387946']))
        stack.enter_context(Patch(scheduler, 'is_feature_enabled', lambda gid, feature: False))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: calls.append({'gid': gid}) or _recent(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True, 'session_key': 's', 'run_id': 'r'}))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert result['topic_probes_submitted'] == 0
    assert calls == []
    assert state['groups']['1138387946']['next_topic_probe_at'] == 9999.0


def test_topic_payload_exposes_selected_recent_context_image_refs() -> None:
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

    with Patch(openclaw_persistent_backend, 'assemble_qqma_tick_memory_prompt', lambda **kwargs: {
        'prompt_text': '【短期记忆】\n- source=group_recent_context: [图片 media_ref=qq_image:9001:0 source_message_id=9001]\n【稳定记忆】\n- 无\n【长期记忆】\n- 无',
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
    }):
        req = openclaw_persistent_backend._build_worker_request(
            payload,
            45,
            'agent:qqmanageragent:proactive-image-test',
            False,
            'test',
            {'timeout_seconds': 45},
        )
    assert req['source_facts'][0]['path'] == '/tmp/qqma-proactive-image.jpg'
    assert req['image_input_mode'] == 'image_tool'
    assert req['image_tool_sources'][0]['media_ref'] == 'qq_image:9001:0'
    assert '/tmp/qqma-proactive-image.jpg' not in req['message']
    assert '图片:[media_ref=' not in req['message']
    assert '[图片 media_ref=qq_image:9001:0 source_message_id=9001]' in req['message']


def test_topic_probe_submits_with_one_recent_user_message() -> None:
    calls: list[dict] = []
    now = {'value': 1000.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{"groups":{"894271601":{"next_topic_probe_at":1}}}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: ['894271601']))
        stack.enter_context(Patch(scheduler, 'is_feature_enabled', lambda gid, feature: True))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent_one_user_message(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test', 'run_id': 'run-topic'}))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert result['topic_probes_submitted'] == 1
    assert len(calls) == 1
    assert calls[0]['group']['group_id'] == '894271601'
    assert calls[0]['group_proactive_topic']['poke_candidates'] == ['1001']
    assert state['groups']['894271601']['last_topic_probe_activity_marker'] == 'message:9001'


def test_topic_probe_missing_run_identity_is_not_counted_as_submitted() -> None:
    calls: list[dict] = []
    events: list[tuple[str, dict]] = []
    now = {'value': 1000.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{"groups":{"894271601":{"next_topic_probe_at":1}}}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: ['894271601']))
        stack.enter_context(Patch(scheduler, 'is_feature_enabled', lambda gid, feature: True))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent_one_user_message(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        stack.enter_context(Patch(scheduler, 'audit', lambda event, **kwargs: events.append((event, kwargs))))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert result['topic_probes_submitted'] == 0
    assert len(calls) == 1
    assert state['groups']['894271601'].get('last_topic_probe_activity_marker') is None
    assert any(name == 'qqma_proactive_submit_failed' and data.get('error_type') == 'missing_submit_identity' for name, data in events)
    assert not any(name == 'qqma_proactive_submitted' for name, _ in events)


def test_topic_probe_skips_when_group_main_route_has_pending_run() -> None:
    calls: list[dict] = []
    events: list[tuple[str, dict]] = []
    now = {'value': 1000.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{"groups":{"111840729":{"next_topic_probe_at":1}}}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: ['111840729']))
        stack.enter_context(Patch(scheduler, 'is_feature_enabled', lambda gid, feature: True))
        stack.enter_context(Patch(scheduler, 'route_has_pending_run', lambda **kwargs: kwargs.get('group_id') == '111840729'))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent_one_user_message(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test', 'run_id': 'run-topic'}))
        stack.enter_context(Patch(scheduler, 'audit', lambda event, **kwargs: events.append((event, kwargs))))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert result['topic_probes_submitted'] == 0
    assert calls == []
    assert state['groups']['111840729'].get('last_topic_probe_activity_marker') is None
    assert state['groups']['111840729']['next_topic_probe_at'] == 9999.0
    assert any(name == 'qqma_group_topic_probe_skipped_active_route_pending' for name, _ in events)


def test_topic_probe_waits_for_new_group_message_after_one_tick() -> None:
    calls: list[dict] = []
    events: list[tuple[str, dict]] = []
    now = {'value': 1000.0}
    latest_message = {'value': '9002'}

    def fake_reply(payload, timeout_seconds=30):
        calls.append({'payload': payload, 'timeout_seconds': timeout_seconds})
        return {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test', 'run_id': f'run-{len(calls)}'}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{"groups":{"1072756612":{"next_topic_probe_at":1}}}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 1.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: ['1072756612']))
        stack.enter_context(Patch(scheduler, 'is_feature_enabled', lambda gid, feature: True))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent_with_latest_message(latest_message['value'], gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', fake_reply))
        stack.enter_context(Patch(scheduler, 'audit', lambda event, **kwargs: events.append((event, kwargs))))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        _patch_noop_non_topic_ticks(stack)

        first = scheduler.run_once()
        second = scheduler.run_once()
        latest_message['value'] = '9003'
        third = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert first['topic_probes_submitted'] == 1
    assert second['topic_probes_submitted'] == 0
    assert third['topic_probes_submitted'] == 1
    assert len(calls) == 2
    assert state['groups']['1072756612']['last_topic_probe_activity_marker'] == 'message:9003'
    assert any(name == 'qqma_group_topic_probe_skipped_no_new_group_message' for name, _ in events)


def test_topic_probe_skips_latest_user_message_that_already_has_assistant_reply() -> None:
    calls: list[dict] = []
    events: list[tuple[str, dict]] = []
    now = {'value': 10_000.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{"groups":{"1072756612":{"next_topic_probe_at":1}}}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: ['1072756612']))
        stack.enter_context(Patch(scheduler, 'is_feature_enabled', lambda gid, feature: True))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent_latest_user_already_answered(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        stack.enter_context(Patch(scheduler, 'audit', lambda event, **kwargs: events.append((event, kwargs))))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert result['topic_probes_submitted'] == 0
    assert calls == []
    assert state['groups']['1072756612']['last_topic_probe_activity_marker'] == 'message:1316'
    assert any(name == 'qqma_group_topic_probe_skipped_latest_user_already_answered' for name, _ in events)


def test_topic_probe_skips_when_only_old_context_exists() -> None:
    calls: list[dict] = []
    now = {'value': 10_000.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{"groups":{"1072756612":{"next_topic_probe_at":1}}}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: ['1072756612']))
        stack.enter_context(Patch(scheduler, 'is_feature_enabled', lambda gid, feature: True))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent(gid, now=now['value'], old=True)))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()

    assert result['topic_probes_submitted'] == 0
    assert calls == []


def test_topic_probe_skips_context_older_than_30_minutes() -> None:
    calls: list[dict] = []
    now = {'value': 10_000.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{"groups":{"1072756612":{"next_topic_probe_at":1}}}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: ['1072756612']))
        stack.enter_context(Patch(scheduler, 'is_feature_enabled', lambda gid, feature: True))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent(gid, now=now['value'], age_seconds=1860)))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        _patch_noop_non_topic_ticks(stack)
        result = scheduler.run_once()

    assert result['topic_probes_submitted'] == 0
    assert calls == []


def test_weekly_user_asset_tax_runs_once_per_week_without_model_submit() -> None:
    calls: list[str] = []

    class FakeEconomy:
        @staticmethod
        def current_user_asset_tax_week_id():
            return '2026-W28'

        @staticmethod
        def settle_weekly_user_asset_tax(week_id):
            calls.append(week_id)
            return {'ok': True, 'week_id': week_id, 'taxed_count': 2, 'skipped_count': 0, 'total_tax': 15}

    with Patch(scheduler, 'merit_economy', FakeEconomy):
        data = scheduler._process_weekly_user_asset_tax({})
        data = scheduler._process_weekly_user_asset_tax(data)

    assert calls == ['2026-W28']
    assert data['weekly_user_asset_tax']['last_completed_week_id'] == '2026-W28'
    assert data['weekly_user_asset_tax']['last_result']['total_tax'] == 15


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
    ok = qqma_session_mirror._proactive_poke_decision('POKE', {'user_id': '1002'}, turn)
    assert ok['requested'] is True
    assert ok['user_id'] == '1002'
    invalid = qqma_session_mirror._proactive_poke_decision('POKE', {'user_id': '9999'}, turn)
    assert invalid['requested'] is True
    assert invalid['user_id'] == ''
    assert invalid['reason'] == 'user_id_not_in_poke_candidates'
    text_reply = qqma_session_mirror._proactive_poke_decision('接一下刚才的话题', {'user_id': '1002'}, turn)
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
    assert evidence['evidence_message_ids'] == ['1999397264']
    assert evidence['confidence'] == 0.91


def test_private_direct_memory_build_contract_and_enqueue() -> None:
    payload = {
        'message_id': '1825072663',
        'current_speaker': {'user_id': '534612161', 'group_id': ''},
        'group': {'group_id': ''},
        'reply_delivery': {'direct_bot_mention': False},
    }
    lines = openclaw_persistent_backend._memory_build_evidence_contract_lines(payload)
    text = '\n'.join(lines)
    assert '这是用户私聊 Alyx 的当前回复' in text
    assert text.count('【记忆构建触发评估】') == 1
    assert 'memory_build_evidence' in text
    assert '"subject_user_id":"534612161"' in text
    assert '"evidence_message_ids":["1825072663"]' in text
    assert '当前群号' not in text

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
    lines = openclaw_persistent_backend._memory_build_evidence_contract_lines(payload)
    assert lines == []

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
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=24: ctx))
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
    assert ret['enqueued'] == 1
    assert ret['subtype'] == 'l1_recent_candidate'
    queued = state['memory_build']['queue']['1138387946:1677023143']
    assert queued['source_kind'] == 'recent_observation'
    assert queued['subtype'] == 'l1_recent_candidate'
    assert queued['source'] == 'l1_recent_candidate'
    assert queued['evidence_message_ids'] == ['1631356133', '901982512', '896368229']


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
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=24: ctx))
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

    assert state_before['memory_build']['ingress_counters']['group:1138387946']['count_since_last_candidate'] == 4
    assert state_before['memory_build']['queue'] == {}
    queued = state_after['memory_build']['queue']['1138387946:1677023143']
    assert queued['source_kind'] == 'recent_observation'
    assert queued['subtype'] == 'l1_recent_candidate'
    assert queued['evidence_message_ids'] == ['1631356131', '1631356132', '1631356133', '901982512', '896368229']
    assert state_after['memory_build']['ingress_counters']['group:1138387946']['count_since_last_candidate'] == 0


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
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=24: ctx))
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

    queued = state['memory_build']['queue']['1138387946:1677023143']
    assert queued['evidence_message_ids'] == [prompt_message_id(value) for value in native_ids]
    assert all(value.startswith('qqbot:') for value in queued['evidence_message_ids'])


def test_l2_source_stream_reads_explicit_group_and_user_recent_context() -> None:
    from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as l2_builder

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
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=24: ctx))
        items = scheduler._l1_recent_memory_build_candidate(
            group_id='1138387946',
            user_id='1001',
            message_id='7005',
            text='稳定偏好 5',
        )
    assert len(items) == 1
    assert items[0]['evidence_message_ids'] == ['7001', '7002', '7003', '7004', '7005']


def test_private_inbound_activity_enqueues_private_l1_candidate_every_five_messages() -> None:
    now = {'value': 1000.0}
    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text('{}', encoding='utf-8')
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, 'get_user_recent_context', lambda uid, limit=24: _user_recent(uid, now=now['value'])))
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
        return {'prompt_text': '【短期记忆】\n- 无\n【稳定记忆】\n- 无\n【长期记忆】\n- z', 'front_prompt': {'owner': 'assemble_front_prompt'}}

    payload = {
        'current_speaker': {'user_id': '534612161', 'group_id': ''},
        'group': {'group_id': ''},
    }
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(openclaw_persistent_backend, 'assemble_front_prompt', fake_assemble))
        lines = openclaw_persistent_backend._qqma_memory_v2_context_lines(payload, current_text='我现在这条消息你能看到什么记忆')

    assert captured['user_id'] == '534612161'
    assert captured['group_id'] == ''
    assert captured['recalled_l3'] is None
    assert '【证据】' not in lines
    assert lines.count('【短期记忆】') == 1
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
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: []))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        stack.enter_context(Patch(scheduler, '_run_triggered_memory_build', fake_build))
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
    assert high['enqueued'] == 1
    assert len(builds) == 1
    assert builds[0]['subject_user_id'] == '1001'
    assert builds[0]['source_kind'] == 'model_final'
    assert builds[0]['subtype'] == 'active_mention_reply'
    assert drained['memory_build']['processed'] is True
    assert drained['memory_build']['l2_inserted'] == 1
    assert drained['l3_build']['reason'] == 'memory_build_processed_this_tick'
    assert state['memory_build']['queue'] == {}
    assert state['memory_build']['l3_pending']['user_ids'] == ['1001']
    assert state['memory_build']['l3_pending']['group_ids'] == ['1072756612']
    assert '1072756612:1001' in state['memory_build']['cooldowns']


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
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: []))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        stack.enter_context(Patch(scheduler, '_run_triggered_memory_build', fake_build))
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


def test_triggered_memory_build_does_not_run_l3_synchronously() -> None:
    from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as l2_builder
    from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as l3_builder

    l2_calls: list[dict] = []
    l3_calls: list[dict] = []

    def fake_l2(**kwargs):
        l2_calls.append(kwargs)
        return {'ok': True, 'items_written': 2}

    def fake_l3(**kwargs):
        l3_calls.append(kwargs)
        return {'ok': True, 'users_built': 1, 'profile_items_accepted': 3}

    with contextlib.ExitStack() as stack:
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
    from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as l3_builder

    now = {'value': 10_000.0}
    user_calls: list[dict] = []
    group_calls: list[dict] = []
    kg_calls: list[dict] = []
    l2_kg_calls: list[dict] = []

    def fake_user_batch(**kwargs):
        user_calls.append(kwargs)
        return {'ok': True, 'users_built': 3, 'profile_items_accepted': 6, 'failed_user_ids': []}

    def fake_group(**kwargs):
        group_calls.append(kwargs)
        return {'ok': True, 'groups_built': 1, 'profile_items_accepted': 1}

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
        stack.enter_context(Patch(l3_builder, 'build_l3_user_profiles_batch', fake_user_batch))
        stack.enter_context(Patch(l3_builder, 'build_l3_group_profiles', fake_group))
        stack.enter_context(Patch(l3_builder, 'rebuild_l3_kg', fake_kg))
        stack.enter_context(Patch(l3_builder, 'refresh_l3_kg_from_l2', fake_l2_kg))
        data, result = scheduler._process_l3_build_drain(data, now['value'])

    assert result['processed'] is True
    assert result['users_built'] == 3
    assert result['groups_built'] == 0
    assert len(user_calls) == 1
    assert user_calls[0]['user_ids'] == ['1001', '1002', '1003']
    assert user_calls[0]['max_llm_calls'] == 1
    assert user_calls[0]['refresh_kg'] is False
    assert group_calls == []
    assert len(kg_calls) == 1
    assert len(l2_kg_calls) == 1
    assert l2_kg_calls[0]['only_pending'] is True
    assert l2_kg_calls[0]['mark_processed'] is True
    assert result['kg']['direct_l2']['processed'] == 5
    pending = data['memory_build']['l3_pending']
    assert pending['user_ids'] == ['1004']
    assert pending['group_ids'] == ['1072756612']
    assert pending['pending_l2_items'] == 0


def test_l1_recent_triggered_build_uses_group_memory_scope() -> None:
    from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as l2_builder
    from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as l3_builder

    l2_calls: list[dict] = []

    def fake_l2(**kwargs):
        l2_calls.append(kwargs)
        return {'ok': True, 'items_written': 1}

    with contextlib.ExitStack() as stack:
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
    from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as l2_builder
    from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as l3_builder

    l2_calls: list[dict] = []

    def fake_l2(**kwargs):
        l2_calls.append(kwargs)
        return {'ok': True, 'items_written': 0}

    with contextlib.ExitStack() as stack:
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
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: []))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        stack.enter_context(Patch(scheduler, '_run_triggered_memory_build', lambda item: builds.append(item) or {'ok': True, 'l2_inserted': 1}))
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

    assert ret['enqueued'] == 1
    assert builds == []
    assert drained['memory_build']['reason'] == 'all_items_blocked'
    assert state['memory_build']['queue']['1072756612:1001']['evidence_message_ids'] == ['9002']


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
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: []))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        stack.enter_context(Patch(scheduler, '_run_triggered_memory_build', lambda item: builds.append(item) or {'ok': True, 'l2_inserted': 1}))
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

    assert ret['enqueued'] == 1
    assert len(builds) == 1
    assert builds[0]['evidence_message_ids'] == ['9001', '9002']
    assert drained['memory_build']['processed'] is True
    assert state['memory_build']['queue'] == {}
    assert state['memory_build']['wake_processed_count'] == 0


if __name__ == '__main__':
    test_topic_probe_interval_is_15_to_30_minutes_and_recent_window_stays_30_minutes()
    test_arsenal_catalog_update_runs_once_at_beijing_17_on_monday_to_friday()
    test_arsenal_catalog_update_accepts_each_configured_weekday()
    test_arsenal_catalog_update_catches_up_after_beijing_17_on_target_day()
    test_arsenal_catalog_update_failed_start_retries_without_marking_day_complete()
    test_arsenal_catalog_update_incomplete_inactive_run_retries_without_success_marker()
    test_arsenal_catalog_update_incomplete_active_run_blocks_duplicate_start()
    test_arsenal_catalog_update_ignores_legacy_false_success_marker()
    test_arsenal_catalog_update_does_not_run_outside_beijing_17_target_days()
    test_arsenal_catalog_update_force_request_uses_canonical_scheduler_path()
    test_obsolete_user_followup_state_is_purged_without_submit()
    test_topic_probe_uses_group_recent_context_and_allows_metadata_mention()
    test_topic_probe_skips_groups_without_chat_gate()
    test_topic_payload_exposes_selected_recent_context_image_refs()
    test_topic_probe_submits_with_one_recent_user_message()
    test_topic_probe_waits_for_new_group_message_after_one_tick()
    test_topic_probe_skips_latest_user_message_that_already_has_assistant_reply()
    test_topic_probe_skips_when_only_old_context_exists()
    test_topic_probe_skips_context_older_than_30_minutes()
    test_weekly_user_asset_tax_runs_once_per_week_without_model_submit()
    test_mirror_ignores_reply_delivery_mentions_without_json_user()
    test_mirror_accepts_only_allowed_proactive_poke_candidate()
    test_preferred_poke_user_weights_latest_speaker()
    test_memory_build_evidence_normalizer_preserves_short_numeric_ids()
    test_private_direct_memory_build_contract_and_enqueue()
    test_proactive_tick_memory_build_contract_and_enqueue_are_disabled()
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
    test_l1_recent_triggered_build_uses_group_memory_scope()
    test_recent_observation_has_no_hard_coded_active_topic_policy()
    test_private_triggered_memory_build_uses_private_source_scope()
    test_memory_build_cooldown_merges_without_immediate_rebuild()
    test_memory_build_new_event_resets_exhausted_wake_window()
    print('OK: QQMA proactive scheduler verified')
