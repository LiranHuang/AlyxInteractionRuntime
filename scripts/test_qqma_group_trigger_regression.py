"""Regression replay for Snowluma group @ and reply-to-bot ingress."""
from __future__ import annotations

import importlib.util
import asyncio
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'alyx_interaction_runtime'
sys.path[:0] = [str(ROOT), str(SERVICE_ROOT)]
from fastapi.testclient import TestClient
from plugins.interaction_trigger.plugin import classify_conversation_trigger
import pytest
from alyx_interaction_runtime.app import air_task_runtime

@pytest.fixture
def admission_db(tmp_path, monkeypatch):
    instance = air_task_runtime.AirTaskRuntime(tmp_path / 'admissions.sqlite3')
    monkeypatch.setattr(air_task_runtime, 'get_air_task_runtime', lambda: instance)
    yield instance
    instance.close()


def test_plugin_owns_private_mentions_and_replies() -> None:
    private = classify_conversation_trigger({'scene': 'private', 'content': 'hi'})
    at = classify_conversation_trigger({'scene': 'group', 'bot_self_id': '10001', 'content': 'hi', 'message_segments': [{'type': 'at', 'data': {'qq': '10001'}}]})
    reply = classify_conversation_trigger({'scene': 'group', 'content': 'hi', 'reply_to_bot': True})
    other = classify_conversation_trigger({'scene': 'group', 'bot_self_id': '10001', 'content': 'hi', 'message_segments': [{'type': 'at', 'data': {'qq': '10002'}}]})
    assert private['triggered'] and at['triggered'] and reply['triggered']
    assert reply['source'] == 'reply_to_bot' and not other['triggered']


def test_private_auto_reply_policy_is_owned_by_trigger_plugin() -> None:
    from alyx_interaction_runtime.app import router

    for text in ('[自动回复] 暂时离开', '【自动 回复】 暂时离开'):
        decision = classify_conversation_trigger({'scene': 'private', 'content': text})
        assert decision['triggered'] and decision['suppress_auto_reply'] is True
        with patch.object(router, '_bot_self_id', return_value='10001'), \
                patch.object(router, '_resolve_router_capability', side_effect=lambda _name, payload: classify_conversation_trigger(payload)), \
                patch.object(router, 'handle_qqma_session_control', side_effect=AssertionError('auto reply entered session control')):
            reply, events = router.handle_message('private', '123', '', text, message_id='auto-reply-test')
        assert reply == '' and any(event['event_type'] == 'private_qq_auto_reply_suppressed' for event in events)
    assert classify_conversation_trigger({'scene': 'private', 'content': '正常私聊'})['suppress_auto_reply'] is False
    assert classify_conversation_trigger({'scene': 'private', 'content': '正常私聊', 'raw_text': '[自动回复] 离开'})['suppress_auto_reply'] is True
    assert classify_conversation_trigger({'scene': 'private', 'content': '[自动回复] 离开', 'raw_text': '正常私聊'})['suppress_auto_reply'] is False
    assert classify_conversation_trigger({'scene': 'group', 'content': '[自动回复] 测试'})['suppress_auto_reply'] is False
    with patch.object(router, '_bot_self_id', return_value='10001'), \
            patch.object(router, '_resolve_router_capability', return_value={'triggered': True}):
        reply, events = router.handle_message('private', '123', '', '正常私聊', message_id='missing-policy-test')
    assert reply == '__NO_REPLY__' and any(event['event_type'] == 'conversation_trigger_unavailable' for event in events)


def test_trigger_plugin_loads_without_business_plugins(monkeypatch) -> None:
    from plugins.interaction_trigger import plugin as trigger_plugin
    from alyx_plugin_sdk import PluginServices

    configured = []
    monkeypatch.setattr(trigger_plugin.proactive_runtime, 'configure', lambda *args, **kwargs: configured.append(kwargs))
    instance = trigger_plugin.InteractionTriggerPlugin()
    instance.setup(PluginServices(service_lookup=lambda _name: None))
    assert configured and set(configured[0]) == {
        'prompt_fragment_collector', 'self_user_ids_provider',
        'model_task_submitter', 'member_name_resolver',
    }
    assert all(value is None for value in configured[0].values())
    assert trigger_plugin.classify_conversation_trigger({'scene': 'private', 'content': 'hi'})['triggered']


