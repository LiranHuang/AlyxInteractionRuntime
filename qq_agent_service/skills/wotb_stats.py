from __future__ import annotations

"""Compatibility alias for the WOTB plugin runtime.

Canonical implementation: plugins.wotb.runtime.
Remove this shim after legacy qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.wotb.runtime')
sys.modules[__name__] = _runtime
