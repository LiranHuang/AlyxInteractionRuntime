#!/usr/bin/env node
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createHash, randomUUID } from 'node:crypto';
import { airEnvironmentValue } from './air_environment.js';

const __filename = fileURLToPath(import.meta.url);

const OPENCLAW_DIST = airEnvironmentValue('ALYX_OPENCLAW_DIST', 'QQAGENT_OPENCLAW_DIST')
  || '/home/leon/.nvm/versions/node/v24.22.1/lib/node_modules/openclaw/dist';
const GATEWAY_URL = airEnvironmentValue('ALYX_GATEWAY_URL', 'QQAGENT_GATEWAY_URL', 'ws://127.0.0.1:18789');
const GATEWAY_SCOPES = [
  'operator.read',
  'operator.write',
  'operator.admin',
];
const GATEWAY_RPC_MAX_ATTEMPTS = 2;
const GATEWAY_READY_TIMEOUT_MS = 15000;

async function resolveRuntimeExport(filePrefix, exportName) {
  const entries = fs.readdirSync(OPENCLAW_DIST)
    .filter((name) => name.startsWith(filePrefix) && (name.endsWith('.js') || name.endsWith('.mjs')))
    .sort();
  for (const name of entries) {
    const modulePath = path.join(OPENCLAW_DIST, name);
    const source = fs.readFileSync(modulePath, 'utf8');
    if (!source.includes(exportName)) continue;
    try {
      const mod = await import(pathToFileURL(modulePath).href);
      for (const value of Object.values(mod)) {
        if (typeof value === 'function' && value.name === exportName) return value;
      }
    } catch {}
  }
  throw new Error(`Unable to locate current OpenClaw ${exportName} export in ${OPENCLAW_DIST}`);
}

let gatewayClientState = null;
let gatewayConnectionGeneration = 0;
let callGatewayPromise = null;
let gatewayResetPromise = null;

const SESSION_EVENT_STREAM_ID = randomUUID();
const SESSION_EVENT_LIMIT = 2000;
const SESSION_EVENT_SUBSCRIPTIONS = new Map();
const SESSION_EVENT_LOG = [];
const SESSION_EVENT_PRUNED_CURSOR = new Map();
const SESSION_EVENT_HIGH_WATERMARK = new Map();
const SESSION_EVENT_WAITERS = new Set();
let sessionEventCursor = 0;

function sessionSubscriptionId(sessionKey) {
  return `qqagent-${createHash('sha256').update(String(sessionKey || '')).digest('hex').slice(0, 24)}`;
}

function wakeSessionEventWaiters() {
  for (const resolve of [...SESSION_EVENT_WAITERS]) {
    SESSION_EVENT_WAITERS.delete(resolve);
    try { resolve(); } catch {}
  }
}

function appendSessionEvent(event) {
  const sessionKey = String(event?.session_key || '').trim();
  if (!sessionKey || !SESSION_EVENT_SUBSCRIPTIONS.has(sessionKey)) return null;
  const cursor = ++sessionEventCursor;
  const stored = {
    ...event,
    cursor,
    stream_id: SESSION_EVENT_STREAM_ID,
  };
  SESSION_EVENT_LOG.push(stored);
  SESSION_EVENT_HIGH_WATERMARK.set(sessionKey, cursor);
  while (SESSION_EVENT_LOG.length > SESSION_EVENT_LIMIT) {
    const removed = SESSION_EVENT_LOG.shift();
    const removedKey = String(removed?.session_key || '').trim();
    const removedCursor = Number(removed?.cursor || 0);
    if (removedKey && removedCursor > Number(SESSION_EVENT_PRUNED_CURSOR.get(removedKey) || 0)) {
      SESSION_EVENT_PRUNED_CURSOR.set(removedKey, removedCursor);
    }
  }
  wakeSessionEventWaiters();
  return stored;
}

function messageText(message) {
  if (!message || typeof message !== 'object') return '';
  return extractAssistantRawText(message).trim();
}

function normalizeGatewaySessionEvent(frame, connectionGeneration) {
  const eventName = String(frame?.event || '').trim();
  const payload = frame?.payload && typeof frame.payload === 'object' ? frame.payload : {};
  const sessionKey = String(payload.sessionKey || payload.session_key || '').trim();
  if (!sessionKey || !SESSION_EVENT_SUBSCRIPTIONS.has(sessionKey)) return [];
  const runId = String(payload.runId || payload.run_id || '').trim();
  const gatewaySeq = Number.isSafeInteger(frame?.seq) ? Number(frame.seq) : 0;
  const timestampMs = normalizeOutputTimestamp(payload?.message?.timestamp || payload.ts || Date.now()) || Date.now();
  const eventBase = {
    session_key: sessionKey,
    run_id: runId,
    connection_generation: Number(connectionGeneration || 0),
    gateway_seq: gatewaySeq,
  };
  if (eventName === 'chat') {
    const state = String(payload.state || '').trim();
    if (!['final', 'error', 'aborted'].includes(state)) return [];
    if (!runId && state === 'final') {
      return [{
        ...eventBase,
        kind: 'reconcile',
        reason: 'missing_run_id_final',
        event_id: `gateway:${connectionGeneration}:${gatewaySeq}:missing-run-final:${sessionKey}`,
      }];
    }
    if (state === 'final') {
      const text = messageText(payload.message) || 'NO_REPLY';
      return [{
        ...eventBase,
        kind: 'output',
        event_id: `gateway:${connectionGeneration}:${gatewaySeq}:chat:${runId}:${state}`,
        output: {
          id: `gateway:${connectionGeneration}:${gatewaySeq}:chat:${runId}:${state}`,
          text,
          timestamp_ms: timestampMs,
          run_id: runId,
          role: 'assistant',
          output_type: 'assistant_final',
        },
      }];
    }
    return [{
      ...eventBase,
      kind: 'run_terminal',
      terminal_state: state,
      event_id: `gateway:${connectionGeneration}:${gatewaySeq}:chat:${runId}:${state}`,
      error_message: String(payload.errorMessage || payload.stopReason || state).slice(0, 300),
    }];
  }
  if (eventName === 'agent' && String(payload.stream || '').trim() === 'tool') {
    const data = payload.data && typeof payload.data === 'object' ? payload.data : {};
    const phase = String(data.phase || '').trim();
    if (!phase) return [];
    const toolCallId = String(data.toolCallId || data.tool_call_id || data.callId || '').trim();
    const toolName = String(data.name || data.toolName || data.tool_name || 'tool').trim();
    return [{
      ...eventBase,
      kind: 'output',
      event_id: `gateway:${connectionGeneration}:${gatewaySeq}:tool:${runId}:${toolCallId}:${phase}`,
      output: {
        id: `gateway:${connectionGeneration}:${gatewaySeq}:tool:${runId}:${toolCallId}:${phase}`,
        text: `${toolName}:${phase}`,
        timestamp_ms: timestampMs,
        run_id: runId,
        tool_call_id: toolCallId,
        role: 'assistant',
        output_type: 'tool_activity',
      },
    }];
  }
  if (eventName === 'sessions.changed' && String(payload.phase || '').trim() === 'message') {
    return [{
      ...eventBase,
      kind: 'reconcile',
      reason: 'session_message_discontinuity',
      event_id: `gateway:${connectionGeneration}:${gatewaySeq}:reconcile:${sessionKey}`,
    }];
  }
  return [];
}

export function ingestGatewaySessionEvent(frame, connectionGeneration) {
  for (const event of normalizeGatewaySessionEvent(frame, connectionGeneration)) appendSessionEvent(event);
}

function markGatewaySessionGap(info, connectionGeneration) {
  for (const sessionKey of SESSION_EVENT_SUBSCRIPTIONS.keys()) {
    appendSessionEvent({
      session_key: sessionKey,
      run_id: '',
      kind: 'reconcile',
      reason: 'gateway_sequence_gap',
      event_id: `gateway:${connectionGeneration}:gap:${Number(info?.expected || 0)}:${Number(info?.received || 0)}:${sessionKey}`,
      connection_generation: Number(connectionGeneration || 0),
      gateway_seq: Number(info?.received || 0),
    });
  }
}

async function subscribeSessionMessages(caller, sessionKey, connectionGeneration, pendingUntilMs = 0, leaseUntilMs = 0) {
  const key = String(sessionKey || '').trim();
  if (!key) throw new Error('gateway_event_session_key_required');
  const current = SESSION_EVENT_SUBSCRIPTIONS.get(key);
  if (current?.connection_generation === Number(connectionGeneration || 0)) {
    current.pending_until_ms = Math.max(Number(current.pending_until_ms || 0), Number(pendingUntilMs || 0));
    current.lease_until_ms = Math.max(Number(current.lease_until_ms || 0), Number(leaseUntilMs || 0));
    schedulePendingSubscriptionCleanup(caller, current);
    return current;
  }
  clearTimeout(current?.cleanup_timer);
  const subscriptionId = current?.subscription_id || sessionSubscriptionId(key);
  const result = await caller('sessions.messages.subscribe', {
    key,
    subscriptionId,
  }, false, 15000);
  const canonicalKey = String(result?.key || key).trim();
  const record = {
    session_key: canonicalKey,
    agent_id: String(result?.agentId || '').trim(),
    subscription_id: subscriptionId,
    connection_generation: Number(connectionGeneration || 0),
    pending_until_ms: Math.max(Number(current?.pending_until_ms || 0), Number(pendingUntilMs || 0)),
    lease_until_ms: Math.max(Number(current?.lease_until_ms || 0), Number(leaseUntilMs || 0)),
  };
  if (canonicalKey !== key) SESSION_EVENT_SUBSCRIPTIONS.delete(key);
  SESSION_EVENT_SUBSCRIPTIONS.set(canonicalKey, record);
  schedulePendingSubscriptionCleanup(caller, record);
  return record;
}

function schedulePendingSubscriptionCleanup(caller, record) {
  clearTimeout(record?.cleanup_timer);
  const retainUntilMs = Math.max(Number(record?.pending_until_ms || 0), Number(record?.lease_until_ms || 0));
  const delayMs = retainUntilMs - Date.now();
  if (delayMs <= 0) return;
  record.cleanup_timer = setTimeout(() => {
    record.cleanup_timer = null;
    const key = String(record?.session_key || '').trim();
    if (!key || SESSION_EVENT_SUBSCRIPTIONS.get(key) !== record) return;
    if (Math.max(Number(record?.pending_until_ms || 0), Number(record?.lease_until_ms || 0)) > Date.now()) {
      schedulePendingSubscriptionCleanup(caller, record);
      return;
    }
    unsubscribeSessionMessages(caller, record).catch((err) => {
      process.stderr.write(`${JSON.stringify({ event_type: 'gateway_session_pending_subscription_cleanup_failed', payload: { session_key: key, error: safeErr(err) } })}\n`);
    });
  }, Math.max(1, delayMs));
  record.cleanup_timer.unref?.();
}

