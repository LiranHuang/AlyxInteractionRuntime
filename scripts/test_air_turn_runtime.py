"""Focused behavioral checks for the canonical normalized AIR turn runtime."""
from __future__ import annotations

import threading
import time
from unittest.mock import patch

from app.air_turn_runtime import (
    AdapterTurnRequest,
    AirTurnDependencies,
    AirTurnRuntime,
    AsyncTurnTracker,
    _outbound_dedupe_key,
    _should_send_outbound_once,
    reply_segment_gap,
    reply_segment_is_attachment,
    split_model_reply_segments,
)
from app.qqma_delivery_projection import qqma_output_delivery_effects, reply_target_request


DELIVERY_KEY_A = 'a' * 64
DELIVERY_KEY_B = 'b' * 64


def test_blocking_adapter_admission_does_not_stall_event_loop() -> None:
    import asyncio
    import ast
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock

    entered, release = threading.Event(), threading.Event()
    class Request:
        headers = {}
        query_params = {}
        client = None
        async def json(self):
            return {}
    def admit(*_args, **_kwargs):
        entered.set()
        release.wait(1)
        return SimpleNamespace(outcome='ignored', reason='test', transport='test',
                               effective_runtime='', diagnostics={}, account_generation=0)
    runtime = SimpleNamespace(auth=SimpleNamespace(header_name='token'),
                              inbound_request_authorized=lambda *_: True,
                              admit_inbound=admit)
    source = Path(__file__).resolve().parents[1] / 'app' / 'main.py'
    tree = ast.parse(source.read_text(encoding='utf-8'))
    functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name in {'_adapter_webhook', '_adapter_webhook_sync'}]
    namespace = {'asyncio': asyncio, 'time': time, 'Request': object,
                 'QQ_ADAPTER_RUNTIME': runtime, 'audit': Mock(), 'JSONResponse': lambda data: data}
    exec(compile(ast.fix_missing_locations(ast.Module(body=functions, type_ignores=[])), str(source), 'exec'), namespace)
    async def exercise():
        task = asyncio.create_task(namespace['_adapter_webhook'](Request()))
        await asyncio.to_thread(entered.wait, 2)
        try:
            assert not task.done(), 'blocking ingress stalled the event loop'
        finally:
            release.set()
        await task
    asyncio.run(exercise())


def test_graceful_shutdown_drains_accepted_turns() -> None:
    tracker = AsyncTurnTracker()
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    def run() -> None:
        started.set()
        assert release.wait(3)
        finished.set()
    assert tracker.submit(run)
    assert started.wait(1)
    result = []
    waiter = threading.Thread(target=lambda: result.append(tracker.drain(2)))
    waiter.start()
    time.sleep(0.05)
    assert not result
    assert not tracker.submit(lambda: None)
    release.set()
    waiter.join(1)
    assert result == [True] and finished.is_set()


def test_graceful_shutdown_has_bounded_wait() -> None:
    tracker = AsyncTurnTracker()
    release = threading.Event()
    assert tracker.submit(lambda: release.wait(2))
    assert tracker.drain(0.01) is False
    release.set()


def test_unstarted_inbound_reservation_is_safely_released_for_retry() -> None:
    from alyx_interaction_runtime.app import inbound_dedupe_service as dedupe

    state = {}
    entry = {'scene': 'group', 'user_id': '1001', 'group_id': '12345',
             'message_id': '-123', 'content': '@Alyx hello'}
    with patch.object(dedupe, '_load', lambda: dict(state)), \
         patch.object(dedupe, '_save', lambda value: (state.clear(), state.update(value))), \
         patch.object(dedupe, 'audit', lambda *_args, **_kwargs: None):
        assert not dedupe.should_suppress_duplicate_inbound(**entry, reservation_id='first')
        assert dedupe.should_suppress_duplicate_inbound(**entry, reservation_id='duplicate')
        identity = {key: entry[key] for key in ('scene', 'user_id', 'group_id', 'message_id')}
        assert not dedupe.release_unprocessed_inbound(**identity, reservation_id='other')
        assert dedupe.release_unprocessed_inbound(**identity, reservation_id='first')
        assert not dedupe.should_suppress_duplicate_inbound(**entry, reservation_id='retry')
        assert not dedupe.release_unprocessed_inbound(**identity, reservation_id='first')
        assert dedupe.should_suppress_duplicate_inbound(**entry, reservation_id='third')


def test_inbound_reservations_keep_duplicate_admission_atomic() -> None:
    from alyx_interaction_runtime.app import inbound_dedupe_service as dedupe

    state, results = {}, []
    barrier = threading.Barrier(2)
    def accept(token):
        barrier.wait()
        results.append(dedupe.should_suppress_duplicate_inbound(
            scene='group', user_id='1001', group_id='12345', message_id='-123',
            content='hello', reservation_id=token,
        ))
    with patch.object(dedupe, '_load', lambda: dict(state)), \
         patch.object(dedupe, '_save', lambda value: (state.clear(), state.update(value))), \
         patch.object(dedupe, 'audit', lambda *_args, **_kwargs: None):
        threads = [threading.Thread(target=accept, args=(token,)) for token in ('a', 'b')]
        for thread in threads: thread.start()
        for thread in threads: thread.join(1)
    assert sorted(results) == [False, True]


