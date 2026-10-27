#!/usr/bin/env python3
from __future__ import annotations

import ast
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml

from app.adapters.snowluma_inbound import normalize_snowluma_event
from qqa_core import PluginHost, PluginRuntime, load_plugin_manifests
from qqa_plugin_sdk import PluginContext, PluginManifest, PluginResult, PluginServices


class BrokenPlugin:
    name = 'broken'
    priority = 1

    def on_message(self, context):
        raise RuntimeError('expected failure')


class ReplyPlugin:
    name = 'reply'
    priority = 2

    def on_message(self, context):
        return PluginResult.reply_('ok', plugin=self.name)


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding='utf-8'))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            found.append(str(node.module or ''))
        elif isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
    return found


def test_runtime_config_has_no_legacy_bridge() -> None:
    manifests = load_plugin_manifests()
    names = [manifest.name for manifest in manifests]
    enabled_names = [manifest.name for manifest in manifests if manifest.enabled]
    assert 'multimodal_companion' in names
    assert 'multimodal_companion' in enabled_names
    assert 'legacy_skills' not in names
    assert len(names) == len(set(names))
    assert len(enabled_names) == len(set(enabled_names))
    assert all(manifest.name and manifest.module for manifest in manifests)
    assert all(not manifest.module.startswith('qq_agent_service.skills') for manifest in manifests)


def test_config_errors_fail_closed() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        missing = root / 'missing.yaml'
        try:
            load_plugin_manifests(missing)
        except FileNotFoundError:
            pass
        else:
            raise AssertionError('missing plugin config must fail closed')

        empty = root / 'empty.yaml'
        empty.write_text('plugins: []\n', encoding='utf-8')
        try:
            load_plugin_manifests(empty)
        except ValueError:
            pass
        else:
            raise AssertionError('empty plugin config must fail closed')


def test_dispatch_failure_isolated_and_runtime_reset_shuts_down() -> None:
    events: list[tuple[str, dict]] = []
    services = PluginServices(logger=lambda event, payload: events.append((event, payload)))
    host = PluginHost(manifests=[], services=services)
    host.plugins = [
        type('Loaded', (), {'instance': BrokenPlugin(), 'name': 'broken', 'priority': 1})(),
        type('Loaded', (), {'instance': ReplyPlugin(), 'name': 'reply', 'priority': 2})(),
    ]
    result = host.dispatch_message(PluginContext(content='x'))
    assert result.reply == 'ok'
    assert any(event == 'plugin_dispatch_error' and payload.get('plugin') == 'broken' for event, payload in events)

    stopped: list[bool] = []
    plugin = type('ShutdownPlugin', (), {'shutdown': lambda self: stopped.append(True)})()
    runtime = PluginRuntime()
    runtime._host = PluginHost(manifests=[], plugins=[
        type('Loaded', (), {'instance': plugin, 'name': 'shutdown', 'priority': 1})()
    ])
    runtime.reset()
    assert stopped == [True]
    assert runtime._host is None


def test_backend_fallbacks_are_disabled() -> None:
    config = yaml.safe_load((ROOT / 'qq_agent_service/config/config.yaml').read_text(encoding='utf-8'))
    model = config['model_backend']
    persistent = config['persistent_backend']
    assert model['mode'] == 'persistent'
    assert model['fallback_to_cli'] is False
    assert persistent['implementation'] == 'node_worker'
    assert persistent['fallback_to_subprocess_worker'] is False
    assert persistent['fallback_to_default_session'] is False
    assert persistent['fallback_to_cli'] is False


def test_outbound_facing_envelope_contract_is_canonical() -> None:
    envelope = normalize_snowluma_event({
        'post_type': 'message',
        'message_type': 'group',
        'group_id': 10001,
        'user_id': 20001,
        'self_id': 30001,
        'message_id': 40001,
        'sender': {'nickname': 'Alice', 'card': 'A', 'role': 'admin'},
        'message': [{'type': 'text', 'data': {'text': 'hello'}}],
    }, 'group')
    assert envelope['direction'] == 'inbound'
    assert envelope['source']['system'] == 'snowluma'
    assert envelope['channel'] == {'platform': 'qq_gateway', 'scene': 'group'}
    assert envelope['conversation_ref']['id'] == '10001'
    assert envelope['content']['text'] == 'hello'
    assert envelope['metadata']['sender_role'] == 'admin'


def test_core_webhook_delegates_provider_admission_to_adapter_runtime() -> None:
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    inbound = next(
        node for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.AsyncFunctionDef) and node.name == '_adapter_webhook'
    )
    inbound_source = ast.get_source_segment(source, inbound) or ''
    assert 'QQ_ADAPTER_RUNTIME.admit_inbound(' in inbound_source
    assert 'QQ_ADAPTER_RUNTIME.normalize_admitted_event(' in inbound_source
    assert 'validate_inbound_account(' not in inbound_source
    assert 'is_stale_replay_message(' not in inbound_source
    assert not (ROOT / 'app' / 'envelope.py').exists()
    assert not (ROOT / 'bridge' / 'envelope.py').exists()


def test_core_qqbot_webhook_delegates_provider_ingress_to_adapter_runtime() -> None:
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    inbound = next(
        node for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.AsyncFunctionDef) and node.name == 'qqbot_webhook'
    )
    inbound_source = ast.get_source_segment(source, inbound) or ''
    assert 'QQ_ADAPTER_RUNTIME.handle_qqbot_inbound(' in inbound_source
    for retired in (
        'load_qqbot_adapter_config', 'is_qqbot_self', 'qqbot_onebot_overlap_suppression',
        'qqbot_payload_to_snowluma', 'QQBotUserIdentityUnresolved', 'asyncio.create_task',
    ):
        assert retired not in inbound_source


def test_public_runtime_packages_stay_transport_neutral() -> None:
    forbidden = ('app', 'qq_agent_service', 'plugins')
    for package in ('qqa_core', 'qqa_plugin_sdk'):
        for path in (ROOT / package).glob('*.py'):
            imports = _imports(path)
            assert not any(name == prefix or name.startswith(prefix + '.') for name in imports for prefix in forbidden), path


def test_production_router_uses_core_directly() -> None:
    imports = _imports(ROOT / 'qq_agent_service/app/router.py')
    assert 'qq_agent_service.app.plugin_dispatch' in imports
    assert 'qq_agent_service.skills.router' not in imports
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    dispatch_source = (ROOT / 'qq_agent_service/app/plugin_dispatch.py').read_text(encoding='utf-8')
    assert '_PLUGIN_RUNTIME = PluginRuntime' not in source
    assert dispatch_source.count('_PLUGIN_RUNTIME = PluginRuntime') == 1
    assert 'skill_route(' not in source


if __name__ == '__main__':
    test_runtime_config_has_no_legacy_bridge()
    test_config_errors_fail_closed()
    test_dispatch_failure_isolated_and_runtime_reset_shuts_down()
    test_backend_fallbacks_are_disabled()
    test_outbound_facing_envelope_contract_is_canonical()
    test_core_webhook_delegates_provider_admission_to_adapter_runtime()
    test_core_qqbot_webhook_delegates_provider_ingress_to_adapter_runtime()
    test_public_runtime_packages_stay_transport_neutral()
    test_production_router_uses_core_directly()
    print('OK: Stage 10 core cleanup gate passed')
