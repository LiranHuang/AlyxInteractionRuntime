import { collectAssistantOutputs, extractReply, runFlow } from '../qq_agent_service/node_helpers/openclaw_gateway_worker.js';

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

const toolImageThenFinalJson = {
  messages: [
    { role: 'assistant', timestamp: Date.now() - 500, content: [{ type: 'toolCall', name: 'image_generate', arguments: {} }] },
    { role: 'toolResult', timestamp: Date.now() - 200, content: [{ type: 'image', path: '/tmp/tool-output-cat.jpg', mimeType: 'image/jpeg' }] },
    ...finalAssistantJson.messages,
  ],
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
if (outputs.length !== 3 || !outputs[0].text.includes('好的主人，猫猫开始动工！') || outputs[1].output_type !== 'tool_activity' || !outputs[2].text.includes('审计流失败主人')) {
  throw new Error(`mirror output collection failed: ${JSON.stringify(outputs)}`);
}

const outputsWithFallbackRun = collectAssistantOutputs(mixedTranscript, 0, { activeRunIds: ['run-submit-only-1'] });
if (outputsWithFallbackRun.length !== 3 || outputsWithFallbackRun.some((item) => item.run_id !== 'run-submit-only-1')) {
  throw new Error(`active run id was not preserved for assistant/tool outputs: ${JSON.stringify(outputsWithFallbackRun)}`);
}

const outputsWithAmbiguousFallbackRun = collectAssistantOutputs(mixedTranscript, 0, { activeRunIds: ['run-a', 'run-b'] });
if (outputsWithAmbiguousFallbackRun.some((item) => item.run_id)) {
  throw new Error(`ambiguous active run ids should not be guessed: ${JSON.stringify(outputsWithAmbiguousFallbackRun)}`);
}
if (outputs[0].text.includes('toolCall') || outputs[0].text.includes('arguments')) {
  throw new Error(`mirror progress output leaked tool call internals: ${JSON.stringify(outputs)}`);
}
if (outputs[1].text !== 'NO_REPLY') {
  throw new Error(`tool activity marker should be silent: ${JSON.stringify(outputs)}`);
}
if (!outputs[2].text.includes('"affinity"')) {
  throw new Error(`mirror output lost QQMA affinity metadata: ${JSON.stringify(outputs)}`);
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
  throw new Error(`tool output image was not attached to final reply: ${JSON.stringify(toolImageOutputs)}`);
}
if (!toolImageOutputs.some((item) => item.text.includes('"affinity"') && item.text.includes('MEDIA:/tmp/tool-output-cat.jpg'))) {
  throw new Error(`tool output image path was not merged into JSON reply with affinity metadata: ${JSON.stringify(toolImageOutputs)}`);
}

const calls = [];
const agentCalls = [];
const flow = await runFlow(async (method, params) => {
  calls.push(method);
  if (method === 'agent') agentCalls.push(params);
  if (method === 'sessions.get') return { messages: [] };
  if (method === 'agent') return { runId: 'run-submit-only-1' };
  throw new Error(`unexpected method ${method}`);
}, { session_key: 'agent:qqmanageragent:test-submit', message: '标记48条近似匹配', timeout_seconds: 5, model: 'openai/gpt-5.4-mini' });

if (!flow.replySuppressed || flow.runId !== 'run-submit-only-1') {
  throw new Error(`submit-only runFlow did not suppress immediate reply: ${JSON.stringify(flow)}`);
}

if (calls.includes('agent.wait')) {
  throw new Error('submit-only runFlow still called agent.wait');
}

if (agentCalls.some((params) => params.provider || params.model)) {
  throw new Error(`runFlow forwarded unauthorized provider/model override: ${JSON.stringify(agentCalls)}`);
}

console.log('OK: QQMA worker submit-only and mirror extraction verified');
