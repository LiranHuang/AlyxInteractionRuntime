#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / 'alyx_interaction_runtime')):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / 'alyx_interaction_runtime'))

from fastapi.testclient import TestClient
import pytest
from alyx_interaction_runtime.app.snowluma_client import SnowlumaClientService


def _load_runtime_main():
    for path in (str(ROOT), str(ROOT / 'alyx_interaction_runtime')):
        while path in sys.path:
            sys.path.remove(path)
    sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))
    sys.path.insert(0, str(ROOT))
    module_name = 'alyx_app_main_for_poke_test'
    spec = importlib.util.spec_from_file_location(module_name, ROOT / 'app' / 'main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_send_poke_uses_snowluma_group_api_when_group_id_present() -> None:
    calls: list[dict] = []
    client = SnowlumaClientService.__new__(SnowlumaClientService)
    client.call_api = lambda action, payload, timeout=12: calls.append({'action': action, 'payload': payload, 'timeout': timeout}) or {'ok': True}

    ret = client.send_poke('1002', group_id='1072756612')

    assert ret['ok'] is True
    assert calls == [{
        'action': 'group_poke',
        'payload': {'group_id': 1072756612, 'user_id': 1002},
        'timeout': 5,
    }]


def test_send_poke_uses_snowluma_private_api_without_group_id() -> None:
    calls: list[dict] = []
    client = SnowlumaClientService.__new__(SnowlumaClientService)
    client.call_api = lambda action, payload, timeout=12: calls.append({'action': action, 'payload': payload, 'timeout': timeout}) or {'ok': True}

    ret = client.send_poke('1002')

    assert ret['ok'] is True
    assert calls == [{
        'action': 'send_poke',
        'payload': {'user_id': 1002},
        'timeout': 5,
    }]


def test_air_adapter_action_is_persistently_deduplicated(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import outbound_service

    calls: list[tuple[str, dict]] = []
    runtime = type('Runtime', (), {
        'perform_action': lambda self, action, **payload: calls.append((action, payload)) or {'ok': True},
    })()
    monkeypatch.setattr(outbound_service, 'OUTBOUND_DEDUPE_PATH', tmp_path / 'outbound.json')
    monkeypatch.setattr(outbound_service, 'OUTBOUND_DEDUPE_LOCK_PATH', tmp_path / 'outbound.lock')
    monkeypatch.setattr(outbound_service, 'active_qq_adapter_runtime', lambda: runtime)

    first = outbound_service.perform_adapter_action_once(
        'poke', target_id='1002', group_id='1072756612',
        source='air_task:t1:m1', context={'transport': 'snowluma'},
        dedupe_ttl_seconds=604800,
    )
    replay = outbound_service.perform_adapter_action_once(
        'poke', target_id='1002', group_id='1072756612',
        source='air_task:t1:m1', context={'transport': 'snowluma'},
        dedupe_ttl_seconds=604800,
    )

    assert first['success'] is True and first.get('idempotent_replay') is None
    assert replay['success'] is True and replay['idempotent_replay'] is True
    assert replay['reason'] == 'already_delivered'
    assert calls == [('poke', {
        'target_id': '1002', 'group_id': '1072756612',
        'delivery_context': {'transport': 'snowluma'},
    })]




@pytest.fixture
def poke_webhook(tmp_path, monkeypatch):
    from types import SimpleNamespace
    runtime_root = tmp_path / 'runtime'
    runtime_root.mkdir()
    for name, content in {
        'alyx-runtime.runtime-config.yaml': 'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
        'alyx-runtime.bridge.yaml': 'trigger: {self_id: "2267236706"}\n',
        'snowluma.yaml': 'snowluma:\n  auth: {enabled: false, header_name: Authorization, token: ""}\n  mapping: {group_scene_route: qq_group_default, private_scene_route: qq_friend_default}\n',
        'plugins.yaml': 'plugins: []\n',
    }.items():
        (runtime_root / name).write_text(content, encoding='utf-8')
    (tmp_path / 'openclaw.json').write_text('{}', encoding='utf-8')
    monkeypatch.setenv('ALYX_RUNTIME_ROOT', str(runtime_root))
    monkeypatch.setenv('OPENCLAW_CONFIG_PATH', str(tmp_path / 'openclaw.json'))
    for key in ('ALYX_STATE_ROOT', 'ALYX_HOT_STATE_ROOT', 'ALYX_AUDIT_ROOT', 'ALYX_SERVICE_LOG_ROOT', 'ALYX_ARTIFACT_ROOT'):
        monkeypatch.setenv(key, str(tmp_path / key.lower()))
    from alyx_interaction_runtime.app import config_service
    from alyx_interaction_runtime.app.inbound_recovery import PendingInboundStore
    from app.adapters import snowluma_inbound
    from plugins.interaction_trigger.plugin import classify_conversation_trigger

    main = _load_runtime_main()
    queued = []
    store = PendingInboundStore(tmp_path / 'pending.sqlite3')
    monkeypatch.setattr(main, 'QQ_ADAPTER_RUNTIME', replace(
        main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False),
        validate_inbound_account=lambda _uid: (True, '', {'generation': 1}),
    ))
    cfg = {'acl': {'allowed_groups': ['1072756612']}}
    monkeypatch.setattr(config_service, 'load_runtime_config', lambda: cfg)
    monkeypatch.setattr(main, 'load_runtime_config', lambda: cfg)
    monkeypatch.setattr(main, 'pending_inbound_store', lambda: store)
    monkeypatch.setattr(main, 'audit', lambda *_a, **_k: None)
    monkeypatch.setattr(main, 'archive_admitted_message', lambda _e: {})
    monkeypatch.setattr(main, 'should_suppress_duplicate_inbound', lambda **_k: False)
    monkeypatch.setattr(main, 'handle_qqma_session_control', lambda **_k: None)
    monkeypatch.setattr(main, 'staging_outbound_dry_run', lambda: False)
    monkeypatch.setattr(snowluma_inbound, 'resolve_private_sender_nickname', lambda *_a: '测试用户')
    runtime = SimpleNamespace(
        dispatch_configured_admitted_message_ingress_gates=lambda _b: None,
        dispatch_configured_post_normalization_message_gate=lambda *_a: None,
        resolve_configured_router_capability=lambda name, facts: classify_conversation_trigger(facts),
    )
    monkeypatch.setattr(main, 'plugin_runtime', lambda: runtime)
    monkeypatch.setattr(main, '_ASYNC_TURNS', SimpleNamespace(submit=lambda fn, req: queued.append(req) or True))
    # Any automatic return poke is a failure, even before model dispatch.
    from plugins.moderation import actions
    monkeypatch.setattr(actions, 'get_snowluma_client', lambda: pytest.fail('automatic poke transport invoked'))
    event = {'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke',
             'self_id': '2267236706', 'group_id': '1072756612',
             'user_id': '534612161', 'target_id': '2267236706'}
    yield main, TestClient(main.app), event, queued, cfg, store
    store.close()


@pytest.mark.parametrize('private', [False, True])
def test_poke_enters_active_message_lane(poke_webhook, private):
    main, client, event, queued, _cfg, _store = poke_webhook
    if private:
        event.pop('group_id')
    response = client.post('/api/v1/webhooks/snowluma', json=event)
    assert response.status_code == 200, response.text
    assert response.json()['queued'] is True
    assert len(queued) == 1
    req = queued[0]
    assert req.scene == ('private' if private else 'group')
    assert req.user_id == '534612161'
    assert req.clean_content == '[戳一戳] 戳了戳你。'
    assert req.message_segments[0] == {'type': 'poke', 'data': {'qq': '2267236706'}}
    assert not req.reply_to_bot_mention


@pytest.mark.parametrize('actor_key', ['operator_id', 'sender_id'])
def test_poke_preserves_actor_instead_of_bot_sender(poke_webhook, actor_key):
    _main, client, event, queued, _cfg, _store = poke_webhook
    event.update({actor_key: '42', 'user_id': '2267236706',
                  'sender': {'user_id': '2267236706', 'nickname': '机器人'}})
    assert client.post('/api/v1/webhooks/snowluma', json=event).json()['queued'] is True
    assert queued[0].user_id == '42'
    assert queued[0].body['sender'] == {}


def test_poke_uses_bridge_self_id(poke_webhook, monkeypatch):
    main, client, event, queued, _cfg, _store = poke_webhook
    event.pop('self_id')
    monkeypatch.setitem(main.BRIDGE_CFG, 'trigger', {'self_id': '2267236706'})
    response = client.post('/api/v1/webhooks/snowluma', headers={'x-alyx-transport': 'qqbot'}, json=event)
    assert response.json()['queued'] is True, response.text
    assert queued[0].body['self_id'] == '2267236706'


@pytest.mark.parametrize('change', [
    {'target_id': '1002'}, {'user_id': '2267236706'}, {'user_id': ''},
])
def test_other_or_self_pokes_are_ignored(poke_webhook, change):
    _main, client, event, queued, _cfg, _store = poke_webhook
    event.update(change)
    response = client.post('/api/v1/webhooks/snowluma', json=event)
    assert response.json()['ignored'] is True
    assert not queued


@pytest.mark.parametrize('blocked', ['group', 'user', 'private'])
def test_poke_obeys_existing_reception_gates(poke_webhook, blocked):
    _main, client, event, queued, cfg, _store = poke_webhook
    if blocked == 'group':
        cfg['acl']['allowed_groups'] = []
    elif blocked == 'user':
        cfg['acl']['blocked_users'] = ['534612161']
    else:
        event.pop('group_id')
        cfg['acl']['private_messages_enabled'] = False
    response = client.post('/api/v1/webhooks/snowluma', json=event)
    assert response.json()['ignored'] is True, response.text
    assert not queued


def test_poke_waits_for_account_recovery(poke_webhook, monkeypatch):
    main, client, event, queued, _cfg, store = poke_webhook
    ready = False
    def validate(_uid):
        return (True, '', {'generation': 1}) if ready else (False, 'snowluma_account_not_ready', {
            'generation': 1, 'configured_account_id': '2267236706', 'reconcile_status': 'probe_degraded',
        })
    monkeypatch.setattr(main, 'QQ_ADAPTER_RUNTIME', replace(main.QQ_ADAPTER_RUNTIME, validate_inbound_account=validate))
    response = client.post('/api/v1/webhooks/snowluma', json=event)
    assert response.json()['buffered'] is True
    entry = store.head('2267236706')
    assert entry['body']['message'][0]['type'] == 'poke'
    assert not queued
    ready = True
    monkeypatch.setattr(main, '_run_adapter_turn_guarded', lambda req: queued.append(req))
    monkeypatch.setattr(main, 'AirTurnRuntime', lambda _deps: type('Turn', (), {'execute': lambda self, req: queued.append(req)})())
    monkeypatch.setattr(main, 'complete_inbound_reservation', lambda **_k: None)
    assert main.replay_pending_inbound(entry) is True
    assert len(queued) == 1


def test_poke_trigger_survives_both_adapter_parsers():
    from app.adapters.snowluma_adapter import parse_snowluma_segments
    from app.adapters.napcat_adapter import parse_napcat_segments
    from alyx_interaction_runtime.app.mention_rendering import trigger_message_segments
    from plugins.interaction_trigger.plugin import classify_conversation_trigger
    for parse in (parse_snowluma_segments, parse_napcat_segments):
        segments = trigger_message_segments(parse([{'type': 'poke', 'data': {'qq': '2267236706'}}]))
        trigger = classify_conversation_trigger({'scene': 'group', 'bot_self_id': '2267236706', 'message_segments': segments})
        assert trigger['triggered'] is True and trigger['source'] == 'poke_self'
        assert trigger['at_segment'] is False
        assert trigger['reply_to_bot'] is False


def test_group_poke_reaches_dsh_request_as_current_message(poke_webhook, tmp_path, monkeypatch):
    from alyx_interaction_runtime.app import air_task_runtime, router, state
    from alyx_interaction_runtime.app.air_model_request import model_context_for_payload
    from plugins.interaction_trigger import runtime as trigger_runtime
    from plugins.interaction_trigger.plugin import classify_conversation_trigger
    _main, client, event, queued, _cfg, _store = poke_webhook
    assert client.post('/api/v1/webhooks/snowluma', json=event).json()['queued'] is True
    req = queued[0]
    monkeypatch.setattr(state, 'STATE_PATH', tmp_path / 'state.json')
    tasks = air_task_runtime.AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
    monkeypatch.setattr(air_task_runtime, 'get_air_task_runtime', lambda: tasks)
    monkeypatch.setattr(router, 'uses_air_task_runtime', lambda: True)
    monkeypatch.setattr(router, '_bot_self_id', lambda: '2267236706')
    monkeypatch.setattr(router, '_resolve_router_capability', lambda _name, facts: classify_conversation_trigger(facts))
    monkeypatch.setattr(router, 'plugin_runtime', lambda: type('Runtime', (), {'dispatch_configured_admitted_message_observers': lambda *_a, **_k: None})())
    monkeypatch.setattr(router, 'load_config', lambda: {})
    monkeypatch.setattr(router, 'is_leader_or_above', lambda *_a: False)
    for name in ('handle_qqma_session_control', '_dispatch_fail_closed_terminal_commands',
                 '_dispatch_admitted_message_terminal_handlers', '_resolve_pre_qqma_terminal_command',
                 '_route_plugins', '_record_user_seen', 'shared_dispatch_configured_admitted_message_action',
                 '_configured_direct_turn_directive', '_group_session_refusal', 'release'):
        monkeypatch.setattr(router, name, lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_append_forward_records_context', lambda content, raw, *_a, **_k: (content, raw, '', []))
    monkeypatch.setattr(router, '_emit_plugin_event', lambda *_a, **_k: [])
    monkeypatch.setattr(router, 'should_async', lambda *_a, **_k: (False, 'chat', 'group:g', False))
    monkeypatch.setattr(router, 'check_rate_limit', lambda *_a, **_k: True)
    monkeypatch.setattr(router, 'try_acquire', lambda *_a: True)
    monkeypatch.setattr(router, 'collect_qqma_prompt_context', lambda _p: ({}, {}))
    monkeypatch.setattr(router, 'collect_qqma_execution_profile', lambda _p: {'message_mode': 'current_user_message'})
    monkeypatch.setattr(router, 'collect_qqma_identity_augmentation', lambda _p: {})
    monkeypatch.setattr(router, 'collect_qqma_prompt_contributions', lambda _p: {'fragments': [], 'source_facts': []})
    monkeypatch.setattr(router, '_prepare_image_source_batch', lambda *_a, **_k: ([], [], [], []))
    monkeypatch.setattr(router, '_attach_image_tool_sources_to_payload', lambda payload, **_k: payload)
    monkeypatch.setattr(trigger_runtime, 'recent_unread_context_for_message', lambda **_k: None)
    captured = []
    def model_reply(payload, *_a, **_k):
        captured.append(payload)
        return {'reply': 'NO_REPLY', 'reply_suppressed': True, 'backend_used': 'test', 'fallback_used': False}
    monkeypatch.setattr(router, 'generate_model_reply', model_reply)
    reply, events = router.handle_message(req.scene, req.user_id, req.group_id, req.clean_content,
                          message_id=req.envelope['message_id'], raw_text=req.raw_text,
                          message_segments=req.message_segments, ingress_event_id=req.ingress_event_id,
                          account_id=req.envelope['account_ref']['account_id'])
    assert len(captured) == 1, (reply, events[-3:])
    message, sections = model_context_for_payload(captured[0])
    assert sections == []
    current = message.split('【主动对话消息】', 1)[1]
    assert 'uid=534612161' in current and 'gid=1072756612' in current
    assert '[戳一戳] 戳了戳你。' in current
    assert captured[0]['reply_delivery']['mention_source'] == 'poke_self'
