#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / 'alyx_interaction_runtime'
for path in (str(ROOT), str(SERVICE)):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(SERVICE))
sys.path.insert(0, str(ROOT))

_RUNTIME = tempfile.TemporaryDirectory(prefix='alyx-adapter-runtime-test-')
_RUNTIME_ROOT = Path(_RUNTIME.name) / 'runtime'
_RUNTIME_ROOT.mkdir()
_SNOWLUMA_CONFIG_PATH = _RUNTIME_ROOT / 'snowluma.yaml'
(_RUNTIME_ROOT / 'alyx-runtime.runtime-config.yaml').write_text(
    'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
_SNOWLUMA_CONFIG_PATH.write_text(
    'snowluma:\n'
    '  auth: {enabled: true, header_name: Authorization, token: configured-token}\n'
    '  mapping: {group_scene_route: qq_group_default, private_scene_route: qq_friend_default}\n'
    '  accounts: {default: {self_id: "2267236706"}}\n',
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
_OPENCLAW_CONFIG = Path(_RUNTIME.name) / 'openclaw.json'
_OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN = Path(_RUNTIME.name) / 'openclaw'
_OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW_CONFIG),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
})
os.environ.pop('ALYX_SNOWLUMA_WEBHOOK_TOKEN', None)
os.environ.pop('ALYX_SNOWLUMA_API_TOKEN', None)
os.environ.pop('ALYX_RUNTIME_SNOWLUMA_CONFIG_PATH', None)

from app.adapter_runtime import (
    active_qq_adapter_client,
    active_qq_adapter_runtime,
    build_qq_adapter_runtime,
    register_active_qq_adapter_runtime,
)
from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
from app.adapters.snowluma_adapter import build_snowluma_action_dispatcher


def test_snowluma_runtime_projects_existing_provider_owners() -> None:
    resolver_calls: list[tuple[str, str]] = []

    def resolver(path: str, base_url: str) -> str:
        resolver_calls.append((path, base_url))
        return f'https://assets.invalid/{Path(path).name}'

    default_runtime = build_qq_adapter_runtime(public_asset_url_resolver=resolver)
    runtime = build_qq_adapter_runtime(public_asset_url_resolver=resolver, adapter_id='snowluma')
    register_active_qq_adapter_runtime(runtime)
    assert default_runtime.provider_id == 'snowluma'
    assert runtime.provider_id == 'snowluma'
    assert runtime.client is get_snowluma_client()
    assert active_qq_adapter_runtime() is runtime
    assert active_qq_adapter_client() is runtime.client
    assert runtime.auth.header_name == 'Authorization'
    assert runtime.route_key_for_message_type('group') == 'qq_group_default'
    assert runtime.route_key_for_message_type('private') == 'qq_friend_default'
    assert runtime.outbound_target('group') == {'system': 'snowluma', 'route_key': 'qq_group_default'}
    delivery = runtime.inbound_delivery_projection({'metadata': {'transport': 'qqbot', 'raw_message_id': 42}})
    assert delivery == {'transport': 'qqbot', 'raw_message_id': '42', 'quote_message_id': '42'}
    observed = runtime.observed_reply_delivery_projection({'metadata': {'transport': 'snowluma', 'raw_message_id': 43, 'snowluma_account_generation': 7}})
    assert observed == {'transport': 'snowluma', 'snowluma_account_generation': 7, 'quote_message_id': '43', 'observed_reply_delivery': 'snowluma_quote_no_at'}
    assert runtime.format_group_reply('收到喵', '534612161', 'group', delivery) == '收到喵'
    assert runtime.format_group_reply('收到喵', '534612161', 'group', observed) == '收到喵'
    payload = runtime.outbound_payload({
        'content_type': 'image',
        'content': {'text': ''},
        'media': {'image_path': '/tmp/adapter-runtime.png'},
        'conversation_ref': {'id': '123'},
    }, scene='group')
    assert payload == {
        'message_type': 'group',
        'group_id': '123',
        'message': [{'type': 'image', 'data': {'file': 'https://assets.invalid/adapter-runtime.png'}}],
    }
    assert resolver_calls and resolver_calls[0][0] == '/tmp/adapter-runtime.png'


def test_active_runtime_requires_explicit_registration() -> None:
    try:
        active_qq_adapter_runtime()
    except RuntimeError as exc:
        assert str(exc) == 'active_adapter_runtime_unregistered'
    else:
        raise AssertionError('action consumers must not create a provider fallback runtime')


def test_adapter_identity_tracks_active_account_without_local_fallback() -> None:
    from unittest.mock import patch
    from alyx_interaction_runtime.app import snowluma_account_runtime as accounts
    active = {'ids': {'10001'}}
    with patch.object(accounts, 'bot_user_ids', lambda: set(active['ids'])):
        runtime = build_qq_adapter_runtime(public_asset_url_resolver=lambda _path, _base: None, adapter_id='snowluma')
        assert runtime.self_user_ids() == {'10001'} and runtime.is_self_user_id('10001')
        active['ids'] = {'10002'}
        assert runtime.self_user_ids() == {'10002'} and not runtime.is_self_user_id('10001')
        active['ids'] = set()
        assert runtime.self_user_ids() == set()


def test_unconfigured_napcat_selection_fails_closed() -> None:
    try:
        build_qq_adapter_runtime(public_asset_url_resolver=lambda _path, _base: None, adapter_id='napcat')
    except RuntimeError as exc:
        assert str(exc) == 'napcat_adapter_not_selected'
    else:
        raise AssertionError('unsupported adapter selection must fail closed')


