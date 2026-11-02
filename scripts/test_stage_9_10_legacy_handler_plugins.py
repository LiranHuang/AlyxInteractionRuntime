#!/usr/bin/env python3
from __future__ import annotations

import importlib
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from alyx_plugin_runtime.plugin_host import load_plugin_manifests
from alyx_plugin_sdk import PluginContext, PluginServices
SPECS = [
    ('all_members_counter', 'AllMembersCounterPlugin'),
    ('join_request_admin', 'JoinRequestAdminPlugin'),
    ('group_card_audit', 'GroupCardAuditPlugin'),
    ('ping', 'PingPlugin'),
    ('summarize', 'SummarizePlugin'),
]
EXPECTED_TAIL = [name for name, _ in SPECS] + ['help', 'join_workflows', 'non_at_business', 'interaction_trigger', 'moderation']


@pytest.fixture(scope='module')
def runtime_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp_path = tmp_path_factory.mktemp('air-runtime')
    root = tmp_path / 'runtime'
    root.mkdir()
    (root / 'alyx-runtime.runtime-config.yaml').write_text(
        (ROOT / 'alyx_interaction_runtime' / 'config' / 'config.yaml').read_text(encoding='utf-8'),
        encoding='utf-8',
    )
    (root / 'plugins.yaml').write_text(
        (ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml').read_text(encoding='utf-8'),
        encoding='utf-8',
    )
    (root / 'alyx-runtime.bridge.yaml').write_text('inbound: {}\noutbound: {}\n', encoding='utf-8')
    (root / 'snowluma.yaml').write_text('adapter: snowluma\n', encoding='utf-8')
    previous_runtime = os.environ.get('ALYX_RUNTIME_ROOT')
    previous_state = os.environ.get('ALYX_STATE_ROOT')
    os.environ['ALYX_RUNTIME_ROOT'] = str(root)
    os.environ['ALYX_STATE_ROOT'] = str(tmp_path / 'state')
    try:
        yield root
    finally:
        if previous_runtime is None:
            os.environ.pop('ALYX_RUNTIME_ROOT', None)
        else:
            os.environ['ALYX_RUNTIME_ROOT'] = previous_runtime
        if previous_state is None:
            os.environ.pop('ALYX_STATE_ROOT', None)
        else:
            os.environ['ALYX_STATE_ROOT'] = previous_state


def test_configured_plugins_replace_legacy_handlers(runtime_root: Path) -> None:
    names = [manifest.name for manifest in load_plugin_manifests(runtime_root / 'plugins.yaml')]
    assert len(names) == len(set(names))
    assert [name for name in names if name in EXPECTED_TAIL] == EXPECTED_TAIL
    assert 'legacy_skills' not in names


def test_old_skill_aliases_are_removed() -> None:
    skills_root = ROOT / 'alyx_interaction_runtime' / 'skills'
    assert not skills_root.exists()
    for name, _ in SPECS:
        assert not (skills_root / f'{name}.py').exists()


def test_each_plugin_claims_its_runtime_result(runtime_root: Path) -> None:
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


def test_state_paths_stay_under_instance_state_root(runtime_root: Path) -> None:
    state_root = Path(os.environ['ALYX_STATE_ROOT']).resolve()
    service_root = ROOT / 'alyx_interaction_runtime'
    assert importlib.import_module('plugins.all_members_counter.runtime').STATE_DIR == state_root / 'all_members_counter'
    assert importlib.import_module('plugins.join_workflows.review').STATE_DIR == state_root / 'join_request'
    admin_source = (ROOT / 'plugins' / 'join_request_admin' / 'runtime.py').read_text(encoding='utf-8')
    assert 'STATE_DIR' not in admin_source
    assert importlib.import_module('plugins.group_card_audit.runtime').STATE_DIR == state_root / 'group_card_audit'
    assert importlib.import_module('plugins.economy.group_level_quota').STATE_DIR == state_root / 'plugins' / 'economy' / 'group_level_quota'
    assert not (ROOT / 'plugins' / 'group_level' / '__init__.py').exists()
    assert not (service_root / 'app' / 'group_level_quota.py').exists()


def test_group_card_audit_command_grammar_is_not_duplicated_in_router() -> None:
    router_source = (ROOT / 'alyx_interaction_runtime' / 'app' / 'router.py').read_text(encoding='utf-8')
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
    test_state_paths_stay_under_instance_state_root()
    test_group_card_audit_command_grammar_is_not_duplicated_in_router()
    print('OK: Stage 9.10 legacy handlers migrated to canonical plugins')
