from pathlib import Path
from unittest.mock import patch

from alyx_interaction_runtime.app import air_task_runtime, model_backend
from alyx_interaction_runtime.app.air_task_runtime import AirTaskRuntime
from plugins.interaction_trigger import runtime as trigger


def test_reserved_group_context_committed_into_real_model_task(tmp_path, monkeypatch):
    monkeypatch.setattr(trigger, 'STATE_PATH', tmp_path / 'scheduler.json')
    monkeypatch.setattr(trigger, '_SELF_USER_IDS_PROVIDER', lambda: {'999'})
    tasks = AirTaskRuntime(tmp_path / 'tasks.sqlite', model_output_fields_provider=lambda: [])
    monkeypatch.setattr(air_task_runtime, 'get_air_task_runtime', lambda: tasks)
    monkeypatch.setattr(model_backend, 'get_air_task_runtime', lambda: tasks)
    monkeypatch.setattr(model_backend, 'load_config', lambda: {'model_backend': {'mode': 'air_mcp'}})
    try:
        trigger.record_group_batch_message(group_id='123', user_id='10', message_id='-11', text='prior long text', username='First')
        trigger.record_group_batch_message(group_id='123', user_id='20', message_id='-12', text='current text', username='Second')
        reserved = trigger.recent_unread_context_for_message(group_id='123', message_id='-12', account_id='account')
        admission = reserved.pop('_air_admission_id')
        payload = {
            'task_type': 'chat', 'message_id': '-12', 'content': 'current text',
            'current_user_message': 'current text',
            'current_speaker': {'user_id': '20', 'group_id': '123', 'message_id': '-12'},
            'reply_delivery': {'direct_bot_mention': True}, 'group_recent_context': reserved,
            '_openclaw_ingress': {'account_id': 'account'}, '_air_session_id': 'group:123',
            '_air_delivery_context': {'request': {'scene': 'group'}}, '_air_admission_id': admission,
        }
        with patch.dict('os.environ', {'ALYX_MODEL_BACKEND_MODE': 'air_mcp'}):
            result = model_backend.generate_reply(payload, 1)
        assert result['reason'] == 'air_task_pending'
        assert trigger.finish_direct_reservation(group_id='123', message_id='-12', admission_id=admission)['state'] == 'committed'
        task = tasks.claim('account', 'consumer')
        assert task is not None
        assert '_air_admission_id' not in task['payload']
        text = task['payload']['model_request']['content'][0]['text']
        assert '【未读消息】' in text and 'gid=123' in text
        assert 'message_id=-11; uid=10; username=First; role=user; text_json="prior long text"' in text
        assert text.count('current text') == 1
        assert not trigger._read_state()['group_tick_batches']['direct_reservations']
    finally:
        tasks.close()


def test_group_direct_without_qq_id_uses_entry_identity_only(tmp_path, monkeypatch):
    monkeypatch.setattr(trigger, 'STATE_PATH', tmp_path / 'scheduler.json')
    monkeypatch.setattr(trigger, '_SELF_USER_IDS_PROVIDER', lambda: {'999'})
    tasks = AirTaskRuntime(tmp_path / 'tasks.sqlite', model_output_fields_provider=lambda: [])
    monkeypatch.setattr(air_task_runtime, 'get_air_task_runtime', lambda: tasks)
    monkeypatch.setattr(model_backend, 'get_air_task_runtime', lambda: tasks)
    monkeypatch.setattr(model_backend, 'load_config', lambda: {'model_backend': {'mode': 'air_mcp'}})
    try:
        trigger.record_group_batch_message(group_id='123', user_id='10', message_id='-11', text='prior text', username='First')
        trigger.record_group_batch_message(
            group_id='123', user_id='20', message_id='', ingress_event_id='ingress-abc', text='current text', username='Second',
        )
        reserved = trigger.recent_unread_context_for_message(
            group_id='123', message_id='', ingress_event_id='ingress-abc', account_id='account',
        )
        entry_id = reserved.pop('_air_current_entry_id')
        admission = reserved.pop('_air_admission_id')
        assert entry_id and entry_id not in ('ingress-abc', '-11')
        assert [row.get('message_id') or '' for row in reserved['entries']][-1] == ''
        payload = {
            'task_type': 'chat', 'message_id': 'trace-internal', 'content': 'current text',
            'current_user_message': 'current text',
            'current_speaker': {'user_id': '20', 'group_id': '123', 'message_id': '', 'entry_id': entry_id},
            'reply_delivery': {'direct_bot_mention': True, 'quote_message_id': '', 'allowed_reply_targets': []},
            'group_recent_context': reserved,
            '_openclaw_ingress': {'account_id': 'account'}, '_air_session_id': 'group:123',
            '_air_delivery_context': {'request': {'scene': 'group'}}, '_air_admission_id': admission,
        }
        with patch.dict('os.environ', {'ALYX_MODEL_BACKEND_MODE': 'air_mcp'}):
            result = model_backend.generate_reply(payload, 1)
        assert result['reason'] == 'air_task_pending'
        assert trigger.finish_direct_reservation(
            group_id='123', message_id='', admission_id=admission, entry_id=entry_id,
        )['state'] == 'committed'
        task = tasks.claim('account', 'consumer')
        assert task is not None
        text = task['payload']['model_request']['content'][0]['text']
        assert '【未读消息】' in text and 'gid=123' in text
        assert 'message_id=trace-internal' not in text
        assert entry_id not in text
        assert 'message_id=-11; uid=10' in text
        assert text.count('current text') == 1
        assert not trigger._read_state()['group_tick_batches']['direct_reservations']
    finally:
        tasks.close()
