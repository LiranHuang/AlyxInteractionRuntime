#!/usr/bin/env node
import http from 'node:http';
import { createHash } from 'node:crypto';
import { callInternalGateway, collectAssistantOutputs, enqueueSessionOutputEvent, fetchBoundedSessionHistory, gatewayTransportStatus, mergeAssistantOutputs, releaseSessionEventSubscriptions, resetInternalGatewayClient, runFlow, safeErr, waitForSessionEvents } from './openclaw_gateway_worker.js';
import { airEnvironmentValue } from './air_environment.js';

const HOST = airEnvironmentValue('ALYX_WORKER_HOST', 'QQAGENT_WORKER_HOST', '127.0.0.1');
const PORT = Number(airEnvironmentValue('ALYX_WORKER_PORT', 'QQAGENT_WORKER_PORT', '18916'));
const DEFAULT_SESSION_KEY = airEnvironmentValue('ALYX_WORKER_SESSION_KEY', 'QQAGENT_WORKER_SESSION_KEY');
if (!/^agent:[a-z0-9][a-z0-9_-]{0,63}:main$/.test(DEFAULT_SESSION_KEY)) {
  throw new Error(`invalid worker session key: ${DEFAULT_SESSION_KEY}`);
}
const WORKER_SESSION_PREFIX = DEFAULT_SESSION_KEY.split(':').slice(0, 2).join(':') + ':';
const workerOwnsSession = (key) => String(key || '').trim().startsWith(WORKER_SESSION_PREFIX);
const rejectForeignSession = (res) => json(res, 400, { ok: false, error_type: 'InvalidSessionKey', error_message: 'session_key_outside_worker_agent' });

let gatewayClientReady = false;
let lastHealthError = '';
let lastSessionKey = DEFAULT_SESSION_KEY;
let warmupRetryTimer = null;
let lastRequestTraceId = '';
let lastRequestPhase = '';
let lastSuccessAt = 0;
let lastFailureAt = 0;
let lastFailurePhase = '';
const SOURCE_REPLY_EVENTS = [];
const SOURCE_REPLY_EVENT_IDS = new Set();
const MAX_SOURCE_REPLY_EVENTS = 500;

function nowIso() {
  return new Date().toISOString();
}

function logTrace(eventType, payload = {}) {
  try {
    console.log(JSON.stringify({ event_type: eventType, payload }));
  } catch {}
}

function classifyRequestType(body) {
  const text = String(body?.current_user_message || body?.message || '').trim();
  if (!text) return 'NORMAL';
  if (text.length <= 12 && /^(你好|hi|hello|在吗|在么|嗨)/i.test(text)) return 'HELLO';
  if (body?.task_type === 'chat_long') return 'LONG';
  if (/(查|搜|最新|下载|测试版|资格|开放|iOS)/i.test(text) || text.length > 60) return 'SEARCH';
  return 'NORMAL';
}

function latencyCategory(body) {
  const value = String(body?.latency_category || '').trim();
  return ['casual', 'memory', 'group', 'tool'].includes(value) ? value : 'casual';
}

function summarizePayload(body, raw = '') {
  const msg = String(body?.message || '').trim();
  const quoted = String(body?.quoted_context?.text || '').trim();
  const profile = String(body?.user_profile_context?.profile_summary || '').trim();
  const recent = Array.isArray(body?.conversation_context?.recent) ? body.conversation_context.recent.length : 0;
  const retiredMemoryPromptArtifacts = [
    '【记忆包】',
    '【单用户先前对话记录】',
    'short_term.user_recent_context:',
    'short_term.group_recent_context:',
    'short_term.group_topic_chain:',
    'mid_term.topic_memory:',
    'long_term.profile:',
  ];
  return {
    body_bytes: Buffer.byteLength(String(raw || ''), 'utf8'),
    payload_chars: String(raw || '').length,
    prompt_chars: msg.length,
    recent_count: recent,
    quoted_chars: quoted.length,
    profile_chars: profile.length,
    memory_prompt_retired: true,
    has_retired_memory_prompt_artifacts: retiredMemoryPromptArtifacts.some((marker) => msg.includes(marker)),
  };
}

