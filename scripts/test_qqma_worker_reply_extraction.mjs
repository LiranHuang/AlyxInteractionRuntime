import { collectAssistantOutputs, extractReply, mergeAssistantOutputs, runFlow } from '../qq_agent_service/node_helpers/openclaw_gateway_worker.js';

const interimAssistantWithToolCall = {
  messages: [{
    role: 'assistant',
    timestamp: Date.now() - 1000,
    content: [
      { type: 'thinking', thinking: 'internal working notes' },
      { type: 'text', text: '好的主人，猫猫开始动工！' },
      { type: 'toolCall', id: 'call_1', name: 'exec', arguments: {} },
    ],
  }],
};

const finalAssistantJson = {
  messages: [{
    id: 'final-1',
    role: 'assistant',
    timestamp: Date.now(),
    content: [{
      type: 'text',
      text: '{"reply":"审计流失败主人！","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}',
    }],
  }],
};

const finalAssistantWithGeneratedImage = {
  messages: [{
    id: 'final-image-1',
    role: 'assistant',
    timestamp: Date.now() + 1,
    content: [
      { type: 'text', text: '{"reply":"图好了喵","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}' },
      { type: 'image', path: '/tmp/alyx-generated.png', mimeType: 'image/png' },
    ],
  }],
};

const mixedTranscript = {
  messages: [
    ...interimAssistantWithToolCall.messages,
    { role: 'toolResult', timestamp: Date.now() - 500, content: [{ type: 'text', text: 'tool output' }] },
    ...finalAssistantJson.messages,
  ],
};

const openAiCompatToolCallWithCommentary = {
  messages: [
    {
      id: 'compat-interim-1',
      role: 'assistant',
      timestamp: Date.now() - 700,
      content: '工具前可见短汇报喵',
      tool_calls: [{
        id: 'call_compat_1',
        type: 'function',
        function: { name: 'bash', arguments: '{"command":"date +%F"}' },
      }],
    },
    { role: 'toolResult', timestamp: Date.now() - 500, content: [{ type: 'text', text: '2026-06-30' }] },
    ...finalAssistantJson.messages,
  ],
};

const messageToolInterimTranscript = {
  messages: [
    {
      id: 'message-tool-interim-1',
      role: 'assistant',
      timestamp: Date.now() - 650,
      content: [{
        type: 'toolCall',
        id: 'call_message_1',
        name: 'message',
        arguments: { action: 'send', message: '开始验收喵，我先跑日期命令。' },
      }],
    },
    {
      role: 'toolResult',
      toolName: 'message',
      timestamp: Date.now() - 640,
      content: [{ type: 'text', text: 'Queued visible reply to the current source conversation via internal-ui.' }],
      details: {
        sourceReplyDeliveryMode: 'message_tool_only',
        sourceReplySink: 'internal-ui',
        message: '开始验收喵，我先跑日期命令。',
        sourceReply: { text: '开始验收喵，我先跑日期命令。' },
      },
    },
    {
      id: 'message-tool-interim-2',
      role: 'assistant',
      timestamp: Date.now() - 630,
      content: [{
        type: 'toolCall',
        id: 'call_bash_1',
        name: 'bash',
        arguments: { command: 'date +%F' },
      }],
    },
    { role: 'toolResult', timestamp: Date.now() - 620, content: [{ type: 'text', text: '2026-07-01' }] },
    {
      id: 'message-tool-interim-3',
      role: 'assistant',
      timestamp: Date.now() - 610,
      content: [{
        type: 'toolCall',
        id: 'call_message_2',
        name: 'message',
        arguments: { action: 'send', message: '日期结果是 2026-07-01，继续执行标记命令。' },
      }],
    },
    {
      role: 'toolResult',
      toolName: 'message',
      timestamp: Date.now() - 600,
      content: [{ type: 'text', text: 'Queued visible reply to the current source conversation via internal-ui.' }],
      details: {
        sourceReplyDeliveryMode: 'message_tool_only',
        sourceReplySink: 'internal-ui',
        message: '日期结果是 2026-07-01，继续执行标记命令。',
        sourceReply: { text: '日期结果是 2026-07-01，继续执行标记命令。' },
      },
    },
    ...finalAssistantJson.messages,
  ],
};

