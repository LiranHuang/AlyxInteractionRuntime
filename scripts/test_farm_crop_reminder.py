#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))
sys.path.insert(0, str(ROOT))

from plugins.farm import runtime as farm
from plugins.farm.plugin import FarmPlugin
from alyx_plugin_sdk import FrameworkBridge, PluginServices


def test_crop_reminder_registers_current_fields_and_sends_once() -> None:
    original_state = farm.STATE_PATH
    original_lock = farm.LOCK_PATH
    original_bridge = farm._FRAMEWORK_BRIDGE
    try:
        with tempfile.TemporaryDirectory() as tmp:
            farm.STATE_PATH = Path(tmp) / 'farm.json'
            farm.LOCK_PATH = Path(tmp) / 'farm.lock'
            now = farm.beijing_now()
            ready_at = (now - timedelta(seconds=5)).isoformat(timespec='seconds')
            state = {
                'version': 1,
                'global': {},
                'users': {
                    '534612161': {
                        'name': 'LeonYellow',
                        'farm_initialized': True,
                        'fields': [
                            {'slot': 1, 'crop': '土豆', 'seed': '土豆种子', 'planted_at': (now - timedelta(minutes=45)).isoformat(timespec='seconds'), 'ready_at': ready_at},
                            {'slot': 2, 'crop': '土豆', 'seed': '土豆种子', 'planted_at': (now - timedelta(minutes=45)).isoformat(timespec='seconds'), 'ready_at': ready_at},
                        ],
                    }
                },
            }
            farm.STATE_PATH.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
            with farm._StateLock():
                data = farm._load()
                user = data['users']['534612161']
                reply = farm._set_crop_reminder('534612161', user, {'scene': 'group', 'group_id': '111840729'})
                farm._save(data)
            assert '土豆×2' in reply and '本群提醒' in reply

            sent = []
            result = farm.crop_completion_tick(
                now=now,
                send_func=lambda gid, text, **kwargs: sent.append((gid, text, kwargs)) or {'success': True},
            )
            assert result == {'checked': 2, 'due': 2, 'sent': 1, 'failed': 0, 'dry_run': False}
            assert sent[0][0] == '111840729'
            assert '土豆×2已经成熟' in sent[0][1]
            assert sent[0][2]['mention_user_ids'] == ['534612161']

            with farm._StateLock():
                data = farm._load()
                for field in data['users']['534612161']['fields']:
                    field['reminder_sent_at'] = ''
                farm._save(data)
            bridge_sent = []
            bridge = FrameworkBridge(
                feature_config=lambda _feature: {},
                project_root=ROOT,
                service_root=ROOT / 'alyx_interaction_runtime',
                session_key=lambda value: value,
                audit_event=lambda _event, _payload: None,
                preview_text=lambda value, _limit: value,
                safe_group_id=lambda value: value,
                worker_post_json=lambda *_args: {},
                send_group_text=lambda gid, text, **kwargs: bridge_sent.append((gid, text, kwargs)) or {'success': True},
                mark_group_essence=lambda _message_id: {},
            )
            FarmPlugin().setup(PluginServices(framework=bridge))
            assert farm._FRAMEWORK_BRIDGE is bridge
            default_result = farm.crop_completion_tick(now=now)
            assert default_result == {'checked': 2, 'due': 2, 'sent': 1, 'failed': 0, 'dry_run': False}
            assert len(bridge_sent) == 1
            assert bridge_sent[0][0] == '111840729'
            assert '土豆×2已经成熟' in bridge_sent[0][1]
            assert bridge_sent[0][2] == {
                'source': 'farm_crop_complete',
                'context': {'group_id': '111840729', 'owner_id': '534612161', 'fields': ['1', '2']},
                'dedupe_ttl_seconds': 3600,
                'mention_user_ids': ['534612161'],
            }
    finally:
        farm.configure_framework_bridge(original_bridge)
        farm.STATE_PATH = original_state
        farm.LOCK_PATH = original_lock


def test_crop_reminder_failed_send_retries_without_marking_sent() -> None:
    original_state = farm.STATE_PATH
    original_lock = farm.LOCK_PATH
    original_bridge = farm._FRAMEWORK_BRIDGE
    try:
        with tempfile.TemporaryDirectory() as tmp:
            farm.STATE_PATH = Path(tmp) / 'farm.json'
            farm.LOCK_PATH = Path(tmp) / 'farm.lock'
            now = farm.beijing_now()
            state = {
                'version': 1,
                'global': {},
                'users': {
                    '1': {
                        'name': 'tester',
                        'farm_initialized': True,
                        'fields': [{
                            'slot': 1,
                            'crop': '小麦',
                            'seed': '小麦种子',
                            'planted_at': (now - timedelta(minutes=31)).isoformat(timespec='seconds'),
                            'ready_at': (now - timedelta(seconds=5)).isoformat(timespec='seconds'),
                            'reminder_group_id': '111840729',
                            'reminder_user_id': '1',
                            'reminder_requested_at': (now - timedelta(minutes=10)).isoformat(timespec='seconds'),
                            'reminder_sent_at': '',
                        }],
                    }
                },
            }
            farm.STATE_PATH.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
            farm.configure_framework_bridge(None)
            unconfigured = farm.crop_completion_tick(now=now)
            assert unconfigured == {'checked': 1, 'due': 1, 'sent': 0, 'failed': 1, 'dry_run': False}
            assert not farm._load()['users']['1']['fields'][0]['reminder_sent_at']
            failed = farm.crop_completion_tick(now=now, send_func=lambda *_args, **_kwargs: {'success': False})
            assert failed['due'] == 1 and failed['failed'] == 1
            retried = farm.crop_completion_tick(now=now, send_func=lambda *_args, **_kwargs: {'success': True})
            assert retried['due'] == 1 and retried['sent'] == 1
    finally:
        farm.configure_framework_bridge(original_bridge)
        farm.STATE_PATH = original_state
        farm.LOCK_PATH = original_lock


if __name__ == '__main__':
    test_crop_reminder_registers_current_fields_and_sends_once()
    test_crop_reminder_failed_send_retries_without_marking_sent()
    print('farm crop reminder tests passed')
