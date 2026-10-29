import { test } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import net from 'node:net';
import { fileURLToPath } from 'node:url';
import { apply, createWslBridge, sessionIdForAccount } from './dsh_air_plugin.mjs';

async function reservePort() {
  const server = net.createServer();
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  await new Promise(resolve => server.close(resolve));
  return port;
}

test('WSL bridge exposes only the AIR RPC and rewrites its Host to the loopback DSH origin', async () => {
  const upstream = http.createServer((req, res) => {
    assert.equal(req.method, 'POST');
    assert.equal(req.url, '/air/v1/session');
    assert.equal(req.headers.host, `127.0.0.1:${upstream.address().port}`);
    res.end('ok');
  });
  await new Promise(resolve => upstream.listen(0, '127.0.0.1', resolve));
  const bridge = createWslBridge({ host: '127.0.0.1', port: await reservePort(), allowedCidr: '127.0.0.1/32' }, new URL(`http://127.0.0.1:${upstream.address().port}`));
  await new Promise(resolve => bridge.once('listening', resolve));
  try {
    const result = await new Promise((resolve, reject) => {
      const request = http.request({ host: '127.0.0.1', port: bridge.address().port, path: '/air/v1/session', method: 'POST', headers: { Host: 'external.invalid', 'Content-Length': 0 } }, response => {
        let body = '';
        response.setEncoding('utf8');
        response.on('data', chunk => { body += chunk; });
        response.on('end', () => resolve({ status: response.statusCode, body }));
      });
      request.on('error', reject);
      request.end();
    });
    assert.deepEqual(result, { status: 200, body: 'ok' });
  } finally {
    await new Promise(resolve => bridge.close(resolve));
    await new Promise(resolve => upstream.close(resolve));
  }
});