const toolImageThenFinalJson = {
  messages: [
    { role: 'assistant', timestamp: Date.now() - 500, content: [{ type: 'toolCall', name: 'image_generate', arguments: {} }] },
    { role: 'toolResult', timestamp: Date.now() - 200, content: [{ type: 'image', path: '/tmp/tool-output-cat.jpg', mimeType: 'image/jpeg' }] },
    ...finalAssistantJson.messages,
  ],
};

const toolLogWithStaleInboundMediaThenFinalJson = {
  messages: [
    { role: 'assistant', timestamp: Date.now() - 500, content: [{ type: 'toolCall', name: 'exec', arguments: { command: 'find media' } }] },
    { role: 'toolResult', timestamp: Date.now() - 200, content: [{ type: 'text', text: '/home/leon/.openclaw/media/inbound/stale-ui-screenshot.jpg\n/home/leon/.openclaw/media/inbound/current-question-image.jpg: PNG image data, 3839 x 2030' }] },
    ...finalAssistantJson.messages,
  ],
};

const gatewayInjectedAuthRefreshError = {
  messages: [{
    id: 'gateway-auth-timeout-1',
    role: 'assistant',
    timestamp: Date.now() + 4,
    provider: 'openclaw',
    model: 'gateway-injected',
    api: 'openai-responses',
    content: [{ type: 'text', text: '[[reply_to:qq-private-ping]]\n⚠️ auth refresh request timed out after 10s' }],
  }],
};

const leaked = extractReply(interimAssistantWithToolCall);
if (leaked !== '') {
  throw new Error(`assistant with toolCall leaked as reply: ${leaked}`);
}

if (!extractReply(finalAssistantJson).includes('审计流失败主人')) {
  throw new Error('final assistant JSON reply was not extracted');
}

if (!extractReply(mixedTranscript).includes('审计流失败主人')) {
  throw new Error('latest final assistant reply was not selected from mixed transcript');
}

const outputs = collectAssistantOutputs(mixedTranscript, 0);
if (outputs.length !== 3 || outputs[0].output_type !== 'assistant_interim' || !outputs[0].text.includes('好的主人，猫猫开始动工！') || outputs[1].output_type !== 'tool_activity' || !outputs[2].text.includes('审计流失败主人')) {
  throw new Error(`mirror output collection failed: ${JSON.stringify(outputs)}`);
}

const outputsWithoutFallbackRun = collectAssistantOutputs(mixedTranscript, 0, { activeRunIds: ['run-submit-only-1'] });
if (outputsWithoutFallbackRun.length !== 3 || outputsWithoutFallbackRun.some((item) => item.run_id)) {
  throw new Error(`run-less outputs should not be bound by active-run fallback: ${JSON.stringify(outputsWithoutFallbackRun)}`);
}

const stalePreviousOutputTranscript = {
  messages: [
    {
      id: 'previous-final',
      role: 'assistant',
      timestamp: Date.parse('2026-06-05T21:30:24Z'),
      content: [{ type: 'text', text: '{"reply":"上一轮回复","safety":"ok"}' }],
    },
    {
      id: 'current-final',
      role: 'assistant',
      timestamp: Date.parse('2026-06-05T21:31:59Z'),
      content: [{ type: 'text', text: '{"reply":"当前轮回复","safety":"ok"}' }],
    },
  ],
};
const staleGuardOutputs = collectAssistantOutputs(stalePreviousOutputTranscript, 0, {
  activeRunIds: ['run-current'],
  activeRunContexts: [{ run_id: 'run-current', speaker_user_id: '534612161', group_id: '', submitted_at: '2026-06-05T21:31:46Z' }],
});
if (staleGuardOutputs.find((item) => item.id === 'previous-final')?.run_id) {
  throw new Error(`stale previous output was bound to current active run: ${JSON.stringify(staleGuardOutputs)}`);
}
if (staleGuardOutputs.find((item) => item.id === 'current-final')?.run_id) {
  throw new Error(`run-less current output was bound to active run fallback: ${JSON.stringify(staleGuardOutputs)}`);
}