def test_trigger_projection_excludes_image_data_without_losing_mentions() -> None:
    from alyx_interaction_runtime.app.mention_rendering import trigger_message_segments, trigger_text_sample

    segments = [{'type': 'at', 'data': {'qq': '10001'}}, {'type': 'text', 'data': {'text': '看图'}}]
    segments += [{'type': 'image', 'data': {'file': 'x' * 100000}} for _ in range(10)]
    projected = trigger_message_segments(segments)
    assert len(projected) == 1
    assert classify_conversation_trigger({'scene': 'group', 'content': '看图', 'message_segments': projected, 'bot_self_id': '10001'})['triggered']
    assert len(segments) == 12
    text = '长' * 100000 + ' @Alyx'
    sample = trigger_text_sample(text)
    assert len(sample) <= 4097 and classify_conversation_trigger({'scene': 'group', 'content': sample})['triggered']


def load_main():
    name = 'alyx_app_main_group_trigger_regression'
    spec = importlib.util.spec_from_file_location(name, ROOT / 'app' / 'main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def replay(main, event: dict) -> tuple[dict, dict]:
    captured: dict = {}
    old = {
        'auth': main.QQ_ADAPTER_RUNTIME.auth.enabled,
        'validate': main.QQ_ADAPTER_RUNTIME.validate_inbound_account,
        'gate': main.group_message_access_decision,
        'handle': main.handle_message,
        'audit': main.audit,
    }
    try:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(lambda self_id: (True, '', {'generation': 1}))
        main.group_message_access_decision = lambda group_id: (True, '')
        audit_events: list[str] = []
        main.audit = lambda event_type, *args, **kwargs: audit_events.append(str(event_type))
        def capture(*args, **kwargs):
            captured['args'] = args
            captured['kwargs'] = kwargs
            return '__NO_REPLY__', []
        main.handle_message = capture
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json=event)
        assert response.status_code == 200, response.text
        for _ in range(30):
            if captured:
                break
            time.sleep(.02)
        assert captured, response.json()
        assert 'snowluma_message_processing_failed' not in audit_events, audit_events
        return response.json(), captured
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(old['auth'])
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(old['validate'])
        main.group_message_access_decision = old['gate']
        main.handle_message = old['handle']
        main.audit = old['audit']


def main_test() -> None:
    main = load_main()
    bot = '2267236706'
    base = {'post_type': 'message', 'message_type': 'group', 'group_id': 111840729,
            'user_id': 534612161, 'self_id': int(bot), 'time': int(time.time()),
            'sender': {'user_id': 534612161, 'nickname': 'tester'}}

    at = {**base, 'message_id': f'replay-at-{time.time_ns()}',
          'raw_message': '[CQ:at,qq=2267236706] hello',
          'message': [{'type': 'at', 'data': {'qq': bot}}, {'type': 'text', 'data': {'text': ' hello'}}]}
    _, captured = replay(main, at)
    assert captured['kwargs']['reply_to_bot_mention'] is False, captured

    class FakeSnowluma:
        def get_msg(self, message_id):
            return {'data': {'message_id': int(message_id), 'sender': {'user_id': int(bot), 'nickname': 'Alyx'}}}
    old_client = main.QQ_ADAPTER_RUNTIME.client
    main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(FakeSnowluma())
    try:
        reply = {**base, 'message_id': f'replay-reply-{time.time_ns()}',
                 'raw_message': '[CQ:reply,id=987654] follow-up',
                 'message': [{'type': 'reply', 'data': {'id': '987654'}},
                             {'type': 'text', 'data': {'text': ' follow-up'}}]}
        _, captured = replay(main, reply)
        assert captured['kwargs']['reply_to_bot_mention'] is True, captured
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(old_client)