def test_rejected_async_turn_releases_its_inbound_reservation() -> None:
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from app import main
    from plugins.interaction_trigger.plugin import classify_conversation_trigger

    reserved, released = [], []
    adapter = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False).with_inbound_account_validator(lambda _id: (True, '', {'generation': 1}))
    runtime = SimpleNamespace(
        resolve_configured_router_capability=lambda _name, payload: classify_conversation_trigger(payload),
        dispatch_configured_admitted_message_ingress_gates=lambda _body: None,
        dispatch_configured_post_normalization_message_gate=lambda *_args: None,
    )
    def claim(**kwargs):
        reserved.append(kwargs)
        return False
    rejecting = SimpleNamespace(submit=lambda *_args: False)
    with patch.object(main, 'QQ_ADAPTER_RUNTIME', adapter), \
         patch.object(main, 'group_message_access_decision', lambda _group: (True, '')), \
         patch.object(main, '_message_user_reception_gate', lambda _user: (True, '')), \
         patch.object(main, 'plugin_runtime', lambda: runtime), \
         patch.object(main, 'should_suppress_duplicate_inbound', claim), \
         patch.object(main, 'release_unprocessed_inbound', lambda **kwargs: released.append(kwargs) or True), \
         patch.object(main, '_ASYNC_TURNS', rejecting), \
         patch.object(main, 'audit', lambda *_args, **_kwargs: None):
        event = {
            'post_type': 'message', 'message_type': 'group', 'group_id': 12345,
            'user_id': 1001, 'self_id': 2267236706, 'message_id': -123,
            'raw_message': '[CQ:at,qq=2267236706] hello',
            'message': [{'type': 'at', 'data': {'qq': '2267236706'}}, {'type': 'text', 'data': {'text': ' hello'}}],
            'sender': {'nickname': 'test'},
        }
        assert TestClient(main.app).post('/api/v1/webhooks/snowluma', json=event).status_code == 503
        def fail_submit(*_args): raise RuntimeError('cannot start thread')
        rejecting.submit = fail_submit
        assert TestClient(main.app).post('/api/v1/webhooks/snowluma', json=event).status_code == 503
    assert len(reserved) == len(released) == 2
    assert all(a['reservation_id'] == b['reservation_id'] for a, b in zip(reserved, released))
    assert all(item['message_id'] == '-123' for item in released)


def _delivery_events(*effects: dict) -> list[dict]:
    return [{'event_type': 'qqma_output_delivery_effects_ready', 'payload': {'effects': list(effects)}}]


class FakeAdapter:
    def __init__(self):
        self.payloads: list[tuple[dict, str]] = []
        self.actions: list[tuple[str, dict]] = []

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

    def perform_action(self, action: str, **kwargs) -> dict:
        self.actions.append((action, dict(kwargs)))
        return {'delivered': True}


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
             send_error: bool = False, primary_delivered: bool = True,
             effect_send_error: bool = False, suppress_quote: bool = True,
             send_result: dict | None = None,
             segment_gap=None, sleep=None) -> tuple[AirTurnRuntime, dict]:
    calls: dict = {'audits': [], 'router': [], 'group_sends': [], 'private_sends': [], 'events': []}
    adapter = FakeAdapter()
    audit_events = list(events if events is not None else [{
        'event_type': 'post_primary_delivery_deferred',
        'payload': {'plugin': 'example_plugin', 'job_id': 'job-1', 'owns_job': True},
    }])

    def handle_message(*args, **kwargs):
        calls['router'].append((args, kwargs))
        return reply, audit_events

    def emit(event_type: str, payload: dict):
        calls['events'].append((event_type, dict(payload)))
        return []

    def group_send(*args, **kwargs):
        calls['group_sends'].append((args, kwargs))
        if send_error:
            raise RuntimeError('transport_down')
        if effect_send_error and len(calls['group_sends']) > 1:
            raise RuntimeError('effect_transport_down')
        return dict(send_result) if send_result is not None else {'status_code': 200, 'delivered': primary_delivered}

    def private_send(*args, **kwargs):
        calls['private_sends'].append((args, kwargs))
        if send_error:
            raise RuntimeError('transport_down')
        if effect_send_error and len(calls['private_sends']) > 1:
            raise RuntimeError('effect_transport_down')
        return dict(send_result) if send_result is not None else {'status_code': 200, 'delivered': primary_delivered}

    deps = AirTurnDependencies(
        handle_message=handle_message,
        normalize_reply=lambda value: {'reply': value, 'no_reply': value == '__no_reply__'},
        runtime_from_events=lambda _events, _scene, _dry: {'source': 'router'},
        direct_reply_marked=lambda _events: True,
        direct_reply_user_id=lambda _events: 'direct-user',
        skill_reply_delivery=lambda _events: {'suppress_quote': suppress_quote},
        emit_plugin_event=emit,
        outbound_result_confirms_delivery=lambda result: bool(result.get('delivered')),
        send_group_reply=group_send,
        send_private_reply=private_send,
        perform_adapter_action=lambda action, **kwargs: adapter.perform_action(action, **kwargs),
        dry_run=lambda: dry_run,
        audit=lambda event, payload: calls['audits'].append((event, payload)),
        adapter_runtime=adapter,
        segment_gap=segment_gap or (lambda _segment: 0.0),
        sleep=sleep or (lambda _seconds: None),
    )
    calls['adapter'] = adapter
    return AirTurnRuntime(deps), calls


def test_private_instruction_metadata_only_from_router_audit() -> None:
    event = {'event_type': 'private_instruction_reply', 'payload': {}}
    runtime, calls = _runtime(events=[event])
    runtime.execute(_request(scene='private'))
    assert calls['private_sends'][0][1]['context']['private_instruction_reply'] is True

    runtime, calls = _runtime(events=[])
    calls['adapter'].inbound_delivery_projection = lambda _envelope: {'private_instruction_reply': True}
    runtime.execute(_request(scene='private'))
    assert 'private_instruction_reply' not in calls['private_sends'][0][1]['context']

    runtime, calls = _runtime(events=[event])
    runtime.deliver(_request(scene='private'), 'hello', [event], delivery_source='air_task:test')
    assert 'private_instruction_reply' not in calls['private_sends'][0][1]['context']


