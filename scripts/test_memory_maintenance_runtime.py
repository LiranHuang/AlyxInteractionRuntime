#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TEST_RUNTIME = tempfile.TemporaryDirectory(prefix='alyx-memory-runtime-test-')
_RUNTIME_ROOT = Path(_TEST_RUNTIME.name) / 'runtime'
_RUNTIME_ROOT.mkdir()
for _name, _content in {
    'alyx-runtime.runtime-config.yaml': 'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    'alyx-runtime.bridge.yaml': 'trigger: {self_id: ""}\n',
    'snowluma.yaml': 'snowluma: {}\n',
    'plugins.yaml': (ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml').read_text(encoding='utf-8'),
}.items():
    (_RUNTIME_ROOT / _name).write_text(_content, encoding='utf-8')
_OPENCLAW_CONFIG = Path(_TEST_RUNTIME.name) / 'openclaw.json'
_OPENCLAW_BIN = Path(_TEST_RUNTIME.name) / 'openclaw'
_OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN.write_text('', encoding='utf-8')
for _key, _value in {
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW_CONFIG),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
}.items():
    os.environ.setdefault(_key, _value)

from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
from plugins.memory import runtime
from plugins.memory.plugin import (
    LIFECYCLE_START_OPERATION,
    LIFECYCLE_STATUS_OPERATION,
    LIFECYCLE_STOP_OPERATION,
    MemoryPlugin,
)
from alyx_plugin_sdk import PluginContext, PluginServices


class _MemoryService:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get_user_recent_context(self, *, user_id: str, limit: int) -> dict:
        return {
            'entries': [
                {'role': 'user', 'user_id': user_id, 'message_id': str(9000 + index), 'text': f'message {index}'}
                for index in range(1, 6)
            ]
        }

    def build_triggered_l2(self, *, item: dict, policy: dict) -> dict:
        self.calls.append('build')
        return {'ok': True, 'l2_inserted': 1, 'l2': {'items_written': 1}}

    def mark_l3_pending(self, state: dict, **_kwargs) -> None:
        self.calls.append('mark_l3')
        state['l3_pending'] = True

    def process_l3_drain(self, data: dict, _now: float, **_kwargs) -> tuple[dict, dict]:
        self.calls.append('l3')
        return data, {'processed': False}

    def process_l2_lifecycle(self, data: dict, _now: float) -> tuple[dict, dict]:
        self.calls.append('l2_lifecycle')
        return data, {'ok': True}

    def process_reliability(self, data: dict, _now: float) -> tuple[dict, dict]:
        self.calls.append('reliability')
        return data, {'ok': True}


def _configure(service: _MemoryService) -> None:
    runtime.configure(
        service_provider=lambda: service,
        identity_provider=lambda: {'2267236706'},
        poll_seconds=1,
    )


def test_memory_runtime_adopts_legacy_state_into_plugin_owned_file(tmp_path: Path) -> None:
    service = _MemoryService()
    _configure(service)
    state_path = tmp_path / 'memory-maintenance.json'
    legacy_path = tmp_path / 'qqma_proactive_scheduler.json'
    legacy_payload = {'memory_build': {
        'queue': {
            '1072756612:10002': {
                'subject_user_id': '10002',
                'group_id': '1072756612',
                'subtype': 'active_mention_reply',
            },
        },
        'cooldowns': {'1072756612:10002': 999.0},
        'ingress_counters': {'group:1072756612': {'count_since_last_candidate': 4}},
    }}
    legacy_path.write_text(json.dumps(legacy_payload), encoding='utf-8')
    with patch.object(runtime, 'STATE_PATH', state_path), patch.object(runtime, 'LEGACY_STATE_PATH', legacy_path):
        result = runtime.evaluate_build_trigger({
            'source_kind': 'model_final',
            'subtype': 'private_direct_reply',
            'route_scene': 'private',
            'reply_text': '记住这件事',
            'evidence': {
                'subject_user_id': '10001',
                'group_id': '',
                'evidence_message_ids': ['9001'],
                'confidence': 0.9,
            },
        }, now=100.0)
    saved = json.loads(state_path.read_text(encoding='utf-8'))
    assert result['enqueued'] == 1
    assert saved['memory_build']['queue'][':10001']['evidence_message_ids'] == ['9001']
    assert '1072756612:10002' not in saved['memory_build']['queue']
    assert saved['memory_build']['cooldowns'] == {}
    assert saved['memory_build']['ingress_counters'] == {}
    assert json.loads(legacy_path.read_text(encoding='utf-8')) == legacy_payload


