from __future__ import annotations

"""Run two disposable AIR containers and prove their instance boundaries."""

import json
import os
import subprocess
import tempfile
import time
import urllib.request
import urllib.error
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
IMAGE = os.environ.get('ALYX_CONTAINER_SMOKE_IMAGE', 'alyx-interaction-runtime:container-smoke')


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(['docker', *args], cwd=ROOT, text=True, capture_output=True, check=check)


def _write_instance(root: Path, *, self_id: str, mock_host: str) -> Path:
    runtime = root / 'runtime'
    openclaw = root / 'openclaw'
    for directory in (
        runtime, openclaw, root / 'state', root / 'hot', root / 'artifacts',
        root / 'logs' / 'service', root / 'logs' / 'audit', root / 'media',
        root / 'host-runtime' / 'smoke', root / 'host-runner' / 'requests',
    ):
        directory.mkdir(parents=True)
    (runtime / 'alyx-runtime.runtime-config.yaml').write_text(
        'safe_root: /opt/alyx/alyx_interaction_runtime\n'
        'acl: {allowed_groups: ["987123"]}\n'
        'groups: {}\nroles: {}\nsecurity: {}\n'
        'manager: {enabled: false}\n'
        'agent_runtime: {active_agent_id: qqmanageragent}\n'
        'model_backend: {mode: air_mcp}\n'
        'outbound: {split_model_reply_on_newlines: true}\n'
        'async_reply: {enabled: false}\n'
        'external_dependencies: {}\n',
        encoding='utf-8',
    )
    (runtime / 'alyx-runtime.bridge.yaml').write_text(f'trigger: {{self_id: "{self_id}"}}\n', encoding='utf-8')
    (runtime / 'snowluma.yaml').write_text(
        'snowluma:\n'
        '  auth: {enabled: false, header_name: Authorization, token: ""}\n'
        '  mapping: {group_scene_route: qq_group_default, private_scene_route: qq_friend_default}\n'
        '  accounts:\n'
        f'    default: {{self_id: "{self_id}", api_base: "http://{mock_host}:3001"}}\n',
        encoding='utf-8',
    )
    (runtime / 'plugins.yaml').write_text(
        'plugins:\n'
        '  - name: ping\n'
        '    module: plugins.ping.plugin\n'
        '    factory: create_plugin\n'
        '    priority: 54\n'
        '    enabled: true\n'
        '  - name: interaction_trigger\n'
        '    module: plugins.interaction_trigger.plugin\n'
        '    factory: create_plugin\n'
        '    priority: 59\n'
        '    enabled: true\n'
        '    qqma_prompt_injection:\n'
        '      operation: interaction_trigger.qqma_prompt_fragments.v1\n'
        '    qqma_output_postprocessors:\n'
        '    - name: interaction_trigger_output_action\n'
        '      operation: interaction_trigger.qqma_output_action.v1\n'
        '      order: 90\n'
        '      metadata_keys: [user_id]\n'
        '    config:\n'
        '      router_capabilities:\n'
        '      - name: conversation-trigger\n'
        '        operation: interaction_trigger.conversation_trigger.v1\n',
        encoding='utf-8',
    )
    (openclaw / 'openclaw.json').write_text('{}\n', encoding='utf-8')
    return root


def _mount(source: Path, target: str, *, readonly: bool = False) -> str:
    suffix = ',readonly' if readonly else ''
    return f'type=bind,source={source.resolve()},target={target}{suffix}'


