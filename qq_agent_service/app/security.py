from __future__ import annotations

import logging
import os
import re
from pathlib import Path
import yaml

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_SAFE_ROOT = BASE_DIR
CONFIG_PATH = BASE_DIR / "config/config.yaml"
CONFIG = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


def _load_safe_root() -> str:
    configured = ""
    try:
        configured = str((CONFIG or {}).get("safe_root", "") or "").strip()
        if configured:
            candidate = Path(configured).expanduser().resolve()
            if candidate == DEFAULT_SAFE_ROOT.resolve() and candidate.is_dir():
                return str(candidate) + "/"
            logger.warning("configured_safe_root_not_current_service_root: %s", configured)
        else:
            logger.info("configured_safe_root_missing_using_fallback")
    except Exception as exc:
        logger.warning("configured_safe_root_load_failed: %s", exc)
    return str(DEFAULT_SAFE_ROOT.resolve()) + "/"


SAFE_ROOT = _load_safe_root()


def ensure_safe_path(path: str) -> str:
    real = os.path.realpath(path)
    safe_root_real = os.path.realpath(SAFE_ROOT)
    if real == safe_root_real or real.startswith(safe_root_real + os.sep):
        return real
    raise PermissionError("Access denied")


def safe_join(*parts: str) -> str:
    return ensure_safe_path(str(Path(SAFE_ROOT).joinpath(*parts)))


def should_refuse(text: str) -> bool:
    lowered = (text or "").lower()
    for pattern in CONFIG.get("deny_patterns", []):
        if str(pattern).lower() in lowered:
            return True
    path_like = any(token in lowered for token in ('../', '/home/', '/etc/', '/proc/', '/var/', '.openclaw', '.ssh', '.env'))
    file_like = bool(re.search(r'\b[\w.-]+\.(?:ya?ml|json|toml|ini|conf|env|log|db|sqlite)\b', lowered))
    read_like = any(token in lowered for token in ('读取', '打开', '查看', '显示', 'cat ', 'read ', 'open '))
    if path_like or (file_like and read_like):
        return True
    return False


def refusal_reply() -> str:
    return str(CONFIG.get("refusal_reply", "我不能访问或透露本机环境信息。"))
