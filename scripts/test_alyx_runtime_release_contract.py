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
        lambda: alyx_release.build_release_plan(capabilities, inbound_id='napcat', llm_id='openclaw', mode='deploy'),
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
    assert openclaw_plan['runtime_config'] == {
        'artifact': 'alyx-runtime.runtime-config.yaml',
        'status': 'template_only',
        'deployment_complete': False,
    }
    assert openclaw_plan['bridge_config'] == {
        'artifact': 'alyx-runtime.bridge.yaml',
        'status': 'template_only',
        'deployment_complete': False,
    }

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
        assert set(paths) == {'plan', 'environment', 'runtime_config', 'bridge_config'}
        assert all(path.parent == output_root.resolve() for path in paths.values())
        rendered_plan = json.loads(paths['plan'].read_text(encoding='utf-8'))
        environment = paths['environment'].read_text(encoding='utf-8')
        runtime_config_text = paths['runtime_config'].read_text(encoding='utf-8')
        runtime_config = yaml.safe_load(runtime_config_text)
        bridge_config_text = paths['bridge_config'].read_text(encoding='utf-8')
        bridge_config = yaml.safe_load(bridge_config_text)
        assert rendered_plan == api_plan
        assert 'ALYX_RUNTIME_PERSONA_PATH=state/persona/custom.md' in environment
        assert 'ALYX_RUNTIME_CONFIG_PATH=./alyx-runtime.runtime-config.yaml' in environment
        assert 'ALYX_RUNTIME_BRIDGE_CONFIG_PATH=./alyx-runtime.bridge.yaml' in environment
        assert 'ALYX_RUNTIME_API_KEY=' not in environment
        assert 'TOKEN=' not in environment
        assert 'systemctl' not in environment.lower()
        assert isinstance(runtime_config, dict)
        assert runtime_config['model_backend']['mode'] == 'persistent'
        assert runtime_config['generic_api']['enabled'] is False
        assert runtime_config['acl']['allowed_groups'] == []
        for forbidden in ('/home/', 'C:\\Users\\', 'password:', 'bearer ', 'token:'):
            assert forbidden not in runtime_config_text.lower()
        assert bridge_config == {'trigger': {'self_id': ''}}
        for forbidden in ('/home/', 'C:\\Users\\', 'password:', 'bearer ', 'token:', 'server:', 'security:', 'openclaw:', 'audit:', 'routing:'):
            assert forbidden not in bridge_config_text.lower()

        old_config_path = os.environ.get('ALYX_RUNTIME_CONFIG_PATH')
        os.environ['ALYX_RUNTIME_CONFIG_PATH'] = str(paths['runtime_config'])
        try:
            from qq_agent_service.app.config_service import load_runtime_config, resolve_runtime_config_path

            assert resolve_runtime_config_path() == paths['runtime_config'].resolve()
            assert load_runtime_config() == runtime_config
        finally:
            if old_config_path is None:
                os.environ.pop('ALYX_RUNTIME_CONFIG_PATH', None)
            else:
                os.environ['ALYX_RUNTIME_CONFIG_PATH'] = old_config_path

    source = MODULE_PATH.read_text(encoding='utf-8')
    for forbidden in ('systemctl', 'subprocess', 'requests.', 'httpx.', 'git push'):
        assert forbidden not in source
    print('OK: Alyx Runtime capability contract validates and renders dry-run-only plans')


if __name__ == '__main__':
    main()
