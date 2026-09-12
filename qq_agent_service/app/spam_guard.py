from __future__ import annotations

"""Temporary compatibility alias for the moderation spam-guard runtime.

Canonical owner: plugins.moderation.spam_guard.
Remove after all external qq_agent_service.app imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.moderation.spam_guard')
sys.modules[__name__] = _runtime
