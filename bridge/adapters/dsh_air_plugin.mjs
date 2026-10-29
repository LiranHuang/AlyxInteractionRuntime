import { createHash } from 'node:crypto';
import path, { win32 } from 'node:path';
import { pathToFileURL } from 'node:url';

import { readBoundOutputs, readBoundRequestStatus, submitBoundSession } from './dsh_session_adapter.mjs';
import { createArsenalExecutor, createArsenalImageLoader, createArsenalRenderer, installArsenalTools } from './dsh_arsenal_tools.mjs';

export const name = 'air-mcp-client-adapter';
export const inject = ['sessionController', 'workspaceController', 'llm'];

const businessTools = new WeakMap();
const taskTools = { qqma_recharge_dispatch: 'qqma_recharge_action', arsenal_catalog_update_dispatch: 'arsenal_catalog_action' };
const MODEL_REQUEST_CONTRACT = 'air-model-request.v1';
const MODEL_RESPONSE_CONTRACT = 'air-model-response.v1';
const MAX_JSON_REPAIR_ATTEMPTS = 2;

class ModelResponseContractError extends Error {}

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
  const importLocal = file => import(pathToFileURL(path.join(config.moduleRoot, file)).href);
  const [contract, client, projection] = await Promise.all([importLocal('tool-contract.js'), importLocal('recharge-client.js'), importLocal('result-projection.js')]);
  const attachments = ctx.get?.('attachments');
  const loadImage = createArsenalImageLoader({ roots: config.imageRoots, wslDistribution: config.wslDistribution });
  const renderResult = createArsenalRenderer({ projection, loadImage, attachments });
  const execute = createArsenalExecutor({ client, config: api });
  const binding = { taskType, grants: new Set([requestId]) };
  installArsenalTools({ agent, contract, names: [toolName], execute, renderResult,
    authorize: ({ agent: subject, name: requested }) => {
      if (subject !== agent || requested !== toolName) return false;
      const events = agent.session.snapshotEvents();
      const start = events.findLastIndex(event => event.type === 'turn/start');
      if (start < 0) return false;
      const sources = events.slice(start + 1)
        .filter(event => event.type === 'user/message' && event.data?.source?.kind === 'user')
        .map(event => event.data.source.rpcId);
      return sources.length === 1 && binding.grants.has(sources[0]);
    } });
  businessTools.set(agent, binding);
}

// AIR owns the binding. DSH derives only the backend Session identifier.
export function sessionIdForAccount(account, binding) {
  if (typeof account !== 'string' || !account.trim() || typeof binding !== 'string' || !binding.trim()) throw new TypeError('invalid AIR session identity');
  return 'air-' + createHash('sha256').update(JSON.stringify([account, binding])).digest('hex');
}

function mcpValue(result) {
  if (!result || result.isError === true || result.is_error === true) throw new Error('AIR MCP tool returned an error');
  const structured = result.structuredContent ?? result.structured_content;
  if (structured && typeof structured === 'object' && !Array.isArray(structured)) return structured;
  const text = Array.isArray(result.content) ? result.content.find(item => item?.type === 'text')?.text : undefined;
  if (typeof text !== 'string') throw new Error('AIR MCP tool result is invalid');
  const parsed = JSON.parse(text);
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('AIR MCP tool result is invalid');
  return parsed;
}