def test_group_turn_uses_router_delivery_context_and_releases_after_delivery() -> None:
    runtime, calls = _runtime()
    outcome = runtime.execute(_request())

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
    assert calls['events'] == [('air.primary_delivery_completed.v1', {
        'plugin': 'example_plugin', 'job_id': 'job-1', 'owns_job': True,
        'primary_delivered': True, 'scene': 'group', 'user_id': 'user-1',
        'group_id': 'group-2', 'message_id': 'inbound-7',
    })]
    assert outcome == {
        'terminal': True, 'delivered': True, 'reason': 'delivered',
        'receipt': {'status_code': 200, 'delivered': True},
    }


def test_completed_mcp_turn_reuses_the_same_outbound_path() -> None:
    runtime, calls = _runtime()
    outcome = runtime.deliver(
        _request(), 'from-mcp', _delivery_events(),
        delivery_source='air_task:task-1', dedupe_ttl_seconds=604800,
        model_output_task_type='chat',
        model_output_correlation={
            'task_id': 'task-1', 'account_id': 'account-4',
            'backend_session_id': 'dsh-session-1',
        },
    )

    assert calls['router'] == []
    assert calls['group_sends'][0][0] == ('group-2', 'formatted:from-mcp')
    assert calls['group_sends'][0][1]['source'] == 'air_task:task-1'
    assert calls['group_sends'][0][1]['dedupe_ttl_seconds'] == 604800
    assert calls['events'] == [('air.model_output_delivered.v1', {
        'group_id': 'group-2', 'user_id': 'user-1', 'text': 'from-mcp',
        'task_type': 'chat', 'source': 'air_mcp',
        'correlation': {
            'task_id': 'task-1', 'account_id': 'account-4',
            'backend_session_id': 'dsh-session-1',
        },
    })]
    assert outcome['terminal'] is True and outcome['delivered'] is True


def test_model_reply_newlines_split_in_order_only_when_enabled() -> None:
    reply = 'first paragraph\n\nsecond paragraph\r\n\r\nthird paragraph'
    runtime, calls = _runtime(suppress_quote=False)
    outcome = runtime.deliver(
        _request(), reply, _delivery_events(),
        delivery_source='air_task:task-split',
        model_output_task_type='chat',
        split_reply_on_newlines=True,
    )

    assert [entry[0][1] for entry in calls['group_sends']] == [
        'formatted:first paragraph',
        'formatted:second paragraph',
        'formatted:third paragraph',
    ]
    assert [entry[1]['source'] for entry in calls['group_sends']] == [
        'air_task:task-split:segment:1',
        'air_task:task-split:segment:2',
        'air_task:task-split:segment:3',
    ]
    assert calls['group_sends'][0][1]['context']['suppress_quote'] is True
    assert calls['group_sends'][1][1]['context']['suppress_quote'] is True
    assert calls['group_sends'][2][1]['context']['suppress_quote'] is True
    assert outcome['terminal'] is True and outcome['delivered'] is True
    assert len(outcome['receipt']['segments']) == 3
    assert any(event == 'air_reply_newline_split' for event, _payload in calls['audits'])

    runtime, calls = _runtime()
    runtime.deliver(
        _request(), reply, _delivery_events(),
        delivery_source='air_task:task-unsplit',
        model_output_task_type='chat',
        split_reply_on_newlines=False,
    )
    assert [entry[0][1] for entry in calls['group_sends']] == [f'formatted:{reply}']


def test_single_newline_stays_in_one_qq_message_when_enabled() -> None:
    runtime, calls = _runtime()
    runtime.deliver(
        _request(), 'line one\nline two', _delivery_events(),
        delivery_source='air_task:task-single-newline',
        model_output_task_type='chat',
        split_reply_on_newlines=True,
    )
    assert [entry[0][1] for entry in calls['group_sends']] == [
        'formatted:line one\nline two',
    ]
    assert not any(event == 'air_reply_newline_split' for event, _payload in calls['audits'])


def test_split_helper_handles_punctuation_blank_lines_and_paths() -> None:
    assert split_model_reply_segments('a\n\nb', paragraph_split=True) == ['a', 'b']
    assert split_model_reply_segments('a\n\nb', paragraph_split=False) == ['a\n\nb']
    assert split_model_reply_segments('一。二？三！四……五～六，七', paragraph_split=False) == ['一。二？三！四……五～六，七']
    assert split_model_reply_segments('真的吗？！当然！', paragraph_split=False) == ['真的吗？！当然！']
    assert split_model_reply_segments(' a /// b ', paragraph_split=False) == ['a /// b']
    assert split_model_reply_segments('一个…符号', paragraph_split=False) == ['一个…符号']
    assert split_model_reply_segments('https://x.test 和 MEDIA:file:///mnt/d/x.jpg', paragraph_split=False) == [
        'https://x.test 和 MEDIA:file:///mnt/d/x.jpg']
    assert len(split_model_reply_segments('。'.join(f's{i}' for i in range(10)), paragraph_split=False)) == 1


def test_media_directives_always_become_their_own_message() -> None:
    assert split_model_reply_segments('喵\nMEDIA:/var/lib/alyx/media/a.png', paragraph_split=False) == [
        '喵', 'MEDIA:/var/lib/alyx/media/a.png',
    ]
    assert split_model_reply_segments(
        '第一段\n\n第二段\nMEDIA:/m/a.png\nAUDIO:/m/b.opus', paragraph_split=True,
    ) == ['第一段', '第二段', 'MEDIA:/m/a.png', 'AUDIO:/m/b.opus']
    assert split_model_reply_segments('好的。\nFILE:/m/c.pdf|x.pdf', paragraph_split=True) == [
        '好的。', 'FILE:/m/c.pdf|x.pdf',
    ]
    assert split_model_reply_segments('MEDIA:C:\\x.png', paragraph_split=False) == ['MEDIA:C:\\x.png']


