"""Compatibility alias for the canonical farm rendering module."""

from importlib import import_module
import sys

_runtime = import_module('plugins.farm.render')
sys.modules[__name__] = _runtime
