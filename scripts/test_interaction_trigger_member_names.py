"""Group batch identity must not depend on whether one event carries a nickname."""
from __future__ import annotations

from plugins.interaction_trigger import runtime as trigger_runtime


def _prepare(monkeypatch, tmp_path, *, resolver=None):
    monkeypatch.setattr(trigger_runtime, 'STATE_PATH', tmp_path / 'trigger-state.json')
    monkeypatch.setattr(trigger_runtime, '_SELF_USER_IDS_PROVIDER', lambda: {'2267236706'})
    monkeypatch.setattr(trigger_runtime, '_MEMBER_NAME_RESOLVER', resolver)


def test_nickname_memory_fills_events_that_arrive_without_a_username(monkeypatch, tmp_path) -> None:
    _prepare(monkeypatch, tmp_path)
    assert trigger_runtime.record_group_batch_message(
        group_id='111840729', user_id='1460525956', message_id='2141582012',
        text='666这这野猫魔了', username='蓝斯',
    )['recorded'] is True
    assert trigger_runtime.record_group_batch_message(
        group_id='111840729', user_id='295351253', message_id='-256950952',
        text='掉线了我艹',
    )['recorded'] is True

    context = trigger_runtime.recent_unread_context_for_message(
        group_id='111840729', message_id='-256950952',
    )
    names = {row['message_id']: row['username'] for row in context['entries']}
    assert names['2141582012'] == '蓝斯'

    # The second account had no nickname in any event yet, so it still renders
    # without one; it must never borrow someone else's name.
    assert names['-256950952'] == ''
    lines = trigger_runtime._recent_context_prompt_lines('111840729', context)
    assert any('username=蓝斯' in line for line in lines)


def test_cold_miss_resolves_once_and_reuses_the_cache(monkeypatch, tmp_path) -> None:
    calls = []

    def resolver(group_id, user_id):
        calls.append((group_id, user_id))
        return '掉线人'

    _prepare(monkeypatch, tmp_path, resolver=resolver)
    first = trigger_runtime.resolve_member_username('111840729', '295351253')
    second = trigger_runtime.resolve_member_username('111840729', '295351253')
    assert first == '掉线人' and second == '掉线人'
    assert calls == [('111840729', '295351253')]
    assert trigger_runtime.cached_member_username('111840729', '295351253') == '掉线人'


def test_batch_lines_fill_a_missing_username_from_the_resolver(monkeypatch, tmp_path) -> None:
    _prepare(monkeypatch, tmp_path, resolver=lambda group_id, user_id: '掉线人' if user_id == '295351253' else '')
    trigger_runtime.record_group_batch_message(
        group_id='111840729', user_id='295351253', message_id='-256950952', text='掉线了我艹',
    )
    trigger_runtime.record_group_batch_message(
        group_id='111840729', user_id='1460525956', message_id='1185973059', text='图片:[media]',
    )
    context = trigger_runtime.recent_unread_context_for_message(
        group_id='111840729', message_id='1185973059',
    )
    lines = trigger_runtime._recent_context_prompt_lines('111840729', context)
    assert any('user_id=295351253; username=掉线人' in line for line in lines)
    # Unknown members still render, just without a guessed name.
    assert any('user_id=1460525956;' in line for line in lines)


def test_resolution_budget_is_bounded_per_render(monkeypatch, tmp_path) -> None:
    calls = []

    def resolver(group_id, user_id):
        calls.append(user_id)
        return f'name-{user_id}'

    _prepare(monkeypatch, tmp_path, resolver=resolver)
    entries = [
        {'message_id': f'-{index}', 'user_id': f'1000000{index}', 'text': 'x'}
        for index in range(5)
    ]
    trigger_runtime.fill_member_names('111840729', entries, budget=2)
    assert len(calls) == 2
    assert [entry['username'] for entry in entries[:2]] == ['name-10000000', 'name-10000001']
    assert all(entry.get('username', '') == '' for entry in entries[2:])


def test_names_survive_a_state_write_from_an_older_snapshot(monkeypatch, tmp_path) -> None:
    """A tick that read state before the lookup must not drop the new name."""
    _prepare(monkeypatch, tmp_path, resolver=lambda group_id, user_id: '掉线人')
    stale = trigger_runtime._read_state()
    trigger_runtime.resolve_member_username('111840729', '295351253')
    stale['updated_at'] = 'tick'
    trigger_runtime._write_state(stale)
    assert trigger_runtime.cached_member_username('111840729', '295351253') == '掉线人'
    persisted = (tmp_path / 'trigger-state.json').read_text(encoding='utf-8')
    assert '掉线人' in persisted


def test_nickname_from_member_response_normalizes_nested_payloads() -> None:
    assert trigger_runtime.nickname_from_member_response(
        {'body': {'data': {'nickname': '蓝斯'}}}
    ) == '蓝斯'
    assert trigger_runtime.nickname_from_member_response(
        {'data': {'nickname': ' 蓝  斯 '}}
    ) == '蓝 斯'
    assert trigger_runtime.nickname_from_member_response({}) == ''
    assert trigger_runtime.nickname_from_member_response(None) == ''
