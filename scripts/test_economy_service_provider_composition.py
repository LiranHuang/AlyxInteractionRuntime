#!/usr/bin/env python3
from __future__ import annotations

import sys
import os
import tempfile
import types
from pathlib import Path

from alyx_plugin_runtime.plugin_host import PluginHost
from alyx_plugin_sdk.economy import EconomyService
from alyx_plugin_sdk import PluginManifest, PluginServices


class _Provider:
    def wallet(self, user_id: str) -> dict[str, object]:
        return {'user_id': user_id, 'balance': 7}

    def grant_merit(self, user_id: str, amount: int, reason: str, operator_user_id: str | None = None, *, tx_type: str = 'grant'):
        return ({'user_id': user_id, 'balance': amount}, {'reason': reason, 'tx_type': tx_type})

    def deduct_merit(self, user_id: str, amount: int, reason: str, operator_user_id: str | None = None, *, tx_type: str = 'deduct'):
        return ({'user_id': user_id, 'balance': -amount}, {'reason': reason, 'tx_type': tx_type})

    def item_changes(self, user_id: str, *, adds=None, removes=None, source: str = '', reason: str = '', meta=None) -> dict[str, object]:
        return {'user_id': user_id, 'adds': dict(adds or {}), 'removes': dict(removes or {})}

    def merit_item_transaction(
        self,
        user_id: str,
        *,
        merit_delta: int = 0,
        lifetime_earned_delta: int = 0,
        lifetime_spent_delta: int = 0,
        item_adds=None,
        item_removes=None,
        reason: str,
        tx_type: str = 'asset_transaction',
        operator_user_id: str | None = None,
    ):
        return ({'user_id': user_id, 'balance': merit_delta}, {'reason': reason, 'tx_type': tx_type})

    def has_user_transaction(self, user_id: str, *, tx_type: str, reason_prefix: str, limit: int) -> bool:
        return False


class _Consumer:
    def __init__(self, services: PluginServices) -> None:
        self.provider = services.economy_service()


def _install_module(name: str, factory) -> None:
    module = types.ModuleType(name)
    module.create_plugin = factory
    sys.modules[name] = module


def _manifest(name: str, module: str, *, enabled: bool = True) -> PluginManifest:
    return PluginManifest(name=name, module=module, enabled=enabled)


def test_host_resolves_economy_provider_lazily_for_consumers() -> None:
    provider_module = 'test_economy_provider_module'
    consumer_module = 'test_economy_consumer_module'
    _install_module(provider_module, lambda config, services: _Provider())
    _install_module(consumer_module, lambda config, services: _Consumer(services))
    try:
        host = PluginHost([
            _manifest('consumer', consumer_module),
            _manifest('economy', provider_module),
        ])
        consumer = host.get_plugin('consumer')
        assert consumer is not None
        assert consumer.provider.wallet('u1') == {'user_id': 'u1', 'balance': 7}
        assert host.get_service('economy') is consumer.provider
    finally:
        sys.modules.pop(provider_module, None)
        sys.modules.pop(consumer_module, None)


def test_unavailable_or_invalid_provider_fails_closed() -> None:
    unavailable_module = 'test_economy_unavailable_consumer_module'
    _install_module(unavailable_module, lambda config, services: _Consumer(services))
    try:
        host = PluginHost([_manifest('consumer', unavailable_module)])
        try:
            host.get_plugin('consumer')
        except RuntimeError as exc:
            assert str(exc) == 'plugin service is not configured: economy'
        else:
            raise AssertionError('missing economy provider must fail closed')
    finally:
        sys.modules.pop(unavailable_module, None)

    invalid_provider_module = 'test_economy_invalid_provider_module'
    invalid_consumer_module = 'test_economy_invalid_consumer_module'
    _install_module(invalid_provider_module, lambda config, services: object())
    _install_module(invalid_consumer_module, lambda config, services: _Consumer(services))
    try:
        host = PluginHost([
            _manifest('consumer', invalid_consumer_module),
            _manifest('economy', invalid_provider_module),
        ])
        try:
            host.get_plugin('consumer')
        except RuntimeError as exc:
            assert str(exc) == 'economy_plugin_service_invalid'
        else:
            raise AssertionError('invalid economy provider must fail closed')
    finally:
        sys.modules.pop(invalid_provider_module, None)
        sys.modules.pop(invalid_consumer_module, None)


