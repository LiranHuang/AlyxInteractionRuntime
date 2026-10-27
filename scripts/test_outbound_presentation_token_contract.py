#!/usr/bin/env python3
from __future__ import annotations

import importlib
import sys
import tempfile
import types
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


def _load_dispatch_module():
    """Load the generic splitter without service configuration side effects."""
    class _BootstrapRuntime:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

    names = (
        'qqa_core',
        'qq_agent_service.app.audit_logger',
        'qq_agent_service.app.config_service',
        'qq_agent_service.app.framework_bridge',
        'qq_agent_service.app.multimodal_service_adapter',
        'qq_agent_service.app.plugin_service_adapters',
        'qq_agent_service.app.plugin_dispatch',
    )
    original = {name: sys.modules.get(name) for name in names}
    try:
        core = types.ModuleType('qqa_core')
        core.PluginRuntime = _BootstrapRuntime
        sys.modules['qqa_core'] = core
        audit = types.ModuleType('qq_agent_service.app.audit_logger')
        audit.audit = lambda *_args, **_kwargs: None
        sys.modules[audit.__name__] = audit
        config = types.ModuleType('qq_agent_service.app.config_service')
        config.resolve_plugin_config_path = lambda: 'unused.yaml'
        sys.modules[config.__name__] = config
        bridge = types.ModuleType('qq_agent_service.app.framework_bridge')
        bridge.build_framework_bridge = lambda: None
        sys.modules[bridge.__name__] = bridge
        multimodal = types.ModuleType('qq_agent_service.app.multimodal_service_adapter')
        multimodal.build_multimodal_service = lambda: None
        sys.modules[multimodal.__name__] = multimodal
        adapters = types.ModuleType('qq_agent_service.app.plugin_service_adapters')
        adapters.EconomyServiceAdapter = type('EconomyServiceAdapter', (), {})
        adapters.MemoryServiceAdapter = type('MemoryServiceAdapter', (), {})
        adapters.ProfileServiceAdapter = type('ProfileServiceAdapter', (), {})
        sys.modules[adapters.__name__] = adapters
        sys.modules.pop('qq_agent_service.app.plugin_dispatch', None)
        return importlib.import_module('qq_agent_service.app.plugin_dispatch')
    finally:
        for name, value in original.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value


def _runtime(root: Path):
    host = PluginHost(
        [_manifest('persona')],
        services=PluginServices(framework=type('Bridge', (), {'project_root': root})()),
    )

    class _Runtime:
        def outbound_presentation_token_resolvers(self):
            return host.outbound_presentation_token_resolvers()

        def resolve_configured_public_asset(self, asset_root: str, path: str):
            return host.resolve_configured_public_asset(asset_root, path)

    return _Runtime()


def _resolved(path: str) -> dict:
    return {'decision': {'outcome': 'resolved', 'asset': {'path': path}}}


