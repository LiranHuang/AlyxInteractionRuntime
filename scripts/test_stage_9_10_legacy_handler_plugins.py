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
    ('pdf_reader', 'PdfReaderPlugin'),
    ('ping', 'PingPlugin'),
    ('summarize', 'SummarizePlugin'),
]
EXPECTED_TAIL = [name for name, _ in SPECS] + ['help', 'join_workflows', 'non_at_business', 'proactive', 'moderation']


def test_configured_plugins_replace_legacy_handlers() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    names = [loaded.name for loaded in host.plugins]
    assert len(names) == len(set(names))
    assert [name for name in names if name in EXPECTED_TAIL] == EXPECTED_TAIL
    assert 'legacy_skills' not in names


def test_old_skill_aliases_are_removed() -> None:
    skills_root = ROOT / 'qq_agent_service' / 'skills'
    assert not skills_root.exists()
    for name, _ in SPECS:
        assert not (skills_root / f'{name}.py').exists()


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
    assert importlib.import_module('plugins.join_workflows.review').STATE_DIR == service_root / 'state' / 'join_request'
    admin_source = (ROOT / 'plugins' / 'join_request_admin' / 'runtime.py').read_text(encoding='utf-8')
    assert 'STATE_DIR' not in admin_source
    assert importlib.import_module('plugins.group_card_audit.runtime').STATE_DIR == service_root / 'state' / 'group_card_audit'
    assert importlib.import_module('plugins.economy.group_level_quota').STATE_DIR == service_root / 'state' / 'group_level_quota'
    assert not (ROOT / 'plugins' / 'group_level' / '__init__.py').exists()
    assert not (service_root / 'app' / 'group_level_quota.py').exists()
    assert importlib.import_module('plugins.pdf_reader.runtime').STATE_DIR == service_root / 'state' / 'pdf_ingest'


def test_group_card_audit_command_grammar_is_not_duplicated_in_router() -> None:
    router_source = (ROOT / 'qq_agent_service' / 'app' / 'router.py').read_text(encoding='utf-8')
    runtime_source = (ROOT / 'plugins' / 'group_card_audit' / 'runtime.py').read_text(encoding='utf-8')
    assert 'GROUP_CARD_AUDIT_COMMANDS' not in router_source
    assert 'def _is_group_card_audit_command(' not in router_source
    assert 'def _is_leader_or_above(' not in router_source
    assert 'allow_group_card_audit_bypass' not in router_source
    assert 'allow_help_bypass' not in router_source
    for command in ('检查群名片格式', '预览群名片整改', '检查本群名片', '执行群名片整改', '标记不规范群名片', '回滚上次群名片整改'):
        assert command in runtime_source


if __name__ == '__main__':
    test_configured_plugins_replace_legacy_handlers()
    test_old_skill_aliases_are_removed()
    test_each_plugin_claims_its_runtime_result()
    test_state_paths_stay_under_original_service_tree()
    test_group_card_audit_command_grammar_is_not_duplicated_in_router()
    print('OK: Stage 9.10 legacy handlers migrated to canonical plugins')
