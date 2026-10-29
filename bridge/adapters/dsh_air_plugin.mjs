import { cancelBoundRequest, readBoundOutputs, readBoundRequestStatus, submitBoundSession } from './dsh_session_adapter.mjs';
import { createHash, timingSafeEqual } from 'node:crypto';
import net from 'node:net';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { createArsenalExecutor, createArsenalImageLoader, createArsenalRenderer, installArsenalTools } from './dsh_arsenal_tools.mjs';

export const name = 'air-session-adapter';
export const inject = ['webServer', 'sessionController', 'workspaceController', 'llm'];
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

function ipv4(value) {
  const parts = typeof value === 'string' ? value.replace(/^::ffff:/, '').split('.') : [];
  if (parts.length !== 4 || parts.some(part => !/^(0|[1-9]\d{0,2})$/.test(part) || Number(part) > 255)) return undefined;
  return parts.map(Number);
}

function inCidr(address, cidr) {
  const [networkText, prefixText] = typeof cidr === 'string' ? cidr.split('/') : [];
  const target = ipv4(address);
  const network = ipv4(networkText);
  const prefix = Number(prefixText);
  if (!target || !network || !Number.isInteger(prefix) || prefix < 0 || prefix > 32) return false;
  const targetValue = target.reduce((value, part) => (value << 8) | part, 0) >>> 0;
  const networkValue = network.reduce((value, part) => (value << 8) | part, 0) >>> 0;
  const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0;
  return (targetValue & mask) === (networkValue & mask);
}

function bridgeConfig(value) {
  if (value === undefined) return undefined;
  const host = value?.host;
  const port = Number(value?.port);
  const allowedCidr = value?.allowedCidr;
  if (!ipv4(host) || !Number.isInteger(port) || port < 1024 || port > 65535 || !ipv4(String(allowedCidr).split('/')[0]) || !inCidr(host, allowedCidr)) {
    throw new TypeError('invalid AIR WSL bridge configuration');
  }
  return { host, port, allowedCidr };
}

function rewriteBridgeHeaders(header, origin) {
  const lines = header.toString('latin1').split('\r\n');
  if (!/^POST \/air\/v1\/session HTTP\/1\.[01]$/.test(lines[0])) throw new Error('invalid AIR bridge request');
  let hostCount = 0;
  for (let index = 1; index < lines.length; index += 1) {
    if (/^host:/i.test(lines[index])) {
      hostCount += 1;
      lines[index] = `Host: ${origin.host}`;
    }
  }
  if (hostCount !== 1) throw new Error('invalid AIR bridge host');
  return Buffer.from(lines.join('\r\n'), 'latin1');
}

// The DSH web server remains loopback-only. This bridge is intentionally bound
// to the Windows WSL vNIC and only proxies a single AIR RPC endpoint back to it.
export function createWslBridge(config, origin) {
  const bridge = bridgeConfig(config);
  if (!bridge) return undefined;
  const upstreamPort = Number(origin.port || 80);
  const server = net.createServer(socket => {
    if (!inCidr(socket.remoteAddress, bridge.allowedCidr)) return socket.destroy();
    socket.setTimeout(30_000, () => socket.destroy());
    let buffered = Buffer.alloc(0);
    const reject = () => socket.destroy();
    const receive = chunk => {
      buffered = Buffer.concat([buffered, chunk]);
      const boundary = buffered.indexOf('\r\n\r\n');
      if (boundary < 0) {
        if (buffered.length > 16 * 1024) reject();
        return;
      }
      socket.off('data', receive);
      let opening;
      try { opening = rewriteBridgeHeaders(buffered.subarray(0, boundary + 4), origin); }
      catch { return reject(); }
      const upstream = net.createConnection({ host: origin.hostname, port: upstreamPort });
      upstream.once('error', reject);
      socket.once('error', () => upstream.destroy());
      socket.once('close', () => upstream.destroy());
      upstream.once('close', () => socket.destroy());
      upstream.once('connect', () => {
        upstream.write(opening);
        if (buffered.length > boundary + 4) upstream.write(buffered.subarray(boundary + 4));
        socket.pipe(upstream);
        upstream.pipe(socket);
      });
    };
    socket.on('data', receive);
  });
  server.on('error', error => console.error('AIR WSL bridge failed', error));
  server.listen({ host: bridge.host, port: bridge.port });
  return server;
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
  return ctx.effect(() => {
    const bridge = createWslBridge(config?.wslBridge, origin);
    // Docker Desktop forwards host.docker.internal to the Windows loopback.
    // Keep its stable endpoint separate from the WSL vNIC listener and admit
    // only local peers; account authentication remains enforced upstream.
    const dockerBridge = config?.wslBridge && config.wslBridge.host !== '127.0.0.1'
      ? createWslBridge({ host: '127.0.0.1', port: config.wslBridge.port, allowedCidr: '127.0.0.1/32' }, origin)
      : undefined;
    const unregister = ctx.webServer.register({ kind: 'exact', path: endpoint, async handler(req, res) {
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
      if (envelope.type !== 'client-request' || typeof rpcId !== 'string' || !rpcId || !allowed.length || !payload || typeof payload !== 'object' || Array.isArray(payload) || payload.account !== account || !Object.keys(payload).every(key => allowed.includes(key))) {
        return reply(res, 400, { ok: false, error: 'invalid-air-request' });
      }
      const sessionId = sessionIdForAccount(account, payload.sessionId);
      const result = method === 'air.session.submit'
        ? await submitBoundSession(ctx.sessionController, { sessionId, requestId: payload.requestId, content: payload.content, extraSystemPrompt: payload.extraSystemPrompt, cwd: profile.cwd, preset: profile.preset }, abort.signal, ctx.llm,
            agent => prepareBusinessAgent(agent, payload.taskType ?? 'chat', payload.requestId, profile, ctx), ctx.workspaceController)
        : method === 'air.session.outputs'
          ? await readBoundOutputs(ctx.sessionController, { sessionId, afterSeq: payload.afterSeq, activeRequestIds: payload.activeRequestIds, cwd: profile.cwd, preset: profile.preset }, abort.signal)
          : method === 'air.session.requestStatus'
            ? await readBoundRequestStatus(ctx.sessionController, { sessionId, requestId: payload.requestId, cwd: profile.cwd, preset: profile.preset }, abort.signal)
            : await cancelBoundRequest(ctx.sessionController, { sessionId, requestId: payload.requestId, cwd: profile.cwd, preset: profile.preset }, abort.signal);
      return reply(res, 200, { type: 'server-response', rpcId, result: { ok: true, value: result } });
    } catch (error) {
      // Keep the authenticated transport's client response opaque, while
      // retaining enough local evidence to diagnose a rejected DSH contract.
      const cause = error instanceof Error ? error.message : 'unknown error';
      console.error('[air-session-adapter] request rejected:', cause);
      return reply(res, 400, { ok: false, error: 'air-request-rejected', cause });
    }
    } });
    return () => {
      unregister();
      bridge?.close();
      dockerBridge?.close();
    };
  });
}
