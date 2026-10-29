from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_container_persists_the_canonical_audit_log_per_instance() -> None:
    import yaml
    from qq_agent_service.app.audit_logger import AUDIT_PATH

    compose = yaml.safe_load((ROOT / 'compose.yaml').read_text(encoding='utf-8'))
    mounts = compose['services']['air']['volumes']
    assert 'alyx-audit-logs:/opt/alyx/logs' in mounts
    assert 'alyx-audit-logs' in compose['volumes']
    assert 'name' not in compose['volumes']['alyx-audit-logs']
    assert AUDIT_PATH.relative_to(ROOT).as_posix() == 'logs/audit.jsonl'
    dockerfile = (ROOT / 'Dockerfile').read_text(encoding='utf-8')
    assert '/opt/alyx/logs' in dockerfile.split('chown -R air:air', 1)[0]


def test_container_supervision_matches_the_wsl_process_contract() -> None:
    import yaml

    compose = yaml.safe_load((ROOT / 'compose.yaml').read_text(encoding='utf-8'))
    services = compose['services']
    assert services['air']['restart'] == 'always'
    assert services['worker']['restart'] == 'always'
    assert services['account_reconciler']['restart'] == 'always'
    assert services['air']['ports'] == [
        '${ALYX_AIR_BIND_HOST:-127.0.0.1}:${ALYX_AIR_PORT:-18910}:18910'
    ]


def test_release_memory_paths_are_persistent_and_instance_scoped(monkeypatch, tmp_path) -> None:
    import yaml
    from qq_agent_service.app import config_service
    from plugins.memory import group_recent_context

    template = ROOT / 'release/alyx-runtime/templates/alyx-runtime.runtime-config.yaml.template'
    cfg = yaml.safe_load(template.read_text(encoding='utf-8'))
    state_prefix = '/opt/alyx/qq_agent_service/state/'
    for agent in ('qqmanageragent', 'leon'):
        paths = cfg['external_dependencies'][agent]
        assert all(paths[key].startswith(state_prefix) for key in ('memory_root', 'knowledge_root', 'memory_knowledge_root'))
    monkeypatch.setattr(config_service, 'get_active_chat_agent_id', lambda: 'qqmanageragent')
    for instance in ('alpha', 'beta'):
        instance_cfg = yaml.safe_load(template.read_text(encoding='utf-8').replace(state_prefix, str(tmp_path / instance) + '/'))
        monkeypatch.setattr(config_service, 'load_runtime_config', lambda cfg=instance_cfg: cfg)
        assert group_recent_context.record_group_recent_context('987123', '12345', role='user', text=instance, message_id=instance)
    alpha = (tmp_path / 'alpha/plugins/memory/data/group_recent_context/987123.md').read_text(encoding='utf-8')
    beta = (tmp_path / 'beta/plugins/memory/data/group_recent_context/987123.md').read_text(encoding='utf-8')
    assert 'alpha' in alpha and 'beta' not in alpha
    assert 'beta' in beta and 'alpha' not in beta


def test_selected_agent_owns_its_session_keys_and_model_policy(monkeypatch, tmp_path) -> None:
    import json
    import pytest
    from qq_agent_service.app import config_service, qqma_session_routes

    path = tmp_path / 'openclaw.json'
    path.write_text(json.dumps({'agents': {'entries': {
        'qqmanageragent': {'modelPolicy': {'allow': ['first/model']}, 'model': {'primary': 'first/model'}},
        'leonyellow': {'modelPolicy': {'allow': ['second/model', 'second/new']}, 'model': {'primary': 'second/model'}},
    }}}), encoding='utf-8')
    monkeypatch.setattr(config_service, 'OPENCLAW_CONFIG_PATH', path)
    agent = {'active_agent_id': 'LeonYellow'}
    monkeypatch.setattr(config_service, 'get_feature_config', lambda name: agent if name == 'agent_runtime' else {})
    assert config_service.get_active_chat_agent_id() == 'leonyellow'
    monkeypatch.setattr(config_service, 'load_runtime_config', lambda: {})
    monkeypatch.setattr(config_service, 'SERVICE_ROOT', tmp_path / 'service')
    assert config_service.get_external_dependency_roots()['memory_root'] == tmp_path / 'service/state/plugins/memory/agents/leonyellow/memory'
    assert config_service.available_qqma_models() == ['second/model', 'second/new']
    assert config_service.set_qqma_primary_model('second/new')
    entries = json.loads(path.read_text(encoding='utf-8'))['agents']['entries']
    assert entries['leonyellow']['model']['primary'] == 'second/new'
    assert entries['qqmanageragent']['model']['primary'] == 'first/model'
    second = qqma_session_routes.session_key_for_route('group:12345')
    agent['active_agent_id'] = 'qqmanageragent'
    first = qqma_session_routes.session_key_for_route('group:12345')
    assert second == 'agent:leonyellow:qqbot:group:12345'
    assert first == 'agent:qqmanageragent:qqbot:group:12345'
    agent['active_agent_id'] = '../escape'
    with pytest.raises(ValueError):
        config_service.get_active_chat_agent_id()