def _load_outbound_module(splitter, captured_contexts: list[dict]):
    """Load outbound segment assembly with only transport side effects stubbed."""
    names = (
        'qq_agent_service.app.qqma_memory_v2',
        'qq_agent_service.app.audit_logger',
        'qq_agent_service.app.config_service',
        'qq_agent_service.app.snowluma_client',
        'qq_agent_service.app.qqbot_transport',
        'qq_agent_service.app.qq_at_mentions',
        'qq_agent_service.app.reply_normalizer',
        'qq_agent_service.app.qqma_memory_v2.group_recent_context',
        'qq_agent_service.app.state',
        'qq_agent_service.app.qqma_memory_v2.user_recent_context',
        'qq_agent_service.app.plugin_dispatch',
        'qq_agent_service.app.outbound_service',
    )
    original = {name: sys.modules.get(name) for name in names}
    try:
        memory = types.ModuleType('qq_agent_service.app.qqma_memory_v2')
        memory.group_memory = type('GroupMemory', (), {})()
        sys.modules[memory.__name__] = memory
        audit = types.ModuleType('qq_agent_service.app.audit_logger')
        audit.audit = lambda *_args, **_kwargs: None
        audit.preview_text = lambda value, _limit=120: str(value or '')
        audit.safe_group_id = lambda value: str(value or '')
        audit.safe_user_id = lambda value: str(value or '')
        sys.modules[audit.__name__] = audit
        config = types.ModuleType('qq_agent_service.app.config_service')
        config.get_bot_identity = lambda *_args, **_kwargs: {}
        config.group_message_access_decision = lambda *_args, **_kwargs: {'allowed': True}
        sys.modules[config.__name__] = config
        snowluma = types.ModuleType('qq_agent_service.app.snowluma_client')
        snowluma.get_snowluma_client = lambda: None
        sys.modules[snowluma.__name__] = snowluma
        transport = types.ModuleType('qq_agent_service.app.qqbot_transport')
        transport.message_transport = lambda *_args, **_kwargs: ('snowluma', None)
        transport.qqbot_reply_to_id = lambda *_args, **_kwargs: ''
        sys.modules[transport.__name__] = transport
        mentions = types.ModuleType('qq_agent_service.app.qq_at_mentions')
        mentions.QQ_AT_RE = __import__('re').compile(r'@(?P<qq>\d+)')
        sys.modules[mentions.__name__] = mentions
        normalizer = types.ModuleType('qq_agent_service.app.reply_normalizer')
        normalizer.normalize_outbound_reply = lambda value, **_kwargs: {'reply': str(value or ''), 'no_reply': False}
        normalizer.final_outbound_text_guard = lambda value, **_kwargs: str(value or '')
        sys.modules[normalizer.__name__] = normalizer
        for name, attr in (
            ('qq_agent_service.app.qqma_memory_v2.group_recent_context', 'record_group_recent_context'),
            ('qq_agent_service.app.state', 'append_turn'),
            ('qq_agent_service.app.qqma_memory_v2.user_recent_context', 'record_user_recent_context'),
        ):
            module = types.ModuleType(name)
            setattr(module, attr, lambda *_args, **_kwargs: None)
            sys.modules[name] = module
        dispatch = types.ModuleType('qq_agent_service.app.plugin_dispatch')
        dispatch.has_outbound_presentation_tokens = lambda text: '[sticker:' in str(text or '').lower()
        def _split(text, context):
            captured_contexts.append(dict(context))
            return splitter(text, context)
        dispatch.split_outbound_presentation_tokens = _split
        sys.modules[dispatch.__name__] = dispatch
        sys.modules.pop('qq_agent_service.app.outbound_service', None)
        return importlib.import_module('qq_agent_service.app.outbound_service')
    finally:
        for name, value in original.items():
            # build_reply_segments deliberately imports this at call time; keep
            # the injected generic resolver available for this isolated module.
            if name == 'qq_agent_service.app.plugin_dispatch':
                continue
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value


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


def test_splitter_uses_only_closed_receipt_and_manifest_asset() -> None:
    dispatch_module = _load_dispatch_module()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        asset = root / 'assets' / 'persona' / 'ok.png'
        asset.parent.mkdir(parents=True)
        asset.write_bytes(b'png')
        runtime = _runtime(root)
        seen: list[tuple[str, str, dict]] = []

        def dispatch(plugin: str, _content: str, extras: dict | None):
            seen.append((plugin, str((extras or {}).get('_qqa_internal_operation') or ''), dict((extras or {}).get('_qqa_internal_payload') or {})))
            return _resolved('ok.png')

        parts = dispatch_module.split_outbound_presentation_tokens(
            'before [[sticker:smile]] after',
            {'user_id': '42', 'is_group': True}, runtime=runtime, dispatch=dispatch,
        )
        assert parts == [
            {'type': 'text', 'text': 'before '},
            {'type': 'asset', 'path': str(asset.resolve()), 'namespace': 'sticker', 'token_id': 'smile'},
            {'type': 'text', 'text': ' after'},
        ]
        assert seen == [('persona', 'persona.resolve_presentation_token.v1', {
            'namespace': 'sticker', 'token_id': 'smile', 'context': {'user_id': '42', 'is_group': True},
        })]