function setPhase(traceId, phase) {
  lastRequestTraceId = traceId;
  lastRequestPhase = phase;
}

function markSuccess(traceId, phase) {
  lastRequestTraceId = traceId;
  lastRequestPhase = phase;
  lastSuccessAt = Date.now();
  if (!lastFailureAt || lastSuccessAt >= lastFailureAt) {
    lastHealthError = '';
    lastFailurePhase = '';
  }
}

function markFailure(traceId, phase, err) {
  lastRequestTraceId = traceId;
  lastRequestPhase = phase;
  lastFailureAt = Date.now();
  lastFailurePhase = phase;
  lastHealthError = safeErr(err);
}

function normalizeReply(value) {
  if (typeof value === 'string') return value.trim();
  if (value && typeof value === 'object' && typeof value.reply === 'string') return String(value.reply || '').trim();
  return String(value || '').trim();
}

function json(res, code, payload) {
  res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify(payload));
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let data = '';
    req.setEncoding('utf8');
    req.on('data', (chunk) => {
      data += chunk;
      if (data.length > 20 * 1024 * 1024) {
        reject(new Error('body_too_large'));
        req.destroy();
      }
    });
    req.on('end', () => resolve(data));
    req.on('error', reject);
  });
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function hashSourceReplyEvent(value) {
  return createHash('sha256').update(JSON.stringify(value)).digest('hex').slice(0, 24);
}

function normalizeTimestampMs(value) {
  const n = Number(value || 0);
  if (!Number.isFinite(n) || n <= 0) return Date.now();
  return n < 10_000_000_000 ? Math.floor(n * 1000) : Math.floor(n);
}

function normalizeSourceReplyEvent(body) {
  const sessionKey = String(body?.session_key || body?.sessionKey || '').trim();
  const text = String(body?.text || body?.message || body?.content || '').trim();
  if (!sessionKey || !text) return null;
  const timestampMs = normalizeTimestampMs(body?.timestamp_ms || body?.timestampMs || body?.timestamp);
  const runId = String(body?.run_id || body?.runId || '').trim();
  const toolCallId = String(body?.tool_call_id || body?.toolCallId || '').trim();
  const idempotencyKey = String(body?.idempotency_key || body?.idempotencyKey || '').trim();
  const isTerminalFinal = !!runId && !toolCallId && idempotencyKey === `final:${runId}`;
  const id = idempotencyKey
    ? `source-reply:${hashSourceReplyEvent({ sessionKey, idempotencyKey, text })}`
    : `source-reply:${hashSourceReplyEvent({ sessionKey, runId, toolCallId, text, timestampMs })}`;
  return {
    id,
    text,
    timestamp_ms: timestampMs,
    run_id: runId,
    tool_call_id: toolCallId,
    role: 'assistant',
    output_type: isTerminalFinal ? 'assistant_final' : 'assistant_interim',
    session_key: sessionKey,
  };
}

function pruneSourceReplyEvents() {
  while (SOURCE_REPLY_EVENTS.length > MAX_SOURCE_REPLY_EVENTS) {
    const removed = SOURCE_REPLY_EVENTS.shift();
    if (removed?.id) SOURCE_REPLY_EVENT_IDS.delete(removed.id);
  }
}

function addSourceReplyEvent(body) {
  const event = normalizeSourceReplyEvent(body);
  if (!event) return { ok: false, error_type: 'InvalidSourceReplyEvent', error_message: 'session_key_and_text_required' };
  if (SOURCE_REPLY_EVENT_IDS.has(event.id)) return { ok: true, duplicate: true, event };
  SOURCE_REPLY_EVENTS.push(event);
  SOURCE_REPLY_EVENT_IDS.add(event.id);
  enqueueSessionOutputEvent(event.session_key, event);
  pruneSourceReplyEvents();
  logTrace('source_reply_event_recorded', {
    session_key: event.session_key,
    run_id: event.run_id,
    output_id: event.id,
    timestamp_ms: event.timestamp_ms,
    text_chars: event.text.length,
  });
  return { ok: true, duplicate: false, event };
}