def test_invalid_auth_configuration_fails_closed() -> None:
    original_text = _SNOWLUMA_CONFIG_PATH.read_text(encoding='utf-8')
    cases = (
        ('snowluma: {}\n', 'adapter_runtime_snowluma_auth_invalid'),
        ('snowluma:\n  auth: []\n', 'adapter_runtime_snowluma_auth_invalid'),
        ('snowluma:\n  auth:\n    header_name: Authorization\n    token: configured\n', 'adapter_runtime_snowluma_auth_enabled_invalid'),
        ('snowluma:\n  auth:\n    enabled: "yes"\n    header_name: Authorization\n    token: configured\n', 'adapter_runtime_snowluma_auth_enabled_invalid'),
        ('snowluma:\n  auth:\n    enabled: false\n    token: configured\n', 'adapter_runtime_snowluma_auth_header_invalid'),
        ('snowluma:\n  auth:\n    enabled: false\n    header_name: ""\n    token: configured\n', 'adapter_runtime_snowluma_auth_header_invalid'),
        ('snowluma:\n  auth:\n    enabled: false\n    header_name: 42\n    token: configured\n', 'adapter_runtime_snowluma_auth_header_invalid'),
        ('snowluma:\n  auth:\n    enabled: false\n    header_name: "Bad Header"\n    token: configured\n', 'adapter_runtime_snowluma_auth_header_invalid'),
        ('snowluma:\n  auth:\n    enabled: true\n    header_name: Authorization\n', 'adapter_runtime_snowluma_auth_token_invalid'),
        ('snowluma:\n  auth:\n    enabled: true\n    header_name: Authorization\n    token: "   "\n', 'adapter_runtime_snowluma_auth_token_invalid'),
    )
    try:
        for config_text, expected_error in cases:
            _SNOWLUMA_CONFIG_PATH.write_text(config_text, encoding='utf-8')
            try:
                build_qq_adapter_runtime(public_asset_url_resolver=lambda _path, _base: None)
            except RuntimeError as exc:
                assert str(exc) == expected_error
            else:
                raise AssertionError(f'invalid adapter auth config must fail closed: {expected_error}')
    finally:
        _SNOWLUMA_CONFIG_PATH.write_text(original_text, encoding='utf-8')


def test_instance_environment_separates_snowluma_credentials() -> None:
    original_text = _SNOWLUMA_CONFIG_PATH.read_text(encoding='utf-8')
    os.environ['ALYX_SNOWLUMA_WEBHOOK_TOKEN'] = 'instance-webhook-token'
    os.environ['ALYX_SNOWLUMA_API_TOKEN'] = 'instance-api-token'
    try:
        _SNOWLUMA_CONFIG_PATH.write_text(
            'snowluma:\n'
            '  onebot_base: http://snowluma.invalid\n'
            '  auth: {enabled: true, header_name: Authorization, token: ""}\n'
            '  mapping: {group_scene_route: qq_group_default, private_scene_route: qq_friend_default}\n'
            '  accounts: {default: {self_id: "2267236706", token: ""}}\n',
            encoding='utf-8',
        )
        runtime = build_qq_adapter_runtime(public_asset_url_resolver=lambda _path, _base: None)
        from alyx_interaction_runtime.app.snowluma_client import SnowlumaClientService
        from alyx_interaction_runtime.app.snowluma_account_lifecycle import snowluma_connection
        assert runtime.auth.token == 'instance-webhook-token'
        client = SnowlumaClientService()
        assert client.snowluma_onebot_base == 'http://snowluma.invalid'
        assert client.snowluma_account_id == '2267236706'
        assert client.snowluma_access_token == 'instance-api-token'
        assert snowluma_connection()['access_token'] == 'instance-api-token'
    finally:
        os.environ.pop('ALYX_SNOWLUMA_WEBHOOK_TOKEN', None)
        os.environ.pop('ALYX_SNOWLUMA_API_TOKEN', None)
        _SNOWLUMA_CONFIG_PATH.write_text(original_text, encoding='utf-8')


def test_runtime_replacements_are_immutable_projections() -> None:
    runtime = build_qq_adapter_runtime(public_asset_url_resolver=lambda _path, _base: None, adapter_id='snowluma')
    disabled = runtime.with_auth_enabled(False)
    assert runtime.auth.enabled is True
    assert disabled.auth.enabled is False
    assert disabled.client is runtime.client


def test_snowluma_actions_keep_delivery_generation_and_fail_closed() -> None:
    calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []
    class FakeClient:
        def send_group_msg(self, *args: object, **kwargs: object) -> dict[str, object]:
            calls.append(('send_group_msg', args, kwargs))
            return {'ok': True, 'status_code': 200, 'body': {}}
    dispatch = build_snowluma_action_dispatcher(FakeClient())
    result = dispatch('send_group_text', {'target_id': '123', 'message': 'hello', 'delivery_context': {'snowluma_account_generation': 7}})
    assert result['ok'] is True
    assert calls == [('send_group_msg', ('123', 'hello'), {'expected_generation': 7})]
    runtime = build_qq_adapter_runtime(public_asset_url_resolver=lambda _path, _base: None, adapter_id='snowluma')
    try:
        runtime.perform_action('not_a_real_action')
    except RuntimeError as exc:
        assert str(exc) == 'unsupported_adapter_action:not_a_real_action'
    else:
        raise AssertionError('unknown provider actions must fail closed')


if __name__ == '__main__':
    test_active_runtime_requires_explicit_registration()
    test_snowluma_runtime_projects_existing_provider_owners()
    test_adapter_identity_tracks_active_account_without_local_fallback()
    test_unconfigured_napcat_selection_fails_closed()
    test_invalid_auth_configuration_fails_closed()
    test_instance_environment_separates_snowluma_credentials()
    test_runtime_replacements_are_immutable_projections()
    test_snowluma_actions_keep_delivery_generation_and_fail_closed()
    print('OK: adapter runtime composition verified')
