import { test } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { apply, sessionIdForAccount } from './dsh_air_plugin.mjs';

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
  const agent = { id: sessionIdForAccount('alyx', 's'), session: { header: { cwd: 'D:\\AlyxWorkspaces', agentPreset: 'alyx' }, snapshotEvents: () => [] } };
  const ctx = {
    effect(fn) { return fn(); },
    webServer: { getOrigin: () => origin, register(value) { route = value; return () => {}; } },
    llm: { async resolveCallConfig(x) { return x; } },
    sessionController: { agents: { async serializeImageAdmission(_agent, fn) { return fn(); }, selectForNextRequest(_agent, x) { calls.push(x); } }, async resolveAgent() { return { agent }; }, async prompt(x) { calls.push(x); return { accepted: true }; } },
  };
  try {
    apply(ctx, { accounts: {
      alyx: { cwd: 'D:\\AlyxWorkspaces', preset: 'alyx', tokenEnv: 'AIR_TEST_ALYX_TOKEN' },
      leon: { cwd: 'D:\\LeonYellowWorkspaces', preset: 'leon', tokenEnv: 'AIR_TEST_LEON_TOKEN' },
    } });
    const payload = { account: 'alyx', sessionId: 's', requestId: 'r', content: [{ type: 'text', text: 'hi' }] };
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
