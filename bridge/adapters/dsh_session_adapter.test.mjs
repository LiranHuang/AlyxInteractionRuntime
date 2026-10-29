import { test } from 'node:test';
import assert from 'node:assert/strict';
import { cancelBoundRequest, readBoundOutputs, readBoundRequestStatus, submitBoundSession } from './dsh_session_adapter.mjs';

const request = { sessionId: 'air-123', cwd: 'D:\\AlyxWorkspaces', preset: 'alyx', requestId: 'message-1', content: [{ type: 'text', text: 'hello' }] };

function controller(header = { cwd: request.cwd, agentPreset: request.preset }, events = []) {
  const calls = [];
  const agent = { id: request.sessionId, session: { header, snapshotEvents: () => events } };
  return { calls, llm: { async resolveCallConfig(x) { return x; } }, agents: { async resolveAgent() { calls.push('resolve'); return { agent }; }, async serializeImageAdmission(_agent, fn) { return fn(); }, selectForNextRequest(_agent, value) { calls.push(value); } },
    workspaceController: { async create(value) { calls.push({ workspaceCreate: value }); return { workspace: { workspaceId: 'workspace-alyx', path: request.cwd } }; }, async insertSessionBefore(value) { calls.push({ workspaceInsert: value }); return { workspaceId: 'workspace-alyx', path: request.cwd, sessionIds: [value.sessionId] }; } },
    async create() { calls.push('create'); throw new Error('unexpected create'); },
    async selectModel(value) { calls.push(value); },
    async prompt(value) { calls.push(value); return { accepted: true }; } };
}

test('reuses the bound session and requests Luna', async () => {
  const c = controller();
  assert.deepEqual(await submitBoundSession(c, request, undefined, c.llm, undefined, c.workspaceController), { accepted: true });
  assert.deepEqual(c.calls[1], { workspaceCreate: { path: request.cwd } });
  assert.deepEqual(c.calls[2], { workspaceInsert: { workspaceId: 'workspace-alyx', sessionId: request.sessionId } });
  assert.deepEqual(c.calls[3], { provider: 'codex', model: 'gpt-6-luna' });
  assert.equal(c.calls[4].requestId, 'message-1');
  assert.equal(c.calls[4].mode, 'queue');
});

test('session preparation runs on the resolved bound agent before prompt', async () => {
  const c = controller();
  let prepared;
  await submitBoundSession(c, request, undefined, c.llm, async agent => { prepared = agent; });
  assert.equal(prepared.id, request.sessionId);
  assert.ok(c.calls.some(value => value?.requestId === request.requestId));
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
  assert.deepEqual(c.calls, ['resolve', { workspaceCreate: { path: request.cwd } }, { workspaceInsert: { workspaceId: 'workspace-alyx', sessionId: request.sessionId } }]);
});

test('fails closed when DSH resolves a different workspace registry entry', async () => {
  const c = controller();
  c.workspaceController.create = async () => ({ workspace: { workspaceId: 'workspace-leon', path: 'D:\\LeonYellowWorkspaces' } });
  await assert.rejects(submitBoundSession(c, request), /returned a different workspace/);
  assert.equal(c.calls.some(value => value?.requestId === request.requestId), false);
});

