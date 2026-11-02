import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';

import { createStatelessMcpClient, processClaimedTask, sessionIdForAccount } from './dsh_air_plugin.mjs';

const result = value => ({ structuredContent: value, content: [] });
const RESPONSE_CONTRACT = {
  contract: 'air-model-response.v1',
  format: 'json_schema',
  strict: true,
  field_owners: { 'metadata.affinity': 'persona_progression' },
  schema: {
    type: 'object', additionalProperties: false,
    required: ['contract', 'reply', 'safety', 'reason', 'metadata'],
    properties: {
      contract: { const: 'air-model-response.v1' }, reply: { type: 'string' },
      safety: { type: 'string' }, reason: { type: 'string' },
      metadata: {
        type: 'object', additionalProperties: false,
        properties: { affinity: { type: 'object' } },
      },
      profile: { type: 'object' }, backend_used: { type: 'string' },
    },
  },
};
const structuredReply = reply => JSON.stringify({
  contract: 'air-model-response.v1', reply, safety: 'ok', reason: '', metadata: {},
});

function profile(overrides = {}) {
  return {
    id: 'alyx',
    accountId: '10001',
    adapterId: 'dsh:alyx',
    cwd: 'D:\\AlyxWorkspaces',
    preset: 'alyx',
    outputPollMs: 5,
    turnTimeoutMs: 30_000,
    ...overrides,
  };
}

function task(overrides = {}) {
  return {
    task_id: 'air-task-1',
    session_id: 'g:100:u:42',
    backend_session_id: null,
    payload: {
      model_request: {
        contract: 'air-model-request.v1',
        task_type: 'chat',
        content: [{ type: 'text', text: 'hello' }],
        extra_system_prompt: 'Alyx system section\n\nair-model-response.v1',
        response_contract: RESPONSE_CONTRACT,
        prompt_plan: {},
      },
    },
    ...overrides,
  };
}

function contextFor(sessionId, answer = structuredReply('DSH reply')) {
  const calls = [];
  const sections = [];
  let events = [];
  const registered = new Map();
  const agent = {
    id: sessionId,
    status: 'idle',
    inbox: { hasPending: false, nextTurn: [], nextStep: [] },
    ctx: { get(name) {
      if (name === 'systemPrompt') return { section(value) { sections.push(value); return () => {}; } };
      if (name === 'tools') return { register(tool) { registered.set(tool.name, tool); return () => registered.delete(tool.name); } };
      return undefined;
    } },
    session: { header: { cwd: 'D:\\AlyxWorkspaces', agentPreset: 'alyx' }, snapshotEvents: () => events },
  };
  const ctx = {
    get(name) { return name === 'attachments' ? { async saveImage(value) { return value; } } : undefined; },
    llm: { async resolveCallConfig(value) { return value; } },
    workspaceController: { async create(value) { return { workspace: { workspaceId: 'workspace-alyx', path: value.path } }; } },
    sessionController: {
      agents: {
        async resolveAgent() { return { agent }; },
        async serializeImageAdmission(_agent, callback) { return callback(); },
        selectForNextRequest(_agent, selected) { calls.push(['model', selected]); },
      },
      async prompt(request) {
        calls.push(['prompt', request]);
        const promptNumber = calls.filter(([kind]) => kind === 'prompt').length;
        const resolvedAnswer = typeof answer === 'function' ? answer(request, promptNumber) : answer;
        events = [
          { seq: 1, type: 'turn/start', data: { turn: 1 } },
          { seq: 2, type: 'user/message', data: { source: { kind: 'user', rpcId: request.requestId } } },
          { seq: 3, type: 'assistant/message', data: { turn: 1, message: { content: [{ type: 'text', text: resolvedAnswer }] } } },
          { seq: 4, time: 100, type: 'turn/end', data: { turn: 1, reason: { kind: 'completed' } } },
        ];
        return { accepted: true };
      },
      async inspect() { return { meta: agent.session.header, events }; },
    },
  };
  return { ctx, calls, sections, registered, agent, setEvents(value) { events = value; } };
}