const outputsWithAmbiguousFallbackRun = collectAssistantOutputs(mixedTranscript, 0, { activeRunIds: ['run-a', 'run-b'] });
if (outputsWithAmbiguousFallbackRun.some((item) => item.run_id)) {
  throw new Error(`ambiguous active run ids should not be guessed: ${JSON.stringify(outputsWithAmbiguousFallbackRun)}`);
}

const overlappingTurnTranscript = {
  messages: [
    {
      role: 'user',
      timestamp: Date.parse('2026-06-05T15:32:56Z'),
      content: '[Fri 2026-06-05 17:32 GMT+2] 【当前发言人】\nuser_id: 2316835012\ngroup_id: 111840729\n【当前用户消息】\n这算色情吗',
      __openclaw: { mirrorIdentity: '019e986a-7f04-77d3-a3bb-05d1d709c5be:prompt' },
      idempotencyKey: 'codex-app-server:agent:019e986a-7f04-77d3-a3bb-05d1d709c5be:prompt',
    },
    {
      role: 'user',
      timestamp: Date.parse('2026-06-05T15:33:21Z'),
      content: '[Fri 2026-06-05 17:33 GMT+2] 【当前发言人】\nuser_id: 534612161\ngroup_id: 111840729\n【当前用户消息】\n记一下礼品码',
      __openclaw: { mirrorIdentity: '019e986b-1737-7be3-ad69-08c6395b15fa:prompt' },
      idempotencyKey: 'codex-app-server:agent:019e986b-1737-7be3-ad69-08c6395b15fa:prompt',
    },
    {
      id: 'out-a',
      role: 'assistant',
      timestamp: Date.parse('2026-06-05T15:33:33Z'),
      content: [{ type: 'text', text: '{"user_id":"2316835012","reply":"不算色情","safety":"ok"}' }],
      __openclaw: { mirrorIdentity: '019e986a-7f04-77d3-a3bb-05d1d709c5be:assistant' },
      idempotencyKey: 'codex-app-server:agent:019e986a-7f04-77d3-a3bb-05d1d709c5be:assistant',
    },
    {
      id: 'out-b',
      role: 'assistant',
      timestamp: Date.parse('2026-06-05T15:34:09Z'),
      content: [{ type: 'text', text: '{"user_id":"534612161","reply":"已记","safety":"ok"}' }],
      __openclaw: { mirrorIdentity: '019e986b-1737-7be3-ad69-08c6395b15fa:assistant' },
      idempotencyKey: 'codex-app-server:agent:019e986b-1737-7be3-ad69-08c6395b15fa:assistant',
    },
  ],
};
const overlappingOutputs = collectAssistantOutputs(overlappingTurnTranscript, 0, {
  activeRunIds: ['qqagent-1780673575151', 'qqagent-1780673600718'],
  activeRunContexts: [
    { run_id: 'qqagent-1780673575151', speaker_user_id: '2316835012', group_id: '111840729', submitted_at: '2026-06-05T15:32:55Z' },
    { run_id: 'qqagent-1780673600718', speaker_user_id: '534612161', group_id: '111840729', submitted_at: '2026-06-05T15:33:20Z' },
  ],
});
if (overlappingOutputs.find((item) => item.id === 'out-a')?.run_id !== 'qqagent-1780673575151' || overlappingOutputs.find((item) => item.id === 'out-b')?.run_id !== 'qqagent-1780673600718') {
  throw new Error(`overlapping mirrorIdentity turns were not mapped to run ids: ${JSON.stringify(overlappingOutputs)}`);
}

