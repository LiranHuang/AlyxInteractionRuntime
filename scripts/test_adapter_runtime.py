#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / 'qq_agent_service'
for path in (str(ROOT), str(SERVICE)):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(SERVICE))
sys.path.insert(0, str(ROOT))

from app.adapter_runtime import build_qq_adapter_runtime
from qq_agent_service.app.snowluma_client import get_snowluma_client


def test_snowluma_runtime_projects_existing_provider_owners() -> None:
    resolver_calls: list[tuple[str, str]] = []

    def resolver(path: str, base_url: str) -> str:
        resolver_calls.append((path, base_url))
        return f'https://assets.invalid/{Path(path).name}'

    default_runtime = build_qq_adapter_runtime(public_asset_url_resolver=resolver)
    runtime = build_qq_adapter_runtime(public_asset_url_resolver=resolver, adapter_id='snowluma')
    assert default_runtime.provider_id == 'snowluma'
    assert runtime.provider_id == 'snowluma'
    assert runtime.client is get_snowluma_client()
    assert runtime.auth.header_name == 'Authorization'
    assert runtime.route_key_for_message_type('group') == 'qq_group_default'
    assert runtime.route_key_for_message_type('private') == 'qq_friend_default'
    assert runtime.outbound_target('group') == {'system': 'snowluma', 'route_key': 'qq_group_default'}
    delivery = runtime.inbound_delivery_projection({'metadata': {'transport': 'qqbot', 'raw_message_id': 42}})
    assert delivery == {'transport': 'qqbot', 'raw_message_id': '42', 'quote_message_id': '42'}
    observed = runtime.observed_reply_delivery_projection({'metadata': {'transport': 'snowluma', 'raw_message_id': 43, 'snowluma_account_generation': 7}})
    assert observed == {'transport': 'snowluma', 'snowluma_account_generation': 7, 'quote_message_id': '43', 'observed_reply_delivery': 'snowluma_quote_no_at'}
    assert runtime.format_group_reply('收到喵', '534612161', 'group', delivery) == '收到喵'
    assert runtime.format_group_reply('收到喵', '534612161', 'group', observed) == '@534612161 收到喵'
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


def test_unsupported_adapter_selection_fails_closed() -> None:
    try:
        build_qq_adapter_runtime(public_asset_url_resolver=lambda _path, _base: None, adapter_id='napcat')
    except RuntimeError as exc:
        assert str(exc) == 'unsupported_qq_adapter:napcat'
    else:
        raise AssertionError('unsupported adapter selection must fail closed')


def test_invalid_auth_configuration_fails_closed() -> None:
    previous = os.environ.get('ALYX_RUNTIME_SNOWLUMA_CONFIG_PATH')
    with tempfile.TemporaryDirectory() as temporary_directory:
        config_path = Path(temporary_directory) / 'snowluma.yaml'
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
            os.environ['ALYX_RUNTIME_SNOWLUMA_CONFIG_PATH'] = str(config_path)
            for config_text, expected_error in cases:
                config_path.write_text(config_text, encoding='utf-8')
                try:
                    build_qq_adapter_runtime(public_asset_url_resolver=lambda _path, _base: None)
                except RuntimeError as exc:
                    assert str(exc) == expected_error
                else:
                    raise AssertionError(f'invalid adapter auth config must fail closed: {expected_error}')
        finally:
            if previous is None:
                os.environ.pop('ALYX_RUNTIME_SNOWLUMA_CONFIG_PATH', None)
            else:
                os.environ['ALYX_RUNTIME_SNOWLUMA_CONFIG_PATH'] = previous


def test_runtime_replacements_are_immutable_projections() -> None:
    runtime = build_qq_adapter_runtime(public_asset_url_resolver=lambda _path, _base: None, adapter_id='snowluma')
    disabled = runtime.with_auth_enabled(False)
    assert runtime.auth.enabled is True
    assert disabled.auth.enabled is False
    assert disabled.client is runtime.client


if __name__ == '__main__':
    test_snowluma_runtime_projects_existing_provider_owners()
    test_unsupported_adapter_selection_fails_closed()
    test_invalid_auth_configuration_fails_closed()
    test_runtime_replacements_are_immutable_projections()
    print('OK: adapter runtime composition verified')