test('account and AIR binding determine one stable isolated DSH Session', () => {
  assert.equal(sessionIdForAccount('10001', 'group:42'), sessionIdForAccount('10001', 'group:42'));
  assert.notEqual(sessionIdForAccount('10001', 'group:42'), sessionIdForAccount('10002', 'group:42'));
  assert.notEqual(sessionIdForAccount('10001', 'group:42'), sessionIdForAccount('10001', 'group:42:reset:1'));
});

test('stateless AIR MCP client uses the canonical authenticated tools/call contract', async () => {
  const calls = [];
  const client = createStatelessMcpClient({ url: 'http://127.0.0.1:18911/mcp', token: 'secret-token' }, async (...args) => {
    calls.push(args);
    return { ok: true, async json() { return { jsonrpc: '2.0', id: 1, result: result({ account_id: '10001' }) }; } };
  });

  assert.deepEqual(await client.callTool('air.runtime_status', {}), result({ account_id: '10001' }));
  assert.equal(calls[0][0], 'http://127.0.0.1:18911/mcp');
  assert.equal(calls[0][1].headers.Authorization, 'Bearer secret-token');
  assert.equal(calls[0][1].headers['MCP-Protocol-Version'], '2025-06-18');
  assert.deepEqual(JSON.parse(calls[0][1].body), {
    jsonrpc: '2.0', id: 1, method: 'tools/call',
    params: { name: 'air.runtime_status', arguments: {} },
  });
});

test('claimed AIR task binds a DSH Session and returns the final reply through AIR MCP', async () => {
  const expectedSession = sessionIdForAccount('10001', 'g:100:u:42');
  const fixture = contextFor(expectedSession);
  const mcpCalls = [];
  const client = { async callTool(name, args) { mcpCalls.push([name, args]); return result(name === 'air.task.validate' ? { valid: true } : name === 'air.task.complete' ? { state: 'completed' } : { ok: true }); } };

  const completed = await processClaimedTask(fixture.ctx, profile(), client, task());

  assert.deepEqual(completed, { state: 'completed' });
  assert.equal(mcpCalls[0][0], 'air.session.bind');
  assert.equal(mcpCalls[0][1].backend_session_id, expectedSession);
  assert.equal(mcpCalls[1][0], 'air.task.validate');
  assert.equal(mcpCalls[2][0], 'air.task.complete');
  assert.equal(mcpCalls[2][1].reply.contract, 'air-model-response.v1');
  assert.equal(mcpCalls[2][1].reply.reply, 'DSH reply');
  assert.equal(mcpCalls[2][1].reply.backend_used, 'dsh');
  assert.deepEqual(mcpCalls[2][1].reply.metadata, {});
  assert.equal(fixture.calls.find(([kind]) => kind === 'prompt')[1].content[0].text, 'hello');
  assert.match(fixture.sections[0].text, /air-model-response\.v1/);
});

test('adapter restart recovers a terminal bound DSH turn without submitting it again', async () => {
  const backendSession = sessionIdForAccount('10001', 'g:100:u:42');
  const fixture = contextFor(backendSession, 'ignored');
  fixture.setEvents([
    { seq: 10, type: 'turn/start', data: { turn: 2 } },
    { seq: 11, type: 'user/message', data: { source: { kind: 'user', rpcId: 'air-task-1' } } },
    { seq: 12, type: 'assistant/message', data: { turn: 2, message: { content: [{ type: 'text', text: structuredReply('Recovered reply') }] } } },
    { seq: 13, time: 200, type: 'turn/end', data: { turn: 2, reason: { kind: 'completed' } } },
  ]);
  const mcpCalls = [];
  const client = { async callTool(name, args) { mcpCalls.push([name, args]); return result(name === 'air.task.validate' ? { valid: true } : { state: 'completed' }); } };

  await processClaimedTask(fixture.ctx, profile(), client, task({ backend_session_id: backendSession }));

  assert.deepEqual(mcpCalls.map(([name]) => name), ['air.task.validate', 'air.task.complete']);
  assert.equal(mcpCalls[1][1].reply.reply, 'Recovered reply');
  assert.equal(fixture.calls.some(([kind]) => kind === 'prompt'), false);
});

