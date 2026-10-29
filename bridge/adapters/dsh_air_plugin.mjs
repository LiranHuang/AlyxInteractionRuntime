import { cancelBoundRequest, readBoundOutputs, readBoundRequestStatus, submitBoundSession } from './dsh_session_adapter.mjs';
import { createHash, timingSafeEqual } from 'node:crypto';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { createArsenalExecutor, createArsenalImageLoader, createArsenalRenderer, installArsenalTools } from './dsh_arsenal_tools.mjs';

export const name = 'air-session-adapter';
export const inject = ['webServer', 'sessionController', 'llm'];
const endpoint = '/air/v1/session';
const maxBodyBytes = 32 * 1024 * 1024;
const businessTools = new WeakMap();
const taskTools = { qqma_recharge_dispatch: 'qqma_recharge_action', arsenal_catalog_update_dispatch: 'arsenal_catalog_action' };

async function prepareBusinessAgent(agent, taskType, requestId, profile, ctx) {
  const toolName = Object.hasOwn(taskTools, taskType) ? taskTools[taskType] : '';
  const existing = businessTools.get(agent);
  if (existing) {
    if (existing.taskType !== taskType) throw new Error('DSH session business scope mismatch');
    let completed = [];
    for (const event of agent.session.snapshotEvents()) {
      if (event.type === 'turn/start') completed = [];
      else if (event.type === 'user/message' && event.data?.source?.kind === 'user') completed.push(event.data.source.rpcId);
      else if (event.type === 'turn/end') { for (const id of completed) existing.grants.delete(id); completed = []; }
    }
    if (existing.grants.size >= 1024 && !existing.grants.has(requestId)) throw new Error('DSH business request limit reached');
    existing.grants.add(requestId);
    return;
  }
  if (!toolName) return;
  const config = profile.business;
  if (!config || !Array.isArray(config.tasks) || !config.tasks.includes(taskType) || !path.isAbsolute(config.moduleRoot || '')) throw new Error('DSH business scope unavailable');
  const api = config.api;
  if (!api || typeof api !== 'object') throw new Error('AIR business endpoints unavailable');
  for (const key of ['qqagentActionUrl', 'arsenalCatalogActionUrl', 'recordingProductUrl']) {
    const url = new URL(api[key]);
    if (url.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname) || url.username || url.password) throw new Error('invalid AIR business endpoint');
  }
  const importLocal = name => import(pathToFileURL(path.join(config.moduleRoot, name)).href);
  const [contract, client, projection] = await Promise.all([importLocal('tool-contract.js'), importLocal('recharge-client.js'), importLocal('result-projection.js')]);
  const attachments = ctx.get?.('attachments');
  const loadImage = createArsenalImageLoader({ roots: config.imageRoots, wslDistribution: config.wslDistribution });
  const renderResult = createArsenalRenderer({ projection, loadImage, attachments });
  const execute = createArsenalExecutor({ client, config: api });
  const binding = { taskType, grants: new Set([requestId]) };
  installArsenalTools({ agent, contract, names: [toolName], execute, renderResult,
    authorize: ({ agent: subject, name }) => {
      if (subject !== agent || name !== toolName) return false;
      const events = agent.session.snapshotEvents();
      const start = events.findLastIndex(event => event.type === 'turn/start');
      if (start < 0) return false;
      const sources = events.slice(start + 1).filter(event => event.type === 'user/message' && event.data?.source?.kind === 'user')
        .map(event => event.data.source.rpcId);
      return sources.length === 1 && binding.grants.has(sources[0]);
    } });
  businessTools.set(agent, binding);
}

// AIR retains the binding; this deterministic namespace needs no second map.
export function sessionIdForAccount(account, binding) {
  if (typeof account !== 'string' || !account.trim() || typeof binding !== 'string' || !binding.trim()) throw new TypeError('invalid AIR session identity');
  return 'air-' + createHash('sha256').update(JSON.stringify([account, binding])).digest('hex');
}

function reply(res, status, value) {
  if (res.destroyed || res.writableEnded) return;
  res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify(value));
}