async function unsubscribeSessionMessages(caller, record) {
  const key = String(record?.session_key || '').trim();
  if (!key) return;
  clearTimeout(record?.cleanup_timer);
  if (record) record.cleanup_timer = null;
  await caller('sessions.messages.unsubscribe', {
    key,
    ...(record?.agent_id ? { agentId: record.agent_id } : {}),
    subscriptionId: record?.subscription_id || sessionSubscriptionId(key),
  }, false, 15000);
  if (SESSION_EVENT_SUBSCRIPTIONS.get(key) === record) SESSION_EVENT_SUBSCRIPTIONS.delete(key);
  for (let index = SESSION_EVENT_LOG.length - 1; index >= 0; index -= 1) {
    if (String(SESSION_EVENT_LOG[index]?.session_key || '').trim() === key) SESSION_EVENT_LOG.splice(index, 1);
  }
  SESSION_EVENT_PRUNED_CURSOR.delete(key);
  SESSION_EVENT_HIGH_WATERMARK.delete(key);
  wakeSessionEventWaiters();
}

async function resubscribeSessionMessages(caller, connectionGeneration) {
  const records = [...SESSION_EVENT_SUBSCRIPTIONS.values()];
  for (const record of records) {
    record.connection_generation = 0;
    await subscribeSessionMessages(caller, record.session_key, connectionGeneration, record.pending_until_ms, record.lease_until_ms);
    appendSessionEvent({
      session_key: record.session_key,
      run_id: '',
      kind: 'reconcile',
      reason: 'gateway_reconnected',
      event_id: `gateway:${connectionGeneration}:reconnect:${record.session_key}`,
      connection_generation: Number(connectionGeneration || 0),
      gateway_seq: 0,
    });
  }
}

function armGatewayReady(state) {
  state.ready = false;
  state.readyPromise = new Promise((resolve, reject) => {
    state.resolveReady = resolve;
    state.rejectReady = reject;
  });
}

async function waitForGatewayReady(state, timeoutMs) {
  if (state.ready) return;
  let timer;
  try {
    await Promise.race([
      state.readyPromise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('persistent gateway client readiness timeout')), Math.max(1000, Number(timeoutMs || 15000)));
      }),
    ]);
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function resolveGatewayToken() {
  const environmentToken = String(process.env.OPENCLAW_GATEWAY_TOKEN || '').trim();
  if (environmentToken) return environmentToken;
  const loadConfig = await resolveRuntimeExport('io-', 'loadConfig');
  const config = await loadConfig();
  const configuredToken = String(config?.gateway?.remote?.token || config?.gateway?.auth?.token || '').trim();
  if (!configuredToken) throw new Error('OpenClaw Gateway token is missing from both the process environment and canonical config');
  return configuredToken;
}

async function createPersistentGatewayCaller() {
  const [token, GatewayClient, loadOrCreateDeviceIdentity] = await Promise.all([
    resolveGatewayToken(),
    resolveRuntimeExport('client-', 'GatewayClient'),
    resolveRuntimeExport('device-identity-', 'loadOrCreateDeviceIdentity'),
  ]);
  const state = {
    client: null,
    ready: false,
    readyPromise: null,
    resolveReady: null,
    rejectReady: null,
    generation: ++gatewayConnectionGeneration,
    connectionGeneration: 0,
  };
  armGatewayReady(state);
  const client = new GatewayClient({
    url: GATEWAY_URL,
    token,
    instanceId: `qqagent-worker-${process.pid}-${state.generation}`,
    clientName: 'cli',
    clientDisplayName: 'qqagent-persistent-worker',
    mode: 'cli',
    role: 'operator',
    scopes: GATEWAY_SCOPES,
    deviceIdentity: loadOrCreateDeviceIdentity(),
    onHelloOk: () => {
      state.connectionGeneration = ++gatewayConnectionGeneration;
      state.ready = true;
      state.resolveReady?.();
      const directCaller = async (method, params, expectFinal, timeoutMs) => await client.request(method, params || {}, {
        expectFinal: !!expectFinal,
        timeoutMs,
      });
      resubscribeSessionMessages(directCaller, state.connectionGeneration).catch((err) => {
        process.stderr.write(`${JSON.stringify({ event_type: 'gateway_session_resubscribe_failed', payload: { error: safeErr(err) } })}\n`);
      });
    },
    onClose: () => {
      if (state.client !== client) return;
      armGatewayReady(state);
    },
    onConnectError: (err) => {
      if (!state.ready) state.rejectReady?.(err instanceof Error ? err : new Error(String(err || 'gateway connect failed')));
    },
    onEvent: (event) => ingestGatewaySessionEvent(event, state.connectionGeneration),
    onGap: (info) => markGatewaySessionGap(info, state.connectionGeneration),
  });
  state.client = client;
  gatewayClientState = state;
  client.start();
  try {
    await waitForGatewayReady(state, GATEWAY_READY_TIMEOUT_MS);
  } catch (err) {
    if (gatewayClientState === state) gatewayClientState = null;
    try { await client.stopAndWait({ timeoutMs: 1000 }); } catch { client.stop(); }
    throw err;
  }
  return async (method, params, expectFinal, timeoutMs) => {
    await waitForGatewayReady(state, Math.min(GATEWAY_READY_TIMEOUT_MS, Math.max(1000, Number(timeoutMs || GATEWAY_READY_TIMEOUT_MS))));
    return await client.request(method, params || {}, {
      expectFinal: !!expectFinal,
      timeoutMs,
    });
  };
}

function getCallGateway() {
  if (!callGatewayPromise) {
    const guarded = createPersistentGatewayCaller().catch((err) => {
      if (callGatewayPromise === guarded) callGatewayPromise = null;
      throw err;
    });
    callGatewayPromise = guarded;
  }
  return callGatewayPromise;
}

export async function resetInternalGatewayClient() {
  if (!gatewayResetPromise) {
    const reset = (async () => {
      const previous = gatewayClientState;
      gatewayClientState = null;
      callGatewayPromise = null;
      if (previous?.client) {
        try {
          await previous.client.stopAndWait({ timeoutMs: 1000 });
        } catch {
          previous.client.stop();
        }
      }
      await getCallGateway();
    })();
    gatewayResetPromise = reset;
    reset.finally(() => {
      if (gatewayResetPromise === reset) gatewayResetPromise = null;
    }).catch(() => {});
  }
  return await gatewayResetPromise;
}

export function isRecoverableGatewayTransportError(err) {
  const text = `${err?.code || ''} ${err?.name || ''} ${safeErr(err)}`.toLowerCase();
  return /persistent gateway client readiness timeout|econnreset|econnrefused|socket hang up|websocket.*closed|gateway_closed|connection reset|connection refused|remote end closed|fetch failed|\b1006\b|\b502\b|bad gateway|\b407\b|proxy authentication required/.test(text);
}

export function isAmbiguousAgentSubmitError(err) {
  const code = String(err?.code || '').trim().toUpperCase();
  const name = String(err?.name || '').trim();
  if (code === 'CLIENT_TIMEOUT' || /Gateway(?:Protocol)?RequestTimeoutError/.test(name)) {
    return err?.requestSent !== false;
  }
  // Gateway response errors carry an authoritative protocol code.  Only local
  // transport failures are ambiguous after the bounded reconnect retry.
  return !String(err?.gatewayCode || '').trim() && isRecoverableGatewayTransportError(err);
}

export async function executeGatewayRpcWithReconnect(callerProvider, resetClient, method, params, expectFinal, timeoutMs) {
  let lastError;
  for (let attempt = 1; attempt <= GATEWAY_RPC_MAX_ATTEMPTS; attempt += 1) {
    try {
      const caller = await callerProvider();
      return await caller(method, params, expectFinal, timeoutMs);
    } catch (err) {
      lastError = err;
      if (attempt >= GATEWAY_RPC_MAX_ATTEMPTS || !isRecoverableGatewayTransportError(err)) throw err;
      process.stderr.write(`${JSON.stringify({ event_type: 'gateway_transport_reconnect_started', payload: { method, attempt, error: safeErr(err) } })}\n`);
      await resetClient();
    }
  }
  throw lastError;
}

export function agentIdempotencyKey(req, sessionKey) {
  const seed = String(req?.idempotency_key || req?.request_id || req?.trace_id || `${sessionKey}:${Date.now()}`);
  return `qqagent-${createHash('sha256').update(seed).digest('hex').slice(0, 32)}`;
}

export function gatewayTransportStatus() {
  return {
    transport: 'in_process_persistent_gateway_client',
    ready: !!gatewayClientState?.ready,
    connection_generation: Number(gatewayClientState?.generation || 0),
    event_connection_generation: Number(gatewayClientState?.connectionGeneration || 0),
    event_stream_id: SESSION_EVENT_STREAM_ID,
    session_message_subscriptions: SESSION_EVENT_SUBSCRIPTIONS.size,
    openclaw_dist: OPENCLAW_DIST,
  };
}

export function enqueueSessionOutputEvent(sessionKey, output) {
  const key = String(sessionKey || '').trim();
  const normalized = output && typeof output === 'object' ? { ...output } : null;
  if (!key || !normalized) return null;
  const runId = String(normalized.run_id || normalized.runId || '').trim();
  const eventId = String(normalized.id || '').trim() || `external:${createHash('sha256').update(JSON.stringify(normalized)).digest('hex').slice(0, 24)}`;
  return appendSessionEvent({
    session_key: key,
    run_id: runId,
    kind: 'output',
    event_id: eventId,
    connection_generation: Number(gatewayClientState?.connectionGeneration || 0),
    gateway_seq: 0,
    output: { ...normalized, id: eventId, run_id: runId },
  });
}

function requestedSessionEventCursor(subscription) {
  if (String(subscription?.stream_id || '').trim() !== SESSION_EVENT_STREAM_ID) return 0;
  const value = Number(subscription?.cursor || 0);
  return Number.isSafeInteger(value) && value >= 0 ? value : 0;
}

