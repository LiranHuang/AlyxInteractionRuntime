import json
import hashlib
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bridge.adapters.dsh_client import DshClient, DshProtocolError, DshSubmissionUncertain, worker_request_to_content


class Handler(BaseHTTPRequestHandler):
    auth_count = 0
    bad_identity = False
    requests = []

    def log_message(self, *_args):
        pass

    def do_GET(self):
        type(self).auth_count += 1
        self.send_response(302)
        self.send_header('Set-Cookie', 'dsh_test=signed; HttpOnly; Path=/')
        self.end_headers()

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        type(self).requests.append(request)
        self.send_response(200 if self.path == '/air/v1/session' and self.headers.get('X-Air-Account') == 'alyx' and self.headers.get('Authorization') == 'Bearer ' + 'a' * 32 else 401)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        result = {'type': 'server-response', 'rpcId': 'wrong' if type(self).bad_identity else request['rpcId'], 'result': {'ok': True, 'value': {'accepted': True}}}
        self.wfile.write(json.dumps(result).encode())


class ClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        Handler.auth_count = 0
        Handler.bad_identity = False
        Handler.requests = []
        self.client = DshClient('127.0.0.1', self.server.server_port, f'127.0.0.1:{self.server.server_port}', 'alyx', 'a' * 32)

    def test_uncertain_submission_reaches_recharge_without_retry_or_false_receipt(self):
        with patch.dict(os.environ, {'OPENCLAW_CONFIG_PATH': str(Path(__file__).resolve()), 'OPENCLAW_BIN': str(Path(__file__).resolve())}):
            from plugins.arsenal.qqma_recharge_dispatcher import _submit_to_recharge_session
            from qq_agent_service.app import config_service
            with patch.object(config_service, 'get_active_agent_session_artifacts_dir', return_value=Path(__file__).parent), \
                 patch.object(config_service, 'get_active_chat_agent_id', return_value='test'):
                from qq_agent_service.app import model_backend

        with patch.object(model_backend, 'load_config', return_value={}), \
             patch.object(model_backend, '_log'), \
             patch.object(model_backend, 'generate_reply_via_persistent_session', side_effect=DshSubmissionUncertain('lane', 'candidate')) as submit:
            result = _submit_to_recharge_session('test', operator_user_id='1', source_order_id='order')
        self.assertEqual(submit.call_count, 1)
        self.assertFalse(result['submitted'])
        self.assertEqual(result['reason'], 'dsh_submission_unconfirmed')
        self.assertEqual(result['candidate_run_id'], 'candidate')
        from contextlib import nullcontext
        from plugins.arsenal import qqma_recharge_session_lifecycle as lifecycle
        record = {'state': 'SUBMIT_IN_FLIGHT', 'task_id': 'task', 'order_id': 'order'}
        with patch.object(lifecycle, '_lock', side_effect=nullcontext), \
             patch.object(lifecycle, '_read', return_value=record), \
             patch.object(lifecycle, '_write') as write:
            outcome = lifecycle.bind_submission({'task_id': 'task', 'source_order_id': 'order'}, result, execution_owned=True)
        self.assertFalse(outcome['ok'])
        self.assertEqual(write.call_args.args[0]['state'], 'HOLD_SUBMISSION_UNCONFIRMED')
        self.assertEqual(write.call_args.args[0]['candidate_run_id'], 'candidate')

    def test_account_scoped_rpc_does_not_exchange_owner_token(self):
        self.assertEqual(self.client.call('air.session.submit', {'account': 'alyx', 'requestId': '1'}), {'accepted': True})
        self.assertEqual(self.client.call('air.session.outputs', {'account': 'alyx', 'afterSeq': 0}), {'accepted': True})
        self.assertEqual(Handler.auth_count, 0)

    def test_rejects_wrong_rpc_identity(self):
        Handler.bad_identity = True
        with self.assertRaisesRegex(DshProtocolError, 'response identity'):
            self.client.call('air.session.submit', {'account': 'alyx'})

    def test_unknown_method_fails_before_authentication(self):
        with self.assertRaises(ValueError):
            self.client.call('session.delete', {})
        self.assertEqual(Handler.auth_count, 0)

    def test_rejects_other_account_before_transmission(self):
        with self.assertRaises(ValueError):
            self.client.call('air.session.submit', {'account': 'leon'})
        self.assertEqual(Handler.requests, [])

    def test_instance_configuration_resolves_only_named_environment_secret(self):
        cfg = {'dsh': {'host': '127.0.0.1', 'port': self.server.server_port,
                       'authority': f'127.0.0.1:{self.server.server_port}',
                       'account': 'alyx', 'credential_env': 'AIR_TEST_CLIENT_SECRET'}}
        with patch.dict(os.environ, {'AIR_TEST_CLIENT_SECRET': 'a' * 32}):
            client, account = DshClient.from_config(cfg)
            self.assertEqual(account, 'alyx')
            self.assertEqual(client.call('air.session.submit', {'account': account}), {'accepted': True})
            cfg['dsh']['host'] = 'external.invalid'
            with self.assertRaises(ValueError):
                DshClient.from_config(cfg)
            cfg['dsh']['host'] = '172.17.128.1'
            with self.assertRaises(ValueError):
                DshClient.from_config(cfg)
            cfg['dsh']['wsl_bridge'] = True
            client, account = DshClient.from_config(cfg)
            self.assertEqual(client._host, '172.17.128.1')
            self.assertEqual(account, 'alyx')

    def test_explicit_windows_user_credential_is_used_only_when_service_environment_lacks_it(self):
        cfg = {'dsh': {'host': '172.17.128.1', 'port': self.server.server_port,
                       'authority': f'127.0.0.1:{self.server.server_port}',
                       'account': 'alyx', 'credential_env': 'AIR_TEST_CLIENT_SECRET',
                       'wsl_bridge': True, 'windows_user_credential': True}}
        with patch.dict(os.environ, {}, clear=True), \
             patch('bridge.adapters.dsh_client._credential_from_windows_user_environment', return_value='c' * 32) as lookup:
            client, account = DshClient.from_config(cfg)
        self.assertEqual(account, 'alyx')
        self.assertEqual(client._credential, 'c' * 32)
        lookup.assert_called_once_with('AIR_TEST_CLIENT_SECRET')

    def test_windows_user_credential_uses_the_mounted_powershell_when_wsl_path_is_not_exported(self):
        from bridge.adapters.dsh_client import _credential_from_windows_user_environment
        with patch('bridge.adapters.dsh_client.os.name', 'posix'), \
             patch('bridge.adapters.dsh_client.os.path.exists', return_value=True), \
             patch('bridge.adapters.dsh_client.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=b'd' * 32)) as run:
            self.assertEqual(_credential_from_windows_user_environment('AIR_TEST_CLIENT_SECRET'), 'd' * 32)
        self.assertEqual(run.call_args.args[0][0], '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
        self.assertIn("'AIR_TEST_CLIENT_SECRET'", run.call_args.args[0][-1])

    def test_worker_submission_preserves_stable_identity_and_prompt(self):
        request = {'session_key': 'agent:test:group:42', 'trace_id': 'trace-1', 'submit_only': True, 'message': '【插件板块】\n你好', 'extra_system_prompt': 'business instructions'}
        receipt = self.client.submit_worker_request('alyx', request)
        self.assertEqual(receipt['run_id'], 'trace-1')
        self.assertTrue(receipt['reply_suppressed'])
        payload = Handler.requests[0]['payload']
        self.assertEqual(payload['requestId'], 'trace-1')
        self.assertEqual(payload['sessionId'], request['session_key'])
        self.assertEqual(payload['content'][0]['text'], request['message'])
        self.assertEqual(payload['extraSystemPrompt'], 'business instructions')
        self.assertEqual(payload['taskType'], 'chat')

    def test_worker_submission_rejects_unsupported_or_unidentified_requests(self):
        for request in [{'session_key': 's', 'message': 'hi', 'submit_only': True}, {'session_key': 's', 'trace_id': 't', 'message': 'hi', 'submit_only': False}]:
            with self.subTest(request=request), self.assertRaises((ValueError, DshProtocolError)):
                self.client.submit_worker_request('alyx', request)
        self.assertEqual(Handler.auth_count, 0)

    def test_idempotency_identity_matches_existing_catalog_recovery_handle(self):
        key = 'arsenal-catalog:run-1'
        request = {'session_key': 'catalog', 'idempotency_key': key, 'submit_only': True, 'message': 'scan'}
        expected = 'qqagent-' + hashlib.sha256(key.encode()).hexdigest()[:32]
        self.assertEqual(self.client.submit_worker_request('alyx', request)['run_id'], expected)
        self.assertEqual(self.client.submit_worker_request('alyx', request)['run_id'], expected)
        self.assertEqual([item['payload']['requestId'] for item in Handler.requests], [expected, expected])

    def test_completed_turns_correlate_only_active_runs_without_advancing_cursor(self):
        outputs = [{'id': 'turn-1', 'seq': 5, 'timestampMs': 123, 'requestIds': ['a', 'b', 'foreign'], 'status': 'completed', 'text': 'reply'}]
        def read(method, payload):
            self.assertEqual(method, 'air.session.outputs')
            self.assertIn('activeRequestIds', payload)
            return {'outputs': outputs}
        self.client.call = read
        self.assertEqual(self.client.completed_turns('alyx', 's', 0, ['a', 'b']), [
            {'id': 'turn-1', 'seq': 5, 'timestamp_ms': 123, 'run_ids': ['a', 'b'], 'request_ids': ['a', 'b', 'foreign'], 'status': 'completed', 'text': 'reply'}])
        self.assertEqual(self.client.completed_turns('alyx', 's', 0, ['other']), [])
        outputs[0]['seq'] = 0
        with self.assertRaises(DshProtocolError):
            self.client.completed_turns('alyx', 's', 0, ['a'])

    def test_request_status_validates_durable_evidence(self):
        self.client.call = lambda method, payload: {'state': 'claimed', 'seq': 9}
        self.assertEqual(self.client.request_status('alyx', 'session', 'run'), {'state': 'claimed', 'seq': 9})
        self.client.call = lambda method, payload: {'state': 'terminal', 'seq': 10}
        with self.assertRaises(DshProtocolError):
            self.client.request_status('alyx', 'session', 'run')
        with self.assertRaises(ValueError):
            self.client.request_status('leon', 'session', 'run')

    def test_cancel_request_preserves_uncertain_and_requested_outcomes(self):
        self.client.call = lambda method, payload: {'state': 'cancel_requested'}
        self.assertEqual(self.client.cancel_request('alyx', 'session', 'run'), {'state': 'cancel_requested'})
        self.client.call = lambda method, payload: {'state': 'invalid'}
        with self.assertRaises(DshProtocolError):
            self.client.cancel_request('alyx', 'session', 'run')
        with self.assertRaises(ValueError):
            self.client.cancel_request('leon', 'session', 'run')

    def test_lost_submit_receipt_recovers_only_exact_durable_acceptance(self):
        request = {'session_key': 's', 'trace_id': 'run', 'submit_only': True, 'message': 'hi'}
        for state in ['queued', 'claimed', 'terminal']:
            calls = []
            def call(method, payload):
                calls.append((method, payload))
                if method == 'air.session.submit':
                    raise ConnectionResetError('response lost')
                return {'state': state, 'seq': 5, **({'reason': 'completed'} if state == 'terminal' else {})}
            self.client.call = call
            result = self.client.submit_worker_request('alyx', request)
            self.assertTrue(result['submit_receipt_recovered'])
            self.assertEqual(result['run_id'], 'run')
            self.assertEqual([item[0] for item in calls], ['air.session.submit', 'air.session.requestStatus'])
            self.assertEqual(calls[1][1]['requestId'], 'run')
        self.client.call = lambda method, payload: (_ for _ in ()).throw(ConnectionResetError('response lost')) if method == 'air.session.submit' else {'state': 'unknown'}
        with self.assertRaises(DshSubmissionUncertain):
            self.client.submit_worker_request('alyx', request)
        self.client.call = lambda method, payload: (_ for _ in ()).throw(ConnectionResetError('response lost')) if method == 'air.session.submit' else {'state': 'canceled', 'seq': 6}
        with self.assertRaises(DshSubmissionUncertain):
            self.client.submit_worker_request('alyx', request)
        def failed_lookup(method, payload):
            if method == 'air.session.submit':
                raise ConnectionResetError('response lost')
            raise DshProtocolError('status unavailable')
        self.client.call = failed_lookup
        with self.assertRaisesRegex(DshSubmissionUncertain, 'unconfirmed'):
            self.client.submit_worker_request('alyx', request)
        self.client.call = lambda method, payload: (_ for _ in ()).throw(DshProtocolError('rejected'))
        with self.assertRaises(DshProtocolError):
            self.client.submit_worker_request('alyx', request)

    def test_worker_prompt_and_ten_images_are_preserved(self):
        image = {'type': 'image', 'mimeType': 'image/png', 'fileName': 'image.png', 'content': 'aGVsbG8='}
        blocks = worker_request_to_content({'message': '【插件板块】\nhello', 'attachments': [image] * 10})
        self.assertEqual(blocks[0], {'type': 'text', 'text': '【插件板块】\nhello'})
        self.assertEqual(len(blocks), 11)
        self.assertEqual(blocks[1], {'type': 'image', 'mediaType': 'image/png', 'data': 'aGVsbG8=', 'name': 'image.png'})

    def test_unconverted_context_and_images_fail_closed(self):
        for value in [{'image_tool_sources': [{'path': 'image'}]}, {'attachments': [{'type': 'image', 'mimeType': 'image/png', 'content': '?'}]}]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                worker_request_to_content({'message': 'hello', **value})

    def test_uses_existing_air_image_preparer_without_losing_sources(self):
        sources = [{'path': f'image-{i}'} for i in range(10)]
        image = {'type': 'image', 'mimeType': 'image/png', 'content': 'aGVsbG8='}
        blocks = worker_request_to_content({'message': 'hello', 'image_tool_sources': sources}, prepare_images=lambda items: [image for _ in items])
        self.assertEqual(len(blocks), 11)
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            worker_request_to_content({'message': 'hello', 'image_tool_sources': sources}, prepare_images=lambda _items: [image])


if __name__ == '__main__':
    unittest.main()
