"""Group batch identity must not depend on whether one event carries a nickname."""
from __future__ import annotations

import pytest
from alyx_interaction_runtime.app import air_task_runtime
from plugins.interaction_trigger import runtime as trigger_runtime

@pytest.fixture(autouse=True)
def admission_db(tmp_path, monkeypatch):
    task_runtime = air_task_runtime.AirTaskRuntime(tmp_path / 'admissions.sqlite3')
    monkeypatch.setattr(air_task_runtime, 'get_air_task_runtime', lambda: task_runtime)
    yield task_runtime
    task_runtime.close()

def reserve_context(**kwargs):
    return trigger_runtime.recent_unread_context_for_message(**kwargs, account_id='test-account')

def finish_context(*, group_id, message_id, commit=False):
    reservation = trigger_runtime._read_state()['group_tick_batches']['direct_reservations'][group_id]
    admission = reservation['admission_id']
    if commit:
        air_task_runtime.get_air_task_runtime().submit('test-' + admission, 'test-account', 'session', {}, activate=True, admission_id=admission)
    return trigger_runtime.finish_direct_reservation(group_id=group_id, message_id=message_id, admission_id=admission)



def _prepare(monkeypatch, tmp_path, *, resolver=None):
    monkeypatch.setattr(trigger_runtime, 'STATE_PATH', tmp_path / 'trigger-state.json')
    monkeypatch.setattr(trigger_runtime, '_SELF_USER_IDS_PROVIDER', lambda: {'2267236706'})
    monkeypatch.setattr(trigger_runtime, '_MEMBER_NAME_RESOLVER', resolver)


def test_image_limit_does_not_drop_later_reply_targets(monkeypatch, tmp_path) -> None:
    _prepare(monkeypatch, tmp_path)
    entries = [
        {'message_id': '1', 'user_id': '10001', 'role': 'user', 'text': '图片',
         'source_facts': [{'path': f'/image/{i}', 'media_ref': str(i)} for i in range(trigger_runtime.IMAGE_TOOL_SOURCE_LIMIT)]},
        {'message_id': '2', 'user_id': '10002', 'role': 'user', 'text': '后来消息'},
    ]
    payload = trigger_runtime._topic_payload('111840729', {'entries': entries})
    assert {'user_id': '10002', 'message_id': '2'} in payload['reply_delivery']['allowed_reply_targets']
    assert len(payload['source_facts']) == trigger_runtime.IMAGE_TOOL_SOURCE_LIMIT


def test_only_confirmed_instruction_delivery_is_recorded(monkeypatch, tmp_path) -> None:
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
    _prepare(monkeypatch, tmp_path)
    plugin = InteractionTriggerPlugin()
    payload = {'scene': 'group', 'group_id': '111840729', 'user_id': '2267236706', 'message_id': '-101', 'nickname': 'Alyx', 'text': '指令结果'}
    plugin.on_event({'event_type': 'air.outbound_delivered.v1', 'payload': payload})
    assert reserve_context(group_id='111840729', message_id='-101') == {}
    payload['plugin_metadata'] = {'interaction_trigger': {'instruction_interaction': True}}
    plugin.on_event({'event_type': 'air.outbound_delivered.v1', 'payload': payload})
    rows = reserve_context(group_id='111840729', message_id='-101')['entries']
    assert len(rows) == 1 and rows[0]['role'] == 'assistant'
    plugin.on_event({'event_type': 'air.outbound_delivered.v1', 'payload': payload})
    assert finish_context(group_id='111840729', message_id='-101')['state'] == 'cancelled'
    assert len(reserve_context(group_id='111840729', message_id='-101')['entries']) == 1


