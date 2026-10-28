from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    dockerfile = (ROOT / 'Dockerfile').read_text(encoding='utf-8')
    compose = (ROOT / 'compose.yaml').read_text(encoding='utf-8')
    entrypoint = (ROOT / 'deploy' / 'docker' / 'entrypoint.sh').read_text(encoding='utf-8')
    example = (ROOT / 'deploy' / 'docker' / 'air.env.example').read_text(encoding='utf-8')
    normalized_example = ' '.join(example.replace('#', ' ').split())

    assert 'node:24.18.0-bookworm-slim' in dockerfile
    assert 'openclaw@${OPENCLAW_VERSION}' in dockerfile
    assert 'ALYX_OPENCLAW_DIST=/usr/local/lib/node_modules/openclaw/dist' in dockerfile
    assert 'chmod 0755 /opt/alyx/deploy/docker/entrypoint.sh' in dockerfile
    assert 'name: ${ALYX_INSTANCE:?set ALYX_INSTANCE to a unique AIR deployment name}' in compose
    assert 'worker:' in compose and 'air:' in compose
    assert 'account_reconciler:' in compose and 'command: ["reconcile-account"]' in compose
    assert 'exec python3 -m scripts.reconcile_snowluma_account --watch' in entrypoint
    assert 'container_name:' not in compose
    assert 'http://worker:18916' not in compose  # The selected runtime config owns this value.
    assert '18910}:18910' in compose
    assert '18916}:18916' not in compose
    assert 'OPENCLAW_WORKSPACE_ROOT: /opt' in compose
    assert 'QQAGENT_WORKSPACE_ROOT' not in compose
    assert 'ALYX_GATEWAY_URL' in compose
    assert 'OPENCLAW_GATEWAY_TOKEN' in compose
    assert 'ALYX_INBOUND_ADAPTER: ${ALYX_INBOUND_ADAPTER:?set ALYX_INBOUND_ADAPTER}' in compose
    assert 'ALYX_WORKER_SESSION_KEY: ${ALYX_WORKER_SESSION_KEY:?set ALYX_WORKER_SESSION_KEY}' in compose
    assert 'ALYX_RUNTIME_ROOT_HOST' in compose
    assert 'ALYX_OPENCLAW_CONFIG_HOST' in compose
    assert 'OPENCLAW_BIN: /usr/local/bin/openclaw' in compose
    assert 'external: true' not in compose
    assert 'name:' not in compose.split('volumes:', 1)[1]
    assert 'gateway_token_required' in entrypoint
    assert 'openclaw_dist_required' in entrypoint
    assert 'plugins.yaml' in entrypoint
    assert 'snowluma)' in entrypoint and 'napcat)' in entrypoint
    assert 'inbound_adapter_required_or_unsupported' in entrypoint
    assert 'replace-with-secret-store-value' in example
    assert 'ALYX_INSTANCE=replace-with-unique-air-instance-name' in example
    assert 'ALYX_INBOUND_ADAPTER=snowluma' in example
    assert 'ALYX_RUNTIME_ROOT_HOST=/replace-with/this-instance/runtime' in example
    assert 'ALYX_OPENCLAW_CONFIG_HOST=/replace-with/this-instance/openclaw-config' in example
    assert 'Each instance also requires one independently operated external OpenClaw Gateway/config/state domain' in normalized_example
    readme = (ROOT / 'deploy' / 'docker' / 'README.md').read_text(encoding='utf-8')
    assert 'One AIR deployment handles one selected inbound account configuration.' in readme
    assert '`snowluma` or `napcat`' in readme
    assert 'does **not** support several instances sharing one external' in readme
    assert 'curl "http://127.0.0.1:${ALYX_AIR_PORT}/health"' in readme
    for forbidden in ('QQAGENT_GATEWAY_URL', 'QQAGENT_WORKER_HOST', 'QQAGENT_WORKER_PORT', 'QQAGENT_WORKER_SESSION_KEY', 'ALYX_QQA_PORT', '  qqa:', '["qqa"]'):
        assert forbidden not in compose
    for forbidden in ('/home/leon', '/mnt/d', '.openclaw/openclaw.json'):
        assert forbidden not in dockerfile
        assert forbidden not in compose
    assert not (ROOT / '.dockerignore').read_text(encoding='utf-8').count('.openclaw') == 0
    print('OK: AIR Docker contract is pinned, fail-closed, and multi-instance isolated')


def test_container_reconciler_uses_onebot_probe_and_instance_state(monkeypatch, tmp_path) -> None:
    from scripts import reconcile_snowluma_account as reconciler
    from qq_agent_service.app import snowluma_account_runtime

    state_path = tmp_path / 'snowluma_active_account.json'
    monkeypatch.setattr(reconciler, 'STATE_PATH', state_path)
    monkeypatch.setattr(snowluma_account_runtime, 'STATE_PATH', state_path)
    monkeypatch.setattr(reconciler, '_snowluma_cfg', lambda: {'account_id': '10001', 'webui_base': 'http://example.invalid'})
    def probe(action, _payload, _timeout):
        return {'status': 'ok', 'data': {'user_id': '10001', 'nickname': 'bot'}} if action == 'get_login_info' else {'status': 'ok', 'data': {'online': True, 'good': True}}
    monkeypatch.setattr(reconciler, '_snowluma_action', probe)
    result = reconciler.reconcile_snowluma_once()
    assert result['api_ready'] is True and result['active_self_id'] == '10001'
    assert snowluma_account_runtime.validate_snowluma_inbound_account('10001')[0]
    assert not snowluma_account_runtime.validate_snowluma_inbound_account('10002')[0]
    monkeypatch.setattr(reconciler, '_snowluma_action', lambda action, _payload, _timeout: {'status': 'ok', 'data': {'user_id': '10002'}} if action == 'get_login_info' else {'status': 'ok', 'data': {'online': True, 'good': True}})
    assert reconciler.reconcile_snowluma_once()['generation'] == result['generation'] + 1
    assert snowluma_account_runtime.validate_snowluma_inbound_account('10002')[0]
    assert not snowluma_account_runtime.validate_snowluma_inbound_account('10001')[0]


if __name__ == '__main__':
    main()