def test_arsenal_private_delivery_bundles_text_and_images_without_changing_model_delivery() -> None:
    from dataclasses import replace
    from app.qqma_delivery_projection import skill_reply_delivery_payload
    reply = 'Alyx 已选中：神秘订阅 喵。\n\n请选择下单方式：\n1. 下单\nMEDIA:/m/offer.png'
    events = [{'event_type': 'skill_reply_delivery', 'payload': {'bundle_text_images': True}}]
    runtime, calls = _runtime()
    runtime._deps = replace(runtime._deps, skill_reply_delivery=skill_reply_delivery_payload)
    outcome = runtime.deliver(_request(scene='private'), reply, events, split_reply_on_newlines=True)
    assert outcome['delivered'] is True
    assert [x[0][1] for x in calls['private_sends']] == [f'formatted:{reply}']
    runtime, calls = _runtime()
    runtime._deps = replace(runtime._deps, skill_reply_delivery=skill_reply_delivery_payload)
    runtime.deliver(_request(scene='private'), reply, events, delivery_source='air_task:model', split_reply_on_newlines=False)
    assert [x[0][1] for x in calls['private_sends']] == [
        'formatted:Alyx 已选中：神秘订阅 喵。\n\n请选择下单方式：\n1. 下单', 'formatted:MEDIA:/m/offer.png']
    runtime, calls = _runtime()
    runtime._deps = replace(runtime._deps, skill_reply_delivery=skill_reply_delivery_payload)
    runtime.deliver(_request(scene='private'), '第一段。第二段\nMEDIA:/m/offer.png', events)
    assert [x[0][1] for x in calls['private_sends']] == ['formatted:第一段。第二段\nMEDIA:/m/offer.png']


def test_arsenal_bundle_reaches_outbound_as_one_text_image_message(tmp_path, monkeypatch):
    from dataclasses import replace
    from app.qqma_delivery_projection import skill_reply_delivery_payload
    from alyx_interaction_runtime.app import outbound_service as outbound
    image = tmp_path / 'offer.png'
    image.write_bytes(b'fake image')
    sent = []
    monkeypatch.setattr(outbound, 'audit', lambda *_a, **_k: None)
    monkeypatch.setattr(outbound, 'private_message_access_decision', lambda: (True, ''))
    monkeypatch.setattr(outbound, '_dedupe_claim_or_suppress', lambda *_a, **_k: (True, 'claim'))
    monkeypatch.setattr(outbound, '_dedupe_mark_sent', lambda *_a, **_k: None)
    monkeypatch.setattr(outbound, 'build_reply_segments', lambda text, **_k: [{'type': 'text', 'data': {'text': text}}])
    monkeypatch.setattr(outbound, 'send_private_segments', lambda uid, segments, **_k: sent.append((uid, segments)) or {'success': True, 'delivered': True})
    runtime, _ = _runtime()
    runtime._deps = replace(runtime._deps, skill_reply_delivery=skill_reply_delivery_payload, send_private_reply=outbound.send_private_reply)
    events = [{'event_type': 'skill_reply_delivery', 'payload': {'bundle_text_images': True}}]
    result = runtime.deliver(_request(scene='private'), f'已选中商品\nMEDIA:{image}', events)
    assert result['delivered'] is True
    assert len(sent) == 1
    assert [segment['type'] for segment in sent[0][1]] == ['text', 'image']


def test_attachment_directives_are_not_merged_with_prose() -> None:
    prose = '。'.join(f's{i}' for i in range(10))
    segments = split_model_reply_segments(f'{prose}\nMEDIA:/m/a.png', paragraph_split=False)
    assert segments[-1] == 'MEDIA:/m/a.png'
    assert len(segments) == 2
    assert [item for item in segments if item.startswith('MEDIA:')] == ['MEDIA:/m/a.png']


def test_punctuation_does_not_split_one_paragraph() -> None:
    runtime, calls = _runtime()
    outcome = runtime.deliver(
        _request(), '尾巴都快被你弄乱了……要不要把手指伸进来听水声？', _delivery_events(),
        delivery_source='air_task:task-marker',
        model_output_task_type='chat',
        split_reply_on_newlines=True,
    )

    assert [entry[0][1] for entry in calls['group_sends']] == [
        'formatted:尾巴都快被你弄乱了……要不要把手指伸进来听水声？',
    ]
    assert [entry[1]['source'] for entry in calls['group_sends']] == [
        'air_task:task-marker',
    ]
    assert not any(event == 'air_reply_newline_split' for event, _payload in calls['audits'])
    assert outcome['terminal'] is True and outcome['delivered'] is True


def test_punctuation_does_not_split_when_blank_line_splitting_disabled() -> None:
    runtime, calls = _runtime()
    runtime.deliver(
        _request(), 'first。second', _delivery_events(),
        delivery_source='air_task:marker-off',
        split_reply_on_newlines=False,
    )
    assert [entry[0][1] for entry in calls['group_sends']] == ['formatted:first。second']


def test_slash_marker_inside_a_url_stays_visible_text() -> None:
    text = '看这个 https://example.test/x 和 MEDIA:file:///mnt/d/x.jpg'
    runtime, calls = _runtime()
    runtime.deliver(
        _request(), text, _delivery_events(),
        delivery_source='air_task:url',
        split_reply_on_newlines=True,
    )
    assert [entry[0][1] for entry in calls['group_sends']] == [f'formatted:{text}']