def _launch(name: str, root: Path, *, network: str) -> None:
    result = _docker(
        'run', '-d', '--name', name,
        '--label', 'alyx.container_smoke=true',
        '--network', network,
        '--mount', _mount(root / 'runtime', '/opt/alyx/runtime', readonly=True),
        '--mount', _mount(root / 'openclaw', '/opt/alyx/openclaw', readonly=True),
        '--mount', _mount(root / 'state', '/var/lib/alyx/state'),
        '--mount', _mount(root / 'hot', '/var/lib/alyx/hot'),
        '--mount', _mount(root / 'logs' / 'service', '/var/log/alyx/service'),
        '--mount', _mount(root / 'logs' / 'audit', '/var/log/alyx/audit'),
        '--mount', _mount(root / 'media', '/var/lib/alyx/media'),
        '--mount', _mount(root / 'artifacts', '/var/lib/alyx/artifacts'),
        '--mount', _mount(root / 'host-runtime' / 'smoke', '/opt/alyx/host-runtime', readonly=True),
        '--mount', _mount(root / 'host-runner' / 'requests', '/var/lib/alyx/host-runner/requests'),
        '-e', 'ALYX_RUNTIME_ROOT=/opt/alyx/runtime',
        '-e', 'ALYX_INBOUND_ADAPTER=snowluma',
        '-e', f'ALYX_INSTANCE={name}',
        '-e', 'ALYX_MCP_TOKEN=container-smoke-token-0123456789',
        '-e', f'ALYX_MCP_ALLOWED_HOSTS=127.0.0.1:*,localhost:*,[::1]:*,{name}:18911',
        '-e', 'ALYX_SNOWLUMA_ACCOUNT_POLL_SECONDS=1',
        '-e', 'ALYX_STATE_ROOT=/var/lib/alyx/state',
        '-e', 'ALYX_HOT_STATE_ROOT=/var/lib/alyx/hot',
        '-e', 'ALYX_TASK_DB_PATH=/var/lib/alyx/hot/air_tasks.sqlite3',
        '-e', 'ALYX_SERVICE_LOG_ROOT=/var/log/alyx/service',
        '-e', 'ALYX_AUDIT_ROOT=/var/log/alyx/audit',
        '-e', 'ALYX_AUDIT_PATH=/var/log/alyx/audit/audit.jsonl',
        '-e', 'ALYX_ARTIFACT_ROOT=/var/lib/alyx/artifacts',
        '-e', 'ALYX_WINDOWS_RUNTIME_ROOT=/opt/alyx/host-runtime',
        '-e', 'ALYX_RUNNER_REQUEST_ROOT=/var/lib/alyx/host-runner/requests',
        '-e', 'OPENCLAW_CONFIG_PATH=/opt/alyx/openclaw/openclaw.json',
        '-e', 'OPENCLAW_BIN=/usr/local/bin/openclaw',
        '-p', '127.0.0.1::18910',
        '-p', '127.0.0.1::18911',
        IMAGE, 'air',
    )
    assert result.stdout.strip(), result.stderr


def _published_ports(name: str) -> tuple[int, int]:
    last_state = ''
    for _ in range(30):
        inspect = json.loads(_docker('inspect', name).stdout)[0]
        last_state = str((inspect.get('State') or {}).get('Status') or '')
        values: list[int] = []
        for container_port in ('18910/tcp', '18911/tcp'):
            bindings = (inspect.get('NetworkSettings', {}).get('Ports', {}) or {}).get(container_port)
            if not isinstance(bindings, list) or len(bindings) != 1:
                values = []
                break
            values.append(int(bindings[0]['HostPort']))
        if len(values) == 2:
            return values[0], values[1]
        time.sleep(1)
    raise AssertionError(f'container_ports_unavailable:{name}:{last_state}')


def _health(port: int) -> dict:
    last_error: Exception | None = None
    for _ in range(30):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=1) as response:
                assert response.status == 200
                payload = json.loads(response.read().decode('utf-8'))
                assert payload.get('status') == 'ok'
                return payload
        except Exception as exc:  # startup is intentionally asynchronous
            last_error = exc
            time.sleep(1)
    raise AssertionError(f'container_health_unavailable:{last_error}')


def _mount_sources(name: str) -> dict[str, str]:
    inspect = json.loads(_docker('inspect', name).stdout)[0]
    mounts = inspect.get('Mounts') or []
    return {str(item['Destination']): str(item['Source']) for item in mounts if isinstance(item, dict)}


def _adapter_account_id(name: str) -> str:
    code = (
        'from app.adapter_runtime import build_qq_adapter_runtime; '
        'runtime = build_qq_adapter_runtime(public_asset_url_resolver=lambda *_: None); '
        'print(runtime.provider_config["accounts"]["default"]["self_id"])'
    )
    return _docker('exec', name, 'python3', '-c', code).stdout.strip()


