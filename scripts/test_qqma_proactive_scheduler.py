#!/usr/bin/env python3
from __future__ import annotations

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


def _recent_with_target_latest(group_id: str = '1072756612', *, now: float = 10_000.0) -> dict:
    return {
        'enabled': True,
        'group_id': group_id,
        'path': '/tmp/group_recent_context.md',
        'entries': [
            {'ts': _iso(now - 120), 'role': 'user', 'user_id': '534612161', 'text': 'Alyx 这个要怎么弄'},
            {'ts': _iso(now - 90), 'role': 'assistant', 'user_id': '2854196310', 'text': '可以这样处理'},
            {'ts': _iso(now - 30), 'role': 'user', 'user_id': '534612161', 'text': '我已经贴脸看那种黑色小大巴车了怎么办，我看里面也没人啊'},
        ],
    }


def test_user_followup_submits_after_180s_and_mentions_target() -> None:
    calls: list[dict] = []
    now = {'value': 100.0}

    def fake_reply(payload, timeout_seconds=30):
        calls.append({'payload': payload, 'timeout_seconds': timeout_seconds})
        return {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test', 'run_id': 'run-follow'}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler, 'STATE_PATH', Path(td) / 'state.json'))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: []))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', fake_reply))
        scheduler.schedule_user_followup_after_main_path(
            group_id='1072756612',
            user_id='534612161',
            message_id='m1',
            current_text='Alyx 这个要怎么弄',
            current_speaker={'user_id': '534612161', 'group_id': '1072756612'},
        )
        now['value'] = 281.0
        result = scheduler.run_once()

    assert result['followups_submitted'] == 1
    assert len(calls) == 1
    payload = calls[0]['payload']
    assert payload['task_type'] == 'group_user_followup'
    assert payload['reply_delivery']['mention_user_ids'] == ['534612161']
    assert payload['reply_delivery']['mention_sender'] is True
    assert scheduler.USER_FOLLOWUP_SECONDS == 180
    assert 'QQA 180 秒跟进检查' in payload['current_user_message']
    assert '用户明显吐槽 Alyx 或攻击 Alyx 时必须回复' in payload['current_user_message']
    assert '60 秒后发起的跟进判断任务' not in payload['current_user_message']
    message_text = openclaw_persistent_backend._message_text_for_payload(payload)
    assert '【当前用户消息】' in message_text
    assert message_text.count('【猫娘发言提醒】') == 1
    assert message_text.index('【当前用户消息】') < message_text.index('【猫娘发言提醒】')
    assert message_text.rstrip().endswith(openclaw_persistent_backend.CATGIRL_SPEECH_REMINDER_BLOCK)


def test_user_followup_uses_target_users_latest_group_utterance() -> None:
    calls: list[dict] = []
    now = {'value': 100.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler, 'STATE_PATH', Path(td) / 'state.json'))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: []))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent_with_target_latest(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        scheduler.schedule_user_followup_after_main_path(
            group_id='1072756612',
            user_id='534612161',
            message_id='m1',
            current_text='Alyx 这个要怎么弄',
        )
        now['value'] = 281.0
        result = scheduler.run_once()

    assert result['followups_submitted'] == 1
    payload = calls[0]
    assert '该用户最后一条发言: 我已经贴脸看那种黑色小大巴车了怎么办，我看里面也没人啊' in payload['current_user_message']
    assert '刚才的主路径消息:' not in payload['current_user_message']
    assert payload['group_user_followup']['scheduled_main_path_text'] == 'Alyx 这个要怎么弄'
    assert payload['group_user_followup']['latest_user_text'] == '我已经贴脸看那种黑色小大巴车了怎么办，我看里面也没人啊'
    message_text = openclaw_persistent_backend._message_text_for_payload(payload)
    assert '【当前任务消息】' in message_text
    assert message_text.count('【猫娘发言提醒】') == 1
    assert message_text.index('【当前任务消息】') < message_text.index('【猫娘发言提醒】')
    assert message_text.rstrip().endswith(openclaw_persistent_backend.CATGIRL_SPEECH_REMINDER_BLOCK)


def test_topic_probe_interval_is_10_to_30_minutes() -> None:
    assert scheduler.TOPIC_PROBE_MIN_SECONDS == 600
    assert scheduler.TOPIC_PROBE_MAX_SECONDS == 1800
    assert scheduler.TOPIC_RECENT_WINDOW_SECONDS == 1800
    assert scheduler.USER_FOLLOWUP_MAX_AGE_SECONDS == 1800


def test_user_followup_cancelled_when_user_continues() -> None:
    calls: list[dict] = []
    now = {'value': 100.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        stack.enter_context(Patch(scheduler, 'STATE_PATH', Path(td) / 'state.json'))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: []))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        scheduler.schedule_user_followup_after_main_path(
            group_id='1072756612',
            user_id='534612161',
            message_id='m1',
            current_text='Alyx 这个要怎么弄',
        )
        now['value'] = 220.0
        scheduler.record_group_activity(group_id='1072756612', user_id='534612161', message_id='m2', text='我继续补充一下')
        now['value'] = 281.0
        result = scheduler.run_once()

    assert result['followups_submitted'] == 0
    assert calls == []


