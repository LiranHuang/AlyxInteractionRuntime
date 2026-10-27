#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import os
import sys
import tempfile
import types


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_profile_projection_adapter_preserves_canonical_mapping() -> None:
    from qq_agent_service.app.plugin_service_adapters import ProfileServiceAdapter

    calls: list[tuple[str, dict, str | None]] = []
    module_name = 'qq_agent_service.app.user_profile_service'
    original = sys.modules.get(module_name)
    fake = types.ModuleType(module_name)
    fake.update_user_wotb_binding = lambda user_id, binding, group_id=None: calls.append((user_id, dict(binding), group_id)) or {'user_id': user_id}
    sys.modules[module_name] = fake
    try:
        result = ProfileServiceAdapter().update_wotb_binding_projection(
            user_id='u1',
            bound_nickname='Alyx_Player',
            server='asia',
            clan_tag='HHC-A',
            group_id='g1',
        )
    finally:
        if original is None:
            sys.modules.pop(module_name, None)
        else:
            sys.modules[module_name] = original
    assert result == {'user_id': 'u1'}
    assert calls == [('u1', {'bound_nickname': 'Alyx_Player', 'server': 'asia', 'clan_tag': 'HHC-A'}, 'g1')]


def test_optional_consumer_seams_and_static_closure() -> None:
    arsenal = (ROOT / 'plugins/arsenal/runtime.py').read_text(encoding='utf-8')
    farm = (ROOT / 'plugins/farm/runtime.py').read_text(encoding='utf-8')
    binding = (ROOT / 'plugins/wotb/binding.py').read_text(encoding='utf-8')
    runtime = (ROOT / 'plugins/wotb/runtime.py').read_text(encoding='utf-8')
    retired_root = ROOT / 'qq_agent_service' / 'app'
    for module in ('binding', 'resolver', 'blitzstars_client', 'types'):
        assert not (retired_root / f'wotb_{module}.py').exists()
    assert 'from plugins.wotb' not in arsenal
    assert 'from plugins.wotb' not in farm
    assert 'update_user_wotb_binding' not in binding
    assert binding.count('update_wotb_binding_projection(') == 2
    assert 'from plugins.wotb import binding as wotb_binding' in runtime
    assert 'from plugins.wotb import resolver as wotb_resolver' in runtime
    assert 'from plugins.wotb.blitzstars_client import (' in runtime
    assert 'qq_agent_service.app.wotb_' not in runtime
    assert 'configure_wotb_service' in arsenal
    assert 'configure_wotb_service' in farm
    assert 'binding_for_user' in arsenal
    assert 'clan_member_role' in farm


def test_optional_services_preserve_consumer_failure_policy() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        runtime_root = root / 'runtime'
        runtime_root.mkdir()
        for name, text in {
            'alyx-runtime.runtime-config.yaml': (
                'safe_root: .\nacl: {allowed_groups: []}\n'
                'agent_runtime: {active_agent_id: qqmanageragent}\n'
                f'external_dependencies: {{qqmanageragent: {{wotb_state_root: "{(root / "wotb").as_posix()}", memory_knowledge_root: "{(root / "knowledge").as_posix()}"}}}}\n'
            ),
            'alyx-runtime.bridge.yaml': 'trigger: {self_id: ""}\n',
            'snowluma.yaml': 'snowluma: {}\n',
            'plugins.yaml': 'plugins: []\n',
        }.items():
            (runtime_root / name).write_text(text, encoding='utf-8')
        openclaw = root / 'openclaw.json'
        binary = root / 'openclaw'
        openclaw.write_text('{}\n', encoding='utf-8')
        binary.write_text('', encoding='utf-8')
        previous = {key: os.environ.get(key) for key in ('ALYX_RUNTIME_ROOT', 'OPENCLAW_CONFIG_PATH', 'OPENCLAW_BIN')}
        try:
            os.environ.update({
                'ALYX_RUNTIME_ROOT': str(runtime_root),
                'OPENCLAW_CONFIG_PATH': str(openclaw),
                'OPENCLAW_BIN': str(binary),
            })
            from plugins.arsenal import runtime as arsenal_runtime
            from plugins.farm import runtime as farm_runtime
            from plugins.wotb import plugin as wotb_plugin
            from plugins.wotb import runtime as wotb_runtime
            from qqa_plugin_sdk import PluginServices

            class WotbService:
                def __init__(self) -> None:
                    self.role_calls: list[tuple[str, object, object]] = []

                def binding_for_user(self, user_id: str):
                    return {'user_id': user_id} if user_id == 'bound' else None

                def bind_entry(self, _context: dict):
                    return {'handled': True, 'reply': '绑定入口'}

                def clan_member_role(self, server: str, clan_id_or_tag: object, player_id_or_nickname: object):
                    self.role_calls.append((server, clan_id_or_tag, player_id_or_nickname))
                    return {'clan_tag': 'HHC-A'}

            service = WotbService()
            arsenal_runtime.configure_wotb_service(service)
            assert arsenal_runtime._has_wotb_binding({}, 'bound') is True
            assert arsenal_runtime._has_wotb_binding({}, 'missing') is False
            assert arsenal_runtime._wotb_bind_entry({})['reply'] == '绑定入口'
            arsenal_runtime.configure_wotb_service(None)
            assert arsenal_runtime._has_wotb_binding({}, 'bound') is False
            assert arsenal_runtime._wotb_bind_entry({})['action'] == 'main_menu_wotb_bind'

            farm_runtime.configure_wotb_service(service)
            assert farm_runtime._subgroup_from_binding_realtime({'region': 'asia', 'account_id': '42'}) == 'HHC-A'
            assert service.role_calls == [('asia', None, '42')]
            farm_runtime.configure_wotb_service(None)
            assert farm_runtime._subgroup_from_binding_realtime({'region': 'asia', 'account_id': '42'}) == ''

            original_fetch = wotb_runtime.fetch_clan_member_role
            try:
                wotb_runtime.fetch_clan_member_role = lambda server, clan, player: {'server': server, 'clan': clan, 'player': player}
                assert wotb_plugin.WotbRouteService(PluginServices()).clan_member_role('asia', 'HHC-A', '42') == {'server': 'asia', 'clan': 'HHC-A', 'player': '42'}
            finally:
                wotb_runtime.fetch_clan_member_role = original_fetch
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == '__main__':
    test_profile_projection_adapter_preserves_canonical_mapping()
    test_optional_consumer_seams_and_static_closure()
    test_optional_services_preserve_consumer_failure_policy()
    print('OK: optional WoTB consumer and profile projection contracts verified')
