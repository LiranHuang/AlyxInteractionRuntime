from __future__ import annotations

"""Temporary compatibility alias for the Farm plugin runtime.

Canonical owner: plugins.farm.runtime.
Remove after all external qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.farm.runtime')
sys.modules[__name__] = _runtime
