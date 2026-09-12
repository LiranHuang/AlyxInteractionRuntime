from __future__ import annotations

"""Temporary compatibility alias for the Ping plugin runtime.

Canonical owner: plugins.ping.runtime.
Remove after all external qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.ping.runtime')
sys.modules[__name__] = _runtime
