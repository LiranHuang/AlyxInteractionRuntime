import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readBoundOutputs, submitBoundSession } from './dsh_session_adapter.mjs';

const request = { sessionId: 'air-123', cwd: 'D:\\AlyxWorkspaces', preset: 'alyx', requestId: 'message-1', content: [{ type: 'text', text: 'hello' }] };

function controller(header = { cwd: request.cwd, agentPreset: request.preset }, events = []) {
  const calls = [];
  const agent = { id: request.sessionId, session: { header, snapshotEvents: () => events } };
  return { calls, llm: { async resolveCallConfig(x) { return x; } }, agents: { async resolveAgent() { calls.push('resolve'); return { agent }; }, async serializeImageAdmission(_agent, fn) { return fn(); }, selectForNextRequest(_agent, value) { calls.push(value); } },
    async create() { calls.push('create'); throw new Error('unexpected create'); },
    async selectModel(value) { calls.push(value); },
    async prompt(value) { calls.push(value); return { accepted: true }; } };
}

test('reuses the bound session and requests Luna', async () => {
  const c = controller();
  assert.deepEqual(await submitBoundSession(c, request), { accepted: true });
  assert.deepEqual(c.calls[1], { provider: 'codex', model: 'gpt-6-luna' });
  assert.equal(c.calls[2].requestId, 'message-1');
  assert.equal(c.calls[2].mode, 'queue');
});

test('rejects workspace and current preset mismatches before prompting', async () => {
  const c = controller({ cwd: 'D:\\LeonYellowWorkspaces', agentPreset: 'alyx' });
  await assert.rejects(submitBoundSession(c, request), /workspace or preset mismatch/);
  assert.deepEqual(c.calls, ['resolve']);
  const changed = controller(undefined, [{ type: 'agent-preset/selected', data: { agentPreset: 'leon' } }]);
  await assert.rejects(submitBoundSession(changed, request), /workspace or preset mismatch/);
});

test('fails closed when session-only model selection is unavailable', async () => {
  const c = controller();
  delete c.agents.selectForNextRequest;
  await assert.rejects(submitBoundSession(c, request), /model selection is unavailable/);
  assert.deepEqual(c.calls, ['resolve']);
});

test('rejects a silently substituted session identity', async () => {
  const c = controller();
  c.agents.resolveAgent = async () => ({ error: { code: 'session/not-found' } });
  c.create = async () => ({ sessionId: 'different', agentPreset: 'alyx' });
  await assert.rejects(submitBoundSession(c, request), /different session/);
});

test('creates a missing session with the requested workspace and preset', async () => {
  const c = controller();
  const resolve = c.agents.resolveAgent;
  let first = true;
  c.agents.resolveAgent = async () => {
    if (first) { first = false; return { error: { code: 'session/not-found' } }; }
    return resolve();
  };
  c.create = async value => {
    assert.deepEqual(value, { sessionId: request.sessionId, cwd: request.cwd, agentPreset: 'alyx' });
    return { sessionId: request.sessionId, agentPreset: 'alyx' };
  };
  assert.deepEqual(await submitBoundSession(c, request), { accepted: true });
});

test('does not create a session when resolution fails for another reason', async () => {
  const c = controller();
  const failure = new Error('session writer held');
  failure.code = 'session/writer-held';
  c.agents.resolveAgent = async () => ({ error: failure });
  await assert.rejects(submitBoundSession(c, request), error => error === failure);
  assert.deepEqual(c.calls, []);
});

test('concurrent submissions create the bound session only once', async () => {
  const c = controller();
  const resolve = c.agents.resolveAgent;
  let exists = false;
  let creations = 0;
  c.agents.resolveAgent = async () => exists ? resolve() : { error: { code: 'session/not-found' } };
  c.create = async () => {
    creations++;
    await new Promise(resolve => setTimeout(resolve, 10));
    exists = true;
    return { sessionId: request.sessionId, agentPreset: request.preset };
  };
  await Promise.all([submitBoundSession(c, request), submitBoundSession(c, { ...request, requestId: 'message-2' })]);
  assert.equal(creations, 1);
  assert.deepEqual(c.calls.filter(x => x?.requestId).map(x => x.requestId), ['message-1', 'message-2']);
});

test('completed turn binds all queued request IDs and excludes incomplete output', async () => {
  const events = [
    { seq: 1, type: 'turn/start', data: { turn: 1 } },
    { seq: 2, type: 'user/message', data: { source: { kind: 'user', rpcId: 'r1' } } },
    { seq: 3, type: 'user/message', data: { source: { kind: 'user', rpcId: 'r2' } } },
    { seq: 4, type: 'assistant/message', data: { turn: 1, message: { content: [{ type: 'text', text: 'done' }] } } },
    { seq: 5, time: 1700000000123, type: 'turn/end', data: { turn: 1, reason: { kind: 'completed' } } },
    { seq: 6, type: 'turn/start', data: { turn: 2 } },
    { seq: 7, type: 'user/message', data: { source: { kind: 'user', rpcId: 'r3' } } },
    { seq: 8, type: 'assistant/message', data: { turn: 2, message: { content: [{ type: 'text', text: 'unfinished' }] } } },
  ];
  const c = { async inspect() { return { meta: { cwd: request.cwd, agentPreset: 'alyx' }, events }; } };
  const params = { sessionId: request.sessionId, cwd: request.cwd, preset: 'alyx', afterSeq: 0 };
  assert.deepEqual((await readBoundOutputs(c, params)).outputs, [{ id: 'air-123:5', turn: 1, seq: 5, timestampMs: 1700000000123, requestIds: ['r1', 'r2'], status: 'completed', text: 'done' }]);
  assert.deepEqual((await readBoundOutputs(c, { ...params, afterSeq: 5 })).outputs, []);
  await assert.rejects(readBoundOutputs(c, { ...params, preset: 'leon' }), /workspace or preset mismatch/);
  delete events[4].time;
  await assert.rejects(readBoundOutputs(c, params), /timestamp unavailable/);
});
