#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from plugins.join_workflows import division_join_notice as notice


class Bridge:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def send_group_reply(self, group_id: str, text: str, **kwargs):
        self.calls.append({'group_id': group_id, 'text': text, **kwargs})
        return {'success': True}


def test_notice_is_plugin_owned_and_deduplicated() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        old_index, old_state = notice.IDENTITY_INDEX_PATH, notice.STATE_PATH
        notice.IDENTITY_INDEX_PATH = root / 'index.json'
        notice.STATE_PATH = root / 'notices.json'
        try:
            notice.IDENTITY_INDEX_PATH.write_text(json.dumps({'index': {'x': {'members': [{'user_id': 'leader-1', 'card': 'A团长'}]}}}), encoding='utf-8')
            bridge = Bridge()
            payload = dict(framework=bridge, group_id='894271601', user_id='user-1', text='查到了喵：\nPlayer_1 / 数据够A团线', task_type='newcomer_joined', source='test')
            result = notice.maybe_notify_division_leader(**payload)
            assert result['sent'] is True and result['division'] == 'A团'
            assert len(bridge.calls) == 1
            call = bridge.calls[0]
            assert call['group_id'] == '469117293' and call['source'] == 'division_join_notice'
            assert call['mention_user_ids'] == ['leader-1'] and call['dedupe_ttl_seconds'] == 6 * 60 * 60
            assert notice.maybe_notify_division_leader(**payload)['reason'] == 'duplicate'
            assert len(bridge.calls) == 1
            assert notice.maybe_notify_division_leader(framework=bridge, group_id='other', user_id='u', text=payload['text'], task_type='newcomer_joined')['reason'] == 'not_external_group'
        finally:
            notice.IDENTITY_INDEX_PATH, notice.STATE_PATH = old_index, old_state


def test_core_has_no_direct_notice_owner() -> None:
    root = Path(__file__).resolve().parents[1]
    mirror = (root / 'qq_agent_service/app/qqma_session_mirror.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.division_join_notice' not in mirror
    assert 'join_workflows.division_join_notice.v1' in mirror
    assert not (root / 'qq_agent_service/app/division_join_notice.py').exists()
    source = (root / 'plugins/join_workflows/division_join_notice.py').read_text(encoding='utf-8')
    assert 'outbound_service' not in source


if __name__ == '__main__':
    test_notice_is_plugin_owned_and_deduplicated()
    test_core_has_no_direct_notice_owner()
    print('OK: division join notice plugin migration passed')