def test_non_bot_reply_stays_tick_owned() -> None:
    main = load_main()
    dispatched: list[tuple] = []
    original = {
        'auth': main.QQ_ADAPTER_RUNTIME.auth.enabled,
        'validate': main.QQ_ADAPTER_RUNTIME.validate_inbound_account,
        'gate': main.group_message_access_decision,
        'client': main.QQ_ADAPTER_RUNTIME.client,
        'runtime': main.plugin_runtime,
        'handle': main.handle_message,
        'audit': main.audit,
    }
    try:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(lambda _self_id: (True, '', {'generation': 1}))
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(type('FakeClient', (), {
            'get_msg': lambda _self, _message_id: {'body': {'data': {'user_id': 'not-the-bot'}}},
        })())
        main.group_message_access_decision = lambda _group_id: (True, '')
        main.plugin_runtime = lambda: type('Runtime', (), {
            'resolve_configured_router_capability': lambda self, _name, payload: classify_conversation_trigger(payload),
            'dispatch_configured_admitted_message_action': lambda self, _action, _payload: True,
            'dispatch_configured_admitted_message_ingress_gates': lambda self, _event: None,
            'dispatch_configured_post_normalization_message_gate': lambda self, _gate, _payload: None,
            'resolve_configured_admitted_message_ingress_router': lambda self, _payload: None,
        })()
        main.handle_message = lambda *args, **kwargs: dispatched.append((args, kwargs)) or ('__NO_REPLY__', [])
        main.audit = lambda *args, **kwargs: None
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 111840729,
            'user_id': 534612161, 'self_id': 2267236706, 'message_id': f'non-bot-reply-{time.time_ns()}',
            'time': int(time.time()), 'raw_message': '[CQ:reply,id=987654] follow-up',
            'message': [{'type': 'reply', 'data': {'id': '987654'}}, {'type': 'text', 'data': {'text': ' follow-up'}}],
            'sender': {'user_id': 534612161, 'nickname': 'tester'},
        })
        assert response.status_code == 200, response.text
        assert response.json() == {'accepted': True, 'ignored': True, 'reason': 'non_at_tick_owned'}
        assert dispatched == []
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(original['auth'])
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(original['validate'])
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(original['client'])
        main.group_message_access_decision = original['gate']
        main.plugin_runtime = original['runtime']
        main.handle_message = original['handle']
        main.audit = original['audit']


def test_bot_mention_bypasses_observation_capture_and_keeps_qqma_route() -> None:
    main = load_main()
    captured: list[dict] = []
    dispatched: list[tuple] = []
    original = {
        'auth': main.QQ_ADAPTER_RUNTIME.auth.enabled,
        'validate': main.QQ_ADAPTER_RUNTIME.validate_inbound_account,
        'gate': main.group_message_access_decision,
        'runtime': main.plugin_runtime,
        'handle': main.handle_message,
        'audit': main.audit,
    }
    try:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(lambda _self_id: (True, '', {'generation': 1}))
        main.group_message_access_decision = lambda _group_id: (True, '')
        main.plugin_runtime = lambda: type('Runtime', (), {
            'resolve_configured_router_capability': lambda _self, _name, payload: classify_conversation_trigger(payload),
            'dispatch_configured_admitted_message_action': lambda _self, _action, payload: captured.append(payload) or True,
            'dispatch_configured_admitted_message_ingress_gates': lambda _self, _event: None,
            'dispatch_configured_post_normalization_message_gate': lambda _self, _gate, _payload: None,
        })()
        main.handle_message = lambda *args, **kwargs: dispatched.append((args, kwargs)) or ('__NO_REPLY__', [])
        main.audit = lambda *_args, **_kwargs: None
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 111840729,
            'user_id': 534612161, 'self_id': 2267236706, 'message_id': f'at-no-capture-{time.time_ns()}',
            'time': int(time.time()), 'raw_message': '[CQ:at,qq=2267236706] hello',
            'message': [{'type': 'at', 'data': {'qq': '2267236706'}}, {'type': 'text', 'data': {'text': ' hello'}}],
            'sender': {'user_id': 534612161, 'nickname': 'tester'},
        })
        assert response.status_code == 200, response.text
        assert response.json()['accepted'] is True
        for _ in range(30):
            if dispatched:
                break
            time.sleep(.02)
        assert captured == []
        assert dispatched and dispatched[0][1]['reply_to_bot_mention'] is False
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(original['auth'])
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(original['validate'])
        main.group_message_access_decision = original['gate']
        main.plugin_runtime = original['runtime']
        main.handle_message = original['handle']
        main.audit = original['audit']