def test_reply_segment_gap_is_fixed_plus_typing_time_with_a_cap() -> None:
    pacing = {'fixed_seconds': 2.0, 'per_char_seconds': 0.1, 'max_seconds': 15.0}
    assert reply_segment_gap('abc', **pacing) == 2.3
    assert reply_segment_gap('x' * 200, **pacing) == 15.0
    assert reply_segment_gap('abc', fixed_seconds=0.0, per_char_seconds=0.0, max_seconds=15.0) == 0.0
    assert reply_segment_gap('', fixed_seconds=-5.0, per_char_seconds=-1.0, max_seconds=15.0) == 0.0


def test_attachment_segments_take_only_the_fixed_pause() -> None:
    pacing = {'fixed_seconds': 2.0, 'per_char_seconds': 0.1, 'max_seconds': 15.0}
    assert reply_segment_is_attachment('MEDIA:/var/lib/alyx/media/a.png')
    assert reply_segment_is_attachment('  file:/m/a.pdf|a.pdf')
    assert not reply_segment_is_attachment('图片在 MEDIA:/m/a.png 这里')
    assert reply_segment_gap('MEDIA:/var/lib/alyx/media/' + 'x' * 200 + '.png', **pacing) == 2.0
    assert reply_segment_gap('喵喵喵', **pacing) == 2.3


def test_follow_up_segments_wait_for_the_configured_gap_only() -> None:
    sleeps: list[float] = []
    pacing = {'fixed_seconds': 2.0, 'per_char_seconds': 0.1, 'max_seconds': 15.0}
    runtime, calls = _runtime(
        segment_gap=lambda segment: reply_segment_gap(segment, **pacing),
        sleep=sleeps.append,
    )
    runtime.deliver(
        _request(), 'unused', _delivery_events(), reply_segments=['喵', '今天也要加油哦'],
        delivery_source='air_task:pacing',
        split_reply_on_newlines=True,
    )
    assert len(calls['group_sends']) == 2
    sent_text = calls['group_sends'][1][0][1]
    assert sleeps == [reply_segment_gap(sent_text, **pacing)]
    gap_events = [
        payload for event, payload in calls['audits']
        if event == 'perf_marker' and payload.get('stage') == 'outbound_segment_gap'
    ]
    assert [payload['segment_index'] for payload in gap_events] == [2]
    assert gap_events[0]['gap_ms'] == int(sleeps[0] * 1000)


def test_plugin_adapter_action_uses_the_same_air_outbound_owner() -> None:
    events = [{
        'event_type': 'air_adapter_action_requested',
        'payload': {'action': 'poke', 'target_id': '10002', 'group_id': 'group-2'},
    }]
    runtime, calls = _runtime(reply='__NO_REPLY__', events=events)

    outcome = runtime.deliver(
        _request(), '__NO_REPLY__', events,
        delivery_source='air_task:task-2', dedupe_ttl_seconds=604800,
    )

    assert calls['group_sends'] == [] and calls['private_sends'] == []
    assert calls['adapter'].actions == [('poke', {
        'target_id': '10002', 'group_id': 'group-2',
        'source': 'air_task:task-2:inbound-7',
        'context': {
            'raw_message_id': 'raw-77', 'transport': 'snowluma',
            'snowluma_account_generation': 5,
        },
        'dedupe_ttl_seconds': 604800,
    })]
    assert outcome == {
        'terminal': True, 'delivered': True, 'reason': 'delivered',
        'receipt': {'delivered': True},
    }


def test_plugin_adapter_action_rejects_cross_group_projection() -> None:
    events = [{
        'event_type': 'air_adapter_action_requested',
        'payload': {'action': 'poke', 'target_id': '10002', 'group_id': 'other-group'},
    }]
    runtime, calls = _runtime(reply='visible fallback', events=events)

    outcome = runtime.deliver(_request(), 'visible fallback', events)

    assert calls['adapter'].actions == []
    assert calls['group_sends'][0][0] == ('group-2', 'formatted:visible fallback')
    assert outcome['delivered'] is True


def test_plugin_reply_target_quotes_signed_message_id_and_mentions_selected_user() -> None:
    events = [{
        'event_type': 'air_reply_target_requested',
        'payload': {
            'message_id': '-1641305113', 'user_id': '534612161',
            'mention_user': True, 'group_id': 'group-2',
        },
    }]
    runtime, calls = _runtime(events=events, suppress_quote=False)

    outcome = runtime.deliver(_request(), 'targeted reply', events)

    _args, kwargs = calls['group_sends'][0]
    assert kwargs['context']['quote_message_id'] == '-1641305113'
    assert kwargs['mention_user_ids'] == ['534612161']
    assert outcome['delivered'] is True


def test_reply_target_projection_rejects_duplicate_or_cross_group_requests() -> None:
    event = {
        'event_type': 'air_reply_target_requested',
        'payload': {
            'message_id': '-1641305113', 'user_id': '534612161',
            'mention_user': True, 'group_id': 'group-2',
        },
    }
    assert reply_target_request([event], scene='group', group_id='group-2') == {
        'message_id': '-1641305113', 'user_id': '534612161', 'mention_user': True,
    }
    assert reply_target_request([event, event], scene='group', group_id='group-2') == {}
    assert reply_target_request([event], scene='group', group_id='other-group') == {}