def test_delivery_without_qq_id_is_deduped_and_projected(monkeypatch, tmp_path) -> None:
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
    from alyx_interaction_runtime.app.air_model_request import message_text_for_payload
    _prepare(monkeypatch, tmp_path)
    plugin = InteractionTriggerPlugin()
    record = trigger_runtime.record_group_batch_message
    assert record(group_id='1', user_id='10', message_id='11', text='command')['recorded']
    payload = {'scene': 'group', 'group_id': '1', 'user_id': '2267236706', 'message_id': '', 'delivery_id': 'delivery-123', 'nickname': 'Alyx', 'text': '指令结果', 'plugin_metadata': {'interaction_trigger': {'instruction_interaction': True}}}
    event = {'event_type': 'air.outbound_delivered.v1', 'payload': payload}
    assert plugin.on_event(event).to_legacy()['decision']['wrote']
    assert not plugin.on_event(event).to_legacy()['decision']['wrote']
    assert record(group_id='1', user_id='20', message_id='13', text='next')['recorded']
    context = reserve_context(group_id='1', message_id='13')
    assert [row['message_id'] for row in context['entries']] == ['11', '', '13']
    entry = context['entries'][1]
    assert entry['entry_id'].startswith('delivery-') and entry['role'] == 'assistant'
    assert entry['entry_id'] not in context['batch_message_ids']
    payload = {'message_id': '13', 'current_user_message': 'next', 'reply_delivery': {'direct_bot_mention': True}, 'current_speaker': {'group_id': '1', 'user_id': '20', 'message_id': '13'}, 'group_recent_context': context}
    text = message_text_for_payload(payload)
    assert '- entry_id=' + entry['entry_id'] + ';' in text and 'role=assistant' in text
    tick = trigger_runtime._topic_payload('1', context)
    assert any('entry_id=' + entry['entry_id'] in line for line in tick['content'].splitlines())
    assert all(target['message_id'] != entry['entry_id'] for target in tick['reply_delivery']['allowed_reply_targets'])
    assert finish_context(group_id='1', message_id='13', commit=True)['state'] == 'committed'
    assert not plugin.on_event(event).to_legacy()['decision']['wrote']


def test_delivery_only_assistant_survives_count_seal(monkeypatch, tmp_path) -> None:
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
    _prepare(monkeypatch, tmp_path)
    record = trigger_runtime.record_group_batch_message
    for i in range(1, 10):
        assert record(group_id='1', user_id='10', message_id=str(i), text='x')['recorded']
    event = {'event_type': 'air.outbound_delivered.v1', 'payload': {
        'scene': 'group', 'group_id': '1', 'user_id': '2267236706', 'message_id': '',
        'delivery_id': 'abcdef123456', 'text': '完成',
        'plugin_metadata': {'interaction_trigger': {'instruction_interaction': True}},
    }}
    assert InteractionTriggerPlugin().on_event(event).to_legacy()['decision']['wrote']
    batch = trigger_runtime._read_state()['group_tick_batches']['history'][0]
    context = trigger_runtime._batch_recent_context(batch)
    assert len(context['entries']) == 10
    assert context['entries'][-1]['message_id'] == ''
    assert context['entries'][-1]['entry_id'].startswith('delivery-')
    assert len(context['batch_message_ids']) == 9
    assert 'role=assistant; text_json="完成"' in trigger_runtime._topic_payload('1', context)['content']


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

    context = reserve_context(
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
    context = reserve_context(
        group_id='111840729', message_id='1185973059',
    )
    lines = trigger_runtime._recent_context_prompt_lines('111840729', context)
    assert any('uid=295351253; username=掉线人' in line for line in lines)
    # Unknown members still render, just without a guessed name.
    assert any('uid=1460525956;' in line for line in lines)


def test_instruction_reply_order_dedupe_and_group_isolation(monkeypatch, tmp_path) -> None:
    _prepare(monkeypatch, tmp_path)
    record = trigger_runtime.record_group_batch_message
    assert record(group_id='1', user_id='10', message_id='11', text='command')['recorded']
    assert record(group_id='1', user_id='2267236706', message_id='12', text='reply', username='Alyx', role='assistant')['recorded']
    assert record(group_id='1', user_id='20', message_id='13', text='next')['recorded']
    assert record(group_id='2', user_id='30', message_id='14', text='other')['recorded']
    assert record(group_id='1', user_id='2267236706', message_id='12', text='reply', role='assistant')['duplicate']
    assert not record(group_id='1', user_id='2267236706', message_id='15', text='self')['recorded']
    assert not record(group_id='1', user_id='20', message_id='16', text='forged', role='assistant')['recorded']
    context = reserve_context(group_id='1', message_id='13')
    assert [(row['message_id'], row['role']) for row in context['entries']] == [('11', 'user'), ('12', 'assistant'), ('13', 'user')]
    assert any('username=Alyx; role=assistant; text_json="reply"' in line for line in trigger_runtime._recent_context_prompt_lines('1', context))
    import pytest
    with pytest.raises(RuntimeError, match='earlier group batch'):
        reserve_context(group_id='2', message_id='13')
    other = reserve_context(group_id='2', message_id='14')
    assert [row['message_id'] for row in other['entries']] == ['14']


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
