from __future__ import annotations

"""Temporary compatibility alias for the Summarize plugin runtime.

Canonical owner: plugins.summarize.runtime.
Remove after all external qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.summarize.runtime')
sys.modules[__name__] = _runtime