def _container_logs(name: str) -> str:
    result = _docker('logs', '--tail', '30', name, check=False)
    internal = _docker('exec', name, 'sh', '-c', 'tail -n 15 /var/log/alyx/service/alyx.log 2>/dev/null || true', check=False)
    return (result.stdout + result.stderr + internal.stdout).strip()[-5000:]


def _assert_mcp(name: str, host_port: int, self_id: str, other_id: str) -> None:
    try:
        urllib.request.urlopen(f'http://127.0.0.1:{host_port}/mcp', timeout=2)
    except urllib.error.HTTPError as exc:
        assert exc.code == 401
    else:
        raise AssertionError('AIR MCP accepted an unauthenticated request')
    code = f'''import anyio,json,httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
def value(result):
 if result.is_error: raise AssertionError(result.content)
 if result.structured_content is not None: return result.structured_content
 return json.loads(result.content[0].text)
async def check():
 async with httpx2.AsyncClient(headers={{"Authorization":"Bearer container-smoke-token-0123456789"}}, timeout=httpx2.Timeout(10, read=30)) as http:
  async with Client(streamable_http_client("http://127.0.0.1:18911/mcp", http_client=http)) as client:
   tools = await client.list_tools()
   names = sorted(tool.name for tool in tools.tools)
   expected = ["air.message.ack", "air.message.receive", "air.message.reconcile_cursor", "air.message.send", "air.runtime_status", "air.session.bind", "air.session.rebind_archived", "air.task.claim", "air.task.complete", "air.task.fail", "air.task.heartbeat", "air.task.result", "air.task.status", "air.task.submit", "air.task.validate", "air.task.wait_claim"]
   assert names == expected, names
   submitted = value(await client.call_tool("air.task.submit", {{"account_id":"{self_id}","session_id":"private:contract-probe","scene":"private","user_id":"987654","message_id":"mcp-contract-probe","payload":{{"task_type":"chat","content":"hello","current_user_message":"hello","current_speaker":{{"user_id":"987654"}}}}}}))
   assert submitted["status"]["state"] == "pending"
   task_id = submitted["task_id"]
   claim = value(await client.call_tool("air.task.claim", {{"account_id":"{self_id}","adapter_id":"contract-probe"}}))["task"]
   assert claim["task_id"] == task_id and claim["backend_session_id"] == ""
   binding = value(await client.call_tool("air.session.bind", {{"task_id":task_id,"account_id":"{self_id}","adapter_id":"contract-probe","backend_session_id":"probe-session-1","claim_epoch":claim["claim_epoch"]}}))
   assert binding["backend_session_id"] == "probe-session-1"
   status = value(await client.call_tool("air.task.status", {{"task_id":task_id,"account_id":"{self_id}"}}))["task"]
   assert status["state"] == "claimed" and status["owner"] == "contract-probe"
   mismatch = await client.call_tool("air.task.claim", {{"account_id":"{other_id}","adapter_id":"dsh"}})
   assert mismatch.is_error
   print(json.dumps(names))
anyio.run(check)
'''
    result = _docker('exec', name, 'python3', '-c', code, check=False)
    assert result.returncode == 0, result.stderr or result.stdout
    assert 'air.task.claim' in json.loads(result.stdout.strip().splitlines()[-1])
    direct_client = _docker(
        'exec', name, 'python3', '-c',
        'from alyx_interaction_runtime.app.air_mcp_client import call_tool; '
        f'assert call_tool("air.runtime_status", {{}})["account_id"] == "{self_id}"',
        check=False,
    )
    assert direct_client.returncode == 0, direct_client.stderr or direct_client.stdout


def _post_group_message(port: int, self_id: str, message_id: int, *, group_id: int = 987123, mention: bool = False, text: str | None = None) -> dict:
    content = text if text is not None else ('ping' if mention else 'container admission probe')
    segments = ([{'type': 'at', 'data': {'qq': self_id}}] if mention else []) + [
        {'type': 'text', 'data': {'text': content}},
    ]
    event = {
        'post_type': 'message', 'message_type': 'group', 'group_id': group_id,
        'self_id': int(self_id), 'user_id': 987654, 'message_id': message_id,
        'time': int(time.time()), 'raw_message': content,
        'message': segments,
    }
    request = urllib.request.Request(
        f'http://127.0.0.1:{port}/api/v1/webhooks/snowluma',
        data=json.dumps(event).encode('utf-8'), headers={'Content-Type': 'application/json'}, method='POST',
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode('utf-8'))