function selectSessionEvents(subscriptions, limit) {
  const requested = new Map();
  for (const item of subscriptions) {
    const sessionKey = String(item?.session_key || item?.sessionKey || '').trim();
    if (!sessionKey) continue;
    requested.set(sessionKey, {
      cursor: requestedSessionEventCursor(item),
      active_run_ids: new Set(Array.isArray(item?.active_run_ids) ? item.active_run_ids.map((value) => String(value || '').trim()).filter(Boolean) : []),
    });
  }
  const bufferGapKeys = new Set();
  const gapEvents = [];
  for (const [sessionKey, request] of requested.entries()) {
    const prunedCursor = Number(SESSION_EVENT_PRUNED_CURSOR.get(sessionKey) || 0);
    if (request.cursor >= prunedCursor) continue;
    bufferGapKeys.add(sessionKey);
    const highWatermark = Number(SESSION_EVENT_HIGH_WATERMARK.get(sessionKey) || sessionEventCursor);
    gapEvents.push({
      session_key: sessionKey,
      run_id: '',
      kind: 'reconcile',
      reason: 'listener_buffer_gap',
      event_id: `listener:${SESSION_EVENT_STREAM_ID}:buffer-gap:${sessionKey}:${request.cursor}:${prunedCursor}`,
      connection_generation: Number(gatewayClientState?.connectionGeneration || 0),
      gateway_seq: 0,
      cursor: highWatermark,
      stream_id: SESSION_EVENT_STREAM_ID,
    });
  }
  const retainedEvents = [];
  for (const event of SESSION_EVENT_LOG) {
    const request = requested.get(String(event?.session_key || '').trim());
    if (bufferGapKeys.has(String(event?.session_key || '').trim())) continue;
    if (!request || Number(event?.cursor || 0) <= request.cursor) continue;
    const runId = String(event?.run_id || '').trim();
    if (event?.kind === 'reconcile' || (runId && request.active_run_ids.has(runId))) {
      retainedEvents.push(event);
      continue;
    }
    if (event?.kind === 'run_terminal' && !runId && request.active_run_ids.size === 1) {
      const [onlyRunId] = request.active_run_ids;
      retainedEvents.push({
        ...event,
        run_id: onlyRunId,
        event_id: `${String(event?.event_id || 'terminal')}:bound:${onlyRunId}`,
      });
    }
  }
  // Return at most one event per session.  The route cursor is the delivery
  // acknowledgement; keeping per-session order prevents a later successful
  // event from advancing past an earlier output whose downstream send failed.
  const selectedKeys = new Set(gapEvents.map((event) => event.session_key));
  const ordered = [...gapEvents];
  for (const event of retainedEvents) {
    const key = String(event?.session_key || '').trim();
    if (!key || selectedKeys.has(key)) continue;
    selectedKeys.add(key);
    ordered.push(event);
  }
  return ordered.slice(0, Math.max(1, Math.min(64, Number(limit || 64))));
}

export async function waitForSessionEvents(request = {}, callerOverride = null) {
  const subscriptions = Array.isArray(request?.subscriptions) ? request.subscriptions.slice(0, 64) : [];
  const requestedKeys = new Set(subscriptions.map((item) => String(item?.session_key || item?.sessionKey || '').trim()).filter(Boolean));
  const canonicalByRequested = new Map();
  const desiredKeys = new Set();
  const caller = typeof callerOverride === 'function' ? callerOverride : await getCallGateway();
  const generation = Number(gatewayClientState?.connectionGeneration || 0);
  for (const key of requestedKeys) {
    const leaseUntilMs = Math.max(...subscriptions
      .filter((item) => String(item?.session_key || item?.sessionKey || '').trim() === key)
      .map((item) => Number(item?.expires_at_ms || item?.expiresAtMs || 0)), 0);
    const record = await subscribeSessionMessages(caller, key, generation, 0, leaseUntilMs);
    canonicalByRequested.set(key, record.session_key);
    desiredKeys.add(record.session_key);
    // The route has adopted the exact run, so the short pre-activation fence
    // is no longer needed.  This lets the next empty desired set unsubscribe
    // before any downstream session-artifact cleanup.
    record.pending_until_ms = 0;
    schedulePendingSubscriptionCleanup(caller, record);
  }
  const normalizedSubscriptions = subscriptions.map((item) => {
    const requestedKey = String(item?.session_key || item?.sessionKey || '').trim();
    return { ...item, session_key: canonicalByRequested.get(requestedKey) || requestedKey };
  });
  for (const item of subscriptions) {
    const requestedKey = String(item?.session_key || item?.sessionKey || '').trim();
    const key = canonicalByRequested.get(requestedKey) || requestedKey;
    if (!key || String(item?.stream_id || '').trim() === SESSION_EVENT_STREAM_ID) continue;
    appendSessionEvent({
      session_key: key,
      run_id: '',
      kind: 'reconcile',
      reason: 'listener_stream_reset',
      event_id: `gateway:${generation}:stream-reset:${key}:${String(item?.stream_id || 'none')}`,
      connection_generation: generation,
      gateway_seq: 0,
    });
  }
  const now = Date.now();
  for (const [key, record] of [...SESSION_EVENT_SUBSCRIPTIONS.entries()]) {
    if (desiredKeys.has(key) || Number(record?.pending_until_ms || 0) > now) continue;
    await unsubscribeSessionMessages(caller, record);
  }
  let events = selectSessionEvents(normalizedSubscriptions, request?.limit);
  const timeoutMs = Math.max(0, Math.min(30000, Number(request?.timeout_ms || 0)));
  if (!events.length && timeoutMs > 0) {
    await new Promise((resolve) => {
      let settled = false;
      const done = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        SESSION_EVENT_WAITERS.delete(done);
        resolve();
      };
      const timer = setTimeout(done, timeoutMs);
      SESSION_EVENT_WAITERS.add(done);
    });
    events = selectSessionEvents(normalizedSubscriptions, request?.limit);
  }
  return {
    ok: true,
    stream_id: SESSION_EVENT_STREAM_ID,
    connection_generation: generation,
    subscriptions: [...SESSION_EVENT_SUBSCRIPTIONS.keys()],
    events,
  };
}

export async function releaseSessionEventSubscriptions(request = {}, callerOverride = null) {
  const requestedKeys = [...new Set(
    (Array.isArray(request?.session_keys) ? request.session_keys : [])
      .map((value) => String(value || '').trim())
      .filter(Boolean)
      .slice(0, 64),
  )];
  if (!requestedKeys.length) {
    return { ok: true, released: [], not_subscribed: [], subscriptions: [...SESSION_EVENT_SUBSCRIPTIONS.keys()] };
  }
  const notAfterMs = Number(request?.not_after_ms || 0);
  if (!Number.isSafeInteger(notAfterMs) || notAfterMs <= 0) {
    const error = new Error('listener_release_not_after_ms_required');
    error.code = 'LISTENER_RELEASE_FENCE_REQUIRED';
    throw error;
  }
  const records = [];
  const notSubscribed = [];
  for (const key of requestedKeys) {
    const record = SESSION_EVENT_SUBSCRIPTIONS.get(key);
    if (!record) {
      notSubscribed.push(key);
      continue;
    }
    const retainUntilMs = Math.max(Number(record?.pending_until_ms || 0), Number(record?.lease_until_ms || 0));
    if (retainUntilMs > notAfterMs) {
      const error = new Error(`listener_release_active_lease:${key}`);
      error.code = 'LISTENER_RELEASE_ACTIVE_LEASE';
      throw error;
    }
    records.push(record);
  }
  const released = [];
  if (records.length) {
    const caller = typeof callerOverride === 'function' ? callerOverride : await getCallGateway();
    for (const record of records) {
      await unsubscribeSessionMessages(caller, record);
      released.push(String(record.session_key || '').trim());
    }
  }
  for (const key of notSubscribed) {
    for (let index = SESSION_EVENT_LOG.length - 1; index >= 0; index -= 1) {
      if (String(SESSION_EVENT_LOG[index]?.session_key || '').trim() === key) SESSION_EVENT_LOG.splice(index, 1);
    }
    SESSION_EVENT_PRUNED_CURSOR.delete(key);
    SESSION_EVENT_HIGH_WATERMARK.delete(key);
  }
  wakeSessionEventWaiters();
  return {
    ok: true,
    released,
    not_subscribed: notSubscribed,
    subscriptions: [...SESSION_EVENT_SUBSCRIPTIONS.keys()],
  };
}
const RECENT_SESSION_PRECHECK = new Map();

function readStdin() {
  return new Promise((resolve, reject) => {
    let data = '';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (c) => (data += c));
    process.stdin.on('end', () => resolve(data));
    process.stdin.on('error', reject);
  });
}

export function safeErr(err) {
  return String(err?.message || err || '').slice(0, 300);
}

function parseJson(text) {
  try { return JSON.parse(text); } catch {}
  const start = text.indexOf('{');
  const end = text.lastIndexOf('}');
  if (start >= 0 && end > start) {
    try { return JSON.parse(text.slice(start, end + 1)); } catch {}
  }
  return null;
}

function roleLooksAssistant(value) {
  const v = String(value || '').toLowerCase();
  return v === 'assistant' || v === 'agent' || v === 'model';
}

function typeLooksAssistant(value) {
  const v = String(value || '').toLowerCase();
  return v === 'assistant' || v === 'final' || v === 'message_output';
}

