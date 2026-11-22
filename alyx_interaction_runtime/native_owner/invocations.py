from __future__ import annotations

import uuid
from typing import Any, Callable, Mapping

from .store import NativeTaskStore


class DurableToolInvoker:
    """Persist tool intent before effects and never replay an uncertain effect."""

    def __init__(self, store: NativeTaskStore, task_id: str, owner: str, claim_epoch: int) -> None:
        self.store = store
        self.task_id = task_id
        self.owner = owner
        self.claim_epoch = claim_epoch

    def __call__(
        self, tool_call_id: str, tool_name: str, arguments: dict[str, Any],
        execute: Callable[[], Mapping[str, Any]],
    ) -> Mapping[str, Any]:
        record = self.store.begin_tool_invocation(
            self.task_id, self.owner, self.claim_epoch, tool_call_id, tool_name, arguments,
            invocation_id=str(uuid.uuid4()),
        )
        if record["state"] == "SUCCEEDED":
            return dict(record["result"] or {})
        if not record.get("_new"):
            raise RuntimeError("tool_invocation_outcome_unknown")
        from plugins.arsenal.arsenal_session_lifecycle import bootstrap_process_identity
        self.store.record_executor(record['invocation_id'], bootstrap_process_identity())
        try:
            result = execute()
        except Exception as exc:
            self.store.finish_tool_invocation(record["invocation_id"], "UNKNOWN", error=f"{exc.__class__.__name__}: {exc}")
            raise
        if not isinstance(result, Mapping):
            self.store.finish_tool_invocation(record["invocation_id"], "UNKNOWN", error="non_mapping_tool_result")
            raise RuntimeError("tool_result_object_required")
        self.store.finish_tool_invocation(record["invocation_id"], "SUCCEEDED", result=result)
        return dict(result)
