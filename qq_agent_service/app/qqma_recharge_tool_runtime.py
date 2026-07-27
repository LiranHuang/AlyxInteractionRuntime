from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

QQAGENT_ROOT = Path(__file__).resolve().parents[2]
RECHARGE_TOOL_PATH = QQAGENT_ROOT / 'scripts' / 'qqma_recharge_tool.py'
_TOOL_MODULE: Any = None


def load_recharge_tool_module() -> Any:
    global _TOOL_MODULE
    if _TOOL_MODULE is not None:
        return _TOOL_MODULE
    spec = importlib.util.spec_from_file_location('qqma_recharge_tool_runtime', RECHARGE_TOOL_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError('qqma_recharge_tool.py not found')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _TOOL_MODULE = module
    return module


def run_recharge_tool_action(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    module = load_recharge_tool_module()
    result = module.run(str(action or '').strip(), payload if isinstance(payload, dict) else {})
    if not isinstance(result, dict):
        raise RuntimeError('qqma_recharge_tool returned non-dict result')
    return result
