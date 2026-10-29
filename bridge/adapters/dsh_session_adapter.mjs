import { win32 } from 'node:path';

const admissions = new WeakMap();
const systemSections = new WeakMap();

function bindSystemPrompt(agent, prompt) {
  const previous = systemSections.get(agent);
  if ((previous?.text ?? '') === prompt) return;
  if (agent.status !== 'idle' || agent.inbox?.hasPending !== false) throw new Error('DSH session busy with different system instructions');
  const registry = agent.ctx?.get?.('systemPrompt');
  if (typeof registry?.section !== 'function') throw new Error('DSH scoped system prompt is unavailable');
  if (previous) { previous.dispose(); systemSections.delete(agent); }
  if (!prompt) return;
  const dispose = registry.section({ name: 'air:business-instructions', order: 1_000_000, text: prompt, interpolate: false });
  if (typeof dispose !== 'function') throw new Error('DSH system section disposer unavailable');
  systemSections.set(agent, { text: prompt, dispose });
}

function assertProfile(header, events, cwd, preset) {
  const selected = [...events].reverse().find(e => e.type === 'agent-preset/selected');
  const actualPreset = selected?.data?.agentPreset ?? header?.agentPreset;
  if (win32.normalize(header?.cwd ?? '').toLowerCase() !== win32.normalize(cwd).toLowerCase() || actualPreset !== preset) {
    throw new Error('DSH session workspace or preset mismatch');
  }
}

// A Session's cwd is not its sidebar membership.  DSH deliberately keeps the
// Workspace registry separate, so AIR must register the session after the
// profile has been proven and before it can accept work.
async function ensureWorkspaceMembership(workspaceController, cwd, sessionId) {
  if (typeof workspaceController?.create !== 'function' || typeof workspaceController?.insertSessionBefore !== 'function') {
    throw new Error('DSH workspace grouping is unavailable');
  }
  const resolved = await workspaceController.create({ path: cwd });
  const workspace = resolved?.workspace;
  if (typeof workspace?.workspaceId !== 'string' || !workspace.workspaceId ||
      win32.normalize(workspace.path ?? '').toLowerCase() !== win32.normalize(cwd).toLowerCase()) {
    throw new Error('DSH returned a different workspace');
  }
  await workspaceController.insertSessionBefore({ workspaceId: workspace.workspaceId, sessionId });
}

// DSH owns Session persistence; AIR supplies the already-bound identity.
export async function submitBoundSession(controller, request, signal = AbortSignal.timeout(30000), llm = controller.llm, prepareAgent, workspaceController = controller.workspaceController) {
  let sessions = admissions.get(controller);
  if (!sessions) { sessions = new Map(); admissions.set(controller, sessions); }
  const key = request?.sessionId;
  const previous = sessions.get(key) ?? Promise.resolve();
  const current = previous.catch(() => {}).then(() => admit(controller, request, signal, llm, prepareAgent, workspaceController));
  sessions.set(key, current);
  try { return await current; }
  finally { if (sessions.get(key) === current) sessions.delete(key); }
}

async function admit(controller, request, signal, llm, prepareAgent, workspaceController) {
  const { sessionId, cwd, preset, requestId, content } = request;
  const extraSystemPrompt = request.extraSystemPrompt ?? '';
  if (![sessionId, cwd, preset, requestId].every(x => typeof x === 'string' && x.trim()) ||
      !win32.isAbsolute(cwd) || !Array.isArray(content) || !content.length ||
      typeof extraSystemPrompt !== 'string' || extraSystemPrompt.length > 200_000) {
    throw new TypeError('invalid DSH session request');
  }
  const sessions = controller.agents;
  if (typeof sessions?.resolveAgent !== 'function') throw new Error('DSH session resolution is unavailable');
  let resolved = await sessions.resolveAgent(sessionId);
  if (resolved.error?.code === 'session/not-found') {
    const created = await controller.create({ sessionId, cwd, agentPreset: preset });
    if (created.sessionId !== sessionId || created.agentPreset !== preset) {
      throw new Error('DSH created a different session or preset');
    }
    resolved = await sessions.resolveAgent(sessionId);
  }
  if (resolved.error) throw resolved.error;
  const agent = resolved.agent;
  if (!agent || agent.id !== sessionId || !agent.session?.header) throw new Error('DSH session identity unavailable');
  const events = agent.session.snapshotEvents();
  assertProfile(agent.session.header, events, cwd, preset);
  await ensureWorkspaceMembership(workspaceController, cwd, sessionId);
  bindSystemPrompt(agent, extraSystemPrompt);
  if (prepareAgent) await prepareAgent(agent);
  if (typeof sessions?.serializeImageAdmission !== 'function' || typeof sessions?.selectForNextRequest !== 'function' || typeof llm?.resolveCallConfig !== 'function') {
    throw new Error('DSH session model selection is unavailable');
  }
  await sessions.serializeImageAdmission(agent, async () => {
    const selected = await llm.resolveCallConfig({ provider: 'codex', model: 'gpt-6-luna' });
    if (selected.provider !== 'codex' || selected.model !== 'gpt-6-luna') throw new Error('DSH model route mismatch');
    sessions.selectForNextRequest(agent, { provider: selected.provider, model: selected.model, ...(selected.reasoningEffort === undefined ? {} : { reasoningEffort: selected.reasoningEffort }) });
  });
  return controller.prompt({ sessionId, requestId, mode: 'queue', content }, signal);
}

