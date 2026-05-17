import { extractReply, agentWaitIsTerminal, replyLooksNonFinal, runFlow } from '../qq_agent_service/node_helpers/openclaw_gateway_worker.js';

const interimAssistantWithToolCall = {
  messages: [{
    role: 'assistant',
    content: [
      { type: 'thinking', thinking: 'internal working notes' },
      { type: 'text', text: '好的主人，猫猫开始动工！' },
      { type: 'toolCall', id: 'call_1', name: 'exec', arguments: {} },
    ],
  }],
};

const finalAssistantJson = {
  messages: [{
    role: 'assistant',
    content: [{
      type: 'text',
      text: '{"reply":"审计流失败主人！","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}',
    }],
  }],
};

const mixedTranscript = {
  messages: [
    ...interimAssistantWithToolCall.messages,
    { role: 'toolResult', content: [{ type: 'text', text: 'tool output' }] },
    ...finalAssistantJson.messages,
  ],
};

const leaked = extractReply(interimAssistantWithToolCall);
if (leaked !== '') {
  throw new Error(`interim assistant with toolCall leaked as reply: ${leaked}`);
}

if (!extractReply(finalAssistantJson).includes('审计流失败主人')) {
  throw new Error('final assistant JSON reply was not extracted');
}

if (!extractReply(mixedTranscript).includes('审计流失败主人')) {
  throw new Error('latest final assistant reply was not selected from mixed transcript');
}

if (agentWaitIsTerminal({ status: 'ok', livenessState: 'working' })) {
  throw new Error('working agent.wait response was treated as terminal');
}

if (!agentWaitIsTerminal({ status: 'ok', livenessState: 'completed' })) {
  throw new Error('completed agent.wait response was not treated as terminal');
}



if (!replyLooksNonFinal('好的主人，猫猫开始动工！')) {
  throw new Error('known non-final working acknowledgement was not classified as non-final');
}

if (replyLooksNonFinal('{"is_valid":true,"subgroup":"HHC-B","progress":"7/10","completed_rewards":7,"total_rewards":10}')) {
  throw new Error('final JSON parse result was incorrectly classified as non-final');
}

const calls = [];
const interimFlow = await runFlow(async (method, params) => {
  calls.push(method);
  if (method === 'sessions.get') return { messages: [] };
  if (method === 'agent') return { runId: 'run-interim-1' };
  if (method === 'agent.wait') {
    return {
      status: 'running',
      livenessState: 'working',
      payloads: [{ role: 'assistant', type: 'message_output', text: '好嘞！猫猫把那48条近似匹配中HHC军团的都标上～', timestamp: Date.now() }],
    };
  }
  throw new Error(`unexpected method ${method}`);
}, { session_key: 'agent:qqmanageragent:test-interim', message: '标记48条近似匹配', timeout_seconds: 5 });

if (interimFlow.replyKind !== 'interim') {
  throw new Error(`non-final short reply was not returned as interim: ${interimFlow.replyKind}`);
}

if (!interimFlow.deferredRelay || interimFlow.deferredRelay.session_key !== 'agent:qqmanageragent:test-interim') {
  throw new Error('interim reply did not carry deferred relay metadata');
}

if (!interimFlow.reply.includes('48条近似匹配')) {
  throw new Error(`interim reply text was not preserved: ${interimFlow.reply}`);
}

console.log('OK: QQMA worker reply extraction verified');