test('business instructions are scoped to one idle session and cannot change while busy', async () => {
  const c = controller();
  const resolved = await c.agents.resolveAgent();
  const agent = resolved.agent;
  const sections = new Map();
  agent.status = 'idle';
  agent.inbox = { hasPending: false };
  const systemPrompt = { section(value) {
    if (sections.has(value.name)) throw new Error('duplicate section');
    sections.set(value.name, value);
    return () => sections.delete(value.name);
  } };
  agent.ctx = { get: name => name === 'systemPrompt' ? systemPrompt : undefined };
  await submitBoundSession(c, { ...request, extraSystemPrompt: 'trusted {{literal}}' });
  assert.deepEqual(sections.get('air:business-instructions'), { name: 'air:business-instructions', order: 1000000, text: 'trusted {{literal}}', interpolate: false });
  agent.status = 'running';
  await submitBoundSession(c, { ...request, requestId: 'same', extraSystemPrompt: 'trusted {{literal}}' });
  await assert.rejects(submitBoundSession(c, { ...request, requestId: 'changed', extraSystemPrompt: 'other' }), /session busy/);
  await assert.rejects(submitBoundSession(c, { ...request, requestId: 'empty' }), /session busy/);
  assert.equal(sections.get('air:business-instructions').text, 'trusted {{literal}}');
  agent.status = 'idle';
  await submitBoundSession(c, { ...request, requestId: 'clear' });
  assert.equal(sections.size, 0);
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
  const params = { sessionId: request.sessionId, cwd: request.cwd, preset: 'alyx', afterSeq: 0, activeRequestIds: ['r1', 'r2', 'r3'] };
  assert.deepEqual((await readBoundOutputs(c, params)).outputs, [{ id: 'air-123:5', turn: 1, seq: 5, timestampMs: 1700000000123, requestIds: ['r1', 'r2'], status: 'completed', text: 'done' }]);
  assert.deepEqual((await readBoundOutputs(c, { ...params, afterSeq: 5 })).outputs, []);
  await assert.rejects(readBoundOutputs(c, { ...params, preset: 'leon' }), /workspace or preset mismatch/);
  delete events[4].time;
  await assert.rejects(readBoundOutputs(c, params), /timestamp unavailable/);
});

test('replays durable inbox claims including failures before user message persistence', async () => {
  const user = rpcId => ({ id: rpcId, source: { kind: 'user', rpcId }, content: [{ type: 'text', text: rpcId }] });
  const events = [
    { seq: 1, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, inserted: [user('r1'), user('r2')] } },
    { seq: 2, type: 'turn/start', data: { turn: 1 } },
    { seq: 3, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, removedCount: 1, inserted: [] } },
    { seq: 4, type: 'user/message', data: { source: { kind: 'user', rpcId: 'r1' } } },
    { seq: 5, type: 'assistant/message', data: { turn: 1, message: { content: [{ type: 'text', text: 'done' }] } } },
    { seq: 6, time: 1700000000001, type: 'turn/end', data: { turn: 1, reason: { kind: 'completed' } } },
    { seq: 7, type: 'turn/start', data: { turn: 2 } },
    { seq: 8, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, removedCount: 1, inserted: [] } },
    { seq: 9, time: 1700000000002, type: 'turn/end', data: { turn: 2, reason: { kind: 'blocked' } } },
    { seq: 10, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, inserted: [user('canceled')] } },
    { seq: 11, type: 'turn/start', data: { turn: 3 } },
    { seq: 12, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, removedCount: 1, inserted: [], outcome: 'canceled' } },
    { seq: 13, time: 1700000000003, type: 'turn/end', data: { turn: 3, reason: { kind: 'blocked' } } },
  ];
  const c = { async inspect() { return { meta: { cwd: request.cwd, agentPreset: 'alyx' }, events }; } };
  const params = { sessionId: request.sessionId, cwd: request.cwd, preset: 'alyx', afterSeq: 0, activeRequestIds: ['r1', 'r2', 'canceled'] };
  const { outputs } = await readBoundOutputs(c, params);
  assert.deepEqual(outputs.map(x => [x.requestIds, x.status, x.text]), [[['r1'], 'completed', 'done'], [['r2'], 'blocked', '']]);
  assert.deepEqual((await readBoundOutputs(c, { ...params, afterSeq: 6 })).outputs.map(x => x.requestIds), [['r2']]);
  assert.deepEqual((await readBoundOutputs(c, { ...params, activeRequestIds: ['r2'] })).outputs.map(x => x.requestIds), [['r2']]);
  await assert.rejects(readBoundOutputs(c, { ...params, activeRequestIds: [''] }), /invalid DSH output request/);
  events[2].data.removedCount = 3;
  await assert.rejects(readBoundOutputs(c, params), /invalid DSH inbox history/);
});