def _assert_adapter_self_filter(name: str, self_id: str) -> None:
    code = (
        'import json; from app.adapter_runtime import build_qq_adapter_runtime, register_active_qq_adapter_runtime; '
        'from alyx_interaction_runtime.app.framework_bridge import build_framework_bridge; '
        'from plugins.interaction_trigger import runtime; '
        'r=build_qq_adapter_runtime(public_asset_url_resolver=lambda *_: None); register_active_qq_adapter_runtime(r); '
        'b=build_framework_bridge(); runtime.configure({}, self_user_ids_provider=b.self_user_ids); '
        f'result=runtime.record_group_batch_message(group_id="987123", user_id="{self_id}", message_id="1", text="self"); '
        'print(json.dumps({"ids": sorted(b.self_user_ids()), "result": result}))'
    )
    result = json.loads(_docker('exec', '-e', 'PYTHONDONTWRITEBYTECODE=1', name, 'python3', '-c', code).stdout)
    assert result['ids'] == [self_id]
    assert result['result']['reason'] == 'excluded_or_missing_id'


def _assert_text_attachment_plugin(name: str) -> None:
    code = (
        'import json,base64; from types import SimpleNamespace; '
        'from alyx_plugin_sdk import PluginContext,PluginServices; '
        'from plugins.text_attachments.plugin import TextAttachmentsPlugin,OPERATION; '
        'bridge=SimpleNamespace(resolve_inbound_file=lambda _: {"ok":True,"source_kind":"inline","content_base64":base64.b64encode(b"container text").decode()}); '
        'plugin=TextAttachmentsPlugin(services=PluginServices(framework=bridge)); '
        'payload={"group_id":"987123","message_id":"1","media":{"files":[{"file_id":"1","name":"file.txt"}]}}; '
        'result=plugin.on_message(PluginContext(content="",extras={"_alyx_internal_operation":OPERATION,"_alyx_internal_payload":payload})).payload["decision"]; '
        'print(json.dumps({"facts":len(result["source_facts"]),"text":result["fragments"][0]["lines"][-1]}))'
    )
    result = json.loads(_docker('exec', '-e', 'PYTHONDONTWRITEBYTECODE=1', name, 'python3', '-c', code).stdout)
    assert result == {'facts': 1, 'text': 'container text'}


def _assert_legacy_reply_paths_absent(name: str) -> None:
    code = (
        'import json,sys; from pathlib import Path; from app.main import app; '
        'legacy=["alyx_interaction_runtime.app.openclaw_persistent_backend","alyx_interaction_runtime.app.qqma_session_mirror",'
        '"alyx_interaction_runtime.app.private_history_reconciler"]; '
        'print(json.dumps({"loaded":[item for item in legacy if item in sys.modules],'
        '"relay_route":any(getattr(route,"path","")=="/internal/qqma-source-reply-event" for route in app.routes),'
        '"relay_module":Path("/opt/alyx/alyx_interaction_runtime/app/qqma_source_reply_relay.py").exists(),'
        '"relay_plugin":Path("/opt/alyx/plugins/qqma-source-reply-relay").exists(),'
        '"history_module":Path("/opt/alyx/alyx_interaction_runtime/app/private_history_reconciler.py").exists(),'
        '"mirror_module":Path("/opt/alyx/alyx_interaction_runtime/app/qqma_session_mirror.py").exists()}))'
    )
    result = json.loads(_docker('exec', '-e', 'PYTHONDONTWRITEBYTECODE=1', name, 'python3', '-c', code).stdout)
    assert result == {
        'loaded': [], 'relay_route': False, 'relay_module': False,
        'relay_plugin': False, 'history_module': False, 'mirror_module': False,
    }


def _post_private_ping(port: int, self_id: str, message_id: int, text: str = 'ping') -> dict:
    event = {
        'post_type': 'message', 'message_type': 'private', 'self_id': int(self_id),
        'user_id': 987654, 'message_id': message_id, 'time': int(time.time()),
        'raw_message': text, 'message': [{'type': 'text', 'data': {'text': text}}],
    }
    request = urllib.request.Request(
        f'http://127.0.0.1:{port}/api/v1/webhooks/snowluma',
        data=json.dumps(event).encode('utf-8'), headers={'Content-Type': 'application/json'}, method='POST',
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode('utf-8'))


