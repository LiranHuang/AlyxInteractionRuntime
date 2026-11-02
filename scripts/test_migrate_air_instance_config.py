import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

SCRIPT = Path(__file__).with_name('migrate_air_instance_config.py')


def run(root, agent):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    return subprocess.run([sys.executable, str(SCRIPT), '--instance-root', str(root), '--active-agent-id', agent], capture_output=True, text=True, env=env)


def write(root, name, value):
    (root / 'runtime' / name).write_text(yaml.safe_dump(value, allow_unicode=True), encoding='utf-8')


@pytest.mark.parametrize('agent', ['alyx', 'leon'])
def test_migration_and_idempotency(tmp_path, agent):
    (tmp_path / 'runtime').mkdir()
    runtime = {'acl': {'allowed_groups': ['123'], 'secret': 'private'}, 'groups': {'123': {'enabled': True}}, 'agent_runtime': {'other': 4}, 'model_backend': {'mode': 'persistent'}, 'persistent_backend': {'password': 'private'}, 'external_dependencies': {'other': {'memory_root': 'legacy'}}, 'wotb': {'worker_url': 'http://legacy', 'business': 7}, 'join_welcome': {'group_templates': {'123': {'qr_image_path': 'AlyxInteractionRuntime/alyx_interaction_runtime/static/join/main_group_111840729_qr.jpg'}}}}
    plugins = {'plugins': [{'name': 'x', 'state_dir': 'qq_agent_service/state/plugins/x', 'config': {'token': 'private'}}, {'name': 'y', 'state_dir': 'plugins/y'}]}
    bridge = {'trigger': {'self_id': '123'}, 'audit': {'enabled': True, 'jsonl_path': '/legacy'}, 'routing': {'routes_file': '/legacy'}, 'snowluma': {'url': 'https://unchanged', 'token': 'private'}}
    names = ['alyx-runtime.runtime-config.yaml', 'plugins.yaml', 'alyx-runtime.bridge.yaml']
    for name, doc in zip(names, [runtime, plugins, bridge]):
        write(tmp_path, name, doc)
    before = {name: (tmp_path / 'runtime' / name).read_bytes() for name in names}
    result = run(tmp_path, agent)
    assert result.returncode == 0, result.stderr
    assert 'private' not in result.stdout + result.stderr
    docs = [yaml.safe_load((tmp_path / 'runtime' / name).read_bytes()) for name in names]
    assert docs[0]['acl'] == runtime['acl'] and docs[0]['groups'] == runtime['groups']
    assert docs[0]['model_backend'] == {'mode': 'air_mcp'}
    assert docs[0]['agent_runtime'] == {'active_agent_id': agent, 'other': 4}
    assert set(docs[0]['external_dependencies']) == {agent}
    assert all(v.startswith('/var/lib/alyx/state/') for v in docs[0]['external_dependencies'][agent].values())
    assert docs[0]['wotb'] == {'business': 7}
    assert docs[0]['join_welcome']['group_templates']['123']['qr_image_path'].startswith('/opt/alyx/')
    assert docs[1]['plugins'][0]['state_dir'] == 'plugins/x'
    assert docs[1]['plugins'][0]['config'] == plugins['plugins'][0]['config']
    assert docs[2]['trigger'] == bridge['trigger'] and docs[2]['snowluma'] == bridge['snowluma']
    assert 'jsonl_path' not in docs[2]['audit'] and 'routes_file' not in docs[2]['routing']
    backups = list((tmp_path / 'migration-backups').iterdir())
    assert len(backups) == 1
    receipt = json.loads((backups[0] / 'receipt.json').read_text())
    for name in names:
        assert (backups[0] / name).read_bytes() == before[name]
        assert receipt['files'][name]['before_sha256'] == hashlib.sha256(before[name]).hexdigest()
        assert receipt['files'][name]['after_sha256'] == hashlib.sha256((tmp_path / 'runtime' / name).read_bytes()).hexdigest()
    after = {name: (tmp_path / 'runtime' / name).read_bytes() for name in names}
    assert run(tmp_path, agent).returncode == 0
    assert after == {name: (tmp_path / 'runtime' / name).read_bytes() for name in names}
    assert len(list((tmp_path / 'migration-backups').iterdir())) == 1


@pytest.mark.parametrize('bad', ['/absolute', '../escape', 'C:\\outside', 'qq_agent_service/state/../outside'])
def test_invalid_plugin_path_fails_before_writes(tmp_path, bad):
    (tmp_path / 'runtime').mkdir()
    names = ['alyx-runtime.runtime-config.yaml', 'plugins.yaml', 'alyx-runtime.bridge.yaml']
    for name, doc in zip(names, [{}, {'plugins': [{'state_dir': bad}]}, {'trigger': {'self_id': '123'}}]):
        write(tmp_path, name, doc)
    before = [(tmp_path / 'runtime' / name).read_bytes() for name in names]
    assert run(tmp_path, 'alyx').returncode != 0
    assert before == [(tmp_path / 'runtime' / name).read_bytes() for name in names]
    assert not (tmp_path / 'migration-backups').exists()