// Derive completed turns from DSH's durable log; AIR owns delivery cursors.
function replayBoundEvents(events, sessionId, activeRequests, afterSeq) {
  const outputs = [];
  const states = new Map();
  const inbox = { 'next-turn': [], 'next-step': [] };
  let active;
  for (const event of events) {
    const data = event.data ?? {};
    if (event.type === 'turn/start') {
      active = { turn: data.turn, requestIds: [], text: '' };
    } else if (event.type === 'agent/inbox/spliced') {
      const queue = inbox[data.target];
      const removedCount = data.removedCount ?? 0;
      if (!Array.isArray(queue) || !Number.isSafeInteger(data.start) || data.start < 0 || data.start > queue.length ||
          !Number.isSafeInteger(removedCount) || removedCount < 0 || data.start + removedCount > queue.length || !Array.isArray(data.inserted)) {
        throw new Error('invalid DSH inbox history');
      }
      const removed = queue.splice(data.start, removedCount, ...data.inserted);
      if (data.outcome === 'canceled') for (const message of removed) {
        const source = message?.source;
        if (source?.kind === 'user' && activeRequests.has(source.rpcId)) states.set(source.rpcId, { state: 'canceled', seq: event.seq });
      }
      if (active && data.outcome !== 'canceled') for (const message of removed) {
        const source = message?.source;
        if (source?.kind === 'user' && typeof source.rpcId === 'string' && source.rpcId && !active.requestIds.includes(source.rpcId)) {
          active.requestIds.push(source.rpcId);
          if (activeRequests.has(source.rpcId)) states.set(source.rpcId, { state: 'claimed', seq: event.seq });
        }
      }
      for (const message of data.inserted) {
        const source = message?.source;
        if (source?.kind === 'user' && activeRequests.has(source.rpcId)) states.set(source.rpcId, { state: 'queued', seq: event.seq });
      }
    } else if (active && event.type === 'user/message' && data.source?.kind === 'user' && typeof data.source.rpcId === 'string') {
      if (!active.requestIds.includes(data.source.rpcId)) active.requestIds.push(data.source.rpcId);
      if (activeRequests.has(data.source.rpcId)) states.set(data.source.rpcId, { state: 'claimed', seq: event.seq });
    } else if (active && event.type === 'assistant/message' && data.turn === active.turn && !data.interrupted && Array.isArray(data.message?.content)) {
      const blocks = data.message.content;
      if (!blocks.some(block => block.type === 'tool-call')) {
        active.text = blocks.filter(block => block.type === 'text' && typeof block.text === 'string').map(block => block.text).join('');
      }
    } else if (active && event.type === 'turn/end' && data.turn === active.turn) {
      for (const id of active.requestIds) if (activeRequests.has(id)) states.set(id, { state: 'terminal', seq: event.seq, reason: data.reason?.kind ?? 'unknown' });
      if (Number.isSafeInteger(event.seq) && event.seq > afterSeq && active.requestIds.some(id => activeRequests.has(id))) {
        if (!Number.isSafeInteger(event.time) || event.time <= 0) throw new Error('DSH terminal event timestamp unavailable');
        const status = data.reason?.kind ?? 'unknown';
        outputs.push({ id: `${sessionId}:${event.seq}`, turn: active.turn, seq: event.seq, timestampMs: event.time, requestIds: active.requestIds, status, text: status === 'completed' ? active.text : '' });
      }
      active = undefined;
    }
  }
  return { outputs, states, openTurn: active };
}

