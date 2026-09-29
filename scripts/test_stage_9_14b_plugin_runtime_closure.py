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


def test_active_ingress_has_no_direct_route_runtime_owner() -> None:
    targets = [
        ROOT / 'app/main.py',
        ROOT / 'qq_agent_service/app/router.py',
        ROOT / 'plugins/non_at_business/runtime.py',
    ]
    forbidden = ('plugins.wotb.runtime', 'plugins.team_match.runtime', 'plugins.arsenal.runtime')
    for path in targets:
        source = path.read_text(encoding='utf-8')
        tree = ast.parse(source)
        imports = [
            node.module or ''
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        ]
        assert not any(name.startswith(forbidden) for name in imports), path
        assert 'get_help_reply' not in source and 'parse_help_command' not in source, path


if __name__ == '__main__':
    test_target_load_then_full_load_is_once_and_priority_ordered()
    test_active_ingress_has_no_direct_route_runtime_owner()
    print('OK: Stage 9.14b PluginRuntime closure passed')
