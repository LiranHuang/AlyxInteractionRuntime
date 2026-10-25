#!/usr/bin/env python3
from __future__ import annotations

import importlib
import json
import time
from pathlib import Path


def run() -> dict:
    m = importlib.import_module('app.main')
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}
    logs: list[tuple[str, dict]] = []
    handled: list[dict] = []
    fresh_request_id = int(time.time() * 1_000_000)
    stale_request_id = int((time.time() - 14 * 24 * 60 * 60) * 1_000_000)

    def audit(evt: str, payload: dict) -> None:
        logs.append((str(evt), dict(payload or {})))

    class Client:
        def call_background_api(self, action: str, payload: dict, timeout: int = 12) -> dict:
            assert action == 'get_group_system_msg'
            return {
                'ok': True,
                'status_code': 200,
                'body': {
                    'status': 'ok',
                    'retcode': 0,
                    'data': {
                        'join_requests': [
                            {
                                'request_id': fresh_request_id,
                                'invitor_uin': 2598066179,
                                'group_id': 111840729,
                                'message': '问题：所在分团+游戏昵称\n答案：hhc goddeity',
                                'checked': False,
                                'requester_nick': '探路者',
                            },
                            {
                                'request_id': 1779000000000,
                                'invitor_uin': 743269882,
                                'group_id': 894271601,
                                'message': '答案：old checked request',
                                'checked': True,
                            },
                            {
                                'request_id': stale_request_id,
                                'invitor_uin': 2922134687,
                                'group_id': 111840729,
                                'message': '问题：所在分团+游戏昵称\n答案：HHC\nm1z_1m',
                                'checked': False,
                            },
                        ]
                    },
                },
            }

    orig_client = m.get_snowluma_client
    orig_enabled = m.is_feature_enabled
    orig_decision = m._join_workflows_group_add_request_decision
    orig_status_lookup = m._join_workflows_processed_status
    orig_audit = m.audit
    try:
        m.get_snowluma_client = lambda: Client()
        m.is_feature_enabled = lambda group_id, feature: str(group_id) == '111840729' and feature in {'join_request_review', 'join_request_auto_approve'}
        m.audit = audit
        m._join_workflows_processed_status = lambda _flag: ('available', '')

        def decision(event: dict):
            handled.append(dict(event))
            return {'accepted': True, 'handled': True, 'status': 'approved'}

        m._join_workflows_group_add_request_decision = decision
        result = m.poll_snowluma_system_join_requests_once()
        assert result == {'ok': True, 'polled': 3, 'handled': 1, 'skipped': 2}, result
        assert len(handled) == 1, handled
        event = handled[0]
        assert event['post_type'] == 'request'
        assert event['request_type'] == 'group'
        assert event['sub_type'] == 'add'
        assert event['group_id'] == '111840729'
        assert event['user_id'] == '2598066179'
        assert event['flag'] == str(fresh_request_id)
        assert 'hhc goddeity' in event['comment']
        assert any(evt == 'join_request_system_poll_dispatch_started' for evt, _ in logs), logs
        assert any(evt == 'join_request_system_poll_row_skipped' and p.get('reason') == 'stale_request_id' and p.get('flag') == str(stale_request_id) for evt, p in logs), logs
        m._join_workflows_group_add_request_decision = lambda _event: None
        unavailable = m.poll_snowluma_system_join_requests_once()
        assert unavailable == {'ok': True, 'polled': 3, 'handled': 0, 'skipped': 3}, unavailable
        assert any(evt == 'join_request_system_poll_plugin_unavailable' and p.get('flag') == str(fresh_request_id) for evt, p in logs), logs
        m._join_workflows_group_add_request_decision = decision
        m._join_workflows_processed_status = lambda _flag: ('unavailable', '')
        unavailable_lookup = m.poll_snowluma_system_join_requests_once()
        assert unavailable_lookup == {'ok': True, 'polled': 3, 'handled': 0, 'skipped': 3}, unavailable_lookup
        assert any(evt == 'join_request_system_poll_plugin_unavailable' and p.get('operation') == 'processed_status' and p.get('flag') == str(fresh_request_id) for evt, p in logs), logs
        source = Path(m.__file__).read_text(encoding='utf-8')
        start = source.index('def poll_snowluma_system_join_requests_once()')
        end = source.index('\n\ndef _system_request_poll_loop()', start)
        poll_source = source[start:end]
        assert "_plugin_route_service('join_workflows')" not in poll_source
        assert '.handle_group_add_request(' not in poll_source
        assert 'processed_requests.json' not in poll_source
        out['tests_passed'] += 1
    except Exception as exc:
        out['tests_failed'] += 1
        out['failed_tests'].append({'name': 'system_poll_fallback_dispatch', 'error': str(exc)})
    finally:
        m.get_snowluma_client = orig_client
        m.is_feature_enabled = orig_enabled
        m._join_workflows_group_add_request_decision = orig_decision
        m._join_workflows_processed_status = orig_status_lookup
        m.audit = orig_audit
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