function looksUserEcho(text) {
  const s = String(text || '').trim();
  if (!s) return true;
  if (/^\[[^\]]*gmt[^\]]*\]\s*/i.test(s)) return true;
  if (/^\{[\s\S]*"raw_content"\s*:/i.test(s)) return true;
  if (/^\{[\s\S]*"content"\s*:/i.test(s)) return true;
  return false;
}

function extractAssistantTextFromValue(value) {
  if (typeof value === 'string') {
    const inner = parseJson(value);
    if (inner && typeof inner.reply === 'string' && !looksUserEcho(inner.reply)) return inner.reply;
    if (!looksUserEcho(value)) return value;
    return '';
  }
  if (!value || typeof value !== 'object') return '';
  if (typeof value.reply === 'string' && !looksUserEcho(value.reply)) return value.reply;
  if (value.result && typeof value.result.reply === 'string' && !looksUserEcho(value.result.reply)) return value.result.reply;
  if (typeof value.text === 'string' && !looksUserEcho(value.text)) return value.text;
  return '';
}

export function extractCleanReply(value, maxDepth = 5) {
  let current = value;
  let depth = 0;
  while (depth < maxDepth) {
    if (current && typeof current === 'object' && !Array.isArray(current)) {
      if ('reply' in current || 'text' in current || 'result' in current) {
        current = current.reply ?? current.text ?? current.result ?? '';
      } else {
        return JSON.stringify(current);
      }
      depth += 1;
      continue;
    }
    if (typeof current === 'string') {
      const s = current.trim();
      if (!s) return '';
      if (s.startsWith('{') || s.startsWith('[')) {
        const parsed = parseJson(s);
        if (parsed && typeof parsed === 'object') {
          if (!Array.isArray(parsed) && !('reply' in parsed) && !('text' in parsed) && !('result' in parsed)) return s;
          current = parsed;
          depth += 1;
          continue;
        }
      }
      return s;
    }
    if (current == null) return '';
    return String(current).trim();
  }
  const fallback = String(current ?? '').trim();
  return fallback;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function contentItemLooksToolCall(item) {
  if (!item || typeof item !== 'object') return false;
  const type = String(item.type || '').toLowerCase();
  return type === 'toolcall' || type === 'tool_call' || type === 'function_call' || !!item.toolCallId || !!item.toolName;
}

function messageHasToolCall(msg) {
  if (!msg || typeof msg !== 'object') return false;
  if (Array.isArray(msg.tool_calls) && msg.tool_calls.length > 0) return true;
  if (Array.isArray(msg.toolCalls) && msg.toolCalls.length > 0) return true;
  if (contentItemLooksToolCall(msg)) return true;
  const content = Array.isArray(msg.content) ? msg.content : [];
  return content.some(contentItemLooksToolCall);
}

function parseMaybeJsonObject(value) {
  if (!value || typeof value !== 'string') return null;
  try {
    const parsed = JSON.parse(value);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function toolCallName(item) {
  if (!item || typeof item !== 'object') return '';
  const direct = String(item.name || item.toolName || item.tool_name || '').trim();
  if (direct) return direct;
  const fn = item.function && typeof item.function === 'object' ? item.function : null;
  return String(fn?.name || '').trim();
}

function isImageGenerationToolName(value) {
  return /^(image_generate|imagegen|image_generation|image_gen|mcp__image_generate|image_generate\.generate)$/i.test(String(value || '').trim());
}

function toolCallArguments(item) {
  if (!item || typeof item !== 'object') return {};
  const direct = item.arguments ?? item.args ?? item.input;
  if (direct && typeof direct === 'object' && !Array.isArray(direct)) return direct;
  const parsedDirect = parseMaybeJsonObject(String(direct || ''));
  if (parsedDirect) return parsedDirect;
  const fn = item.function && typeof item.function === 'object' ? item.function : null;
  if (fn) {
    if (fn.arguments && typeof fn.arguments === 'object' && !Array.isArray(fn.arguments)) return fn.arguments;
    const parsed = parseMaybeJsonObject(String(fn.arguments || ''));
    if (parsed) return parsed;
  }
  return {};
}

function collectToolCallItems(msg) {
  const items = [];
  if (!msg || typeof msg !== 'object') return items;
  if (contentItemLooksToolCall(msg)) items.push(msg);
  if (Array.isArray(msg.tool_calls)) items.push(...msg.tool_calls.filter((item) => item && typeof item === 'object'));
  if (Array.isArray(msg.toolCalls)) items.push(...msg.toolCalls.filter((item) => item && typeof item === 'object'));
  const content = Array.isArray(msg.content) ? msg.content : [];
  items.push(...content.filter(contentItemLooksToolCall));
  return items;
}

function toolResultName(msg) {
  if (!msg || typeof msg !== 'object') return '';
  return String(msg.toolName || msg.tool_name || msg.name || msg.tool || '').trim();
}

function toolResultCallId(msg) {
  if (!msg || typeof msg !== 'object') return '';
  return String(msg.toolCallId || msg.tool_call_id || msg.toolUseId || msg.tool_use_id || '').trim();
}

function collectToolResultAttachedMediaDirectives(msg, out = []) {
  if (!msg || typeof msg !== 'object') return out;
  const content = Array.isArray(msg.content) ? msg.content : [];
  for (const item of content) {
    if (!item || typeof item !== 'object') continue;
    const type = String(item.type || '').toLowerCase();
    if (!['image', 'media', 'attachment'].includes(type)) continue;
    for (const key of ['path', 'filePath', 'filepath', 'file_path', 'localPath', 'local_path', 'url']) {
      const p = mediaPathFromValue(item[key]);
      if (p) out.push(p);
    }
  }
  for (const key of ['path', 'filePath', 'filepath', 'file_path', 'localPath', 'local_path', 'url']) {
    const p = mediaPathFromValue(msg[key]);
    if (p) out.push(p);
  }
  return out;
}

function extractAssistantMessageText(msg) {
  if (!msg || typeof msg !== 'object' || messageHasToolCall(msg)) return '';
  return extractAssistantVisibleText(msg);
}

function mediaPathFromValue(value) {
  if (typeof value !== 'string') return '';
  const s = value.trim();
  if (!s) return '';
  if (/^https?:\/\//i.test(s)) return s;
  if (/^file:\/\//i.test(s)) return s.replace(/^file:\/\//i, '');
  if (/\.(png|jpe?g|gif|webp|bmp)$/i.test(s) && (s.startsWith('/') || s.startsWith('./') || s.startsWith('../'))) return s;
  return '';
}

function collectAssistantAttachedMediaDirectives(msg, out = []) {
  if (!msg || typeof msg !== 'object') return out;
  const content = Array.isArray(msg.content) ? msg.content : [];
  for (const item of content) {
    if (!item || typeof item !== 'object') continue;
    const type = String(item.type || '').toLowerCase();
    if (!['image', 'media', 'attachment', 'file'].includes(type)) continue;
    for (const key of ['path', 'filePath', 'filepath', 'file_path', 'localPath', 'local_path', 'url']) {
      const p = mediaPathFromValue(item[key]);
      if (p) out.push(p);
    }
  }
  return out;
}

function stripMediaDirectives(text) {
  return String(text || '')
    .split(/\r?\n/)
    .map((line) => line.replace(/\bMEDIA\s*:\s*(?:"[^"]+"|'[^']+'|\S+)/gi, '').trim())
    .filter((line) => line.length > 0)
    .join('\n')
    .trim();
}

function appendMediaDirectives(text, mediaPaths) {
  const unique = [];
  const seen = new Set();
  const base = String(text || '').trim();
  for (const p of mediaPaths || []) {
    const value = String(p || '').trim();
    if (!value || seen.has(value)) continue;
    if (base.includes(`MEDIA:${value}`)) continue;
    seen.add(value);
    unique.push(value);
  }
  if (!unique.length) return base;
  const mediaText = unique.map((p) => `MEDIA:${p}`).join('\n');
  const parsed = parseJson(base);
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && typeof parsed.reply === 'string') {
    const next = { ...parsed, reply: `${String(parsed.reply || '').trim()}${String(parsed.reply || '').trim() ? '\n' : ''}${mediaText}` };
    return JSON.stringify(next);
  }
  return `${base}${base ? '\n' : ''}${mediaText}`.trim();
}

function extractAssistantRawText(msg) {
  if (!msg || typeof msg !== 'object') return '';
  const mediaPaths = collectAssistantAttachedMediaDirectives(msg, []);
  if (typeof msg.reply === 'string' && !looksUserEcho(msg.reply)) return appendMediaDirectives(msg.reply, mediaPaths);
  if (typeof msg.text === 'string' && !looksUserEcho(msg.text)) return appendMediaDirectives(msg.text, mediaPaths);
  if (typeof msg.content === 'string') return appendMediaDirectives(looksUserEcho(msg.content) ? '' : msg.content, mediaPaths);
  const content = Array.isArray(msg.content) ? msg.content : [];
  for (let j = content.length - 1; j >= 0; j--) {
    const item = content[j];
    if (!item || typeof item !== 'object') continue;
    if (contentItemLooksToolCall(item)) continue;
    const type = String(item.type || '').toLowerCase();
    if (type && !['text', 'final', 'message_output', 'assistant'].includes(type)) continue;
    const rawText = typeof item.text === 'string' ? item.text : '';
    if (rawText && !looksUserEcho(rawText)) return appendMediaDirectives(rawText, mediaPaths);
  }
  return appendMediaDirectives('', mediaPaths);
}

function extractAssistantVisibleText(msg) {
  if (!msg || typeof msg !== 'object') return '';
  const mediaPaths = collectAssistantAttachedMediaDirectives(msg, []);
  const direct = extractAssistantTextFromValue(msg);
  if (direct) return appendMediaDirectives(direct, mediaPaths);
  if (typeof msg.content === 'string') return appendMediaDirectives(looksUserEcho(msg.content) ? '' : msg.content, mediaPaths);
  const content = Array.isArray(msg.content) ? msg.content : [];
  for (let j = content.length - 1; j >= 0; j--) {
    const item = content[j];
    if (!item || typeof item !== 'object') continue;
    const type = String(item.type || '').toLowerCase();
    if (type && !['text', 'final', 'message_output', 'assistant'].includes(type)) continue;
    const rawText = typeof item.text === 'string' ? item.text : '';
    const text = extractAssistantTextFromValue(rawText);
    if (text) return appendMediaDirectives(text, mediaPaths);
  }
  return appendMediaDirectives('', mediaPaths);
}

export function extractReply(obj) {
  if (!obj) return '';
  const direct = extractAssistantTextFromValue(obj);
  if (direct) return direct;

  const payloads = Array.isArray(obj.payloads) ? obj.payloads : [];
  for (let i = payloads.length - 1; i >= 0; i--) {
    const payload = payloads[i];
    const authorOk = roleLooksAssistant(payload?.role) || roleLooksAssistant(payload?.author) || roleLooksAssistant(payload?.sender) || typeLooksAssistant(payload?.type);
    if (!authorOk || messageHasToolCall(payload)) continue;
    const text = extractAssistantMessageText(payload);
    if (text) return text;
  }

  if (Array.isArray(obj.messages)) {
    for (let i = obj.messages.length - 1; i >= 0; i--) {
      const msg = obj.messages[i];
      const authorOk = roleLooksAssistant(msg?.role) || roleLooksAssistant(msg?.author) || roleLooksAssistant(msg?.sender) || typeLooksAssistant(msg?.type);
      if (!authorOk) continue;
      const text = extractAssistantMessageText(msg);
      if (text) return text;
    }
  }
  return '';
}

function normalizeOutputTimestamp(value) {
  const n = Number(value || 0);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return n < 10_000_000_000 ? Math.floor(n * 1000) : Math.floor(n);
}

function stableOutputId(msg, text, timestampMs, index) {
  const explicit = msg?.id || msg?.messageId || msg?.message_id || msg?.responseId || msg?.response_id || msg?.runId || msg?.run_id || msg?.__openclaw?.id || msg?.__openclaw?.seq;
  if (explicit) return String(explicit);
  return createHash('sha256').update(JSON.stringify({ text, timestampMs })).digest('hex').slice(0, 24);
}

function messageLooksGatewayInjectedRuntimeError(msg, text) {
  const provider = String(msg?.provider || '').trim().toLowerCase();
  const model = String(msg?.model || '').trim().toLowerCase();
  const api = String(msg?.api || '').trim().toLowerCase();
  const clean = String(text || '').replace(/^\[\[reply_to:[^\]]+\]\]\s*/i, '').trim().toLowerCase();
  if (!clean.includes('auth refresh request timed out after')) return false;
  return provider === 'openclaw' || model === 'gateway-injected' || api.includes('openclaw');
}

function roleLooksToolResult(value) {
  return /^(tool|toolresult|tool_result|function|functionresult|function_result)$/i.test(String(value || '').trim());
}

function messageLooksToolResult(msg) {
  if (!msg || typeof msg !== 'object') return false;
  return roleLooksToolResult(msg.role) || roleLooksToolResult(msg.author) || roleLooksToolResult(msg.sender) || roleLooksToolResult(msg.type);
}

function mirrorIdentityForMessage(msg) {
  return String(msg?.__openclaw?.mirrorIdentity || msg?.mirrorIdentity || msg?.mirror_identity || '').trim();
}

function turnIdFromMirrorIdentity(value) {
  const text = String(value || '').trim();
  if (!text) return '';
  const first = text.split(':')[0] || '';
  return first.includes('-') ? first : '';
}

function turnIdFromMessage(msg) {
  const fromMirror = turnIdFromMirrorIdentity(mirrorIdentityForMessage(msg));
  if (fromMirror) return fromMirror;
  const idem = String(msg?.idempotencyKey || msg?.idempotency_key || '').trim();
  if (!idem) return '';
  const parts = idem.split(':').filter(Boolean);
  for (let i = parts.length - 1; i >= 0; i--) {
    if (parts[i] && parts[i].includes('-')) return parts[i];
  }
  return '';
}

function submittedAtMs(value) {
  if (typeof value === 'number' && Number.isFinite(value)) return normalizeOutputTimestamp(value);
  const text = String(value || '').trim();
  if (!text) return 0;
  const parsed = Date.parse(text);
  return Number.isFinite(parsed) ? parsed : 0;
}

function promptTextFromMessage(msg) {
  if (!msg || typeof msg !== 'object') return '';
  if (typeof msg.content === 'string') return msg.content;
  if (typeof msg.text === 'string') return msg.text;
  return '';
}

function promptIdentityFromText(text) {
  const value = String(text || '');
  const userMatch = value.match(/(?:^|\n)\s*user_id\s*:\s*([^\s\r\n]+)/i);
  const groupMatch = value.match(/(?:^|\n)\s*group_id\s*:\s*([^\s\r\n]+)/i);
  return {
    userId: userMatch ? String(userMatch[1] || '').trim() : '',
    groupId: groupMatch ? String(groupMatch[1] || '').trim() : '',
  };
}

function buildTurnRunIdMap(messages, activeRunContexts = []) {
  const contexts = Array.isArray(activeRunContexts)
    ? activeRunContexts.map((ctx) => ({
        runId: String(ctx?.run_id || ctx?.runId || '').trim(),
        speakerUserId: String(ctx?.speaker_user_id || ctx?.speakerUserId || ctx?.user_id || '').trim(),
        groupId: String(ctx?.group_id || ctx?.groupId || '').trim(),
        submittedMs: submittedAtMs(ctx?.submitted_at_ms || ctx?.submittedAtMs || ctx?.submitted_at || ctx?.submittedAt),
      })).filter((ctx) => ctx.runId)
    : [];
  if (!contexts.length || !Array.isArray(messages) || !messages.length) return new Map();
  const prompts = [];
  for (const msg of messages) {
    const turnId = turnIdFromMessage(msg);
    if (!turnId) continue;
    const mirror = mirrorIdentityForMessage(msg);
    if (mirror && !mirror.endsWith(':prompt')) continue;
    const role = String(msg?.role || msg?.author || msg?.sender || '').toLowerCase();
    if (role && role !== 'user') continue;
    const timestampMs = normalizeOutputTimestamp(msg?.timestamp || msg?.createdAt || msg?.created_at || msg?.time || msg?.date);
    const identity = promptIdentityFromText(promptTextFromMessage(msg));
    prompts.push({ turnId, timestampMs, ...identity });
  }
  const usedTurns = new Set();
  const map = new Map();
  for (const ctx of contexts.sort((a, b) => a.submittedMs - b.submittedMs)) {
    let best = null;
    for (const prompt of prompts) {
      if (usedTurns.has(prompt.turnId)) continue;
      if (ctx.speakerUserId && prompt.userId && ctx.speakerUserId !== prompt.userId) continue;
      if (ctx.groupId && prompt.groupId && ctx.groupId !== prompt.groupId) continue;
      const delta = ctx.submittedMs && prompt.timestampMs ? Math.abs(prompt.timestampMs - ctx.submittedMs) : 0;
      if (ctx.submittedMs && prompt.timestampMs && delta > 180_000) continue;
      if (!best || delta < best.delta) best = { ...prompt, delta };
    }
    if (best) {
      map.set(best.turnId, ctx.runId);
      usedTurns.add(best.turnId);
    }
  }
  return map;
}

function fallbackRunIdForOutput(msg, timestampMs = 0, fallbackRunIds = [], turnRunIds = new Map(), activeRunContexts = []) {
  // Gateway session history stores the authoritative run id under
  // __openclaw.runId; preserve top-level aliases for older transcripts.
  const explicit = String(msg?.runId || msg?.run_id || msg?.__openclaw?.runId || msg?.__openclaw?.run_id || '').trim();
  if (explicit) return explicit;
  const turnId = turnIdFromMessage(msg);
  if (turnId && turnRunIds && typeof turnRunIds.get === 'function') {
    const mapped = String(turnRunIds.get(turnId) || '').trim();
    if (mapped) return mapped;
  }
  return '';
}

export function collectAssistantOutputs(sess, afterTimestampMs = 0, opts = {}) {
  const messages = Array.isArray(sess?.messages) ? sess.messages : [];
  const fallbackRunIds = Array.isArray(opts?.activeRunIds) ? opts.activeRunIds : [];
  const turnRunIds = buildTurnRunIdMap(messages, opts?.activeRunContexts);
  const out = [];
  let pendingGeneratedMediaPaths = [];
  let pendingImageGenerationToolCall = false;
  for (let i = 0; i < messages.length; i++) {
    const msg = messages[i];
    const timestampMs = normalizeOutputTimestamp(msg?.timestamp || msg?.createdAt || msg?.created_at || msg?.time || msg?.date);
    if (messageLooksToolResult(msg)) {
      const resultToolName = toolResultName(msg);
      if (isImageGenerationToolName(resultToolName) || pendingImageGenerationToolCall) {
        pendingGeneratedMediaPaths.push(...collectToolResultAttachedMediaDirectives(msg, []));
      }
      pendingImageGenerationToolCall = false;
      if (timestampMs && timestampMs > Number(afterTimestampMs || 0)) {
        out.push({
          id: stableOutputId(msg, '__tool_activity__', timestampMs, i),
          text: 'NO_REPLY',
          timestamp_ms: timestampMs,
          run_id: fallbackRunIdForOutput(msg, timestampMs, fallbackRunIds, turnRunIds, opts?.activeRunContexts),
          tool_call_id: toolResultCallId(msg),
          role: String(msg?.role || msg?.author || msg?.sender || ''),
          output_type: 'tool_activity',
        });
      }
      continue;
    }
    const authorOk = roleLooksAssistant(msg?.role) || roleLooksAssistant(msg?.author) || roleLooksAssistant(msg?.sender) || typeLooksAssistant(msg?.type);
    if (!authorOk) continue;
    if (messageHasToolCall(msg)) {
      pendingImageGenerationToolCall = collectToolCallItems(msg).some((item) => isImageGenerationToolName(toolCallName(item)));
      const rawInterimText = stripMediaDirectives(extractAssistantRawText(msg));
      if (timestampMs && timestampMs > Number(afterTimestampMs || 0)) {
        out.push({
          id: stableOutputId(msg, rawInterimText || '__assistant_tool_activity__', timestampMs, i),
          text: rawInterimText || 'NO_REPLY',
          timestamp_ms: timestampMs,
          run_id: fallbackRunIdForOutput(msg, timestampMs, fallbackRunIds, turnRunIds, opts?.activeRunContexts),
          role: String(msg?.role || msg?.author || msg?.sender || ''),
          output_type: rawInterimText ? 'assistant_interim' : 'tool_activity',
        });
      }
      continue;
    }
    const rawText = appendMediaDirectives(extractAssistantRawText(msg), pendingGeneratedMediaPaths).trim();
    pendingGeneratedMediaPaths = [];
    pendingImageGenerationToolCall = false;
    const text = rawText.trim();
    if (!text) continue;
    if (messageLooksGatewayInjectedRuntimeError(msg, text)) continue;
    if (!timestampMs || timestampMs <= Number(afterTimestampMs || 0)) continue;
    out.push({
      id: stableOutputId(msg, text, timestampMs, i),
      text,
      timestamp_ms: timestampMs,
      run_id: fallbackRunIdForOutput(msg, timestampMs, fallbackRunIds, turnRunIds, opts?.activeRunContexts),
      role: String(msg?.role || msg?.author || msg?.sender || ''),
      output_type: 'assistant_final',
      provider: String(msg?.provider || ''),
      model: String(msg?.model || ''),
      api: String(msg?.api || ''),
    });
  }
  out.sort((a, b) => (a.timestamp_ms - b.timestamp_ms) || String(a.id).localeCompare(String(b.id)));
  return out;
}

export async function fetchBoundedSessionHistory(caller, sessionKey, limit = 20, timeoutMs = 15000, cursor = '') {
  if (typeof caller !== 'function') throw new Error('gateway_history_caller_required');
  const key = String(sessionKey || '').trim();
  if (!key) throw new Error('gateway_history_session_key_required');
  const boundedLimit = Math.max(1, Math.min(50, Number(limit || 20)));
  const cleanCursor = String(cursor || '').trim();
  const params = { sessionKey: key, limit: boundedLimit };
  if (cleanCursor) params.cursor = cleanCursor;
  const history = await caller('chat.history', params, false, timeoutMs);
  if (history?.kind === 'reset') return history;
  if (!history || !Array.isArray(history.messages)) throw new Error('gateway_chat_history_invalid_result');
  if (history.deltaCursor !== undefined && typeof history.deltaCursor !== 'string') {
    throw new Error('gateway_chat_history_invalid_cursor');
  }
  return history;
}

export function mergeAssistantOutputs(eventOutputs, transcriptOutputs, limit = 20, opts = {}) {
  const knownSourceReplies = Array.isArray(opts?.knownSourceReplies) ? opts.knownSourceReplies : eventOutputs;
  const sourceToolCallIds = new Set(
    knownSourceReplies
      .map((output) => String(output?.tool_call_id || '').trim())
      .filter(Boolean)
  );
  const sourceReplyTexts = new Set(
    knownSourceReplies
      .map((output) => String(output?.text || '').replace(/\s+/g, ' ').trim())
      .filter(Boolean)
  );
  const sourceTerminalFinals = new Set(
    knownSourceReplies
      .filter((output) => output?.output_type === 'assistant_final')
      .map((output) => {
        const runId = String(output?.run_id || '').trim();
        const normalizedText = String(output?.text || '').replace(/\s+/g, ' ').trim();
        return runId && normalizedText ? `${runId}\u0000${normalizedText}` : '';
      })
      .filter(Boolean)
  );
  const seenIds = new Set();
  const ordered = [...eventOutputs, ...transcriptOutputs]
    .filter((output) => {
      const id = String(output?.id || '').trim();
      if (!id || seenIds.has(id)) return false;
      const toolCallId = String(output?.tool_call_id || '').trim();
      const normalizedText = String(output?.text || '').replace(/\s+/g, ' ').trim();
      const runId = String(output?.run_id || '').trim();
      if (
        output?.output_type === 'assistant_interim' &&
        !id.startsWith('source-reply:') &&
        ((toolCallId && sourceToolCallIds.has(toolCallId)) || (normalizedText && sourceReplyTexts.has(normalizedText)))
      ) return false;
      if (
        output?.output_type === 'assistant_final' &&
        !id.startsWith('source-reply:') &&
        runId &&
        normalizedText &&
        sourceTerminalFinals.has(`${runId}\u0000${normalizedText}`)
      ) return false;
      seenIds.add(id);
      return true;
    })
    .sort((a, b) => (Number(a.timestamp_ms || 0) - Number(b.timestamp_ms || 0)) || String(a.id).localeCompare(String(b.id)));
  const maxOutputs = Math.max(1, Number(limit || 20));
  if (ordered.length <= maxOutputs) return ordered;

  // A tool loop can produce an unbounded run of tool_activity/NO_REPLY
  // markers before the terminal assistant JSON. Keeping the first page
  // verbatim would make a submit-only caller repeatedly receive only those
  // markers and never observe the terminal reply. Preserve terminal assistant
  // outputs in the bounded page; tool activity is observational and can be
  // safely dropped when paging a long backlog.
  const terminalTail = ordered
    .filter((output) => output?.output_type !== 'tool_activity')
    .slice(-maxOutputs);
  const terminalIds = new Set(terminalTail.map((output) => String(output?.id || '')));
  const prefix = ordered
    .filter((output) => !terminalIds.has(String(output?.id || '')))
    .slice(0, Math.max(0, maxOutputs - terminalTail.length));
  return [...prefix, ...terminalTail]
    .sort((a, b) => (Number(a.timestamp_ms || 0) - Number(b.timestamp_ms || 0)) || String(a.id).localeCompare(String(b.id)));
}

export async function callInternalGateway(method, params, expectFinal, timeoutMs) {
  return await executeGatewayRpcWithReconnect(
    getCallGateway,
    resetInternalGatewayClient,
    method,
    params,
    expectFinal,
    timeoutMs,
  );
}

function sanitizeKnowledgeSource(value) {
  const raw = String(value || '').replace(/\\/g, '/').trim();
  const normalized = raw.replace('/home/leon/OpenClawWorkspaces/QQManagerAgent/knowledge_base/', 'knowledge_base/');
  const idx = normalized.toLowerCase().indexOf('knowledge_base/');
  if (idx >= 0) return normalized.slice(idx).slice(0, 200);
  if (/^(群组资料|军团资料|规则制度|报告索引|原始文档)\//.test(normalized)) return `knowledge_base/${normalized}`.slice(0, 200);
  if (/^knowledge_base\//.test(normalized)) return normalized.slice(0, 200);
  return '';
}

function sanitizeToolArg(key, value) {
  const k = String(key || '').toLowerCase();
  if (value == null) return undefined;
  if (typeof value === 'string') {
    if (/(token|secret|auth|private[_ ]?key|password)/i.test(k)) return undefined;
    if (['query', 'q'].includes(k)) return String(value).slice(0, 160);
    if (['relative_path', 'path', 'source', 'file'].includes(k)) return sanitizeKnowledgeSource(value) || undefined;
    return undefined;
  }
  return undefined;
}

function parseEmbeddedJsonString(value) {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (!trimmed || (!trimmed.startsWith('{') && !trimmed.startsWith('['))) return null;
  return parseJson(trimmed);
}

export function extractManagerToolObservation(obj) {
  const observation = {
    memory_search_called: null,
    memory_get_called: null,
    memory_hit: null,
    knowledge_hit: null,
    tool_names: [],
    tool_call_count: 0,
    knowledge_sources: [],
    tool_arguments: [],
    execution_trace_present: false,
    tool_summary_present: false,
    system_tools_visible: false,
    observation_unavailable: false,
  };
  const seenTools = new Set();
  const calledTools = new Set();
  const seenSources = new Set();
  let memoryHitCandidate = false;

  function addTool(name, called = true) {
    const tool = String(name || '').trim();
    if (!tool) return;
    if (!seenTools.has(tool)) {
      seenTools.add(tool);
      observation.tool_names.push(tool);
    }
    if (called) calledTools.add(tool);
    const low = tool.toLowerCase();
    if (called) {
      if (low === 'memory_search') observation.memory_search_called = true;
      if (low === 'memory_get') observation.memory_get_called = true;
    }
  }

  function addSource(value) {
    const safe = sanitizeKnowledgeSource(value);
    if (safe && !seenSources.has(safe)) {
      seenSources.add(safe);
      observation.knowledge_sources.push(safe);
    }
  }

  function addToolArgs(toolName, args) {
    if (!args || typeof args !== 'object' || Array.isArray(args)) return;
    const safe = {};
    for (const [key, value] of Object.entries(args)) {
      const sanitized = sanitizeToolArg(key, value);
      if (sanitized !== undefined) safe[key] = sanitized;
    }
    if (Object.keys(safe).length > 0) {
      observation.tool_arguments.push({ tool_name: String(toolName || '').slice(0, 80), args: safe });
    }
  }

  function parseStructuredResults(node) {
    if (!node || typeof node !== 'object') return;
    const result = node.result && typeof node.result === 'object' ? node.result : null;
    const meta = result && typeof result.meta === 'object' ? result.meta : (node.meta && typeof node.meta === 'object' ? node.meta : null);
    const toolSummary = meta && typeof meta.toolSummary === 'object' ? meta.toolSummary : (node.toolSummary && typeof node.toolSummary === 'object' ? node.toolSummary : null);
    if (toolSummary) {
      observation.tool_summary_present = true;
      if (typeof toolSummary.calls === 'number' && Number.isFinite(toolSummary.calls)) {
        observation.tool_call_count = Math.max(observation.tool_call_count, toolSummary.calls);
      }
      const tools = Array.isArray(toolSummary.tools) ? toolSummary.tools : [];
      for (const name of tools) addTool(name, true);
      const summaryResults = Array.isArray(toolSummary.results) ? toolSummary.results : [];
      for (const item of summaryResults) visit(item);
      const summaryErrors = Array.isArray(toolSummary.errors) ? toolSummary.errors : [];
      for (const item of summaryErrors) visit(item);
    }

    const executionTrace = meta && typeof meta.executionTrace === 'object' ? meta.executionTrace : (node.executionTrace && typeof node.executionTrace === 'object' ? node.executionTrace : null);
    if (executionTrace) {
      observation.execution_trace_present = true;
      const toolCalls = Array.isArray(executionTrace.toolCalls) ? executionTrace.toolCalls : [];
      for (const call of toolCalls) {
        const toolName = call?.toolName || call?.tool_name || call?.name || call?.tool;
        addTool(toolName, true);
        addToolArgs(toolName, call?.arguments || call?.args || call?.input || call?.params);
        visit(call);
      }
      const steps = Array.isArray(executionTrace.steps) ? executionTrace.steps : [];
      for (const step of steps) visit(step);
      const events = Array.isArray(executionTrace.events) ? executionTrace.events : [];
      for (const event of events) visit(event);
    }

    const systemPromptReport = meta && typeof meta.systemPromptReport === 'object' ? meta.systemPromptReport : (node.systemPromptReport && typeof node.systemPromptReport === 'object' ? node.systemPromptReport : null);
    const systemEntries = Array.isArray(systemPromptReport?.tools?.entries) ? systemPromptReport.tools.entries : [];
    if (systemEntries.length) {
      observation.system_tools_visible = true;
      for (const entry of systemEntries) {
        const name = String(entry?.name || '').trim();
        if (name) addTool(name, false);
      }
    }

    const payloads = Array.isArray(result?.payloads) ? result.payloads : (Array.isArray(node.payloads) ? node.payloads : []);
    for (const payload of payloads) {
      if (typeof payload?.text === 'string') {
        const parsed = parseEmbeddedJsonString(payload.text);
        if (parsed) visit(parsed);
      }
      visit(payload);
    }
  }

  function visit(node) {
    if (node == null) return;
    if (typeof node === 'string') {
      const s = node;
      if (/memory_search/i.test(s)) observation.memory_search_called = true;
      if (/memory_get/i.test(s)) observation.memory_get_called = true;
      if (/executiontrace|execution_trace|tool_call|tool_result/i.test(s)) observation.execution_trace_present = true;
      addSource(s);
      const parsed = parseEmbeddedJsonString(s);
      if (parsed) visit(parsed);
      if (/knowledge_context|snippet|source/i.test(s) && /铁血|编年史|发展战略|信条|knowledge_base/i.test(s)) memoryHitCandidate = true;
      return;
    }
    if (Array.isArray(node)) {
      for (const item of node) visit(item);
      return;
    }
    if (typeof node !== 'object') return;

    const toolName = node.toolName || node.tool_name || node.name || node.method || node.type;
    if (typeof toolName === 'string') {
      const low = toolName.toLowerCase();
      if (/(memory_search|memory_get|tool_call|tool_result|web_search|web_fetch)/.test(low)) addTool(toolName, true);
      if (low.includes('executiontrace') || low.includes('tool_call') || low.includes('tool_result')) observation.execution_trace_present = true;
      addToolArgs(toolName, node.arguments || node.args || node.input || node.params);
    }
    if (typeof toolName === 'string') {
      const low = toolName.toLowerCase();
      if (/(memory_search|memory_get|tool_call|tool_result|web_search|web_fetch)/.test(low)) addTool(toolName, true);
      if (low.includes('executiontrace') || low.includes('tool_call') || low.includes('tool_result')) observation.execution_trace_present = true;
    }

    for (const [key, value] of Object.entries(node)) {
      const lowerKey = String(key || '').toLowerCase();
      if (lowerKey.includes('executiontrace') || lowerKey.includes('execution_trace')) observation.execution_trace_present = true;
      if (lowerKey.includes('memory_search')) observation.memory_search_called = true;
      if (lowerKey.includes('memory_get')) observation.memory_get_called = true;
      if (['source', 'path', 'relative_path', 'file'].includes(lowerKey) && typeof value === 'string') {
        addSource(value);
      }
      if ((lowerKey.includes('hit') || lowerKey.includes('matched')) && typeof value === 'boolean') {
        if (value) memoryHitCandidate = true;
        if (observation.memory_hit === null) observation.memory_hit = value;
        if (lowerKey.includes('knowledge') && observation.knowledge_hit === null) observation.knowledge_hit = value;
      }
      visit(value);
    }
  }

  parseStructuredResults(obj);
  visit(obj);
  if (!observation.tool_call_count) observation.tool_call_count = calledTools.size;
  if (observation.memory_search_called === null) observation.memory_search_called = false;
  if (observation.memory_get_called === null) observation.memory_get_called = false;
  if (observation.memory_hit === null) {
    observation.memory_hit = observation.knowledge_sources.length > 0 || memoryHitCandidate ? true : (observation.memory_search_called ? false : null);
  }
  if (observation.knowledge_hit === null) observation.knowledge_hit = observation.knowledge_sources.length > 0 || memoryHitCandidate ? true : null;
  observation.observation_unavailable = !observation.tool_summary_present && !observation.execution_trace_present && observation.tool_names.length === 0;
  observation.tool_arguments = observation.tool_arguments.slice(0, 10);
  observation.knowledge_sources = observation.knowledge_sources.slice(0, 10);
  return observation;
}

function extractProfile(obj, elapsedMs) {
  const managerTools = extractManagerToolObservation(obj);
  const profile = {
    tool_search_called: null,
    tool_fetch_called: null,
    fetch_count: 0,
    urls_found_count: 0,
    web_evidence_present: false,
    persistent_elapsed_ms: elapsedMs,
    agent_elapsed_ms: elapsedMs,
    manager_tools: managerTools,
  };
  const text = JSON.stringify(obj || {});
  if (/web_search/i.test(text)) profile.tool_search_called = true;
  if (/web_fetch/i.test(text)) profile.tool_fetch_called = true;
  const urlMatches = text.match(/https?:\/\//g);
  profile.urls_found_count = urlMatches ? urlMatches.length : 0;
  profile.web_evidence_present = profile.urls_found_count > 0;
  return profile;
}

function normalizeEventTimestamp(value) {
  const n = Number(value || 0);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return n < 10_000_000_000 ? n * 1000 : n;
}

function recentSessionSlice(sess, sinceMs) {
  if (!sess || typeof sess !== 'object' || !Array.isArray(sess.messages)) return sess;
  const recentMessages = sess.messages.filter((msg) => {
    const ts = normalizeEventTimestamp(msg?.timestamp || msg?.createdAt || msg?.time || msg?.date);
    return !ts || ts >= sinceMs;
  });
  return { ...sess, messages: recentMessages };
}

function sessionAssistantAfterTimestamp(sess, minTimestamp) {
  const minTs = Number(minTimestamp || 0);
  if (!minTs || !sess || typeof sess !== 'object' || !Array.isArray(sess.messages)) return sess;
  return {
    ...sess,
    messages: sess.messages.filter((msg) => {
      const authorOk = roleLooksAssistant(msg?.role) || roleLooksAssistant(msg?.author) || roleLooksAssistant(msg?.sender) || typeLooksAssistant(msg?.type);
      if (!authorOk) return true;
      const ts = normalizeEventTimestamp(msg?.timestamp || msg?.createdAt || msg?.time || msg?.date);
      return ts > minTs;
    }),
  };
}

function latestAssistantTimestampInSession(sess, current = 0) {
  let latest = Number(current || 0);
  if (!sess || typeof sess !== 'object' || !Array.isArray(sess.messages)) return latest;
  for (const msg of sess.messages) {
    const authorOk = roleLooksAssistant(msg?.role) || roleLooksAssistant(msg?.author) || roleLooksAssistant(msg?.sender) || typeLooksAssistant(msg?.type);
    if (!authorOk) continue;
    const ts = normalizeEventTimestamp(msg?.timestamp || msg?.createdAt || msg?.time || msg?.date);
    if (ts > latest) latest = ts;
  }
  return latest;
}

function latestAssistantTimestampInReplySource(obj, current = 0) {
  let latest = latestAssistantTimestampInSession(obj, current);
  const payloads = Array.isArray(obj?.payloads) ? obj.payloads : [];
  for (const payload of payloads) {
    const authorOk = roleLooksAssistant(payload?.role) || roleLooksAssistant(payload?.author) || roleLooksAssistant(payload?.sender) || typeLooksAssistant(payload?.type);
    if (!authorOk) continue;
    const ts = normalizeEventTimestamp(payload?.timestamp || payload?.createdAt || payload?.time || payload?.date);
    if (ts > latest) latest = ts;
  }
  return latest;
}

function buildDeferredRelayPayload(sessionKey, latestAssistantTimestamp, runId = '') {
  return {
    session_key: sessionKey,
    latest_assistant_timestamp: Number(latestAssistantTimestamp || 0),
    run_id: String(runId || ''),
  };
}

export async function runFlow(caller, req) {
  const started = Date.now();
  const timeoutMs = Number(req.timeout_seconds || 45) * 1000;
  const sessionKey = req.session_key || airEnvironmentValue('ALYX_WORKER_SESSION_KEY', 'QQAGENT_WORKER_SESSION_KEY');
  if (!sessionKey) throw new Error('session_key_required');
  const timings = {};
  const traceId = String(req.trace_id || `trace-${Date.now()}`);
  const requestText = String(req.message || req.current_user_message || '');
  const requestType = req.task_type === 'chat_long' ? 'LONG' : (/^(你好|hi|hello|在吗|在么|嗨)/i.test(requestText.trim()) && requestText.trim().length <= 12 ? 'HELLO' : (/(查|搜|最新|下载|测试版|资格|开放|iOS)/i.test(requestText) || requestText.length > 60 ? 'SEARCH' : 'NORMAL'));
  const latencyCategory = ['casual', 'memory', 'group', 'tool'].includes(String(req.latency_category || '').trim()) ? String(req.latency_category).trim() : 'casual';
  const shortRequest = requestType === 'HELLO' || (requestType === 'NORMAL' && requestText.trim().length <= 24);
  const emitPhase = (phase, extra = {}) => {
    try {
      process.stderr.write(`${JSON.stringify({ event_type: phase, payload: { trace_id: traceId, request_type: requestType, latency_category: latencyCategory, phase, elapsed_ms: Date.now() - started, ...extra } })}\n`);
    } catch {}
  };
  const phaseError = (phase, err) => {
    const e = err instanceof Error ? err : new Error(String(err || phase));
    e.phase = phase;
    return e;
  };

  emitPhase('worker_runflow_started');

  const doSystemPresence = !!req.system_presence_enabled;
  if (doSystemPresence) {
    let t0 = Date.now();
    await caller('system-presence', {}, false, Math.min(timeoutMs, 15000));
    timings.system_presence_ms = Date.now() - t0;
    timings.system_presence_skipped = false;
    timings.system_presence_reason = String(req.system_presence_reason || 'requested');
  } else {
    timings.system_presence_ms = 0;
    timings.system_presence_skipped = true;
    timings.system_presence_reason = String(req.system_presence_reason || 'disabled_for_normal_request');
  }

  let t0 = Date.now();

  let sessionVisible = false;
  let sessionsGetUsed = false;
  let agentWaitPayloadUsed = false;
  const submitOnly = req.submit_only !== false;
  const ttlSeconds = Math.max(0, Number(req.session_precheck_ttl_seconds || 0));
  const skipPrecheckIfRecent = !!req.skip_session_precheck_if_recent;
  const lastPrecheckAt = Number(RECENT_SESSION_PRECHECK.get(sessionKey) || 0);
  const now = Date.now();
  const ttlActive = skipPrecheckIfRecent && ttlSeconds > 0 && lastPrecheckAt > 0 && (now - lastPrecheckAt) < ttlSeconds * 1000;
  if (submitOnly) {
    timings.sessions_get_pre_ms = 0;
    timings.session_precheck_skipped = true;
    timings.session_precheck_skip_reason = 'submit_only';
  } else if (ttlActive) {
    timings.sessions_get_pre_ms = 0;
    timings.session_precheck_skipped = true;
    timings.session_precheck_skip_reason = 'ttl_recent';
  } else {
    try {
      emitPhase('worker_gateway_session_get_started');
      t0 = Date.now();
      const sess = await caller('sessions.get', { key: sessionKey, limit: 1 }, false, 15000);
      timings.sessions_get_pre_ms = Date.now() - t0;
      timings.session_precheck_skipped = false;
      timings.session_precheck_skip_reason = '';
      sessionVisible = !!sess;
      RECENT_SESSION_PRECHECK.set(sessionKey, Date.now());
      emitPhase('worker_gateway_session_get_success', { step: 'precheck', sessions_get_pre_ms: timings.sessions_get_pre_ms });
    } catch (err) {
      timings.sessions_get_pre_ms = -1;
      timings.session_precheck_skipped = false;
      timings.session_precheck_skip_reason = '';
      emitPhase('worker_runflow_failed', { failed_phase: 'sessions.get', error_name: String(err?.name || 'Error'), error_message: safeErr(err) });
    }
  }

  const finalMessage = String(req.message || 'ping');
  const agentParams = { sessionKey, message: finalMessage, deliver: false, idempotencyKey: agentIdempotencyKey(req, sessionKey) };
  const openclawIdentity = req.openclaw_identity && typeof req.openclaw_identity === 'object'
    ? req.openclaw_identity
    : null;
  if (openclawIdentity) {
    const channel = String(openclawIdentity.channel || '').trim().toLowerCase();
    const to = String(openclawIdentity.to || '').trim();
    const groupId = String(openclawIdentity.group_id || '').trim();
    if (!channel || !to) throw phaseError('agent_submit', new Error('invalid_openclaw_identity'));
    agentParams.channel = channel;
    agentParams.to = to;
    if (groupId) agentParams.groupId = groupId;
    emitPhase('worker_openclaw_identity_attached', {
      channel,
      chat_type: String(openclawIdentity.chat_type || ''),
      source_channel: String(openclawIdentity.source_channel || ''),
      source_transport: String(openclawIdentity.source_transport || ''),
      has_source_account_id: Boolean(String(openclawIdentity.source_account_id || '').trim()),
      has_group_id: Boolean(groupId),
      has_sender_id: Boolean(String(openclawIdentity.sender_id || '').trim()),
    });
  }
  if (String(req.agent_id || '').trim()) {
    agentParams.agentId = String(req.agent_id || '').trim();
  }
  if (Array.isArray(req.tools_allow)) {
    const toolsAllow = [...new Set(req.tools_allow.map((name) => String(name || '').trim()).filter(Boolean))];
    const sessionAgentId = String(req.agent_id || '').trim();
    if (!toolsAllow.length) {
      throw phaseError('agent_submit', new Error('empty_tools_allow'));
    }
    if (!sessionAgentId) {
      throw phaseError('agent_submit', new Error('tools_allow_requires_agent_id'));
    }
    // Direct QQManagerAgent requests use the agent's configured plugin/tool
    // registry.  Do not create a subagent or patch inherited policy here:
    // that path is intentionally tool-less and was the catalog routing bug.
    emitPhase('worker_tools_allow_requested', {
      tools_allow: toolsAllow,
      owner: 'direct_agent_tool_registry',
      agent_id: sessionAgentId,
      session_key: sessionKey,
    });
  }
  try {
    const msg = String(req.message || '');
    const retiredMemoryPromptArtifacts = [
      '【记忆包】',
      '【单用户先前对话记录】',
      'short_term.user_recent_context:',
      'short_term.group_recent_context:',
      'short_term.group_topic_chain:',
      'mid_term.topic_memory:',
      'long_term.profile:',
    ];
    process.stderr.write(`${JSON.stringify({ event_type: 'qqma_transcript_user_turn_preview', payload: {
      memory_prompt_retired: true,
      has_retired_memory_prompt_artifacts: retiredMemoryPromptArtifacts.some((marker) => msg.includes(marker)),
      has_current_speaker_block: msg.includes('【当前发言人】'),
      has_user_profile_block: msg.includes('【用户画像】'),
      has_user_affinity_block: msg.includes('【用户好感度】'),
      has_current_user_message_block: msg.includes('【当前用户消息】'),
      memory_prompt_audit: req.memory_prompt_audit && typeof req.memory_prompt_audit === 'object' ? req.memory_prompt_audit : {},
      preview: msg.slice(0, 220),
    } })}\n`);
  } catch {}
  if (typeof req.extra_system_prompt === 'string' && req.extra_system_prompt.trim()) {
    agentParams.extraSystemPrompt = req.extra_system_prompt.trim();
    try {
      process.stderr.write(`${JSON.stringify({ event_type: 'qqma_extra_system_prompt_preview', payload: {
        chars: agentParams.extraSystemPrompt.length,
        has_sticker_contract: agentParams.extraSystemPrompt.includes('Sticker contract for QQMA'),
        has_sticker_catalog: agentParams.extraSystemPrompt.includes('Available stickers and meanings'),
        has_json_reply_example: agentParams.extraSystemPrompt.includes('[sticker:'),
      } })}\n`);
    } catch {}
  }
  if (Array.isArray(req.attachments) && req.attachments.length) {
    agentParams.attachments = req.attachments;
    try {
      process.stderr.write(`${JSON.stringify({ event_type: 'image_attachment_passed_to_openclaw', payload: { attachment_count: req.attachments.length, items: req.attachments.slice(0, 4).map((item) => ({ type: String(item?.type || ''), mime_type: String(item?.mimeType || ''), name: path.basename(String(item?.fileName || 'attachment')) })) } })}\n`);
    } catch {}
  }
  const agentSubmitStartedAt = Date.now();
  t0 = agentSubmitStartedAt;
  let agentResp;
  let submitReceiptRecovered = false;
  try {
    if (submitOnly) {
      emitPhase('worker_session_listener_subscribe_started', { session_key: sessionKey });
      await subscribeSessionMessages(
        caller,
        sessionKey,
        Number(gatewayClientState?.connectionGeneration || 0),
        Date.now() + timeoutMs + 5000,
      );
      emitPhase('worker_session_listener_subscribe_success', { session_key: sessionKey });
    }
    emitPhase(submitOnly ? 'worker_agent_submit_started' : 'worker_agent_sync_started');
    agentResp = await caller('agent', agentParams, !submitOnly, timeoutMs);
    timings.agent_submit_ms = Date.now() - t0;
    emitPhase(submitOnly ? 'worker_agent_submit_success' : 'worker_agent_sync_success', { agent_submit_ms: timings.agent_submit_ms });
  } catch (err) {
    if (!submitOnly || !isAmbiguousAgentSubmitError(err)) throw phaseError('agent_submit', err);
    // OpenClaw defines request.idempotencyKey as the run id and deduplicates
    // repeated submissions by that key.  A locally lost acceptance frame is
    // therefore recoverable without creating a zero-run observer: retain the
    // exact subscription and let the canonical run event or route deadline
    // settle the already identified run.
    submitReceiptRecovered = true;
    agentResp = { runId: agentParams.idempotencyKey, status: 'acceptance_uncertain' };
    timings.agent_submit_ms = Date.now() - t0;
    emitPhase('worker_agent_submit_receipt_uncertain', {
      agent_submit_ms: timings.agent_submit_ms,
      run_id: agentParams.idempotencyKey,
      error_name: String(err?.name || 'Error'),
      error_code: String(err?.code || ''),
    });
  }
  const runId = agentResp?.runId || agentResp?.result?.runId || agentResp?.payload?.runId || agentResp?.run_id || '';
  if (submitOnly && !runId) throw phaseError('agent_submit', new Error('missing_run_id'));
  const subscription = SESSION_EVENT_SUBSCRIPTIONS.get(sessionKey);
  if (subscription) subscription.pending_until_ms = Math.max(Number(subscription.pending_until_ms || 0), Date.now() + 5000);
  if (!submitOnly) {
    let reply = extractReply(agentResp);
    let latestAssistantTimestamp = Date.now();
    if (!reply) {
      try {
        emitPhase('worker_sync_session_fetch_started', { run_id: String(runId || '') });
        const sess = await fetchBoundedSessionHistory(caller, sessionKey, 12, 15000);
        sessionsGetUsed = true;
        const outputs = collectAssistantOutputs(sess, agentSubmitStartedAt - 1000, { activeRunIds: runId ? [runId] : [] });
        const selected = outputs.filter((item) => !runId || !item.run_id || item.run_id === String(runId)).pop() || outputs.pop();
        reply = selected ? String(selected.text || '').trim() : '';
        latestAssistantTimestamp = selected ? Number(selected.timestamp_ms || Date.now()) : latestAssistantTimestampInSession(sess, latestAssistantTimestamp);
        emitPhase('worker_sync_session_fetch_finished', { run_id: String(runId || ''), output_count: outputs.length, reply_chars: reply.length });
      } catch (err) {
        emitPhase('worker_sync_session_fetch_failed', { run_id: String(runId || ''), error_message: safeErr(err) });
      }
    }
    if (!reply) throw phaseError('agent_sync_reply', new Error('missing_sync_reply'));
    emitPhase('worker_sync_reply_success', { run_id: String(runId || ''), session_key: sessionKey, reply_chars: reply.length });
    return {
      reply,
      reply_raw: reply,
      replySuppressed: false,
      latestAssistantTimestamp,
      runId,
      sessionKey,
      eventStreamId: SESSION_EVENT_STREAM_ID,
      eventConnectionGeneration: Number(gatewayClientState?.connectionGeneration || 0),
      sessionVisible,
      sessionsGetUsed,
      agentWaitPayloadUsed: true,
      profile: { rpc_timings: timings },
    };
  }
  emitPhase('worker_submit_only_success', { run_id: String(runId || ''), session_key: sessionKey });
  return {
    reply: '',
    reply_raw: '',
    replySuppressed: true,
    latestAssistantTimestamp: Date.now(),
    runId,
    submitReceiptRecovered,
    sessionKey,
    eventStreamId: SESSION_EVENT_STREAM_ID,
    eventConnectionGeneration: Number(gatewayClientState?.connectionGeneration || 0),
    sessionVisible,
    sessionsGetUsed,
    agentWaitPayloadUsed: false,
    profile: { rpc_timings: timings },
  };

}


export function writeDebugArtifact(name, value) {
  try {
    const dir = '/home/leon/OpenClawWorkspaces/artifacts/openclaw_native_tool_debug';
    fs.mkdirSync(dir, { recursive: true });
    const stamp = new Date().toISOString().replace(/[:.]/g, '-');
    fs.writeFileSync(path.join(dir, `${stamp}-${process.pid}-${name}.json`), JSON.stringify(value, null, 2));
  } catch {}
}

async function main() {
  const started = Date.now();
  let req = {};
  try {
    req = JSON.parse((await readStdin()) || '{}');
    const request_id = req.request_id || `req-${Date.now()}`;
    const mode = 'in_process_persistent_gateway_client';
    const flow = await runFlow(callInternalGateway, req);
    process.stdout.write(JSON.stringify({
      request_id,
      ok: true,
      reply: flow.reply,
      reply_raw: flow.reply_raw,
      safety: 'ok',
      reason: '',
      backend_used: mode,
      elapsed_ms: Date.now() - started,
      reply_suppressed: !!flow.replySuppressed,
      session_key: flow.sessionKey,
      run_id: flow.runId,
      latest_assistant_timestamp: flow.latestAssistantTimestamp,
      session_visible: flow.sessionVisible,
      profile: flow.profile,
    }));
  } catch (err) {
    process.stdout.write(JSON.stringify({
      request_id: req.request_id || `req-${Date.now()}`,
      ok: false,
      error_type: err?.name || 'Error',
      error_message: safeErr(err),
      elapsed_ms: Date.now() - started,
    }));
    process.exitCode = 1;
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === __filename) {
  main();
}
