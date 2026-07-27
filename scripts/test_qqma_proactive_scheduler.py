#!/usr/bin/env python3
from __future__ import annotations

import json
import contextlib
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app import openclaw_persistent_backend
from qq_agent_service.app import qqma_proactive_scheduler as scheduler
from qq_agent_service.app import qqma_session_mirror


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


def test_topic_probe_interval_is_15_to_30_minutes_and_recent_window_stays_30_minutes() -> None:
    assert scheduler.TOPIC_PROBE_MIN_SECONDS == 900
    assert scheduler.TOPIC_PROBE_MAX_SECONDS == 1800
    assert scheduler.TOPIC_RECENT_WINDOW_SECONDS == 1800


def test_arsenal_catalog_update_runs_once_at_beijing_17_on_monday_wednesday_friday() -> None:
    calls: list[dict] = []
    monday_17_bj = datetime(2026, 7, 27, 9, 0, tzinfo=timezone.utc).timestamp()
    data: dict = {}
    with Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'run_id': 'run-1', 'task_id': 'task-1', 'started': True, 'submitted': True}):
        scheduler._process_arsenal_catalog_update(data, monday_17_bj)
        scheduler._process_arsenal_catalog_update(data, monday_17_bj + 60)
    assert len(calls) == 1
    assert data['arsenal_catalog_update']['last_started_run_key'] == '2026-07-27T17'
    assert data['arsenal_catalog_update']['last_start_result']['submitted'] is True


def test_arsenal_catalog_update_does_not_run_outside_beijing_17_target_days() -> None:
    calls: list[dict] = []
    monday_16_bj = datetime(2026, 7, 27, 8, 0, tzinfo=timezone.utc).timestamp()
    saturday_17_bj = datetime(2026, 8, 1, 9, 0, tzinfo=timezone.utc).timestamp()
    with Patch(scheduler.arsenal_catalog_update_flow, 'start_catalog_update', lambda: calls.append({}) or {'started': True}):
        scheduler._process_arsenal_catalog_update({}, monday_16_bj)
        scheduler._process_arsenal_catalog_update({}, saturday_17_bj)
    assert calls == []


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
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', fake_reply))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        result = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert result['topic_probes_submitted'] == 1
    assert state['groups']['1072756612']['last_topic_probe_activity_marker'] == 'message:9002'
    payload = calls[0]['payload']
    assert payload['task_type'] == 'group_proactive_topic'
    assert payload['reply_delivery']['mention_from_metadata_user_id'] is False
    assert payload['reply_delivery']['quote_from_metadata_message_id'] is True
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
    message_text_for_payload = openclaw_persistent_backend._message_text_for_payload(payload)
    assert '{sticker}' in message_text_for_payload
    assert message_text_for_payload.count('【QQMA群管上下文】') == 1
    assert '主动协作 tick 中，若近期群上下文或目标用户最后一条发言包含对 HHC、Alyx 或群友的明确言语攻击/辱骂/恶意嘲讽' in message_text_for_payload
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
    message_text = openclaw_persistent_backend._message_text_for_payload(payload)
    assert message_text.count('【群聊上下文】') == 1
    assert message_text.index('【当前任务消息】') < message_text.index('【群聊上下文】')
    assert '【QQA主动协作任务】' in message_text
    assert message_text.count('【猫娘发言提醒】') == 1
    assert message_text.index('【当前任务消息】') < message_text.index('【猫娘发言提醒】')
    assert message_text.rstrip().endswith(openclaw_persistent_backend.CATGIRL_SPEECH_REMINDER_BLOCK)
    assert 'group_recent_turns' in message_text
    assert '近期群上下文：' not in message_text
    assert 'message_id=9001' in message_text
    assert 'message_id=9002' in message_text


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
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent_one_user_message(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test', 'run_id': 'run-topic'}))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
        result = scheduler.run_once()
        state = json.loads(state_path.read_text(encoding='utf-8'))

    assert result['topic_probes_submitted'] == 1
    assert len(calls) == 1
    assert calls[0]['group']['group_id'] == '894271601'
    assert calls[0]['group_proactive_topic']['poke_candidates'] == ['1001']
    assert state['groups']['894271601']['last_topic_probe_activity_marker'] == 'message:9001'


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
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent_with_latest_message(latest_message['value'], gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', fake_reply))
        stack.enter_context(Patch(scheduler, 'audit', lambda event, **kwargs: events.append((event, kwargs))))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))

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
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent(gid, now=now['value'], old=True)))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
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
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent(gid, now=now['value'], age_seconds=1860)))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        stack.enter_context(Patch(scheduler, '_process_weekly_user_asset_tax', lambda data: data))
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


if __name__ == '__main__':
    test_topic_probe_interval_is_15_to_30_minutes_and_recent_window_stays_30_minutes()
    test_obsolete_user_followup_state_is_purged_without_submit()
    test_topic_probe_uses_group_recent_context_and_allows_metadata_mention()
    test_topic_probe_submits_with_one_recent_user_message()
    test_topic_probe_waits_for_new_group_message_after_one_tick()
    test_topic_probe_skips_when_only_old_context_exists()
    test_topic_probe_skips_context_older_than_30_minutes()
    test_weekly_user_asset_tax_runs_once_per_week_without_model_submit()
    test_mirror_ignores_reply_delivery_mentions_without_json_user()
    test_mirror_accepts_only_allowed_proactive_poke_candidate()
    test_preferred_poke_user_weights_latest_speaker()
    print('OK: QQMA proactive scheduler verified')
