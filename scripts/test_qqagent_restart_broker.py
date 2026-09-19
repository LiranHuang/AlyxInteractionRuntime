#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import json
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory


SCRIPT = Path(__file__).with_name("qqagent_restart_broker.py")
SPEC = importlib.util.spec_from_file_location("qqagent_restart_broker", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def main() -> int:
    with TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        nonce = uuid.uuid4().hex
        request = {
            "schema_version": 1,
            "action": "restart_qqagent_pair",
            "nonce": nonce,
            "expires_at_epoch": time.time() + 60,
            "health_timeout_seconds": 999,
        }
        request_path = root / f"{nonce}.json"
        request_path.write_text(json.dumps(request), encoding="utf-8")
        parsed = MODULE._load_request(request_path)
        assert parsed["health_timeout_seconds"] == 120

        request["action"] = "run_arbitrary_command"
        request_path.write_text(json.dumps(request), encoding="utf-8")
        try:
            MODULE._load_request(request_path)
        except ValueError as exc:
            assert str(exc) == "unsupported_action"
        else:
            raise AssertionError("arbitrary action was accepted")

        request["action"] = "restart_qqagent_pair"
        request["expires_at_epoch"] = time.time() - 1
        request_path.write_text(json.dumps(request), encoding="utf-8")
        try:
            MODULE._load_request(request_path)
        except ValueError as exc:
            assert str(exc) == "request_expired_or_unbounded"
        else:
            raise AssertionError("expired request was accepted")

    summary = MODULE._extract_summary('notice\n{"ok":true,"qqagent_new_pids":[1]}')
    assert summary["ok"] is True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
