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
    { role: 'toolResult', content: [{ type: 'text', text: 'tool output' }] },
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

const execSavedImageThenFinalJson = {
  messages: [
    { role: 'assistant', timestamp: Date.now() - 500, content: [{ type: 'toolCall', name: 'exec', arguments: {} }] },
    {
      role: 'toolResult',
      timestamp: Date.now() - 200,
      toolName: 'exec',
      content: [{
        type: 'text',
        text: 'Submitting image generation: alibaba/wan-2.6/text-to-image\nCompleted in 6s\nSaved: /home/leon/OpenClawWorkspaces/QQManagerAgent/skills/nsfw-image/output/generated-cat.png (1710.5 KB)\n\nDone! 1 image(s) saved.',
      }],
    },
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
if (outputs.length !== 2 || !outputs[0].text.includes('好的主人，猫猫开始动工！') || !outputs[1].text.includes('审计流失败主人')) {
  throw new Error(`mirror output collection failed: ${JSON.stringify(outputs)}`);
}
if (outputs[0].text.includes('toolCall') || outputs[0].text.includes('arguments')) {
  throw new Error(`mirror progress output leaked tool call internals: ${JSON.stringify(outputs)}`);
}
if (!outputs[1].text.includes('"affinity"')) {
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

const execSavedImageOutputs = collectAssistantOutputs(execSavedImageThenFinalJson, 0);
const execSavedImagePath = '/home/leon/OpenClawWorkspaces/QQManagerAgent/skills/nsfw-image/output/generated-cat.png';
if (!execSavedImageOutputs.some((item) => item.text.includes('审计流失败主人') && item.text.includes(`MEDIA:${execSavedImagePath}`))) {
  throw new Error(`exec Saved: image path was not attached to final reply: ${JSON.stringify(execSavedImageOutputs)}`);
}
if (!execSavedImageOutputs.some((item) => item.text.includes('"affinity"') && item.text.includes(`MEDIA:${execSavedImagePath}`))) {
  throw new Error(`exec Saved: image path was not merged into JSON reply with affinity metadata: ${JSON.stringify(execSavedImageOutputs)}`);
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