def test_reply_target_projection_supports_quote_and_mention_independently() -> None:
    quote_only = {
        'event_type': 'air_reply_target_requested',
        'payload': {
            'message_id': '-1641305113', 'user_id': '',
            'mention_user': False, 'group_id': 'group-2',
        },
    }
    mention_only = {
        'event_type': 'air_reply_target_requested',
        'payload': {
            'message_id': '', 'user_id': '534612161',
            'mention_user': True, 'group_id': 'group-2',
        },
    }
    neither = {
        'event_type': 'air_reply_target_requested',
        'payload': {
            'message_id': '', 'user_id': '',
            'mention_user': False, 'group_id': 'group-2',
        },
    }
    assert reply_target_request([quote_only], scene='group', group_id='group-2') == {
        'message_id': '-1641305113', 'user_id': '', 'mention_user': False,
    }
    assert reply_target_request([mention_only], scene='group', group_id='group-2') == {
        'message_id': '', 'user_id': '534612161', 'mention_user': True,
    }
    assert reply_target_request([neither], scene='group', group_id='group-2') == {}


def test_runtime_applies_quote_only_and_mention_only_targets() -> None:
    quote_event = [{
        'event_type': 'air_reply_target_requested',
        'payload': {
            'message_id': '-1641305113', 'user_id': '',
            'mention_user': False, 'group_id': 'group-2',
        },
    }]
    runtime, calls = _runtime(events=quote_event, suppress_quote=False)
    runtime.deliver(_request(), 'quote only', quote_event)
    _args, kwargs = calls['group_sends'][0]
    assert kwargs['context']['quote_message_id'] == '-1641305113'
    assert kwargs['mention_user_ids'] == []

    mention_event = [{
        'event_type': 'air_reply_target_requested',
        'payload': {
            'message_id': '', 'user_id': '534612161',
            'mention_user': True, 'group_id': 'group-2',
        },
    }]
    runtime, calls = _runtime(events=mention_event, suppress_quote=False)
    runtime.deliver(_request(), 'mention only', mention_event)
    _args, kwargs = calls['group_sends'][0]
    assert 'quote_message_id' not in kwargs['context']
    assert kwargs['context']['suppress_quote'] is True
    assert kwargs['mention_user_ids'] == ['534612161']


def test_runtime_plain_group_text_has_no_implicit_quote_or_mention() -> None:
    runtime, calls = _runtime(events=[], suppress_quote=False)

    runtime.deliver(_request(), 'plain text', [])

    _args, kwargs = calls['group_sends'][0]
    assert kwargs['context']['suppress_quote'] is True
    assert 'quote_message_id' not in kwargs['context']
    assert kwargs['mention_user_ids'] == []


def test_private_dry_run_keeps_quote_and_never_sends() -> None:
    runtime, calls = _runtime(dry_run=True)
    runtime.execute(_request(scene='private'))

    assert calls['group_sends'] == [] and calls['private_sends'] == []
    envelope, scene = calls['adapter'].payloads[0]
    assert scene == 'private'
    assert envelope['metadata']['quoted_message_id'] == 'quoted-3'
    assert calls['events'][0][1]['primary_delivered'] is False


def test_suppressed_reply_releases_without_delivery() -> None:
    runtime, calls = _runtime(reply='__no_reply__')
    runtime.execute(_request())
    assert calls['group_sends'] == []
    assert calls['events'][0][1]['primary_delivered'] is False


def test_air_runtime_preserves_always_send_dedupe_key_contract() -> None:
    expected = _outbound_dedupe_key('group', 'group-2', '', 'formatted: hello')
    allowed, actual = _should_send_outbound_once('group', 'group-2', 'inbound-7', '', 'formatted: hello')
    assert allowed is True
    assert actual == expected
    assert actual == _outbound_dedupe_key('group', 'group-2', '', ' formatted:   hello ')


def test_guarded_send_failure_records_error_and_releases() -> None:
    runtime, calls = _runtime(send_error=True)
    runtime.guarded(_request())
    assert calls['events'][0][1]['primary_delivered'] is False
    failures = [payload for event, payload in calls['audits'] if event == 'adapter_message_processing_failed']
    assert failures and failures[0]['exception_type'] == 'RuntimeError'


def test_delivery_effects_follow_confirmed_primary_in_declared_order() -> None:
    effects = _delivery_events(
        {'text': 'first follow-up', 'delivery_key': DELIVERY_KEY_A},
        {'text': 'second follow-up', 'delivery_key': DELIVERY_KEY_B},
    )
    runtime, calls = _runtime(events=effects)
    runtime.execute(_request())

    assert [args[1] for args, _kwargs in calls['group_sends']] == ['formatted:hello', 'first follow-up', 'second follow-up']
    for key, (_args, kwargs) in zip((DELIVERY_KEY_A, DELIVERY_KEY_B), calls['group_sends'][1:]):
        assert kwargs['source'] == f'router_reply:effect:{key}'
        assert kwargs['context']['qqma_reply'] is False
        assert kwargs['context']['qqma_output_delivery_effect_key'] == key
        assert kwargs['dedupe_ttl_seconds'] == 3600
    assert calls['events'] == []

    private_runtime, private_calls = _runtime(events=effects)
    private_runtime.execute(_request(scene='private'))
    assert [args[1] for args, _kwargs in private_calls['private_sends']] == ['formatted:hello', 'first follow-up', 'second follow-up']
    assert private_calls['private_sends'][1][1]['source'] == f'router_reply:effect:{DELIVERY_KEY_A}'


def test_delivery_effects_are_suppressed_without_confirmed_primary_and_in_dry_run() -> None:
    effects = _delivery_events({'text': 'follow-up', 'delivery_key': DELIVERY_KEY_A})
    runtime, calls = _runtime(events=effects, primary_delivered=False)
    runtime.execute(_request())
    assert len(calls['group_sends']) == 1
    assert calls['events'] == []

    dry_runtime, dry_calls = _runtime(events=effects, dry_run=True)
    dry_runtime.execute(_request())
    assert dry_calls['group_sends'] == []
    assert dry_calls['events'] == []


