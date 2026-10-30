from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import yaml


SECRET_FILENAME = "secrets.env"
SECRET_KEYS = (
    "ALYX_MCP_TOKEN",
    "ALYX_SNOWLUMA_WEBHOOK_TOKEN",
    "ALYX_SNOWLUMA_API_TOKEN",
)


class SecretContractError(RuntimeError):
    pass


def _resolve_host_path(value: str, *, platform: str = os.name) -> Path:
    raw = str(value).strip()
    match = re.fullmatch(r"([A-Za-z]):\\(.*)", raw)
    if platform != "nt" and match:
        return Path("/mnt") / match.group(1).lower() / Path(match.group(2).replace("\\", "/"))
    return Path(raw).expanduser()


def _parse_secret_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise SecretContractError("instance_secret_file_missing")
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise SecretContractError("instance_secret_file_invalid")
        key, value = line.split("=", 1)
        if key not in SECRET_KEYS or key in values or not value or value != value.strip() or any(char.isspace() for char in value):
            raise SecretContractError("instance_secret_file_invalid")
        values[key] = value
    if tuple(values) != SECRET_KEYS or set(values) != set(SECRET_KEYS):
        raise SecretContractError("instance_secret_file_incomplete")
    if len(values["ALYX_MCP_TOKEN"]) < 24:
        raise SecretContractError("instance_secret_mcp_token_too_short")
    return values


def _parse_instance_environment(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise SecretContractError("instance_environment_missing")
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise SecretContractError("instance_environment_invalid")
        key, value = line.split("=", 1)
        if not key or key in values or not value or value != value.strip():
            raise SecretContractError("instance_environment_invalid")
        values[key] = value
    return values


def _render_secret_file(values: dict[str, str]) -> str:
    return "".join(f"{key}={values[key]}\n" for key in SECRET_KEYS)


def _protect_secret_file(path: Path) -> None:
    if os.name != "nt":
        path.chmod(0o600)
        return
    principal = getpass.getuser()
    result = subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"{principal}:(F)", "/grant:r", "SYSTEM:(F)"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SecretContractError("instance_secret_acl_failed")


def _atomic_write(path: Path, payload: str, *, protect: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if protect:
            _protect_secret_file(temporary)
        os.replace(temporary, path)
        if protect:
            _protect_secret_file(path)
    finally:
        temporary.unlink(missing_ok=True)


def _snowluma_tokens(document: dict) -> tuple[str, str]:
    networks = document.get("networks")
    if not isinstance(networks, dict):
        raise SecretContractError("snowluma_config_invalid")
    api_tokens = {
        str(server.get("accessToken") or "").strip()
        for server in networks.get("httpServers", [])
        if isinstance(server, dict) and str(server.get("accessToken") or "").strip()
    }
    webhook_tokens: set[str] = set()
    for client in networks.get("httpClients", []):
        if not isinstance(client, dict):
            continue
        url = str(client.get("url") or "").strip()
        if "/api/v1/webhooks/snowluma" not in url:
            continue
        webhook_tokens.update(value for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True) if key == "token" and value)
    if len(api_tokens) != 1 or len(webhook_tokens) != 1:
        raise SecretContractError("snowluma_config_credential_ambiguous")
    return next(iter(webhook_tokens)), next(iter(api_tokens))


def _load_snowluma(path: Path) -> dict:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SecretContractError("snowluma_config_invalid") from exc
    if not isinstance(document, dict):
        raise SecretContractError("snowluma_config_invalid")
    return document


def _project_snowluma(document: dict, values: dict[str, str]) -> dict:
    projected = json.loads(json.dumps(document, ensure_ascii=False))
    networks = projected.get("networks")
    if not isinstance(networks, dict):
        raise SecretContractError("snowluma_config_invalid")
    server_count = 0
    for server in networks.get("httpServers", []):
        if isinstance(server, dict):
            server["accessToken"] = values["ALYX_SNOWLUMA_API_TOKEN"]
            server_count += 1
    client_count = 0
    for client in networks.get("httpClients", []):
        if not isinstance(client, dict):
            continue
        raw_url = str(client.get("url") or "").strip()
        if "/api/v1/webhooks/snowluma" not in raw_url:
            continue
        parsed = urlsplit(raw_url)
        query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key != "token"]
        query.append(("token", values["ALYX_SNOWLUMA_WEBHOOK_TOKEN"]))
        client["url"] = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))
        client_count += 1
    if server_count == 0 or client_count == 0:
        raise SecretContractError("snowluma_config_projection_target_missing")
    return projected


