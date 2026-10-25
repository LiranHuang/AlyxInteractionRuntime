#!/usr/bin/env python3
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qqa_core import PluginHost
from qqa_plugin_sdk import PluginManifest


def test_target_load_then_full_load_is_once_and_priority_ordered() -> None:
    import qqa_core.plugin_host as host_module

    calls: list[str] = []

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name

        def setup(self, _services) -> None:
            calls.append(self.name)

    original = host_module.importlib.import_module

    class Module:
        pass

    def fake_import(name: str):
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='late', module='late', priority=20),
            PluginManifest(name='target', module='target', priority=10),
            PluginManifest(name='disabled', module='disabled', enabled=False),
        ])
        assert host.get_service('late').name == 'late'
        assert calls == ['late']
        host.load()
        assert calls == ['late', 'target']
        assert [loaded.name for loaded in host.plugins] == ['target', 'late']
        host.load()
        assert calls == ['late', 'target']
    finally:
        host_module.importlib.import_module = original


def test_declared_dependency_loads_before_consumer_regardless_of_manifest_order() -> None:
    import qqa_core.plugin_host as host_module

    calls: list[str] = []

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name
            self.service = self

        def setup(self, services) -> None:
            if self.name == 'consumer':
                assert services.plugin_service('provider').name == 'provider'
            calls.append(self.name)

    original = host_module.importlib.import_module

    class Module:
        pass

    def fake_import(name: str):
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='consumer', module='consumer', priority=10, depends_on=['provider']),
            PluginManifest(name='provider', module='provider', priority=20),
        ])
        assert host.get_service('consumer').name == 'consumer'
        assert calls == ['provider', 'consumer']
        assert [loaded.name for loaded in host.plugins] == ['consumer', 'provider']
    finally:
        host_module.importlib.import_module = original


def test_invalid_dependency_graph_fails_closed() -> None:
    missing = PluginHost([
        PluginManifest(name='consumer', module='consumer', depends_on=['disabled']),
        PluginManifest(name='disabled', module='disabled', enabled=False),
    ])
    try:
        missing.get_service('consumer')
    except RuntimeError as exc:
        assert str(exc) == 'plugin_dependency_unavailable: consumer -> disabled'
    else:
        raise AssertionError('disabled dependency must fail closed')

    cycle = PluginHost([
        PluginManifest(name='first', module='first', depends_on=['second']),
        PluginManifest(name='second', module='second', depends_on=['first']),
    ])
    try:
        cycle.get_service('first')
    except RuntimeError as exc:
        assert str(exc).startswith('plugin_dependency_cycle:')
    else:
        raise AssertionError('dependency cycle must fail closed')


def test_active_ingress_has_no_direct_route_runtime_owner() -> None:
    targets = [
        ROOT / 'app/main.py',
        ROOT / 'qq_agent_service/app/router.py',
        ROOT / 'qq_agent_service/app/qqma_session_mirror.py',
        ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py',
        ROOT / 'qq_agent_service/app/group_identity_gate.py',
        ROOT / 'qq_agent_service/app/asset_market.py',
        ROOT / 'qq_agent_service/app/manager_core.py',
        ROOT / 'qq_agent_service/app/merit_products.py',
        ROOT / 'qq_agent_service/app/reply_normalizer.py',
        ROOT / 'plugins/non_at_business/runtime.py',
    ]
    forbidden = ('plugins.',)
    for path in targets:
        source = path.read_text(encoding='utf-8')
        tree = ast.parse(source)
        imports = [
            node.module or ''
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        ]
        direct_plugin_imports = [name for name in imports if name.startswith(forbidden)]
        typed_error_imports = {
            'plugins.comfyui_wai.plugin', 'plugins.cosyvoice_tts.plugin', 'plugins.acestep_singing.plugin',
        }
        assert not [name for name in direct_plugin_imports if name not in typed_error_imports], path
        if path in {ROOT / 'app/main.py', ROOT / 'qq_agent_service/app/router.py', ROOT / 'plugins/non_at_business/runtime.py'}:
            assert 'get_help_reply' not in source and 'parse_help_command' not in source, path
        assert 'runtime_action(' not in source, path
        assert "'_list_group_members'" not in source, path


def test_auxiliary_plugin_services_expose_only_typed_framework_contracts() -> None:
    from qqa_core import PluginRuntime
    from plugins.group_card_audit import runtime as group_card_runtime
    from plugins.group_card_audit.plugin import GroupCardAuditPlugin
    from plugins.pdf_reader.plugin import PdfReaderPlugin

    assert callable(GroupCardAuditPlugin.parse_group_card)
    assert callable(GroupCardAuditPlugin.list_group_members)
    assert callable(PdfReaderPlugin.extract_context)
    assert not hasattr(GroupCardAuditPlugin, 'runtime_action')
    assert not hasattr(PdfReaderPlugin, 'runtime_action')

    runtime = PluginRuntime()
    original_list_group_members = group_card_runtime._list_group_members
    try:
        group_card_service = runtime.get_service('group_card_audit')
        pdf_service = runtime.get_service('pdf_reader')
        assert group_card_service is not None
        assert pdf_service is not None
        assert group_card_service.parse_group_card('')['valid'] is False
        group_card_runtime._list_group_members = lambda _group_id, refresh=False: ([{'user_id': 'u1'}], '')
        assert group_card_service.list_group_members('g1', refresh=True) == ([{'user_id': 'u1'}], '')
        assert pdf_service.extract_context('ordinary text', {}) is None
    finally:
        group_card_runtime._list_group_members = original_list_group_members
        runtime.reset()


def test_injection_gate_service_exception_stays_closed_before_local_route() -> None:
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    function = next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == '_wotb_gate_for_non_at_injection_command')

    class RaisingWotbService:
        def chat_gate_identity_check(self, _context, _content):
            raise RuntimeError('gate dependency unavailable')

    class InjectionClassifier:
        @staticmethod
        def is_injection_command_text(_content, _context):
            return True

    events: list[str] = []
    namespace = {
        'Any': object,
        'is_feature_enabled': lambda group_id, feature: group_id == 'g1' and feature == 'chat_gate',
        '_plugin_route_service': lambda name: InjectionClassifier() if name == 'niuniu' else (RaisingWotbService() if name == 'wotb' else None),
        'audit': lambda event, payload: events.append(event),
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(ROOT / 'app/main.py'), 'exec'), namespace)
    result = namespace['_wotb_gate_for_non_at_injection_command']('注入命令', {'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'})
    downstream_called = False
    if not bool((result or {}).get('handled')):
        downstream_called = True
    assert result and result['handled'] is True
    assert result['reason'] == 'wotb_service_error_gate_closed'
    assert not downstream_called
    assert 'wotb_chat_gate_before_non_at_injection_failed' in events
    assert 'wotb_service_error_gate_closed' in events


if __name__ == '__main__':
    test_target_load_then_full_load_is_once_and_priority_ordered()
    test_declared_dependency_loads_before_consumer_regardless_of_manifest_order()
    test_invalid_dependency_graph_fails_closed()
    test_active_ingress_has_no_direct_route_runtime_owner()
    test_auxiliary_plugin_services_expose_only_typed_framework_contracts()
    test_injection_gate_service_exception_stays_closed_before_local_route()
    print('OK: Stage 9.14b PluginRuntime closure passed')
