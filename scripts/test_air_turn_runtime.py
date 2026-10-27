"""Focused behavioral checks for the canonical normalized AIR turn runtime."""
from __future__ import annotations

from app.air_turn_runtime import (
    AdapterTurnRequest,
    AirTurnDependencies,
    AirTurnRuntime,
    _outbound_dedupe_key,
    _should_send_outbound_once,
)


class FakeAdapter:
    def __init__(self):
        self.payloads: list[tuple[dict, str]] = []

    def inbound_delivery_projection(self, envelope: dict) -> dict:
        return {
            'raw_message_id': 'raw-77',
            'transport': 'snowluma',
            'snowluma_account_generation': 5,
        }

    def format_group_reply(self, reply: str, user_id: str, scene: str, delivery: dict) -> str:
        return f'formatted:{reply}'

    def outbound_target(self, scene: str) -> str:
        return 'group' if scene == 'group' else 'private'

    def outbound_payload(self, envelope: dict, *, scene: str) -> dict:
        self.payloads.append((envelope, scene))
        return {'scene': scene, 'text': envelope['content']['text']}


def _request(*, scene: str = 'group') -> AdapterTurnRequest:
    return AdapterTurnRequest(
        envelope={
            'message_id': 'inbound-7',
            'timestamp': '2026-10-27T12:00:00Z',
            'metadata': {'identity_trusted': True},
            'quoted_message_id': 'quoted-3',
            'account_ref': {'account_id': 'account-4'},
        },
        body={}, allow_debug_skip_rate_limit=True, raw_text='@Alyx hello',
        clean_content='hello', message_segments=[{'type': 'text', 'data': {'text': 'hello'}}],
        scene=scene, user_id='user-1', group_id='group-2' if scene == 'group' else '',
        display_name='Alice', sender_card='card', nickname='nick', sender_title='title',
        sender_role='member', ingress_started_at=0.0, reply_to_bot_mention=True,
    )


def _runtime(*, dry_run: bool = False, reply: str = 'hello', events: list[dict] | None = None,
             send_error: bool = False) -> tuple[AirTurnRuntime, dict]:
    calls: dict = {'audits': [], 'router': [], 'group_sends': [], 'private_sends': [], 'completions': []}
    adapter = FakeAdapter()
    audit_events = list(events or [])

    def handle_message(*args, **kwargs):
        calls['router'].append((args, kwargs))
        return reply, audit_events

    def complete(job_id: str, *, menu_sent: bool, owns_job: bool) -> dict:
        calls['completions'].append((job_id, menu_sent, owns_job))
        return {'job_id': job_id, 'released': True}

    def group_send(*args, **kwargs):
        calls['group_sends'].append((args, kwargs))
        if send_error:
            raise RuntimeError('transport_down')
        return {'status_code': 200, 'delivered': True}

    def private_send(*args, **kwargs):
        calls['private_sends'].append((args, kwargs))
        if send_error:
            raise RuntimeError('transport_down')
        return {'status_code': 200, 'delivered': True}

    deps = AirTurnDependencies(
        handle_message=handle_message,
        normalize_reply=lambda value: {'reply': value, 'no_reply': value == '__no_reply__'},
        runtime_from_events=lambda _events, _scene, _dry: {'source': 'router'},
        direct_reply_marked=lambda _events: True,
        direct_reply_user_id=lambda _events: 'direct-user',
        skill_reply_delivery=lambda _events: {'suppress_quote': True},
        private_menu_job=lambda _events: {'job_id': 'menu-1', 'owns_job': True},
        complete_private_menu_job=complete,
        outbound_result_confirms_delivery=lambda result: bool(result.get('delivered')),
        send_group_reply=group_send,
        send_private_reply=private_send,
        dry_run=lambda: dry_run,
        audit=lambda event, payload: calls['audits'].append((event, payload)),
        adapter_runtime=adapter,
    )
    calls['adapter'] = adapter
    return AirTurnRuntime(deps), calls


def test_group_turn_uses_router_delivery_context_and_releases_after_delivery() -> None:
    runtime, calls = _runtime()
    runtime.execute(_request())

    router_args, router_kwargs = calls['router'][0]
    assert router_args[:5] == ('group', 'user-1', 'group-2', 'hello', 'inbound-7')
    assert router_kwargs['raw_message_id'] == 'raw-77'
    assert router_kwargs['transport'] == 'snowluma'
    assert router_kwargs['reply_to_bot_mention'] is True
    assert router_kwargs['account_id'] == 'account-4'
    send_args, send_kwargs = calls['group_sends'][0]
    assert send_args == ('group-2', 'formatted:hello')
    assert send_kwargs['context']['snowluma_account_generation'] == 5
    assert send_kwargs['context']['qqma_reply'] is True
    assert send_kwargs['context']['qqma_reply_user_id'] == 'direct-user'
    assert send_kwargs['context']['suppress_quote'] is True
    assert calls['completions'] == [('menu-1', True, True)]


def test_private_dry_run_keeps_quote_and_never_sends() -> None:
    runtime, calls = _runtime(dry_run=True)
    runtime.execute(_request(scene='private'))

    assert calls['group_sends'] == [] and calls['private_sends'] == []
    envelope, scene = calls['adapter'].payloads[0]
    assert scene == 'private'
    assert envelope['metadata']['quoted_message_id'] == 'quoted-3'
    assert calls['completions'] == [('menu-1', False, True)]


def test_suppressed_reply_releases_without_delivery() -> None:
    runtime, calls = _runtime(reply='__no_reply__')
    runtime.execute(_request())
    assert calls['group_sends'] == []
    assert calls['completions'] == [('menu-1', False, True)]


def test_air_runtime_preserves_always_send_dedupe_key_contract() -> None:
    expected = _outbound_dedupe_key('group', 'group-2', '', 'formatted: hello')
    allowed, actual = _should_send_outbound_once('group', 'group-2', 'inbound-7', '', 'formatted: hello')
    assert allowed is True
    assert actual == expected
    assert actual == _outbound_dedupe_key('group', 'group-2', '', ' formatted:   hello ')


def test_guarded_send_failure_records_error_and_releases() -> None:
    runtime, calls = _runtime(send_error=True)
    runtime.guarded(_request())
    assert calls['completions'] == [('menu-1', False, True)]
    failures = [payload for event, payload in calls['audits'] if event == 'adapter_message_processing_failed']
    assert failures and failures[0]['exception_type'] == 'RuntimeError'


if __name__ == '__main__':
    test_group_turn_uses_router_delivery_context_and_releases_after_delivery()
    test_private_dry_run_keeps_quote_and_never_sends()
    test_suppressed_reply_releases_without_delivery()
    test_air_runtime_preserves_always_send_dedupe_key_contract()
    test_guarded_send_failure_records_error_and_releases()
    print('OK: AIR turn runtime dispatch and delivery contracts verified')