export function createStatelessMcpClient(profile, request = fetch) {
  let requestId = 0;
  return {
    async callTool(toolName, args) {
      const response = await request(profile.url, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${profile.token}`,
          Accept: 'application/json, text/event-stream',
          'Content-Type': 'application/json',
          'MCP-Protocol-Version': '2025-06-18',
        },
        body: JSON.stringify({
          jsonrpc: '2.0', id: ++requestId, method: 'tools/call',
          params: { name: toolName, arguments: args },
        }),
      });
      if (!response.ok) throw new Error(`AIR MCP HTTP ${response.status}`);
      const payload = await response.json();
      if (!payload || payload.jsonrpc !== '2.0' || payload.error || !payload.result) {
        throw new Error(`AIR MCP protocol error${payload?.error?.message ? `: ${payload.error.message}` : ''}`);
      }
      return payload.result;
    },
    async close() {},
  };
}

async function defaultClientFactory(profile) {
  return createStatelessMcpClient(profile);
}

function sleep(milliseconds, signal) {
  return new Promise((resolve, reject) => {
    if (signal.aborted) return reject(signal.reason ?? new Error('aborted'));
    const done = () => { signal.removeEventListener('abort', aborted); resolve(); };
    const timer = setTimeout(done, milliseconds);
    const aborted = () => { clearTimeout(timer); reject(signal.reason ?? new Error('aborted')); };
    signal.addEventListener('abort', aborted, { once: true });
  });
}

function validateModelRequest(task) {
  const request = task?.payload?.model_request;
  if (!request || request.contract !== MODEL_REQUEST_CONTRACT || !Array.isArray(request.content) || !request.content.length ||
      typeof request.extra_system_prompt !== 'string' || !request.extra_system_prompt.includes(MODEL_RESPONSE_CONTRACT) ||
      typeof request.task_type !== 'string') {
    throw new Error('AIR model request contract mismatch');
  }
  const response = request.response_contract;
  const schema = response?.schema;
  if (!response || response.contract !== MODEL_RESPONSE_CONTRACT || response.format !== 'json_schema' || response.strict !== true ||
      !schema || schema.type !== 'object' || schema.additionalProperties !== false ||
      !response.field_owners || typeof response.field_owners !== 'object' || Array.isArray(response.field_owners) ||
      schema.properties?.contract?.const !== MODEL_RESPONSE_CONTRACT || !Array.isArray(schema.required) ||
      !['contract', 'reply', 'safety', 'reason', 'metadata'].every(name => schema.required.includes(name))) {
    throw new Error('AIR model response contract mismatch');
  }
  const textBlocks = request.content.filter(block => block?.type === 'text' && typeof block.text === 'string' && block.text.trim());
  const images = request.content.filter(block => block?.type === 'image');
  if (textBlocks.length !== 1 || images.length > 10 || request.content.length !== 1 + images.length || images.some(block =>
    !['image/png', 'image/jpeg', 'image/webp', 'image/gif'].includes(block.mediaType) || typeof block.data !== 'string' || !block.data)) {
    throw new Error('AIR model request content is invalid');
  }
  return request;
}

function parseModelResponse(text, responseContract) {
  let response;
  try {
    response = JSON.parse(text.trim());
  } catch (error) {
    throw new ModelResponseContractError('DSH model did not return the required AIR JSON response', { cause: error });
  }
  if (!response || typeof response !== 'object' || Array.isArray(response)) throw new ModelResponseContractError('DSH model response is not a JSON object');
  const schema = responseContract.schema;
  const allowed = new Set(Object.keys(schema.properties ?? {}));
  if (Object.keys(response).some(key => !allowed.has(key)) || response.contract !== MODEL_RESPONSE_CONTRACT ||
      typeof response.reply !== 'string' || !response.reply || !['ok', 'refused'].includes(response.safety) ||
      typeof response.reason !== 'string' || !response.metadata || typeof response.metadata !== 'object' || Array.isArray(response.metadata) ||
      (response.profile !== undefined && (!response.profile || typeof response.profile !== 'object' || Array.isArray(response.profile)))) {
    throw new ModelResponseContractError('DSH model response does not match the AIR JSON Schema');
  }
  return response;
}

function jsonRepairContent(previousOutput, responseContract) {
  const previous = String(previousOutput ?? '');
  if (!previous.trim() || previous.length > 100_000) throw new Error('DSH model response cannot be repaired safely');
  return [{
    type: 'text',
    text: [
      'Your previous final response did not satisfy the AIR output contract.',
      'Re-serialize that same answer only; do not continue the task and do not add new facts.',
      'Return exactly one JSON object matching the schema below, with no Markdown or surrounding text.',
      'Bare control words such as NO_REPLY or POKE must become the JSON reply field value.',
      `Previous output (JSON string): ${JSON.stringify(previous)}`,
      `Required JSON Schema: ${JSON.stringify(responseContract.schema)}`,
    ].join('\n'),
  }];
}

async function waitForOutput(ctx, profile, backendSessionId, requestId, signal) {
  const deadline = Date.now() + profile.turnTimeoutMs;
  while (Date.now() < deadline) {
    signal.throwIfAborted();
    const result = await readBoundOutputs(ctx.sessionController, {
      sessionId: backendSessionId,
      cwd: profile.cwd,
      preset: profile.preset,
      afterSeq: 0,
      activeRequestIds: [requestId],
    }, signal);
    const output = result.outputs.at(-1);
    if (output) return output;
    await sleep(profile.outputPollMs, signal);
  }
  throw new Error('DSH turn completion timed out');
}

export async function processClaimedTask(ctx, profile, client, task, signal = AbortSignal.timeout(profile.turnTimeoutMs)) {
  if (!task || typeof task.task_id !== 'string' || typeof task.session_id !== 'string') throw new Error('AIR claimed task is invalid');
  let modelRequest;
  try {
    modelRequest = validateModelRequest(task);
  } catch (error) {
    return mcpValue(await client.callTool('air.task.fail', {
      task_id: task.task_id,
      account_id: profile.accountId,
      adapter_id: profile.adapterId,
      reason: 'model_request_contract_mismatch',
    }));
  }
  const backendSessionId = task.backend_session_id || sessionIdForAccount(profile.accountId, task.session_id);
  let shouldSubmit = !task.backend_session_id;
  if (!task.backend_session_id) {
    mcpValue(await client.callTool('air.session.bind', {
      task_id: task.task_id,
      account_id: profile.accountId,
      adapter_id: profile.adapterId,
      backend_session_id: backendSessionId,
    }));
  } else {
    try {
      const status = await readBoundRequestStatus(ctx.sessionController, {
        sessionId: backendSessionId,
        cwd: profile.cwd,
        preset: profile.preset,
        requestId: task.task_id,
      }, signal);
      shouldSubmit = status.state === 'unknown';
    } catch (error) {
      if (error?.code !== 'session/not-found') throw error;
      shouldSubmit = true;
    }
  }
  if (shouldSubmit) {
    await submitBoundSession(ctx.sessionController, {
      sessionId: backendSessionId,
      requestId: task.task_id,
      content: modelRequest.content,
      extraSystemPrompt: modelRequest.extra_system_prompt,
      cwd: profile.cwd,
      preset: profile.preset,
    }, signal, ctx.llm, agent => prepareBusinessAgent(agent, modelRequest.task_type, task.task_id, profile, ctx), ctx.workspaceController);
  }
  let requestId = task.task_id;
  let output = await waitForOutput(ctx, profile, backendSessionId, requestId, signal);
  if (output.status !== 'completed' || typeof output.text !== 'string' || !output.text.trim()) throw new Error(`DSH turn ended without a final reply: ${output.status}`);
  let response;
  for (let attempt = 0; attempt <= MAX_JSON_REPAIR_ATTEMPTS; attempt += 1) {
    try {
      response = parseModelResponse(output.text, modelRequest.response_contract);
      response.backend_used = 'dsh';
      const validation = mcpValue(await client.callTool('air.task.validate', {
        task_id: task.task_id,
        account_id: profile.accountId,
        adapter_id: profile.adapterId,
        reply: response,
      }));
      if (validation.valid !== true) throw new ModelResponseContractError('AIR rejected the model response contract');
      break;
    } catch (error) {
      if (!(error instanceof ModelResponseContractError)) throw error;
      if (attempt === MAX_JSON_REPAIR_ATTEMPTS) {
        return mcpValue(await client.callTool('air.task.fail', {
          task_id: task.task_id,
          account_id: profile.accountId,
          adapter_id: profile.adapterId,
          reason: 'model_response_contract_mismatch',
        }));
      }
      requestId = `${task.task_id}:json-repair:${attempt + 1}`;
      let repairState;
      try {
        repairState = await readBoundRequestStatus(ctx.sessionController, {
          sessionId: backendSessionId,
          cwd: profile.cwd,
          preset: profile.preset,
          requestId,
        }, signal);
      } catch (statusError) {
        if (statusError?.code !== 'session/not-found') throw statusError;
        repairState = { state: 'unknown' };
      }
      if (repairState.state === 'unknown') {
        await submitBoundSession(ctx.sessionController, {
          sessionId: backendSessionId,
          requestId,
          content: jsonRepairContent(output.text, modelRequest.response_contract),
          extraSystemPrompt: modelRequest.extra_system_prompt,
          cwd: profile.cwd,
          preset: profile.preset,
        }, signal, ctx.llm, undefined, ctx.workspaceController);
      }
      output = await waitForOutput(ctx, profile, backendSessionId, requestId, signal);
      if (output.status !== 'completed' || typeof output.text !== 'string' || !output.text.trim()) throw new Error(`DSH JSON repair ended without a final reply: ${output.status}`);
    }
  }
  return mcpValue(await client.callTool('air.task.complete', {
    task_id: task.task_id,
    account_id: profile.accountId,
    adapter_id: profile.adapterId,
    reply: response,
  }));
}

function instanceProfiles(config) {
  const configured = config?.instances;
  if (!configured || typeof configured !== 'object' || Array.isArray(configured) || !Object.keys(configured).length) throw new TypeError('AIR MCP instances are required');
  const profiles = [];
  for (const [id, raw] of Object.entries(configured)) {
    const token = typeof raw?.tokenEnv === 'string' ? process.env[raw.tokenEnv] : undefined;
    const url = new URL(raw?.url);
    const accountId = String(raw?.accountId ?? '').trim();
    if (!id || !['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.hash || url.pathname !== '/mcp' ||
        typeof token !== 'string' || token.length < 24 || /\s/.test(token) || !accountId ||
        typeof raw?.cwd !== 'string' || !win32.isAbsolute(raw.cwd) || typeof raw?.preset !== 'string' || !raw.preset.trim()) {
      throw new TypeError('invalid AIR MCP instance profile');
    }
    profiles.push(Object.freeze({
      id,
      url: url.href,
      token,
      accountId,
      adapterId: `dsh:${id}`,
      cwd: raw.cwd,
      preset: raw.preset,
      outputPollMs: Math.max(50, Math.min(5_000, Number(raw.outputPollMs) || 250)),
      claimPollMs: Math.max(100, Math.min(10_000, Number(raw.claimPollMs) || 500)),
      reconnectMs: Math.max(250, Math.min(30_000, Number(raw.reconnectMs) || 1_000)),
      turnTimeoutMs: Math.max(30_000, Math.min(3_600_000, Number(raw.turnTimeoutMs) || 900_000)),
      business: raw.business,
    }));
  }
  return profiles;
}

async function runInstance(ctx, profile, signal, clientFactory) {
  while (!signal.aborted) {
    let client;
    try {
      client = await clientFactory(profile);
      const status = mcpValue(await client.callTool('air.runtime_status', {}));
      if (String(status.account_id ?? '') !== profile.accountId || status.mcp_contract !== 'air-mcp.v1') throw new Error('AIR MCP runtime identity mismatch');
      while (!signal.aborted) {
        const task = mcpValue(await client.callTool('air.task.claim', {
          account_id: profile.accountId,
          adapter_id: profile.adapterId,
        })).task;
        if (!task) {
          await sleep(profile.claimPollMs, signal);
          continue;
        }
        await processClaimedTask(ctx, profile, client, task, signal);
      }
    } catch (error) {
      if (!signal.aborted) console.error(`[air-mcp-client-adapter:${profile.id}]`, error instanceof Error ? error.message : String(error));
    } finally {
      try { await client?.close(); } catch {}
    }
    if (!signal.aborted) await sleep(profile.reconnectMs, signal).catch(() => {});
  }
}

export function apply(ctx, config) {
  const profiles = instanceProfiles(config);
  const clientFactory = typeof config?.clientFactory === 'function' ? config.clientFactory : defaultClientFactory;
  return ctx.effect(() => {
    const controller = new AbortController();
    const runs = profiles.map(profile => runInstance(ctx, profile, controller.signal, clientFactory));
    Promise.allSettled(runs).then(results => {
      if (!controller.signal.aborted) for (const result of results) if (result.status === 'rejected') console.error('[air-mcp-client-adapter] runner stopped', result.reason);
    });
    return () => controller.abort(new Error('AIR MCP adapter stopped'));
  });
}
