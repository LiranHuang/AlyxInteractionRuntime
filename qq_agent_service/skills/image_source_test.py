from __future__ import annotations

"""Temporary compatibility alias for the Image Source Test plugin runtime.

Canonical owner: plugins.image_source_test.runtime.
Remove after all external qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.image_source_test.runtime')
sys.modules[__name__] = _runtime
