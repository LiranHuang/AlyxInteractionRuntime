from __future__ import annotations

import importlib.util
import tempfile
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / 'release' / 'alyx-runtime' / 'alyx_release.py'
SPEC = importlib.util.spec_from_file_location('alyx_release_provision', MODULE_PATH)
assert SPEC and SPEC.loader
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


def expect_error(callback, expected: str) -> None:
    try:
        callback()
    except release.ReleaseContractError as exc:
        assert str(exc) == expected
    else:
        raise AssertionError(expected)


def write_secrets(root: Path, *, mcp: str = '0123456789abcdef01234567', webhook: str = 'snowluma-webhook-test-token', api: str = 'snowluma-api-test-token') -> None:
    (root / 'secrets.env').write_text(
        f'ALYX_MCP_TOKEN={mcp}\n'
        f'ALYX_SNOWLUMA_WEBHOOK_TOKEN={webhook}\n'
        f'ALYX_SNOWLUMA_API_TOKEN={api}\n',
        encoding='utf-8',
    )


def bind_consumers(root: Path, dsh_instance_id: str, *, snowluma: bool = True) -> None:
    dsh_path = root.parent / f'{root.name}-dsh.yml'
    dsh_path.write_text(yaml.safe_dump([{
        'id': 'air-dsh-native',
        'disabled': False,
        'config': {'instances': {dsh_instance_id: {
            'tokenFile': str(root / 'secrets.env'),
            'tokenKey': 'ALYX_MCP_TOKEN',
        }}},
    }], sort_keys=False), encoding='utf-8')
    environment = (root / 'compose.env').read_text(encoding='utf-8')
    environment = environment.replace('ALYX_DSH_PROFILE_CONFIG_HOST=replace-with-dsh-profile-config', f'ALYX_DSH_PROFILE_CONFIG_HOST={dsh_path}')
    environment = environment.replace('ALYX_DSH_INSTANCE_ID=replace-with-dsh-instance-id', f'ALYX_DSH_INSTANCE_ID={dsh_instance_id}')
    if snowluma:
        snowluma_path = root.parent / f'{root.name}-snowluma.json'
        snowluma_path.write_text(
            '{"networks":{"httpServers":[{"accessToken":"snowluma-api-test-token"}],'
            '"httpClients":[{"url":"http://127.0.0.1/api/v1/webhooks/snowluma?token=snowluma-webhook-test-token"}]}}',
            encoding='utf-8',
        )
        environment = environment.replace('ALYX_SNOWLUMA_CONFIG_HOST=replace-with-snowluma-config', f'ALYX_SNOWLUMA_CONFIG_HOST={snowluma_path}')
    (root / 'compose.env').write_text(environment, encoding='utf-8')


