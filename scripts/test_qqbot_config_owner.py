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
    openclaw = tmp_path / "openclaw.json"
    openclaw.write_text("{}\n", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["ALYX_QQBOT_CONFIG_PATH"] = str(external)
    env["OPENCLAW_CONFIG_PATH"] = str(openclaw)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from app.adapters.qqbot_adapter import load_qqbot_adapter_config;"
                "from alyx_interaction_runtime.app.config_service import get_qqbot_adapter_config_path;"
                "assert get_qqbot_adapter_config_path().name == 'qqbot-adapter.yaml';"
                "assert load_qqbot_adapter_config() == {'enabled': False};"
                "print(get_qqbot_adapter_config_path())"
            ),
        ],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert Path(result.stdout.strip()) == external.resolve()
    config_service_source = (ROOT / "alyx_interaction_runtime/app/config_service.py").read_text(encoding="utf-8")
    assert "ALYX_QQBOT_CONFIG_PATH" not in config_service_source
    assert "ALYX_RUNTIME_QQBOT_CONFIG_PATH" not in config_service_source
