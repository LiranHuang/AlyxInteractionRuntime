from __future__ import annotations

"""Temporary compatibility alias for the join-workflows welcome runtime.

Canonical owner: plugins.join_workflows.welcome.
Remove after all external qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.join_workflows.welcome')
sys.modules[__name__] = _runtime
