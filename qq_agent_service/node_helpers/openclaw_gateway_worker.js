#!/usr/bin/env node
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';

const __filename = fileURLToPath(import.meta.url);

const OPENCLAW_DIST = '/home/leon/.npm-global/lib/node_modules/openclaw/dist';

async function resolveCallGateway() {
  const entries = fs.readdirSync(OPENCLAW_DIST)
    .filter((name) => /^call-[A-Za-z0-9_-]+\.js$/.test(name))
    .sort();
  for (const name of entries) {
    const modulePath = path.join(OPENCLAW_DIST, name);
    const source = fs.readFileSync(modulePath, 'utf8');
    if (!source.includes('callGateway')) continue;
    const mod = await import(`file://${modulePath}`);
    if (typeof mod.callGateway === 'function') return mod.callGateway;
  }
  throw new Error('Unable to locate current OpenClaw callGateway export');
}

const callGateway = await resolveCallGateway();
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
  if (contentItemLooksToolCall(msg)) return true;
  const content = Array.isArray(msg.content) ? msg.content : [];
  return content.some(contentItemLooksToolCall);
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

function mediaPathsFromToolText(value) {
  if (typeof value !== 'string') return [];
  const out = [];
  for (const rawLine of value.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const mediaMatch = line.match(/^MEDIA\s*:\s*(.+?)\s*$/i);
    if (mediaMatch) {
      const p = mediaPathFromValue(String(mediaMatch[1] || '').replace(/^['"]|['"]$/g, ''));
      if (p) out.push(p);
      continue;
    }
    const savedMatch = line.match(/^(?:Saved|Output|File|Wrote|Written)\s*:\s*(.+?\.(?:png|jpe?g|gif|webp|bmp))(?:\s|$|\))/i);
    if (savedMatch) {
      const p = mediaPathFromValue(String(savedMatch[1] || '').replace(/^['"]|['"]$/g, ''));
      if (p) out.push(p);
    }
  }
  return out;
}

function collectMediaDirectivesFromValue(node, out = [], depth = 0) {
  if (depth > 6 || node == null) return out;
  if (typeof node === 'string') {
    const p = mediaPathFromValue(node);
    if (p) out.push(p);
    out.push(...mediaPathsFromToolText(node));
    const parsed = parseEmbeddedJsonString(node);
    if (parsed) collectMediaDirectivesFromValue(parsed, out, depth + 1);
    return out;
  }
  if (Array.isArray(node)) {
    for (const item of node) collectMediaDirectivesFromValue(item, out, depth + 1);
    return out;
  }
  if (typeof node !== 'object') return out;
  for (const key of ['path', 'filePath', 'filepath', 'file_path', 'localPath', 'local_path', 'url', 'image', 'media', 'output', 'href']) {
    const p = mediaPathFromValue(node[key]);
    if (p) out.push(p);
  }
  for (const key of ['images', 'files', 'attachments', 'media', 'result', 'results', 'payload', 'payloads', 'content', 'data', 'text']) {
    if (key in node) collectMediaDirectivesFromValue(node[key], out, depth + 1);
  }
  return out;
}

function appendMediaDirectives(text, mediaPaths) {
  const unique = [];
  const seen = new Set();
  for (const p of mediaPaths || []) {
    const value = String(p || '').trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    unique.push(value);
  }
  if (!unique.length) return String(text || '').trim();
  const mediaText = unique.map((p) => `MEDIA:${p}`).join('\n');
  const base = String(text || '').trim();
  const parsed = parseJson(base);
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && typeof parsed.reply === 'string') {
    const next = { ...parsed, reply: `${String(parsed.reply || '').trim()}${String(parsed.reply || '').trim() ? '\n' : ''}${mediaText}` };
    return JSON.stringify(next);
  }
  return `${base}${base ? '\n' : ''}${mediaText}`.trim();
}

function extractAssistantRawText(msg) {
  if (!msg || typeof msg !== 'object') return '';
  const mediaPaths = collectMediaDirectivesFromValue(msg, []);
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
  const mediaPaths = collectMediaDirectivesFromValue(msg, []);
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

function roleLooksToolResult(value) {
  return /^(tool|toolresult|tool_result|function|functionresult|function_result)$/i.test(String(value || '').trim());
}

function messageLooksToolResult(msg) {
  if (!msg || typeof msg !== 'object') return false;
  return roleLooksToolResult(msg.role) || roleLooksToolResult(msg.author) || roleLooksToolResult(msg.sender) || roleLooksToolResult(msg.type);
}

export function collectAssistantOutputs(sess, afterTimestampMs = 0) {
  const messages = Array.isArray(sess?.messages) ? sess.messages : [];
  const out = [];
  let pendingToolMedia = [];
  for (let i = 0; i < messages.length; i++) {
    const msg = messages[i];
    if (messageLooksToolResult(msg)) {
      pendingToolMedia.push(...collectMediaDirectivesFromValue(msg, []));
      continue;
    }
    const authorOk = roleLooksAssistant(msg?.role) || roleLooksAssistant(msg?.author) || roleLooksAssistant(msg?.sender) || typeLooksAssistant(msg?.type);
    if (!authorOk) continue;
    const rawText = extractAssistantRawText(msg).trim();
    const timestampMs = normalizeOutputTimestamp(msg?.timestamp || msg?.createdAt || msg?.created_at || msg?.time || msg?.date);
    if (!timestampMs || timestampMs <= Number(afterTimestampMs || 0)) continue;
    if (messageHasToolCall(msg)) {
      if (rawText) {
        out.push({
          id: stableOutputId(msg, rawText, timestampMs, i),
          text: rawText,
          timestamp_ms: timestampMs,
          run_id: String(msg?.runId || msg?.run_id || ''),
          role: String(msg?.role || msg?.author || msg?.sender || ''),
        });
      }
      continue;
    }
    const text = appendMediaDirectives(rawText, pendingToolMedia).trim();
    pendingToolMedia = [];
    if (!text) continue;
    out.push({
      id: stableOutputId(msg, text, timestampMs, i),
      text,
      timestamp_ms: timestampMs,
      run_id: String(msg?.runId || msg?.run_id || ''),
      role: String(msg?.role || msg?.author || msg?.sender || ''),
    });
  }
  out.sort((a, b) => (a.timestamp_ms - b.timestamp_ms) || String(a.id).localeCompare(String(b.id)));
  return out;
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

export async function callInternalGateway(method, params, expectFinal, timeoutMs) {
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

  // Invariant: QQMA worker submits must not set provider/model here.
  // The OpenClaw session/Gateway owns model selection for this caller; forwarding req.model causes unauthorized override failures.
  if (String(req.model || '').trim()) {
    emitPhase('worker_model_override_ignored', { reason: 'session_gateway_owns_model_selection' });
  }
  let finalMessage = String(req.message || 'ping');
  if (finalMessage.length > 6000) {
    const marker = '【当前用户消息】';
    const idx = finalMessage.indexOf(marker);
    if (idx > 0) {
      const head = finalMessage.slice(0, 3200).replace(/\s+$/u, '');
      const tail = finalMessage.slice(idx).slice(0, 2400).replace(/^\s+/u, '');
      finalMessage = `${head}\n\n[中间上下文已由 worker 压缩；保留画像开头和当前用户消息]\n${tail}`;
    } else {
      finalMessage = `${finalMessage.slice(0, 3200).replace(/\s+$/u, '')}\n\n[中间上下文已由 worker 压缩]\n${finalMessage.slice(-2200).replace(/^\s+/u, '')}`;
    }
    emitPhase('worker_final_prompt_compacted', { final_message_chars: finalMessage.length, preserve_current_user_message: idx > 0 });
  }
  const agentParams = { sessionKey, message: finalMessage, deliver: false, idempotencyKey: `qqagent-${Date.now()}` };
  try {
    const msg = String(req.message || '');
    process.stderr.write(`${JSON.stringify({ event_type: 'qqma_transcript_user_turn_preview', payload: {
      has_current_speaker_block: msg.includes('【当前发言人】'),
      has_profile_context_block: msg.includes('【用户画像上下文】'),
      has_current_user_message_block: msg.includes('【当前用户消息】'),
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
        has_json_reply_example: agentParams.extraSystemPrompt.includes('[[sticker:'),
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
  try {
    emitPhase('worker_agent_submit_started');
    agentResp = await caller('agent', agentParams, false, timeoutMs);
    timings.agent_submit_ms = Date.now() - t0;
    emitPhase('worker_agent_submit_success', { agent_submit_ms: timings.agent_submit_ms });
  } catch (err) {
    throw phaseError('agent_submit', err);
  }
  const runId = agentResp?.runId || agentResp?.result?.runId || agentResp?.payload?.runId;
  if (!runId) throw phaseError('agent_submit', new Error('missing_run_id'));
  emitPhase('worker_submit_only_success', { run_id: String(runId || ''), session_key: sessionKey });
  return {
    reply: '',
    reply_raw: '',
    replySuppressed: true,
    latestAssistantTimestamp: Date.now(),
    runId,
    sessionKey,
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