def test_router_bot_identity_uses_active_or_configured_account_only(monkeypatch, tmp_path) -> None:
    from alyx_interaction_runtime.app import router
    config = tmp_path / 'snowluma.yaml'
    config.write_text('snowluma: {accounts: {default: {self_id: "10002"}}}\n', encoding='utf-8')
    monkeypatch.setattr(router, 'get_snowluma_adapter_config_path', lambda: config)
    monkeypatch.setattr(router, 'active_snowluma_account_id', lambda: '10001')
    assert router._bot_self_id() == '10001'
    monkeypatch.setattr(router, 'active_snowluma_account_id', lambda: '')
    assert router._bot_self_id() == '10002'
    config.write_text('snowluma: {}\n', encoding='utf-8')
    assert router._bot_self_id() == ''


def test_empty_bot_identity_does_not_trigger_empty_at_segment(monkeypatch) -> None:
    from alyx_interaction_runtime.app import router
    monkeypatch.setattr(router, '_bot_self_id', lambda: '')
    monkeypatch.setattr(router, '_resolve_router_capability', lambda name, payload: classify_conversation_trigger(payload) if name == 'conversation-trigger' else None)
    reply, events = router.handle_message('group', 'u1', 'g1', '普通聊天', message_segments=[{'type': 'at', 'data': {}}])
    assert reply == '__NO_REPLY__'
    assert any(event['event_type'] == 'non_at_group_router_tick_owned' for event in events)


