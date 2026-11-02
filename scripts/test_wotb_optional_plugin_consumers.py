#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import os
import sys
import tempfile
import types


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_deer_uses_wotb_service_for_binding_and_suggestion():
    from plugins.deer import runtime as deer

    class Service:
        def global_binding_for_user(self, user_id):
            return {'nickname': 'Bound'} if user_id == '12345' else None

        def suggest_auto_bind_for_unbound(self, context, content):
            assert context['user_id'] == '99999'
            assert content == '🦌'
            return 'binding suggestion'

    previous = deer._WOTB_SERVICE
    try:
        deer.configure_wotb_service(Service())
        assert deer._load_wotb_binding('12345') == {'nickname': 'Bound'}
        assert deer._require_wotb_binding('group', '12345', context={}, content='🦌') is None
        assert deer._require_wotb_binding('group', '99999', context={'user_id': '99999'}, content='🦌')['reply'] == 'binding suggestion'
        deer.configure_wotb_service(None)
        assert '暂不可用' in deer._require_wotb_binding('group', '99999', context={}, content='🦌')['reply']
    finally:
        deer.configure_wotb_service(previous)


def test_deer_command_resolves_enabled_wotb_service(monkeypatch):
    from plugins.deer import plugin as deer_plugin
    from alyx_plugin_sdk import PluginContext, PluginServices

    service = object()
    captured = []
    monkeypatch.setattr(deer_plugin, '_looks_like_deer', lambda *_: True)
    monkeypatch.setattr(deer_plugin.deer_checkin, 'configure_wotb_service', captured.append)
    monkeypatch.setattr(deer_plugin.deer_checkin, 'try_handle', lambda *_: {'handled': True, 'reply': 'ok'})
    plugin = deer_plugin.DeerPlugin(services=PluginServices(service_lookup=lambda name: service if name == 'wotb' else None))
    result = plugin.on_message(PluginContext.from_legacy('🦌', {'user_id': '12345', 'group_id': '23456'}))
    assert result.reply == 'ok'
    assert captured == [service]


def test_farm_reads_ordered_bindings_through_wotb_service(monkeypatch):
    from plugins.farm import runtime as farm
    from plugins.wotb import plugin as wotb_plugin, runtime as wotb_runtime
    from alyx_plugin_sdk import PluginServices

    records = {'global': {'12345': {'nickname': ''}}, 'other': {'12345': {'clan_tag': 'HHC-A'}}}
    monkeypatch.setattr(wotb_runtime, '_load_json', lambda *_: records)
    service = wotb_plugin.WotbRouteService(PluginServices())
    assert service.bindings_for_user('12345') == [records['global']['12345'], records['other']['12345']]
    assert service.global_binding_for_user('12345') == records['global']['12345']
    records.pop('global')
    assert service.global_binding_for_user('12345') is None
    previous = farm._WOTB_SERVICE
    try:
        farm.configure_wotb_service(service)
        assert farm._bound_subgroup('12345', {}, allow_context_fallback=False) == 'HHC-A'
        farm.configure_wotb_service(None)
        assert farm._bound_subgroup('12345', {'card': 'HHC-B'}) == 'HHC-B'
        assert farm._bound_subgroup('12345', {'card': 'HHC-B'}, allow_context_fallback=False) == ''
    finally:
        farm.configure_wotb_service(previous)


def test_group_card_audit_reads_wotb_service_and_fails_closed(monkeypatch):
    from plugins.group_card_audit import runtime

    class Service:
        def global_binding_for_user(self, user_id):
            return {'nickname': 'Player'} if user_id == '12345' else None

    previous = runtime._WOTB_SERVICE
    try:
        runtime.configure_wotb_service(Service())
        assert runtime._bound_game_id_for_user('12345') == 'Player'
        assert runtime._bound_game_id_for_user('99999') == ''
        runtime.configure_wotb_service(None)
        monkeypatch.setattr(runtime, '_feature_enabled', lambda: True)
        monkeypatch.setattr(runtime, 'is_feature_enabled', lambda *_: True)
        monkeypatch.setattr(runtime, '_is_deputy_or_above', lambda *_: True)
        monkeypatch.setattr(runtime, '_audit', lambda *_: None)
        result = runtime.try_handle('检查本群名片', {'scene': 'group', 'group_id': '1', 'user_id': '2'})
        assert '暂不可用' in result['reply']
    finally:
        runtime.configure_wotb_service(previous)


def test_wotb_paths_keep_existing_configuration_semantics(monkeypatch, tmp_path):
    from plugins.wotb import binding
    from alyx_interaction_runtime.app import config_service

    monkeypatch.setattr(binding, 'get_active_chat_agent_id', lambda: 'qqmanageragent')
    monkeypatch.setattr(binding, 'load_runtime_config', lambda: {})
    assert binding.get_wotb_state_root() == config_service.PROJECT_ROOT.parent / 'QQManagerAgent' / 'memory' / 'wotb'
    assert binding.get_wotb_bindings_path() == binding.get_wotb_state_root() / 'bindings.json'
    monkeypatch.setattr(binding, 'load_runtime_config', lambda: {
        'external_dependencies': {'qqmanageragent': {'wotb_state_root': str(tmp_path / 'state')}},
        'wotb': {'bindings_path': str(tmp_path / 'custom.json')},
    })
    assert binding.get_wotb_state_root() == tmp_path / 'state'
    assert binding.get_wotb_bindings_path() == tmp_path / 'custom.json'
    monkeypatch.setattr(binding, 'get_active_chat_agent_id', lambda: 'other')
    monkeypatch.setattr(binding, 'load_runtime_config', lambda: {})
    assert binding.get_wotb_state_root() == config_service.PROJECT_ROOT.parent / 'Leon' / 'memory' / 'wotb'


