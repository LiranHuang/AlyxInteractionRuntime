"""Compatibility alias for the canonical help plugin runtime."""

from importlib import import_module
import sys

_runtime = import_module('plugins.help.runtime')
sys.modules[__name__] = _runtime
