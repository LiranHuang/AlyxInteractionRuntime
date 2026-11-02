from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MODULE_PATH = ROOT / 'release' / 'alyx-runtime' / 'alyx_release.py'
SPEC = importlib.util.spec_from_file_location('alyx_release', MODULE_PATH)
assert SPEC and SPEC.loader
alyx_release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(alyx_release)


def expect_error(callback, expected: str) -> None:
    try:
        callback()
    except alyx_release.ReleaseContractError as exc:
        assert str(exc) == expected
    else:
        raise AssertionError(f'expected ReleaseContractError({expected!r})')


def main() -> None:
    capabilities = alyx_release.load_capabilities()
    expect_error(
        lambda: alyx_release.build_release_plan(capabilities, inbound_id='unknown', llm_id='openclaw'),
        'unknown_inbound:unknown',
    )
    expect_error(
        lambda: alyx_release.build_release_plan(capabilities, inbound_id='snowluma', llm_id='unknown'),
        'unknown_llm:unknown',
    )
    expect_error(
        lambda: alyx_release.build_release_plan(capabilities, inbound_id='snowluma', llm_id='codex_experimental', mode='deploy'),
        'selection_not_production_deployable',
    )
    expect_error(
        lambda: alyx_release.build_release_plan(capabilities, inbound_id='napcat', llm_id='generic_api', persona_path=''),
        'persona_path_required',
    )
    for unsafe_path in (
        'state/persona/a.md\nALYX_RUNTIME_API_KEY=not-a-secret',
        'state/persona/a.md\rALYX_RUNTIME_DEBUG=true',
        '/state/persona/a.md',
        '../state/persona/a.md',
        'state/persona/../api.env',
        'state/persona/a.md=unexpected',
    ):
        expect_error(
            lambda unsafe_path=unsafe_path: alyx_release.build_release_plan(
                capabilities,
                inbound_id='napcat',
                llm_id='generic_api',
                persona_path=unsafe_path,
            ),
            'invalid_persona_path',
        )

    openclaw_plan = alyx_release.build_release_plan(capabilities, inbound_id='snowluma', llm_id='openclaw')
    assert openclaw_plan['production_deployable'] is True
    assert openclaw_plan['persona'] is None
    assert openclaw_plan['dry_run'] is True
    assert openclaw_plan['external_runtime_root'] == {
        'artifacts': ['alyx-runtime.runtime-config.yaml', 'alyx-runtime.bridge.yaml', 'snowluma.yaml', 'plugins.yaml'],
        'status': 'operator_template',
        'deployment_complete': False,
    }
    napcat_openclaw_plan = alyx_release.build_release_plan(capabilities, inbound_id='napcat', llm_id='openclaw')
    assert napcat_openclaw_plan['production_deployable'] is False
    assert napcat_openclaw_plan['maturity']['inbound'] == 'planned'
    expect_error(
        lambda: alyx_release.build_release_plan(capabilities, inbound_id='napcat', llm_id='openclaw', mode='deploy'),
        'selection_not_production_deployable',
    )
    assert napcat_openclaw_plan['external_runtime_root']['artifacts'] == [
        'alyx-runtime.runtime-config.yaml', 'alyx-runtime.bridge.yaml', 'napcat.yaml', 'plugins.yaml',
    ]

    api_plan = alyx_release.build_release_plan(
        capabilities,
        inbound_id='napcat',
        llm_id='generic_api',
        persona_path='state/persona/custom.md',
    )
    assert api_plan['production_deployable'] is False
    assert api_plan['persona'] == {
        'mode': 'generic_persona_injection_required',
        'storage_path': 'state/persona/custom.md',
        'injection': 'provider_adapter_must_attach_persona_to_each_request',
    }

    with tempfile.TemporaryDirectory() as temporary_directory:
        output_root = Path(temporary_directory) / 'release-plan'
        paths = alyx_release.render_release_plan(api_plan, output_root)
        assert set(paths) == {'plan', 'environment', 'runtime_config', 'bridge_config', 'inbound_config', 'plugin_config'}
        assert all(path.parent == output_root.resolve() for path in paths.values())
        rendered_plan = json.loads(paths['plan'].read_text(encoding='utf-8'))
        environment = paths['environment'].read_text(encoding='utf-8')
        runtime_config_text = paths['runtime_config'].read_text(encoding='utf-8')
        runtime_config = yaml.safe_load(runtime_config_text)
        bridge_config_text = paths['bridge_config'].read_text(encoding='utf-8')
        bridge_config = yaml.safe_load(bridge_config_text)
        napcat_config_text = paths['inbound_config'].read_text(encoding='utf-8')
        napcat_config = yaml.safe_load(napcat_config_text)
        plugin_config_text = paths['plugin_config'].read_text(encoding='utf-8')
        plugin_config = yaml.safe_load(plugin_config_text)
        assert rendered_plan == api_plan
        assert 'ALYX_RUNTIME_PERSONA_PATH=state/persona/custom.md' in environment
        assert 'ALYX_INBOUND_ADAPTER=napcat' in environment
        assert 'ALYX_RUNTIME_ROOT=.' in environment
        assert 'ALYX_RUNTIME_CONFIG_PATH=' not in environment
        assert 'ALYX_RUNTIME_BRIDGE_CONFIG_PATH=' not in environment
        assert 'ALYX_RUNTIME_API_KEY=' not in environment
        assert 'TOKEN=' not in environment
        assert 'systemctl' not in environment.lower()
        assert isinstance(runtime_config, dict)
        assert runtime_config['agent_runtime']['active_agent_id'] == 'alyx'
        assert runtime_config['model_backend']['mode'] == 'air_mcp'
        assert set(runtime_config['external_dependencies']) == {'alyx'}
        for retired in ('persistent_backend', 'qqma_session_mirror', 'openclaw_fallback', 'direct_model', 'generic_api'):
            assert retired not in runtime_config
        assert runtime_config['acl']['allowed_groups'] == []
        for forbidden in ('/home/', 'C:\\Users\\', 'password:', 'bearer ', 'token:'):
            assert forbidden not in runtime_config_text.lower()
        assert bridge_config == {'trigger': {'self_id': ''}}
        assert napcat_config['napcat']['auth']['enabled'] is True
        assert napcat_config['napcat']['auth']['token'] == ''
        assert napcat_config['napcat']['self_id'] == ''
        assert plugin_config == {'plugins': []}
        for forbidden in ('/home/', 'C:\\Users\\', 'password:', 'bearer ', 'token:', 'server:', 'security:', 'openclaw:', 'audit:', 'routing:'):
            assert forbidden not in bridge_config_text.lower()

        for text in (runtime_config_text, bridge_config_text, napcat_config_text, plugin_config_text):
            for forbidden in ('/home/', 'C:\\Users\\', 'password:', 'bearer '):
                assert forbidden not in text.lower()

    source = MODULE_PATH.read_text(encoding='utf-8')
    for forbidden in ('systemctl', 'shell=True', 'requests.', 'httpx.', 'git push', 'docker login', 'docker logout'):
        assert forbidden not in source
    print('OK: Alyx Runtime capability contract validates and renders dry-run-only plans')


if __name__ == '__main__':
    main()