test('account credentials isolate AIR sessions without DSH owner access', async () => {
  const previousA = process.env.AIR_TEST_ALYX_TOKEN;
  const previousB = process.env.AIR_TEST_LEON_TOKEN;
  process.env.AIR_TEST_ALYX_TOKEN = 'a'.repeat(32);
  process.env.AIR_TEST_LEON_TOKEN = 'b'.repeat(32);
  let route;
  const server = http.createServer((req, res) => route.handler(req, res));
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const calls = [];
  const sections = [];
  const agent = { id: sessionIdForAccount('alyx', 's'), status: 'idle', inbox: { hasPending: false, nextTurn: [], nextStep: [] }, ctx: { get(name) { return name === 'systemPrompt' ? { section(value) { sections.push(value); return () => {}; } } : undefined; } }, session: { header: { cwd: 'D:\\AlyxWorkspaces', agentPreset: 'alyx' }, snapshotEvents: () => [] } };
  const ctx = {
    effect(fn) { return fn(); },
    get(name) { return name === 'workspaceController' ? this.workspaceController : undefined; },
    webServer: { getOrigin: () => origin, register(value) { route = value; return () => {}; } },
    llm: { async resolveCallConfig(x) { return x; } },
    workspaceController: { async create(value) { return { workspace: { workspaceId: 'workspace-alyx', path: value.path } }; }, async insertSessionBefore() {} },
    sessionController: { agents: { async resolveAgent() { return { agent }; }, async serializeImageAdmission(_agent, fn) { return fn(); }, selectForNextRequest(_agent, x) { calls.push(x); } }, async prompt(x) { calls.push(x); return { accepted: true }; } },
  };
  try {
    apply(ctx, { accounts: {
      alyx: { cwd: 'D:\\AlyxWorkspaces', preset: 'alyx', tokenEnv: 'AIR_TEST_ALYX_TOKEN' },
      leon: { cwd: 'D:\\LeonYellowWorkspaces', preset: 'leon', tokenEnv: 'AIR_TEST_LEON_TOKEN' },
    } });
    const payload = { account: 'alyx', sessionId: 's', requestId: 'r', content: [{ type: 'text', text: 'hi' }], extraSystemPrompt: 'business' };
    const envelope = { type: 'client-request', rpcId: 'rpc', method: 'air.session.submit', payload };
    const send = (account, token, body = envelope, headers = {}) => fetch(origin + '/air/v1/session', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Air-Account': account, Authorization: 'Bearer ' + token, ...headers }, body: JSON.stringify(body) });
    assert.equal((await send('alyx', 'b'.repeat(32))).status, 401);
    assert.equal((await send('leon', 'b'.repeat(32))).status, 400);
    assert.equal((await send('alyx', 'a'.repeat(32), { ...envelope, payload: { ...payload, preset: 'leon' } })).status, 400);
    assert.equal((await send('alyx', 'a'.repeat(32), envelope, { Origin: 'https://other.invalid' })).status, 403);
    assert.equal(calls.length, 0);
    const response = await send('alyx', 'a'.repeat(32));
    assert.equal(response.status, 200);
    assert.deepEqual((await response.json()).result, { ok: true, value: { accepted: true } });
    assert.equal(calls[1].mode, 'queue');
    assert.equal(sections[0].text, 'business');
    assert.equal(calls[1].content[0].text, 'hi');
    ctx.sessionController.inspect = async () => ({ meta: agent.session.header, events: [
      { seq: 1, type: 'turn/start', data: { turn: 1 } },
      { seq: 2, type: 'user/message', data: { source: { kind: 'user', rpcId: 'r' } } },
      { seq: 3, type: 'assistant/message', data: { turn: 1, message: { content: [{ type: 'text', text: 'ok' }] } } },
      { seq: 4, time: 100, type: 'turn/end', data: { turn: 1, reason: { kind: 'completed' } } },
    ] });
    const outputRequest = { ...envelope, method: 'air.session.outputs', payload: { account: 'alyx', sessionId: 's', afterSeq: 0, activeRequestIds: ['other'] } };
    const filtered = await send('alyx', 'a'.repeat(32), outputRequest);
    assert.deepEqual((await filtered.json()).result.value.outputs, []);
    outputRequest.payload.activeRequestIds = ['r'];
    const found = await send('alyx', 'a'.repeat(32), outputRequest);
    assert.equal((await found.json()).result.value.outputs[0].text, 'ok');
    const status = await send('alyx', 'a'.repeat(32), { ...envelope, method: 'air.session.requestStatus', payload: { account: 'alyx', sessionId: 's', requestId: 'r' } });
    assert.deepEqual((await status.json()).result.value, { state: 'terminal', seq: 4, reason: 'completed' });
    const cancel = await send('alyx', 'a'.repeat(32), { ...envelope, method: 'air.session.cancelRequest', payload: { account: 'alyx', sessionId: 's', requestId: 'r' } });
    assert.deepEqual((await cancel.json()).result.value, { state: 'unknown' });
  } finally {
    if (previousA === undefined) delete process.env.AIR_TEST_ALYX_TOKEN; else process.env.AIR_TEST_ALYX_TOKEN = previousA;
    if (previousB === undefined) delete process.env.AIR_TEST_LEON_TOKEN; else process.env.AIR_TEST_LEON_TOKEN = previousB;
    await new Promise(resolve => server.close(resolve));
  }
});

test('account and binding jointly determine stable isolated session identities', () => {
  assert.equal(sessionIdForAccount('alyx', 'group:42'), sessionIdForAccount('alyx', 'group:42'));
  assert.notEqual(sessionIdForAccount('alyx', 'group:42'), sessionIdForAccount('leon', 'group:42'));
  assert.notEqual(sessionIdForAccount('alyx', 'group:42'), sessionIdForAccount('alyx', 'group:42:reset:1'));
});

test('authenticated business request registers only its own scoped tool', async () => {
  const old = process.env.AIR_TEST_BUSINESS_TOKEN;
  process.env.AIR_TEST_BUSINESS_TOKEN = 'c'.repeat(32);
  let route;
  const server = http.createServer((req, res) => route.handler(req, res));
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const registered = new Map();
  const events = [];
  const registry = { register(tool) { registered.set(tool.name, tool); return () => registered.delete(tool.name); } };
  const sections = { section() { return () => {}; } };
  const agent = { id: sessionIdForAccount('alyx', 'business'), status: 'idle', inbox: { hasPending: false },
    ctx: { get(name) { return name === 'tools' ? registry : name === 'systemPrompt' ? sections : undefined; } },
    session: { header: { cwd: 'D:\\AlyxWorkspaces', agentPreset: 'alyx' }, snapshotEvents: () => events } };
  const ctx = { effect(fn) { return fn(); }, get(name) { return name === 'attachments' ? { async saveImage() {} } : name === 'workspaceController' ? this.workspaceController : undefined; },
    webServer: { getOrigin: () => origin, register(value) { route = value; return () => {}; } },
    llm: { async resolveCallConfig(value) { return value; } },
    workspaceController: { async create(value) { return { workspace: { workspaceId: 'workspace-alyx', path: value.path } }; }, async insertSessionBefore() {} },
    sessionController: { agents: { async resolveAgent() { return { agent }; }, async serializeImageAdmission(_a, fn) { return fn(); }, selectForNextRequest() {} }, async prompt() { return { accepted: true }; } } };
  try {
    apply(ctx, { accounts: { alyx: { cwd: 'D:\\AlyxWorkspaces', preset: 'alyx', tokenEnv: 'AIR_TEST_BUSINESS_TOKEN', business: {
      tasks: ['arsenal_catalog_update_dispatch'], moduleRoot: fileURLToPath(new URL('../../plugins/qqma-recharge-action/dist/', import.meta.url)),
      imageRoots: [fileURLToPath(new URL('../../qq_agent_service/static/join/', import.meta.url))],
      api: { qqagentActionUrl: 'http://127.0.0.1/recharge', arsenalCatalogActionUrl: 'http://127.0.0.1/catalog', recordingProductUrl: 'http://127.0.0.1/record' },
    } } } });
    const payload = { account: 'alyx', sessionId: 'business', requestId: 'r', content: [{ type: 'text', text: 'scan' }], extraSystemPrompt: 'instructions', taskType: 'arsenal_catalog_update_dispatch' };
    const send = value => fetch(origin + '/air/v1/session', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Air-Account': 'alyx', Authorization: 'Bearer ' + 'c'.repeat(32) }, body: JSON.stringify({ type: 'client-request', rpcId: 'rpc', method: 'air.session.submit', payload: value }) });
    assert.equal((await send(payload)).status, 200);
    assert.deepEqual([...registered.keys()], ['arsenal_catalog_action']);
    const tool = registered.get('arsenal_catalog_action');
    const context = { agent, callId: 'test', signal: new AbortController().signal };
    const args = { action: 'waiting', page_type: 'shop_page', reason: 'visible loading' };
    events.push({ type: 'turn/start', data: { turn: 1 } }, { type: 'user/message', data: { source: { kind: 'user', rpcId: 'foreign' } } });
    await assert.rejects(tool.execute(args, context), /not authorized/);
    events[1].data.source.rpcId = 'r';
    const oldFetch = globalThis.fetch;
    globalThis.fetch = async () => ({ ok: true, async json() { return { result: { ok: true } }; } });
    try { assert.equal((await tool.execute(args, context)).content[0].type, 'text'); }
    finally { globalThis.fetch = oldFetch; }
    assert.equal((await send({ ...payload, requestId: 'r2', taskType: 'chat' })).status, 400);
    assert.deepEqual([...registered.keys()], ['arsenal_catalog_action']);
  } finally {
    if (old === undefined) delete process.env.AIR_TEST_BUSINESS_TOKEN; else process.env.AIR_TEST_BUSINESS_TOKEN = old;
    await new Promise(resolve => server.close(resolve));
  }
});