def test_memory_runtime_owns_drain_and_periodic_maintenance(tmp_path: Path) -> None:
    service = _MemoryService()
    _configure(service)
    state_path = tmp_path / 'memory-maintenance.json'
    state_path.write_text(json.dumps({
        'memory_build': {
            'queue': {
                ':10001': {
                    'subject_user_id': '10001',
                    'group_id': '',
                    'evidence_message_ids': ['9001'],
                    'confidence': 0.9,
                    'subtype': 'private_direct_reply',
                    'source_kind': 'model_final',
                    'route_scene': 'private',
                    'first_enqueued_at': 1.0,
                },
            },
            'cooldowns': {},
            'ingress_counters': {},
            'wake_until_at': 500.0,
            'next_drain_at': 1.0,
        },
    }), encoding='utf-8')
    with patch.object(runtime, 'STATE_PATH', state_path), patch.object(runtime, 'LEGACY_STATE_PATH', tmp_path / 'missing.json'):
        result = runtime.run_once(now=100.0)
    saved = json.loads(state_path.read_text(encoding='utf-8'))
    assert result['memory_build']['processed'] is True
    assert saved['memory_build']['queue'] == {}
    assert service.calls == ['build', 'mark_l3', 'l2_lifecycle', 'reliability']


def test_memory_plugin_owns_lifecycle_and_model_final_event() -> None:
    plugin = MemoryPlugin(config={'scope': {'default': 'enabled'}}, services=PluginServices())
    context = PluginContext.from_legacy('', {
        '_alyx_internal_operation': LIFECYCLE_START_OPERATION,
        '_alyx_internal_payload': {},
    })
    with patch.object(runtime, 'start', return_value={'alive': True}), \
         patch.object(runtime, 'stop', return_value={'alive': False}), \
         patch.object(runtime, 'status', return_value={'alive': True}), \
         patch.object(runtime, 'normalize_evidence', return_value=[{
             'subject_user_id': '10001', 'group_id': '', 'evidence_message_ids': ['9001'], 'confidence': 0.9,
         }]), \
         patch.object(runtime, 'evaluate_build_trigger', return_value={'enqueued': 1}):
        assert plugin.on_message(context).payload['decision']['outcome'] == 'started'
        context.extras['_alyx_internal_operation'] = LIFECYCLE_STATUS_OPERATION
        assert plugin.on_message(context).payload['decision']['outcome'] == 'available'
        context.extras['_alyx_internal_operation'] = LIFECYCLE_STOP_OPERATION
        assert plugin.on_message(context).payload['decision']['outcome'] == 'stopped'
        result = plugin.on_event({
            'event_type': 'air.model_final.v1',
            'payload': {
                'origin': 'air_mcp',
                'reply_text': '记住了',
                'metadata': {'memory_build_evidence': {
                    'subject_user_id': '10001', 'evidence_message_ids': ['9001'], 'confidence': 0.9,
                }},
                'turn': {
                    'task_type': 'direct_reply',
                    'speaker_user_id': '10001',
                    'inbound_message_id': '9001',
                    'reply_delivery': {'direct_bot_mention': False},
                    'route': {'scene': 'private', 'group_id': '', 'user_id': '10001', 'route_key': 'private:10001'},
                },
            },
        })
    assert result.reason == 'model_final_memory_build_checked'
    assert not hasattr(InteractionTriggerPlugin, 'on_event')


def test_memory_manifest_owns_maintenance_lifecycle_and_trigger_does_not() -> None:
    manifests = {
        item['name']: item
        for item in yaml.safe_load(
            (ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml').read_text(encoding='utf-8')
        )['plugins']
    }
    memory = manifests['memory']['config']
    trigger = manifests['interaction_trigger']['config']
    assert memory['lifecycle']['startup']['operation'] == LIFECYCLE_START_OPERATION
    assert memory['lifecycle']['startup']['order'] < trigger['lifecycle']['startup']['order']
    assert memory['lifecycle']['shutdown']['operation'] == LIFECYCLE_STOP_OPERATION
    assert 'memory_maintenance' not in manifests['interaction_trigger']['permissions']

    trigger_plugin = (ROOT / 'plugins' / 'interaction_trigger' / 'plugin.py').read_text(encoding='utf-8')
    trigger_runtime = (ROOT / 'plugins' / 'interaction_trigger' / 'runtime.py').read_text(encoding='utf-8')
    for retired_owner in (
        'air.model_final.v1',
        'evaluate_memory_build_trigger',
        '_process_memory_build_drain',
        'process_l3_drain',
        'process_l2_lifecycle',
        'process_reliability',
    ):
        assert retired_owner not in trigger_plugin
        assert retired_owner not in trigger_runtime


if __name__ == '__main__':
    test_memory_plugin_owns_lifecycle_and_model_final_event()
    print('memory maintenance runtime tests passed')
