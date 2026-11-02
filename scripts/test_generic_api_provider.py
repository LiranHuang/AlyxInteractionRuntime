from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alyx_interaction_runtime.app import generic_api_provider as provider


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeClient:
    calls: list[dict] = []
    payload = {'choices': [{'message': {'content': 'generic provider reply'}}]}

    def __init__(self, *, timeout):
        self.timeout = timeout

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def post(self, endpoint, *, json, headers):
        self.calls.append({'endpoint': endpoint, 'json': json, 'headers': headers, 'timeout': self.timeout})
        return FakeResponse(self.payload)


def expect_provider_error(callback, expected: str) -> None:
    try:
        callback()
    except provider.GenericAPIProviderError as exc:
        assert exc.code == expected
    else:
        raise AssertionError(f'expected GenericAPIProviderError({expected!r})')


def generic_config() -> dict:
    return {
        'enabled': True,
        'endpoint': 'https://example.invalid/v1/chat/completions',
        'model': 'example-chat',
        'api_key_env': 'ALYX_TEST_GENERIC_API_KEY',
        'timeout_seconds': 12,
        'persona_path': 'state/persona/assistant.md',
    }


def generic_request() -> dict:
    return {'system_prompt': 'Use the chat context.', 'user_prompt': '{"message":"hello"}'}


def main() -> None:
    original_root = provider.SERVICE_ROOT
    original_key = os.environ.get('ALYX_TEST_GENERIC_API_KEY')
    try:
        with tempfile.TemporaryDirectory() as temporary_directory:
            provider.SERVICE_ROOT = Path(temporary_directory)
            os.environ['ALYX_TEST_GENERIC_API_KEY'] = 'not-returned-to-callers'
            config = generic_config()
            stored = provider.save_persona('You are Alyx.', config)
            assert stored == Path(temporary_directory) / 'state' / 'persona' / 'assistant.md'
            FakeClient.calls = []
            with patch.object(provider.httpx, 'Client', FakeClient):
                reply = provider.generate_reply(generic_request(), config)
            assert reply == 'generic provider reply'
            assert len(FakeClient.calls) == 1
            call = FakeClient.calls[0]
            assert call['endpoint'] == config['endpoint']
            assert call['timeout'] == 12
            assert call['headers'] == {'Authorization': 'Bearer not-returned-to-callers'}
            assert call['json']['model'] == config['model']
            assert call['json']['messages'][0]['role'] == 'system'
            assert 'Persona:\nYou are Alyx.' in call['json']['messages'][0]['content']
            assert call['json']['messages'][1] == {'role': 'user', 'content': generic_request()['user_prompt']}
            assert 'not-returned-to-callers' not in reply

            FakeClient.calls = []
            FakeClient.payload = {'choices': []}
            with patch.object(provider.httpx, 'Client', FakeClient):
                expect_provider_error(
                    lambda: provider.generate_reply(generic_request(), config),
                    'generic_api_invalid_response',
                )
            assert len(FakeClient.calls) == 1
            FakeClient.payload = {'choices': [{'message': {'content': 'generic provider reply'}}]}

            missing_persona_config = {**config, 'persona_path': 'state/persona/missing.md'}
            FakeClient.calls = []
            with patch.object(provider.httpx, 'Client', FakeClient):
                expect_provider_error(
                    lambda: provider.generate_reply(generic_request(), missing_persona_config),
                    'generic_api_persona_missing',
                )
            assert FakeClient.calls == []

            expect_provider_error(
                lambda: provider.generate_reply(generic_request(), {**config, 'persona_path': '../persona.md'}),
                'generic_api_invalid_persona_path',
            )
            expect_provider_error(
                lambda: provider.generate_reply(generic_request(), {**config, 'enabled': False}),
                'generic_api_disabled',
            )
            os.environ.pop('ALYX_TEST_GENERIC_API_KEY')
            expect_provider_error(lambda: provider.generate_reply(generic_request(), config), 'generic_api_key_unavailable')
            os.environ['ALYX_TEST_GENERIC_API_KEY'] = 'not-returned-to-callers'

    finally:
        provider.SERVICE_ROOT = original_root
        if original_key is None:
            os.environ.pop('ALYX_TEST_GENERIC_API_KEY', None)
        else:
            os.environ['ALYX_TEST_GENERIC_API_KEY'] = original_key
    print('OK: standalone generic API adapter provider is persona-injected, fail-closed, and opt-in')


if __name__ == '__main__':
    main()
