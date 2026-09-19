#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory


SCRIPT = Path(__file__).with_name("restart_qqagent_windows.py")
SPEC = importlib.util.spec_from_file_location("restart_qqagent_windows", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def main() -> int:
    report = MODULE._parse_report("notice\n\ufeff" + '''{
      "restart_evidence": {
        "new_main_pids": [123],
        "new_worker_pids": [456],
        "health_after_restart": [
          {"name": "qqagent", "ok": true},
          {"name": "qqagent-worker", "ok": true}
        ]
      }
    }''')
    summary = MODULE._summary(report)
    assert summary["ok"] is True
    assert summary["qqagent_new_pids"] == [123]
    assert summary["worker_new_pids"] == [456]

    unhealthy = MODULE._summary({
        "restart_evidence": {
            "new_main_pids": [123],
            "new_worker_pids": [456],
            "health_after_restart": [
                {"name": "qqagent", "ok": True},
                {"name": "qqagent-worker", "ok": False},
            ],
        },
    })
    assert unhealthy["ok"] is False

    command = MODULE._command(powershell="powershell.exe", health_timeout_seconds=30)
    assert command.count("-RunRestart") == 1
    assert command.count("-HealthTimeoutSeconds") == 1
    assert "restart_qqagent.ps1" not in " ".join(command)
    assert "restart_qqagent_worker.ps1" not in " ".join(command)
    assert command[command.index("-File") + 1].endswith("verify_qqagent_windows_runtime.ps1")

    repo_root = SCRIPT.parents[1]
    main_restart = (repo_root / "deploy/windows/restart_qqagent.ps1").read_text(encoding="utf-8")
    verifier = (repo_root / "deploy/windows/verify_qqagent_windows_runtime.ps1").read_text(encoding="utf-8")
    shell_restart = (repo_root / "scripts/restart.sh").read_text(encoding="utf-8")
    shell_status = (repo_root / "scripts/status.sh").read_text(encoding="utf-8")
    broker_installer = (repo_root / "deploy/windows/install_restart_broker.ps1").read_text(encoding="utf-8")
    assert "app.main:app" in main_restart
    assert "qq_agent_service.app.main:app" not in main_restart
    assert "app\\.main:app" in verifier
    assert "qq_agent_service\\.app\\.main:app" not in verifier
    assert "--transport broker" in shell_restart
    assert "systemctl" not in shell_restart
    assert "verify_qqagent_windows_runtime.ps1" in shell_status
    assert "systemctl" not in shell_status
    assert not (repo_root / "deploy/systemd/qqagent.service").exists()
    assert not (repo_root / "deploy/systemd/qqagent-worker.service").exists()
    assert not (repo_root / "deploy/wsl/start_qqagent_worker.sh").exists()
    assert "Stop-QQAgentProcessByMatch 'qqagent_restart_broker\\.py'" in broker_installer

    with TemporaryDirectory() as temp_dir:
        original_requests = MODULE.BROKER_REQUESTS
        try:
            MODULE.BROKER_REQUESTS = Path(temp_dir) / "requests"
            nonce, request_path = MODULE._broker_request(health_timeout_seconds=30, broker_timeout_seconds=90)
            request = __import__("json").loads(request_path.read_text(encoding="utf-8"))
            assert request["nonce"] == nonce
            assert request["action"] == "restart_qqagent_pair"
            assert request["schema_version"] == 1
            assert request["health_timeout_seconds"] == 30
        finally:
            MODULE.BROKER_REQUESTS = original_requests
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