def test_explicit_embedding_provider_remains_supported() -> None:
    provider = _Provider()
    assert PluginServices(economy=provider).economy_service() is provider


def test_actual_economy_plugin_exposes_the_typed_provider() -> None:
    """Import the real provider with an isolated, read-only runtime shell."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        runtime_root = root / 'runtime'
        runtime_root.mkdir()
        (runtime_root / 'alyx-runtime.runtime-config.yaml').write_text(
            'safe_root: .\nacl: {allowed_groups: []}\n'
            'agent_runtime: {active_agent_id: qqmanageragent}\n'
            'external_dependencies: {qqmanageragent: {}}\n',
            encoding='utf-8',
        )
        (runtime_root / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
        (runtime_root / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
        (runtime_root / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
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
            from plugins.economy.plugin import EconomyPlugin

            assert isinstance(EconomyPlugin(config={}, services=PluginServices()), EconomyService)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def test_memory_plugin_exposes_typed_provider_without_core_adapter() -> None:
    from alyx_plugin_sdk.memory import MemoryService
    from plugins.memory.plugin import MemoryPlugin

    plugin = MemoryPlugin(config={}, services=PluginServices())
    assert isinstance(plugin.service, MemoryService)
    resolved = PluginServices(service_lookup=lambda name: plugin.service if name == 'memory' else None).memory_service()
    assert resolved is plugin.service
    assert PluginServices(service_lookup=lambda _name: None).optional_memory_service() is None


def test_optional_memory_service_does_not_hide_provider_failure() -> None:
    def broken(_name):
        raise ValueError('provider failed')

    try:
        PluginServices(service_lookup=broken).optional_memory_service()
    except ValueError as exc:
        assert str(exc) == 'provider failed'
    else:
        raise AssertionError('provider failure must not be treated as disabled')


def test_memory_provider_forwards_recent_context_to_its_owner(monkeypatch) -> None:
    from plugins.memory import group_recent_context, user_recent_context
    from plugins.memory.service import MemoryPluginService

    monkeypatch.setattr(group_recent_context, 'get_group_recent_context', lambda group_id, *, limit: {'id': group_id, 'limit': limit})
    monkeypatch.setattr(user_recent_context, 'get_user_recent_context', lambda user_id, *, limit: {'id': user_id, 'limit': limit})
    service = MemoryPluginService()
    assert service.get_group_recent_context(group_id='g1', limit=4) == {'id': 'g1', 'limit': 4}
    assert service.get_user_recent_context(user_id='u1', limit=3) == {'id': 'u1', 'limit': 3}


def test_core_dispatch_no_longer_owns_domain_adapters() -> None:
    root = Path(__file__).resolve().parents[1]
    dispatch = (root / 'alyx_interaction_runtime/app/plugin_dispatch.py').read_text(encoding='utf-8')
    assert 'EconomyServiceAdapter' not in dispatch
    assert not (root / 'alyx_interaction_runtime/app/plugin_service_adapters.py').exists()


if __name__ == '__main__':
    test_host_resolves_economy_provider_lazily_for_consumers()
    test_unavailable_or_invalid_provider_fails_closed()
    test_explicit_embedding_provider_remains_supported()
    test_actual_economy_plugin_exposes_the_typed_provider()
    test_memory_plugin_exposes_typed_provider_without_core_adapter()
    test_core_dispatch_no_longer_owns_domain_adapters()
    print('OK: economy provider composition verified')
