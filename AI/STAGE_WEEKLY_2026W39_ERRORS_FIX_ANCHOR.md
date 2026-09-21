# Stage Anchor: Weekly Report Upstream/Reply Error Fix

- **Objective:** Make the weekly report path fail closed when the OpenClaw Gateway/QQMA upstream is unavailable, preserve the terminal assistant JSON after long tool-activity backlogs, and prevent summary-failure image sends or stale-report reuse.
- **Continuation base SHA:** `ccf8cbb79774bbafe346826b85bef4c023e82522` (`main`, clean canonical baseline supplied by requester).
- **Real target surface:** `plugins/weekly_legion_report/runtime.py`; `qq_agent_service/app/model_backend.py`; `qq_agent_service/app/openclaw_persistent_backend.py`; `qq_agent_service/node_helpers/openclaw_gateway_worker.js`.
- **Forbidden replacement surface:** `BASELINE.md` and its historical baseline semantics; alternate legacy/CLI/model paths; Gateway configuration, schedulers, deployment, and external services.
- **Allowed support surface:** Task-scoped regression tests under `scripts/` and this anchor under `AI/`; no credentials, runtime service state, or generated production artifacts.
- **Protection boundary:** Work only in isolated worktree `fix/weekly-2026w39-errors`; no merge, push, deploy, restart, Gateway/config changes, or edits outside the task-owned source/test paths and this anchor.
- **Owner:** b22 executor; parent/requester agent retains integration and acceptance ownership.
- **Progress:** Final code candidate `c5145da` passed independent verification. The branch then absorbed refreshed canonical `main@a700746` in merge candidate `3c7bd10`; cross-regression verification passed with both Arsenal hardening and weekly reliability semantics preserved.
- **Status:** Accepted for fast-forward canonical integration; post-merge verification remains required before this stage is complete.
- **Cleanup:** If canonical integration or post-merge verification fails, retain this anchor as the active repair record and continue from the isolated branch. After canonical integration passes, mark this anchor archived and remove the task worktree under the repository worktree policy.
- **Reference:** Original continuation base `ccf8cbb79774bbafe346826b85bef4c023e82522`; refreshed canonical `a700746d6d3860536fde34e3fda3723f9536653a`; branch `fix/weekly-2026w39-errors`; accepted code candidate `c5145da`; verified merge candidate `3c7bd10`.
