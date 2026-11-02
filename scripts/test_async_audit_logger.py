import json
import time
from pathlib import Path

from alyx_interaction_runtime.app import audit_logger


def test_audit_enqueue_is_nonblocking_and_flushes_in_order(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "audit.jsonl"
    monkeypatch.setattr(audit_logger, "AUDIT_PATH", path)
    monkeypatch.setattr(audit_logger, "_AUDIT_PROCESS_LOCK_PATH", tmp_path / "audit.lock")

    started = time.perf_counter()
    for index in range(200):
        audit_logger.audit("probe", index=index, token="secret")
    enqueue_seconds = time.perf_counter() - started

    assert enqueue_seconds < 0.5
    assert audit_logger.flush_audit()
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    probes = [row for row in rows if row["event_type"] == "probe"]
    assert [row["payload"]["index"] for row in probes] == list(range(200))
    assert all(row["payload"]["token"] == "[REDACTED]" for row in probes)
    assert audit_logger.audit_status()["last_error"] == ""


def test_rotation_flushes_queued_records_before_rotating(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "audit.jsonl"
    monkeypatch.setattr(audit_logger, "AUDIT_PATH", path)
    monkeypatch.setattr(audit_logger, "_AUDIT_PROCESS_LOCK_PATH", tmp_path / "audit.lock")
    monkeypatch.setattr(audit_logger, "_AUDIT_MAX_BYTES", 1024 * 1024)
    monkeypatch.setattr(audit_logger, "_AUDIT_BACKUP_COUNT", 2)

    audit_logger.audit("before_rotation", value="kept")
    assert audit_logger.rotate_audit_log_if_needed() is False
    assert "before_rotation" in path.read_text(encoding="utf-8")
