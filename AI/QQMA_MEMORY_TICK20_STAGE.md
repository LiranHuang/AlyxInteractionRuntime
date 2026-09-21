# QQMA Memory Tick-20 Current Stage

- Stage goal: replace time/random proactive topic ticks and legacy group L2 activation with one per-group stream: every 20 unique non-Alyx group messages form one durable batch; that exact batch triggers one proactive tick and one L2 summarizer extraction.
- Continuation base: commit `ad352e219b9a68a9bdeb02b16c35b108839fda43`.
- Canonical owners: inbound group capture in `app/main.py`; durable scheduling/state and L2 drain in `plugins/proactive/runtime.py`; tick payload prompt path in `qqma_memory_v2/assemble_qqma_tick_memory_prompt.py` and `openclaw_persistent_backend.py`; L2 extraction in `qqma_memory_v2/build_l2_memory.py`.
- True target surface: group-scoped proactive tick and group L2 activation only.
- Required behavior: count unique messages per group; exclude Alyx/bot messages; retain exact ordered 20-message batches across restart; inject all 20 into `【临时记忆】` even if old/previously prompt-consumed; trigger L2 summarizer on exactly the same 20 message IDs; never cross groups; do not lose or duplicate a batch on submit/build failure; expose batch id, boundaries, statuses, and retries.
- Activation replacement: retire the random 15–30 minute group topic-probe trigger, the five-message group recent L2 trigger, and model-final direct-mention group L2 trigger. Preserve private-chat memory behavior unless separately changed.
- Current-message coverage: hook after canonical group recent-memory capture so plugin-handled, mentioned, observed, text, sticker, and image-reference messages are eligible when safely recorded; duplicate call paths must collapse by message id.
- Tick contract: use the existing proactive tick task/session/delivery route; add explicit batch metadata rather than a parallel bot/session; no automatic forced reply—QQMA may still choose topic action, POKE, or NO_REPLY after reading the batch.
- L2 contract: use existing summarizer and quality gates with the exact 20 source IDs; no lexical fallback, no second L2 owner, no L2/L3 schema rewrite.
- Protected boundaries: `【临时记忆】` remains the canonical L1 title; no changes to ordinary mention reply policy, moderation executor, outbound delivery, private memory triggers, or group-memory write safety filters.
- Verification: deterministic tests for 19/20/40 boundaries, ordering, Alyx exclusion, duplicate IDs, cross-group isolation, restart recovery, tick failure retry, L2 failure retry, exact batch parity between prompt and L2, legacy group trigger retirement, and no lost messages while a prior batch is pending.
- Lifecycle: replace or archive this anchor after owner acceptance of the deployed stage.
