from __future__ import annotations

from app import main as app_main
from app.main import _handle_main_group_unauthorized_inviter, _is_system_event_ignored_for_chat


def assert_ignored(body: dict, expected_prefix: str) -> None:
    ignored, reason = _is_system_event_ignored_for_chat(body)
    assert ignored, (body, reason)
    assert reason.startswith(expected_prefix), (body, reason, expected_prefix)


def assert_not_ignored(body: dict) -> None:
    ignored, reason = _is_system_event_ignored_for_chat(body)
    assert not ignored, (body, reason)


def assert_main_group_invite_guard() -> None:
    calls: list[tuple[str, dict, int]] = []

    class FakeSnowlumaClient:
        def call_api(self, api: str, params: dict, timeout: int = 0) -> dict:
            calls.append((api, dict(params), timeout))
            return {'ok': True, 'status_code': 200}

    orig_client = app_main.get_snowluma_client
    orig_dry_run = app_main.staging_outbound_dry_run
    try:
        app_main.get_snowluma_client = lambda: FakeSnowlumaClient()
        app_main.staging_outbound_dry_run = lambda: False
        result = _handle_main_group_unauthorized_inviter({
            'post_type': 'notice',
            'notice_type': 'group_increase',
            'sub_type': 'invite',
            'group_id': '111840729',
            'user_id': '2598066179',
            'operator_id': '123456789',
        })
        assert result.get('handled') is True and result.get('status') == 'kicked_unauthorized_inviter', result
        assert calls == [('set_group_kick', {'group_id': 111840729, 'user_id': 2598066179, 'reject_add_request': False}, 12)], calls

        calls.clear()
        allowed = _handle_main_group_unauthorized_inviter({
            'post_type': 'notice',
            'notice_type': 'group_increase',
            'sub_type': 'invite',
            'group_id': '111840729',
            'user_id': '2598066179',
            'operator_id': '534612161',
        })
        assert allowed.get('handled') is False and allowed.get('status') == 'allowed_inviter', allowed
        assert not calls, calls

        approved = _handle_main_group_unauthorized_inviter({
            'post_type': 'notice',
            'notice_type': 'group_increase',
            'sub_type': 'approve',
            'group_id': '111840729',
            'user_id': '2598066179',
            'operator_id': '123456789',
        })
        assert approved.get('handled') is False and approved.get('status') == 'not_invite_increase', approved
        assert not calls, calls

        external = _handle_main_group_unauthorized_inviter({
            'post_type': 'notice',
            'notice_type': 'group_increase',
            'sub_type': 'invite',
            'group_id': '894271601',
            'user_id': '2598066179',
            'operator_id': '123456789',
        })
        assert external.get('handled') is False and external.get('status') == 'not_main_group', external
        assert not calls, calls
    finally:
        app_main.get_snowluma_client = orig_client
        app_main.staging_outbound_dry_run = orig_dry_run


def main() -> None:
    assert_ignored({'post_type': 'notice', 'notice_type': 'essence', 'message_type': 'group', 'group_id': 1}, 'notice:essence')
    assert_ignored({'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke', 'message_type': 'group', 'group_id': 1}, 'notice:notify:poke')
    assert_ignored({'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'honor', 'message_type': 'group', 'group_id': 1}, 'notice:notify:honor')
    assert_ignored({'post_type': 'notice', 'notice_type': 'group_upload', 'message_type': 'group', 'group_id': 1}, 'notice:group_upload')
    assert_ignored({'post_type': 'meta_event', 'meta_event_type': 'heartbeat'}, 'meta_event:heartbeat')
    assert_ignored({'notice_type': 'notify', 'sub_type': 'poke', 'group_id': 1, 'user_id': 2}, 'system_event:notify')

    assert_not_ignored({'post_type': 'message', 'message_type': 'group', 'group_id': 1, 'user_id': 2, 'message': [{'type': 'text', 'data': {'text': '@Alyx help'}}]})
    assert_not_ignored({'post_type': 'notice', 'notice_type': 'group_increase', 'group_id': 1, 'user_id': 2})
    assert_main_group_invite_guard()
    print('OK: Snowluma system event filter verified')


if __name__ == '__main__':
    main()
