"""Focused regression checks for QQMA-owned group moderation dispatch."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_TEST_ENV = tempfile.TemporaryDirectory(prefix='interaction-trigger-moderation-')
_RUNTIME_ROOT = Path(_TEST_ENV.name)
(_RUNTIME_ROOT / 'alyx-runtime.runtime-config.yaml').write_text(
    'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'plugins.yaml').write_text(
    (ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml').read_text(encoding='utf-8'),
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'openclaw.json').write_text('{}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'openclaw').write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'ALYX_STATE_ROOT': str(_RUNTIME_ROOT / 'state'),
    'OPENCLAW_CONFIG_PATH': str(_RUNTIME_ROOT / 'openclaw.json'),
    'OPENCLAW_BIN': str(_RUNTIME_ROOT / 'openclaw'),
})

from plugins.moderation import actions
from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
from plugins.interaction_trigger import runtime
from alyx_interaction_runtime.app.openclaw_persistent_backend import _message_text_for_payload
from alyx_interaction_runtime.app.plugin_dispatch import collect_qqma_prompt_fragments
from alyx_interaction_runtime.app.air_model_request import MODEL_RESPONSE_CONTRACT, model_response_contract, validate_model_response
from plugins.moderation.plugin import (
    ModerationPlugin,
    QQMA_GROUP_MODERATION_CONTEXT_BLOCK,
    QQMA_OUTPUT_ACTIONS_OPERATION,
)
from alyx_plugin_runtime import PluginHost, load_plugin_manifests
from alyx_plugin_sdk import PluginContext, PluginServices


def _topic_payload() -> dict:
    InteractionTriggerPlugin().setup(PluginServices(
        qqma_prompt_fragment_collector=lambda _payload: [{
            'slot': 'group_moderation', 'priority': 20,
            'lines': [
                *QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines(),
                'bot_user_id=unknown; role=unknown; allowed_actions=niuniu_penalty,poke',
                '当前群权限不可确认，按无群管权限处理；不得请求任何需要群主或管理员权限的动作。',
            ],
            'owner': 'moderation',
            'manifest_position': _moderation_prompt_manifest_position(),
        }],
    ))
    return runtime._topic_payload("123456789", {"entries": []})


def _moderation_prompt_manifest_position() -> int:
    manifests = load_plugin_manifests()
    position, moderation = next(
        (position, manifest)
        for position, manifest in enumerate(manifests)
        if manifest.name == "moderation"
    )
    assert moderation.enabled is True
    assert moderation.qqma_prompt_injection == {
        "operation": "moderation.qqma_prompt_fragments.v1",
    }
    return position


def test_direct_group_carries_manifest_moderation_fragment_once() -> None:
    payload = {
        'task_type': 'chat', 'scene': 'group', 'group_id': '123456789', 'user_id': 'u1',
        'current_text': '普通群消息', 'current_user_message': '普通群消息',
        'current_speaker': {'user_id': 'u1', 'group_id': '123456789'},
        'plugin_prompt_fragments': collect_qqma_prompt_fragments({
            'task_type': 'chat', 'scene': 'group', 'group_id': '123456789', 'user_id': 'u1',
            'current_text': '普通群消息', 'current_user_message': '普通群消息',
        }),
    }
    moderation_fragments = [fragment for fragment in payload['plugin_prompt_fragments'] if fragment.get('owner') == 'moderation']
    assert len(moderation_fragments) == 1
    assert moderation_fragments[0]['priority'] == 10
    assert moderation_fragments[0]['lines'][:3] == QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines()
    assert 'role=unknown' in moderation_fragments[0]['lines'][3]
    assert '【机器人群权限】' not in moderation_fragments[0]['lines']
    assert _message_text_for_payload(payload).count('【QQMA群管上下文】') == 1


def test_root_runtime_exposes_the_single_prompt_fragment_collector() -> None:
    from alyx_interaction_runtime.app import plugin_dispatch

    services = plugin_dispatch.plugin_runtime().services
    assert services.qqma_prompt_fragment_collector is plugin_dispatch._configured_qqma_prompt_fragment_collector


def test_tick_carries_plugin_moderation_fragment_and_queues_air_task() -> None:
    payload = _topic_payload()
    assert "moderation_capability" not in payload
    assert "meme_learning_prompt_context" not in payload
    moderation_fragments = [
        fragment for fragment in payload["plugin_prompt_fragments"]
        if fragment.get("owner") == "moderation"
    ]
    assert len(moderation_fragments) == 1
    assert moderation_fragments[0]['slot'] == 'group_moderation'
    assert moderation_fragments[0]['priority'] == 20
    assert moderation_fragments[0]['owner'] == 'moderation'
    assert moderation_fragments[0]['manifest_position'] == _moderation_prompt_manifest_position()
    assert moderation_fragments[0]['lines'][:3] == QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines()
    assert 'role=unknown' in moderation_fragments[0]['lines'][3]
    rendered = _message_text_for_payload(payload)
    assert rendered.count("【QQMA群管上下文】") == 1
    assert payload["quoted_context"]["present"] is False

    submitted = []
    old_submitter = runtime._MODEL_TASK_SUBMITTER
    try:
        runtime._MODEL_TASK_SUBMITTER = lambda model_payload, **kwargs: submitted.append({
            'payload': model_payload, **kwargs,
        }) or {
            'task_id': 'air-task-1',
            'session_id': 'g:123456789:u:system:interaction_trigger',
        }
        result = runtime._submit_payload(payload, source="test_tick")
    finally:
        runtime._MODEL_TASK_SUBMITTER = old_submitter
    assert result["submitted"] is True
    assert submitted[0]['payload'] is payload
    assert submitted[0]['scene'] == 'group'
    assert submitted[0]['group_id'] == '123456789'


def test_tick_isolates_prompt_fragment_collection_failure() -> None:
    captured = []

    def _broken_collector(payload: dict) -> list[dict]:
        captured.append(payload)
        raise RuntimeError("collector unavailable")

    runtime.configure({}, prompt_fragment_collector=_broken_collector)
    try:
        payload = runtime._topic_payload("123456789", {"entries": []})
    finally:
        InteractionTriggerPlugin().setup(PluginServices())

    assert len(captured) == 1
    assert captured[0]["task_type"] == "group_proactive_topic"
    assert captured[0]["scene"] == "group"
    assert payload["plugin_prompt_fragments"] == []


def test_tick_submission_does_not_execute_group_moderation_inline() -> None:
    payload = _topic_payload()
    old_submitter = runtime._MODEL_TASK_SUBMITTER
    try:
        runtime._MODEL_TASK_SUBMITTER = lambda model_payload, **kwargs: {
            'task_id': 'air-task-2',
            'session_id': 'g:123456789:u:system:interaction_trigger',
        }
        result = runtime._submit_payload(payload, source="test_tick_no_action")
    finally:
        runtime._MODEL_TASK_SUBMITTER = old_submitter
    assert result['submitted'] is True
    source = Path(runtime.__file__).read_text(encoding='utf-8')
    assert '_moderation_service' not in source
    assert 'apply_actions(' not in source
    assert actions.normalize_moderation_actions(None) == []


def test_moderation_declares_and_consumes_its_model_action_field() -> None:
    host = PluginHost(manifests=load_plugin_manifests(), services=PluginServices())
    declaration = next(item for item in host.qqma_model_output_fields() if item['field'] == 'moderation_actions')
    assert declaration['plugin'] == 'moderation'
    assert set(declaration['schema']['items']['properties']['action']['enum']) == actions.ALLOWED_ACTIONS

    response = {
        'contract': MODEL_RESPONSE_CONTRACT, 'reply': '已处理', 'safety': 'ok', 'reason': '',
        'metadata': {'moderation_actions': [{
            'action': 'mute', 'target_user_id': '123456',
            'duration_seconds': 600, 'reason': 'test',
        }]},
    }
    annotation = {key: value for key, value in response.items() if key != 'reply'}
    validated = validate_model_response(response['reply'] + '\n' + json.dumps(annotation, ensure_ascii=False), model_response_contract(host.qqma_model_output_fields()))
    assert validated['text'] == response['reply']
    assert validated['metadata'] == response['metadata']
    plugin = ModerationPlugin(services=PluginServices())
    observed = []
    plugin.apply_actions = lambda value, **kwargs: observed.append((value, kwargs)) or [{'success': True}]
    context = PluginContext.from_legacy('', {
        '_alyx_internal_operation': QQMA_OUTPUT_ACTIONS_OPERATION,
        '_alyx_internal_payload': {
            'state': {
                'reply': response['reply'],
                'metadata': response['metadata'],
                'audit_events': [], 'media': [], 'delivery_effects': [],
            },
            'context': {
                'actor_user_id': '654321', 'group_id': '987654',
                'message_id': 'message-1', 'dry_run': True,
            },
        },
    })
    decision = plugin.on_message(context).payload['decision']
    assert decision['outcome'] == 'available'
    assert 'moderation_actions' not in decision['state']['metadata']
    assert observed == [([{
        'action': 'mute', 'target_user_id': '123456',
        'duration_seconds': 600, 'reason': 'test',
    }], {
        'group_id': '987654', 'scene': 'group', 'source_user_id': '654321',
        'source_message_id': 'message-1', 'dry_run': True,
    })]
    assert decision['state']['audit_events'][-1]['event_type'] == 'qqma_moderation_actions_processed'


def test_prompt_exposes_real_bot_group_role_and_available_actions() -> None:
    plugin = ModerationPlugin(services=PluginServices())
    plugin.group_authority = lambda group_id, **kwargs: {
        'ok': True, 'group_id': group_id, 'bot_user_id': kwargs.get('bot_user_id'),
        'role': 'admin', 'can_manage_group': True,
        'allowed_actions': ['mute', 'poke', 'recall'], 'reason': '',
    }
    decision = plugin.qqma_prompt_fragments({
        'task_type': 'chat', 'scene': 'group', 'group_id': '123456789',
        'bot_self_id': '2267236706',
    })
    lines = decision['fragments'][0]['lines']
    assert 'bot_user_id=2267236706; role=admin; allowed_actions=mute,poke,recall' in lines
    assert '仅请求上述动作；执行层复核。' in lines
    assert '【机器人群权限】' not in lines


def test_executor_blocks_privileged_action_when_bot_is_only_a_member() -> None:
    calls = []
    old_authority = actions.resolve_bot_group_authority
    old_client = actions.get_snowluma_client
    try:
        actions.resolve_bot_group_authority = lambda _group_id: {
            'ok': True, 'role': 'member', 'can_manage_group': False,
            'allowed_actions': ['poke', 'niuniu_penalty'],
        }
        actions.get_snowluma_client = lambda: (_ for _ in ()).throw(AssertionError('transport must not be called'))
        results = actions.apply_qqma_moderation_actions(
            [{'action': 'mute', 'target_user_id': '123456', 'duration_seconds': 60, 'reason': 'test'}],
            group_id='987654', source_user_id='654321', source_message_id='message-1',
        )
        calls.append(results)
    finally:
        actions.resolve_bot_group_authority = old_authority
        actions.get_snowluma_client = old_client
    assert calls[0][0]['ok'] is False
    assert calls[0][0]['skipped'] is True
    assert calls[0][0]['reason'] == 'bot_group_admin_required'
    assert calls[0][0]['bot_group_role'] == 'member'


def test_executor_fails_closed_when_bot_group_role_is_unknown() -> None:
    old_authority = actions.resolve_bot_group_authority
    old_client = actions.get_snowluma_client
    try:
        actions.resolve_bot_group_authority = lambda _group_id: {
            'ok': False, 'role': 'unknown', 'can_manage_group': False,
            'allowed_actions': ['poke', 'niuniu_penalty'],
        }
        actions.get_snowluma_client = lambda: (_ for _ in ()).throw(AssertionError('transport must not be called'))
        result = actions.apply_qqma_moderation_actions(
            [{'action': 'kick', 'target_user_id': '123456', 'reason': 'test'}],
            group_id='987654', source_user_id='654321', source_message_id='message-1',
        )[0]
    finally:
        actions.resolve_bot_group_authority = old_authority
        actions.get_snowluma_client = old_client
    assert result['ok'] is False
    assert result['skipped'] is True
    assert result['reason'] == 'bot_group_permission_unavailable'
    assert result['bot_group_role'] == 'unknown'


def test_bot_group_authority_resolves_active_account_role() -> None:
    class FakeClient:
        def get_group_member_identity(self, group_id, user_id, no_cache=False):
            assert (group_id, user_id, no_cache) == ('987654', '2267236706', False)
            return {'ok': True, 'role': 'admin'}

    old_account = actions.active_snowluma_account_id
    old_client = actions.get_snowluma_client
    try:
        actions.active_snowluma_account_id = lambda **_kwargs: '2267236706'
        actions.get_snowluma_client = lambda: FakeClient()
        authority = actions.resolve_bot_group_authority('987654')
    finally:
        actions.active_snowluma_account_id = old_account
        actions.get_snowluma_client = old_client
    assert authority['ok'] is True
    assert authority['bot_user_id'] == '2267236706'
    assert authority['role'] == 'admin'
    assert authority['can_manage_group'] is True
    assert 'mute' in authority['allowed_actions']
    assert 'set_group_special_title' not in authority['allowed_actions']


def test_admin_bot_executes_admin_action_but_not_owner_only_action() -> None:
    calls = []

    class FakeClient:
        def get_group_member_identity(self, *_args, **_kwargs):
            return {'ok': True, 'role': 'member'}

        def set_group_ban(self, group_id, user_id, duration):
            calls.append(('mute', group_id, user_id, duration))
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

        def set_group_special_title(self, *_args, **_kwargs):
            raise AssertionError('admin must not execute owner-only title action')

    client = FakeClient()
    old_authority = actions.resolve_bot_group_authority
    old_client = actions.get_snowluma_client
    old_transport = actions.message_transport
    try:
        actions.resolve_bot_group_authority = lambda _group_id: {
            'ok': True, 'role': 'admin', 'can_manage_group': True,
            'allowed_actions': ['mute', 'poke'],
        }
        actions.get_snowluma_client = lambda: client
        actions.message_transport = lambda *_args, **_kwargs: ('snowluma', client)
        results = actions.apply_qqma_moderation_actions([
            {'action': 'mute', 'target_user_id': '123456', 'duration_seconds': 60, 'reason': 'test'},
            {'action': 'set_group_special_title', 'target_user_id': '123456', 'title': 'test', 'reason': 'test'},
        ], group_id='987654', source_user_id='654321', source_message_id='message-1')
    finally:
        actions.resolve_bot_group_authority = old_authority
        actions.get_snowluma_client = old_client
        actions.message_transport = old_transport
    assert calls == [('mute', '987654', '123456', 60)]
    assert results[0]['ok'] is True and results[0]['bot_group_role'] == 'admin'
    assert results[1]['ok'] is False and results[1]['skipped'] is True
    assert results[1]['reason'] == 'bot_group_owner_required'


def test_private_poke_defaults_to_actor_and_uses_private_api(monkeypatch):
    calls = []
    class Client:
        def send_poke(self, user_id, group_id=None):
            calls.append((user_id, group_id))
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}
    monkeypatch.setattr(actions, 'get_snowluma_client', lambda: Client())
    monkeypatch.setattr(actions, 'audit', lambda *_a, **_k: None)
    result = actions.apply_qqma_moderation_actions([{'action': 'poke'}],
        group_id='', scene='private', source_user_id='534612161')[0]
    assert calls == [('534612161', None)]
    assert result['ok'] is True and result['skipped'] is False
    assert result['target_user_id'] == '534612161'


def test_private_actions_keep_group_management_blocked(monkeypatch):
    monkeypatch.setattr(actions, 'audit', lambda *_a, **_k: None)
    monkeypatch.setattr(actions, 'get_snowluma_client', lambda: (_ for _ in ()).throw(AssertionError('transport called')))
    for action in ({'action': 'mute', 'target_user_id': '123456'},
                   {'action': 'poke', 'group_id': '987654'},
                   {'action': 'kick', 'target_user_id': '123456', 'group_id': '987654'}):
        result = actions.apply_qqma_moderation_actions([action],
            group_id='', scene='private', source_user_id='534612161')[0]
        assert result['reason'] == 'private_action_not_allowed'
        assert result['ok'] is False and result['skipped'] is True


def test_group_poke_keeps_explicit_target_and_group_api(monkeypatch):
    calls = []
    class Client:
        def send_poke(self, user_id, group_id=None):
            calls.append((user_id, group_id))
            return {'ok': True, 'status_code': 200}
    monkeypatch.setattr(actions, 'get_snowluma_client', lambda: Client())
    monkeypatch.setattr(actions, 'audit', lambda *_a, **_k: None)
    result = actions.apply_qqma_moderation_actions([{'action': 'poke', 'target_user_id': '123456'}],
        group_id='987654', source_user_id='654321')[0]
    assert result['ok'] is True and calls == [('123456', '987654')]
    missing = actions.apply_qqma_moderation_actions([{'action': 'poke'}],
        group_id='987654', source_user_id='654321')[0]
    assert missing['reason'] == 'missing_target_user_id'
    assert len(calls) == 1


if __name__ == "__main__":
    test_direct_group_carries_manifest_moderation_fragment_once()
    test_root_runtime_exposes_the_single_prompt_fragment_collector()
    test_tick_carries_plugin_moderation_fragment_and_queues_air_task()
    test_tick_isolates_prompt_fragment_collection_failure()
    test_tick_submission_does_not_execute_group_moderation_inline()
    test_moderation_declares_and_consumes_its_model_action_field()
    test_prompt_exposes_real_bot_group_role_and_available_actions()
    test_executor_blocks_privileged_action_when_bot_is_only_a_member()
    test_executor_fails_closed_when_bot_group_role_is_unknown()
    test_bot_group_authority_resolves_active_account_role()
    test_admin_bot_executes_admin_action_but_not_owner_only_action()
    print("OK: QQMA tick moderation dispatch and no-action behavior")