def test_policy_blocked_outbound_is_terminal_without_claiming_delivery() -> None:
    runtime, calls = _runtime(primary_delivered=False, send_result={
        'success': False, 'skipped': True,
        'reason': 'group_not_allowed', 'delivery_status': 'blocked',
    })
    outcome = runtime.deliver(_request(), 'visible reply', [])

    assert outcome == {
        'terminal': True,
        'delivered': False,
        'reason': 'group_not_allowed',
        'receipt': {
            'success': False, 'skipped': True,
            'reason': 'group_not_allowed', 'delivery_status': 'blocked',
        },
    }


def test_transient_outbound_failure_remains_retryable() -> None:
    runtime, calls = _runtime(primary_delivered=False)
    outcome = runtime.deliver(_request(), 'visible reply', [])

    assert len(calls['group_sends']) == 1
    assert outcome == {
        'terminal': False,
        'delivered': False,
        'reason': 'delivery_failed',
        'receipt': {'status_code': 200, 'delivered': False},
    }


def test_delivery_effect_send_failure_is_isolated_after_primary() -> None:
    effects = _delivery_events({'text': 'follow-up', 'delivery_key': DELIVERY_KEY_A})
    runtime, calls = _runtime(events=effects, effect_send_error=True)
    runtime.execute(_request())
    assert len(calls['group_sends']) == 2
    assert calls['events'] == []
    assert any(event == 'qqma_output_delivery_effect_send_failed' for event, _payload in calls['audits'])


def test_delivery_projection_rejects_malformed_or_duplicate_events() -> None:
    valid = _delivery_events({'text': 'valid', 'delivery_key': DELIVERY_KEY_A})
    assert qqma_output_delivery_effects(valid) == [
        {'text': 'valid', 'delivery_key': DELIVERY_KEY_A},
    ]
    assert qqma_output_delivery_effects(valid + valid) == []
    assert qqma_output_delivery_effects(_delivery_events({
        'text': '', 'delivery_key': DELIVERY_KEY_A,
    })) == []


def test_explicit_input_length_limit_applies_before_splitting() -> None:
    import pytest
    runtime, calls = _runtime()
    with pytest.raises(ValueError, match='AIR reply segments are invalid'):
        runtime.deliver(_request(), 'unused', _delivery_events(), reply_segments=['a。' * 6001])
    assert calls['group_sends'] == []