def main() -> None:
    capabilities = release.load_capabilities()
    with tempfile.TemporaryDirectory() as temporary_directory:
        base = Path(temporary_directory)
        target = base / 'alpha'
        receipt = release.provision_instance(capabilities, inbound_id='snowluma', llm_id='deepseek_harness', instance_name='alpha_1', instance_root=target, ingress_port=18910, mcp_port=18911)
        assert receipt['provisioned'] is True and receipt['deployed'] is False
        assert (target / 'openclaw').is_dir()
        for directory in ('state', 'logs/service', 'logs/audit', 'media'):
            assert (target / directory).is_dir()
        for name in ('alyx-runtime.runtime-config.yaml', 'alyx-runtime.bridge.yaml', 'snowluma.yaml', 'plugins.yaml'):
            assert (target / 'runtime' / name).is_file()
        runtime_config = yaml.safe_load((target / 'runtime' / 'alyx-runtime.runtime-config.yaml').read_text(encoding='utf-8'))
        assert runtime_config['agent_runtime']['active_agent_id'] == 'alpha_1'
        assert runtime_config['model_backend'] == {'mode': 'air_mcp'}
        assert set(runtime_config['external_dependencies']) == {'alpha_1'}
        snowluma_config = yaml.safe_load((target / 'runtime' / 'snowluma.yaml').read_text(encoding='utf-8'))['snowluma']
        assert snowluma_config['mapping'] == {
            'private_scene_route': 'qq_friend_default',
            'group_scene_route': 'qq_group_default',
        }
        assert all(key not in runtime_config for key in ('persistent_backend', 'qqma_session_mirror', 'openclaw_fallback', 'direct_model', 'generic_api'))
        env = (target / 'compose.env').read_text(encoding='utf-8')
        assert 'ALYX_INSTANCE=alpha_1' in env
        assert 'ALYX_INGRESS_HOST_PORT=18910' in env and 'ALYX_MCP_HOST_PORT=18911' in env
        assert all(key not in env for key in ('ALYX_AIR_PORT=', 'ALYX_GATEWAY_URL=', 'OPENCLAW_GATEWAY_TOKEN=', 'ALYX_WORKER_SESSION_KEY=', 'ALYX_MCP_TOKEN=', 'ALYX_SNOWLUMA_WEBHOOK_TOKEN=', 'ALYX_SNOWLUMA_API_TOKEN=', 'ALYX_SNOWLUMA_TOKEN='))
        assert 'QQAGENT_' not in env
        assert 'docker ' not in env.lower()
        napcat_target = base / 'napcat'
        napcat_receipt = release.provision_instance(capabilities, inbound_id='napcat', llm_id='openclaw', instance_name='napcat_1', instance_root=napcat_target, ingress_port=18913, mcp_port=18914)
        assert napcat_receipt['selection'] == {'inbound': 'napcat', 'llm': 'openclaw'}
        assert (napcat_target / 'runtime' / 'napcat.yaml').is_file()
        assert not (napcat_target / 'runtime' / 'snowluma.yaml').exists()
        assert 'ALYX_INBOUND_ADAPTER=napcat' in (napcat_target / 'compose.env').read_text(encoding='utf-8')
        empty = base / 'empty'
        empty.mkdir()
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='empty', instance_root=empty, ingress_port=18911, mcp_port=18912), 'instance_root_exists')
        assert list(empty.iterdir()) == []
        occupied = base / 'occupied'
        occupied.mkdir()
        (occupied / 'sentinel').write_text('keep', encoding='utf-8')
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='occupied', instance_root=occupied, ingress_port=18912, mcp_port=18913), 'instance_root_exists')
        assert (occupied / 'sentinel').read_text(encoding='utf-8') == 'keep'
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='../bad', instance_root=base / 'bad', ingress_port=18911, mcp_port=18912), 'invalid_instance_name')
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='port', instance_root=base / 'port', ingress_port=0, mcp_port=18912), 'invalid_instance_ports')
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='same_port', instance_root=base / 'same', ingress_port=18911, mcp_port=18911), 'invalid_instance_ports')
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='repo', instance_root=ROOT / 'release-instance', ingress_port=18911, mcp_port=18912), 'instance_root_inside_repository')
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='unsafe', instance_root=base / 'unsafe$root', ingress_port=18911, mcp_port=18912), 'invalid_instance_root')
        original_render = release.render_release_plan
        broken = base / 'broken'
        release.render_release_plan = lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError('controlled'))
        try:
            try:
                release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='broken', instance_root=broken, ingress_port=18911, mcp_port=18912)
            except OSError:
                pass
            else:
                raise AssertionError('controlled failure expected')
        finally:
            release.render_release_plan = original_render
        assert not broken.exists()
        raced = base / 'raced'
        original_mkdir = Path.mkdir
        def raced_mkdir(path: Path, *args, **kwargs):
            if path == raced:
                original_mkdir(path, parents=True, exist_ok=False)
                (path / 'sentinel').write_text('other', encoding='utf-8')
                raise FileExistsError(path)
            return original_mkdir(path, *args, **kwargs)
        Path.mkdir = raced_mkdir  # type: ignore[method-assign]
        try:
            try:
                release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='raced', instance_root=raced, ingress_port=18911, mcp_port=18912)
            except FileExistsError:
                pass
            else:
                raise AssertionError('race failure expected')
        finally:
            Path.mkdir = original_mkdir  # type: ignore[method-assign]
        assert (raced / 'sentinel').read_text(encoding='utf-8') == 'other'

    with tempfile.TemporaryDirectory() as temporary_directory:
        base = Path(temporary_directory)
        target = base / 'ready'
        release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='ready_1', instance_root=target, ingress_port=18920, mcp_port=18921)
        runtime = target / 'runtime'
        valid_runtime_config = 'acl:\n  allowed_groups: ["1"]\nagent_runtime: {active_agent_id: ready_1}\nmodel_backend: {mode: air_mcp}\nexternal_dependencies: {}\n'
        (runtime / 'alyx-runtime.runtime-config.yaml').write_text(valid_runtime_config, encoding='utf-8')
        (runtime / 'alyx-runtime.bridge.yaml').write_text('trigger:\n  self_id: "1"\n', encoding='utf-8')
        (runtime / 'snowluma.yaml').write_text('snowluma:\n  auth:\n    enabled: true\n    header_name: Authorization\n    token: ""\n  accounts:\n    default:\n      self_id: "1"\n      token: ""\n  mapping: {private_scene_route: qq_friend_default, group_scene_route: qq_group_default}\n  onebot_base: http://snowluma\n', encoding='utf-8')
        (runtime / 'plugins.yaml').write_text('plugins:\n  - name: economy\n', encoding='utf-8')
        (target / 'openclaw' / 'openclaw.json').write_text('{"gateway": {"port": 18789}}', encoding='utf-8')
        write_secrets(target)
        bind_consumers(target, 'ready_1')
        environment = (target / 'compose.env').read_text(encoding='utf-8')
        (target / 'compose.env').write_text(environment, encoding='utf-8')
        malformed = (
            ('alyx-runtime.runtime-config.yaml', 'acl: 7\n'),
            ('snowluma.yaml', 'snowluma:\n  auth:\n    token: auth\n  accounts: bad\n  onebot_base: http://snowluma\n'),
            ('snowluma.yaml', 'snowluma:\n  auth:\n    token: auth\n  accounts:\n    default: bad\n  onebot_base: http://snowluma\n'),
        )
        originals = {name: (runtime / name).read_text(encoding='utf-8') for name, _text in malformed}
        for name, text in malformed:
            (runtime / name).write_text(text, encoding='utf-8')
            expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_configuration_invalid')
            (runtime / name).write_text(originals[name], encoding='utf-8')
        (runtime / 'alyx-runtime.runtime-config.yaml').write_text('acl:\n  allowed_groups: ["1"]\nagent_runtime: {active_agent_id: ready_1}\nmodel_backend: {mode: persistent}\nexternal_dependencies: {}\n', encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_model_backend_not_air_mcp')
        (runtime / 'alyx-runtime.runtime-config.yaml').write_text(valid_runtime_config.replace('ready_1', 'foreign_instance'), encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_agent_identity_mismatch')
        (runtime / 'alyx-runtime.runtime-config.yaml').write_text(valid_runtime_config + 'persistent_backend: {}\n', encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_retired_backend_configuration')
        (runtime / 'alyx-runtime.runtime-config.yaml').write_text(valid_runtime_config, encoding='utf-8')
        (runtime / 'plugins.yaml').write_text('plugins:\n  - name: economy\n', encoding='utf-8')
        (target / 'openclaw' / 'openclaw.json').write_text('{"gateway": {"port": 18789}}', encoding='utf-8')
        environment = (target / 'compose.env').read_text(encoding='utf-8')
        (target / 'compose.env').write_text(environment, encoding='utf-8')
        commands: list[list[str]] = []
        class Result:
            returncode = 0
        receipt = release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda argv: commands.append(argv) or Result())
        assert receipt['compose_started'] is True and receipt['instance_name'] == 'ready_1'
        assert receipt['compose_phases'] == ['preflight', 'config', 'up', 'ps']
        assert [command[-1] for command in commands[1:]] == ['config', '--build', 'ps']
        assert commands[2][-3:] == ['up', '-d', '--build']
        assert all(str(target / 'secrets.env') in command for command in commands[1:])
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='napcat', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'compose_environment_inbound_mismatch')
        (runtime / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_configuration_invalid')
        (runtime / 'snowluma.yaml').write_text('snowluma:\n  auth:\n    enabled: true\n    header_name: Authorization\n    token: ""\n  accounts:\n    default:\n      self_id: "1"\n      token: ""\n  mapping: {private_scene_route: qq_friend_default, group_scene_route: qq_group_default}\n  onebot_base: http://snowluma\n', encoding='utf-8')
        missing_mapping = (runtime / 'snowluma.yaml').read_text(encoding='utf-8').replace('  mapping: {private_scene_route: qq_friend_default, group_scene_route: qq_group_default}\n', '')
        (runtime / 'snowluma.yaml').write_text(missing_mapping, encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_configuration_invalid')
        (runtime / 'snowluma.yaml').write_text(missing_mapping.replace('  accounts:\n', '  mapping: {private_scene_route: qq_friend_default, group_scene_route: qq_group_default}\n  accounts:\n'), encoding='utf-8')
        write_secrets(target, mcp='short')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'instance_secret_mcp_token_too_short')
        (target / 'secrets.env').write_text('ALYX_MCP_TOKEN=0123456789abcdef01234567\nALYX_SNOWLUMA_API_TOKEN=api\n', encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'instance_secret_environment_invalid')
        write_secrets(target)
        (runtime / 'alyx-runtime.bridge.yaml').write_text('trigger:\n  self_id: "different-account"\n', encoding='utf-8')
        expect_error(
            lambda: release.deploy_instance(
                capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target,
                command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called')),
            ),
            'runtime_snowluma_identity_mismatch',
        )
        (runtime / 'alyx-runtime.bridge.yaml').write_text('trigger:\n  self_id: "1"\n', encoding='utf-8')
        validated_root, _ = release._validated_deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target)
        assert validated_root == target.resolve()
        (target / 'compose.env').write_text(environment, encoding='utf-8')
        class Failed:
            returncode = 1
        try:
            release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: Failed())
        except release.ReleaseDeploymentError as exc:
            assert str(exc) == 'instance_secret_preflight_failed'
        else:
            raise AssertionError('compose failure expected')
    with tempfile.TemporaryDirectory() as temporary_directory:
        base = Path(temporary_directory)
        target = base / 'napcat-ready'
        release.provision_instance(capabilities, inbound_id='napcat', llm_id='openclaw', instance_name='napcat_ready', instance_root=target, ingress_port=18921, mcp_port=18922)
        runtime = target / 'runtime'
        (runtime / 'alyx-runtime.runtime-config.yaml').write_text('acl:\n  allowed_groups: ["1"]\nagent_runtime: {active_agent_id: napcat_ready}\nmodel_backend: {mode: air_mcp}\nexternal_dependencies: {}\n', encoding='utf-8')
        (runtime / 'alyx-runtime.bridge.yaml').write_text('trigger:\n  self_id: "30001"\n', encoding='utf-8')
        (runtime / 'napcat.yaml').write_text('napcat:\n  self_id: "30001"\n  onebot_base: http://napcat\n  access_token: outbound\n  auth:\n    enabled: true\n    header_name: X-NapCat-Token\n    token: inbound\n', encoding='utf-8')
        (runtime / 'plugins.yaml').write_text('plugins:\n  - name: economy\n', encoding='utf-8')
        (target / 'openclaw' / 'openclaw.json').write_text('{"gateway": {"port": 18789}}', encoding='utf-8')
        write_secrets(target)
        bind_consumers(target, 'napcat_ready', snowluma=False)
        environment = (target / 'compose.env').read_text(encoding='utf-8')
        (target / 'compose.env').write_text(environment, encoding='utf-8')
        commands: list[list[str]] = []
        class Result:
            returncode = 0
        receipt = release.deploy_instance(capabilities, inbound_id='napcat', llm_id='openclaw', instance_root=target, command_runner=lambda argv: commands.append(argv) or Result())
        assert receipt['compose_started'] is True and [command[-1] for command in commands[1:]] == ['config', '--build', 'ps']
        (runtime / 'alyx-runtime.bridge.yaml').write_text('trigger:\n  self_id: "different-account"\n', encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='napcat', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_napcat_identity_mismatch')
        (runtime / 'alyx-runtime.bridge.yaml').write_text('trigger:\n  self_id: "30001"\n', encoding='utf-8')
        (runtime / 'napcat.yaml').write_text('napcat:\n  self_id: "not-a-qq"\n  onebot_base: http://napcat\n  auth:\n    enabled: true\n    header_name: X-NapCat-Token\n    token: inbound\n', encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='napcat', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_napcat_incomplete')
        (runtime / 'napcat.yaml').write_text('napcat:\n  self_id: "30001"\n  onebot_base: http://napcat\n  access_token: ""\n  auth:\n    enabled: true\n    header_name: X-NapCat-Token\n    token: inbound\n', encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='napcat', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_napcat_incomplete')
    with tempfile.TemporaryDirectory() as temporary_directory:
        base = Path(temporary_directory)
        alpha, beta = base / 'alpha', base / 'beta'
        release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='alpha_1', instance_root=alpha, ingress_port=18930, mcp_port=18931)
        release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='beta_2', instance_root=beta, ingress_port=18932, mcp_port=18933)
        for root, instance_name, self_id in (
            (alpha, 'alpha_1', '10001'),
            (beta, 'beta_2', '10002'),
        ):
            runtime = root / 'runtime'
            (runtime / 'alyx-runtime.runtime-config.yaml').write_text(f'acl:\n  allowed_groups: ["1"]\nagent_runtime: {{active_agent_id: {instance_name}}}\nmodel_backend: {{mode: air_mcp}}\nexternal_dependencies: {{}}\n', encoding='utf-8')
            (runtime / 'alyx-runtime.bridge.yaml').write_text(f'trigger:\n  self_id: "{self_id}"\n', encoding='utf-8')
            (runtime / 'snowluma.yaml').write_text(f'snowluma:\n  auth:\n    enabled: true\n    header_name: Authorization\n    token: ""\n  accounts:\n    default:\n      self_id: "{self_id}"\n      token: ""\n  mapping: {{private_scene_route: qq_friend_default, group_scene_route: qq_group_default}}\n  onebot_base: http://snowluma-{self_id}\n', encoding='utf-8')
            (runtime / 'plugins.yaml').write_text('plugins:\n  - name: economy\n', encoding='utf-8')
            (root / 'openclaw' / 'openclaw.json').write_text('{"gateway": {"port": 18789}}', encoding='utf-8')
            write_secrets(root, mcp=f'{instance_name}-0123456789abcdef01234567')
            bind_consumers(root, instance_name)
            env = (root / 'compose.env').read_text(encoding='utf-8')
            (root / 'compose.env').write_text(env, encoding='utf-8')
        alpha_root, alpha_values = release._validated_deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=alpha)
        beta_root, beta_values = release._validated_deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=beta)
        assert alpha_root != beta_root
        for key in (
            'ALYX_INSTANCE', 'ALYX_INGRESS_HOST_PORT', 'ALYX_MCP_HOST_PORT',
            'ALYX_RUNTIME_ROOT_HOST', 'ALYX_OPENCLAW_CONFIG_HOST',
            'ALYX_STATE_ROOT_HOST', 'ALYX_SERVICE_LOG_ROOT_HOST',
            'ALYX_AUDIT_LOG_ROOT_HOST', 'ALYX_MEDIA_ROOT_HOST',
        ):
            assert alpha_values[key] != beta_values[key]
    for wrapper in ('provision-air-instance.ps1', 'provision-air-instance.sh'):
        text = (ROOT / 'release' / 'alyx-runtime' / wrapper).read_text(encoding='utf-8').lower()
        assert 'alyx_release.py' in text
        assert all(forbidden not in text for forbidden in ('docker', 'compose', 'curl', 'wget', 'systemctl', 'login'))
    print('OK: AIR instance provisioning and bounded Compose apply are fail-closed')


if __name__ == '__main__':
    main()