_MOCK_ONEBOT = '''import json, os, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
account = os.environ['MOCK_ACCOUNT']
events = []
class Handler(BaseHTTPRequestHandler):
 def do_POST(self):
  body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))) or b'{}')
  if self.path == '/get_login_info':
   raw = json.dumps({'status': 'ok', 'retcode': 0, 'data': {'user_id': int(account), 'nickname': 'mock-' + account}}).encode(); self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw); return
  if self.path == '/get_status':
   raw = json.dumps({'status': 'ok', 'retcode': 0, 'data': {'online': True, 'good': True}}).encode(); self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw); return
  if self.path == '/generate':
   session = body['session_key']; run = 'mock-run-' + account
   print(json.dumps({'path': '/generate', 'session_key': session, 'submit_only': body.get('submit_only'), 'strategy_present': '【本轮回复策略】' in str(body.get('message') or '')}), flush=True)
   annotation = json.dumps({'contract':'air-model-response.v1','safety':'ok','reason':'','metadata':{}})
   output = {'id': 'mock-output-' + account, 'run_id': run, 'timestamp_ms': int(time.time()*1000), 'text': 'MOCK_MODEL_' + account + '\\n' + annotation}
   events.append({'kind': 'output', 'session_key': session, 'run_id': run, 'cursor': 1, 'event_id': 'mock-event-' + account, 'output': output})
   data = {'ok': True, 'reply_suppressed': True, 'run_id': run, 'event_stream_id': 'mock-stream-' + account, 'event_connection_generation': 1}
   raw = json.dumps(data).encode(); self.send_response(200); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw); return
  if self.path == '/session-events/wait':
   subscriptions = body.get('subscriptions') or []
   matches = [event for event in events if any(s.get('session_key') == event['session_key'] and event['run_id'] in (s.get('active_run_ids') or []) and int(s.get('cursor') or 0) < event['cursor'] for s in subscriptions)]
   if not matches: time.sleep(0.1)
   raw = json.dumps({'ok': True, 'events': matches, 'stream_id': 'mock-stream-' + account, 'connection_generation': 1}).encode(); self.send_response(200); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw); return
  if self.path in ('/send_private_msg', '/send_group_msg'): print(json.dumps({'path': self.path, 'body': body}), flush=True)
  data = {'message_id': 12345} if self.path in ('/send_private_msg', '/send_group_msg') else {}
  raw = json.dumps({'status': 'ok', 'retcode': 0, 'data': data}).encode()
  self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
 def log_message(self, *args): pass
ThreadingHTTPServer(('0.0.0.0', 3001), Handler).serve_forever()
'''


_MOCK_MCP_ADAPTER = '''import anyio,json,os,httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
account=os.environ['AIR_ACCOUNT']; url=os.environ['AIR_MCP_URL']; adapter='mock-platform'
def value(result):
 if result.is_error: raise RuntimeError(result.content)
 if result.structured_content is not None: return result.structured_content
 return json.loads(result.content[0].text)
async def connected():
 headers={'Authorization':'Bearer container-smoke-token-0123456789'}
 async with httpx2.AsyncClient(headers=headers,timeout=httpx2.Timeout(10,read=30)) as http:
  async with Client(streamable_http_client(url,http_client=http)) as client:
   print(json.dumps({'ready':True}),flush=True)
   while True:
    task=value(await client.call_tool('air.task.claim',{'account_id':account,'adapter_id':adapter}))['task']
    if task is None:
     await anyio.sleep(0.1); continue
    request=task['payload']['model_request']; response_contract=request['response_contract']
    assert request['contract']=='air-model-request.v1' and response_contract['contract']=='air-model-response.v1'
    assert response_contract['format']=='text_with_optional_json' and response_contract['strict'] is True
    assert 'reply' not in response_contract['schema']['properties']
    assert 'air-model-response.v1' in request['extra_system_prompt']
    session=task.get('backend_session_id') or ('mock-session-'+task['session_id'])
    if not task.get('backend_session_id'):
     value(await client.call_tool('air.session.bind',{'task_id':task['task_id'],'account_id':account,'adapter_id':adapter,'backend_session_id':session,'claim_epoch':task['claim_epoch']}))
    output='MOCK_MODEL_'+account+'_LINE_1\\nMOCK_MODEL_'+account+'_LINE_2\\n'+json.dumps({'contract':'air-model-response.v1','safety':'ok','reason':'','metadata':{}})
    validation=value(await client.call_tool('air.task.validate',{'task_id':task['task_id'],'account_id':account,'adapter_id':adapter,'claim_epoch':task['claim_epoch'],'output':output}))
    assert validation=={'valid':True,'reason':''}
    value(await client.call_tool('air.task.complete',{'task_id':task['task_id'],'account_id':account,'adapter_id':adapter,'claim_epoch':task['claim_epoch'],'output':output}))
    print(json.dumps({'task_id':task['task_id'],'session_id':task['session_id'],'backend_session_id':session}),flush=True)
async def main():
 while True:
  try: await connected()
  except Exception as exc:
   print(json.dumps({'connection_error':type(exc).__name__,'detail':str(exc)[:200]}),flush=True)
   await anyio.sleep(0.2)
anyio.run(main)
'''