function sourceReplyEventsForSession(sessionKey, afterTimestampMs = 0, limit = 20) {
  const cutoff = Number(afterTimestampMs || 0);
  return SOURCE_REPLY_EVENTS
    .filter((event) => event.session_key === sessionKey && event.timestamp_ms > cutoff)
    .map(({ session_key, ...event }) => event)
    .sort((a, b) => (a.timestamp_ms - b.timestamp_ms) || String(a.id).localeCompare(String(b.id)))
    .slice(0, limit);
}

async function warmupGatewayClient() {
  try {
    console.log(JSON.stringify({ event_type: 'gateway_first_rpc_sent', payload: { method: 'sessions.get', session_key: DEFAULT_SESSION_KEY } }));
    await callInternalGateway('sessions.get', { key: DEFAULT_SESSION_KEY, limit: 1 }, false, 15000);
    gatewayClientReady = true;
    lastHealthError = '';
    lastSessionKey = DEFAULT_SESSION_KEY;
    if (warmupRetryTimer) {
      clearInterval(warmupRetryTimer);
      warmupRetryTimer = null;
    }
    console.log(JSON.stringify({ event_type: 'gateway_client_initialized', payload: { session_key: DEFAULT_SESSION_KEY } }));
  } catch (err) {
    gatewayClientReady = false;
    lastHealthError = safeErr(err);
    console.log(JSON.stringify({ event_type: 'gateway_first_rpc_failed', payload: { method: 'sessions.get', error: lastHealthError } }));
    console.log(JSON.stringify({ event_type: 'gateway_client_init_failed', payload: { error: lastHealthError } }));
    if (!warmupRetryTimer) {
      warmupRetryTimer = setInterval(() => {
        if (gatewayClientReady) return;
        warmupGatewayClient().catch(() => {});
      }, 10000);
      console.log(JSON.stringify({ event_type: 'gateway_client_retry_scheduled', payload: { interval_ms: 10000 } }));
    }
  }
}

async function resetGatewayClient(reason = 'manual_reset') {
  gatewayClientReady = false;
  console.log(JSON.stringify({ event_type: 'gateway_client_reset', payload: { session_key: lastSessionKey, reason } }));
  await resetInternalGatewayClient();
  await warmupGatewayClient();
  if (gatewayClientReady) {
    console.log(JSON.stringify({ event_type: 'gateway_client_reinitialized', payload: { session_key: lastSessionKey, reason } }));
  }
}

