from __future__ import annotations

"""Temporary compatibility alias for the Join Request Admin plugin runtime.

Canonical owner: plugins.join_request_admin.runtime.
Remove after all external qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.join_request_admin.runtime')
sys.modules[__name__] = _runtime
