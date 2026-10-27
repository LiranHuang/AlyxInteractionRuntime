from __future__ import annotations

import importlib.util
import tempfile
from pathlib import Path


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


def main() -> None:
    capabilities = release.load_capabilities()
    with tempfile.TemporaryDirectory() as temporary_directory:
        base = Path(temporary_directory)
        target = base / 'alpha'
        receipt = release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='alpha_1', instance_root=target, air_port=18910)
        assert receipt['provisioned'] is True and receipt['deployed'] is False
        assert (target / 'openclaw').is_dir()
        for name in ('alyx-runtime.runtime-config.yaml', 'alyx-runtime.bridge.yaml', 'snowluma.yaml', 'plugins.yaml'):
            assert (target / 'runtime' / name).is_file()
        env = (target / 'compose.env').read_text(encoding='utf-8')
        assert 'ALYX_INSTANCE=alpha_1' in env and 'ALYX_AIR_PORT=18910' in env
        assert 'ALYX_GATEWAY_URL=' in env and 'ALYX_WORKER_SESSION_KEY=' in env
        assert 'QQAGENT_' not in env
        assert 'replace-with-secret-store-value' in env
        assert 'docker ' not in env.lower() and 'token=' not in env.lower().replace('openclaw_gateway_token=', '')
        empty = base / 'empty'
        empty.mkdir()
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='empty', instance_root=empty, air_port=18911), 'instance_root_exists')
        assert list(empty.iterdir()) == []
        occupied = base / 'occupied'
        occupied.mkdir()
        (occupied / 'sentinel').write_text('keep', encoding='utf-8')
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='occupied', instance_root=occupied, air_port=18912), 'instance_root_exists')
        assert (occupied / 'sentinel').read_text(encoding='utf-8') == 'keep'
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='napcat', llm_id='openclaw', instance_name='nope', instance_root=base / 'nope', air_port=18911), 'selection_not_production_deployable')
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='../bad', instance_root=base / 'bad', air_port=18911), 'invalid_instance_name')
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='port', instance_root=base / 'port', air_port=0), 'invalid_air_port')
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='repo', instance_root=ROOT / 'release-instance', air_port=18911), 'instance_root_inside_repository')
        expect_error(lambda: release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='unsafe', instance_root=base / 'unsafe$root', air_port=18911), 'invalid_instance_root')
        original_render = release.render_release_plan
        broken = base / 'broken'
        release.render_release_plan = lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError('controlled'))
        try:
            try:
                release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='broken', instance_root=broken, air_port=18911)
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
                release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='raced', instance_root=raced, air_port=18911)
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
        release.provision_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_name='ready_1', instance_root=target, air_port=18920)
        runtime = target / 'runtime'
        (runtime / 'alyx-runtime.runtime-config.yaml').write_text('acl:\n  allowed_groups: ["1"]\npersistent_backend:\n  worker_url: http://worker:18916\n', encoding='utf-8')
        (runtime / 'alyx-runtime.bridge.yaml').write_text('trigger:\n  self_id: "1"\n', encoding='utf-8')
        (runtime / 'snowluma.yaml').write_text('snowluma:\n  auth:\n    token: auth\n  accounts:\n    default:\n      self_id: "1"\n      token: account\n  onebot_base: http://snowluma\n', encoding='utf-8')
        (runtime / 'plugins.yaml').write_text('plugins:\n  - name: economy\n', encoding='utf-8')
        (target / 'openclaw' / 'openclaw.json').write_text('{"gateway": {"port": 18789}}', encoding='utf-8')
        environment = (target / 'compose.env').read_text(encoding='utf-8')
        environment = environment.replace('replace-with-instance-gateway-url', 'ws://gateway.example:18789')
        environment = environment.replace('replace-with-secret-store-value', 'secret-managed-elsewhere')
        environment = environment.replace('replace-with-instance-session-key', 'agent:alyx:ready')
        (target / 'compose.env').write_text(environment, encoding='utf-8')
        malformed = (
            ('alyx-runtime.runtime-config.yaml', 'acl: 7\npersistent_backend:\n  worker_url: http://worker:18916\n'),
            ('alyx-runtime.runtime-config.yaml', 'acl:\n  allowed_groups: ["1"]\npersistent_backend: bad\n'),
            ('snowluma.yaml', 'snowluma:\n  auth:\n    token: auth\n  accounts: bad\n  onebot_base: http://snowluma\n'),
            ('snowluma.yaml', 'snowluma:\n  auth:\n    token: auth\n  accounts:\n    default: bad\n  onebot_base: http://snowluma\n'),
        )
        originals = {name: (runtime / name).read_text(encoding='utf-8') for name, _text in malformed}
        for name, text in malformed:
            (runtime / name).write_text(text, encoding='utf-8')
            expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_configuration_invalid')
            (runtime / name).write_text(originals[name], encoding='utf-8')
        (runtime / 'plugins.yaml').write_text('plugins:\n  - name: economy\n', encoding='utf-8')
        (target / 'openclaw' / 'openclaw.json').write_text('{"gateway": {"port": 18789}}', encoding='utf-8')
        environment = (target / 'compose.env').read_text(encoding='utf-8')
        environment = environment.replace('replace-with-instance-gateway-url', 'ws://gateway.example:18789')
        environment = environment.replace('replace-with-secret-store-value', 'secret-managed-elsewhere')
        environment = environment.replace('replace-with-instance-session-key', 'agent:alyx:ready')
        (target / 'compose.env').write_text(environment, encoding='utf-8')
        commands: list[list[str]] = []
        class Result:
            returncode = 0
        receipt = release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda argv: commands.append(argv) or Result())
        assert receipt['compose_started'] is True and receipt['instance_name'] == 'ready_1'
        assert receipt['compose_phases'] == ['config', 'up', 'ps']
        assert [command[-1] for command in commands] == ['config', '--build', 'ps']
        assert commands[1][-3:] == ['up', '-d', '--build']
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='napcat', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'selection_not_production_deployable')
        (runtime / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'runtime_configuration_invalid')
        (runtime / 'snowluma.yaml').write_text('snowluma:\n  auth:\n    token: auth\n  accounts:\n    default:\n      self_id: "1"\n      token: account\n  onebot_base: http://snowluma\n', encoding='utf-8')
        (target / 'compose.env').write_text(environment.replace('secret-managed-elsewhere', 'replace-with-secret-store-value'), encoding='utf-8')
        expect_error(lambda: release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: (_ for _ in ()).throw(AssertionError('runner called'))), 'compose_environment_placeholder:OPENCLAW_GATEWAY_TOKEN')
        (target / 'compose.env').write_text(environment, encoding='utf-8')
        class Failed:
            returncode = 1
        try:
            release.deploy_instance(capabilities, inbound_id='snowluma', llm_id='openclaw', instance_root=target, command_runner=lambda _argv: Failed())
        except release.ReleaseDeploymentError as exc:
            assert str(exc) == 'compose_config_failed'
        else:
            raise AssertionError('compose failure expected')
    for wrapper in ('provision-air-instance.ps1', 'provision-air-instance.sh'):
        text = (ROOT / 'release' / 'alyx-runtime' / wrapper).read_text(encoding='utf-8').lower()
        assert 'alyx_release.py' in text
        assert all(forbidden not in text for forbidden in ('docker', 'compose', 'curl', 'wget', 'systemctl', 'login'))
    print('OK: AIR instance provisioning and bounded Compose apply are fail-closed')


if __name__ == '__main__':
    main()
