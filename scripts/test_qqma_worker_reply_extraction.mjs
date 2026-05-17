import { extractReply, agentWaitIsTerminal, replyLooksNonFinal } from '../qq_agent_service/node_helpers/openclaw_gateway_worker.js';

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

console.log('OK: QQMA worker reply extraction verified');
