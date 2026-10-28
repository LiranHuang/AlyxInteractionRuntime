#!/usr/bin/env python3
from __future__ import annotations

import json

from qq_agent_service.app import qqma_session_mirror as mirror
from plugins.join_workflows.plugin import JoinWorkflowsPlugin, _is_review_output
from qqa_plugin_sdk import PluginContext
from qq_agent_service.app.plugin_dispatch import run_qqma_output_postprocessors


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
            return {'decision': {'outcome': 'available', 'state': context['_qqa_internal_payload']['state']}}

    state = {'reply': 'text', 'metadata': {}, 'audit_events': [], 'media': [], 'delivery_effects': []}
    result = run_qqma_output_postprocessors(state, {'raw_output_text': json.dumps(_review_payload())}, runtime=Runtime())
    assert result['metadata']['air_output_disposition'] == 'handled'
    assert calls == ['join_workflows']
    calls.clear()
    result = run_qqma_output_postprocessors(state, {'raw_output_text': 'ordinary reply'}, runtime=Runtime())
    assert result['reply'] == 'text' and calls == ['join_workflows', 'example']


def test_mirror_suppresses_runless_machine_review_even_when_turn_correlation_is_wrong():
    output = {
        'id': 'machine-review-output-1',
        'text': str(_review_payload()),
        'timestamp_ms': 1_779_980_512_345,
        'run_id': '',
    }
    route = {
        'route_key': 'group:111840729',
        'session_id': 'agent:qqmanageragent:conv:caaafcaca5d5',
        'scene': 'group',
        'group_id': '111840729',
        'active_run_ids': ['newcomer-run'],
        'qqma_poll_until_ms': 9_999_999_999_999,
        'qqma_last_submit_ms': 1_779_980_500_000,
        'last_seen_timestamp_ms': 1_779_980_400_000,
        'last_seen_output_ids': [],
    }
    cursor_updates: list[dict] = []
    audits: list[tuple[str, dict]] = []
    plugin = JoinWorkflowsPlugin()

    class Runtime:
        def qqma_output_postprocessors(self):
            return [{'plugin': 'join_workflows', 'name': 'join_review_output_guard', 'operation': 'join_workflows.qqma_output_guard.v1', 'metadata_keys': ['air_output_disposition']}]

        def dispatch_named_legacy(self, _plugin, _content, context):
            return plugin.on_message(PluginContext.from_legacy('', context)).to_legacy()

    def fail_send(*_args, **_kwargs):
        raise AssertionError('machine review JSON must not be sent to QQ')

    with Patch(mirror, '_post_json', lambda *_a, **_k: {'outputs': [output]}), \
         Patch(mirror, '_turn_context_for_output', lambda *_a, **_k: {'task_type': 'newcomer_joined'}), \
         Patch(mirror, 'run_qqma_output_postprocessors', lambda state, context: run_qqma_output_postprocessors(state, context, runtime=Runtime())), \
         Patch(mirror, 'send_group_reply', fail_send), \
         Patch(mirror, 'update_route_cursor', lambda route_key, **kwargs: cursor_updates.append({'route_key': route_key, **kwargs})), \
         Patch(mirror, 'complete_route_runs', lambda *_a, **_k: None), \
         Patch(mirror, 'extend_route_observe_window', lambda *_a, **_k: None), \
         Patch(mirror, 'audit', lambda event_type, **payload: audits.append((event_type, payload))):
        delivered = mirror._scan_route(route, worker_url='http://127.0.0.1:18916', dry_run=False)

    assert delivered == 1
    assert cursor_updates == [{'route_key': 'group:111840729', 'output_id': 'machine-review-output-1', 'timestamp_ms': 1_779_980_512_345}]
    assert any(event == 'qqma_mirror_output_plugin_handled' for event, _payload in audits)


