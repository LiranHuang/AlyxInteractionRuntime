"""Focused recovery acceptance through AIR's actual webhook and unread owner."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
import json
from pathlib import Path
import runpy
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

_bootstrap = runpy.run_path(str(Path(__file__).with_name('test_weekly_report_qqma_raw_image_parse.py')))
(_bootstrap['_RUNTIME_ROOT'] / 'snowluma.yaml').write_text(
    'snowluma:\n  onebot_base: http://127.0.0.1:1\n'
    '  auth: {enabled: true, header_name: Authorization, token: fixture}\n'
    '  accounts: {default: {self_id: "10001", token: fixture}}\n'
    '  mapping: {group_scene_route: qq_group_default, private_scene_route: qq_friend_default}\n',
    encoding='utf-8',
)

from app import main
from app.adapters.snowluma_inbound import admit_snowluma_inbound
from alyx_interaction_runtime.app import inbound_dedupe_service as dedupe
from alyx_interaction_runtime.app import inbound_recovery as recovery
from alyx_interaction_runtime.app import snowluma_account_runtime as account
from alyx_interaction_runtime.app import snowluma_account_lifecycle as lifecycle
from plugins.interaction_trigger import runtime as unread
from plugins.interaction_trigger.plugin import classify_conversation_trigger


def event(mid, text='message', self_id='10001'):
    return {'post_type': 'message', 'message_type': 'group', 'self_id': self_id,
            'user_id': '20001', 'group_id': '30001', 'message_id': mid,
            'time': time.time(), 'raw_message': text,
            'message': [{'type': 'text', 'data': {'text': text}}], 'sender': {'nickname': 'member'}}


class Fixture:
    def __enter__(self):
        self.stack = ExitStack()
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.store = recovery.PendingInboundStore(self.root / 'pending.sqlite3')
        self.stack.callback(self.store.close)
        self.observed = []
        def observe(_name, payload):
            result = unread.record_group_batch_message(
                group_id=payload['group_id'], user_id=payload['user_id'], message_id=payload['message_id'],
                text=payload['raw_text'], ingress_event_id=payload['ingress_event_id'])
            if result.get('recorded'):
                self.observed.append(payload['message_id'])
        fake_plugins = SimpleNamespace(
            resolve_configured_router_capability=lambda _name, facts: classify_conversation_trigger(facts),
            dispatch_configured_admitted_message_ingress_gates=lambda _body: None,
            dispatch_configured_post_normalization_message_gate=lambda *_args: None,
            dispatch_configured_admitted_message_observers=observe,
            resolve_configured_admitted_message_ingress_router=lambda _context: None,
        )
        self.plugins = fake_plugins
        patches = [
            patch.object(account, 'STATE_PATH', self.root / 'account.json'),
            patch.object(lifecycle, 'STATE_PATH', self.root / 'account.json'),
            patch.object(dedupe, 'STATE_PATH', self.root / 'dedupe.json'),
            patch.object(dedupe, 'audit'), patch.object(main, 'audit'), patch.object(recovery, 'audit'),
            patch.object(unread, 'STATE_PATH', self.root / 'unread.json'),
            patch.object(unread, '_self_user_ids', return_value={'10001'}),
            patch.object(recovery, '_STORE', self.store),
            patch.object(main, 'group_message_access_decision', return_value=(True, '')),
            patch.object(main, '_message_user_reception_gate', return_value=(True, '')),
            patch.object(main, 'archive_admitted_message', return_value={'archived': True}),
            patch.object(main, 'plugin_runtime', return_value=fake_plugins),
        ]
        for p in patches:
            self.stack.enter_context(p)
        adapter = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False).with_inbound_account_validator(account.validate_snowluma_inbound_account)
        self.stack.enter_context(patch.object(main, 'QQ_ADAPTER_RUNTIME', adapter))
        self.state(False)
        return self

    def __exit__(self, *args):
        return self.stack.__exit__(*args)

    def state(self, ready, active='10001', **fields):
        lifecycle.write_state(configured_account_id='10001', active_self_id=active, generation=1,
                              api_ready=ready, reconcile_status='ready' if ready else 'probe_degraded', **fields)

    def post(self, body):
        req = main._internal_json_request(body, path='/api/v1/webhooks/snowluma', headers={'x-alyx-transport': 'snowluma'})
        return json.loads(main._adapter_webhook_sync(req, body, time.time()).body)

    async def drain(self, expected):
        stop = asyncio.Event()
        task = asyncio.create_task(recovery.run_pending_inbound(stop, main.replay_pending_inbound))
        try:
            for _ in range(200):
                if len(self.observed) >= expected:
                    break
                await asyncio.sleep(.01)
            assert len(self.observed) == expected
        finally:
            stop.set()
            await task


def test_outage_buffers_then_replays_four_unread_messages_once_in_order():
    with Fixture() as f:
        for mid, text in [('1', '没有'), ('2', '我爱猫吗。。'), ('3', '你有点爱猫吗？')]:
            assert f.post(event(mid, text))['buffered']
        assert f.post(event('2', '我爱猫吗。。'))['state'] == 'pending'
        assert not f.observed
        f.state(True)
        assert f.post(event('4', '是 是吗？'))['buffered']  # Never overtake the backlog.
        asyncio.run(f.drain(4))
        assert f.observed == ['1', '2', '3', '4']
        assert not f.store.has_pending('10001')
        rows = json.loads((f.root / 'unread.json').read_text())['group_tick_batches']['groups']['30001']['pending']
        assert [r['text'] for r in rows] == ['没有', '我爱猫吗。。', '你有点爱猫吗？', '是 是吗？']
        assert f.post(event('2'))['reason'] == 'inbound_duplicate'
        assert f.observed == ['1', '2', '3', '4']
        assert all(r[0] == '{}' for r in f.store._db.execute("SELECT body FROM pending_inbound WHERE state='completed'"))


def test_restart_and_old_but_durably_received_event_recover_without_stale_drop():
    with Fixture() as f:
        f.post(event('10'))
        head = f.store.head('10001')
        identity = dict(scene='group', user_id='20001', group_id='30001', message_id='10', content='message')
        assert not dedupe.should_suppress_duplicate_inbound(**identity, reservation_id='pending-' + head['event_key'], recover_reservation=True)
        # Process restarted after durable inbox + dedupe reservation, before routing.
        f.store.close()
        f.store = recovery.PendingInboundStore(f.root / 'pending.sqlite3')
        recovery._STORE = f.store
        f.stack.callback(f.store.close)
        f.state(True)
        with patch('app.snowluma_replay_guard.time.time', return_value=time.time() + 600):
            asyncio.run(f.drain(1))
        assert f.observed == ['10']
        # Completed inbox tombstone also survives a new connection.
        other = recovery.PendingInboundStore(f.root / 'pending.sqlite3')
        try:
            assert other.enqueue(event('10'), 1, time.time())['state'] == 'completed'
        finally:
            other.close()


def test_foreign_offline_and_stale_events_are_not_admitted_or_misrouted():
    with Fixture() as f:
        assert f.post(event('20', self_id='10002'))['reason'] == 'snowluma_account_generation_mismatch'
        assert not f.store.has_pending('10002')
        lifecycle.write_state(reconcile_status='snowluma_probe_failed')
        assert f.post(event('21'))['ignored']
        assert not f.store.has_pending('10001')
        f.state(False)
        stale = event('22'); stale['time'] -= 600
        assert f.post(stale)['ignored']
        f.post(event('23'))
        f.state(True, active='10002')
        assert f.store.head('10002') is None and f.store.head('10001')
        assert not main.replay_pending_inbound(f.store.head('10001'))
        assert not f.observed
        f.state(True)
        asyncio.run(f.drain(1))
        assert f.observed == ['23']


def test_replay_failure_retains_original_event_and_exact_reservation_for_retry():
    with Fixture() as f:
        f.post(event('30'))
        f.state(True)
        entry = f.store.head('10001')
        original = f.plugins.dispatch_configured_admitted_message_observers
        f.plugins.dispatch_configured_admitted_message_observers = lambda *_: (_ for _ in ()).throw(RuntimeError('temporary observer failure'))
        try:
            main.replay_pending_inbound(entry)
            raise AssertionError('recovery must not acknowledge an observer failure')
        except RuntimeError as exc:
            assert str(exc) == 'temporary observer failure'
        assert f.store.head('10001')['event_key'] == entry['event_key']
        f.plugins.dispatch_configured_admitted_message_observers = original
        asyncio.run(f.drain(1))
        assert f.observed == ['30']


def test_auth_and_durable_write_failure_cannot_acknowledge_unstored_messages():
    from fastapi import HTTPException
    with Fixture() as f:
        adapter = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(True)
        with patch.object(main, 'QQ_ADAPTER_RUNTIME', adapter):
            try:
                f.post(event('40'))
                raise AssertionError('unauthenticated ingress must be rejected')
            except HTTPException as exc:
                assert exc.status_code == 401
        assert not f.store.has_pending('10001')
        with patch.object(f.store, 'enqueue', side_effect=OSError('disk failure')):
            try:
                f.post(event('41'))
                raise AssertionError('durability failure must propagate to a failed HTTP response')
            except OSError:
                pass
        assert not f.store.has_pending('10001')


def test_online_unhealthy_probe_buffers_but_explicit_offline_does_not():
    with Fixture() as f:
        health = {'online': True, 'good': False}
        def action(name, _payload):
            return {'status': 'ok', 'data': {'user_id': '10001'}} if name == 'get_login_info' else {'status': 'ok', 'data': dict(health)}
        with patch.object(lifecycle, '_action', action):
            state = lifecycle.reconcile_once()
            assert not state['api_ready'] and state['reconcile_status'] == 'probe_degraded'
            assert f.post(event('50'))['buffered']
            health['online'] = False
            state = lifecycle.reconcile_once()
            assert not state['api_ready'] and state['reconcile_status'] == 'snowluma_login_account_unresolved'
            assert f.post(event('51'))['ignored']
            health.update(online=True, good=True)
            lifecycle.reconcile_once()
        asyncio.run(f.drain(1))
        assert f.observed == ['50']


if __name__ == '__main__':
    test_outage_buffers_then_replays_four_unread_messages_once_in_order()
    test_restart_and_old_but_durably_received_event_recover_without_stale_drop()
    test_foreign_offline_and_stale_events_are_not_admitted_or_misrouted()
    test_replay_failure_retains_original_event_and_exact_reservation_for_retry()
    test_auth_and_durable_write_failure_cannot_acknowledge_unstored_messages()
    test_online_unhealthy_probe_buffers_but_explicit_offline_does_not()
    lifecycle_checks = runpy.run_path(str(Path(__file__).with_name('test_air_docker_contract.py')))
    lifecycle_checks['test_probe_failure_pauses_processing_without_erasing_account_identity']()
    dedupe_checks = runpy.run_path(str(Path(__file__).with_name('test_air_turn_runtime.py')))
    dedupe_checks['test_unstarted_inbound_reservation_is_safely_released_for_retry']()
    dedupe_checks['test_inbound_reservations_keep_duplicate_admission_atomic']()
    print('PASS: durable outage recovery, original unread messages, FIFO, dedupe, restart, stale-age and account isolation')
