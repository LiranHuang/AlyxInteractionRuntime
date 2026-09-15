import { mergeAssistantOutputs } from '../qq_agent_service/node_helpers/openclaw_gateway_worker.js';

const eventOutput = {
  id: 'source-reply:event-1',
  text: '收到，先发短回复喵。',
  timestamp_ms: 1787526399638,
  run_id: 'run-live-1',
  tool_call_id: 'call-live-1',
  role: 'assistant',
  output_type: 'assistant_interim',
};
const transcriptDuplicate = {
  id: 'transcript:event-1',
  text: eventOutput.text,
  timestamp_ms: 1787526403978,
  run_id: 'run-live-1',
  tool_call_id: 'call-live-1',
  role: 'toolResult',
  output_type: 'assistant_interim',
};
const finalOutput = {
  id: 'transcript:final-1',
  text: '{"reply":"终回复喵。"}',
  timestamp_ms: 1787526403981,
  run_id: 'run-live-1',
  role: 'assistant',
  output_type: 'assistant_final',
};
const merged = mergeAssistantOutputs([eventOutput], [transcriptDuplicate, finalOutput], 20);
if (merged.length !== 2 || merged[0]?.id !== eventOutput.id || merged[1]?.id !== finalOutput.id) {
  throw new Error(`source reply/transcript dedupe failed: ${JSON.stringify(merged)}`);
}

const eventWithoutToolCallId = {
  ...eventOutput,
  id: 'source-reply:event-without-tool-call-id',
  tool_call_id: '',
  text: '我先处理一下喵。',
};
const transcriptDuplicateWithoutToolCallId = {
  ...transcriptDuplicate,
  id: 'transcript:event-without-tool-call-id',
  tool_call_id: '',
  text: '我先处理一下喵。',
};
const mergedWithoutToolCallId = mergeAssistantOutputs(
  [eventWithoutToolCallId],
  [transcriptDuplicateWithoutToolCallId, finalOutput],
  20,
  { knownSourceReplies: [eventWithoutToolCallId] },
);
if (
  mergedWithoutToolCallId.length !== 2 ||
  mergedWithoutToolCallId[0]?.id !== eventWithoutToolCallId.id ||
  mergedWithoutToolCallId[1]?.id !== finalOutput.id
) {
  throw new Error(`source reply text dedupe failed: ${JSON.stringify(mergedWithoutToolCallId)}`);
}

console.log(JSON.stringify({ ok: true, merged_count: merged.length, merged_without_tool_call_id_count: mergedWithoutToolCallId.length }));
