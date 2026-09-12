from __future__ import annotations

"""Temporary compatibility alias for the join-workflows card-rename runtime.

Canonical owner: plugins.join_workflows.card_rename.
Remove after all external qq_agent_service.skills imports are retired.
"""

from importlib import import_module
import sys

_runtime = import_module('plugins.join_workflows.card_rename')
sys.modules[__name__] = _runtime