def test_real_outbound_pipeline_preserves_punctuation_without_network(monkeypatch) -> None:
    from dataclasses import replace
    from app.adapters.snowluma_inbound import format_group_reply
    from app.qqma_delivery_projection import outbound_result_confirms_delivery
    from alyx_interaction_runtime.app import outbound_service as outbound

    delivered = []
    class FakeTransport:
        def perform_action(self, action, **kwargs):
            delivered.append((action, kwargs['message']))
            return {'ok': True, 'status_code': 200, 'body': {'status': 'ok', 'retcode': 0}}

    monkeypatch.setattr(outbound, 'audit', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(outbound, 'reply_has_sticker_tokens', lambda _text: False)
    monkeypatch.setattr(outbound, 'group_message_access_decision', lambda *_args: (True, ''))
    monkeypatch.setattr(outbound, 'private_message_access_decision', lambda: (True, ''))
    monkeypatch.setattr(outbound, '_dedupe_claim_or_suppress', lambda *_args, **_kwargs: (True, 'test'))
    monkeypatch.setattr(outbound, '_dedupe_mark_sent', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(outbound, '_emit_group_outbound_delivery', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(outbound, '_record_private_outbound_delivery', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *_args, **_kwargs: ('snowluma', FakeTransport()))

    for scene in ('group', 'private'):
        runtime, _ = _runtime()
        runtime._deps.adapter_runtime.format_group_reply = format_group_reply
        runtime._deps = replace(runtime._deps, send_group_reply=outbound.send_group_reply,
                                send_private_reply=outbound.send_private_reply,
                                outbound_result_confirms_delivery=outbound_result_confirms_delivery)
        outcome = runtime.deliver(_request(scene=scene), '一。。二？三！四……五～', _delivery_events())
        assert outcome['delivered'] is True
    assert [message for _action, message in delivered] == ['一。。二？三！四……五～'] * 2


if __name__ == '__main__':
    test_group_turn_uses_router_delivery_context_and_releases_after_delivery()
    test_private_dry_run_keeps_quote_and_never_sends()
    test_suppressed_reply_releases_without_delivery()
    test_air_runtime_preserves_always_send_dedupe_key_contract()
    test_guarded_send_failure_records_error_and_releases()
    test_delivery_effects_follow_confirmed_primary_in_declared_order()
    test_delivery_effects_are_suppressed_without_confirmed_primary_and_in_dry_run()
    test_delivery_effect_send_failure_is_isolated_after_primary()
    test_delivery_projection_rejects_malformed_or_duplicate_events()
    print('OK: AIR turn runtime dispatch and delivery contracts verified')


def test_delivery_preserves_punctuation_and_splits_explicit_segments() -> None:
    runtime, calls = _runtime()
    outcome = runtime.deliver(_request(), 'unused', _delivery_events(),
        reply_segments=['你好。怎么了？！', '原样……继续～', '末句。'])
    assert [entry[0][1] for entry in calls['group_sends']] == [
        'formatted:你好。怎么了？！', 'formatted:原样……继续～', 'formatted:末句。',
    ]
    assert outcome['delivered'] is True


def test_tool_message_keeps_punctuation_and_applies_explicit_group_target() -> None:
    text = '一。二？！三……四～' + '长' * 20000
    for uid, mid in [('', ''), ('123456', ''), ('', '789'), ('123456', '789')]:
        runtime, calls = _runtime(suppress_quote=False)
        events = [] if not (uid or mid) else [{'event_type': 'air_reply_target_requested', 'payload': {
            'group_id': 'group-2', 'user_id': uid, 'message_id': mid, 'mention_user': bool(uid),
        }}]
        result = runtime.deliver(_request(), text, events, literal_tool_message=True)
        assert result['delivered'] is True
        assert len(calls['group_sends']) == 1
        args, kwargs = calls['group_sends'][0]
        assert args[1] == text
        assert kwargs['mention_user_ids'] == ([uid] if uid else [])
        assert kwargs['context'].get('quote_message_id', '') == mid


def test_tool_message_private_explicit_reply_does_not_default_to_inbound() -> None:
    for message_id in ('', '789'):
        runtime, calls = _runtime(suppress_quote=False)
        runtime.deliver(_request(scene='private'), 'ordinary tool reply', [], literal_tool_message=True,
                        literal_tool_message_id=message_id)
        assert calls['private_sends'][0][0][1] == 'ordinary tool reply'
        assert calls['private_sends'][0][1]['context'].get('quote_message_id', '') == message_id


def test_silence_tokens_suppress_tool_and_ordinary_messages() -> None:
    for scene in ('group', 'private'):
        for literal in (False, True):
            for text in ('NO_REPLY', '__NO_REPLY__', ' \tNO_REPLY\r\n', '\n__NO_REPLY__ '):
                runtime, calls = _runtime(suppress_quote=False)
                result = runtime.deliver(_request(scene=scene), text, [],
                                         literal_tool_message=literal,
                                         literal_tool_message_id='789')
                assert result == {'terminal': True, 'delivered': False, 'reason': 'no_reply', 'receipt': {}}
                assert calls['group_sends'] == calls['private_sends'] == []
                assert calls['events'] == []
                assert any(event == 'no_reply_suppressed' for event, _ in calls['audits'])


def test_other_tool_body_stays_literal_even_when_it_mentions_silence() -> None:
    for scene in ('group', 'private'):
        for text in (' \t{"reply":"NO_REPLY"}\r\n', ' NO_REPLY is a marker. \n', 'first\nNO_REPLY\nlast'):
            runtime, calls = _runtime(suppress_quote=False)
            assert runtime.deliver(_request(scene=scene), text, [], literal_tool_message=True)['delivered']
            sends = calls['group_sends'] if scene == 'group' else calls['private_sends']
            assert len(sends) == 1 and sends[0][0][1] == text


def test_literal_tool_text_reaches_snowluma_with_explicit_targets(monkeypatch) -> None:
    from dataclasses import replace
    from app.qqma_delivery_projection import outbound_result_confirms_delivery
    from alyx_interaction_runtime.app import outbound_service as outbound
    sent = []
    class FakeTransport:
        def perform_action(self, action, **kwargs):
            sent.append((action, kwargs['message']))
            return {'ok': True, 'status_code': 200, 'body': {'status': 'ok', 'retcode': 0}}
    monkeypatch.setattr(outbound, 'audit', lambda *_a, **_k: None)
    monkeypatch.setattr(outbound, 'group_message_access_decision', lambda *_a: (True, ''))
    monkeypatch.setattr(outbound, 'private_message_access_decision', lambda: (True, ''))
    monkeypatch.setattr(outbound, '_dedupe_claim_or_suppress', lambda *_a, **_k: (True, 'key'))
    monkeypatch.setattr(outbound, '_dedupe_mark_sent', lambda *_a, **_k: None)
    monkeypatch.setattr(outbound, '_emit_group_outbound_delivery', lambda *_a, **_k: None)
    monkeypatch.setattr(outbound, '_record_private_outbound_delivery', lambda *_a, **_k: None)
    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *_a, **_k: ('snowluma', FakeTransport()))
    text = 'NO_REPLY。？！……～ [object Object] ' + '长' * 20000
    for uid, mid in [('', ''), ('123456', ''), ('', '789'), ('123456', '789')]:
        runtime, _ = _runtime(suppress_quote=False)
        runtime._deps = replace(runtime._deps, send_group_reply=outbound.send_group_reply,
                                outbound_result_confirms_delivery=outbound_result_confirms_delivery)
        event = [] if not (uid or mid) else [{'event_type': 'air_reply_target_requested', 'payload': {
            'group_id': 'group-2', 'user_id': uid, 'message_id': mid, 'mention_user': bool(uid),
        }}]
        assert runtime.deliver(_request(), text, event, literal_tool_message=True)['delivered']
        action, data = sent[-1]
        if not uid and not mid:
            assert (action, data) == ('send_group_text', text)
        else:
            assert action == 'send_group_segments'
            assert [segment['type'] for segment in data] == (['reply'] if mid else []) + (['at', 'text'] if uid else []) + ['text']
            assert data[-1]['data']['text'] == text
    runtime, _ = _runtime(suppress_quote=False)
    runtime._deps = replace(runtime._deps, send_private_reply=outbound.send_private_reply,
                            outbound_result_confirms_delivery=outbound_result_confirms_delivery)
    assert runtime.deliver(_request(scene='private'), text, [], literal_tool_message=True,
                           literal_tool_message_id='789')['delivered']
    assert sent[-1] == ('send_private_segments', [{'type': 'reply', 'data': {'id': '789'}},
                                                   {'type': 'text', 'data': {'text': text}}])