const server = http.createServer(async (req, res) => {
  const started = Date.now();
  try {
    if (req.method === 'GET' && req.url === '/health') {
      const gatewayTransport = gatewayTransportStatus();
      const workerReady = gatewayClientReady && gatewayTransport.ready;
      return json(res, workerReady ? 200 : 503, {
        status: workerReady ? 'ok' : 'degraded',
        service: 'openclaw-gateway-worker',
        gateway_client_ready: workerReady,
        session_key: lastSessionKey,
        last_error: lastHealthError,
        last_request_trace_id: lastRequestTraceId,
        last_request_phase: lastRequestPhase,
        last_success_at: lastSuccessAt ? nowIso() : '',
        last_failure_at: lastFailureAt ? nowIso() : '',
        last_failure_phase: lastFailurePhase,
        gateway_transport: gatewayTransport,
      });
    }
    if (req.method === 'POST' && req.url === '/health/reset') {
      const raw = await readBody(req);
      const body = raw ? JSON.parse(raw) : {};
      const reason = String(body.reason || 'transient_retry').slice(0, 120);
      await resetGatewayClient(reason);
      return json(res, 200, { ok: true, gateway_client_ready: gatewayClientReady, reason });
    }
    if (req.method === 'POST' && req.url === '/abort') {
      const raw = await readBody(req);
      const body = raw ? JSON.parse(raw) : {};
      const sessionKey = String(body.session_key || body.sessionKey || lastSessionKey || DEFAULT_SESSION_KEY).trim();
      const runId = String(body.run_id || body.runId || '').trim();
      if (!workerOwnsSession(sessionKey)) return rejectForeignSession(res);
      const result = await callInternalGateway('chat.abort', {
        sessionKey,
        ...(runId ? { runId } : {}),
      }, false, 15000);
      const runIds = Array.isArray(result?.runIds) ? result.runIds.map((value) => String(value || '')).filter(Boolean) : [];
      const aborted = result?.aborted === true || runIds.length > 0;
      logTrace('worker_session_abort_completed', { session_key: sessionKey, run_id: runId, aborted, run_ids: runIds });
      return json(res, 200, { ok: true, aborted, run_ids: runIds, session_key: sessionKey });
    }
    if (req.method === 'POST' && req.url === '/source-reply-event') {
      const raw = await readBody(req);
      const body = raw ? JSON.parse(raw) : {};
      const sessionKey = String(body.session_key || body.sessionKey || '').trim();
      if (sessionKey && !workerOwnsSession(sessionKey)) return rejectForeignSession(res);
      const result = addSourceReplyEvent(body);
      const event = result.event ? { ...result.event } : null;
      if (event) delete event.session_key;
      return json(res, result.ok ? 200 : 400, { ...result, event });
    }
    if (req.method === 'POST' && req.url === '/session-events/wait') {
      const raw = await readBody(req);
      const body = raw ? JSON.parse(raw) : {};
      const subscriptions = Array.isArray(body.subscriptions) ? body.subscriptions : [];
      if (subscriptions.some((item) => {
        const key = String(item?.session_key || item?.sessionKey || '').trim();
        return key && !workerOwnsSession(key);
      })) return rejectForeignSession(res);
      const result = await waitForSessionEvents(body);
      return json(res, 200, result);
    }
    if (req.method === 'POST' && req.url === '/session-events/release') {
      const raw = await readBody(req);
      const body = raw ? JSON.parse(raw) : {};
      if (Array.isArray(body.session_keys) && body.session_keys.some((key) => String(key || '').trim() && !workerOwnsSession(key))) return rejectForeignSession(res);
      const result = await releaseSessionEventSubscriptions(body);
      return json(res, 200, result);
    }
    if (req.method === 'POST' && req.url === '/session-outputs') {
      const raw = await readBody(req);
      const body = raw ? JSON.parse(raw) : {};
      if (body.reconcile_history !== true) {
        return json(res, 400, {
          ok: false,
          error_type: 'HistoryReconcileRequired',
          error_message: 'session_outputs_is_recovery_only',
        });
      }
      const sessionKey = String(body.session_key || DEFAULT_SESSION_KEY);
      if (!workerOwnsSession(sessionKey)) return rejectForeignSession(res);
      const afterTimestampMs = Number(body.after_timestamp_ms || 0);
      const historyDeltaCursor = String(body.history_delta_cursor || '').trim();
      const limit = Math.max(1, Math.min(50, Number(body.limit || 20)));
      const activeRunIds = Array.isArray(body.active_run_ids) ? body.active_run_ids.map((value) => String(value || '').trim()).filter(Boolean).slice(0, 20) : [];
      const activeRunContexts = Array.isArray(body.active_run_contexts) ? body.active_run_contexts.slice(0, 20) : [];
      const traceId = String(body.trace_id || activeRunContexts[0]?.trace_id || '').trim().slice(0, 120);
      const gatewayStarted = Date.now();
      logTrace('worker_session_outputs_gateway_started', { trace_id: traceId, session_key: sessionKey, active_run_ids: activeRunIds });
      const sess = await fetchBoundedSessionHistory(callInternalGateway, sessionKey, limit, 15000, historyDeltaCursor);
      const gatewayRpcMs = Date.now() - gatewayStarted;
      if (sess.kind === 'reset') {
        logTrace('worker_session_outputs_gateway_reset', { trace_id: traceId, session_key: sessionKey, gateway_rpc_ms: gatewayRpcMs });
        return json(res, 200, {
          ok: true,
          session_key: sessionKey,
          trace_id: traceId,
          gateway_rpc_ms: gatewayRpcMs,
          history_kind: 'reset',
          history_delta_cursor: '',
          outputs: [],
        });
      }
      const transcriptOutputs = collectAssistantOutputs(sess, afterTimestampMs, { activeRunIds, activeRunContexts });
      const sourceReplyHistory = sourceReplyEventsForSession(sessionKey, 0, MAX_SOURCE_REPLY_EVENTS);
      const eventOutputs = sourceReplyHistory
        .filter((event) => Number(event.timestamp_ms || 0) > afterTimestampMs)
        .slice(0, limit);
      const outputs = mergeAssistantOutputs(eventOutputs, transcriptOutputs, limit, { knownSourceReplies: sourceReplyHistory });
      logTrace('worker_session_outputs_gateway_finished', { trace_id: traceId, session_key: sessionKey, gateway_rpc_ms: gatewayRpcMs, output_count: outputs.length });
      return json(res, 200, {
        ok: true,
        session_key: sessionKey,
        trace_id: traceId,
        gateway_rpc_ms: gatewayRpcMs,
        history_kind: String(sess.kind || ''),
        history_delta_cursor: String(sess.deltaCursor || ''),
        outputs,
      });
    }
    if (req.method === 'POST' && req.url === '/generate') {
      const inboundTraceId = String(req.headers['x-qqagent-trace-id'] || '').trim().slice(0, 120);
      const traceId = inboundTraceId || `trace-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      setPhase(traceId, 'worker_request_received');
      logTrace('worker_request_received', { trace_id: traceId, phase: 'worker_request_received', elapsed_ms: 0 });
      const raw = await readBody(req);
      setPhase(traceId, 'worker_body_read_success');
      logTrace('worker_body_read_success', { trace_id: traceId, phase: 'worker_body_read_success', elapsed_ms: Date.now() - started, body_bytes: Buffer.byteLength(String(raw || ''), 'utf8') });
      const body = raw ? JSON.parse(raw) : {};
      if (!workerOwnsSession(body.session_key || DEFAULT_SESSION_KEY)) return rejectForeignSession(res);
      body.trace_id = body.trace_id || traceId;
      const requestType = classifyRequestType(body);
      const requestCategory = latencyCategory(body);
      const summary = summarizePayload(body, raw);
      setPhase(traceId, 'worker_payload_parsed');
      logTrace('worker_payload_parsed', { trace_id: traceId, request_type: requestType, latency_category: requestCategory, phase: 'worker_payload_parsed', elapsed_ms: Date.now() - started });
      logTrace('worker_payload_size_summary', { trace_id: traceId, request_type: requestType, latency_category: requestCategory, phase: 'worker_payload_size_summary', elapsed_ms: Date.now() - started, ...summary });
      try {
        logTrace('worker_payload_user_context_received', {
          trace_id: traceId,
          has_current_speaker: !!(body.current_speaker && body.current_speaker.user_id),
          has_user_profile_context: !!(body.user_profile_context && body.user_profile_context.user_id),
          has_quoted_context: !!(body.quoted_context && (body.quoted_context.present || body.quoted_context.text)),
          current_user_message_chars: String(body.current_user_message || '').length,
        });
      } catch {}
      lastSessionKey = String(body.session_key || lastSessionKey || DEFAULT_SESSION_KEY);
      setPhase(traceId, 'worker_runflow_started');
      logTrace('worker_runflow_started', { trace_id: traceId, request_type: requestType, phase: 'worker_runflow_started', elapsed_ms: Date.now() - started });
      try {
        const flow = await runFlow(callInternalGateway, body || {});
        gatewayClientReady = true;
        markSuccess(traceId, 'worker_runflow_success');
        logTrace('worker_runflow_success', { trace_id: traceId, request_type: requestType, phase: 'worker_runflow_success', elapsed_ms: Date.now() - started });
        const responsePayload = {
          request_id: body.request_id || `req-${Date.now()}`,
          ok: true,
          reply: normalizeReply(flow.reply),
          reply_raw: flow.reply_raw,
          reply_suppressed: !!flow.replySuppressed,
          safety: 'ok',
          reason: '',
          backend_used: 'persistent_worker_server',
          elapsed_ms: Date.now() - started,
          session_key: flow.sessionKey,
          run_id: flow.runId,
          submit_receipt_recovered: !!flow.submitReceiptRecovered,
          event_stream_id: flow.eventStreamId,
          event_connection_generation: flow.eventConnectionGeneration,
          latest_assistant_timestamp: flow.latestAssistantTimestamp,
          session_visible: flow.sessionVisible,
          profile: flow.profile,
          rpc_timings: (flow.profile && flow.profile.rpc_timings) || {},
          manager_tools: (flow.profile && flow.profile.manager_tools) || {},
          trace_id: traceId,
        };
        logTrace('worker_generate_response_sent', { trace_id: traceId, request_type: requestType, phase: 'worker_generate_response_sent', elapsed_ms: Date.now() - started, ok: true });
        return json(res, 200, responsePayload);
      } catch (err) {
        markFailure(traceId, String(err?.phase || 'worker_runflow_failed'), err);
        logTrace('worker_runflow_failed', {
          trace_id: traceId,
          request_type: requestType,
          phase: 'worker_runflow_failed',
          failed_phase: String(err?.phase || 'unknown'),
          elapsed_ms: Date.now() - started,
          error_name: String(err?.name || 'Error'),
          error_message: safeErr(err),
          stack_preview: String(err?.stack || '').slice(0, 400),
        });
        gatewayClientReady = gatewayClientReady && gatewayTransportStatus().ready;
        const errorType = String(err?.code || err?.name || 'Error');
        const noAssistantReply = errorType === 'no_assistant_reply' || safeErr(err) === 'no_assistant_reply';
        logTrace('worker_generate_response_sent', { trace_id: traceId, request_type: requestType, phase: 'worker_generate_response_sent', elapsed_ms: Date.now() - started, ok: false, fallback: false, reply_suppressed: noAssistantReply });
        return json(res, 200, {
          request_id: body.request_id || `req-${Date.now()}`,
          ok: false,
          reply: '',
          reply_suppressed: true,
          error_type: errorType,
          error_message: safeErr(err),
          elapsed_ms: Date.now() - started,
          trace_id: traceId,
          failed_phase: String(err?.phase || 'unknown'),
          session_key: String(err?.sessionKey || body.session_key || lastSessionKey || DEFAULT_SESSION_KEY),
          run_id: String(err?.runId || ''),
          latest_assistant_timestamp: Number(err?.latestAssistantTimestamp || 0),
          rpc_timings: err?.timings || {},
        });
      }
    }
    return json(res, 404, { ok: false, error_type: 'NotFound', error_message: 'not_found' });
  } catch (err) {
    markFailure(lastRequestTraceId || '', String(err?.phase || 'server_outer'), err);
    return json(res, 200, {
      ok: false,
      reply: '',
      reply_suppressed: true,
      error_type: String(err?.code || err?.name || 'Error'),
      error_message: safeErr(err),
      elapsed_ms: Date.now() - started,
      trace_id: lastRequestTraceId || '',
      failed_phase: String(err?.phase || 'server_outer'),
      session_key: lastSessionKey || DEFAULT_SESSION_KEY,
    });
  }
});

server.listen(PORT, HOST, async () => {
  console.log(JSON.stringify({ event_type: 'worker_server_started', payload: { host: HOST, port: PORT } }));
  await warmupGatewayClient();
});