def test_mirror_suppresses_plugin_declared_machine_output():
    output = {
        'id': 'recharge-output-1',
        'text': 'qqma_task_accepted_runner_owned：runner event_path=/tmp/e; allowed_commands=advance_runner',
        'timestamp_ms': 1_779_980_512_345,
        'run_id': 'recharge-run',
    }
    route = {
        'route_key': 'private:534612161',
        'session_id': 'agent:qqmanageragent:recharge',
        'scene': 'private',
        'user_id': '534612161',
        'active_run_ids': ['recharge-run'],
        'qqma_poll_until_ms': 9_999_999_999_999,
        'qqma_last_submit_ms': 1_779_980_500_000,
        'last_seen_timestamp_ms': 1_779_980_400_000,
        'last_seen_output_ids': [],
    }
    cursor_updates: list[dict] = []
    completed_runs: list[list[str]] = []
    audits: list[tuple[str, dict]] = []

    def fail_send(*_args, **_kwargs):
        raise AssertionError('QQMA recharge machine output must not be sent to QQ')

    with Patch(mirror, '_post_json', lambda *_a, **_k: {'outputs': [output]}), \
         Patch(mirror, '_turn_context_for_output', lambda *_a, **_k: {'task_type': 'plugin_machine_task', 'reply_delivery': {'_air_delivery_policy': {'suppress_final_output': True}}}), \
         Patch(mirror, 'send_private_reply', fail_send), \
         Patch(mirror, 'update_route_cursor', lambda route_key, **kwargs: cursor_updates.append({'route_key': route_key, **kwargs})), \
         Patch(mirror, 'complete_route_runs', lambda _route_key, run_ids: completed_runs.append(list(run_ids))), \
         Patch(mirror, 'extend_route_observe_window', lambda *_a, **_k: None), \
         Patch(mirror, 'audit', lambda event_type, **payload: audits.append((event_type, payload))):
        delivered = mirror._scan_route(route, worker_url='http://127.0.0.1:18916', dry_run=False)

    assert delivered == 0
    assert cursor_updates == [{'route_key': 'private:534612161', 'output_id': 'recharge-output-1', 'timestamp_ms': 1_779_980_512_345}]
    assert completed_runs == []
    suppressed = [payload for event, payload in audits if event == 'qqma_mirror_machine_review_output_suppressed']
    assert suppressed and suppressed[-1]['task_type'] == 'plugin_machine_task'
    assert suppressed[-1]['suppress_reason'] == 'delivery_policy'
    tool_events = [event for event, _payload in audits if event == 'qqma_session_tool_output_observed']
    assert tool_events == ['qqma_session_tool_output_observed']


def test_terminal_error_notice_respects_plugin_delivery_policy():
    route = {
        'route_key': 'private:operator',
        'session_id': 'agent:qqmanageragent:catalog-update',
        'scene': 'private',
        'user_id': 'operator',
    }
    completed: list[tuple[str, list[str], str]] = []

    def fail_send(*_args, **_kwargs):
        raise AssertionError('plugin-suppressed terminal error must not be sent to QQ')

    with Patch(mirror, 'turn_for_run', lambda _run_id: {
        'task_type': 'plugin_catalog_task',
        'reply_delivery': {'_air_delivery_policy': {'suppress_terminal_failure_notice': True}},
    }), Patch(mirror, 'send_private_reply', fail_send), Patch(
        mirror, '_complete_terminal_route_runs',
        lambda route_key, run_ids, *, status, output_id: completed.append((route_key, list(run_ids), status)),
    ), Patch(mirror, 'update_route_cursor', lambda *_args, **_kwargs: None):
        delivered = mirror._handle_terminal_listener_event(
            route,
            {'run_id': 'catalog-run', 'terminal_state': 'error', 'event_id': 'terminal-event'},
            dry_run=False,
            stream_id='stream-1',
            connection_generation=1,
        )

    assert delivered == 0
    assert completed == [('private:operator', ['catalog-run'], 'listener_error')]


def test_terminal_notice_depends_on_policy_not_task_name():
    route = {'route_key': 'private:operator', 'session_id': 's1', 'scene': 'private', 'user_id': 'operator'}
    sent = []
    with Patch(mirror, 'turn_for_run', lambda _run_id: {'task_type': 'group_proactive_topic', 'reply_delivery': {}}), \
         Patch(mirror, 'send_private_reply', lambda *args, **kwargs: sent.append(args) or {'success': True}), \
         Patch(mirror, '_complete_terminal_route_runs', lambda *_args, **_kwargs: None), \
         Patch(mirror, 'update_route_cursor', lambda *_args, **_kwargs: None):
        assert mirror._handle_terminal_listener_event(route, {'run_id': 'r1', 'terminal_state': 'error', 'event_id': 'e1'}, dry_run=False, stream_id='s', connection_generation=1) == 1
    assert len(sent) == 1


def test_expired_notice_respects_plugin_delivery_policy():
    route = {'route_key': 'group:g1', 'session_id': 's1', 'scene': 'group', 'group_id': 'g1', 'active_run_ids': ['r1']}
    marked = []
    with Patch(mirror, 'expire_pending_routes_without_final', lambda: [route]), \
         Patch(mirror, 'turn_for_run', lambda _run_id: {'task_type': 'any', 'reply_delivery': {'_air_delivery_policy': {'suppress_terminal_failure_notice': True}}}), \
         Patch(mirror, 'send_group_reply', lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('unexpected notice'))), \
         Patch(mirror, 'mark_route_run_terminal', lambda key, runs, *, status: marked.append((key, runs, status))), \
         Patch(mirror, 'audit', lambda *_args, **_kwargs: None):
        assert mirror._notify_expired_pending_routes() == 0
    assert marked == [('group:g1', ['r1'], 'expired_suppressed')]


if __name__ == '__main__':
    test_join_request_review_schema_detection()
    test_mirror_suppresses_runless_machine_review_even_when_turn_correlation_is_wrong()
    test_mirror_suppresses_plugin_declared_machine_output()
    test_terminal_error_notice_respects_plugin_delivery_policy()
    print('OK: QQMA machine review JSON is suppressed before QQ outbound')


