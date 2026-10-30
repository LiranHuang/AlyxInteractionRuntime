from __future__ import annotations

import importlib.util
import json
import os
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "air_instance_secrets.py"
SPEC = importlib.util.spec_from_file_location("air_instance_secrets", MODULE_PATH)
assert SPEC and SPEC.loader
secrets_owner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(secrets_owner)


def snowluma_fixture(webhook: str = "old-webhook", api: str = "old-api") -> dict:
    return {
        "networks": {
            "httpServers": [
                {"host": "127.0.0.1", "port": 13001, "accessToken": api},
                {"host": "127.0.0.1", "port": 13002, "accessToken": api},
            ],
            "httpClients": [
                {"url": f"http://127.0.0.1:18912/api/v1/webhooks/snowluma?token={webhook}&source=qq"},
            ],
        },
    }


def expect_error(callback, expected: str) -> None:
    try:
        callback()
    except secrets_owner.SecretContractError as exc:
        assert str(exc) == expected
    else:
        raise AssertionError(expected)


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary_directory:
        root = Path(temporary_directory) / "alyx"
        root.mkdir()
        snowluma = Path(temporary_directory) / "snowluma.json"
        snowluma.write_text(json.dumps(snowluma_fixture()), encoding="utf-8")
        old_env = os.environ.get("AIR_DSH_ALYX_TOKEN")
        os.environ["AIR_DSH_ALYX_TOKEN"] = "mcp-token-0123456789abcdef01234567"
        try:
            receipt = secrets_owner.migrate(root, snowluma, "AIR_DSH_ALYX_TOKEN")
        finally:
            if old_env is None:
                os.environ.pop("AIR_DSH_ALYX_TOKEN", None)
            else:
                os.environ["AIR_DSH_ALYX_TOKEN"] = old_env
        assert receipt["migrated"] is True
        assert set(receipt["fingerprints"]) == set(secrets_owner.SECRET_KEYS)
        raw = (root / "secrets.env").read_text(encoding="utf-8")
        assert "mcp-token-0123456789abcdef01234567" in raw
        expect_error(lambda: secrets_owner.migrate(root, snowluma, "AIR_DSH_ALYX_TOKEN"), "instance_secret_file_already_exists")

        assert secrets_owner.validate(root, snowluma)["valid"] is True
        snowluma.write_text(json.dumps(snowluma_fixture("drifted-webhook", "drifted-api")), encoding="utf-8")
        expect_error(lambda: secrets_owner.validate(root, snowluma), "snowluma_credential_projection_mismatch")
        projection = secrets_owner.project(root, snowluma)
        assert projection["changed"] is True
        assert secrets_owner.project(root, snowluma)["changed"] is False
        assert secrets_owner.validate(root, snowluma)["valid"] is True

        expect_error(lambda: secrets_owner.rotate(root, snowluma, "ROTATE:wrong"), "explicit_rotation_confirmation_required")
        before = secrets_owner.validate(root)["fingerprints"]
        rotated = secrets_owner.rotate(root, snowluma, f"ROTATE:{root.name}")
        after = secrets_owner.validate(root, snowluma)["fingerprints"]
        assert rotated["rotated"] is True and rotated["restart_required"] is True
        assert before != after == rotated["fingerprints"]

        (root / "secrets.env").write_text("ALYX_MCP_TOKEN=only-one\n", encoding="utf-8")
        expect_error(lambda: secrets_owner.validate(root), "instance_secret_file_incomplete")
    print("OK: AIR instance secrets have one persistent owner and explicit rotation")


if __name__ == "__main__":
    main()
