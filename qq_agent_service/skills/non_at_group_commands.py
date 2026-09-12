from __future__ import annotations

"""Temporary compatibility alias for the non-at business runtime.

Canonical owner: plugins.non_at_business.runtime.
Remove after all external qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.non_at_business.runtime')
sys.modules[__name__] = _runtime