test('request status distinguishes durable queued, claimed, terminal and canceled evidence', async () => {
  const user = rpcId => ({ source: { kind: 'user', rpcId } });
  const events = [{ seq: 1, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, inserted: [user('r')] } }];
  const c = { async inspect() { return { meta: { cwd: request.cwd, agentPreset: 'alyx' }, events }; } };
  const params = { sessionId: request.sessionId, cwd: request.cwd, preset: 'alyx', requestId: 'r' };
  assert.deepEqual(await readBoundRequestStatus(c, { ...params, requestId: 'missing' }), { state: 'unknown' });
  assert.deepEqual(await readBoundRequestStatus(c, params), { state: 'queued', seq: 1 });
  events.push({ seq: 2, type: 'turn/start', data: { turn: 1 } }, { seq: 3, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, removedCount: 1, inserted: [] } });
  assert.deepEqual(await readBoundRequestStatus(c, params), { state: 'claimed', seq: 3 });
  events.push({ seq: 4, type: 'turn/end', data: { turn: 1, reason: { kind: 'blocked' } } });
  assert.deepEqual(await readBoundRequestStatus(c, params), { state: 'terminal', seq: 4, reason: 'blocked' });
  events.push({ seq: 5, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, inserted: [user('r2')] } }, { seq: 6, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, removedCount: 1, inserted: [], outcome: 'canceled' } });
  assert.deepEqual(await readBoundRequestStatus(c, { ...params, requestId: 'r2' }), { state: 'canceled', seq: 6 });
});

test('cancellation targets one queued request or one unambiguous active turn', async () => {
  const user = rpcId => ({ id: 'msg-' + rpcId, source: { kind: 'user', rpcId } });
  const events = [{ seq: 1, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, inserted: [user('r'), user('other')] } }];
  const c = controller(undefined, events);
  const { agent } = await c.agents.resolveAgent();
  const removed = [], canceled = [];
  agent.status = 'running';
  agent.phase = { kind: 'running', turn: 1 };
  agent.inbox = { nextTurn: [user('r'), user('other')], nextStep: [], remove(id) { removed.push(id); return true; } };
  agent.cancel = (cause, options) => canceled.push({ cause, options });
  const params = { sessionId: request.sessionId, cwd: request.cwd, preset: 'alyx', requestId: 'r' };
  assert.deepEqual(await cancelBoundRequest(c, params), { state: 'canceled_queued' });
  assert.deepEqual(removed, ['msg-r']);
  assert.deepEqual(canceled, []);
  agent.inbox.nextTurn = [user('other')];
  events.push({ seq: 2, type: 'turn/start', data: { turn: 1 } }, { seq: 3, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, removedCount: 1, inserted: [] } });
  assert.deepEqual(await cancelBoundRequest(c, params), { state: 'cancel_requested' });
  assert.deepEqual(canceled, [{ cause: { kind: 'user' }, options: { keepInbox: true } }]);
  events.push({ seq: 4, type: 'user/message', data: { source: { kind: 'user', rpcId: 'other' } } });
  await assert.rejects(cancelBoundRequest(c, params), /ambiguous/);
  assert.equal(canceled.length, 1);
  events.push({ seq: 5, type: 'turn/end', data: { turn: 1, reason: { kind: 'interrupted' } } });
  assert.deepEqual(await cancelBoundRequest(c, params), { state: 'terminal' });
});

test('cancellation rejects an old unclosed claim when a newer turn is active', async () => {
  const user = { id: 'msg-r', source: { kind: 'user', rpcId: 'r' } };
  const events = [
    { seq: 1, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, inserted: [user] } },
    { seq: 2, type: 'turn/start', data: { turn: 1 } },
    { seq: 3, type: 'agent/inbox/spliced', data: { target: 'next-turn', start: 0, removedCount: 1, inserted: [] } },
    { seq: 4, type: 'turn/start', data: { turn: 2 } },
  ];
  const c = controller(undefined, events);
  const { agent } = await c.agents.resolveAgent();
  let calls = 0;
  agent.status = 'running'; agent.phase = { kind: 'running', turn: 2 };
  agent.inbox = { nextTurn: [], nextStep: [], remove() { throw new Error('unexpected removal'); } };
  agent.cancel = () => { calls++; };
  await assert.rejects(cancelBoundRequest(c, { sessionId: request.sessionId, cwd: request.cwd, preset: 'alyx', requestId: 'r' }), /ambiguous/);
  assert.equal(calls, 0);
});
