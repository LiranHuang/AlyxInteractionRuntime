#!/usr/bin/env python3
from __future__ import annotations

import ast
import importlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alyx_plugin_runtime import build_default_plugin_host
from alyx_plugin_sdk import PluginContext

EXPECTED_TAIL = [
    'join_workflows', 'non_at_business', 'interaction_trigger', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin',
]


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding='utf-8'))
    values: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            values.append(str(node.module or ''))
        elif isinstance(node, ast.Import):
            values.extend(alias.name for alias in node.names)
    return values


def test_pluginization_completion_gate() -> None:
    host = build_default_plugin_host()
    host.load()
    names = [loaded.name for loaded in host.plugins]
    assert names[-len(EXPECTED_TAIL):] == EXPECTED_TAIL
    assert 'legacy_skills' not in names

    main_imports = _imports(ROOT / 'app/main.py')
    assert not any(name.startswith('alyx_interaction_runtime.skills') for name in main_imports)

    for path in (ROOT / 'plugins').glob('*/*.py'):
        assert not any(name.startswith('alyx_interaction_runtime.skills') for name in _imports(path)), path

    backend_source = (ROOT / 'alyx_interaction_runtime/app/openclaw_persistent_backend.py').read_text(encoding='utf-8')
    assert 'assemble_qqma_tick_memory_prompt' not in backend_source
    assert 'mark_l1_prompt_injected_everywhere' not in backend_source
    assert not (ROOT / 'alyx_interaction_runtime' / 'skills').exists()
    assert not (ROOT / 'plugins' / 'legacy_skills').exists()
    for alias in (
        ROOT / 'alyx_interaction_runtime' / 'app' / 'meme_learning.py',
        ROOT / 'alyx_interaction_runtime' / 'app' / 'qqma_moderation_actions.py',
        ROOT / 'alyx_interaction_runtime' / 'app' / 'qqma_proactive_scheduler.py',
        ROOT / 'alyx_interaction_runtime' / 'app' / 'spam_guard.py',
    ):
        assert not alias.exists(), alias

    memory_service_source = (ROOT / 'plugins/memory/service.py').read_text(encoding='utf-8')
    assert 'mark_l1_prompt_injected' not in memory_service_source
    assert 'assemble_unread_instruction_prompt' not in memory_service_source

    assert callable(importlib.import_module('plugins.weekly_legion_report.runtime').start_background_workflows)
    assert callable(importlib.import_module('plugins.wotb.runtime').start_news_watcher)

    result = host.dispatch_message(PluginContext.from_legacy('help', {
        'scene': 'group',
        'group_id': '469117293',
        'user_id': '534612161',
        'message_id': 'stage-9-13-help-probe',
    }))
    assert result.plugin == 'help'
    assert result.type.value == 'REPLY'


if __name__ == '__main__':
    test_pluginization_completion_gate()
    print('OK: Stage 9.13 pluginization completion gate passed')