test('business task keeps its scoped DSH tool while task and reply ownership stay in AIR', async () => {
  const expectedSession = sessionIdForAccount('10001', 'g:100:u:42');
  const fixture = contextFor(expectedSession, structuredReply('business complete'));
  const business = {
    tasks: ['arsenal_catalog_update_dispatch'],
    moduleRoot: fileURLToPath(new URL('../../plugins/qqma-recharge-action/dist/', import.meta.url)),
    imageRoots: [fileURLToPath(new URL('../../alyx_interaction_runtime/static/join/', import.meta.url))],
    api: {
      alyxActionUrl: 'http://127.0.0.1/recharge',
      arsenalCatalogActionUrl: 'http://127.0.0.1/catalog',
      recordingProductUrl: 'http://127.0.0.1/record',
    },
  };
  const client = { async callTool(name) { return result(name === 'air.task.validate' ? { valid: true } : name === 'air.task.complete' ? { state: 'completed' } : { ok: true }); } };
  const businessTask = task();
  businessTask.payload.model_request.task_type = 'arsenal_catalog_update_dispatch';
  businessTask.payload.model_request.content = [{ type: 'text', text: 'scan catalog' }];

  await processClaimedTask(fixture.ctx, profile({ business }), client, businessTask);

  assert.deepEqual([...fixture.registered.keys()], ['arsenal_catalog_action']);
});

test('malformed claimed AIR task is terminally failed before any DSH mutation', async () => {
  const expectedSession = sessionIdForAccount('10001', 'g:100:u:42');
  const fixture = contextFor(expectedSession);
  const mcpCalls = [];
  const client = { async callTool(...args) { mcpCalls.push(args); return result({}); } };
  const bad = task({ payload: { model_request: { contract: 'old-contract', content: [] } } });

  await processClaimedTask(fixture.ctx, profile(), client, bad);
  assert.deepEqual(mcpCalls.map(([name]) => name), ['air.task.fail']);
  assert.equal(mcpCalls[0][1].reason, 'model_request_contract_mismatch');
  assert.deepEqual(fixture.calls, []);
});

test('plain-text model output is repaired in the same bound Session before AIR completion', async () => {
  const fixture = contextFor(sessionIdForAccount('10001', 'g:100:u:42'), (request) =>
    request.requestId.endsWith(':json-repair:1') ? structuredReply('plain text') : 'plain text');
  const mcpCalls = [];
  const client = { async callTool(name, args) { mcpCalls.push([name, args]); return result(name === 'air.task.validate' ? { valid: true } : name === 'air.task.complete' ? { state: 'completed' } : { ok: true }); } };

  await processClaimedTask(fixture.ctx, profile(), client, task());
  assert.deepEqual(mcpCalls.map(([name]) => name), ['air.session.bind', 'air.task.validate', 'air.task.complete']);
  assert.equal(mcpCalls[2][1].reply.reply, 'plain text');
  const prompts = fixture.calls.filter(([kind]) => kind === 'prompt').map(([, request]) => request);
  assert.deepEqual(prompts.map(request => request.requestId), ['air-task-1', 'air-task-1:json-repair:1']);
  assert.match(prompts[1].content[0].text, /Return exactly one JSON object/);
  assert.match(prompts[1].content[0].text, /NO_REPLY or POKE/);
});