def test_router_assembles_qqma_payload_for_at_and_reply_to_bot() -> None:
    from alyx_interaction_runtime.app import router

    submitted: list[dict] = []
    prompt_contexts: list[dict] = []
    observations: list[tuple[str, dict]] = []
    class SessionRuntime:
        @staticmethod
        def resolve_conversation(account_id, conversation_id):
            assert account_id and conversation_id == 'group:g1'
            return {'session_id': 'group:g1', 'model_override': ''}

    from alyx_plugin_sdk import PluginContext
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
    def collect_prompt(payload):
        prompt_contexts.append(payload)
        result = InteractionTriggerPlugin().on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': 'interaction_trigger.qqma_prompt_fragments.v1', '_alyx_internal_payload': payload,
        })).to_legacy()['decision']
        return {'fragments': [{**item, 'owner': 'interaction_trigger', 'manifest_position': 0} for item in result['fragments']], 'source_facts': []}
    patches = [
        patch.object(router.plugin_runtime(), 'dispatch_configured_admitted_message_observers', side_effect=lambda action, payload: observations.append((action, payload)) or 1),
        patch.object(router, '_bot_self_id', return_value='2267236706'),
        patch.object(router, 'collect_qqma_prompt_contributions', collect_prompt),
        patch.object(router, 'has_access', lambda _user_id: False, create=True),
        patch.object(router, 'is_feature_enabled', lambda _group_id, _feature: False, create=True),
        patch.object(router, 'check_rate_limit', lambda *args, **kwargs: True, create=True),
        patch.object(router, 'get_recent', lambda *args, **kwargs: [], create=True),
        patch.object(router, '_record_user_seen', lambda *args, **kwargs: None, create=True),
        patch.object(router, '_append_conversation_turn', lambda *args, **kwargs: None),
        patch.object(router, '_emit_plugin_event', lambda *args, **kwargs: []),
        patch.object(router, 'handle_qqma_session_control', lambda *args, **kwargs: None),
        patch.object(router, '_dispatch_fail_closed_terminal_commands', lambda *args, **kwargs: None),
        patch.object(router, '_dispatch_admitted_message_terminal_handlers', lambda *args, **kwargs: None),
        patch.object(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None),
        patch.object(router, '_read_group_member_identity_for_prompt', lambda *args, **kwargs: {}),
        patch.object(router, '_route_plugins', lambda *args, **kwargs: None, create=False),
        patch.object(router, '_request_plugin_decision', lambda *args, **kwargs: None, create=False),
        patch.object(router, '_resolve_router_capability', lambda name, payload: classify_conversation_trigger(payload) if name == 'conversation-trigger' else ({'task_type': 'knowledge_native'} if name == 'message-task-classification' and '铁血' in payload.get('content', '') else None)),
        patch.object(router, 'should_async', lambda *args, **kwargs: (False, 'chat', 'group:g1', False), create=True),
        patch.object(router, 'try_acquire', lambda *args, **kwargs: True, create=True),
        patch.object(router, 'release', lambda *args, **kwargs: None, create=True),
        patch.object(router, '_resolve_quoted_message', lambda *args, **kwargs: (None, [], [])),
        patch.object(router, 'build_manager_payload', lambda **kwargs: {'task_type': 'chat', 'content': kwargs.get('content', '')}, create=True),
        patch('alyx_interaction_runtime.app.air_task_runtime.get_air_task_runtime', lambda: SessionRuntime()),
        patch.object(router, 'generate_model_reply', lambda payload, timeout_seconds=20: submitted.append({'payload': payload, 'timeout_seconds': timeout_seconds}) or {
            'reply': '', 'reply_suppressed': True, 'reason': 'air_task_pending',
            'backend_used': 'air_mcp', 'task_id': 'task-1', 'session_key': 'group:g1',
        }, create=True),
    ]
    cases = [
        ('at', [{'type': 'at', 'data': {'qq': '2267236706'}}], False),
        ('reply', [{'type': 'reply', 'data': {'id': '987654'}}], True),
    ]
    for label, segments, reply_to_bot_mention in cases:
        inbound_id = '-660845153' if label == 'at' else '-660845154'
        with ExitStack() as stack:
            for patched in patches:
                stack.enter_context(patched)
            reply, events = router.handle_message(
                'group', 'u1', 'g1', f'{label} 铁血 hello', message_id=inbound_id, raw_text=f'{label} 铁血 hello',
                message_segments=segments, reply_to_bot_mention=reply_to_bot_mention,
                account_id='2267236706',
            )
        assert reply == '__NO_REPLY__', (reply, repr(events))
        assert submitted[-1]['payload']['content'] == f'{label} 铁血 hello'
        assert submitted[-1]['payload']['task_type'] == 'knowledge_native'
        assert submitted[-1]['payload']['_air_session_id'] == 'group:g1'
        assert submitted[-1]['payload']['_air_delivery_context']['request']['scene'] == 'group'
        assert any(item['event_type'] == 'air_task_queued' for item in events)
        assert prompt_contexts[-1]['reply_delivery']['direct_bot_mention'] is True
        assert prompt_contexts[-1]['reply_delivery']['allowed_reply_targets'] == [{
            'user_id': 'u1', 'message_id': inbound_id,
        }]
        assert prompt_contexts[-1]['current_speaker']['message_id'] == inbound_id
        from alyx_interaction_runtime.app.air_model_request import message_text_for_payload
        assert f'message_id={inbound_id}' in message_text_for_payload(submitted[-1]['payload'])
        assert observations[-1][0] == 'observed-conversation-message'
        assert observations[-1][1]['message_id'] == inbound_id

    count = len(observations)
    with ExitStack() as stack:
        for patched in patches:
            stack.enter_context(patched)
        stack.enter_context(patch.object(router, '_route_plugins', return_value={'handled': True, 'reply': 'plugin reply'}))
        reply, _ = router.handle_message('group', 'u1', 'g1', '@Alyx help', message_id='-660845155',
                                         message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert reply == 'plugin reply' and len(observations) == count + 1
    assert observations[-1][0] == 'observed-conversation-message'
    assert observations[-1][1]['message_id'] == '-660845155'


def test_trigger_observes_group_messages_without_memory_plugin(monkeypatch) -> None:
    from alyx_plugin_sdk import PluginContext
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin

    plugin = InteractionTriggerPlugin()
    rows = []
    monkeypatch.setattr(plugin, 'prepare_inbound_image_sources', lambda *args, **kwargs: ([], []))
    monkeypatch.setattr(plugin, 'record_group_batch_message', lambda **kwargs: rows.append(kwargs) or {'recorded': True})
    payload = {'group_id': '1149589927', 'user_id': '123456', 'message_id': '-660845153',
               'raw_text': '@Alyx hello', 'self_id': '2267236706', 'message_segments': [],
               'sender_card': 'M团 LeonYellow', 'display_name': 'M团 LeonYellow', 'nickname': 'LeonYellow'}
    result = plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': 'interaction_trigger.group_observation.v1', '_alyx_internal_payload': payload,
    })).to_legacy()
    assert result['decision'] == {'outcome': 'success', 'wrote': True}
    assert rows[0]['message_id'] == '-660845153' and rows[0]['group_id'] == '1149589927'
    assert rows[0]['username'] == 'LeonYellow'
    payload.update({'raw_text': 'second', 'nickname': '', 'display_name': 'Derived Name', 'sender_card': 'M团 Group Card'})
    plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': 'interaction_trigger.group_observation.v1', '_alyx_internal_payload': payload,
    }))
    assert rows[1]['username'] == ''
    payload['raw_text'] = 'password: private'
    plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': 'interaction_trigger.group_observation.v1', '_alyx_internal_payload': payload,
    }))
    assert len(rows) == 2
    payload['raw_text'] = 'hello'
    plugin.config = {'scope': {'default': 'disabled', 'enabled_groups': [], 'disabled_groups': []}}
    result = plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': 'interaction_trigger.group_observation.v1', '_alyx_internal_payload': payload,
    })).to_legacy()
    assert result['decision']['wrote'] is False and len(rows) == 2


