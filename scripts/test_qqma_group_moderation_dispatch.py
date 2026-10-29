"""Focused regression checks for QQMA-owned group moderation dispatch."""
from __future__ import annotations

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
    (ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml').read_text(encoding='utf-8'),
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'openclaw.json').write_text('{}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'openclaw').write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_RUNTIME_ROOT / 'openclaw.json'),
    'OPENCLAW_BIN': str(_RUNTIME_ROOT / 'openclaw'),
})

from plugins.moderation import actions
from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
from plugins.interaction_trigger import runtime
from qq_agent_service.app.openclaw_persistent_backend import _message_text_for_payload
from qq_agent_service.app.plugin_dispatch import collect_qqma_prompt_fragments
from qq_agent_service.app.air_model_request import MODEL_RESPONSE_CONTRACT, model_response_contract, validate_model_response
from plugins.moderation.plugin import (
    ModerationPlugin,
    QQMA_GROUP_MODERATION_CONTEXT_BLOCK,
    QQMA_OUTPUT_ACTIONS_OPERATION,
)
from qqa_core import PluginHost, load_plugin_manifests
from qqa_plugin_sdk import PluginContext, PluginServices


def _topic_payload() -> dict:
    InteractionTriggerPlugin().setup(PluginServices(
        qqma_prompt_fragment_collector=lambda _payload: [{
            'slot': 'group_moderation', 'priority': 20,
            'lines': QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines(),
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
    assert moderation_fragments[0]['lines'] == QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines()
    assert _message_text_for_payload(payload).count('【QQMA群管上下文】') == 1


def test_root_runtime_exposes_the_single_prompt_fragment_collector() -> None:
    from qq_agent_service.app import plugin_dispatch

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
    assert moderation_fragments == [{
        "slot": "group_moderation", "priority": 20,
        "lines": QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines(),
        "owner": "moderation", "manifest_position": _moderation_prompt_manifest_position(),
    }]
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
    validate_model_response(response, model_response_contract(host.qqma_model_output_fields()))
    plugin = ModerationPlugin(services=PluginServices())
    observed = []
    plugin.apply_actions = lambda value, **kwargs: observed.append((value, kwargs)) or [{'success': True}]
    context = PluginContext.from_legacy('', {
        '_qqa_internal_operation': QQMA_OUTPUT_ACTIONS_OPERATION,
        '_qqa_internal_payload': {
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
        'group_id': '987654', 'source_user_id': '654321',
        'source_message_id': 'message-1', 'dry_run': True,
    })]
    assert decision['state']['audit_events'][-1]['event_type'] == 'qqma_moderation_actions_processed'


if __name__ == "__main__":
    test_direct_group_carries_manifest_moderation_fragment_once()
    test_root_runtime_exposes_the_single_prompt_fragment_collector()
    test_tick_carries_plugin_moderation_fragment_and_queues_air_task()
    test_tick_isolates_prompt_fragment_collection_failure()
    test_tick_submission_does_not_execute_group_moderation_inline()
    test_moderation_declares_and_consumes_its_model_action_field()
    print("OK: QQMA tick moderation dispatch and no-action behavior")