def test_external_identity_adapter_preserves_canonical_mapping() -> None:
    from plugins.persona_progression.profile_service import PersonaProfileService as ProfileServiceAdapter

    calls: list[tuple[str, tuple, dict]] = []
    module_name = 'plugins.persona_progression.profile_state'
    original = sys.modules.get(module_name)
    fake = types.ModuleType(module_name)
    fake.set_user_external_identity = lambda user_id, **kwargs: calls.append(('set', (user_id,), dict(kwargs))) or {'user_id': user_id}
    fake.unlink_user_external_identity = lambda user_id, **kwargs: calls.append(('unlink', (user_id,), dict(kwargs))) or {'user_id': user_id}
    sys.modules[module_name] = fake
    try:
        result = ProfileServiceAdapter().set_user_external_identity(
            user_id='u1',
            provider='game_network',
            external_id='42',
            aliases=['Alyx_Player'],
            group_id='g1',
        )
        removed = ProfileServiceAdapter().unlink_user_external_identity(
            user_id='u1', provider='game_network', external_id='42',
        )
    finally:
        if original is None:
            sys.modules.pop(module_name, None)
        else:
            sys.modules[module_name] = original
    assert result == {'user_id': 'u1'}
    assert removed == {'user_id': 'u1'}
    assert calls == [
        ('set', ('u1',), {'provider': 'game_network', 'external_id': '42', 'aliases': ['Alyx_Player'], 'group_id': 'g1'}),
        ('unlink', ('u1',), {'provider': 'game_network', 'external_id': '42'}),
    ]


def test_optional_consumer_seams_and_static_closure() -> None:
    arsenal = (ROOT / 'plugins/arsenal/runtime.py').read_text(encoding='utf-8')
    farm = (ROOT / 'plugins/farm/runtime.py').read_text(encoding='utf-8')
    binding = (ROOT / 'plugins/wotb/binding.py').read_text(encoding='utf-8')
    runtime = (ROOT / 'plugins/wotb/runtime.py').read_text(encoding='utf-8')
    retired_root = ROOT / 'alyx_interaction_runtime' / 'app'
    for module in ('binding', 'resolver', 'blitzstars_client', 'types'):
        assert not (retired_root / f'wotb_{module}.py').exists()
    assert 'from plugins.wotb' not in arsenal
    assert 'from plugins.wotb' not in farm
    assert 'alyx_interaction_runtime.app.user_profile_service' not in binding
    assert binding.count('sync_wotb_external_identity(') == 1
    assert binding.count('remove_wotb_external_identity(') == 2
    assert 'from plugins.wotb import binding as wotb_binding' in runtime
    assert 'from plugins.wotb import resolver as wotb_resolver' in runtime
    assert 'from plugins.wotb.blitzstars_client import (' in runtime
    assert 'alyx_interaction_runtime.app.wotb_' not in runtime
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
            from alyx_plugin_sdk import PluginServices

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


def test_wotb_binding_runtime_uses_generic_external_identity_contract() -> None:
    from plugins.wotb import runtime as wotb_runtime

    class ProfileService:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, object]]] = []

        def set_user_external_identity(self, **kwargs):
            self.calls.append(('set', dict(kwargs)))
            return {'updated': True}

        def unlink_user_external_identity(self, **kwargs):
            self.calls.append(('unlink', dict(kwargs)))
            return {'removed': True}

    service = ProfileService()
    wotb_runtime.configure_profile_service(service)
    try:
        assert wotb_runtime.sync_wotb_external_identity(
            user_id='u1',
            binding={'account_id': '42', 'qq_display_name': 'QQ Name', 'nickname': 'Tank_Player'},
            group_id='g1',
        ) == {'updated': True}
        assert wotb_runtime.sync_wotb_external_identity(
            user_id='u1', binding={'nickname': 'missing-account-id'}, group_id='g1',
        ) == {}
        assert wotb_runtime.remove_wotb_external_identity(user_id='u1') == {'removed': True}
    finally:
        wotb_runtime.configure_profile_service(None)

    assert service.calls == [
        ('set', {
            'user_id': 'u1', 'provider': 'wotb', 'external_id': '42',
            'aliases': ['QQ Name', 'Tank_Player'], 'group_id': 'g1',
        }),
        ('unlink', {'user_id': 'u1', 'provider': 'wotb'}),
    ]


if __name__ == '__main__':
    test_external_identity_adapter_preserves_canonical_mapping()
    test_optional_consumer_seams_and_static_closure()
    test_optional_services_preserve_consumer_failure_policy()
    test_wotb_binding_runtime_uses_generic_external_identity_contract()
    print('OK: optional WoTB consumer and profile projection contracts verified')
