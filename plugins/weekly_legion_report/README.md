# Weekly Legion Report Plugin

Owns weekly legion progress uploads, QQMA screenshot validation, status summaries, report generation, forwarding, and merit settlement.

The canonical implementation lives in `plugins.weekly_legion_report.runtime`. The old `qq_agent_service.skills.weekly_legion_report` module is kept as a compatibility alias for scripts and tests that still import the skill path.

Runtime state remains under `qq_agent_service/state/weekly_reports` so the Stage 9 migration does not fork existing weekly report metadata or generated assets.