def _write_snowluma(path: Path, document: dict) -> None:
    _atomic_write(path, json.dumps(document, ensure_ascii=False, indent=2) + "\n")


def _fingerprints(values: dict[str, str]) -> dict[str, dict[str, int | str]]:
    return {
        key: {"sha256_12": hashlib.sha256(value.encode("utf-8")).hexdigest()[:12], "length": len(value)}
        for key, value in values.items()
    }


def migrate(instance_root: Path, snowluma_config: Path, mcp_token_env: str) -> dict:
    secret_path = instance_root / SECRET_FILENAME
    if secret_path.exists():
        raise SecretContractError("instance_secret_file_already_exists")
    if not mcp_token_env or not mcp_token_env.replace("_", "A").isalnum() or not mcp_token_env[0].isalpha():
        raise SecretContractError("dsh_mcp_token_environment_name_invalid")
    mcp_token = str(os.environ.get(mcp_token_env) or "").strip()
    if len(mcp_token) < 24 or any(char.isspace() for char in mcp_token):
        raise SecretContractError("dsh_mcp_token_unavailable")
    document = _load_snowluma(snowluma_config)
    webhook_token, api_token = _snowluma_tokens(document)
    values = {
        "ALYX_MCP_TOKEN": mcp_token,
        "ALYX_SNOWLUMA_WEBHOOK_TOKEN": webhook_token,
        "ALYX_SNOWLUMA_API_TOKEN": api_token,
    }
    _atomic_write(secret_path, _render_secret_file(values), protect=True)
    return {"migrated": True, "secret_file": str(secret_path), "fingerprints": _fingerprints(values)}


def project(instance_root: Path, snowluma_config: Path) -> dict:
    values = _parse_secret_file(instance_root / SECRET_FILENAME)
    current = _load_snowluma(snowluma_config)
    projected = _project_snowluma(current, values)
    if projected != current:
        _write_snowluma(snowluma_config, projected)
    return {"projected": True, "changed": projected != current, "fingerprints": _fingerprints(values)}


def validate(instance_root: Path, snowluma_config: Path | None = None) -> dict:
    values = _parse_secret_file(instance_root / SECRET_FILENAME)
    if snowluma_config is not None:
        webhook_token, api_token = _snowluma_tokens(_load_snowluma(snowluma_config))
        if webhook_token != values["ALYX_SNOWLUMA_WEBHOOK_TOKEN"] or api_token != values["ALYX_SNOWLUMA_API_TOKEN"]:
            raise SecretContractError("snowluma_credential_projection_mismatch")
    return {"valid": True, "fingerprints": _fingerprints(values)}