def test_direct_mention_projects_prior_trigger_batch_as_recent_unread(monkeypatch, tmp_path, admission_db) -> None:
    from alyx_plugin_sdk import PluginContext
    from plugins.interaction_trigger import runtime as trigger_runtime
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin

    monkeypatch.setattr(trigger_runtime, 'STATE_PATH', tmp_path / 'trigger-state.json')
    monkeypatch.setattr(trigger_runtime, '_SELF_USER_IDS_PROVIDER', lambda: {'2267236706'})

    assert trigger_runtime.record_group_batch_message(
        group_id='1149589927', user_id='123456789', message_id='-1001', text='前一条普通群消息', username='LeonYellow',
    )['recorded'] is True
    assert trigger_runtime.record_group_batch_message(
        group_id='1149589927', user_id='987654321', message_id='-1002', text='@Alyx 当前问题',
    )['recorded'] is True

    projection = trigger_runtime.recent_unread_context_for_message(
        group_id='1149589927', message_id='-1002', account_id='test-account',
    )
    assert [row['message_id'] for row in projection['entries']] == ['-1001', '-1002']

    result = InteractionTriggerPlugin().on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': 'interaction_trigger.qqma_prompt_fragments.v1',
        '_alyx_internal_payload': {
            'task_type': 'chat',
            'message_id': '-1002',
            'group': {'group_id': '1149589927'},
            'current_speaker': {'group_id': '1149589927', 'message_id': '-1002'},
            'reply_delivery': {'direct_bot_mention': True},
            'group_recent_context': projection,
        },
    })).to_legacy()['decision']
    assert not any(item['slot'] == 'tick_batch_context' for item in result['fragments'])
    from alyx_interaction_runtime.app.air_model_request import message_text_for_payload
    rendered = message_text_for_payload({
        'current_user_message': '@Alyx 当前问题', 'message_id': '-1002',
        'current_speaker': {'user_id': '987654321', 'group_id': '1149589927'},
        'reply_delivery': {'direct_bot_mention': True}, 'group_recent_context': projection,
    })
    assert '【未读消息】' in rendered
    assert 'uid=123456789; username=LeonYellow; role=user; text_json="前一条普通群消息"' in rendered
    assert rendered.count('@Alyx 当前问题') == 1
    assert 'message_id=-1001' in rendered

    non_direct = InteractionTriggerPlugin().on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': 'interaction_trigger.qqma_prompt_fragments.v1',
        '_alyx_internal_payload': {
            'task_type': 'chat',
            'message_id': '-1002',
            'group': {'group_id': '1149589927'},
            'reply_delivery': {'direct_bot_mention': False},
        },
    })).to_legacy()['decision']
    assert all(item['slot'] != 'tick_batch_context' for item in non_direct['fragments'])


