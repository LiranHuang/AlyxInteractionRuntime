# Weekly Legion Report Plugin

Owns weekly legion progress uploads, QQMA screenshot validation, status summaries, report generation, forwarding, and merit settlement.

The canonical implementation lives in `plugins.weekly_legion_report.runtime`. The former skill import path was removed after caller migration.

Runtime state remains under `alyx_interaction_runtime/state/weekly_reports` so the Stage 9 migration does not fork existing weekly report metadata or generated assets.
