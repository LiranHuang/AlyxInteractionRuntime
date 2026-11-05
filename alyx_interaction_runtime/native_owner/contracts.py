from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping

TASK_TYPES = frozenset({"arsenal_catalog_update_dispatch", "qqma_recharge_dispatch"})
TERMINAL_STATES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED", "HELD_AMBIGUOUS"})
TERMINAL_RECEIPT_CONTRACT = "arsenal.recharge_terminal.v1"


def canonical_json(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def payload_hash(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _required_text(value: object, name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{name}_required")
    return text


@dataclass(frozen=True)
class NativeTaskSpec:
    task_id: str
    task_type: str
    business_id: str
    dispatch_id: str
    payload: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "task_id", _required_text(self.task_id, "task_id"))
        object.__setattr__(self, "business_id", _required_text(self.business_id, "business_id"))
        object.__setattr__(self, "dispatch_id", _required_text(self.dispatch_id, "dispatch_id"))
        if self.task_type not in TASK_TYPES:
            raise ValueError("unsupported_task_type")
        if not isinstance(self.payload, Mapping):
            raise ValueError("payload_object_required")

    @property
    def payload_sha256(self) -> str:
        return payload_hash(self.payload)


@dataclass(frozen=True)
class NativeTerminalReceipt:
    task_id: str
    task_type: str
    business_id: str
    dispatch_id: str
    claim_epoch: int
    payload_sha256: str
    terminal_state: str
    result: Mapping[str, Any]
    evidence: Mapping[str, Any]
    contract: str = TERMINAL_RECEIPT_CONTRACT

    def __post_init__(self) -> None:
        for name in ("task_id", "business_id", "dispatch_id", "payload_sha256"):
            object.__setattr__(self, name, _required_text(getattr(self, name), name))
        # A corrupted or forward-version queue row must still be durably
        # rejectable. Unknown types can only produce a FAILED receipt; they can
        # never be reported as successful, cancelled, or ambiguous business work.
        if self.task_type not in TASK_TYPES and self.terminal_state != "FAILED":
            raise ValueError("unsupported_task_type")
        if self.terminal_state not in TERMINAL_STATES:
            raise ValueError("invalid_terminal_state")
        # Epoch zero is reserved for a pre-claim cancellation receipt.  A
        # queued task may need to be closed after its DSH turn has already
        # ended, and claiming it merely to manufacture a terminal generation
        # would falsely imply that model/tool execution began.
        if self.claim_epoch < 0:
            raise ValueError("invalid_claim_epoch")
        if self.contract != TERMINAL_RECEIPT_CONTRACT:
            raise ValueError("invalid_terminal_receipt_contract")
        if not isinstance(self.result, Mapping) or not isinstance(self.evidence, Mapping):
            raise ValueError("terminal_payload_object_required")

    def as_dict(self) -> dict[str, Any]:
        return {
            "contract": self.contract,
            "task_id": self.task_id,
            "task_type": self.task_type,
            "business_id": self.business_id,
            "dispatch_id": self.dispatch_id,
            "claim_epoch": self.claim_epoch,
            "payload_sha256": self.payload_sha256,
            "terminal_state": self.terminal_state,
            "result": dict(self.result),
            "evidence": dict(self.evidence),
        }
