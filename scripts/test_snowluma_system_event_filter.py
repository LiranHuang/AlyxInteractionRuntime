from __future__ import annotations

from pathlib import Path

from app.adapters.snowluma_inbound import classify_snowluma_inbound_event
from plugins.join_workflows.plugin import JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION, JoinWorkflowsPlugin
from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginServices


def assert_ignored(body: dict, expected_prefix: str) -> None:
    route = classify_snowluma_inbound_event(body)
    assert route.kind == 'ignored', (body, route)
    assert route.reason.startswith(expected_prefix), (body, route.reason, expected_prefix)


def assert_not_ignored(body: dict) -> None:
    route = classify_snowluma_inbound_event(body)
    assert route.kind != 'ignored', (body, route)


def assert_route(body: dict, kind: str, hook: str = '') -> None:
    route = classify_snowluma_inbound_event(body, fallback_self_id='2267236706')
    assert (route.kind, route.hook) == (kind, hook), (body, route)


def assert_main_group_invite_guard() -> None:
    calls: list[tuple[str, dict, int]] = []
    downstream: list[dict] = []
    runtime_config = {'staging': {'outbound_dry_run': False}}

    class FakeSnowlumaClient:
        def call_api(self, api: str, params: dict, timeout: int = 0) -> dict:
            calls.append((api, dict(params), timeout))
            return {'ok': True, 'status_code': 200}

    bridge = FrameworkBridge(
        feature_config=lambda _feature: {}, project_root=__import__('pathlib').Path('.'), service_root=__import__('pathlib').Path('.'),
        session_key=lambda value: value, audit_event=lambda _event, _payload: None, preview_text=lambda value, _limit: value,
        safe_group_id=lambda value: value, worker_post_json=lambda *_args: {}, send_group_text=lambda *_args, **_kwargs: {}, mark_group_essence=lambda _message_id: {},
        runtime_config_loader=lambda: runtime_config,
        group_member_kicker=lambda group_id, user_id, reject_add_request, timeout_seconds: calls.append(('set_group_kick', {'group_id': int(group_id), 'user_id': int(user_id), 'reject_add_request': reject_add_request}, timeout_seconds)) or {'ok': True, 'status_code': 200},
    )
    plugin = JoinWorkflowsPlugin(services=PluginServices(framework=bridge))
    orig_downstream = plugin.handle_group_increase
    try:
        plugin.handle_group_increase = lambda event, *, audit: downstream.append(dict(event)) or {'rename_result': {'handled': True}, 'welcome_result': {'handled': True}}
        result = plugin.on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION,
            '_alyx_internal_payload': {'hook': 'notice.group_increase', 'transport': 'snowluma', 'event': {
            'post_type': 'notice',
            'notice_type': 'group_increase',
            'sub_type': 'invite',
            'group_id': '111840729',
            'user_id': '2598066179',
            'operator_id': '123456789',
            }},
        })).to_legacy()
        assert isinstance(result, dict) and result['decision']['outcome'] == 'onebot_inbound_hook_response', result
        assert result['decision']['status'] == 200, result
        assert result['decision']['body']['invite_guard_result'].get('status') == 'kicked_unauthorized_inviter', result
        assert calls == [('set_group_kick', {'group_id': 111840729, 'user_id': 2598066179, 'reject_add_request': False}, 12)], calls
        assert not downstream, downstream

        calls.clear()
        allowed = plugin.on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION,
            '_alyx_internal_payload': {'hook': 'notice.group_increase', 'transport': 'snowluma', 'event': {
            'post_type': 'notice',
            'notice_type': 'group_increase',
            'sub_type': 'invite',
            'group_id': '111840729',
            'user_id': '2598066179',
            'operator_id': '534612161',
            }},
        })).to_legacy()
        assert isinstance(allowed, dict) and allowed['decision']['body']['rename_result'] == {'handled': True}, allowed
        assert not calls, calls
        assert len(downstream) == 1, downstream

        approved = plugin.on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION,
            '_alyx_internal_payload': {'hook': 'notice.group_increase', 'transport': 'snowluma', 'event': {
            'post_type': 'notice',
            'notice_type': 'group_increase',
            'sub_type': 'approve',
            'group_id': '111840729',
            'user_id': '2598066179',
            'operator_id': '123456789',
            }},
        })).to_legacy()
        assert isinstance(approved, dict) and approved['decision']['body']['welcome_result'] == {'handled': True}, approved
        assert not calls, calls

        external = plugin.on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION,
            '_alyx_internal_payload': {'hook': 'notice.group_increase', 'transport': 'snowluma', 'event': {
            'post_type': 'notice',
            'notice_type': 'group_increase',
            'sub_type': 'invite',
            'group_id': '894271601',
            'user_id': '2598066179',
            'operator_id': '123456789',
            }},
        })).to_legacy()
        assert isinstance(external, dict) and external['decision']['body']['rename_result'] == {'handled': True}, external
        assert not calls, calls
        runtime_config['staging']['outbound_dry_run'] = True
        dry_run = plugin.on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION,
            '_alyx_internal_payload': {'hook': 'notice.group_increase', 'transport': 'snowluma', 'event': {'group_id': '111840729', 'user_id': '2598066179', 'sub_type': 'invite', 'operator_id': '123456789'}},
        })).to_legacy()
        assert isinstance(dry_run, dict) and dry_run['decision']['body']['invite_guard_result'].get('status') == 'dry_run_kicked_unauthorized_inviter', dry_run
        assert not calls, calls
    finally:
        plugin.handle_group_increase = orig_downstream


