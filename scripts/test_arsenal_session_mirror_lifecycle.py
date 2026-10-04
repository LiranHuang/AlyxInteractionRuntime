from __future__ import annotations

import time
from unittest.mock import patch

from qq_agent_service.app import qqma_session_mirror as mirror


def test_arsenal_terminal_is_lifecycle_only_and_notifies_coordinator() -> None:
    route = {
        'route_key': 'private:operator',
        'session_id': 'agent:qqmanageragent:arsenal-catalog-update-v2',
        'scene': 'private',
        'user_id': 'operator',
        'active_run_ids': ['turn-1'],
        'qqma_poll_until_ms': int(time.time() * 1000) + 60_000,
        'qqma_poll_state': 'pending',
        'qqma_typing_until_ms': int(time.time() * 1000) + 30_000,
        'last_seen_timestamp_ms': 0,
        'last_seen_output_ids': [],
    }
    output = {
        'id': 'output-1',
        'timestamp_ms': int(time.time() * 1000),
        'output_type': 'assistant',
        'run_id': 'turn-1',
        'text': 'catalog update complete',
    }
    with (
        patch.object(mirror, '_post_json', return_value={'outputs': [output]}),
        patch.object(mirror, 'turn_for_run', return_value={
            'run_id': 'turn-1',
            'session_id': route['session_id'],
            'task_type': 'arsenal_catalog_update_dispatch',
            'submitted_at_ms': output['timestamp_ms'] - 1000,
        }),
        patch.object(mirror, '_is_visible_interim_output', return_value=False),
        patch.object(mirror, '_complete_terminal_route_runs') as complete,
        patch.object(mirror, '_mark_terminal_output_seen'),
        patch.object(mirror, '_send_private_typing_status') as typing,
        patch.object(mirror, 'send_private_reply') as private_reply,
        patch.object(mirror.arsenal_session_lifecycle, 'mark_final_delivered') as delivered,
        patch.object(mirror.arsenal_session_lifecycle, 'notify_coordinator') as notify,
    ):
        handled = mirror._scan_route(route, worker_url='http://worker.invalid')

    assert handled == 1
    complete.assert_called_once_with(
        route['route_key'], ['turn-1'], status='final_delivered', output_id='output-1')
    delivered.assert_called_once_with('turn-1', terminal_output_id='output-1')
    notify.assert_called_once_with()
    typing.assert_not_called()
    private_reply.assert_not_called()
