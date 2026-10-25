from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_qqbot_config_template_has_no_token_literal() -> None:
    config = yaml.safe_load((ROOT / "config" / "qqbot_adapter.yaml").read_text(encoding="utf-8"))
    assert config["inbound"]["token"] == ""


def test_qqbot_config_path_has_one_environment_owner(tmp_path: Path) -> None:
    external = tmp_path / "qqbot-adapter.yaml"
    external.write_text("enabled: false\n", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["ALYX_RUNTIME_QQBOT_CONFIG_PATH"] = str(external)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from app.adapters.qqbot_adapter import CONFIG_PATH;"
                "from qq_agent_service.app.config_service import get_qqbot_adapter_config_path;"
                "assert CONFIG_PATH == get_qqbot_adapter_config_path();"
                "print(CONFIG_PATH)"
            ),
        ],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert Path(result.stdout.strip()) == external.resolve()
    config_service_source = (ROOT / "qq_agent_service/app/config_service.py").read_text(encoding="utf-8")
    assert "QQAGENT_QQBOT_CONFIG_PATH" not in config_service_source
