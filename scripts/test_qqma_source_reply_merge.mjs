import { collectAssistantOutputs, mergeAssistantOutputs } from '../alyx_interaction_runtime/node_helpers/openclaw_gateway_worker.js';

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

const terminalSourceEvent = {
  id: 'source-reply:terminal-1',
  text: '{"reply":"终回复喵。"}',
  timestamp_ms: 1787526403977,
  run_id: 'run-terminal-1',
  tool_call_id: '',
  role: 'assistant',
  output_type: 'assistant_final',
};
const [terminalTranscriptDuplicate] = collectAssistantOutputs({
  messages: [{
    id: 'transcript:terminal-1',
    role: 'assistant',
    runId: 'run-terminal-1',
    timestamp: 1787526403978,
    content: [{ type: 'text', text: terminalSourceEvent.text }],
  }],
}, 0);
if (terminalTranscriptDuplicate?.output_type !== 'assistant_final') {
  throw new Error(`collector did not classify terminal assistant output: ${JSON.stringify(terminalTranscriptDuplicate)}`);
}
const terminalTranscriptSameTextOtherRun = {
  ...terminalTranscriptDuplicate,
  id: 'transcript:terminal-other-run',
  run_id: 'run-terminal-2',
};
const terminalMerged = mergeAssistantOutputs(
  [terminalSourceEvent],
  [terminalTranscriptDuplicate, terminalTranscriptSameTextOtherRun],
  20,
);
if (
  terminalMerged.length !== 2 ||
  terminalMerged[0]?.id !== terminalSourceEvent.id ||
  terminalMerged[1]?.id !== terminalTranscriptSameTextOtherRun.id
) {
  throw new Error(`terminal source/transcript dedupe failed: ${JSON.stringify(terminalMerged)}`);
}

console.log(JSON.stringify({ ok: true, merged_count: merged.length, merged_without_tool_call_id_count: mergedWithoutToolCallId.length, terminal_merged_count: terminalMerged.length }));