def test_direct_turn_consumes_unread_prefix_after_admission(monkeypatch, tmp_path, admission_db) -> None:
    from plugins.interaction_trigger import runtime as trigger_runtime

    monkeypatch.setattr(trigger_runtime, 'STATE_PATH', tmp_path / 'consumed-trigger-state.json')
    monkeypatch.setattr(trigger_runtime, '_SELF_USER_IDS_PROVIDER', lambda: {'2267236706'})
    for message_id, text in (('-3001', '旧消息'), ('-3002', '@Alyx 当前问题'), ('-3003', '稍后消息')):
        assert trigger_runtime.record_group_batch_message(
            group_id='1149589927', user_id='123456789', message_id=message_id, text=text,
        )['recorded'] is True

    projection = trigger_runtime.recent_unread_context_for_message(group_id='1149589927', message_id='-3002', account_id='test-account')
    admission = projection['_air_admission_id']
    admission_db.submit('direct-test', 'test-account', 'session', {}, activate=True, admission_id=admission)
    consumed = trigger_runtime.finish_direct_reservation(group_id='1149589927', message_id='-3002', admission_id=admission)
    assert consumed['state'] == 'committed'
    # The old message is no longer in the unread queue. A later pending row
    # makes an untracked direct request ambiguous, so it must not bypass it.
    import pytest
    with pytest.raises(RuntimeError, match='earlier group batch not submitted'):
        trigger_runtime.recent_unread_context_for_message(
            group_id='1149589927', message_id='-3002',
        )
    projection = trigger_runtime.recent_unread_context_for_message(
        group_id='1149589927', message_id='-3003', account_id='test-account',
    )
    assert [row['message_id'] for row in projection['entries']] == ['-3003']


def test_direct_mention_projection_survives_count_seal(monkeypatch, tmp_path, admission_db) -> None:
    from plugins.interaction_trigger import runtime as trigger_runtime

    monkeypatch.setattr(trigger_runtime, 'STATE_PATH', tmp_path / 'sealed-trigger-state.json')
    monkeypatch.setattr(trigger_runtime, '_SELF_USER_IDS_PROVIDER', lambda: {'2267236706'})
    for index in range(10):
        result = trigger_runtime.record_group_batch_message(
            group_id='1149589927',
            user_id=str(123456780 + index),
            message_id=str(-2000 - index),
            text=f'message {index}',
        )
        assert result['recorded'] is True

    projection = trigger_runtime.recent_unread_context_for_message(
        group_id='1149589927', message_id='-2009', account_id='test-account',
    )
    assert len(projection['entries']) == 10
    assert projection['entries'][-1]['message_id'] == '-2009'
    assert projection['batch_seal']['seal_reason'] == 'count_10'


