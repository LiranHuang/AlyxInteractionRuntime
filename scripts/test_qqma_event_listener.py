import tempfile
import sys
import types
import json
import subprocess
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
config_stub = types.ModuleType('qq_agent_service.app.config_service')
config_stub.get_active_agent_session_artifacts_dir = lambda: ROOT / 'state' / 'test-openclaw-sessions'
config_stub.get_active_chat_agent_id = lambda: 'qqmanageragent'
config_stub.session_key_matches_active_agent = lambda value: str(value or '').startswith('agent:qqmanageragent:')
sys.modules['qq_agent_service.app.config_service'] = config_stub

from qq_agent_service.app import qqma_session_routes
from qq_agent_service.app.qqma_session_routes import session_key_for_route


WORKER = ROOT / 'qq_agent_service' / 'node_helpers' / 'openclaw_gateway_worker.js'
SERVER = ROOT / 'qq_agent_service' / 'node_helpers' / 'openclaw_gateway_worker_server.js'
MIRROR = ROOT / 'qq_agent_service' / 'app' / 'qqma_session_mirror.py'


def _isolated_routes():
    return tempfile.TemporaryDirectory()


def test_worker_owns_exact_session_event_subscription_and_gap_recovery():
    source = WORKER.read_text(encoding='utf-8')
    assert "caller('sessions.messages.subscribe'" in source
    assert "caller('sessions.messages.unsubscribe'" in source
    assert 'onEvent: (event) => ingestGatewaySessionEvent' in source
    assert 'onGap: (info) => markGatewaySessionGap' in source
    assert "eventName === 'chat'" in source
    assert "eventName === 'agent'" in source
    assert "kind: 'reconcile'" in source


