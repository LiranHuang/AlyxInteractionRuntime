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
    status_code = 200
    text = '{"status":"ok"}'

    def json(self) -> dict:
        return {'status': 'ok', 'retcode': 0}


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
            assert snowluma_account_runtime.bot_user_ids() == {'2267236706', '534612161'}
            assert snowluma_account_runtime.is_bot_user_id('534612161')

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


if __name__ == '__main__':
    raise SystemExit(main())
