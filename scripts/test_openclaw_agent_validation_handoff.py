from __future__ import annotations

import json
import tempfile
from pathlib import Path

from scripts.ensure_openclaw_agent_validation_handoff import (
    PARENT_ANCHOR,
    PARENT_PATCHED,
    PARENT_POST_ANCHOR,
    PARENT_POST_PATCHED,
    SUPPORTED_VERSION,
    WORKER_CHANNEL_ANCHOR,
    WORKER_CHANNEL_PATCHED,
    WORKER_FACTS_ANCHOR,
    WORKER_FACTS_PATCHED,
    WORKER_RECEIVE_ANCHOR,
    WORKER_RECEIVE_PATCHED,
    ensure_agent_validation_handoff,
)


def _fixture(package_dir: Path, version: str = SUPPORTED_VERSION) -> tuple[Path, Path]:
    dist = package_dir / "dist"
    worker_dir = dist / "state"
    worker_dir.mkdir(parents=True)
    (package_dir / "package.json").write_text(
        json.dumps({"name": "openclaw", "version": version}),
        encoding="utf-8",
    )
    parent = dist / "openclaw-agent-execution-fixture.mjs"
    parent.write_text(
        f"before\n{PARENT_ANCHOR}middle\n{PARENT_POST_ANCHOR}after\n",
        encoding="utf-8",
    )
    worker = worker_dir / "openclaw-agent-execution.worker.js"
    worker.write_text(
        f"before\n{WORKER_CHANNEL_ANCHOR}one\n{WORKER_FACTS_ANCHOR}two\n{WORKER_RECEIVE_ANCHOR}after\n",
        encoding="utf-8",
    )
    return parent, worker


def test_patch_is_atomic_idempotent_and_version_bound() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        package_dir = Path(tmp)
        parent, worker = _fixture(package_dir)

        first = ensure_agent_validation_handoff(package_dir)
        assert first["ok"] is True and first["changed"] is True
        parent_source = parent.read_text(encoding="utf-8")
        worker_source = worker.read_text(encoding="utf-8")
        assert parent_source.count(PARENT_PATCHED) == 1
        assert parent_source.count(PARENT_POST_PATCHED) == 1
        assert worker_source.count(WORKER_CHANNEL_PATCHED) == 1
        assert worker_source.count(WORKER_FACTS_PATCHED) == 1
        assert worker_source.count(WORKER_RECEIVE_PATCHED) == 1
        assert len(first["backups"]) == 2
        assert all(Path(path).exists() for path in first["backups"])

        second = ensure_agent_validation_handoff(package_dir)
        assert second["ok"] is True and second["changed"] is False
        assert second["backups"] == []


def test_patch_rejects_unknown_version() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        package_dir = Path(tmp)
        _fixture(package_dir, "2099.1.0")
        try:
            ensure_agent_validation_handoff(package_dir)
        except RuntimeError as exc:
            assert str(exc) == "unsupported_openclaw_agent_validation_handoff_version_2099.1.0"
        else:
            raise AssertionError("unknown OpenClaw versions must fail closed")