test('AIR task-schema rejection triggers JSON repair before dynamic plugin fields are consumed', async () => {
  const invalid = JSON.stringify({
    contract: 'air-model-response.v1', reply: 'answer', safety: 'ok', reason: '',
    metadata: { affinity: { delta_affinity: 99 } },
  });
  const valid = JSON.stringify({
    contract: 'air-model-response.v1', reply: 'answer', safety: 'ok', reason: '',
    metadata: { affinity: { delta_affinity: 1 } },
  });
  const fixture = contextFor(sessionIdForAccount('10001', 'g:100:u:42'), (request) =>
    request.requestId.endsWith(':json-repair:1') ? valid : invalid);
  const mcpCalls = [];
  let validations = 0;
  const client = { async callTool(name, args) {
    mcpCalls.push([name, args]);
    if (name === 'air.task.validate') return result({ valid: ++validations === 2 });
    return result(name === 'air.task.complete' ? { state: 'completed' } : { ok: true });
  } };

  await processClaimedTask(fixture.ctx, profile(), client, task());

  assert.deepEqual(mcpCalls.map(([name]) => name), [
    'air.session.bind', 'air.task.validate', 'air.task.validate', 'air.task.complete',
  ]);
  assert.equal(mcpCalls[3][1].reply.metadata.affinity.delta_affinity, 1);
  assert.deepEqual(
    fixture.calls.filter(([kind]) => kind === 'prompt').map(([, request]) => request.requestId),
    ['air-task-1', 'air-task-1:json-repair:1'],
  );
});

test('AIR validation transport failure does not trigger a model repair or terminal task failure', async () => {
  const fixture = contextFor(sessionIdForAccount('10001', 'g:100:u:42'));
  const mcpCalls = [];
  const client = { async callTool(name, args) {
    mcpCalls.push([name, args]);
    if (name === 'air.task.validate') throw new Error('MCP disconnected');
    return result({ ok: true });
  } };

  await assert.rejects(processClaimedTask(fixture.ctx, profile(), client, task()), /MCP disconnected/);

  assert.deepEqual(mcpCalls.map(([name]) => name), ['air.session.bind', 'air.task.validate']);
  assert.deepEqual(
    fixture.calls.filter(([kind]) => kind === 'prompt').map(([, request]) => request.requestId),
    ['air-task-1'],
  );
});

test('two invalid repair turns terminally fail the task and release the AIR queue', async () => {
  const fixture = contextFor(sessionIdForAccount('10001', 'g:100:u:42'), 'still plain');
  const mcpCalls = [];
  const client = { async callTool(name, args) { mcpCalls.push([name, args]); return result(name === 'air.task.fail' ? { state: 'failed' } : { ok: true }); } };

  const failed = await processClaimedTask(fixture.ctx, profile(), client, task());

  assert.deepEqual(failed, { state: 'failed' });
  assert.deepEqual(mcpCalls.map(([name]) => name), ['air.session.bind', 'air.task.fail']);
  assert.equal(mcpCalls[1][1].reason, 'model_response_contract_mismatch');
  assert.deepEqual(
    fixture.calls.filter(([kind]) => kind === 'prompt').map(([, request]) => request.requestId),
    ['air-task-1', 'air-task-1:json-repair:1', 'air-task-1:json-repair:2'],
  );
});

test('adapter restart reuses a terminal original turn and deterministically submits only its JSON repair', async () => {
  const backendSession = sessionIdForAccount('10001', 'g:100:u:42');
  const fixture = contextFor(backendSession, structuredReply('Recovered JSON'));
  fixture.setEvents([
    { seq: 10, type: 'turn/start', data: { turn: 2 } },
    { seq: 11, type: 'user/message', data: { source: { kind: 'user', rpcId: 'air-task-1' } } },
    { seq: 12, type: 'assistant/message', data: { turn: 2, message: { content: [{ type: 'text', text: 'legacy plain output' }] } } },
    { seq: 13, time: 200, type: 'turn/end', data: { turn: 2, reason: { kind: 'completed' } } },
  ]);
  const mcpCalls = [];
  const client = { async callTool(name, args) { mcpCalls.push([name, args]); return result(name === 'air.task.validate' ? { valid: true } : { state: 'completed' }); } };

  await processClaimedTask(fixture.ctx, profile(), client, task({ backend_session_id: backendSession }));

  assert.deepEqual(mcpCalls.map(([name]) => name), ['air.task.validate', 'air.task.complete']);
  assert.equal(mcpCalls[1][1].reply.reply, 'Recovered JSON');
  assert.deepEqual(
    fixture.calls.filter(([kind]) => kind === 'prompt').map(([, request]) => request.requestId),
    ['air-task-1:json-repair:1'],
  );
});
