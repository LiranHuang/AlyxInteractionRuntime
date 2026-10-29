import { readBoundOutputs, submitBoundSession } from './dsh_session_adapter.mjs';
import { createHash } from 'node:crypto';

export const name = 'air-session-adapter';
export const inject = ['connection', 'sessionController', 'llm'];
const submitEndpoint = 'air.session.submit';
const outputsEndpoint = 'air.session.outputs';

// AIR retains the binding; this deterministic namespace needs no second map.
export function sessionIdForAccount(account, binding) {
  if (typeof account !== 'string' || !account.trim() || typeof binding !== 'string' || !binding.trim()) {
    throw new TypeError('invalid AIR session identity');
  }
  return 'air-' + createHash('sha256').update(JSON.stringify([account, binding])).digest('hex');
}

export function apply(ctx, config) {
  const profiles = config?.accounts;
  if (!profiles || typeof profiles !== 'object' || Array.isArray(profiles) || !Object.keys(profiles).length) {
    throw new TypeError('AIR account profiles are required');
  }
  const accounts = Object.create(null);
  for (const [id, profile] of Object.entries(profiles)) {
    if (!id || !profile || typeof profile.cwd !== 'string' || typeof profile.preset !== 'string') {
      throw new TypeError('invalid AIR account profile');
    }
    accounts[id] = Object.freeze({ cwd: profile.cwd, preset: profile.preset });
  }
  return ctx.connection.rpc.intercept('/api', value => value === submitEndpoint || value === outputsEndpoint, async (endpoint, payload, signal, peer) => {
    if (peer?.principal?.kind !== 'owner') return { ok: false, error: { code: 'gateway/forbidden', message: 'owner required', details: {} } };
    if (!payload || typeof payload !== 'object' || Array.isArray(payload) ||
        !Object.keys(payload).every(key => (endpoint === submitEndpoint ? ['account', 'sessionId', 'requestId', 'content'] : ['account', 'sessionId', 'afterSeq']).includes(key)) ||
        typeof payload.account !== 'string' || !Object.hasOwn(accounts, payload.account)) {
      return { ok: false, error: { code: 'gateway/bad-request', message: 'invalid AIR request', details: {} } };
    }
    try {
      const profile = accounts[payload.account];
      const sessionId = sessionIdForAccount(payload.account, payload.sessionId);
      const result = endpoint === submitEndpoint
        ? await submitBoundSession(ctx.sessionController, { sessionId, requestId: payload.requestId, content: payload.content, ...profile }, signal, ctx.llm)
        : await readBoundOutputs(ctx.sessionController, { sessionId, afterSeq: payload.afterSeq, ...profile }, signal);
      return { ok: true, value: result };
    } catch {
      return { ok: false, error: { code: 'gateway/internal', message: 'AIR session admission failed', details: {} } };
    }
  });
}
