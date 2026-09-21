# Stage Anchor: Weekly Report Upstream/Reply Error Fix

- **Objective:** Make the weekly report path fail closed when the OpenClaw Gateway/QQMA upstream is unavailable, preserve the terminal assistant JSON after long tool-activity backlogs, and prevent summary-failure image sends or stale-report reuse.
- **Continuation base SHA:** `ccf8cbb79774bbafe346826b85bef4c023e82522` (`main`, clean canonical baseline supplied by requester).
- **Real target surface:** `plugins/weekly_legion_report/runtime.py`; `qq_agent_service/app/model_backend.py`; `qq_agent_service/app/openclaw_persistent_backend.py`; `qq_agent_service/node_helpers/openclaw_gateway_worker.js`.
- **Forbidden replacement surface:** `BASELINE.md` and its historical baseline semantics; alternate legacy/CLI/model paths; Gateway configuration, schedulers, deployment, and external services.
- **Allowed support surface:** Task-scoped regression tests under `scripts/` and this anchor under `AI/`; no credentials, runtime service state, or generated production artifacts.
- **Protection boundary:** Work only in isolated worktree `fix/weekly-2026w39-errors`; no merge, push, deploy, restart, Gateway/config changes, or edits outside the task-owned source/test paths and this anchor.
- **Owner:** b22 executor; parent/requester agent retains integration and acceptance ownership.
- **Progress:** Third follow-up tightens the persistent-server retry boundary: exhausted transport retries fail closed after two worker calls, bypassing presence/session recovery, while explicit contract/business error types override ECONNREFUSED text; regression coverage and full related checks are in progress.
- **Status:** In progress; the third follow-up is implemented in this worktree and pending parent review/acceptance.
- **Cleanup:** Remove this stage anchor and task-only changes if the parent rejects or abandons the stage; otherwise retain it with the final commit reference until integration is complete, then archive/remove per parent direction.
- **Reference:** Requester-provided canonical baseline and read-only baseline note on 2026-09-21; branch `fix/weekly-2026w39-errors`.
