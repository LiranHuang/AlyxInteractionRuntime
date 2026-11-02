#!/usr/bin/env python3
from __future__ import annotations

import json

from plugins.join_workflows.plugin import JoinWorkflowsPlugin, _is_review_output
from alyx_plugin_sdk import PluginContext
from alyx_interaction_runtime.app.plugin_dispatch import run_qqma_output_postprocessors


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def _review_payload(decision: str = 'reject') -> dict:
    return {
        'suggested_decision': decision,
        'confidence': 0.86,
        'parsed': {
            'division_hint': 'A团',
            'game_id': 'alwayslove251',
            'likely_standard_division': '',
            'likely_clan_tag': '',
        },
        'risk_flags': ['not_managed_clan'],
        'reason': '申请信息不匹配',
        'recommended_card': '',
    }


def test_join_request_review_schema_detection():
    strict_json = json.dumps(_review_payload(), ensure_ascii=False)
    python_dict = str(_review_payload())
    normal_qqma_reply = json.dumps({
        'user_id': '2582158170',
        'reply': '这是正常可见回复，不该被机器审核抑制。',
        'safety': 'ok',
        'reason': '',
        'affinity': {'delta_affinity': 0, 'delta_trust': 0, 'confidence': 0.5},
        'item_changes': [],
    }, ensure_ascii=False)

    assert _is_review_output(strict_json)
    assert _is_review_output(python_dict)
    assert not _is_review_output(normal_qqma_reply)
    assert not _is_review_output('建议 reject，但这是普通说明文字')


def test_review_guard_short_circuits_later_plugin_stages():
    plugin = JoinWorkflowsPlugin()
    calls = []

    class Runtime:
        def qqma_output_postprocessors(self):
            return [
                {'plugin': 'join_workflows', 'name': 'join_review_output_guard', 'operation': 'join_workflows.qqma_output_guard.v1', 'metadata_keys': ['air_output_disposition']},
                {'plugin': 'example', 'name': 'later', 'operation': 'example.output.v1', 'metadata_keys': []},
            ]

        def dispatch_named_legacy(self, name, _content, context):
            calls.append(name)
            if name == 'join_workflows':
                return plugin.on_message(PluginContext.from_legacy('', context)).to_legacy()
            return {'decision': {'outcome': 'available', 'state': context['_alyx_internal_payload']['state']}}

    state = {'reply': 'text', 'metadata': {}, 'audit_events': [], 'media': [], 'delivery_effects': []}
    result = run_qqma_output_postprocessors(state, {'raw_output_text': json.dumps(_review_payload())}, runtime=Runtime())
    assert result['metadata']['air_output_disposition'] == 'handled'
    assert calls == ['join_workflows']
    calls.clear()
    result = run_qqma_output_postprocessors(state, {'raw_output_text': 'ordinary reply'}, runtime=Runtime())
    assert result['reply'] == 'text' and calls == ['join_workflows', 'example']
















def test_interaction_trigger_action_respects_group_scope():
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
    state = {'reply': 'POKE', 'metadata': {'user_id': '10002'}, 'audit_events': [], 'media': [], 'delivery_effects': []}
    context = {'scene': 'group', 'group_id': '111840729', 'source_kind': 'air_model_reply', 'turn_context': {
        'task_type': 'group_proactive_topic', 'reply_delivery': {'allow_poke': True, 'poke_user_ids': ['10002']},
    }}
    for config, expected in [({'scope': {'default': 'disabled', 'enabled_groups': []}}, False),
                             ({'scope': {'default': 'enabled', 'disabled_groups': ['111840729']}}, False),
                             ({'scope': {'default': 'disabled', 'enabled_groups': ['111840729']}}, True)]:
        payload = {'state': json.loads(json.dumps(state)), 'context': context}
        result = InteractionTriggerPlugin(config=config).on_message(PluginContext.from_legacy('', {
            '_alyx_internal_operation': 'interaction_trigger.qqma_output_action.v1', '_alyx_internal_payload': payload,
        })).to_legacy()['decision']['state']
        action_events = [event for event in result['audit_events'] if event.get('event_type') == 'air_adapter_action_requested']
        assert bool(action_events) is expected
        if expected:
            assert result['reply'] == '__NO_REPLY__'
            assert action_events == [{'event_type': 'air_adapter_action_requested', 'payload': {
                'action': 'poke', 'target_id': '10002', 'group_id': '111840729',
            }}]
    class DisabledRuntime:
        def qqma_output_postprocessors(self): return []
        def dispatch_named_legacy(self, *_args): raise AssertionError('disabled plugin must not run')
    result = run_qqma_output_postprocessors(state, context, runtime=DisabledRuntime())
    assert not [event for event in result['audit_events'] if event.get('event_type') == 'air_adapter_action_requested']
