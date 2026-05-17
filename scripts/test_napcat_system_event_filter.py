from __future__ import annotations

from app.main import _is_system_event_ignored_for_chat


def assert_ignored(body: dict, expected_prefix: str) -> None:
    ignored, reason = _is_system_event_ignored_for_chat(body)
    assert ignored, (body, reason)
    assert reason.startswith(expected_prefix), (body, reason, expected_prefix)


def assert_not_ignored(body: dict) -> None:
    ignored, reason = _is_system_event_ignored_for_chat(body)
    assert not ignored, (body, reason)


def main() -> None:
    assert_ignored({'post_type': 'notice', 'notice_type': 'essence', 'message_type': 'group', 'group_id': 1}, 'notice:essence')
    assert_ignored({'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke', 'message_type': 'group', 'group_id': 1}, 'notice:notify:poke')
    assert_ignored({'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'honor', 'message_type': 'group', 'group_id': 1}, 'notice:notify:honor')
    assert_ignored({'post_type': 'notice', 'notice_type': 'group_upload', 'message_type': 'group', 'group_id': 1}, 'notice:group_upload')
    assert_ignored({'post_type': 'meta_event', 'meta_event_type': 'heartbeat'}, 'meta_event:heartbeat')
    assert_ignored({'notice_type': 'notify', 'sub_type': 'poke', 'group_id': 1, 'user_id': 2}, 'system_event:notify')

    assert_not_ignored({'post_type': 'message', 'message_type': 'group', 'group_id': 1, 'user_id': 2, 'message': [{'type': 'text', 'data': {'text': '@Alyx help'}}]})
    assert_not_ignored({'post_type': 'notice', 'notice_type': 'group_increase', 'group_id': 1, 'user_id': 2})
    print('OK: NapCat system event filter verified')


if __name__ == '__main__':
    main()
