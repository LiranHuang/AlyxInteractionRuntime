from __future__ import annotations

# Compatibility alias for callers that still import qq_agent_service.skills.weekly_legion_report.
# The canonical implementation moved to plugins.weekly_legion_report.runtime during Stage 9 deep migration.
import sys

from plugins.weekly_legion_report import runtime as _runtime

sys.modules[__name__] = _runtime