def _launch_mock_adapter(name: str, air_name: str, account: str, network: str) -> None:
    result = _docker(
        'run', '-d', '--name', name, '--network', network,
        '-e', f'AIR_ACCOUNT={account}',
        '-e', f'AIR_MCP_URL=http://{air_name}:18911/mcp',
        '--entrypoint', 'python3', IMAGE, '-u', '-c', _MOCK_MCP_ADAPTER,
    )
    assert result.stdout.strip(), result.stderr


def _wait_mock_adapter_ready(name: str) -> None:
    for _ in range(30):
        result = _docker('logs', name, check=False)
        for line in result.stdout.splitlines():
            try:
                if json.loads(line).get('ready') is True:
                    return
            except (json.JSONDecodeError, AttributeError):
                continue
        inspect = json.loads(_docker('inspect', name).stdout)[0]
        if (inspect.get('State') or {}).get('Status') == 'exited':
            raise AssertionError(f'mock_adapter_exited:{name}:{result.stderr or result.stdout}')
        time.sleep(1)
    raise AssertionError(f'mock_adapter_not_ready:{name}')


def _mock_delivery_events(name: str, path: str, *, contains: str = '') -> list[dict]:
    result = _docker('logs', name, check=False)
    events: list[dict] = []
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get('path') == path and contains in json.dumps(event, ensure_ascii=False):
            events.append(event['body'])
    return events


def _wait_mock_delivery(name: str, path: str, *, contains: str = '') -> dict:
    for _ in range(30):
        events = _mock_delivery_events(name, path, contains=contains)
        if events:
            return events[-1]
        time.sleep(1)
    raise AssertionError(f'mock_delivery_missing:{name}')


def _wait_mock_delivery_after(name: str, path: str, previous_count: int, *, contains: str = '', minimum_advance: int = 1) -> dict:
    for _ in range(30):
        events = _mock_delivery_events(name, path, contains=contains)
        if len(events) >= previous_count + max(1, int(minimum_advance)):
            return events[-1]
        time.sleep(1)
    raise AssertionError(f'mock_delivery_did_not_advance:{name}:{path}:{previous_count}')


def test_ping_only_strips_the_current_bot_mention() -> None:
    from plugins.ping.runtime import try_handle
    segments = [{'type': 'at', 'data': {'qq': '10001'}}, {'type': 'text', 'data': {'text': ' ping'}}]
    assert try_handle('@Alyx ping', {'bot_self_id': '10001', 'message_segments': segments}) == 'pong'
    assert try_handle('@Alyx ping', {'bot_self_id': '10002', 'message_segments': segments}) is None
    assert try_handle('ping', {'bot_self_id': '10001', 'message_segments': []}) == 'pong'
    assert try_handle('@Alyx ping @other', {'bot_self_id': '10001', 'message_segments': segments + [{'type': 'at', 'data': {'qq': '10002'}}]}) is None


