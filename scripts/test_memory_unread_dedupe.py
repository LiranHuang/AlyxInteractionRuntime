from plugins.memory import user_recent_context as context


def test_identical_deliveries_do_not_collapse_distinct_messages(tmp_path, monkeypatch):
    monkeypatch.setattr(context, 'get_qqmanager_memory_root', lambda: tmp_path)
    def add(message_id):
        return context.record_user_recent_context('12345', group_id='', scene='private', role='assistant', text='相同回复', message_id=message_id, instruction_interaction=True)
    assert add('101')
    assert add('102')
    assert not add('102')
    assert add('')
    assert add('')
    entries = context.get_user_recent_context('12345', limit=10)['entries']
    assert len(entries) == 4
    assert [entry.get('message_id', '') for entry in entries] == ['101', '102', '', '']