const nestedRunIdOutputs = collectAssistantOutputs({
  messages: [
    { id: 'nested-run-a', role: 'assistant', timestamp: Date.parse('2026-06-05T15:35:00Z'), __openclaw: { runId: 'qqagent-71d038e859aef04b3537de78fd87d759' }, content: [{ type: 'text', text: '{\"reply\":\"第一条\",\"safety\":\"ok\"}' }] },
    { id: 'nested-run-b', role: 'assistant', timestamp: Date.parse('2026-06-05T15:35:01Z'), __openclaw: { runId: 'qqagent-08ccaead30f6ca91cfb67f399dcb665a' }, content: [{ type: 'text', text: '{\"reply\":\"第二条\",\"safety\":\"ok\"}' }] },
  ],
}, 0, { activeRunIds: ['qqagent-71d038e859aef04b3537de78fd87d759', 'qqagent-08ccaead30f6ca91cfb67f399dcb665a'] });
if (nestedRunIdOutputs.map((item) => item.run_id).join(',') !== 'qqagent-71d038e859aef04b3537de78fd87d759,qqagent-08ccaead30f6ca91cfb67f399dcb665a') {
  throw new Error(`nested __openclaw.runId values were not preserved: ${JSON.stringify(nestedRunIdOutputs)}`);
}
if (outputs.some((item) => item.text.includes('toolCall') || item.text.includes('arguments'))) {
  throw new Error(`mirror progress output leaked tool call internals: ${JSON.stringify(outputs)}`);
}
if (outputs[1].text !== 'NO_REPLY') {
  throw new Error(`tool result activity marker should be silent: ${JSON.stringify(outputs)}`);
}
if (!outputs[2].text.includes('"affinity"')) {
  throw new Error(`mirror output lost QQMA affinity metadata: ${JSON.stringify(outputs)}`);
}

const toolActivityBacklog = {
  messages: [
    ...Array.from({ length: 26 }, (_, index) => ({
      role: 'toolResult',
      id: `tool-result-${index}`,
      timestamp: Date.now() + index,
      content: [{ type: 'text', text: 'NO_REPLY' }],
    })),
    {
      id: 'weekly-final-json-after-tool-backlog',
      role: 'assistant',
      timestamp: Date.now() + 100,
      content: [{ type: 'text', text: '{"section":"topics","topics":[{"title":"最终栏目","summary":"最终合法 JSON"}]}' }],
    },
  ],
};
const toolActivityOutputs = collectAssistantOutputs(toolActivityBacklog, 0);
const boundedToolActivityOutputs = mergeAssistantOutputs([], toolActivityOutputs, 20);
if (
  toolActivityOutputs.length !== 27 ||
  boundedToolActivityOutputs.some((item) => item.output_type === 'tool_activity' && item.text !== 'NO_REPLY') ||
  !boundedToolActivityOutputs.some((item) => item.id === 'weekly-final-json-after-tool-backlog' && item.text.includes('最终合法 JSON'))
) {
  throw new Error(`tool activity backlog hid or promoted the final JSON: ${JSON.stringify(boundedToolActivityOutputs)}`);
}

const compatCommentaryOutputs = collectAssistantOutputs(openAiCompatToolCallWithCommentary, 0);
if (
  compatCommentaryOutputs.length !== 3 ||
  compatCommentaryOutputs[0].output_type !== 'assistant_interim' ||
  compatCommentaryOutputs[0].text !== '工具前可见短汇报喵' ||
  compatCommentaryOutputs[1].output_type !== 'tool_activity' ||
  !compatCommentaryOutputs[2].text.includes('审计流失败主人')
) {
  throw new Error(`OpenAI-compatible tool-call commentary was not mirrored as interim: ${JSON.stringify(compatCommentaryOutputs)}`);
}
if (compatCommentaryOutputs.some((item) => item.text.includes('date +%F') || item.text.includes('call_compat_1'))) {
  throw new Error(`tool call internals leaked from commentary output: ${JSON.stringify(compatCommentaryOutputs)}`);
}

