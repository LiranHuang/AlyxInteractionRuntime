# QQMA ClawHub Fallback Suppression

- Status: active
- Base revision: `253965410c5a1f674359ff0c4acb8dc836717134`
- Goal: prevent OpenClaw ClawHub no-match infrastructure text from being delivered as QQMA user-visible replies.
- Reproduction: a QQMA `message` tool call containing incidental `clawhub.query` can persist `No official ClawHub plugin match was returned for “…”` as a `delivery-mirror` assistant output; the QQMA session mirror currently forwards it to QQ.
- True target: `qq_agent_service/app/qqma_session_mirror.py` at the transcript-output classification seam.
- Allowed support: focused mirror regression tests and a narrowly named audit event.
- Forbidden substitute: suppressing all interim replies, matching broad English/plugin text, or changing unrelated outbound behavior.
- Acceptance: empty and non-empty variants of the exact ClawHub no-match fallback advance/dedupe the output without any QQ send or terminal run completion; normal interim and final outputs retain current delivery behavior.
- Lifecycle: stage artifact; mark completed after canonical merge and runtime verification.
