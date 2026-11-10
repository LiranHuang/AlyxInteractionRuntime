"""Private router -> model backend -> real SQLite admission regression tests."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys

import pytest


@pytest.fixture(autouse=True)
def isolate_process(request):
    if os.environ.get('AIR_PRIVATE_INTEGRATION_CHILD') == '1':
        return
    env = dict(os.environ, AIR_PRIVATE_INTEGRATION_CHILD='1')
    result = subprocess.run([sys.executable, '-m', 'pytest', request.node.nodeid, '-q'], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    pytest.skip('executed in isolated subprocess')


@pytest.fixture
def harness(tmp_path, monkeypatch):
    # The router imports the plugin dispatcher eagerly; give it an inert isolated root.
    root = tmp_path / 'runtime'
    root.mkdir()
    for name in ('alyx-runtime.runtime-config.yaml', 'alyx-runtime.bridge.yaml', 'snowluma.yaml', 'plugins.yaml'):
        (root / name).write_text('{}\n', encoding='utf-8')
    monkeypatch.setenv('ALYX_RUNTIME_ROOT', str(root))
    monkeypatch.setenv('ALYX_MODEL_BACKEND_MODE', 'air_mcp')
    from alyx_interaction_runtime.app import router, state, model_backend, air_task_runtime
    monkeypatch.setattr(state, 'STATE_PATH', tmp_path / 'state.json')
    runtime = air_task_runtime.AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
    monkeypatch.setattr(air_task_runtime, 'get_air_task_runtime', lambda: runtime)
    monkeypatch.setattr(model_backend, 'get_air_task_runtime', lambda: runtime)
    monkeypatch.setattr(model_backend, '_log', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_bot_self_id', lambda: 'bot')
    monkeypatch.setattr(router, '_resolve_router_capability', lambda name, payload: {'triggered': True, 'suppress_auto_reply': False} if name == 'conversation-trigger' else None)
    monkeypatch.setattr(router, 'load_config', lambda: {})
    monkeypatch.setattr(router, 'is_leader_or_above', lambda *_a: False)
    monkeypatch.setattr(router, 'handle_qqma_session_control', lambda **_k: None)
    monkeypatch.setattr(router, '_dispatch_fail_closed_terminal_commands', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_dispatch_admitted_message_terminal_handlers', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_resolve_pre_qqma_terminal_command', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_append_forward_records_context', lambda content, raw, *_a, **_k: (content, raw, '', []))
    monkeypatch.setattr(router, '_route_plugins', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_record_user_seen', lambda *_a, **_k: None)
    monkeypatch.setattr(router, 'shared_dispatch_configured_admitted_message_action', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_emit_plugin_event', lambda *_a, **_k: [])
    monkeypatch.setattr(router, 'should_async', lambda *_a, **_k: (False, 'chat', 'private:u', False))
    monkeypatch.setattr(router, 'check_rate_limit', lambda *_a, **_k: True)
    monkeypatch.setattr(router, 'try_acquire', lambda *_a: True)
    monkeypatch.setattr(router, 'release', lambda *_a: None)
    monkeypatch.setattr(router, '_handle_private_turn_entitlement', lambda *_a, **_k: (True, '', {'prompt_context': {}, 'delivery_effect': None}))
    monkeypatch.setattr(router, '_configured_direct_turn_directive', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_group_session_refusal', lambda *_a, **_k: None)
    monkeypatch.setattr(router, 'build_manager_payload', lambda **kw: {'task_type': 'chat', 'content': kw['content']})
    monkeypatch.setattr(router, 'collect_qqma_prompt_context', lambda _p: ({}, {}))
    monkeypatch.setattr(router, 'collect_qqma_execution_profile', lambda _p: {'message_mode': 'current_user_message'})
    monkeypatch.setattr(router, 'collect_qqma_identity_augmentation', lambda _p: {})
    monkeypatch.setattr(router, 'collect_qqma_prompt_contributions', lambda _p: {'fragments': [], 'source_facts': []})
    monkeypatch.setattr(router, '_prepare_image_source_batch', lambda *_a, **_k: ([], [], [], []))
    monkeypatch.setattr(router, '_attach_image_tool_sources_to_payload', lambda payload, **_k: payload)
    monkeypatch.setattr(router, 'generate_model_reply', model_backend.generate_reply)
    yield router, state, runtime
    runtime.close()


def test_characterize_group_missing_id_and_delivery_event_failure(harness, monkeypatch, tmp_path):
    from alyx_interaction_runtime.app import outbound_service as outbound
    from plugins.interaction_trigger import runtime as trigger
    monkeypatch.setattr(trigger, 'STATE_PATH', tmp_path / 'trigger.json')
    monkeypatch.setattr(trigger, '_SELF_USER_IDS_PROVIDER', lambda: {'2267236706'})
    result = trigger.record_group_batch_message(group_id='1', user_id='10', message_id='', text='command')
    assert result['recorded'] is False and result['reason'] == 'excluded_or_missing_id'
    audits, sends = [], []
    class Transport:
        def send_group_msg(self, *a, **_k):
            sends.append(a)
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': '202'}}}
    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *_a, **_k: ('qqbot', Transport()))
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_PATH', tmp_path / 'group-dedupe.json')
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_LOCK_PATH', tmp_path / 'group-dedupe.lock')
    monkeypatch.setattr(outbound, 'group_message_access_decision', lambda *_a: (True, ''))
    monkeypatch.setattr(outbound, 'get_bot_identity', lambda: {'self_id': '2267236706'})
    monkeypatch.setattr(outbound, 'emit_plugin_event', lambda *_a: (_ for _ in ()).throw(OSError('synthetic')))
    monkeypatch.setattr(outbound, 'audit', lambda *a, **k: audits.append((a, k)))
    result = outbound.send_group_text('1', 'group-result', source='router_reply', context={'plugin_event_metadata': {'interaction_trigger': {'instruction_interaction': True}}})
    assert result['success'] is True and len(sends) == 1
    assert any(a[0][0] == 'outbound_context_event_failed' for a in audits)
    assert not trigger.STATE_PATH.exists()
    outbound.send_group_text('1', 'group-result', source='router_reply', context={})
    assert len(sends) == 1


def test_characterize_instruction_missing_or_non_opted_in(harness, monkeypatch):
    from alyx_interaction_runtime.app import outbound_service as outbound
    router, state, _runtime = harness
    monkeypatch.setattr(outbound, 'append_turn', state.append_turn)
    monkeypatch.setattr(outbound, 'emit_plugin_event', lambda *_a: None)
    monkeypatch.setattr(outbound, 'audit', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_route_plugins', lambda *_a, **_k: {'handled': True, 'reply': 'answer', 'qqma_unread_instruction_interaction': True, 'qqma_unread_instruction_reply': True})
    reply, events = router.handle_message('private', 'u', '', 'command-no-id', account_id='a')
    assert reply == 'answer' and any(e['event_type'] == 'private_instruction_reply' for e in events)
    outbound._record_private_outbound_delivery('u', reply, body={'data': {'message_id': '100'}}, source='router_reply', context={'private_instruction_reply': True, 'private_instruction_account_id': 'a'})
    assert [(r['role'], r['text']) for r in state.private_unread_instruction_turns('u', account_id='a')] == [('assistant', 'answer')]
    # A plugin that stays silent about unread memory is still an instruction
    # interaction; only an explicit opt-out (secret flows) may suppress it.
    monkeypatch.setattr(router, '_route_plugins', lambda *_a, **_k: {'handled': True, 'reply': 'unmarked-answer'})
    reply, events = router.handle_message('private', 'v', '', 'unmarked-command', message_id='101', account_id='a')
    assert reply == 'unmarked-answer' and any(e['event_type'] == 'private_instruction_reply' for e in events)
    outbound._record_private_outbound_delivery('v', reply, body={'data': {'message_id': '102'}}, source='router_reply', context={'private_instruction_reply': True, 'private_instruction_account_id': 'a'})
    assert [(r['role'], r['text']) for r in state.private_unread_instruction_turns('v', account_id='a')] == [
        ('user', 'unmarked-command'), ('assistant', 'unmarked-answer'),
    ]
    monkeypatch.setattr(router, '_route_plugins', lambda *_a, **_k: {
        'handled': True, 'reply': 'secret-flow',
        'qqma_unread_instruction_interaction': False, 'qqma_unread_instruction_reply': False,
    })
    reply, events = router.handle_message('private', 'w', '', 'account\npassword', message_id='103', account_id='a')
    assert reply == 'secret-flow' and not any(e['event_type'] == 'private_instruction_reply' for e in events)
    assert state.private_unread_instruction_turns('w', account_id='a') == []


def test_characterize_delivered_but_failed_state_write(harness, monkeypatch, tmp_path):
    from alyx_interaction_runtime.app import outbound_service as outbound
    router, state, _runtime = harness
    calls, events, audits = [], [], []
    class Transport:
        def send_private_msg(self, *args, **kwargs):
            calls.append(args)
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': '200'}}}
    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *_a, **_k: ('qqbot', Transport()))
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_PATH', tmp_path / 'dedupe.json')
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_LOCK_PATH', tmp_path / 'dedupe.lock')
    monkeypatch.setattr(outbound, 'private_message_access_decision', lambda: (True, ''))
    monkeypatch.setattr(outbound, 'reply_has_sticker_tokens', lambda _text: False)
    real_once = state.append_private_outbound_once
    monkeypatch.setattr(state, 'append_private_outbound_once',
                        lambda *_a, **_k: (_ for _ in ()).throw(OSError('synthetic failure')))
    monkeypatch.setattr(outbound, 'emit_plugin_event', lambda *a: events.append(a))
    monkeypatch.setattr(outbound, 'audit', lambda *a, **k: audits.append((a, k)))
    context = {'private_instruction_reply': True, 'private_instruction_account_id': 'a'}
    result = outbound.send_private_reply('u', 'delivered', source='router_reply', context=context)
    assert result['success'] is True and len(calls) == 1
    assert any(a and a[0] == 'private_conversation_outbound_write_failed' for a, _ in audits)
    assert state.private_unread_instruction_turns('u', account_id='a') == []
    # The reply was already delivered externally; retrying must only re-book it,
    # never resend, and the real carrier key makes the booking idempotent.
    monkeypatch.setattr(state, 'append_private_outbound_once', real_once)
    outbound.send_private_reply('u', 'delivered', source='router_reply', context=context)
    outbound._record_private_outbound_delivery('u', 'delivered', body={'data': {'message_id': '200'}},
                                               source='router_reply', context=context)
    rows = state.private_unread_instruction_turns('u', account_id='a')
    assert [(row['role'], row['text']) for row in rows] == [('assistant', 'delivered')]


def test_group_instruction_pair_does_not_split_after_nine_messages(harness, monkeypatch, tmp_path):
    from plugins.interaction_trigger import runtime as trigger
    monkeypatch.setattr(trigger, 'STATE_PATH', tmp_path / 'trigger.json')
    monkeypatch.setattr(trigger, '_SELF_USER_IDS_PROVIDER', lambda: {'2267236706'})
    for i in range(1, 10):
        assert trigger.record_group_batch_message(group_id='1', user_id='10', message_id=str(i), text=f'ordinary-{i}')['recorded']
    assert trigger.record_group_instruction_pair(group_id='1', user_id='10', message_id='10', user_text='/status', assistant_text='status result', delivery_id='delivery10')['recorded']
    snapshot = trigger._read_state()['group_tick_batches']
    history = snapshot['history']
    pending = snapshot['groups']['1']['pending']
    assert [r['text'] for r in history[-1]['messages']] == [f'ordinary-{i}' for i in range(1, 10)]
    assert [(r['role'], r['text']) for r in pending] == [('user', '/status'), ('assistant', 'status result')]
    assert pending[0]['instruction_pair'] == pending[1]['instruction_pair']
    for i in range(11, 19):
        assert trigger.record_group_batch_message(group_id='1', user_id='10', message_id=str(i), text=f'ordinary-{i}')['recorded']
    rows = trigger._read_state()['group_tick_batches']['history'][-1]['messages']
    assert [(r['role'], r['text']) for r in rows[:2]] == [('user', '/status'), ('assistant', 'status result')]


def test_reproduce_credential_collection_prewrite(harness, monkeypatch):
    from alyx_plugin_sdk import PluginContext, PluginServices
    from plugins.arsenal import plugin as arsenal
    router, state, _runtime = harness
    secret = 'sample-account\nDummySecret123!'
    captures = []
    monkeypatch.setattr(arsenal.ironblood_arsenal, '_session', lambda _uid: {'step': 'collect_credentials'})
    monkeypatch.setattr(arsenal.ironblood_arsenal, 'try_handle', lambda *_a: {'handled': True, 'reply': 'received', 'action': 'arsenal_credentials_submitted'})
    plugin = arsenal.ArsenalPlugin(services=PluginServices())
    monkeypatch.setattr(router, 'shared_dispatch_configured_admitted_message_action', lambda action, payload: captures.append((action, dict(payload))))
    monkeypatch.setattr(router, '_route_plugins', lambda text, context: plugin.on_message(PluginContext.from_legacy(text, context)).to_legacy())
    reply, events = router.handle_message('private', '10001', '', secret, message_id='321', account_id='a')
    assert reply == 'received', events
    assert json.loads(state.STATE_PATH.read_text(encoding='utf-8'))['p:10001'][0]['content'] == secret
    assert any(action == 'router-turn-context' and payload.get('text') == secret for action, payload in captures)
    assert state.private_unread_instruction_turns('10001', account_id='a') == []
    assert any(event.get('payload', {}).get('content_received_by_router') == secret for event in events)


def test_real_private_skill_turn_is_submitted_after_successful_delivery(harness, monkeypatch):
    from alyx_interaction_runtime.app import outbound_service as outbound
    router, state, runtime = harness
    monkeypatch.setattr(router, '_route_plugins', lambda *_a, **_k: {
        'handled': True, 'reply': 'skill-result',
        'qqma_unread_instruction_interaction': True,
        'qqma_unread_instruction_reply': True,
    })
    reply, events = router.handle_message('private', 'u', '', 'command', message_id='111', account_id='a')
    assert reply == 'skill-result'
    assert any(e['event_type'] == 'private_instruction_reply' for e in events)
    assert [r['text'] for r in state.private_unread_instruction_turns('u', account_id='a')] == ['command']
    monkeypatch.setattr(outbound, 'append_turn', state.append_turn)
    monkeypatch.setattr(outbound, 'emit_plugin_event', lambda *_a: None)
    monkeypatch.setattr(outbound, 'audit', lambda *_a, **_k: None)
    outbound._record_private_outbound_delivery('u', reply, body={'data': {'message_id': '112'}}, source='router_reply', context={'private_instruction_reply': True, 'private_instruction_account_id': 'a'})
    assert [(r['role'], r['text']) for r in state.private_unread_instruction_turns('u', account_id='a')] == [('user', 'command'), ('assistant', 'skill-result')]
    monkeypatch.setattr(router, '_route_plugins', lambda *_a, **_k: None)
    response, events = router.handle_message('private', 'u', '', 'continue', message_id='113', account_id='a')
    assert response == '__NO_REPLY__', events
    assert any(e['event_type'] == 'air_task_queued' for e in events), events
    assert state.private_unread_instruction_turns('u', account_id='a') == []


def test_private_router_commits_history_and_isolates_account_and_scene(harness):
    router, state, runtime = harness
    state.append_turn('u', '', 'user', 'command', instruction_interaction=True, account_id='a', message_id='11')
    state.append_turn('u', '', 'assistant', 'reply', instruction_interaction=True, account_id='a', message_id='12')
    state.append_turn('u', '', 'user', 'other-account', instruction_interaction=True, account_id='b', message_id='13')
    state.append_turn('v', '', 'user', 'other-user', instruction_interaction=True, account_id='a', message_id='14')
    state.append_turn('u', 'group', 'user', 'group-only', instruction_interaction=True, account_id='a', message_id='15')
    reply, events = router.handle_message('private', 'u', '', 'continue', message_id='200', raw_message_id='200', account_id='a')
    assert reply == '__NO_REPLY__', events
    queued = next(e['payload'] for e in events if e['event_type'] == 'air_task_queued')
    with sqlite3.connect(runtime.path) as db:
        row = db.execute('SELECT payload FROM air_tasks WHERE task_id=? AND account=?', (queued['task_id'], 'a')).fetchone()
    assert row is not None
    payload = json.loads(row[0])
    assert payload['message_id'] == '200'
    assert payload['_openclaw_ingress']['account_id'] == 'a'
    assert [(r['role'], r['text']) for r in payload['private_instruction_context']] == [('user', 'command'), ('assistant', 'reply')]
    text = payload['model_request']['content'][0]['text']
    assert text.index('command') < text.index('reply') < text.index('continue')
    assert all(x not in text for x in ('other-account', 'other-user', 'group-only'))
    assert state.private_unread_instruction_turns('u', account_id='a') == []
    assert [x['text'] for x in state.private_unread_instruction_turns('u', account_id='b')] == ['other-account']
    assert [x['text'] for x in state.private_unread_instruction_turns('v', account_id='a')] == ['other-user']


def test_private_submit_exception_preserves_history_and_releases_reservation(harness, monkeypatch):
    router, state, runtime = harness
    state.append_turn('u', '', 'user', 'command', instruction_interaction=True, account_id='a', message_id='11')
    original = runtime.submit_model_task
    monkeypatch.setattr(runtime, 'submit_model_task', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('synthetic failure')))
    reply, events = router.handle_message('private', 'u', '', 'continue', message_id='201', account_id='a')
    assert reply == '__NO_REPLY__', events
    assert [x['text'] for x in state.private_unread_instruction_turns('u', account_id='a')] == ['command']
    monkeypatch.setattr(runtime, 'submit_model_task', original)
    reply, events = router.handle_message('private', 'u', '', 'retry', message_id='202', account_id='a')
    assert reply == '__NO_REPLY__', events
    assert any(e['event_type'] == 'air_task_queued' for e in events), events
    assert state.private_unread_instruction_turns('u', account_id='a') == []


def test_private_instruction_without_qq_id_keeps_both_sides_by_ingress_identity(harness, monkeypatch):
    router, state, runtime = harness
    monkeypatch.setattr(router, '_route_plugins', lambda *_a, **_k: {
        'handled': True, 'reply': 'no-id-result',
        'qqma_unread_instruction_interaction': True,
        'qqma_unread_instruction_reply': True,
    })
    reply, events = router.handle_message(
        'private', 'u', '', 'command-without-id', message_id='', ingress_event_id='ingress-xyz', account_id='a',
    )
    assert reply == 'no-id-result', events
    rows = state.private_unread_instruction_turns('u', account_id='a')
    assert [(row['role'], row['text']) for row in rows] == [('user', 'command-without-id')]
    assert 'message_id' not in rows[0] and rows[0]['entry_id']
    state.append_private_outbound_once('a', 'u', 'message:777', 'no-id-result', message_id='777',
                                       instruction_interaction=True)
    assert [(row['role'], row['text']) for row in state.private_unread_instruction_turns('u', account_id='a')] == [
        ('user', 'command-without-id'), ('assistant', 'no-id-result'),
    ]
    monkeypatch.setattr(router, '_route_plugins', lambda *_a, **_k: None)
    reply, events = router.handle_message('private', 'u', '', 'continue', message_id='778', account_id='a')
    assert reply == '__NO_REPLY__', events
    queued = next(e['payload'] for e in events if e['event_type'] == 'air_task_queued')
    with sqlite3.connect(runtime.path) as db:
        row = db.execute('SELECT payload FROM air_tasks WHERE task_id=? AND account=?', (queued['task_id'], 'a')).fetchone()
    payload = json.loads(row[0])
    assert [r['text'] for r in payload['private_instruction_context']] == ['command-without-id', 'no-id-result']
    assert state.private_unread_instruction_turns('u', account_id='a') == []
