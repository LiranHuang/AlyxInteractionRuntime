from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

_DEFAULT_DB = Path(__file__).resolve().parents[2] / "state" / "native_owner.sqlite3"
_SUPPORTED_TASK_TYPES = frozenset({"arsenal_catalog_update_dispatch", "qqma_recharge_dispatch"})


def validate_payload_identity(payload: Mapping[str, Any], task_type: str, task_id: str, business_id: str) -> None:
    if task_type not in _SUPPORTED_TASK_TYPES:
        raise ValueError("unsupported_task_type")
    if payload.get("task_type") != task_type:
        raise ValueError("native_payload_task_type_mismatch")
    content = payload.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("native_task_prompt_required")
    facts = payload.get("source_facts")
    bootstrap = task_type == 'qqma_recharge_dispatch' and payload.get('native_initialize') is True
    if (not isinstance(facts, list) or not facts) and not bootstrap:
        raise ValueError("native_task_source_facts_required")
    if facts is not None and not isinstance(facts, list):
        raise ValueError("native_task_source_facts_required")
    for fact in facts or []:
        if not isinstance(fact, Mapping) or not str(fact.get("path") or "").strip():
            raise ValueError("native_task_source_fact_path_required")
        path = Path(str(fact["path"])).expanduser()
        if not path.is_file():
            raise ValueError("native_task_source_fact_unreadable")
    if task_type == "arsenal_catalog_update_dispatch":
        if str(payload.get("run_id") or "") != task_id or business_id != task_id:
            raise ValueError("native_catalog_identity_mismatch")
    elif str(payload.get("task_id") or "") != task_id or str(payload.get("source_order_id") or "") != business_id:
        raise ValueError("native_recharge_identity_mismatch")


def native_owner_db_path() -> Path:
    raw = str(os.environ.get("ALYX_NATIVE_OWNER_DB") or "").strip()
    return Path(raw).expanduser().resolve() if raw else _DEFAULT_DB
