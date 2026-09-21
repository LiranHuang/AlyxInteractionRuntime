# Stage Anchor: Weekly Report Upstream/Reply Error Fix

- **Objective:** Make the weekly report path fail closed when the OpenClaw Gateway/QQMA upstream is unavailable, preserve the terminal assistant JSON after long tool-activity backlogs, and prevent summary-failure image sends or stale-report reuse.
- **Continuation base SHA:** `ccf8cbb79774bbafe346826b85bef4c023e82522` (`main`, clean canonical baseline supplied by requester).
- **Real target surface:** `plugins/weekly_legion_report/runtime.py`; `qq_agent_service/app/model_backend.py`; `qq_agent_service/app/openclaw_persistent_backend.py`; `qq_agent_service/node_helpers/openclaw_gateway_worker.js`.
- **Forbidden replacement surface:** `BASELINE.md` and its historical baseline semantics; alternate legacy/CLI/model paths; Gateway configuration, schedulers, deployment, and external services.
- **Allowed support surface:** Task-scoped regression tests under `scripts/` and this anchor under `AI/`; no credentials, runtime service state, or generated production artifacts.
- **Protection boundary:** Work only in isolated worktree `fix/weekly-2026w39-errors`; no merge, push, deploy, restart, Gateway/config changes, or edits outside the task-owned source/test paths and this anchor.
- **Owner:** b22 executor; parent/requester agent retains integration and acceptance ownership.
- **Progress:** Final code candidate `c5145da` passed independent verification, absorbed refreshed `main@a700746` without semantic conflict, and was fast-forwarded to canonical `main@06bcd9c`. Post-merge task and cross-regression checks passed. One unrelated NapCat album transport test observed runtime-state sensitivity in the canonical checkout; it passes at the same merged commit in a clean checkout and does not touch the weekly repair surface.
- **Status:** Archived; the weekly reliability repair is integrated and verified. This file is historical evidence, not an active stage owner.
- **Cleanup:** Remove the isolated task worktree after this archival update reaches canonical main. Retain the branch only if repository policy requires review history; otherwise it may be deleted after worktree removal.
- **Reference:** Original continuation base `ccf8cbb79774bbafe346826b85bef4c023e82522`; refreshed canonical `a700746d6d3860536fde34e3fda3723f9536653a`; accepted code candidate `c5145da`; verified integration `06bcd9c6bcb5b8dd0790fd669255833cd8c32dc5`.
