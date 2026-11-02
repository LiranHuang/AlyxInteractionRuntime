from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from alyx_interaction_runtime.app.conversation_archive import (
    ARCHIVE_CONTRACT,
    archive_admitted_message,
    archive_path_for_envelope,
    find_group_archive_files,
    read_archive_records,
)


def _envelope(
    *,
    account_id: str = '10001',
    scene: str = 'group',
    conversation_id: str = '20001',
    user_id: str = '30001',
    message_id: str = '40001',
    event_time: int = 1793577600,
    text: str = 'archive test',
) -> dict:
    return {
        'message_id': message_id or 'generated-id',
        'source': {'system': 'snowluma', 'route_key': 'qq.group.message'},
        'channel': {'platform': 'qq_gateway', 'scene': scene},
        'account_ref': {'account_id': account_id, 'self_id': account_id},
        'user_ref': {'id': user_id, 'display_name': f'user-{user_id}'},
        'conversation_ref': {'id': conversation_id},
        'content': {'text': text},
        'message_segments': [{'type': 'text', 'data': {'text': text}}],
        'media': {'images': [], 'audio': [], 'files': []},
        'quoted_message_id': '',
        'timestamp': '2026-11-02T00:00:00+00:00',
        'metadata': {
            'raw_message_id': message_id,
            'snowluma_event_time': event_time,
            'sender_nickname': f'user-{user_id}',
            'sender_card': '',
            'sender_role': 'member',
            'raw_message': text,
            'transport': 'snowluma',
            'ingress_transport': 'snowluma',
            'explicitly_mentioned': False,
        },
    }


class ConversationArchiveTests(unittest.TestCase):
    def test_daily_file_is_idempotent_and_keeps_multiple_messages(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = _envelope(message_id='11')
            second = _envelope(message_id='12', text='second')
            first_result = archive_admitted_message(first, root=root)
            duplicate_result = archive_admitted_message(first, root=root)
            second_result = archive_admitted_message(second, root=root)

            self.assertTrue(first_result['written'])
            self.assertTrue(duplicate_result['duplicate'])
            self.assertTrue(second_result['written'])
            self.assertEqual(first_result['path'], second_result['path'])
            records = read_archive_records([first_result['path']])
            self.assertEqual(['11', '12'], [item['raw_message_id'] for item in records])
            self.assertTrue(all(item['contract'] == ARCHIVE_CONTRACT for item in records))

    def test_group_private_and_accounts_are_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            group = _envelope(account_id='10001', scene='group', conversation_id='20001')
            private = _envelope(account_id='10001', scene='private', conversation_id='30001')
            other_account = _envelope(account_id='10002', scene='group', conversation_id='20001')
            paths = {
                archive_path_for_envelope(group, root=root),
                archive_path_for_envelope(private, root=root),
                archive_path_for_envelope(other_account, root=root),
            }
            self.assertEqual(3, len(paths))
            self.assertIn('group', archive_path_for_envelope(group, root=root).parts)
            self.assertIn('private', archive_path_for_envelope(private, root=root).parts)

    def test_missing_raw_id_uses_stable_event_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            message = _envelope(message_id='')
            first = archive_admitted_message(message, root=root)
            second = archive_admitted_message(message, root=root)
            self.assertTrue(first['written'])
            self.assertTrue(second['duplicate'])

    def test_group_file_discovery_is_date_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = archive_admitted_message(_envelope(), root=root)
            record = read_archive_records([result['path']])[0]
            day = record['event_date']
            found = find_group_archive_files(['20001'], date_from_iso(day), date_from_iso(day), account_id='10001', root=root)
            self.assertEqual(Path(result['path']), found['20001'][day])

    def test_weekly_reader_uses_only_active_account_archive(self) -> None:
        with tempfile.TemporaryDirectory() as runtime_temp, tempfile.TemporaryDirectory() as temp:
            runtime_root = Path(runtime_temp)
            (runtime_root / 'alyx-runtime.runtime-config.yaml').write_text(
                'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
                encoding='utf-8',
            )
            (runtime_root / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
            (runtime_root / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
            (runtime_root / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
            (runtime_root / 'openclaw.json').write_text('{}\n', encoding='utf-8')
            (runtime_root / 'openclaw').write_text('', encoding='utf-8')
            with patch.dict(os.environ, {
                'ALYX_RUNTIME_ROOT': str(runtime_root),
                'OPENCLAW_CONFIG_PATH': str(runtime_root / 'openclaw.json'),
                'OPENCLAW_BIN': str(runtime_root / 'openclaw'),
            }):
                from plugins.weekly_legion_report import runtime

            base = Path(temp)
            archive_root = base / 'archive'
            archive_admitted_message(
                _envelope(conversation_id='20001', event_time=1793487600, message_id='31'),
                root=archive_root,
            )
            with (
                patch.object(runtime, 'conversation_archive_root', return_value=archive_root),
                patch.object(runtime, 'active_snowluma_account_id', return_value='10001'),
                patch.object(runtime, '_weekly_allowed_group_ids', return_value={'20001'}),
            ):
                window = runtime._weekly_group_memory_window('2026-W45', '20001')
                paths = [Path(value) for value in window['files']]
                self.assertTrue(any(path.suffix == '.jsonl' for path in paths))
                counters = runtime._weekly_group_memory_counters(window)
                self.assertEqual(1, counters['message_count'])


def date_from_iso(value: str):
    from datetime import date

    return date.fromisoformat(value)


if __name__ == '__main__':
    unittest.main()