def main() -> None:
    if _docker('image', 'inspect', IMAGE, check=False).returncode != 0:
        raise AssertionError(f'container_image_missing:{IMAGE}')
    suffix = uuid.uuid4().hex[:10]
    names = [f'alyx-container-smoke-{suffix}-alpha', f'alyx-container-smoke-{suffix}-beta']
    mocks = [f'alyx-container-smoke-{suffix}-mock-alpha', f'alyx-container-smoke-{suffix}-mock-beta']
    adapters = [f'alyx-container-smoke-{suffix}-adapter-alpha', f'alyx-container-smoke-{suffix}-adapter-beta']
    network = f'alyx-container-smoke-{suffix}-network'
    try:
        _docker('network', 'create', network)
        for mock, account in zip(mocks, ('10001', '10002')):
            _docker('run', '-d', '--name', mock, '--network', network, '-e', f'MOCK_ACCOUNT={account}', '--entrypoint', 'python3', IMAGE, '-u', '-c', _MOCK_ONEBOT)
        with tempfile.TemporaryDirectory(prefix='alyx-container-smoke-') as raw_root:
            root = Path(raw_root)
            alpha = _write_instance(root / 'alpha', self_id='10001', mock_host=mocks[0])
            beta = _write_instance(root / 'beta', self_id='10002', mock_host=mocks[1])
            _launch(names[0], alpha, network=network)
            _launch(names[1], beta, network=network)
            published = [_published_ports(name) for name in names]
            alpha_health = _health(published[0][0])
            beta_health = _health(published[1][0])
            assert alpha_health['service'] == beta_health['service'] == 'alyx-unified'
            assert _adapter_account_id(names[0]) == '10001'
            assert _adapter_account_id(names[1]) == '10002'
            ports = [pair[0] for pair in published]
            for _ in range(20):
                if all(_post_group_message(port, self_id, 1)['reason'] != 'snowluma_account_not_ready' for port, self_id in zip(ports, ('10001', '10002'))):
                    break
                time.sleep(0.5)
            else:
                raise AssertionError('in-process SnowLuma account lifecycle did not become ready')
            _assert_mcp(names[0], published[0][1], '10001', '10002')
            _assert_mcp(names[1], published[1][1], '10002', '10001')
            for adapter, air_name, account in zip(adapters, names, ('10001', '10002')):
                _launch_mock_adapter(adapter, air_name, account, network)
            for adapter in adapters:
                _wait_mock_adapter_ready(adapter)
            _assert_adapter_self_filter(names[0], '10001')
            _assert_adapter_self_filter(names[1], '10002')
            for name in names:
                _assert_text_attachment_plugin(name)
                _assert_legacy_reply_paths_absent(name)
            assert _post_group_message(ports[0], '10001', 2, group_id=987124)['reason'] == 'group_not_allowed'
            assert _post_group_message(ports[1], '10002', 3, group_id=987124)['reason'] == 'group_not_allowed'
            assert _post_group_message(ports[0], '10002', 4)['reason'] == 'snowluma_account_generation_mismatch'
            assert _post_group_message(ports[1], '10001', 5)['reason'] == 'snowluma_account_generation_mismatch'
            for idx, self_id in enumerate(('10001', '10002')):
                assert _post_private_ping(ports[idx], self_id, 10 + idx)['accepted'] is True
                delivery = _wait_mock_delivery(mocks[idx], '/send_private_msg')
                assert str(delivery.get('user_id')) == '987654' and 'pong' in json.dumps(delivery, ensure_ascii=False)
                assert _post_group_message(ports[idx], self_id, 20 + idx, mention=True)['accepted'] is True
                delivery = _wait_mock_delivery(mocks[idx], '/send_group_msg')
                assert str(delivery.get('group_id')) == '987123' and 'pong' in json.dumps(delivery, ensure_ascii=False)
                model_group_before = len(_mock_delivery_events(mocks[idx], '/send_group_msg', contains=f'MOCK_MODEL_{self_id}'))
                assert _post_group_message(ports[idx], self_id, 30 + idx, mention=True, text='model boundary probe')['accepted'] is True
                delivery = _wait_mock_delivery_after(
                    mocks[idx], '/send_group_msg', model_group_before,
                    contains=f'MOCK_MODEL_{self_id}', minimum_advance=2,
                )
                assert str(delivery.get('group_id')) == '987123'
                group_parts = _mock_delivery_events(mocks[idx], '/send_group_msg', contains=f'MOCK_MODEL_{self_id}')[-2:]
                assert f'MOCK_MODEL_{self_id}_LINE_1' in json.dumps(group_parts[0], ensure_ascii=False)
                assert f'MOCK_MODEL_{self_id}_LINE_2' in json.dumps(group_parts[1], ensure_ascii=False)
                model_private_before = len(_mock_delivery_events(mocks[idx], '/send_private_msg', contains=f'MOCK_MODEL_{self_id}'))
                assert _post_private_ping(ports[idx], self_id, 40 + idx, text='private model boundary probe')['accepted'] is True
                private_delivery = _wait_mock_delivery_after(
                    mocks[idx], '/send_private_msg', model_private_before,
                    contains=f'MOCK_MODEL_{self_id}', minimum_advance=2,
                )
                assert str(private_delivery.get('user_id')) == '987654'
                private_parts = _mock_delivery_events(mocks[idx], '/send_private_msg', contains=f'MOCK_MODEL_{self_id}')[-2:]
                assert f'MOCK_MODEL_{self_id}_LINE_1' in json.dumps(private_parts[0], ensure_ascii=False)
                assert f'MOCK_MODEL_{self_id}_LINE_2' in json.dumps(private_parts[1], ensure_ascii=False)
                adapter_log = _docker('logs', adapters[idx]).stdout
                completed = [json.loads(line) for line in adapter_log.splitlines() if '"task_id"' in line]
                assert len(completed) >= 2
                assert f'MOCK_MODEL_{("10002" if self_id == "10001" else "10001")}' not in adapter_log
                assert '"path": "/generate"' not in _docker('logs', mocks[idx]).stdout
            recovery_count = len(_mock_delivery_events(mocks[0], '/send_group_msg', contains='MOCK_MODEL_10001'))
            _docker('rm', '-f', adapters[0])
            assert _post_group_message(
                ports[0], '10001', 50, mention=True, text='restart recovery probe',
            )['accepted'] is True
            _docker('restart', names[0])
            published[0] = _published_ports(names[0])
            ports[0] = published[0][0]
            _health(ports[0])
            _launch_mock_adapter(adapters[0], names[0], '10001', network)
            recovered = _wait_mock_delivery_after(
                mocks[0], '/send_group_msg', recovery_count, contains='MOCK_MODEL_10001',
            )
            assert str(recovered.get('group_id')) == '987123'
            recovery_log = _docker('logs', adapters[0]).stdout
            assert '"session_id": "group:987123"' in recovery_log
            assert '"backend_session_id": "mock-session-group:987123"' in recovery_log
            assert '"path": "/generate"' not in _docker('logs', mocks[0]).stdout
            alpha_mounts, beta_mounts = _mount_sources(names[0]), _mount_sources(names[1])
            for destination in (
                '/opt/alyx/runtime', '/opt/alyx/openclaw', '/var/lib/alyx/state',
                '/var/lib/alyx/hot', '/var/log/alyx/service', '/var/log/alyx/audit',
                '/var/lib/alyx/media', '/var/lib/alyx/artifacts', '/opt/alyx/host-runtime',
                '/var/lib/alyx/host-runner/requests',
            ):
                assert alpha_mounts[destination] != beta_mounts[destination]
    except Exception as exc:
        details = '; '.join(
            f'{name}:{_container_logs(name)}'
            for name in names + adapters
        )
        raise AssertionError(f'{exc}; container_logs={details}') from exc
    finally:
        for adapter in adapters:
            _docker('rm', '-f', adapter, check=False)
        for name in names:
            _docker('rm', '-f', name, check=False)
            _docker(
                'volume', 'rm', f'{name}-state', f'{name}-logs',
                f'{name}-hot', f'{name}-audit', check=False,
            )
        for mock in mocks:
            _docker('rm', '-f', mock, check=False)
        _docker('network', 'rm', network, check=False)
    print('OK: two one-runtime AIR containers isolate SnowLuma ingress, authenticated MCP, account state, plugins and outbound delivery')


if __name__ == '__main__':
    main()