def test_declared_group_observation_dispatch_reaches_trigger_without_memory() -> None:
    from alyx_plugin_runtime.plugin_host import PluginHost
    from alyx_plugin_sdk import PluginManifest
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin

    actions = [{'action': action, 'operation': 'interaction_trigger.group_observation.v1', 'receipt': 'wrote_boolean'}
               for action in ('observed-group-message', 'observed-conversation-message')]
    manifest = PluginManifest(name='interaction_trigger', module='plugins.interaction_trigger', config={'admitted_message_actions': actions})
    trigger = InteractionTriggerPlugin()
    records = []
    trigger.prepare_inbound_image_sources = lambda *args, **kwargs: ([], [])
    trigger.record_group_batch_message = lambda **kwargs: records.append(kwargs) or {'recorded': True}
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': trigger, 'name': 'interaction_trigger', 'priority': 59})()]
    payload = {'group_id': '1149589927', 'user_id': '123456', 'message_id': '-660845153', 'raw_text': 'hello'}
    assert host.dispatch_configured_admitted_message_observers('observed-group-message', payload) == 1
    assert host.dispatch_configured_admitted_message_observers('observed-conversation-message', payload) == 1
    assert [record['message_id'] for record in records] == ['-660845153', '-660845153']


def test_admin_smoke_uses_explicit_identity_and_rejects_missing_identity() -> None:
    from fastapi import HTTPException
    main = load_main()
    calls = []
    class Request:
        def __init__(self, body): self.body = body
        async def json(self): return self.body
    with patch.object(main, 'ensure_admin_request', lambda _request: None), \
         patch.object(main, 'handle_message', lambda *args, **kwargs: calls.append((args, kwargs)) or ('ok', [])), \
         patch.object(main, 'runtime_from_events', lambda *_args: {}), \
         patch.object(main, 'staging_outbound_dry_run', lambda: True):
        for body in ({'content': 'hello'}, {'user_id': ''}, {'user_id': True}, []):
            try:
                asyncio.run(main.admin_smoke_test(Request(body)))
            except HTTPException as exc:
                assert exc.status_code == 400
            else:
                raise AssertionError('missing or invalid identity accepted')
        assert not calls
        result = asyncio.run(main.admin_smoke_test(Request({'user_id': 'example-user', 'content': 'hello'})))
        assert calls[0][0][1] == 'example-user' and result['reply'] == 'ok'


if __name__ == '__main__':
    test_plugin_owns_private_mentions_and_replies()
    test_private_auto_reply_policy_is_owned_by_trigger_plugin()
    test_trigger_projection_excludes_image_data_without_losing_mentions()
    main_test()
    test_non_bot_reply_stays_tick_owned()
    test_bot_mention_bypasses_observation_capture_and_keeps_qqma_route()
    test_router_assembles_qqma_payload_for_at_and_reply_to_bot()
    print('OK: group @ and reply-to-bot enter QQMA dispatch')

def test_group_turn_without_account_ignores_internal_entry_identity(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import router, state
    monkeypatch.setattr(state, 'STATE_PATH', tmp_path / 'state.json')
    monkeypatch.setattr(router, 'shared_dispatch_configured_admitted_message_action', lambda *_a, **_k: False)
    # Group turns have no account-scoped private history: an ingress identity
    # must never make the group turn fail closed.
    router._append_conversation_turn(
        '1001', '1072756612', 'user', '@Alyx 测试', message_id='525381007',
        alyx_message_id='525381007', account_id='', entry_id='ingress-probe', display_name='tester',
    )
    assert state.get_recent('1001', '1072756612')[-1]['content'] == '@Alyx 测试'
    assert router._record_plugin_instruction_interaction(
        {'qqma_unread_instruction_interaction': True}, user_id='1001', group_id='',
        user_text='probe', message_id=None, account_id=None, entry_id='ingress-probe',
    ) is False