def test_worker_accepts_selected_agent_and_rejects_invalid_session() -> None:
    import os
    import subprocess

    script = ROOT / 'qq_agent_service/node_helpers/openclaw_gateway_worker_server.js'
    env = dict(os.environ, ALYX_WORKER_SESSION_KEY='agent:leonyellow:main', ALYX_WORKER_HOST='127.0.0.1',
               ALYX_WORKER_PORT='0', ALYX_GATEWAY_URL='ws://127.0.0.1:1', OPENCLAW_GATEWAY_TOKEN='test-only')
    proc = subprocess.Popen(['node', str(script)], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        try:
            stdout, stderr = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            proc.terminate()
            stdout, stderr = proc.communicate(timeout=5)
        assert 'worker_server_started' in stdout, stderr
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    env['ALYX_WORKER_SESSION_KEY'] = 'agent:../escape:main'
    bad = subprocess.run(['node', str(script)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=5)
    assert bad.returncode != 0 and 'invalid worker session key' in bad.stderr


def test_worker_rejects_other_agent_session_operations() -> None:
    import json
    import os
    import socket
    import subprocess
    import time
    import urllib.error
    import urllib.request

    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    env = dict(os.environ, ALYX_WORKER_SESSION_KEY='agent:leonyellow:main', ALYX_WORKER_HOST='127.0.0.1',
               ALYX_WORKER_PORT=str(port), ALYX_GATEWAY_URL='ws://127.0.0.1:1', OPENCLAW_GATEWAY_TOKEN='test-only')
    script = ROOT / 'qq_agent_service/node_helpers/openclaw_gateway_worker_server.js'
    proc = subprocess.Popen(['node', str(script)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f'http://127.0.0.1:{port}'
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(base + '/health', timeout=1):
                    break
            except urllib.error.HTTPError as exc:
                if exc.code == 503:
                    break
                raise
            except (OSError, urllib.error.URLError):
                time.sleep(0.05)
        else:
            raise AssertionError('worker failed to start')
        def post(path, body):
            req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(req, timeout=2) as response:
                    return response.status, json.load(response)
            except urllib.error.HTTPError as exc:
                return exc.code, json.load(exc)
        own = 'agent:leonyellow:qqbot:group:12345'
        foreign = 'agent:qqmanageragent:qqbot:group:12345'
        assert post('/source-reply-event', {'session_key': own, 'text': 'test'})[0] == 200
        cases = [('/generate', {'session_key': foreign}),
                 ('/abort', {'session_key': foreign}),
                 ('/source-reply-event', {'session_key': foreign, 'text': 'test'}),
                 ('/session-outputs', {'session_key': foreign, 'reconcile_history': True}),
                 ('/session-events/wait', {'subscriptions': [{'session_key': own}, {'session_key': foreign}]}),
                 ('/session-events/release', {'session_keys': [own, foreign], 'not_after_ms': 1})]
        for path, body in cases:
            status, result = post(path, body)
            assert status == 400 and result['error_type'] == 'InvalidSessionKey', path
    finally:
        proc.terminate()
        proc.wait(timeout=5)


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
    assert '${ALYX_AIR_BIND_HOST:-127.0.0.1}:${ALYX_AIR_PORT:-18910}:18910' in compose
    assert '18916}:18916' not in compose
    assert 'OPENCLAW_WORKSPACE_ROOT: /opt' in compose
    assert 'QQAGENT_WORKSPACE_ROOT' not in compose
    assert 'ALYX_GATEWAY_URL' in compose
    assert 'OPENCLAW_GATEWAY_TOKEN' in compose
    assert 'ALYX_INBOUND_ADAPTER: ${ALYX_INBOUND_ADAPTER:?set ALYX_INBOUND_ADAPTER}' in compose
    assert 'ALYX_WORKER_SESSION_KEY: ${ALYX_WORKER_SESSION_KEY:-}' in compose
    dsh_compose = (ROOT / 'compose.dsh.yaml').read_text(encoding='utf-8')
    assert 'depends_on: !reset {}' in dsh_compose
    assert 'AIR_DSH_TOKEN: ${AIR_DSH_TOKEN:?set AIR_DSH_TOKEN for this instance}' in dsh_compose
    assert 'profiles: [openclaw-worker]' in dsh_compose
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
    assert 'ALYX_AIR_BIND_HOST=127.0.0.1' in example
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
    monkeypatch.setattr(reconciler, '_snowluma_action', lambda action, _payload, _timeout: {'status': 'ok', 'data': {}} if action == 'get_login_info' else {'status': 'ok', 'data': {'online': True, 'good': True}})
    unresolved = reconciler.reconcile_snowluma_once()
    assert unresolved['api_ready'] is False
    assert unresolved['reconcile_status'] == 'snowluma_login_account_unresolved'
    assert not snowluma_account_runtime.validate_snowluma_inbound_account('10001')[0]
    assert not snowluma_account_runtime.validate_snowluma_inbound_account('10002')[0]


if __name__ == '__main__':
    main()
