from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from alyx_interaction_runtime.app import qqbot_transport as transport


@contextmanager
def patch_attr(obj: Any, name: str, value: Any):
    previous = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, previous)


def test_qqbot_action_payloads_use_native_openids() -> None:
    calls: list[tuple[str, dict[str, Any], int]] = []
    client = transport.QQBotTransport()

    def fake_config() -> dict[str, Any]:
        return {
            'account_id': 'default',
            'inbound': {'token': 'token'},
            'outbound': {'action_url': 'http://127.0.0.1/action', 'timeout_seconds': 9},
        }

    def fake_native(kind: str, canonical: Any) -> str:
        return {
            ('group', '111'): 'GROUP_OPENID',
            ('user', '222'): 'USER_OPENID',
        }.get((kind, str(canonical)), '')

    def fake_post(url: str, payload: dict[str, Any], *, timeout_seconds: int) -> dict[str, Any]:
        calls.append((url, payload, timeout_seconds))
        return {'ok': True, 'status_code': 200, 'body': {}, 'transport': 'qqbot'}

    with patch_attr(transport, 'load_qqbot_adapter_config', fake_config), \
            patch_attr(transport, 'native_identity', fake_native), \
            patch_attr(client, '_post_route', fake_post):
        assert client.set_group_ban('111', '222', 300)['ok'] is True
        assert client.delete_msg('MESSAGE', group_id='111')['ok'] is True
        assert client.set_input_status('222')['ok'] is True

    assert calls[0][1] == {
        'action': 'set_group_mute',
        'target': 'qqbot:group:GROUP_OPENID',
        'member_openid': 'USER_OPENID',
        'duration_seconds': 300,
    }
    assert calls[1][1] == {
        'action': 'recall_message',
        'target': 'qqbot:group:GROUP_OPENID',
        'message_id': 'MESSAGE',
    }
    assert calls[2][1] == {
        'action': 'input_notify',
        'target': 'qqbot:c2c:USER_OPENID',
        'reply_to_id': '',
        'duration_seconds': 60,
    }
    assert all(url == 'http://127.0.0.1/action' and timeout == 9 for url, _payload, timeout in calls)


def test_join_review_requires_existing_native_user_mapping() -> None:
    client = transport.QQBotTransport()

    def fake_config() -> dict[str, Any]:
        return {
            'account_id': 'default',
            'inbound': {'token': 'token'},
            'outbound': {'action_url': 'http://127.0.0.1/action'},
        }

    def fake_native(kind: str, canonical: Any) -> str:
        return 'GROUP_OPENID' if kind == 'group' else ''

    with patch_attr(transport, 'load_qqbot_adapter_config', fake_config), \
            patch_attr(transport, 'native_identity', fake_native):
        result = client.set_group_add_request('111', '222', 'REQUEST', approve=True)

    assert result['ok'] is False
    assert result['error'] == 'qqbot_user_unconfigured'


def test_qqbot_context_selects_qqbot_for_unmapped_target_without_fallback() -> None:
    fake = object()
    name, client = transport.message_transport('999', is_group=True, snowluma_client=fake, transport='qqbot')
    assert name == 'qqbot'
    assert client is transport._QQBOT_TRANSPORT


def test_default_context_selects_original_snowluma_client_even_for_mapped_target() -> None:
    fake = object()
    name, client = transport.message_transport('111', is_group=True, snowluma_client=fake)
    assert name == 'snowluma'
    assert client is fake


def test_onebot_context_reports_effective_snowluma_runtime() -> None:
    class FakeSnowLuma:
        @staticmethod
        def effective_runtime() -> str:
            return 'snowluma'

    fake = FakeSnowLuma()
    name, client = transport.message_transport('111', is_group=True, snowluma_client=fake)
    assert name == 'snowluma'
    assert client is fake


if __name__ == '__main__':
    test_qqbot_action_payloads_use_native_openids()
    test_join_review_requires_existing_native_user_mapping()
    test_qqbot_context_selects_qqbot_for_unmapped_target_without_fallback()
    test_default_context_selects_original_snowluma_client_even_for_mapped_target()
    test_onebot_context_reports_effective_snowluma_runtime()
    print('qqbot transport action tests passed')
