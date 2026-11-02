#!/usr/bin/env node
import assert from 'node:assert/strict';

import {
  agentIdempotencyKey,
  executeGatewayRpcWithReconnect,
  isRecoverableGatewayTransportError,
} from '../alyx_interaction_runtime/node_helpers/openclaw_gateway_worker.js';

const params = {
  sessionKey: 'agent:qqmanageragent:subagent:arsenal-catalog-update:test-run',
  idempotencyKey: 'alyx-stable-test-request',
};

let calls = 0;
let resets = 0;
const recovered = await executeGatewayRpcWithReconnect(
  async () => async (_method, receivedParams) => {
    calls += 1;
    assert.equal(receivedParams, params, 'retry must reuse the exact request params');
    if (calls === 1) throw new Error('WebSocket closed with code 1006');
    return { ok: true };
  },
  async () => { resets += 1; },
  'agent',
  params,
  false,
  1000,
);
assert.deepEqual(recovered, { ok: true });
assert.equal(calls, 2, 'one recoverable failure must receive exactly one retry');
assert.equal(resets, 1, 'one recoverable failure must rebuild exactly one client');

calls = 0;
resets = 0;
await assert.rejects(
  executeGatewayRpcWithReconnect(
    async () => async () => {
      calls += 1;
      throw new Error('permission denied');
    },
    async () => { resets += 1; },
    'agent',
    params,
    false,
    1000,
  ),
  /permission denied/,
);
assert.equal(calls, 1, 'logical Gateway failures must not be retried');
assert.equal(resets, 0, 'logical Gateway failures must not rebuild the client');

calls = 0;
resets = 0;
await assert.rejects(
  executeGatewayRpcWithReconnect(
    async () => async () => {
      calls += 1;
      throw new Error('HTTP 502 Bad Gateway');
    },
    async () => { resets += 1; },
    'agent',
    params,
    false,
    1000,
  ),
  /502/,
);
assert.equal(calls, 2, 'persistent transport failure must stop after one retry');
assert.equal(resets, 1, 'persistent transport failure must rebuild only once');

assert.equal(isRecoverableGatewayTransportError(new Error('HTTP 407 Proxy Authentication Required')), true);

const requestIdentity = { request_id: 'arsenal-catalog-update:test-run' };
assert.equal(
  agentIdempotencyKey(requestIdentity, params.sessionKey),
  agentIdempotencyKey(requestIdentity, params.sessionKey),
  'the same request must retain one idempotency key across retries',
);
assert.notEqual(
  agentIdempotencyKey({ request_id: 'arsenal-catalog-update:other-run' }, params.sessionKey),
  agentIdempotencyKey(requestIdentity, params.sessionKey),
  'different runs must not share an idempotency key',
);

console.log('ok');
