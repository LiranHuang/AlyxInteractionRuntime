from __future__ import annotations

"""Temporary compatibility alias for the proactive plugin runtime.

Canonical owner: plugins.proactive.runtime.
Remove after all external qq_agent_service.app imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.proactive.runtime')
sys.modules[__name__] = _runtime
