# Stage Anchor: Weekly Report Upstream/Reply Error Fix

- **Objective:** Make the weekly report path fail closed when the OpenClaw Gateway/QQMA upstream is unavailable, preserve the terminal assistant JSON after long tool-activity backlogs, and prevent summary-failure image sends or stale-report reuse.
- **Continuation base SHA:** `ccf8cbb79774bbafe346826b85bef4c023e82522` (`main`, clean canonical baseline supplied by requester).
- **Real target surface:** `plugins/weekly_legion_report/runtime.py`; `qq_agent_service/app/model_backend.py`; `qq_agent_service/app/openclaw_persistent_backend.py`; `qq_agent_service/node_helpers/openclaw_gateway_worker.js`.
- **Forbidden replacement surface:** `BASELINE.md` and its historical baseline semantics; alternate legacy/CLI/model paths; Gateway configuration, schedulers, deployment, and external services.
- **Allowed support surface:** Task-scoped regression tests under `scripts/` and this anchor under `AI/`; no credentials, runtime service state, or generated production artifacts.
- **Protection boundary:** Work only in isolated worktree `fix/weekly-2026w39-errors`; no merge, push, deploy, restart, Gateway/config changes, or edits outside the task-owned source/test paths and this anchor.
- **Owner:** b22 executor; parent/requester agent retains integration and acceptance ownership.
- **Progress:** Fifth follow-up makes explicit non-transport server error types terminal before health probing, subprocess fallback, retry, session rebind, system presence, or default-session recovery; fallback-enabled contract/business regressions now assert one server call, zero subprocess/rebind calls, and preserved structured error types. Related pytest, archived-session runner, compile, Node syntax, and diff checks pass.
- **Status:** Ready for parent review/acceptance; the fifth follow-up is implemented and verified in this worktree.
- **Cleanup:** Remove this stage anchor and task-only changes if the parent rejects or abandons the stage; otherwise retain it with the final commit reference until integration is complete, then archive/remove per parent direction.
- **Reference:** Requester-provided canonical baseline and read-only baseline note on 2026-09-21; branch `fix/weekly-2026w39-errors`.