def test_splitter_drops_bad_receipts_and_unsafe_or_missing_assets() -> None:
    dispatch_module = _load_dispatch_module()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        asset = root / 'assets' / 'persona' / 'ok.png'
        asset.parent.mkdir(parents=True)
        asset.write_bytes(b'png')
        runtime = _runtime(root)

        bad_receipts = (
            {'decision': {'outcome': 'resolved', 'asset': {'path': 'ok.png'}, 'extra': True}},
            {'decision': {'outcome': 'failed', 'error': 'not_allowed'}},
            {'decision': {'outcome': 'resolved', 'asset': {'path': 'ok.png', 'extra': True}}},
        )
        for receipt in bad_receipts:
            parts = dispatch_module.split_outbound_presentation_tokens(
                'pre [sticker:bad] post', {}, runtime=runtime,
                dispatch=lambda *_args, _receipt=receipt, **_kwargs: _receipt,
            )
            assert parts == [{'type': 'text', 'text': 'pre '}, {'type': 'text', 'text': ' post'}]

        for unsafe_path in ('/ok.png', '../ok.png', '%2fok.png', r'bad\\name.png', 'missing.png'):
            parts = dispatch_module.split_outbound_presentation_tokens(
                'pre [sticker:bad] post', {}, runtime=runtime,
                dispatch=lambda *_args, _path=unsafe_path, **_kwargs: _resolved(_path),
            )
            assert parts == [{'type': 'text', 'text': 'pre '}, {'type': 'text', 'text': ' post'}], unsafe_path

        def raises(*_args, **_kwargs):
            raise RuntimeError('plugin unreachable')

        parts = dispatch_module.split_outbound_presentation_tokens(
            'pre [sticker:bad] post', {}, runtime=runtime, dispatch=raises,
        )
        assert parts == [{'type': 'text', 'text': 'pre '}, {'type': 'text', 'text': ' post'}]
        assert dispatch_module.split_outbound_presentation_tokens(
            'pre [unknown:keep] post', {}, runtime=runtime, dispatch=raises,
        ) == [{'type': 'text', 'text': 'pre [unknown:keep] post'}]


def test_outbound_preserves_mention_text_asset_order_and_group_private_context() -> None:
    captured: list[dict] = []
    outbound = _load_outbound_module(
        lambda _text, _context: [
            {'type': 'text', 'text': 'before '},
            {'type': 'asset', 'path': '/safe/sticker.png'},
            {'type': 'text', 'text': ' after'},
        ], captured,
    )
    group = outbound.build_reply_segments(
        'ignored', target_id='100', is_group=True, context={'sender_user_id': '42'}, mention_user_ids=['7'],
    )
    assert group == [
        {'type': 'at', 'data': {'qq': '7'}}, {'type': 'text', 'data': {'text': ' '}},
        {'type': 'text', 'data': {'text': 'before '}},
        {'type': 'image', 'data': {'file': '/safe/sticker.png'}},
        {'type': 'text', 'data': {'text': ' after'}},
    ]
    private = outbound.build_reply_segments('ignored', target_id='43', is_group=False)
    assert private == [
        {'type': 'text', 'data': {'text': 'before '}},
        {'type': 'image', 'data': {'file': '/safe/sticker.png'}},
        {'type': 'text', 'data': {'text': ' after'}},
    ]
    assert captured == [
        {'sender_user_id': '42', 'user_id': '42', 'target_id': '100', 'is_group': True},
        {'user_id': '43', 'target_id': '43', 'is_group': False},
    ]


def test_group_dedupe_suppresses_before_presentation_resolution() -> None:
    captured: list[dict] = []
    outbound = _load_outbound_module(
        lambda _text, _context: (_ for _ in ()).throw(AssertionError('resolver must not run for duplicate')),
        captured,
    )
    outbound._dedupe_claim_or_suppress = lambda *_args, **_kwargs: (False, 'duplicate-key')
    result = outbound.send_group_reply('100', '[sticker:smile]', source='contract-test')
    assert result['skipped'] is True and result['reason'] == 'duplicate_suppressed'
    assert captured == []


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
    assert outbound.index('_dedupe_claim_or_suppress') < outbound.index('build_reply_segments')
    assert "presentation_context.setdefault('is_group', bool(is_group))" in outbound


if __name__ == '__main__':
    test_registry_binds_namespace_to_owning_plugin_asset_root()
    test_registry_rejects_duplicate_namespace_and_foreign_operation()
    test_splitter_uses_only_closed_receipt_and_manifest_asset()
    test_splitter_drops_bad_receipts_and_unsafe_or_missing_assets()
    test_outbound_preserves_mention_text_asset_order_and_group_private_context()
    test_group_dedupe_suppresses_before_presentation_resolution()
    test_core_no_longer_owns_persona_sticker_semantics()
    print('OK: outbound presentation token contract verified')