const messageToolInterimOutputs = collectAssistantOutputs(messageToolInterimTranscript, 0);
const messageToolInterimCount = messageToolInterimOutputs.filter((item) => item.output_type === 'assistant_interim').length;
if (
  messageToolInterimCount > 2 ||
  !messageToolInterimOutputs.some((item) => item.output_type === 'assistant_interim' && item.text.includes('开始验收喵')) ||
  !messageToolInterimOutputs.some((item) => item.output_type === 'assistant_interim' && item.text.includes('日期结果是 2026-07-01')) ||
  messageToolInterimOutputs.some((item) => item.text.includes('Queued visible reply')) ||
  messageToolInterimOutputs.some((item) => item.text.includes('date +%F')) ||
  !messageToolInterimOutputs.some((item) => item.text.includes('审计流失败主人'))
) {
  throw new Error(`message tool interim replies were not extracted cleanly: ${JSON.stringify(messageToolInterimOutputs)}`);
}

const messageToolResultWithoutSourceReply = collectAssistantOutputs({
  messages: [
    {
      role: 'toolResult',
      toolName: 'message',
      timestamp: Date.now() + 1,
      content: [{ type: 'text', text: 'Queued visible reply to the current source conversation via internal-ui.' }],
    },
  ],
}, 0);
if (
  messageToolResultWithoutSourceReply.length !== 1 ||
  messageToolResultWithoutSourceReply[0].output_type !== 'tool_activity' ||
  messageToolResultWithoutSourceReply[0].text !== 'NO_REPLY'
) {
  throw new Error(`message tool delivery receipt leaked as visible output: ${JSON.stringify(messageToolResultWithoutSourceReply)}`);
}

const assistantTextAndToolCallWithOldMedia = {
  messages: [
    {
      id: 'interim-media-tool-1',
      role: 'assistant',
      timestamp: Date.now() + 2,
      content: [
        { type: 'text', text: '先生成新图喵\nMEDIA:/tmp/old-image.png' },
        { type: 'toolCall', name: 'exec', arguments: { command: 'generate new image' } },
      ],
    },
    {
      id: 'final-media-2',
      role: 'assistant',
      timestamp: Date.now() + 3,
      content: [{ type: 'text', text: '{"reply":"新图好了喵\nMEDIA:/tmp/new-image.png","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}' }],
    },
  ],
};
const noOldMediaLeakOutputs = collectAssistantOutputs(assistantTextAndToolCallWithOldMedia, 0);
if (noOldMediaLeakOutputs.some((item) => item.text.includes('/tmp/old-image.png'))) {
  throw new Error(`assistant tool-call MEDIA text leaked as deliverable output: ${JSON.stringify(noOldMediaLeakOutputs)}`);
}
if (!noOldMediaLeakOutputs.some((item) => item.output_type === 'assistant_interim' && item.text === '先生成新图喵')) {
  throw new Error(`assistant tool-call interim text was not preserved without MEDIA: ${JSON.stringify(noOldMediaLeakOutputs)}`);
}
if (!noOldMediaLeakOutputs.some((item) => item.text.includes('/tmp/new-image.png'))) {
  throw new Error(`final media reply was not delivered: ${JSON.stringify(noOldMediaLeakOutputs)}`);
}

const imageOutputs = collectAssistantOutputs(finalAssistantWithGeneratedImage, 0);
if (imageOutputs.length !== 1 || !imageOutputs[0].text.includes('图好了喵') || !imageOutputs[0].text.includes('MEDIA:/tmp/alyx-generated.png')) {
  throw new Error(`generated image output was not converted to MEDIA directive: ${JSON.stringify(imageOutputs)}`);
}
if (!imageOutputs[0].text.includes('"affinity"') || !imageOutputs[0].text.includes('"reply":"图好了喵\\nMEDIA:/tmp/alyx-generated.png"')) {
  throw new Error(`generated image output did not preserve JSON affinity metadata: ${JSON.stringify(imageOutputs)}`);
}

