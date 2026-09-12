from __future__ import annotations

"""Temporary compatibility alias for the All Members Counter plugin runtime.

Canonical owner: plugins.all_members_counter.runtime.
Remove after all external qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.all_members_counter.runtime')
sys.modules[__name__] = _runtime
