#!/usr/bin/env node
import http from 'node:http';
import { callInternalGateway, extractCleanReply, extractReply, replyLooksNonFinal, runFlow, safeErr } from './openclaw_gateway_worker.js';

const HOST = process.env.QQAGENT_WORKER_HOST || '127.0.0.1';
const PORT = Number(process.env.QQAGENT_WORKER_PORT || 18916);
const DEFAULT_SESSION_KEY = process.env.QQAGENT_WORKER_SESSION_KEY || 'agent:qqmanageragent:main';

let gatewayClientReady = false;
let lastHealthError = '';
let lastSessionKey = DEFAULT_SESSION_KEY;
let warmupRetryTimer = null;
let lastRequestTraceId = '';
let lastRequestPhase = '';
let lastSuccessAt = 0;
let lastFailureAt = 0;
let lastFailurePhase = '';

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

function summarizePayload(body, raw = '') {
  const msg = String(body?.message || '').trim();
  const quoted = String(body?.quoted_context?.text || '').trim();
  const profile = String(body?.user_profile_context?.profile_summary || '').trim();
  const recent = Array.isArray(body?.conversation_context?.recent) ? body.conversation_context.recent.length : 0;
  return {
    body_bytes: Buffer.byteLength(String(raw || ''), 'utf8'),
    payload_chars: String(raw || '').length,
    prompt_chars: msg.length,
    recent_count: recent,
    quoted_chars: quoted.length,
    profile_chars: profile.length,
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

function normalizeEventTimestamp(value) {
  const n = Number(value || 0);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return n < 10_000_000_000 ? n * 1000 : n;
}

function roleLooksAssistant(value) {
  return ['assistant', 'agent', 'model'].includes(String(value || '').toLowerCase());
}

function typeLooksAssistant(value) {
  return ['assistant', 'message_output', 'final'].includes(String(value || '').toLowerCase());
}

function sessionAfterTimestamp(sess, minTimestamp) {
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

async function pollFinalReply(body) {
  const sessionKey = String(body?.session_key || DEFAULT_SESSION_KEY);
  const timeoutSeconds = Math.max(1, Math.min(900, Number(body?.timeout_seconds || 240)));
  const intervalMs = Math.max(500, Math.min(10000, Number(body?.poll_interval_ms || 2500)));
  const minTimestamp = Number(body?.min_assistant_timestamp || 0);
  const deadline = Date.now() + timeoutSeconds * 1000;
  let attempts = 0;
  let latestSession = null;
  while (Date.now() < deadline) {
    attempts += 1;
    const sess = await callInternalGateway('sessions.get', { key: sessionKey, limit: 8 }, false, 15000);
    latestSession = sess;
    const scoped = sessionAfterTimestamp(sess, minTimestamp);
    const rawReply = extractReply(scoped);
    if (rawReply && !replyLooksNonFinal(rawReply)) {
      return { ok: true, reply: extractCleanReply(rawReply), reply_raw: rawReply, session_key: sessionKey, attempts };
    }
    await sleep(Math.min(intervalMs, Math.max(1, deadline - Date.now())));
  }
  return { ok: false, reply: '', reply_suppressed: true, error_type: 'no_assistant_reply', error_message: 'no_assistant_reply', session_key: sessionKey, attempts, session_visible: !!latestSession };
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
  await warmupGatewayClient();
  if (gatewayClientReady) {
    console.log(JSON.stringify({ event_type: 'gateway_client_reinitialized', payload: { session_key: lastSessionKey, reason } }));
  }
}

const server = http.createServer(async (req, res) => {
  const started = Date.now();
  try {
    if (req.method === 'GET' && req.url === '/health') {
      return json(res, 200, {
        status: 'ok',
        service: 'openclaw-gateway-worker',
        gateway_client_ready: gatewayClientReady,
        session_key: lastSessionKey,
        last_error: lastHealthError,
        last_request_trace_id: lastRequestTraceId,
        last_request_phase: lastRequestPhase,
        last_success_at: lastSuccessAt ? nowIso() : '',
        last_failure_at: lastFailureAt ? nowIso() : '',
        last_failure_phase: lastFailurePhase,
      });
    }
    if (req.method === 'POST' && req.url === '/health/reset') {
      const raw = await readBody(req);
      const body = raw ? JSON.parse(raw) : {};
      const reason = String(body.reason || 'transient_retry').slice(0, 120);
      await resetGatewayClient(reason);
      return json(res, 200, { ok: true, gateway_client_ready: gatewayClientReady, reason });
    }
    if (req.method === 'POST' && req.url === '/poll-final') {
      const raw = await readBody(req);
      const body = raw ? JSON.parse(raw) : {};
      const payload = await pollFinalReply(body);
      return json(res, 200, payload);
    }
    if (req.method === 'POST' && req.url === '/generate') {
      const traceId = `trace-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      setPhase(traceId, 'worker_request_received');
      logTrace('worker_request_received', { trace_id: traceId, phase: 'worker_request_received', elapsed_ms: 0 });
      const raw = await readBody(req);
      setPhase(traceId, 'worker_body_read_success');
      logTrace('worker_body_read_success', { trace_id: traceId, phase: 'worker_body_read_success', elapsed_ms: Date.now() - started, body_bytes: Buffer.byteLength(String(raw || ''), 'utf8') });
      const body = raw ? JSON.parse(raw) : {};
      body.trace_id = body.trace_id || traceId;
      const requestType = classifyRequestType(body);
      const summary = summarizePayload(body, raw);
      setPhase(traceId, 'worker_payload_parsed');
      logTrace('worker_payload_parsed', { trace_id: traceId, request_type: requestType, phase: 'worker_payload_parsed', elapsed_ms: Date.now() - started });
      logTrace('worker_payload_size_summary', { trace_id: traceId, request_type: requestType, phase: 'worker_payload_size_summary', elapsed_ms: Date.now() - started, ...summary });
      if (body.long_hard_compact_applied) {
        logTrace('worker_compact_mode_detected', { trace_id: traceId, request_type: requestType, phase: 'worker_compact_mode_detected', elapsed_ms: Date.now() - started, before_chars: Number(body.long_hard_compact_before_chars || 0), after_chars: Number(body.long_hard_compact_after_chars || 0) });
      }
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
          safety: 'ok',
          reason: '',
          backend_used: 'persistent_worker_server',
          elapsed_ms: Date.now() - started,
          reply_kind: flow.replyKind,
          deferred_relay: flow.deferredRelay,
          session_key: flow.sessionKey,
          run_id: flow.runId,
          latest_assistant_timestamp: flow.latestAssistantTimestamp,
          session_visible: flow.sessionVisible,
          agent_wait_payload_used: flow.agentWaitPayloadUsed,
          sessions_get_used: flow.sessionsGetUsed,
          sessions_get_fallback_used: flow.sessionsGetUsed,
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
        const resetLike = /ECONNRESET|ConnectionResetError|1006|socket hang up/i.test(`${err?.name || ''} ${safeErr(err)}`);
        if (resetLike) {
          logTrace('gateway_reset_detected', { trace_id: traceId, request_type: requestType, phase: String(err?.phase || 'unknown'), elapsed_ms: Date.now() - started, error_message: safeErr(err) });
          try {
            await resetGatewayClient('runflow_failure_retry');
          } catch {}
        }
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
