import { test } from 'node:test';
import assert from 'node:assert/strict';
import { apply, sessionIdForAccount } from './dsh_air_plugin.mjs';

test('the authenticated endpoint pins account workspace and preset', async () => {
  let handler, matcher;
  const calls = [];
  const agent = { id: sessionIdForAccount('alyx', 's'), session: { header: { cwd: 'D:\\AlyxWorkspaces', agentPreset: 'alyx' }, snapshotEvents: () => [] } };
  const ctx = { connection: { rpc: { intercept(channel, match, fn) { assert.equal(channel, '/api'); matcher = match; handler = fn; } } },
    llm: { async resolveCallConfig(x) { return x; } },
    sessionController: { agents: { async serializeImageAdmission(_agent, fn) { return fn(); }, selectForNextRequest(_agent, x) { calls.push(x); } }, async resolveAgent() { return { agent }; }, async prompt(x) { calls.push(x); return { accepted: true }; } } };
  apply(ctx, { accounts: { alyx: { cwd: 'D:\\AlyxWorkspaces', preset: 'alyx' } } });
  assert.equal(matcher('air.session.submit'), true);
  const payload = { account: 'alyx', sessionId: 's', requestId: 'r', content: [{ type: 'text', text: 'hi' }] };
  assert.equal((await handler('air.session.submit', payload, AbortSignal.timeout(1000), { principal: { kind: 'guest' } })).ok, false);
  assert.equal((await handler('air.session.submit', { ...payload, preset: 'leon' }, AbortSignal.timeout(1000), { principal: { kind: 'owner' } })).ok, false);
  assert.equal(calls.length, 0);
  assert.deepEqual(await handler('air.session.submit', payload, AbortSignal.timeout(1000), { principal: { kind: 'owner' } }), { ok: true, value: { accepted: true } });
  assert.equal(calls[1].mode, 'queue');
});

test('account and binding jointly determine stable isolated session identities', () => {
  assert.equal(sessionIdForAccount('alyx', 'group:42'), sessionIdForAccount('alyx', 'group:42'));
  assert.notEqual(sessionIdForAccount('alyx', 'group:42'), sessionIdForAccount('leon', 'group:42'));
  assert.notEqual(sessionIdForAccount('alyx', 'group:42'), sessionIdForAccount('alyx', 'group:42:reset:1'));
});