export function apply(ctx, config) {
  const profiles = config?.accounts;
  if (!profiles || typeof profiles !== 'object' || Array.isArray(profiles) || !Object.keys(profiles).length) throw new TypeError('AIR account profiles are required');
  const accounts = Object.create(null);
  const credentials = new Set();
  for (const [id, profile] of Object.entries(profiles)) {
    const secret = typeof profile?.tokenEnv === 'string' ? process.env[profile.tokenEnv] : undefined;
    if (!id || typeof profile?.cwd !== 'string' || typeof profile?.preset !== 'string' || typeof secret !== 'string' || !/^[A-Za-z0-9_-]{32,}$/.test(secret) || credentials.has(secret)) throw new TypeError('invalid AIR account profile');
    credentials.add(secret);
    accounts[id] = Object.freeze({ cwd: profile.cwd, preset: profile.preset, secret: Buffer.from(secret), business: profile.business });
  }
  const origin = new URL(ctx.webServer.getOrigin());
  if (!['127.0.0.1', 'localhost', '[::1]'].includes(origin.hostname)) throw new Error('AIR transport requires a loopback DSH listener');
  return ctx.effect(() => ctx.webServer.register({ kind: 'exact', path: endpoint, async handler(req, res) {
    if (req.method !== 'POST' || req.headers.host !== origin.host || req.headers.origin !== undefined) return reply(res, 403, { ok: false });
    const account = req.headers['x-air-account'];
    const authorization = req.headers.authorization;
    const profile = typeof account === 'string' && Object.hasOwn(accounts, account) ? accounts[account] : undefined;
    const supplied = typeof authorization === 'string' && authorization.startsWith('Bearer ') ? Buffer.from(authorization.slice(7)) : Buffer.alloc(0);
    if (!profile || supplied.length !== profile.secret.length || !timingSafeEqual(supplied, profile.secret)) return reply(res, 401, { ok: false });
    if (String(req.headers['content-type'] || '').split(';', 1)[0].trim().toLowerCase() !== 'application/json') return reply(res, 415, { ok: false });
    const abort = new AbortController();
    res.once('close', () => { if (!res.writableEnded) abort.abort(); });
    try {
      const chunks = [];
      let size = 0;
      for await (const chunk of req) {
        size += chunk.length;
        if (size > maxBodyBytes) return reply(res, 413, { ok: false });
        chunks.push(chunk);
      }
      const envelope = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      const { method, payload, rpcId } = envelope ?? {};
      const allowed = method === 'air.session.submit' ? ['account', 'sessionId', 'requestId', 'content', 'extraSystemPrompt', 'taskType'] : method === 'air.session.outputs' ? ['account', 'sessionId', 'afterSeq', 'activeRequestIds'] : ['air.session.requestStatus', 'air.session.cancelRequest'].includes(method) ? ['account', 'sessionId', 'requestId'] : [];
      if (envelope.type !== 'client-request' || typeof rpcId !== 'string' || !rpcId || !allowed.length || !payload || typeof payload !== 'object' || Array.isArray(payload) || payload.account !== account || !Object.keys(payload).every(key => allowed.includes(key))) return reply(res, 400, { ok: false });
      const sessionId = sessionIdForAccount(account, payload.sessionId);
      const result = method === 'air.session.submit'
        ? await submitBoundSession(ctx.sessionController, { sessionId, requestId: payload.requestId, content: payload.content, extraSystemPrompt: payload.extraSystemPrompt, cwd: profile.cwd, preset: profile.preset }, abort.signal, ctx.llm,
            agent => prepareBusinessAgent(agent, payload.taskType ?? 'chat', payload.requestId, profile, ctx))
        : method === 'air.session.outputs'
          ? await readBoundOutputs(ctx.sessionController, { sessionId, afterSeq: payload.afterSeq, activeRequestIds: payload.activeRequestIds, cwd: profile.cwd, preset: profile.preset }, abort.signal)
          : method === 'air.session.requestStatus'
            ? await readBoundRequestStatus(ctx.sessionController, { sessionId, requestId: payload.requestId, cwd: profile.cwd, preset: profile.preset }, abort.signal)
            : await cancelBoundRequest(ctx.sessionController, { sessionId, requestId: payload.requestId, cwd: profile.cwd, preset: profile.preset }, abort.signal);
      return reply(res, 200, { type: 'server-response', rpcId, result: { ok: true, value: result } });
    } catch {
      return reply(res, 400, { ok: false });
    }
  } }));
}