const toolImageOutputs = collectAssistantOutputs(toolImageThenFinalJson, 0);
if (!toolImageOutputs.some((item) => item.text.includes('审计流失败主人') && item.text.includes('MEDIA:/tmp/tool-output-cat.jpg'))) {
  throw new Error(`image_generate tool output image should be attached to final reply: ${JSON.stringify(toolImageOutputs)}`);
}
if (!toolImageOutputs.some((item) => item.text.includes('"affinity"'))) {
  throw new Error(`tool output final JSON reply lost affinity metadata: ${JSON.stringify(toolImageOutputs)}`);
}

const staleToolLogOutputs = collectAssistantOutputs(toolLogWithStaleInboundMediaThenFinalJson, 0);
if (!staleToolLogOutputs.some((item) => item.text.includes('审计流失败主人')) || staleToolLogOutputs.some((item) => item.text.includes('/home/leon/.openclaw/media/inbound/'))) {
  throw new Error(`tool log media path leaked into final reply: ${JSON.stringify(staleToolLogOutputs)}`);
}

const gatewayErrorOutputs = collectAssistantOutputs(gatewayInjectedAuthRefreshError, 0);
if (gatewayErrorOutputs.length !== 0) {
  throw new Error(`gateway-injected auth refresh error leaked as QQMA reply: ${JSON.stringify(gatewayErrorOutputs)}`);
}

const calls = [];
const agentCalls = [];
const flow = await runFlow(async (method, params) => {
  calls.push(method);
  if (method === 'agent') agentCalls.push(params);
  if (method === 'sessions.get') return { messages: [] };
  if (method === 'agent') return { runId: 'run-submit-only-1' };
  throw new Error(`unexpected method ${method}`);
}, { session_key: 'agent:qqmanageragent:test-submit', message: '标记48条近似匹配', timeout_seconds: 5, model: 'openai/gpt-5.6-luna' });

if (!flow.replySuppressed || flow.runId !== 'run-submit-only-1') {
  throw new Error(`submit-only runFlow did not suppress immediate reply: ${JSON.stringify(flow)}`);
}

if (calls.includes('agent.wait')) {
  throw new Error('submit-only runFlow still called agent.wait');
}

if (calls.includes('sessions.get')) {
  throw new Error(`submit-only runFlow still called redundant sessions.get: ${JSON.stringify(calls)}`);
}

if (!flow.profile?.rpc_timings?.session_precheck_skipped || flow.profile?.rpc_timings?.session_precheck_skip_reason !== 'submit_only') {
  throw new Error(`submit-only runFlow did not record canonical precheck skip: ${JSON.stringify(flow.profile)}`);
}

if (agentCalls.some((params) => params.provider || params.model)) {
  throw new Error(`runFlow forwarded unauthorized provider/model override: ${JSON.stringify(agentCalls)}`);
}

const visibleReplyCalls = [];
await runFlow(async (method, params) => {
  if (method === 'sessions.get') return { messages: [] };
  if (method === 'agent') {
    visibleReplyCalls.push(params);
    return { runId: 'run-visible-reply-1' };
  }
  throw new Error(`unexpected method ${method}`);
}, {
  session_key: 'agent:qqmanageragent:test-visible-reply',
  message: '需要工具的 QQMA 请求',
  timeout_seconds: 5,
  source_reply_delivery_mode: 'message_tool_only',
});

if (visibleReplyCalls[0]?.sourceReplyDeliveryMode !== 'message_tool_only') {
  throw new Error(`runFlow did not forward sourceReplyDeliveryMode: ${JSON.stringify(visibleReplyCalls)}`);
}

console.log('OK: QQMA worker submit-only and mirror extraction verified');
