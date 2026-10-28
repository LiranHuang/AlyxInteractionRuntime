#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import yaml

from qq_agent_service.app import snowluma_account_runtime
from qq_agent_service.app.snowluma_client import SnowlumaClientService
from scripts import reconcile_snowluma_account


class FakeResponse:
    def __init__(self, body: dict | None = None, status_code: int = 200) -> None:
        self.status_code = status_code
        self._body = body or {'status': 'ok', 'retcode': 0}
        self.text = json.dumps(self._body)

    def json(self) -> dict:
        return self._body


def main() -> int:
    with tempfile.TemporaryDirectory() as raw_tmp:
        state_path = Path(raw_tmp) / 'snowluma_active_account.json'
        state_path.write_text(json.dumps({
            'active_self_id': '534612161',
            'generation': 7,
            'api_ready': True,
            'webui_base': 'http://127.0.0.1:6099/api',
            'webui_credential': 'test-credential',
            'webui_credential_expires_at': time.time() + 300,
        }), encoding='utf-8')
        with patch.object(snowluma_account_runtime, 'STATE_PATH', state_path):
            assert snowluma_account_runtime.validate_snowluma_inbound_account('534612161')[0]
            assert snowluma_account_runtime.validate_snowluma_inbound_account('2267236706')[1] == 'snowluma_account_generation_mismatch'
            assert snowluma_account_runtime.validate_snowluma_inbound_account('')[1] == 'snowluma_self_id_missing'
            assert snowluma_account_runtime.bot_user_ids() == {'534612161'}
            assert snowluma_account_runtime.is_bot_user_id('534612161')
            assert not snowluma_account_runtime.is_bot_user_id('2267236706')

            client = SnowlumaClientService()
            client.snowluma_onebot_base = 'http://127.0.0.1:3001'
            client.snowluma_account_id = '534612161'
            calls: list[tuple[str, dict]] = []

            def fake_post(url, **kwargs):
                calls.append((str(url), dict(kwargs)))
                return FakeResponse()

            with patch('qq_agent_service.app.snowluma_client.read_snowluma_account_state', snowluma_account_runtime.read_snowluma_account_state), \
                 patch('qq_agent_service.app.snowluma_client.httpx.post', side_effect=fake_post):
                state_path.write_text(json.dumps({
                    'active_self_id': '534612161',
                    'generation': 7,
                    'api_ready': True,
                    'runtime': 'snowluma',
                    'webui_base': 'http://127.0.0.1:6099/api',
                    'webui_credential': '',
                    'webui_credential_expires_at': 0,
                }), encoding='utf-8')
                assert client._effective_runtime() == 'snowluma'
                assert client.snowluma_onebot_base == 'http://127.0.0.1:3001'
                assert client.snowluma_access_token
                assert client._generation_gate(7)[0]
                assert client._generation_gate(6)[1] == 'snowluma_account_generation_mismatch'
                result = client.send_private_msg('123456789', 'generation-bound', expected_generation=7)
                assert result['ok'] is True
                moderation = client.set_group_ban('111840729', '343282863', 60)
                assert moderation['ok'] is True
                assert any(url.rstrip('/').endswith('/set_group_ban') for url, _ in calls)
                assert all('get_login_info' not in url for url, _ in calls)
                assert all(kwargs.get('trust_env') is False for _, kwargs in calls)

                packet_sender_responses = [
                    FakeResponse({'status': 'failed', 'retcode': 100, 'wording': 'send group message failed: no packet sender attached'}),
                    FakeResponse({'status': 'ok', 'retcode': 0, 'data': {'message_id': 'voice-recovered'}}),
                ]
                packet_sender_calls: list[tuple[str, dict]] = []
                retry_delays: list[int] = []

                def fake_packet_sender_post(url, **kwargs):
                    packet_sender_calls.append((str(url), dict(kwargs)))
                    return packet_sender_responses.pop(0)

                with patch('qq_agent_service.app.snowluma_client.httpx.post', side_effect=fake_packet_sender_post), \
                     patch('qq_agent_service.app.snowluma_client.time.sleep', side_effect=retry_delays.append):
                    recovered = client.send_group_segments(
                        '1149589927',
                        [{'type': 'record', 'data': {'file': 'file:///tmp/voice.wav'}}],
                        expected_generation=7,
                    )
                assert recovered['ok'] is True
                assert retry_delays == [12]
                assert len(packet_sender_calls) == 2
                assert all(url.rstrip('/').endswith('/send_group_msg') for url, _ in packet_sender_calls)
                assert all(call[1]['json']['group_id'] == 1149589927 for call in packet_sender_calls)

    with tempfile.TemporaryDirectory() as raw_tmp:
        config_path = Path(raw_tmp) / 'snowluma.yaml'
        config_path.write_text(
            yaml.safe_dump(
                {
                    'snowluma': {
                        'runtime': 'snowluma',
                        'snowluma': {
                            'onebot_base': 'http://127.0.0.1:3001',
                            'access_token': '',
                        },
                        'auth': {'token': ''},
                    }
                },
                sort_keys=False,
            ),
            encoding='utf-8',
        )
        with patch.object(reconcile_snowluma_account, 'SNOWLUMA_CONFIG', config_path):
            canonical = reconcile_snowluma_account._canonical_onebot_config()
            local_calls: list[tuple[str, dict]] = []

            def fake_local_post(url, **kwargs):
                local_calls.append((str(url), dict(kwargs)))
                return FakeResponse()

            with patch.object(reconcile_snowluma_account.httpx, 'post', side_effect=fake_local_post):
                reconcile_snowluma_account._snowluma_action('get_status', {}, timeout=5)
            assert local_calls and local_calls[0][1].get('trust_env') is False

    network = canonical['network']
    assert len(network['httpServers']) == 1
    assert len(network['httpClients']) == 1
    assert network['httpServers'][0]['name'] == 'qqagent-canonical'
    assert network['httpClients'][0]['name'] == 'qqagent-webhook'
    assert ':18910/api/v1/webhooks/snowluma' in network['httpClients'][0]['url']
    assert ':18912/api/v1/webhooks/snowluma' not in network['httpClients'][0]['url']
    assert network['httpServers'][0]['token'] == ''
    print('snowluma account hot-switch tests passed')
    return 0


def test_bot_identity_tracks_only_the_current_account_and_plugin_mentions(monkeypatch, tmp_path):
    from plugins.economy import runtime_merit
    state_path = tmp_path / 'account.json'
    monkeypatch.setattr(snowluma_account_runtime, 'STATE_PATH', state_path)
    assert snowluma_account_runtime.bot_user_ids() == set()
    mentions = {'message_segments': [
        {'type': 'at', 'data': {'qq': '10001'}},
        {'type': 'at', 'data': {'qq': '10002'}},
    ]}
    state_path.write_text(json.dumps({'active_self_id': '10001', 'api_ready': True}), encoding='utf-8')
    assert snowluma_account_runtime.bot_user_ids() == {'10001'}
    assert runtime_merit._mentioned_user_ids(mentions) == ['10002']
    state_path.write_text(json.dumps({'active_self_id': '10002', 'api_ready': True}), encoding='utf-8')
    assert snowluma_account_runtime.bot_user_ids() == {'10002'}
    assert runtime_merit._mentioned_user_ids(mentions) == ['10001']


if __name__ == '__main__':
    raise SystemExit(main())
