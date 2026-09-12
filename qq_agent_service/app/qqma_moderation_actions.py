from __future__ import annotations

"""Temporary compatibility alias for the moderation action runtime.

Canonical owner: plugins.moderation.actions.
Remove after all external qq_agent_service.app imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.moderation.actions')
sys.modules[__name__] = _runtime
