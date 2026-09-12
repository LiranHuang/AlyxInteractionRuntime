from __future__ import annotations

# Compatibility alias for callers that still import qq_agent_service.skills.team_match.
# The canonical implementation moved to plugins.team_match.runtime during Stage 9 deep migration.
import sys

from plugins.team_match import runtime as _runtime

sys.modules[__name__] = _runtime