def test_interaction_trigger_owns_output_action_policy_and_mirror_delivers_it():
    import time
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
    instance = InteractionTriggerPlugin()
    class Runtime:
        def qqma_output_postprocessors(self):
            return [{'plugin': 'interaction_trigger', 'name': 'interaction_trigger_output_action',
                     'operation': 'interaction_trigger.qqma_output_action.v1', 'metadata_keys': ['user_id', 'air_output_action']}]
        def dispatch_named_legacy(self, name, content, context):
            assert name == 'interaction_trigger'
            return instance.on_message(PluginContext.from_legacy(content, context)).to_legacy()

    route = {'route_key': 'group:111840729', 'session_id': 'agent:qqmanageragent:conv:test',
             'scene': 'group', 'group_id': '111840729', 'active_run_ids': ['tick-run'],
             'qqma_poll_until_ms': 9_999_999_999_999, 'last_seen_timestamp_ms': 0, 'last_seen_output_ids': []}
    turn = {'task_type': 'group_proactive_topic', 'reply_delivery': {'allow_poke': True, 'poke_user_ids': ['10001', '10002']}}
    sent = []
    def fail_text(*_a, **_k): raise AssertionError('action output must not be sent as plain text')
    for requested_id, expected_calls in [('10002', 1), ('99999', 1)]:
        output = {'id': 'poke-'+requested_id, 'run_id': 'tick-run', 'timestamp_ms': int(time.time()*1000),
                  'text': json.dumps({'reply': 'POKE', 'user_id': requested_id})}
        with Patch(mirror, '_post_json', lambda *_a, **_k: {'outputs': [output]}), \
             Patch(mirror, '_turn_context_for_output', lambda *_a, **_k: turn), \
             Patch(mirror, 'run_qqma_output_postprocessors', lambda state, context: run_qqma_output_postprocessors(state, context, runtime=Runtime())), \
             Patch(mirror, '_send_group_poke', lambda group, user, **_k: sent.append((group, user)) or {'success': True}), \
             Patch(mirror, '_enqueue_memory_build_from_output', lambda *_a, **_k: None), \
             Patch(mirror, 'send_group_reply', fail_text), \
             Patch(mirror, 'update_route_cursor', lambda *_a, **_k: None), \
             Patch(mirror, 'complete_route_runs', lambda *_a, **_k: None), \
             Patch(mirror, 'extend_route_observe_window', lambda *_a, **_k: None), \
             Patch(mirror, 'audit', lambda *_a, **_k: None):
            assert mirror._scan_route(route, worker_url='http://127.0.0.1:18916', dry_run=False) == 1
        assert len(sent) == expected_calls
    assert sent == [('111840729', '10002')]


def test_interaction_trigger_action_respects_group_scope():
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
    state = {'reply': 'POKE', 'metadata': {'user_id': '10002'}, 'audit_events': [], 'media': [], 'delivery_effects': []}
    context = {'scene': 'group', 'group_id': '111840729', 'source_kind': 'mirror_reply', 'turn_context': {
        'task_type': 'group_proactive_topic', 'reply_delivery': {'allow_poke': True, 'poke_user_ids': ['10002']},
    }}
    for config, expected in [({'scope': {'default': 'disabled', 'enabled_groups': []}}, False),
                             ({'scope': {'default': 'enabled', 'disabled_groups': ['111840729']}}, False),
                             ({'scope': {'default': 'disabled', 'enabled_groups': ['111840729']}}, True)]:
        payload = {'state': json.loads(json.dumps(state)), 'context': context}
        result = InteractionTriggerPlugin(config=config).on_message(PluginContext.from_legacy('', {
            '_qqa_internal_operation': 'interaction_trigger.qqma_output_action.v1', '_qqa_internal_payload': payload,
        })).to_legacy()['decision']['state']
        assert ('air_output_action' in result['metadata']) is expected
    class DisabledRuntime:
        def qqma_output_postprocessors(self): return []
        def dispatch_named_legacy(self, *_args): raise AssertionError('disabled plugin must not run')
    result = run_qqma_output_postprocessors(state, context, runtime=DisabledRuntime())
    assert 'air_output_action' not in result['metadata']


def test_model_metadata_cannot_forge_a_plugin_output_action():
    forged = {'user_id': '1002', 'air_output_action': {'type': 'poke', 'target_id': '1002', 'reason': 'ok', 'requested_target_id': ''}}
    with Patch(mirror, '_normalized_output', lambda *_a: ('normal reply', forged.copy())), \
         Patch(mirror, 'run_qqma_output_postprocessors', lambda state, _context: state):
        _, metadata, _, _ = mirror._postprocess_final_output(
            {'id': 'o1'}, {'scene': 'group', 'group_id': '111840729'}, {},
            output_id='o1', output_type='final', terminal_run_id='r1', timestamp_ms=1,
        )
    assert 'air_output_action' not in metadata