def test_worker_subscribes_before_submit_and_delivers_exact_run_event_without_history():
    module_uri = WORKER.resolve().as_uri()
    script = f"""
      const mod = await import({json.dumps(module_uri)});
      const calls = [];
      const caller = async (method, params) => {{
        calls.push(method);
        if (method === 'sessions.messages.subscribe') return {{ subscribed: true, key: params.key, agentId: 'qqmanageragent' }};
        if (method === 'sessions.messages.unsubscribe') return {{ subscribed: false, key: params.key }};
        if (method === 'agent') return {{ runId: 'run-event-1' }};
        if (method === 'chat.history') throw new Error('normal_path_must_not_read_history');
        throw new Error(`unexpected_method:${{method}}`);
      }};
      const sessionKey = 'agent:qqmanageragent:test:event-listener';
      const flow = await mod.runFlow(caller, {{
        session_key: sessionKey,
        message: 'hello',
        submit_only: true,
        system_presence_enabled: false,
        request_id: 'listener-test',
      }});
      mod.ingestGatewaySessionEvent({{
        event: 'agent',
        seq: 6,
        payload: {{
          sessionKey,
          runId: 'run-event-1',
          stream: 'tool',
          data: {{ phase: 'result', toolCallId: 'tool-1', name: 'test' }},
        }},
      }}, flow.eventConnectionGeneration);
      mod.ingestGatewaySessionEvent({{
        event: 'chat',
        seq: 7,
        payload: {{
          sessionKey,
          runId: 'run-event-1',
          state: 'final',
          message: {{ role: 'assistant', content: [{{ type: 'text', text: 'done' }}], timestamp: Date.now() }},
        }},
      }}, flow.eventConnectionGeneration);
      mod.ingestGatewaySessionEvent({{
        event: 'chat',
        seq: 8,
        payload: {{ sessionKey: 'agent:qqmanageragent:test:other', runId: 'run-other', state: 'final' }},
      }}, flow.eventConnectionGeneration);
      const received = await mod.waitForSessionEvents({{
        subscriptions: [{{
          session_key: sessionKey,
          active_run_ids: ['run-event-1'],
          cursor: 0,
          stream_id: flow.eventStreamId,
          expires_at_ms: Date.now() + 50,
        }}],
        timeout_ms: 0,
      }}, caller);
      const receivedFinal = await mod.waitForSessionEvents({{
        subscriptions: [{{
          session_key: sessionKey,
          active_run_ids: ['run-event-1'],
          cursor: received.events[0].cursor,
          stream_id: flow.eventStreamId,
          expires_at_ms: Date.now() + 50,
        }}],
        timeout_ms: 0,
      }}, caller);
      await new Promise((resolve) => setTimeout(resolve, 100));
      console.log(JSON.stringify({{ calls, flow, received, receivedFinal }}));
    """
    completed = subprocess.run(
        ['node', '--input-type=module', '-e', script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload['calls'][:2] == ['sessions.messages.subscribe', 'agent']
    assert 'chat.history' not in payload['calls']
    assert payload['flow']['eventStreamId']
    events = payload['received']['events']
    assert len(events) == 1
    assert events[0]['session_key'] == 'agent:qqmanageragent:test:event-listener'
    assert events[0]['run_id'] == 'run-event-1'
    assert events[0]['output']['output_type'] == 'tool_activity'
    final_events = payload['receivedFinal']['events']
    assert len(final_events) == 1
    assert final_events[0]['output']['text'] == 'done'
    assert payload['calls'][-1] == 'sessions.messages.unsubscribe'


def test_worker_uses_deterministic_run_for_ambiguous_submit_receipt_without_observer():
    module_uri = WORKER.resolve().as_uri()
    script = f"""
      const mod = await import({json.dumps(module_uri)});
      const calls = [];
      const caller = async (method, params) => {{
        calls.push({{ method, params }});
        if (method === 'sessions.messages.subscribe') return {{ subscribed: true, key: params.key }};
        if (method === 'sessions.messages.unsubscribe') return {{ subscribed: false, key: params.key }};
        if (method === 'agent') {{
          const error = new Error('gateway request timeout for agent');
          error.name = 'GatewayClientRequestTimeoutError';
          error.code = 'CLIENT_TIMEOUT';
          error.requestSent = true;
          throw error;
        }}
        throw new Error(`unexpected_method:${{method}}`);
      }};
      const sessionKey = 'agent:qqmanageragent:test:uncertain-submit';
      const flow = await mod.runFlow(caller, {{
        session_key: sessionKey,
        message: 'hello',
        submit_only: true,
        system_presence_enabled: false,
        request_id: 'uncertain-submit-test',
      }});
      const agentCall = calls.find((item) => item.method === 'agent');
      mod.ingestGatewaySessionEvent({{
        event: 'chat',
        seq: 10,
        payload: {{ sessionKey, state: 'error', errorMessage: 'failed' }},
      }}, flow.eventConnectionGeneration);
      const terminal = await mod.waitForSessionEvents({{
        subscriptions: [{{
          session_key: sessionKey,
          active_run_ids: [flow.runId],
          cursor: 0,
          stream_id: flow.eventStreamId,
        }}],
        timeout_ms: 0,
      }}, caller);
      mod.ingestGatewaySessionEvent({{
        event: 'chat',
        seq: 11,
        payload: {{
          sessionKey,
          state: 'final',
          message: {{ role: 'assistant', content: [{{ type: 'text', text: 'unbound' }}] }},
        }},
      }}, flow.eventConnectionGeneration);
      const missingRunFinal = await mod.waitForSessionEvents({{
        subscriptions: [{{
          session_key: sessionKey,
          active_run_ids: [flow.runId],
          cursor: terminal.events[0].cursor,
          stream_id: flow.eventStreamId,
        }}],
        timeout_ms: 0,
      }}, caller);
      console.log(JSON.stringify({{ calls, flow, submittedRunId: agentCall.params.idempotencyKey, terminal, missingRunFinal }}));
    """
    completed = subprocess.run(
        ['node', '--input-type=module', '-e', script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert [item['method'] for item in payload['calls'][:2]] == ['sessions.messages.subscribe', 'agent']
    assert payload['flow']['submitReceiptRecovered'] is True
    assert payload['flow']['runId'] == payload['submittedRunId']
    assert payload['terminal']['events'][0]['kind'] == 'run_terminal'
    assert payload['terminal']['events'][0]['run_id'] == payload['submittedRunId']
    assert payload['missingRunFinal']['events'][0]['kind'] == 'reconcile'
    assert payload['missingRunFinal']['events'][0]['reason'] == 'missing_run_id_final'


def test_worker_detects_local_listener_buffer_gap_once_for_exact_session():
    module_uri = WORKER.resolve().as_uri()
    script = f"""
      const mod = await import({json.dumps(module_uri)});
      const caller = async (method, params) => {{
        if (method === 'sessions.messages.subscribe') return {{ subscribed: true, key: params.key }};
        if (method === 'sessions.messages.unsubscribe') return {{ subscribed: false, key: params.key }};
        if (method === 'agent') return {{ runId: 'run-buffer-gap' }};
        throw new Error(`unexpected_method:${{method}}`);
      }};
      const sessionKey = 'agent:qqmanageragent:test:buffer-gap';
      const flow = await mod.runFlow(caller, {{
        session_key: sessionKey,
        message: 'hello',
        submit_only: true,
        system_presence_enabled: false,
        request_id: 'buffer-gap-test',
      }});
      for (let i = 1; i <= 2001; i += 1) {{
        mod.ingestGatewaySessionEvent({{
          event: 'agent',
          seq: i,
          payload: {{
            sessionKey,
            runId: 'run-buffer-gap',
            stream: 'tool',
            data: {{ phase: 'update', toolCallId: `tool-${{i}}`, name: 'test' }},
          }},
        }}, flow.eventConnectionGeneration);
      }}
      const first = await mod.waitForSessionEvents({{
        subscriptions: [{{
          session_key: sessionKey,
          active_run_ids: ['run-buffer-gap'],
          cursor: 0,
          stream_id: flow.eventStreamId,
        }}],
        timeout_ms: 0,
      }}, caller);
      const cursor = first.events[0].cursor;
      const second = await mod.waitForSessionEvents({{
        subscriptions: [{{
          session_key: sessionKey,
          active_run_ids: ['run-buffer-gap'],
          cursor,
          stream_id: flow.eventStreamId,
        }}],
        timeout_ms: 0,
      }}, caller);
      console.log(JSON.stringify({{ first, second }}));
    """
    completed = subprocess.run(
        ['node', '--input-type=module', '-e', script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert len(payload['first']['events']) == 1
    assert payload['first']['events'][0]['kind'] == 'reconcile'
    assert payload['first']['events'][0]['reason'] == 'listener_buffer_gap'
    assert payload['second']['events'] == []


def test_worker_history_endpoint_is_recovery_only_and_listener_wait_is_normal_path():
    source = SERVER.read_text(encoding='utf-8')
    assert "req.url === '/session-events/wait'" in source
    assert "req.url === '/session-events/release'" in source
    assert 'await waitForSessionEvents(body)' in source
    assert 'await releaseSessionEventSubscriptions(body)' in source
    assert 'body.reconcile_history !== true' in source
    assert 'session_outputs_is_recovery_only' in source
    assert 'enqueueSessionOutputEvent(event.session_key, event)' in source
    mirror = MIRROR.read_text(encoding='utf-8')
    assert "delivery_mode='gateway_session_event_wait'" in mirror
    assert 'normal_history_polling=False' in mirror
    assert "'/session-outputs'" not in mirror.split('def _loop(', 1)[1]


def test_worker_explicit_release_unsubscribes_clears_buffer_and_drops_late_event():
    module_uri = WORKER.resolve().as_uri()
    script = f"""
      const mod = await import({json.dumps(module_uri)});
      const calls = [];
      const caller = async (method, params) => {{
        calls.push(method);
        if (method === 'sessions.messages.subscribe') return {{ subscribed: true, key: params.key }};
        if (method === 'sessions.messages.unsubscribe') return {{ subscribed: false, key: params.key }};
        throw new Error(`unexpected_method:${{method}}`);
      }};
      const sessionKey = 'agent:qqmanageragent:test:cleanup-release';
      await mod.waitForSessionEvents({{
        subscriptions: [{{ session_key: sessionKey, active_run_ids: ['run-release'], expires_at_ms: Date.now() - 1 }}],
        timeout_ms: 0,
      }}, caller);
      mod.enqueueSessionOutputEvent(sessionKey, {{ id: 'before-release', run_id: 'run-release', text: 'before' }});
      const released = await mod.releaseSessionEventSubscriptions({{
        session_keys: [sessionKey],
        not_after_ms: Date.now(),
      }}, caller);
      const late = mod.enqueueSessionOutputEvent(sessionKey, {{ id: 'after-release', run_id: 'run-release', text: 'late' }});
      console.log(JSON.stringify({{ calls, released, late, status: mod.gatewayTransportStatus() }}));
    """
    completed = subprocess.run(
        ['node', '--input-type=module', '-e', script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload['calls'] == ['sessions.messages.subscribe', 'sessions.messages.unsubscribe']
    assert payload['released']['released'] == ['agent:qqmanageragent:test:cleanup-release']
    assert payload['released']['subscriptions'] == []
    assert payload['late'] is None
    assert payload['status']['session_message_subscriptions'] == 0


def test_worker_release_refuses_active_listener_lease_without_unsubscribing():
    module_uri = WORKER.resolve().as_uri()
    script = f"""
      const mod = await import({json.dumps(module_uri)});
      const calls = [];
      const caller = async (method, params) => {{
        calls.push(method);
        if (method === 'sessions.messages.subscribe') return {{ subscribed: true, key: params.key }};
        if (method === 'sessions.messages.unsubscribe') return {{ subscribed: false, key: params.key }};
        throw new Error(`unexpected_method:${{method}}`);
      }};
      const sessionKey = 'agent:qqmanageragent:test:active-release-fence';
      const now = Date.now();
      await mod.waitForSessionEvents({{
        subscriptions: [{{ session_key: sessionKey, active_run_ids: ['run-active'], expires_at_ms: now + 60_000 }}],
        timeout_ms: 0,
      }}, caller);
      let errorCode = '';
      try {{
        await mod.releaseSessionEventSubscriptions({{ session_keys: [sessionKey], not_after_ms: now }}, caller);
      }} catch (error) {{
        errorCode = String(error.code || '');
      }}
      console.log(JSON.stringify({{ calls, errorCode, status: mod.gatewayTransportStatus() }}));
    """
    completed = subprocess.run(
        ['node', '--input-type=module', '-e', script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload['calls'] == ['sessions.messages.subscribe']
    assert payload['errorCode'] == 'LISTENER_RELEASE_ACTIVE_LEASE'
    assert payload['status']['session_message_subscriptions'] == 1


def test_worker_release_failure_keeps_subscription_and_buffer_fence():
    module_uri = WORKER.resolve().as_uri()
    script = f"""
      const mod = await import({json.dumps(module_uri)});
      const calls = [];
      const caller = async (method, params) => {{
        calls.push(method);
        if (method === 'sessions.messages.subscribe') return {{ subscribed: true, key: params.key }};
        if (method === 'sessions.messages.unsubscribe') throw new Error('unsubscribe_failed');
        throw new Error(`unexpected_method:${{method}}`);
      }};
      const sessionKey = 'agent:qqmanageragent:test:release-failure';
      await mod.waitForSessionEvents({{
        subscriptions: [{{ session_key: sessionKey, active_run_ids: ['run-failure'], expires_at_ms: Date.now() - 1 }}],
        timeout_ms: 0,
      }}, caller);
      mod.enqueueSessionOutputEvent(sessionKey, {{ id: 'retained-before-failure', run_id: 'run-failure', text: 'retained' }});
      let error = '';
      try {{
        await mod.releaseSessionEventSubscriptions({{ session_keys: [sessionKey], not_after_ms: Date.now() }}, caller);
      }} catch (value) {{
        error = String(value.message || value);
      }}
      console.log(JSON.stringify({{ calls, error, status: mod.gatewayTransportStatus() }}));
    """
    completed = subprocess.run(
        ['node', '--input-type=module', '-e', script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload['calls'] == ['sessions.messages.subscribe', 'sessions.messages.unsubscribe']
    assert payload['error'] == 'unsubscribe_failed'
    assert payload['status']['session_message_subscriptions'] == 1


def _write_expired_observed_route(path: Path, *, session_id: str) -> None:
    qqma_session_routes.ROUTES_PATH = path
    route = qqma_session_routes.upsert_route(
        scene='private', group_id='', user_id='10001', session_id=session_id, lane='observed_cleanup',
    )
    data = qqma_session_routes._read_json(path)
    stored = data[route['route_key']]
    stored.update({
        'created_at': '1970-01-01T00:00:01Z',
        'updated_at': '1970-01-01T00:00:01Z',
        'last_seen_timestamp_ms': 1,
        'qqma_last_output_ms': 1,
        'qqma_last_submit_ms': 1,
        'qqma_poll_until_ms': 0,
        'qqma_observe_until_ms': 0,
        'active_run_ids': [],
    })
    data[route['route_key']] = stored
    qqma_session_routes._write_json(path, data)


def test_cleanup_releases_exact_listener_before_deleting_route_and_artifacts():
    with _isolated_routes() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        old_prune = qqma_session_routes._prune_session_map_for_routes
        old_delete = qqma_session_routes._delete_openclaw_session_artifacts
        try:
            path = Path(td) / 'routes.json'
            session_id = 'agent:qqmanageragent:test:expired-observed'
            _write_expired_observed_route(path, session_id=session_id)
            order = []

            def release(session_ids, _not_after_ms):
                assert qqma_session_routes.all_routes()
                order.append('release')
                return {'ok': True, 'released': sorted(session_ids), 'not_subscribed': []}

            qqma_session_routes._prune_session_map_for_routes = lambda *_args: order.append('map')
            qqma_session_routes._delete_openclaw_session_artifacts = lambda *_args: order.append('artifacts')
            result = qqma_session_routes.cleanup_expired_observed_sessions(
                now_ms=10_000_000,
                release_session_listeners=release,
            )
            assert result['listener_release_ok'] is True
            assert result['pruned_sessions'] == 1
            assert qqma_session_routes.all_routes() == []
            assert order == ['release', 'map', 'artifacts']
        finally:
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes._prune_session_map_for_routes = old_prune
            qqma_session_routes._delete_openclaw_session_artifacts = old_delete
            qqma_session_routes._JSON_CACHE.clear()


def test_cleanup_release_failure_retains_route_map_and_session_artifacts():
    with _isolated_routes() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        old_prune = qqma_session_routes._prune_session_map_for_routes
        old_delete = qqma_session_routes._delete_openclaw_session_artifacts
        try:
            path = Path(td) / 'routes.json'
            session_id = 'agent:qqmanageragent:test:release-failed'
            _write_expired_observed_route(path, session_id=session_id)
            deleted = []
            qqma_session_routes._prune_session_map_for_routes = lambda *_args: deleted.append('map')
            qqma_session_routes._delete_openclaw_session_artifacts = lambda *_args: deleted.append('artifacts')
            result = qqma_session_routes.cleanup_expired_observed_sessions(
                now_ms=10_000_000,
                release_session_listeners=lambda *_args: {'ok': False, 'error': 'worker_unavailable'},
            )
            assert result['listener_release_ok'] is False
            assert result['release_blocked_sessions'] == 1
            assert result['pruned_routes'] == 0
            assert len(qqma_session_routes.all_routes()) == 1
            assert deleted == []
        finally:
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes._prune_session_map_for_routes = old_prune
            qqma_session_routes._delete_openclaw_session_artifacts = old_delete
            qqma_session_routes._JSON_CACHE.clear()


def test_cleanup_blocks_cross_process_activation_until_artifact_deletion_finishes():
    with _isolated_routes() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        old_prune = qqma_session_routes._prune_session_map_for_routes
        old_delete = qqma_session_routes._delete_openclaw_session_artifacts
        child = None
        try:
            root = Path(td)
            path = root / 'routes.json'
            ready = root / 'activation-ready'
            session_id = 'agent:qqmanageragent:test:cleanup-race'
            _write_expired_observed_route(path, session_id=session_id)
            child_script = textwrap.dedent(f"""
                import sys
                import types
                from pathlib import Path
                sys.path.insert(0, {str(ROOT)!r})
                config_stub = types.ModuleType('qq_agent_service.app.config_service')
                config_stub.get_active_agent_session_artifacts_dir = lambda: Path({str(root / 'sessions')!r})
                config_stub.get_active_chat_agent_id = lambda: 'qqmanageragent'
                config_stub.session_key_matches_active_agent = lambda value: str(value or '').startswith('agent:qqmanageragent:')
                sys.modules['qq_agent_service.app.config_service'] = config_stub
                from qq_agent_service.app import qqma_session_routes as routes
                routes.ROUTES_PATH = Path({str(path)!r})
                Path({str(ready)!r}).write_text('ready', encoding='utf-8')
                routes.activate_route_polling(
                    scene='private', group_id='', user_id='10001',
                    session_id={session_id!r}, lane='observed_cleanup',
                    run_id='run-after-cleanup', timeout_ms=60_000,
                )
                print('activated')
            """)
            def prune_while_locked(*_args):
                nonlocal child
                child = subprocess.Popen(
                    [sys.executable, '-c', child_script],
                    cwd=ROOT,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                deadline = time.monotonic() + 10
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                assert ready.exists(), 'activation child did not reach the route lifecycle lock'
                time.sleep(0.25)
                assert child.poll() is None, 'activation crossed cleanup deletion boundary'

            qqma_session_routes._prune_session_map_for_routes = prune_while_locked
            qqma_session_routes._delete_openclaw_session_artifacts = lambda *_args: None
            result = qqma_session_routes.cleanup_expired_observed_sessions(
                now_ms=10_000_000,
                release_session_listeners=lambda session_ids, _not_after_ms: {
                    'ok': True,
                    'released': sorted(session_ids),
                    'not_subscribed': [],
                },
            )
            stdout, stderr = child.communicate(timeout=15)
            assert child.returncode == 0, stderr
            assert stdout.strip() == 'activated'
            assert result['pruned_sessions'] == 1
            stored = qqma_session_routes.all_routes()
            assert len(stored) == 1
            assert stored[0]['active_run_ids'] == ['run-after-cleanup']
            assert stored[0]['qqma_poll_state'] == 'pending'
        finally:
            if child is not None and child.poll() is None:
                child.terminate()
                child.wait(timeout=5)
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes._prune_session_map_for_routes = old_prune
            qqma_session_routes._delete_openclaw_session_artifacts = old_delete
            qqma_session_routes._JSON_CACHE.clear()


def test_local_worker_http_timeout_recovers_the_same_deterministic_run_id():
    script = textwrap.dedent(
        """
        import hashlib
        from unittest.mock import patch
        import scripts.test_adapter_runtime
        from qq_agent_service.app import openclaw_persistent_backend as backend

        request = {
            'request_id': 'worker-http-timeout-test',
            'session_key': 'agent:qqmanageragent:test:http-timeout',
            'submit_only': True,
            'timeout_seconds': 1,
        }
        expected = 'qqagent-' + hashlib.sha256(request['request_id'].encode()).hexdigest()[:32]
        with patch.object(backend.urllib.request, 'urlopen', side_effect=TimeoutError('timed out')):
            result = backend._run_server_worker(request, 'http://127.0.0.1:18916')
        assert result['reply_suppressed'] is True
        assert result['submit_receipt_recovered'] is True
        assert result['run_id'] == expected

        with patch.object(backend.urllib.request, 'urlopen', side_effect=ConnectionRefusedError(111, 'refused')):
            try:
                backend._run_server_worker(request, 'http://127.0.0.1:18916')
            except ConnectionRefusedError:
                pass
            else:
                raise AssertionError('connection refusal must not synthesize an accepted run')
        print('ok')
        """
    )
    completed = subprocess.run(
        [sys.executable, '-c', script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    assert completed.stdout.strip().endswith('ok')


def test_mirror_runtime_loop_blocks_on_event_wait_instead_of_scanning_routes():
    script = textwrap.dedent(
        """
        import scripts.test_adapter_runtime
        from qq_agent_service.app import qqma_session_mirror as mirror

        calls = []
        mirror.active_routes = lambda: [{
            'route_key': 'private:1',
            'session_id': 'agent:qqmanageragent:test:event-loop',
            'scene': 'private',
            'user_id': '1',
            'qqma_poll_state': 'pending',
            'qqma_poll_active': True,
            'qqma_poll_until_ms': 9_999_999_999_999,
            'active_run_ids': ['run-loop-1'],
        }]
        mirror._notify_expired_pending_routes = lambda **_kwargs: 0

        def wait_for_events(**kwargs):
            calls.append(kwargs)
            mirror.STOP.set()
            return {'events': [], 'stream_id': 'stream-test', 'connection_generation': 1}

        mirror._wait_for_listener_events = wait_for_events
        mirror.STOP.clear()
        mirror._loop('http://worker', 2.0, True, 1)
        assert len(calls) == 1, calls
        assert calls[0]['route_list'][0]['active_run_ids'] == ['run-loop-1']
        print('ok')
        """
    )
    completed = subprocess.run(
        [sys.executable, '-c', script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    assert completed.stdout.strip().endswith('ok')


def test_mirror_consumes_normalized_event_batch_without_worker_history_call():
    script = textwrap.dedent(
        """
        import scripts.test_adapter_runtime
        from qq_agent_service.app import qqma_session_mirror as mirror

        post_calls = []
        cursor_calls = []
        completed = []
        mirror._post_json = lambda *args, **kwargs: post_calls.append((args, kwargs)) or {}
        mirror._postprocess_final_output = lambda *_args, **_kwargs: ('done', {'user_id': '10001'}, [], [])
        mirror._enqueue_memory_build_from_output = lambda *_args, **_kwargs: None
        mirror._moderation_event_results = lambda *_args, **_kwargs: []
        mirror.request_plugin_decision = lambda *_args, **_kwargs: {'outcome': 'processed', 'result': {}}
        mirror.turn_for_run = lambda run_id: {
            'run_id': run_id,
            'task_type': 'chat',
            'speaker_user_id': '10001',
            'submitted_at_ms': 100,
            'reply_delivery': {},
        }
        mirror.update_route_cursor = lambda *args, **kwargs: cursor_calls.append((args, kwargs)) or True
        mirror._complete_terminal_route_runs = lambda route_key, run_ids, **kwargs: completed.append((route_key, tuple(run_ids), kwargs))
        mirror.send_group_reply = lambda *_args, **_kwargs: {'success': True, 'output_id': 'out-final', 'session_id': 'sess-event'}
        route = {
            'route_key': 'group:123',
            'session_id': 'sess-event',
            'scene': 'group',
            'group_id': '123',
            'active_run_ids': ['run-event'],
            'qqma_poll_state': 'pending',
            'qqma_poll_active': True,
            'qqma_poll_until_ms': 9_999_999_999_999,
            'last_seen_output_ids': [],
            'last_seen_timestamp_ms': 0,
        }
        delivered = mirror._scan_route(
            route,
            worker_url='http://worker',
            event_payload={
                'outputs': [{
                    'id': 'out-final',
                    'text': 'raw',
                    'timestamp_ms': 200,
                    'run_id': 'run-event',
                    'output_type': 'assistant_final',
                }],
                'gateway_event_cursor': 9,
                'stream_id': 'stream-event',
                'connection_generation': 4,
            },
        )
        assert delivered == 1
        assert post_calls == []
        assert completed == [('group:123', ('run-event',), {'status': 'final_delivered', 'output_id': 'out-final'})]
        assert any(call[1].get('gateway_event_cursor') == 9 for call in cursor_calls)
        print('ok')
        """
    )
    completed = subprocess.run(
        [sys.executable, '-c', script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    assert completed.stdout.strip().endswith('ok')


def test_terminal_error_is_acknowledged_only_after_notice_delivery_is_accepted():
    script = textwrap.dedent(
        """
        import scripts.test_adapter_runtime
        from qq_agent_service.app import qqma_session_mirror as mirror

        route = {
            'route_key': 'private:1',
            'session_id': 'sess-terminal',
            'scene': 'private',
            'user_id': '1',
            'active_run_ids': ['run-terminal'],
            'gateway_event_cursor': 0,
        }
        event = {
            'kind': 'run_terminal',
            'terminal_state': 'error',
            'run_id': 'run-terminal',
            'event_id': 'terminal-1',
            'cursor': 12,
        }
        completed = []
        cursors = []
        mirror.turn_for_run = lambda _run_id: {'task_type': 'chat'}
        mirror._complete_terminal_route_runs = lambda *args, **kwargs: completed.append((args, kwargs))
        mirror.update_route_cursor = lambda *args, **kwargs: cursors.append((args, kwargs))
        mirror.send_private_reply = lambda *_args, **_kwargs: {'success': False, 'delivery_status': 'failed'}
        assert mirror._handle_terminal_listener_event(
            route, event, dry_run=False, stream_id='stream-a', connection_generation=2,
        ) == 0
        assert completed == []
        assert cursors == []

        mirror.send_private_reply = lambda *_args, **_kwargs: {'success': False, 'delivery_status': 'unknown'}
        assert mirror._handle_terminal_listener_event(
            route, event, dry_run=False, stream_id='stream-a', connection_generation=2,
        ) == 1
        assert len(completed) == 1
        assert cursors[0][1]['gateway_event_cursor'] == 12
        print('ok')
        """
    )
    completed = subprocess.run(
        [sys.executable, '-c', script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    assert completed.stdout.strip().endswith('ok')


def test_bound_group_without_run_is_idle_and_not_listener_active():
    with _isolated_routes() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        try:
            qqma_session_routes.ROUTES_PATH = Path(td) / 'routes.json'
            route = qqma_session_routes.ensure_bound_group_session_observed(
                group_id='111840729',
                session_id=session_key_for_route('group:111840729'),
            )
            assert route['qqma_poll_active'] is False
            assert route['qqma_poll_state'] == 'idle'
            assert route['active_run_ids'] == []
            assert qqma_session_routes.active_routes() == []
        finally:
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes._JSON_CACHE.clear()


def test_exact_run_is_only_live_listener_and_terminal_closes_it():
    with _isolated_routes() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        try:
            qqma_session_routes.ROUTES_PATH = Path(td) / 'routes.json'
            route = qqma_session_routes.activate_route_polling(
                scene='group',
                group_id='111840729',
                user_id='',
                session_id=session_key_for_route('group:111840729'),
                run_id='run-listener-1',
                timeout_ms=60_000,
                gateway_event_stream_id='stream-live',
                gateway_connection_generation=4,
            )
            active = qqma_session_routes.active_routes()
            assert [item['route_key'] for item in active] == [route['route_key']]
            assert active[0]['active_run_ids'] == ['run-listener-1']
            assert active[0]['gateway_event_stream_id'] == 'stream-live'
            assert active[0]['gateway_connection_generation'] == 4
            qqma_session_routes.complete_route_runs(route['route_key'], ['run-listener-1'])
            stored = qqma_session_routes.all_routes()[0]
            assert stored['active_run_ids'] == []
            assert stored['qqma_poll_active'] is False
            assert stored['qqma_poll_state'] == 'idle'
            assert qqma_session_routes.active_routes() == []
        finally:
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes._JSON_CACHE.clear()


def test_gateway_event_watermark_is_bound_to_expected_session():
    with _isolated_routes() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        try:
            qqma_session_routes.ROUTES_PATH = Path(td) / 'routes.json'
            route = qqma_session_routes.upsert_route(
                scene='private', group_id='', user_id='10001', session_id='session-current',
            )
            assert qqma_session_routes.update_route_cursor(
                route['route_key'],
                gateway_event_cursor=17,
                gateway_event_stream_id='stream-a',
                gateway_connection_generation=3,
                expected_session_id='session-old',
            ) is False
            assert qqma_session_routes.update_route_cursor(
                route['route_key'],
                gateway_event_cursor=17,
                gateway_event_stream_id='stream-a',
                gateway_connection_generation=3,
                expected_session_id='session-current',
            ) is True
            stored = qqma_session_routes.all_routes()[0]
            assert stored['gateway_event_cursor'] == 17
            assert stored['gateway_event_stream_id'] == 'stream-a'
            assert stored['gateway_connection_generation'] == 3

            activated = qqma_session_routes.activate_route_polling(
                scene='private',
                group_id='',
                user_id='10001',
                session_id='session-current',
                run_id='run-new-stream',
                gateway_event_stream_id='stream-b',
                gateway_connection_generation=4,
            )
            assert activated['gateway_event_cursor'] == 0
            assert activated['gateway_event_stream_id'] == 'stream-b'
        finally:
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes._JSON_CACHE.clear()


if __name__ == '__main__':
    test_worker_owns_exact_session_event_subscription_and_gap_recovery()
    test_worker_subscribes_before_submit_and_delivers_exact_run_event_without_history()
    test_worker_uses_deterministic_run_for_ambiguous_submit_receipt_without_observer()
    test_worker_detects_local_listener_buffer_gap_once_for_exact_session()
    test_worker_history_endpoint_is_recovery_only_and_listener_wait_is_normal_path()
    test_worker_explicit_release_unsubscribes_clears_buffer_and_drops_late_event()
    test_worker_release_refuses_active_listener_lease_without_unsubscribing()
    test_worker_release_failure_keeps_subscription_and_buffer_fence()
    test_cleanup_releases_exact_listener_before_deleting_route_and_artifacts()
    test_cleanup_release_failure_retains_route_map_and_session_artifacts()
    test_cleanup_blocks_cross_process_activation_until_artifact_deletion_finishes()
    test_local_worker_http_timeout_recovers_the_same_deterministic_run_id()
    test_mirror_runtime_loop_blocks_on_event_wait_instead_of_scanning_routes()
    test_mirror_consumes_normalized_event_batch_without_worker_history_call()
    test_terminal_error_is_acknowledged_only_after_notice_delivery_is_accepted()
    test_bound_group_without_run_is_idle_and_not_listener_active()
    test_exact_run_is_only_live_listener_and_terminal_closes_it()
    test_gateway_event_watermark_is_bound_to_expected_session()
    print('ok')