async function boundSnapshot(controller, { sessionId, cwd, preset }, signal) {
  if (typeof sessionId !== 'string' || !sessionId) throw new TypeError('invalid DSH session');
  const snapshot = await controller.inspect(sessionId, signal);
  if (!snapshot || !Array.isArray(snapshot.events)) throw new Error('DSH session history unavailable');
  assertProfile(snapshot.meta, snapshot.events, cwd, preset);
  return snapshot.events;
}

export async function readBoundOutputs(controller, { sessionId, cwd, preset, afterSeq, activeRequestIds }, signal) {
  if (!Number.isSafeInteger(afterSeq) || afterSeq < 0 || !Array.isArray(activeRequestIds) || activeRequestIds.some(id => typeof id !== 'string' || !id)) throw new TypeError('invalid DSH output request');
  const events = await boundSnapshot(controller, { sessionId, cwd, preset }, signal);
  return { outputs: replayBoundEvents(events, sessionId, new Set(activeRequestIds), afterSeq).outputs };
}

export async function readBoundRequestStatus(controller, { sessionId, cwd, preset, requestId }, signal) {
  if (typeof requestId !== 'string' || !requestId.trim()) throw new TypeError('invalid DSH request identity');
  const events = await boundSnapshot(controller, { sessionId, cwd, preset }, signal);
  const status = replayBoundEvents(events, sessionId, new Set([requestId]), Number.MAX_SAFE_INTEGER).states.get(requestId);
  return status ?? { state: 'unknown' };
}

// Cancel exactly one queued request or one unambiguously active turn. The
// checks and mutation are synchronous after resolving the agent, so no other
// turn can enter between inspecting the live queue and issuing cancellation.
export async function cancelBoundRequest(controller, { sessionId, cwd, preset, requestId }, signal) {
  if (typeof sessionId !== 'string' || !sessionId || typeof requestId !== 'string' || !requestId.trim()) throw new TypeError('invalid DSH request identity');
  signal?.throwIfAborted();
  const resolved = await controller.agents.resolveAgent(sessionId);
  if (resolved.error) throw resolved.error;
  const agent = resolved.agent;
  if (!agent || agent.id !== sessionId || !agent.session?.header) throw new Error('DSH session identity unavailable');
  const events = agent.session.snapshotEvents();
  assertProfile(agent.session.header, events, cwd, preset);
  const pending = [...agent.inbox.nextTurn, ...agent.inbox.nextStep].filter(message => message?.source?.kind === 'user' && message.source.rpcId === requestId);
  if (pending.length > 1) throw new Error('ambiguous DSH queued request');
  const allIds = new Set([requestId]);
  for (const event of events) {
    if (event.type === 'user/message' && event.data?.source?.kind === 'user') allIds.add(event.data.source.rpcId);
    if (event.type === 'agent/inbox/spliced') for (const message of event.data?.inserted ?? []) if (message?.source?.kind === 'user') allIds.add(message.source.rpcId);
  }
  const replay = replayBoundEvents(events, sessionId, allIds, Number.MAX_SAFE_INTEGER);
  const states = replay.states;
  const state = states.get(requestId)?.state ?? 'unknown';
  signal?.throwIfAborted();
  if (pending.length) {
    if (state !== 'queued' || typeof pending[0].id !== 'string' || !agent.inbox.remove(pending[0].id)) throw new Error('DSH queued request changed');
    return { state: 'canceled_queued' };
  }
  if (state === 'terminal' || state === 'canceled' || state === 'unknown') return { state };
  const claimed = [...states].filter(([, value]) => value.state === 'claimed').map(([id]) => id);
  if (state !== 'claimed' || agent.status !== 'running' || agent.phase?.kind !== 'running' ||
      !replay.openTurn || agent.phase.turn !== replay.openTurn.turn || replay.openTurn.requestIds.length !== 1 ||
      replay.openTurn.requestIds[0] !== requestId || claimed.length !== 1 || claimed[0] !== requestId ||
      typeof agent.cancel !== 'function') throw new Error('DSH active request is ambiguous');
  agent.cancel({ kind: 'user' }, { keepInbox: true });
  return { state: 'cancel_requested' };
}