def preflight(instance_root: Path, instance_environment: Path) -> dict:
    settings = _parse_instance_environment(instance_environment)
    required = ("ALYX_INBOUND_ADAPTER", "ALYX_DSH_PROFILE_CONFIG_HOST", "ALYX_DSH_INSTANCE_ID")
    if any(not str(settings.get(key) or "").strip() or "replace-with" in str(settings.get(key)).lower() for key in required):
        raise SecretContractError("instance_consumer_binding_incomplete")
    dsh_profile_config = _resolve_host_path(settings["ALYX_DSH_PROFILE_CONFIG_HOST"]).resolve()
    dsh_instance_id = settings["ALYX_DSH_INSTANCE_ID"].strip()
    values = _parse_secret_file(instance_root / SECRET_FILENAME)
    snowluma_bound = settings["ALYX_INBOUND_ADAPTER"].strip().lower() == "snowluma"
    if snowluma_bound:
        raw_snowluma_config = str(settings.get("ALYX_SNOWLUMA_CONFIG_HOST") or "").strip()
        if not raw_snowluma_config or "replace-with" in raw_snowluma_config.lower():
            raise SecretContractError("instance_consumer_binding_incomplete")
        validate(instance_root, _resolve_host_path(raw_snowluma_config).resolve())
    try:
        patch = yaml.safe_load(dsh_profile_config.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise SecretContractError("dsh_profile_config_invalid") from exc
    if not isinstance(patch, list):
        raise SecretContractError("dsh_profile_config_invalid")
    native = [entry for entry in patch if isinstance(entry, dict) and entry.get("id") == "air-dsh-native" and entry.get("disabled") is not True]
    if len(native) != 1:
        raise SecretContractError("dsh_native_adapter_binding_missing")
    config = native[0].get("config")
    instances = config.get("instances") if isinstance(config, dict) else None
    binding = instances.get(dsh_instance_id) if isinstance(instances, dict) else None
    if not isinstance(binding, dict):
        raise SecretContractError("dsh_instance_binding_missing")
    token_file = _resolve_host_path(str(binding.get("tokenFile") or ""))
    if (
        not token_file.is_absolute()
        or token_file.resolve() != (instance_root / SECRET_FILENAME).resolve()
        or binding.get("tokenKey") != "ALYX_MCP_TOKEN"
        or binding.get("tokenEnv") is not None
    ):
        raise SecretContractError("dsh_instance_secret_binding_mismatch")
    return {"valid": True, "consumers": {"air": True, "dsh": True, "snowluma": snowluma_bound}, "fingerprints": _fingerprints(values)}


def rotate(instance_root: Path, snowluma_config: Path, confirmation: str) -> dict:
    instance_name = instance_root.resolve().name
    if confirmation != f"ROTATE:{instance_name}":
        raise SecretContractError("explicit_rotation_confirmation_required")
    secret_path = instance_root / SECRET_FILENAME
    old_values = _parse_secret_file(secret_path)
    old_snowluma = _load_snowluma(snowluma_config)
    new_values = {key: secrets.token_urlsafe(32) for key in SECRET_KEYS}
    projected = _project_snowluma(old_snowluma, new_values)
    try:
        _atomic_write(secret_path, _render_secret_file(new_values), protect=True)
        _write_snowluma(snowluma_config, projected)
    except Exception:
        _atomic_write(secret_path, _render_secret_file(old_values), protect=True)
        _write_snowluma(snowluma_config, old_snowluma)
        raise
    return {"rotated": True, "restart_required": True, "fingerprints": _fingerprints(new_values)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage the single persistent secret source for one AIR instance.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("migrate", "project", "validate", "preflight", "fingerprint", "rotate"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("--instance-root", type=Path, required=True)
        if command in {"migrate", "project", "rotate"}:
            subparser.add_argument("--snowluma-config", type=Path, required=True)
        elif command == "validate":
            subparser.add_argument("--snowluma-config", type=Path)
        elif command == "preflight":
            subparser.add_argument("--instance-env", type=Path, required=True)
        if command == "rotate":
            subparser.add_argument("--confirm", required=True)
        if command == "migrate":
            subparser.add_argument("--mcp-token-env", required=True)
    args = parser.parse_args()
    try:
        if args.command == "migrate":
            result = migrate(args.instance_root.resolve(), args.snowluma_config.resolve(), args.mcp_token_env)
        elif args.command == "project":
            result = project(args.instance_root.resolve(), args.snowluma_config.resolve())
        elif args.command == "validate":
            result = validate(args.instance_root.resolve(), args.snowluma_config.resolve() if args.snowluma_config else None)
        elif args.command == "preflight":
            result = preflight(args.instance_root.resolve(), args.instance_env.resolve())
        elif args.command == "fingerprint":
            result = validate(args.instance_root.resolve())
        else:
            result = rotate(args.instance_root.resolve(), args.snowluma_config.resolve(), args.confirm)
    except SecretContractError as exc:
        parser.error(str(exc))
    print(json.dumps({"ok": True, **result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
