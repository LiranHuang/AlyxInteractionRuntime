from __future__ import annotations

import time

from plugins.non_at_business import runtime as non_at
from alyx_interaction_runtime.app import outbound_service as outbound
from alyx_plugin_runtime.plugin_host import PluginHost
from alyx_plugin_sdk import PluginManifest, PluginServices


def test_wotb_non_at_handler_timing_events():
    events = []

    class WotbPlugin:
        def on_message(self, _context):
            return {'handled': True, 'reply': 'ok'}

    host = PluginHost([
        PluginManifest(name='wotb', module='plugins.wotb', config={'non_at_handler': {
            'handler_id': 'wotb', 'order': 1, 'dispatch': 'message',
            'source': 'wotb_non_at', 'reason': 'wotb_non_at',
            'mention_sender': True, 'extract_leading_mentions': False,
            'media_first': False, 'timing_audit_prefix': 'wotb_non_at',
        }}),
    ], services=PluginServices(logger=lambda event_type, payload: events.append((event_type, payload))))
    host.get_plugin = lambda name: WotbPlugin() if name == 'wotb' else None
    context = {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'message_id': 'm1',
        '_ingress_started_at': time.time() - 1,
        '_framework_audit': lambda event_type, **payload: events.append((event_type, payload)),
    }
    result = non_at.route('我的战绩', context, selector=host.dispatch_configured_non_at_handlers)
    assert result and result.get('handled') is True
    assert result.get('_handler_elapsed_ms') is not None
    names = [name for name, _payload in events]
    assert names.count('wotb_non_at_handler_entry') == 1
    assert names.count('wotb_non_at_handler_exit') == 1
    exit_payload = dict(next(payload for name, payload in events if name == 'wotb_non_at_handler_exit'))
    assert exit_payload['handled'] is True
    assert isinstance(exit_payload['handler_elapsed_ms'], int)
    assert exit_payload['elapsed_since_ingress_ms'] >= 0


def test_outbound_and_snowluma_timing_fields_are_preserved():
    old_client = outbound.get_snowluma_client
    old_audit = outbound.audit
    events = []

    class FakeClient:
        @staticmethod
        def effective_runtime():
            return 'snowluma'

        def send_group_segments(self, group_id, segments, **_kwargs):
            return {'ok': True, 'status_code': 200, 'duration_ms': 7, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': 'reply-1'}}}

        def send_group_msg(self, group_id, message, **_kwargs):
            return {'ok': True, 'status_code': 200, 'duration_ms': 5, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': 'reply-2'}}}

    try:
        outbound.get_snowluma_client = lambda: FakeClient()
        outbound.audit = lambda event_type, **payload: events.append((event_type, payload))
        result = outbound.send_group_text(
            '1072756612',
            'ok',
            source='wotb_non_at',
            context={
                'inbound_message_id': 'm1',
                'non_at_handler': 'wotb',
                '_ingress_started_at': time.time() - 1,
                '_handler_elapsed_ms': 123,
            },
            mention_sender=True,
            mention_user_ids=['534612161'],
        )
    finally:
        outbound.get_snowluma_client = old_client
        outbound.audit = old_audit
    assert result['success'] is True
    assert result['transport'] == 'snowluma'
    assert result['transport_duration_ms'] == 7
    assert 'snowluma_duration_ms' not in result
    assert result['outbound_elapsed_ms'] >= 0
    assert result['handler_elapsed_ms'] == 123
    assert result['elapsed_since_ingress_ms'] >= 0
    attempts = [payload for name, payload in events if name == 'outbound_segments_send_attempt']
    assert len(attempts) == 1
    assert attempts[0]['inbound_message_id'] == 'm1'
    assert attempts[0]['non_at_handler'] == 'wotb'
    assert attempts[0]['handler_elapsed_ms'] == 123


if __name__ == '__main__':
    test_wotb_non_at_handler_timing_events()
    test_outbound_and_snowluma_timing_fields_are_preserved()
    print('OK: WOTB timing instrumentation verified')
