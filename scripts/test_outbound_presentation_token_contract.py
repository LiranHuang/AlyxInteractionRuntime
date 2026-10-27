#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from qqa_core import PluginHost
from qqa_plugin_sdk import PluginManifest, PluginServices


def _manifest(name: str, *, namespace: str = 'sticker', operation: str | None = None) -> PluginManifest:
    return PluginManifest.from_dict({
        'name': name,
        'module': f'plugins.{name}.plugin',
        'public_asset_roots': [{
            'name': f'{name}-assets',
            'root': f'assets/{name}',
            'public_path': f'{name}-assets',
            'outbound': False,
        }],
        'outbound_presentation_tokens': [{
            'namespace': namespace,
            'operation': operation or f'{name}.resolve_presentation_token.v1',
            'asset_root': f'{name}-assets',
        }],
    })


def test_registry_binds_namespace_to_owning_plugin_asset_root() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        host = PluginHost(
            [_manifest('persona')],
            services=PluginServices(framework=type('Bridge', (), {'project_root': root})()),
        )
        assert host.outbound_presentation_token_resolvers() == [{
            'plugin': 'persona',
            'namespace': 'sticker',
            'operation': 'persona.resolve_presentation_token.v1',
            'asset_root': 'persona-assets',
        }]


def test_registry_rejects_duplicate_namespace_and_foreign_operation() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        services = PluginServices(framework=type('Bridge', (), {'project_root': root})())
        duplicate = PluginHost([_manifest('persona'), _manifest('other')], services=services)
        try:
            duplicate.outbound_presentation_token_resolvers()
            raise AssertionError('duplicate namespace must be rejected')
        except ValueError as exc:
            assert 'outbound_presentation_token_invalid' in str(exc)
        foreign = PluginHost([_manifest('persona', operation='other.resolve_presentation_token.v1')], services=services)
        try:
            foreign.outbound_presentation_token_resolvers()
            raise AssertionError('foreign operation must be rejected')
        except ValueError as exc:
            assert 'outbound_presentation_token_invalid' in str(exc)


def test_core_no_longer_owns_persona_sticker_semantics() -> None:
    root = Path(__file__).resolve().parents[1]
    outbound = (root / 'qq_agent_service/app/outbound_service.py').read_text(encoding='utf-8')
    dispatch = (root / 'qq_agent_service/app/plugin_dispatch.py').read_text(encoding='utf-8')
    persona = (root / 'plugins/persona_progression/sticker_presentation.py').read_text(encoding='utf-8')
    assert not (root / 'qq_agent_service/app/sticker_service.py').exists()
    assert 'split_outbound_presentation_tokens' in outbound
    assert 'resolve_configured_public_asset' in dispatch
    assert 'LEGACY_STICKER_ALIASES' not in outbound
    assert 'LEGACY_STICKER_ALIASES' in persona


if __name__ == '__main__':
    test_registry_binds_namespace_to_owning_plugin_asset_root()
    test_registry_rejects_duplicate_namespace_and_foreign_operation()
    test_core_no_longer_owns_persona_sticker_semantics()
    print('OK: outbound presentation token contract verified')
