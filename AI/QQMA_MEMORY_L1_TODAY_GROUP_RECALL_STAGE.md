# QQMA Memory L1 Current Stage

- Stage goal: extend Nomic recall to raw group-memory entries from the current calendar day and current QQ group, then inject selected results into L1 【短期记忆】.
- Continuation base: commit `00d76ce19e46d17b489df5b7d2cff07b89fd10ec`; existing Nomic-only embedding owner in `qqma_memory_v2/build_l2_memory.py`; L1 packet owner in `qqma_memory_v2/build_l1_packet.py`; prompt owner in `qqma_memory_v2/assemble_qqma_memory_prompt.py`.
- True target surface: L1 packet construction and its existing front-prompt temporary-memory section.
- Forbidden substitutes: L2/【稳定记忆】 injection, L3/【长期记忆】 injection, full-history group recall, cross-group recall, lexical fallback, duplicate parallel memory service, or runtime-only patch outside Git.
- Allowed support surfaces: existing `group_memory.py` parser/path owner, existing Nomic embedding helper, focused memory-v2 tests, and audit/diagnostic metadata.
- Required behavior: current group only; current local day only; bounded candidates and prompt budget; current message excluded; dedupe against existing user/group recent L1 entries; Nomic unavailability degrades without blocking QQMA.
- Protected boundaries: no changes to L2/L3 schemas, retention, memory write policy, session routing, or unrelated plugins.
- Lifecycle: this anchor is a stage artifact owned by QQAgent memory-v2 maintenance; archive or replace it when this stage is accepted or superseded.