def test_user_followup_expired_after_30_minutes_without_submit() -> None:
    calls: list[dict] = []
    now = {'value': 10_000.0}

    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        state_path = Path(td) / 'state.json'
        state_path.write_text(
            '{"followups":{"1072756612:534612161":{"group_id":"1072756612","user_id":"534612161","message_id":"m-old","current_text":"旧主动对话","scheduled_at":5000,"due_at":5180,"expires_at":8600}}}',
            encoding='utf-8',
        )
        stack.enter_context(Patch(scheduler, 'STATE_PATH', state_path))
        stack.enter_context(Patch(scheduler, '_now', lambda: now['value']))
        stack.enter_context(Patch(scheduler, '_next_topic_due', lambda current=None: 9999.0))
        stack.enter_context(Patch(scheduler, '_group_ids_from_recent_context', lambda: []))
        stack.enter_context(Patch(scheduler, 'get_group_recent_context', lambda gid, limit=16: _recent(gid, now=now['value'])))
        stack.enter_context(Patch(scheduler, 'generate_model_reply', lambda payload, timeout_seconds=30: calls.append(payload) or {'reply_suppressed': True}))
        result = scheduler.run_once()

    assert result['followups_submitted'] == 0
    assert calls == []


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
        result = scheduler.run_once()

    assert result['topic_probes_submitted'] == 1
    payload = calls[0]['payload']
    assert payload['task_type'] == 'group_proactive_topic'
    assert payload['reply_delivery']['mention_from_metadata_user_id'] is False
    assert payload['reply_delivery']['quote_from_metadata_user_id'] is True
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
    assert '接旧话题时 user_id 必须填对应 QQ user_id' in payload['current_user_message']
    assert '开新话题 user_id 留空' in payload['current_user_message']
    assert '在没有合适的接旧话题、开新话题操作时，在 POKE 和 NO_REPLY 两者间随机选择' not in payload['current_user_message']
    assert '判断是否有一个还没有自然收口的话题值得 Alyx 继续追问、扩展或轻轻接话' not in payload['current_user_message']
    assert 'POKE 优先于 NO_REPLY' not in payload['current_user_message']
    assert '动作权重相等' not in payload['current_user_message']
    assert '不要优先偏向 POKE' not in payload['current_user_message']
    assert '更高权重动作' not in payload['current_user_message']
    assert '优先随机轻拍' not in payload['current_user_message']
    assert payload['current_user_message'].count('action_weights:') == 1
    assert 'preferred_poke_user_id:' in payload['current_user_message']
    assert '{sticker}' in openclaw_persistent_backend._message_text_for_payload(payload)
    prompt = payload['current_user_message']
    assert 'QQA 主动找话题 tick' in prompt
    assert '每次只能选择一个动作' in prompt
    assert 'reply 必须精确写 POKE' in prompt
    assert '一级三选一：话题动作 / POKE / NO_REPLY' in prompt
    assert '若选话题动作，再二选一' in prompt
    assert '接旧话题时 user_id 必须填对应 QQ user_id' in prompt
    assert '开新话题 user_id 留空' in prompt
    assert '在没有合适的接旧话题、开新话题操作时，在 POKE 和 NO_REPLY 两者间随机选择' not in prompt
    assert '判断是否有一个还没有自然收口的话题值得 Alyx 继续追问、扩展或轻轻接话' not in prompt
    assert 'POKE 优先于 NO_REPLY' not in prompt
    assert '权重相等' not in prompt
    assert '不要优先偏向 POKE' not in prompt
    assert 'poke 权重高于' not in prompt
    assert '30 分钟内的群消息' in payload['current_user_message']
    assert '1 小时内的群消息' not in payload['current_user_message']
    assert 'user_id 必须填' in prompt
    assert '引用该用户最新群消息发送' in prompt
    assert '不会 @ 用户' in prompt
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
        result = scheduler.run_once()

    assert result['topic_probes_submitted'] == 0
    assert calls == []


def test_mirror_mentions_reply_delivery_before_fallback_speaker() -> None:
    mention_ids = qqma_session_mirror._mention_user_ids(
        {'id': 'out1'},
        {'group_id': '1072756612'},
        {},
        {'speaker_user_id': 'speaker-should-not-win', 'reply_delivery': {'mention_user_ids': ['534612161'], 'mention_sender': True}},
    )
    assert mention_ids == ['534612161']

    metadata_ids = qqma_session_mirror._mention_user_ids(
        {'id': 'out2'},
        {'group_id': '1072756612'},
        {'user_id': '1002'},
        {'speaker_user_id': '', 'reply_delivery': {'mention_from_metadata_user_id': True}},
    )
    assert metadata_ids == ['1002']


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
    test_topic_probe_interval_is_10_to_30_minutes()
    test_user_followup_submits_after_180s_and_mentions_target()
    test_user_followup_uses_target_users_latest_group_utterance()
    test_user_followup_cancelled_when_user_continues()
    test_user_followup_expired_after_30_minutes_without_submit()
    test_topic_probe_uses_group_recent_context_and_allows_metadata_mention()
    test_topic_probe_skips_when_only_old_context_exists()
    test_topic_probe_skips_context_older_than_30_minutes()
    test_mirror_mentions_reply_delivery_before_fallback_speaker()
    test_mirror_accepts_only_allowed_proactive_poke_candidate()
    test_preferred_poke_user_weights_latest_speaker()
    print('OK: QQMA proactive scheduler verified')
