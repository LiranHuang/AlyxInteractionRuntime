#!/usr/bin/env node
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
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
    if (inner && typeof inner.reply === 'string' && !looksUserEcho(inner.reply)) {
      // Preserve the full JSON envelope when it carries metadata such as
      // affinity. The Python backend unwraps reply text separately, but needs
      // the raw envelope to apply profile-side affinity deltas.
      if (inner.affinity && typeof inner.affinity === 'object') return value;
      return inner.reply;
    }
    if (!looksUserEcho(value)) return value;
    return '';
  }
  if (!value || typeof value !== 'object') return '';
  if (typeof value.reply === 'string' && !looksUserEcho(value.reply)) return value.reply;
  if (value.result && typeof value.result.reply === 'string' && !looksUserEcho(value.result.reply)) return value.result.reply;
  if (typeof value.text === 'string' && !looksUserEcho(value.text)) return value.text;
  return '';
}

function extractCleanReply(value, maxDepth = 5) {
  let current = value;
  let depth = 0;
  while (depth < maxDepth) {
    if (current && typeof current === 'object' && !Array.isArray(current)) {
      current = current.reply ?? current.text ?? current.result ?? current;
      depth += 1;
      continue;
    }
    if (typeof current === 'string') {
      const s = current.trim();
      if (!s) return '';
      if (s.startsWith('{') || s.startsWith('[')) {
        const parsed = parseJson(s);
        if (parsed && typeof parsed === 'object') {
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
  if (fallback.startsWith('{') && (fallback.includes('"reply"') || fallback.includes('"safety"') || fallback.includes('"reason"'))) {
    return '我这边生成回复格式异常喵，请稍后再试。';
  }
  return fallback;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function extractReply(obj) {
  if (!obj) return '';
  const direct = extractAssistantTextFromValue(obj);
  if (direct) return direct;

  const payloads = Array.isArray(obj.payloads) ? obj.payloads : [];
  for (let i = payloads.length - 1; i >= 0; i--) {
    const payload = payloads[i];
    const authorOk = roleLooksAssistant(payload?.role) || roleLooksAssistant(payload?.author) || roleLooksAssistant(payload?.sender) || typeLooksAssistant(payload?.type);
    if (!authorOk) continue;
    const text = extractAssistantTextFromValue(payload);
    if (text) return text;
  }

  if (Array.isArray(obj.messages)) {
    for (let i = obj.messages.length - 1; i >= 0; i--) {
      const msg = obj.messages[i];
      const role = String(msg?.role || msg?.author || msg?.sender || msg?.type || '').toLowerCase();
      const isUser = role === 'user';
      const authorOk = roleLooksAssistant(msg?.role) || roleLooksAssistant(msg?.author) || roleLooksAssistant(msg?.sender) || typeLooksAssistant(msg?.type);
      if (!authorOk && !isUser) continue;
      if (authorOk) {
        const directMsg = extractAssistantTextFromValue(msg);
        if (directMsg) return directMsg;
        const content = Array.isArray(msg?.content) ? msg.content : [];
        for (let j = content.length - 1; j >= 0; j--) {
          const item = content[j];
          const text = extractAssistantTextFromValue(item?.text ?? item);
          if (text) return text;
        }
      }
    }
  }
  return '';
}


function messageTimestampMs(msg) {
  const raw = msg?.timestamp ?? msg?.createdAt ?? msg?.created_at ?? msg?.time ?? msg?.ts;
  if (typeof raw === 'number' && Number.isFinite(raw)) return raw < 1e12 ? raw * 1000 : raw;
  if (typeof raw === 'string' && raw.trim()) {
    const n = Number(raw);
    if (Number.isFinite(n)) return n < 1e12 ? n * 1000 : n;
    const parsed = Date.parse(raw);
    if (Number.isFinite(parsed)) return parsed;
  }
  return 0;
}

function messageRole(msg) {
  return String(msg?.role || msg?.author || msg?.sender || msg?.type || '').toLowerCase();
}

function messageLooksUser(msg) {
  return messageRole(msg) === 'user';
}

function messageLooksAssistant(msg) {
  return roleLooksAssistant(msg?.role) || roleLooksAssistant(msg?.author) || roleLooksAssistant(msg?.sender) || typeLooksAssistant(msg?.type) || roleLooksAssistant(messageRole(msg)) || typeLooksAssistant(messageRole(msg));
}

function messageContentText(msg) {
  const parts = [];
  const direct = extractAssistantTextFromValue(msg);
  if (direct) parts.push(direct);
  const content = Array.isArray(msg?.content) ? msg.content : [];
  for (const item of content) {
    const text = extractAssistantTextFromValue(item?.text ?? item);
    if (text) parts.push(text);
  }
  return parts.join('\n').trim();
}

function messageMatchesCurrentRequest(msg, opts = {}) {
  if (!messageLooksUser(msg)) return false;
  const body = messageContentText(msg);
  const current = String(opts.currentUserMessage || '').trim();
  const speaker = opts.currentSpeaker && typeof opts.currentSpeaker === 'object' ? opts.currentSpeaker : {};
  const uid = String(speaker.user_id || '').trim();
  const gid = String(speaker.group_id || '').trim();
  if (current && !body.includes(current)) return false;
  if (uid && !body.includes(`user_id: ${uid}`)) return false;
  if (gid && !body.includes(`group_id: ${gid}`)) return false;
  return !!(current || uid || gid);
}

function uniqueTexts(texts) {
  const out = [];
  const seen = new Set();
  for (const text of texts) {
    const cleaned = String(text || '').trim();
    if (!cleaned || looksUserEcho(cleaned)) continue;
    const key = cleaned.replace(/\s+/g, ' ').slice(0, 500);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(cleaned);
  }
  return out;
}

function extractReplyBundle(obj, opts = {}) {
  if (!obj) return '';
  const messages = Array.isArray(obj.messages) ? [...obj.messages] : [];
  if (messages.length) {
    const withTs = messages.filter((m) => messageTimestampMs(m) > 0).length;
    if (withTs >= Math.max(2, Math.floor(messages.length / 2))) {
      messages.sort((a, b) => messageTimestampMs(a) - messageTimestampMs(b));
    }

    let startIndex = -1;
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messageMatchesCurrentRequest(messages[i], opts)) {
        startIndex = i;
        break;
      }
    }
    if (startIndex < 0 && opts.sinceTimestampMs) {
      const since = Number(opts.sinceTimestampMs) - 1500;
      for (let i = messages.length - 1; i >= 0; i--) {
        const ts = messageTimestampMs(messages[i]);
        if (messageLooksUser(messages[i]) && ts && ts >= since) {
          startIndex = i;
          break;
        }
      }
    }
    if (startIndex < 0) {
      for (let i = messages.length - 1; i >= 0; i--) {
        if (messageLooksUser(messages[i])) {
          startIndex = i;
          break;
        }
      }
    }

    const texts = [];
    const since = opts.sinceTimestampMs ? Number(opts.sinceTimestampMs) - 1500 : 0;
    const until = opts.untilTimestampMs ? Number(opts.untilTimestampMs) + 2500 : 0;
    for (let i = Math.max(0, startIndex + 1); i < messages.length; i++) {
      const msg = messages[i];
      if (i > startIndex + 1 && messageLooksUser(msg)) break;
      if (!messageLooksAssistant(msg)) continue;
      const ts = messageTimestampMs(msg);
      if (since && ts && ts < since) continue;
      if (until && ts && ts > until) continue;
      const text = messageContentText(msg);
      if (text) texts.push(text);
    }
    const uniqRaw = uniqueTexts(texts);
    const uniqClean = uniqRaw.map((text) => extractCleanReply(text));
    if (uniqClean.length > 1) return uniqClean.join('\n\n');
    if (uniqRaw.length === 1) return uniqRaw[0];
  }

  const payloads = Array.isArray(obj.payloads) ? obj.payloads : [];
  if (payloads.length) {
    const texts = [];
    for (const payload of payloads) {
      const authorOk = roleLooksAssistant(payload?.role) || roleLooksAssistant(payload?.author) || roleLooksAssistant(payload?.sender) || typeLooksAssistant(payload?.type);
      if (!authorOk) continue;
      const text = extractAssistantTextFromValue(payload);
      if (text) texts.push(text);
    }
    const uniqRaw = uniqueTexts(texts);
    const uniqClean = uniqRaw.map((text) => extractCleanReply(text));
    if (uniqClean.length > 1) return uniqClean.join('\n\n');
    if (uniqRaw.length === 1) return uniqRaw[0];
  }

  return extractReply(obj);
}

const OPENCLAW_BIN = '/home/leon/.npm-global/bin/openclaw';

export async function runWrapperGatewayCall(method, params, expectFinal, timeoutMs) {
  return new Promise((resolve, reject) => {
    const args = ['gateway', 'call', '--json', '--timeout', String(timeoutMs)];
    if (expectFinal) args.push('--expect-final');
    args.push(method, '--params', JSON.stringify(params || {}));
    const p = spawn(OPENCLAW_BIN, args, { stdio: ['ignore', 'pipe', 'pipe'] });
    let out = '';
    let err = '';
    const t = setTimeout(() => {
      p.kill('SIGKILL');
      reject(new Error('timeout'));
    }, timeoutMs + 5000);
    p.stdout.on('data', (d) => (out += d.toString()));
    p.stderr.on('data', (d) => (err += d.toString()));
    p.on('error', (e) => { clearTimeout(t); reject(e); });
    p.on('close', (code) => {
      clearTimeout(t);
      if (code !== 0) reject(new Error(safeErr(err || out)));
      else resolve(parseJson(out));
    });
  });
}

let callGatewayPromise = null;

async function loadCallGateway() {
  if (!callGatewayPromise) {
    callGatewayPromise = (async () => {
      const distDir = '/home/leon/.npm-global/lib/node_modules/openclaw/dist';
      const candidates = fs.readdirSync(distDir)
        .filter((name) => /^call-.*\.js$/.test(name))
        .sort()
        .map((name) => path.join(distDir, name));
      for (const candidate of candidates) {
        const mod = await import(candidate);
        if (typeof mod.callGateway === 'function') return mod.callGateway;
        if (typeof mod.r === 'function') return mod.r;
      }
      throw new Error('openclaw_call_gateway_module_not_found');
    })();
  }
  return await callGatewayPromise;
}

export async function callInternalGateway(method, params, expectFinal, timeoutMs) {
  const callGateway = await loadCallGateway();
  return await callGateway({ method, params: params || {}, expectFinal: !!expectFinal, timeoutMs, clientName: 'cli', clientDisplayName: 'qqagent-persistent-worker', mode: 'cli' });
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

function extractManagerToolObservation(obj) {
  const observation = {
    memory_search_called: null,
    memory_get_called: null,
    memory_hit: null,
    knowledge_base_search_called: null,
    knowledge_base_read_called: null,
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
  const seenSources = new Set();
  let memoryHitCandidate = false;

  function addTool(name, called = true) {
    const tool = String(name || '').trim();
    if (!tool) return;
    if (!seenTools.has(tool)) {
      seenTools.add(tool);
      observation.tool_names.push(tool);
    }
    const low = tool.toLowerCase();
    if (called) {
      if (low === 'memory_search') observation.memory_search_called = true;
      if (low === 'memory_get') observation.memory_get_called = true;
      if (low === 'knowledge_base_search') observation.knowledge_base_search_called = true;
      if (low === 'knowledge_base_read') observation.knowledge_base_read_called = true;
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
      observation.system_tools_visible = systemEntries.some((entry) => {
        const name = String(entry?.name || '').trim();
        if (name) addTool(name, false);
        return name === 'knowledge_base_search' || name === 'knowledge_base_read';
      });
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
      if (/knowledge_base_search/i.test(s)) observation.knowledge_base_search_called = true;
      if (/knowledge_base_read/i.test(s)) observation.knowledge_base_read_called = true;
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
      if (/(memory_search|memory_get|knowledge_base_search|knowledge_base_read|tool_call|tool_result|web_search|web_fetch)/.test(low)) addTool(toolName, true);
      if (low.includes('executiontrace') || low.includes('tool_call') || low.includes('tool_result')) observation.execution_trace_present = true;
      addToolArgs(toolName, node.arguments || node.args || node.input || node.params);
    }
    if (typeof toolName === 'string') {
      const low = toolName.toLowerCase();
      if (/(memory_search|memory_get|knowledge_base_search|knowledge_base_read|tool_call|tool_result|web_search|web_fetch)/.test(low)) addTool(toolName, true);
      if (low.includes('executiontrace') || low.includes('tool_call') || low.includes('tool_result')) observation.execution_trace_present = true;
    }

    for (const [key, value] of Object.entries(node)) {
      const lowerKey = String(key || '').toLowerCase();
      if (lowerKey.includes('executiontrace') || lowerKey.includes('execution_trace')) observation.execution_trace_present = true;
      if (lowerKey.includes('memory_search')) observation.memory_search_called = true;
      if (lowerKey.includes('memory_get')) observation.memory_get_called = true;
      if (lowerKey.includes('knowledge_base_search')) observation.knowledge_base_search_called = true;
      if (lowerKey.includes('knowledge_base_read')) observation.knowledge_base_read_called = true;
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
  if (!observation.tool_call_count) observation.tool_call_count = observation.tool_names.filter((name) => ['memory_search', 'memory_get', 'knowledge_base_search', 'knowledge_base_read'].includes(String(name || '').toLowerCase())).length;
  if (observation.memory_search_called === null) observation.memory_search_called = false;
  if (observation.memory_get_called === null) observation.memory_get_called = false;
  if (observation.knowledge_base_search_called === null) observation.knowledge_base_search_called = false;
  if (observation.knowledge_base_read_called === null) observation.knowledge_base_read_called = false;
  if (observation.memory_hit === null) {
    observation.memory_hit = observation.knowledge_sources.length > 0 || memoryHitCandidate ? true : (observation.memory_search_called ? false : null);
  }
  if (observation.knowledge_hit === null) {
    observation.knowledge_hit = observation.knowledge_sources.length > 0 || memoryHitCandidate ? true : (observation.knowledge_base_search_called ? false : null);
  }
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

export async function runFlow(caller, req) {
  const started = Date.now();
  const timeoutMs = Number(req.timeout_seconds || 45) * 1000;
  const sessionKey = req.session_key || 'agent:qqmanageragent:main';
  const timings = {};
  const traceId = String(req.trace_id || `trace-${Date.now()}`);
  const requestText = String(req.message || req.current_user_message || '');
  const requestType = req.task_type === 'chat_long' ? 'LONG' : (/^(你好|hi|hello|在吗|在么|嗨)/i.test(requestText.trim()) && requestText.trim().length <= 12 ? 'HELLO' : (/(查|搜|最新|下载|测试版|资格|开放|iOS)/i.test(requestText) || requestText.length > 60 ? 'SEARCH' : 'NORMAL'));
  const shortRequest = requestType === 'HELLO' || (requestType === 'NORMAL' && requestText.trim().length <= 24);
  const emitPhase = (phase, extra = {}) => {
    try {
      process.stderr.write(`${JSON.stringify({ event_type: phase, payload: { trace_id: traceId, request_type: requestType, phase, elapsed_ms: Date.now() - started, ...extra } })}\n`);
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
  const ttlSeconds = Math.max(0, Number(req.session_precheck_ttl_seconds || 0));
  const skipPrecheckIfRecent = !!req.skip_session_precheck_if_recent;
  const lastPrecheckAt = Number(RECENT_SESSION_PRECHECK.get(sessionKey) || 0);
  const now = Date.now();
  const ttlActive = skipPrecheckIfRecent && ttlSeconds > 0 && lastPrecheckAt > 0 && (now - lastPrecheckAt) < ttlSeconds * 1000;
  if (ttlActive) {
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

  const requestedModelRefRaw = String(req.model || '').trim();
  const isUserMemoryDreaming = String(req.task_type || '') === 'user_memory_dreaming';
  const defaultUserMemoryDreamingModel = String(process.env.QQMA_USER_MEMORY_DREAMING_MODEL || 'openai-codex/gpt-5.4-mini').trim();
  const defaultUserMemoryDreamingTail = defaultUserMemoryDreamingModel.split('/').pop().toLowerCase();
  const safeUserMemoryDreamingModel = defaultUserMemoryDreamingTail.endsWith('-mini') ? defaultUserMemoryDreamingModel : 'openai-codex/gpt-5.4-mini';
  const requestedTail = requestedModelRefRaw.split('/').pop().toLowerCase();
  const modelRefRaw = isUserMemoryDreaming
    ? (requestedTail.endsWith('-mini') ? requestedModelRefRaw : safeUserMemoryDreamingModel)
    : requestedModelRefRaw;
  if (isUserMemoryDreaming && modelRefRaw !== requestedModelRefRaw) {
    emitPhase('user_memory_dreaming_model_forced_mini', { requested_model: requestedModelRefRaw, model: modelRefRaw });
  }
  const hasExplicitModelOverride = modelRefRaw.length > 0;
  const modelRef = hasExplicitModelOverride ? modelRefRaw : '';
  const slash = modelRef.indexOf('/');
  const provider = slash > 0 ? modelRef.slice(0, slash) : '';
  const model = slash > 0 ? modelRef.slice(slash + 1) : modelRef;
  let finalMessage = String(req.message || 'ping');
  if (finalMessage.length > 6000) {
    finalMessage = finalMessage.slice(0, 4500) + '\n\n[已自动压缩，仅保留当前问题核心内容]';
    emitPhase('worker_final_prompt_compacted', { final_message_chars: finalMessage.length });
  }
  const agentParams = { sessionKey, message: finalMessage, deliver: false, idempotencyKey: `qqagent-${Date.now()}` };
  try {
    const msg = String(req.message || '');
    process.stderr.write(`${JSON.stringify({ event_type: 'qqma_transcript_user_turn_preview', payload: {
      has_current_speaker_block: msg.includes('【当前发言人】'),
      has_profile_context_block: msg.includes('【用户画像上下文】'),
      has_persona_context_block: msg.includes('【Alyx人设/口癖上下文】'),
      has_current_user_message_block: msg.includes('【当前用户消息】'),
      preview: msg.slice(0, 220),
    } })}\n`);
  } catch {}
  if (hasExplicitModelOverride && provider) agentParams.provider = provider;
  if (hasExplicitModelOverride && model) agentParams.model = model;
  if (typeof req.extra_system_prompt === 'string' && req.extra_system_prompt.trim()) agentParams.extraSystemPrompt = req.extra_system_prompt.trim();
  if (Array.isArray(req.attachments) && req.attachments.length) {
    agentParams.attachments = req.attachments;
    try {
      process.stderr.write(`${JSON.stringify({ event_type: 'image_attachment_passed_to_openclaw', payload: { attachment_count: req.attachments.length, attachment_size_chars: req.attachments.slice(0, 4).reduce((n, item) => n + String(item?.content || '').length, 0), items: req.attachments.slice(0, 4).map((item) => ({ type: String(item?.type || ''), mime_type: String(item?.mimeType || ''), name: path.basename(String(item?.fileName || 'attachment')), size_chars: String(item?.content || '').length })) } })}\n`);
    } catch {}
  }
  t0 = Date.now();
  const agentSubmitStartedAt = t0;
  let agentResp;
  let agentSubmitEndedAt = 0;
  try {
    emitPhase('worker_agent_submit_started');
    agentResp = await caller('agent', agentParams, false, timeoutMs);
    agentSubmitEndedAt = Date.now();
    timings.agent_submit_ms = agentSubmitEndedAt - t0;
    timings.agent_submit_started_at = agentSubmitStartedAt;
    timings.agent_submit_ended_at = agentSubmitEndedAt;
    emitPhase('worker_agent_submit_success', { agent_submit_ms: timings.agent_submit_ms });
  } catch (err) {
    throw phaseError('agent_submit', err);
  }
  const runId = agentResp?.runId || agentResp?.result?.runId || agentResp?.payload?.runId;
  if (!runId) throw phaseError('agent_submit', new Error('missing_run_id'));
  t0 = Date.now();
  const agentWaitStartedAt = t0;
  let waited;
  let runStartedAt = 0;
  let runEndedAt = 0;
  try {
    emitPhase('worker_agent_wait_started');
    const effectiveWaitMs = shortRequest ? Math.min(timeoutMs, 12000) : timeoutMs;
    waited = await caller('agent.wait', { runId, timeoutMs: effectiveWaitMs }, true, effectiveWaitMs + 5000);
    const agentWaitEndedAt = Date.now();
    timings.agent_wait_ms = agentWaitEndedAt - t0;
    timings.agent_wait_timeout_ms = effectiveWaitMs;
    timings.agent_wait_started_at = agentWaitStartedAt;
    timings.agent_wait_ended_at = agentWaitEndedAt;
    const waitStatus = String(waited?.status || '').toLowerCase();
    timings.agent_wait_status = waitStatus || '';
    runStartedAt = Number(waited?.startedAt || 0);
    runEndedAt = Number(waited?.endedAt || 0);
    if (runStartedAt > 0) timings.run_started_at = runStartedAt;
    if (runEndedAt > 0) timings.run_ended_at = runEndedAt;
    if (runStartedAt > 0 && runEndedAt >= runStartedAt) timings.run_exec_ms = runEndedAt - runStartedAt;
    if (runStartedAt > 0 && agentSubmitEndedAt > 0) timings.submit_to_run_start_ms = Math.max(0, runStartedAt - agentSubmitEndedAt);
    if (runEndedAt > 0) timings.run_end_to_wait_return_ms = Math.max(0, agentWaitEndedAt - runEndedAt);
    emitPhase('worker_agent_wait_success', { agent_wait_ms: timings.agent_wait_ms, agent_wait_timeout_ms: effectiveWaitMs, agent_wait_status: timings.agent_wait_status || '' });
  } catch (err) {
    throw phaseError('agent_wait', err);
  }
  writeDebugArtifact('agent-wait', waited);
  let reply = extractReplyBundle(waited, {
    currentUserMessage: req.current_user_message || req.message,
    currentSpeaker: req.current_speaker || {},
    sinceTimestampMs: runStartedAt || agentSubmitStartedAt,
    untilTimestampMs: runEndedAt || 0,
  });
  agentWaitPayloadUsed = !!reply;
  let profile = extractProfile(waited, Date.now() - started);
  let latestAssistantTimestamp = 0;
  if (!reply) {
    try {
      emitPhase('worker_gateway_session_get_started', { step: 'fallback' });
      t0 = Date.now();
      let sess = await caller('sessions.get', { key: sessionKey, limit: 30 }, false, 15000);
      timings.sessions_get_fallback_ms = Date.now() - t0;
      writeDebugArtifact('sessions-get', sess);
      sessionsGetUsed = true;
      if (Array.isArray(sess?.messages)) {
        for (const msg of sess.messages) {
          const role = String(msg?.role || msg?.author || msg?.sender || msg?.type || '').toLowerCase();
          const authorOk = roleLooksAssistant(role) || typeLooksAssistant(role) || roleLooksAssistant(msg?.role) || roleLooksAssistant(msg?.author) || roleLooksAssistant(msg?.sender) || typeLooksAssistant(msg?.type);
          const ts = Number(msg?.timestamp || 0);
          if (authorOk && ts > latestAssistantTimestamp) latestAssistantTimestamp = ts;
        }
      }
      reply = extractReplyBundle(sess, {
        currentUserMessage: req.current_user_message || req.message,
        currentSpeaker: req.current_speaker || {},
        sinceTimestampMs: runStartedAt || agentSubmitStartedAt,
        untilTimestampMs: runEndedAt || 0,
      });
      profile = extractProfile(sess, Date.now() - started);
      emitPhase('worker_gateway_session_get_success', { step: 'fallback', sessions_get_fallback_ms: timings.sessions_get_fallback_ms });
      if (!reply) {
        // Keep fallback retrieval fast when agent.wait already reached terminal ok,
        // and only use slower retries on explicit timeout/error paths.
        const waitStatus = String(waited?.status || '').toLowerCase();
        const pollIntervalsMs = waitStatus === 'ok' ? [120, 220, 400] : [900, 1500, 2200];
        timings.sessions_get_retry_count = 0;
        for (const waitMs of pollIntervalsMs) {
          await sleep(waitMs);
          timings.sessions_get_retry_count += 1;
          const retrySess = await caller('sessions.get', { key: sessionKey, limit: 30 }, false, 15000);
          writeDebugArtifact(`sessions-get-retry-${timings.sessions_get_retry_count}`, retrySess);
          if (Array.isArray(retrySess?.messages)) {
            for (const msg of retrySess.messages) {
              const role = String(msg?.role || msg?.author || msg?.sender || msg?.type || '').toLowerCase();
              const authorOk = roleLooksAssistant(role) || typeLooksAssistant(role) || roleLooksAssistant(msg?.role) || roleLooksAssistant(msg?.author) || roleLooksAssistant(msg?.sender) || typeLooksAssistant(msg?.type);
              const ts = Number(msg?.timestamp || 0);
              if (authorOk && ts > latestAssistantTimestamp) latestAssistantTimestamp = ts;
            }
          }
          reply = extractReplyBundle(retrySess, {
            currentUserMessage: req.current_user_message || req.message,
            currentSpeaker: req.current_speaker || {},
            sinceTimestampMs: runStartedAt || agentSubmitStartedAt,
            untilTimestampMs: runEndedAt || 0,
          });
          profile = extractProfile(retrySess, Date.now() - started);
          if (reply) break;
        }
      }
    } catch (err) {
      timings.sessions_get_fallback_ms = -1;
      throw phaseError('sessions.get', err);
    }
  } else {
    timings.sessions_get_fallback_ms = 0;
  }
  timings.agent_wait_payload_used = agentWaitPayloadUsed;
  timings.sessions_get_fallback_used = sessionsGetUsed;
  if (!reply) {
    const err = new Error('no_assistant_reply');
    err.code = 'no_assistant_reply';
    err.latestAssistantTimestamp = latestAssistantTimestamp;
    throw phaseError('normalize_reply', err);
  }
  // Mark this session as recently healthy to avoid redundant precheck calls
  // on the next turn inside TTL window.
  RECENT_SESSION_PRECHECK.set(sessionKey, Date.now());
  profile.rpc_timings = timings;
  let cleanReply;
  try {
    cleanReply = extractCleanReply(reply);
  } catch (err) {
    throw phaseError('normalize_reply', err);
  }
  emitPhase('worker_runflow_success');
  return { reply: cleanReply, reply_raw: reply, sessionVisible, sessionsGetUsed, agentWaitPayloadUsed, profile };
}

import os from 'node:os';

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
    let mode = 'direct_internal_client';
    let flow;
    try {
      flow = await runFlow(callInternalGateway, req);
    } catch (err) {
      mode = 'gateway_call_wrapper';
      flow = await runFlow(runWrapperGatewayCall, req);
    }
    process.stdout.write(JSON.stringify({
      request_id,
      ok: true,
      reply: flow.reply,
      reply_raw: flow.reply_raw,
      safety: 'ok',
      reason: '',
      backend_used: mode,
      elapsed_ms: Date.now() - started,
      session_visible: flow.sessionVisible,
      agent_wait_payload_used: flow.agentWaitPayloadUsed,
      sessions_get_used: flow.sessionsGetUsed,
      sessions_get_fallback_used: flow.sessionsGetUsed,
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
