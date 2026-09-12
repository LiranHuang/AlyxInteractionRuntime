from __future__ import annotations

"""Temporary compatibility alias for the Pocket Palou plugin runtime.

Canonical owner: plugins.pocket_palou.runtime.
Remove after all external qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.pocket_palou.runtime')
sys.modules[__name__] = _runtime