def main() -> None:
    assert_ignored({'post_type': 'notice', 'notice_type': 'essence', 'message_type': 'group', 'group_id': 1}, 'notice:essence')
    assert_ignored({'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke', 'message_type': 'group', 'group_id': 1}, 'notice:notify:poke')
    assert_ignored({'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'honor', 'message_type': 'group', 'group_id': 1}, 'notice:notify:honor')
    assert_ignored({'post_type': 'notice', 'notice_type': 'group_upload', 'message_type': 'group', 'group_id': 1}, 'notice:group_upload')
    assert_ignored({'post_type': 'meta_event', 'meta_event_type': 'heartbeat'}, 'meta_event:heartbeat')
    assert_ignored({'notice_type': 'notify', 'sub_type': 'poke', 'group_id': 1, 'user_id': 2}, 'system_event:notify')

    assert_route({'post_type': 'message', 'message_type': 'group', 'group_id': 1, 'user_id': 2, 'message': [{'type': 'text', 'data': {'text': '@Alyx help'}}]}, 'chat')
    assert_route({'post_type': 'request', 'request_type': 'friend'}, 'hook', 'request.friend')
    assert_route({'post_type': 'request', 'request_type': 'group', 'sub_type': 'add'}, 'hook', 'request.group_add')
    assert_route({'post_type': 'notice', 'notice_type': 'group_increase', 'group_id': 1, 'user_id': 2}, 'hook', 'notice.group_increase')
    assert_route({'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke', 'self_id': '2267236706', 'target_id': '2267236706', 'user_id': '42'}, 'poke_self', 'notice.poke_self')
    assert_ignored({'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke', 'self_id': '2267236706', 'target_id': '2267236706'}, 'notice:notify:poke')
    main_source = (Path(__file__).resolve().parents[1] / 'app' / 'main.py').read_text(encoding='utf-8')
    assert 'def _is_system_event_ignored_for_chat' not in main_source
    assert 'def _is_user_poke_to_self' not in main_source
    assert 'QQ_ADAPTER_RUNTIME.classify_inbound_event(' in main_source
    assert_main_group_invite_guard()
    print('OK: Snowluma system event filter verified')


if __name__ == '__main__':
    main()
