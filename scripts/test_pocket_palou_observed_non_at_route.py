#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import router


def _patch_router_basics(monkeypatch):
    monkeypatch.setattr(router, 'has_access', lambda user_id: True)
    monkeypatch.setattr(router, 'check_rate_limit', lambda *a, **k: True)
    monkeypatch.setattr(router, 'get_recent', lambda *a, **k: [])
    monkeypatch.setattr(router, '_record_user_seen', lambda *a, **k: None)
    monkeypatch.setattr(router, 'append_group_memory', lambda *a, **k: True)
    monkeypatch.setattr(router, 'load_user_profile', lambda uid: {'user_id': str(uid), 'groups_seen': {}, 'consolidation': {}})
    monkeypatch.setattr(router, 'summarize_user_profile', lambda *a, **k: '')
    monkeypatch.setattr(router, 'get_group_recent_context', lambda *a, **k: {'path': '', 'entries': []})
    monkeypatch.setattr(router, 'get_affinity_context', lambda *a, **k: {'level': 'neutral'})
    monkeypatch.setattr(router, 'record_user_recent_context', lambda *a, **k: None)
    monkeypatch.setattr(router.wotb_stats, '_looks_like_wotb_command', lambda *a, **k: False)
    monkeypatch.setattr(router, 'generate_model_reply', lambda *a, **k: {'reply': '', 'reply_suppressed': True})


def test_group_766_non_at_pocket_palou_help_uses_local_help_before_tick_skip(monkeypatch):
    _patch_router_basics(monkeypatch)
    monkeypatch.setattr(router, 'skill_route', lambda *a, **k: None)

    reply, events = router.handle_message(
        'group',
        '534612161',
        '766842021',
        'help 口袋帕佬',
        message_id='observed-palou-help',
        display_name='Leon',
        raw_text='help 口袋帕佬',
        raw_message_id='123456790',
    )

    assert reply != '__NO_REPLY__'
    assert '【口袋帕佬】' in reply
    handled = next(e for e in events if e.get('event_type') == 'observed_non_at_direct_local_command_handled')
    assert handled['payload']['route'] == 'help'
    assert not any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)


def test_group_766_non_at_pocket_palou_skill_uses_local_skill_before_tick_skip(monkeypatch):
    _patch_router_basics(monkeypatch)
    skill_calls: list[dict] = []
    monkeypatch.setattr(
        router,
        'skill_route',
        lambda text, ctx: skill_calls.append({'text': text, 'ctx': ctx}) or {'handled': True, 'reply': '口袋帕佬状态'},
    )

    reply, events = router.handle_message(
        'group',
        '534612161',
        '766842021',
        '口袋帕佬',
        message_id='observed-palou-status',
        display_name='Leon',
        raw_text='口袋帕佬',
        raw_message_id='123456791',
    )

    assert reply == '口袋帕佬状态'
    assert len(skill_calls) == 1
    assert skill_calls[0]['text'] == '口袋帕佬'
    assert skill_calls[0]['ctx']['scene'] == 'group'
    assert skill_calls[0]['ctx']['group_id'] == '766842021'
    handled = next(e for e in events if e.get('event_type') == 'observed_non_at_direct_local_command_handled')
    assert handled['payload']['route'] == 'skill'
    assert not any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)


def test_group_non_at_ordinary_chat_still_tick_owned(monkeypatch):
    _patch_router_basics(monkeypatch)
    monkeypatch.setattr(router, 'skill_route', lambda *a, **k: None)

    reply, events = router.handle_message(
        'group',
        '534612161',
        '766842021',
        '这是一条普通群聊消息，不应该触发本地技能',
        message_id='observed-ordinary',
        display_name='Leon',
        raw_text='这是一条普通群聊消息，不应该触发本地技能',
        raw_message_id='123456792',
    )

    assert reply == '__NO_REPLY__'
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)
    assert not any(e.get('event_type') == 'observed_non_at_direct_local_command_handled' for e in events)
