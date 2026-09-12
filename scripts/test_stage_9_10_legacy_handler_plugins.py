#!/usr/bin/env python3
from __future__ import annotations

import importlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qqa_core.plugin_host import build_default_plugin_host
from qqa_plugin_sdk import PluginContext, PluginServices
SPECS = [
    ('image_source_test', 'ImageSourceTestPlugin'),
    ('all_members_counter', 'AllMembersCounterPlugin'),
    ('join_request_admin', 'JoinRequestAdminPlugin'),
    ('group_card_audit', 'GroupCardAuditPlugin'),
    ('group_level', 'GroupLevelPlugin'),
    ('pdf_reader', 'PdfReaderPlugin'),
    ('ping', 'PingPlugin'),
    ('summarize', 'SummarizePlugin'),
]
EXPECTED_TAIL = [name for name, _ in SPECS] + ['help', 'join_workflows', 'non_at_business', 'proactive', 'moderation']


def test_configured_plugins_replace_legacy_handlers() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    names = [loaded.name for loaded in host.plugins]
    assert names[-len(EXPECTED_TAIL):] == EXPECTED_TAIL
    assert 'legacy_skills' not in names


def test_old_skill_imports_are_runtime_aliases() -> None:
    for name, _ in SPECS:
        old = importlib.import_module(f'qq_agent_service.skills.{name}')
        runtime = importlib.import_module(f'plugins.{name}.runtime')
        assert old is runtime


def test_each_plugin_claims_its_runtime_result() -> None:
    ctx = PluginContext(content='stage-9-10-probe', scene='private', user_id='534612161', message_id='stage-9-10-probe')
    for name, class_name in SPECS:
        module = importlib.import_module(f'plugins.{name}.plugin')
        runtime = importlib.import_module(f'plugins.{name}.runtime')
        plugin_class = getattr(module, class_name)
        original = runtime.try_handle
        try:
            runtime.try_handle = lambda content, context=None, owner=name: {'handled': True, 'reply': owner}
            result = plugin_class(config={}, services=PluginServices()).on_message(ctx)
            assert result.type.value == 'REPLY'
            assert result.plugin == name
            assert result.reply == name
        finally:
            runtime.try_handle = original


def test_state_paths_stay_under_original_service_tree() -> None:
    service_root = ROOT / 'qq_agent_service'
    assert importlib.import_module('plugins.image_source_test.runtime').STATE_DIR == service_root / 'state' / 'image_source_tests'
    assert importlib.import_module('plugins.all_members_counter.runtime').STATE_DIR == service_root / 'state' / 'all_members_counter'
    assert importlib.import_module('plugins.join_request_admin.runtime').STATE_DIR == service_root / 'state' / 'join_request'
    assert importlib.import_module('plugins.group_card_audit.runtime').STATE_DIR == service_root / 'state' / 'group_card_audit'
    assert importlib.import_module('plugins.pdf_reader.runtime').STATE_DIR == service_root / 'state' / 'pdf_ingest'


if __name__ == '__main__':
    test_configured_plugins_replace_legacy_handlers()
    test_old_skill_imports_are_runtime_aliases()
    test_each_plugin_claims_its_runtime_result()
    test_state_paths_stay_under_original_service_tree()
    print('OK: Stage 9.10 legacy handlers migrated to canonical plugins')
