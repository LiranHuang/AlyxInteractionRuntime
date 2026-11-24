from __future__ import annotations

import json
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def _compose() -> dict:
    return yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))


def _prepare_openclaw_env(monkeypatch, tmp_path) -> Path:
    path = tmp_path / "openclaw.json"
    if not path.exists():
        path.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(path))
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(exist_ok=True)
    (runtime_root / "alyx-runtime.runtime-config.yaml").write_text(
        "agent_runtime: {active_agent_id: qqmanageragent}\nmodel_backend: {mode: air_mcp}\n",
        encoding="utf-8",
    )
    (runtime_root / "alyx-runtime.bridge.yaml").write_text("trigger: {self_id: '10001'}\n", encoding="utf-8")
    (runtime_root / "snowluma.yaml").write_text("snowluma: {accounts: {default: {self_id: '10001'}}}\n", encoding="utf-8")
    (runtime_root / "plugins.yaml").write_text("plugins: []\n", encoding="utf-8")
    monkeypatch.setenv("ALYX_RUNTIME_ROOT", str(runtime_root))
    return path


def test_one_air_service_exposes_exactly_two_listeners() -> None:
    compose = _compose()
    assert set(compose["services"]) == {"air"}
    air = compose["services"]["air"]
    assert air["restart"] == "always"
    assert air["command"] == ["air"]
    assert air["environment"]["ALYX_MODEL_BACKEND_MODE"] == "air_mcp"
    assert air["environment"]["ALYX_SNOWLUMA_WEBHOOK_TOKEN"] == "${ALYX_SNOWLUMA_WEBHOOK_TOKEN:?set ALYX_SNOWLUMA_WEBHOOK_TOKEN for this AIR instance}"
    assert air["environment"]["ALYX_SNOWLUMA_API_TOKEN"] == "${ALYX_SNOWLUMA_API_TOKEN:?set ALYX_SNOWLUMA_API_TOKEN for this AIR instance}"
    assert "ALYX_SNOWLUMA_TOKEN" not in air["environment"]
    assert air["ports"] == [
        "${ALYX_INGRESS_BIND_HOST:-127.0.0.1}:${ALYX_INGRESS_HOST_PORT:-18910}:18910",
        "${ALYX_MCP_BIND_HOST:-127.0.0.1}:${ALYX_MCP_HOST_PORT:-18911}:18911",
    ]
    rendered = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    retired_reconciler = "account" + "_reconciler:"
    for obsolete in ("worker:", retired_reconciler, "depends_on:", "ALYX_GATEWAY_URL", "ALYX_WORKER_SESSION_KEY"):
        assert obsolete not in rendered


def test_container_has_one_runtime_owner() -> None:
    entrypoint = (ROOT / "deploy/docker/entrypoint.sh").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "exec python3 -m alyx_interaction_runtime.app.container_runtime" in entrypoint
    assert "air_mcp_token_required" in entrypoint
    assert "worker)" not in entrypoint
    assert "reconcile-account)" not in entrypoint
    assert "scripts.reconcile_snowluma_account --watch" not in entrypoint
    assert "EXPOSE 18910 18911" in dockerfile


def test_tracked_plugin_source_named_state_is_not_removed_from_image() -> None:
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert ".venv-native" in dockerignore.splitlines()
    assert "**/state" in dockerignore
    assert "!plugins/economy/state/" in dockerignore
    assert "!plugins/economy/state/**" in dockerignore
    assert (ROOT / "plugins/economy/state/asset_service.py").is_file()


def test_container_persists_instance_state_and_logs() -> None:
    compose = _compose()
    air = compose["services"]["air"]
    mounts = air["volumes"]
    expected = {
        "${ALYX_WINDOWS_FONT_ROOT_HOST:-C:/Windows/Fonts}:/mnt/c/Windows/Fonts:ro",
        "${ALYX_RUNTIME_ROOT_HOST:?set ALYX_RUNTIME_ROOT_HOST}:/opt/alyx/runtime:ro",
        "${ALYX_OPENCLAW_CONFIG_ROOT_HOST:?set ALYX_OPENCLAW_CONFIG_ROOT_HOST}:/opt/alyx/openclaw:ro",
        "${ALYX_STATE_ROOT_HOST:?set ALYX_STATE_ROOT_HOST}:/var/lib/alyx/state",
        "${ALYX_HOT_STATE_ROOT_HOST:?set ALYX_HOT_STATE_ROOT_HOST}:/var/lib/alyx/hot",
        "${ALYX_SERVICE_LOG_ROOT_HOST:?set ALYX_SERVICE_LOG_ROOT_HOST}:/var/log/alyx/service",
        "${ALYX_AUDIT_ROOT_HOST:?set ALYX_AUDIT_ROOT_HOST}:/var/log/alyx/audit",
        "${ALYX_MEDIA_ROOT_HOST:?set ALYX_MEDIA_ROOT_HOST}:/var/lib/alyx/media",
        "${ALYX_ARTIFACT_ROOT_HOST:?set ALYX_ARTIFACT_ROOT_HOST}:/var/lib/alyx/artifacts",
    }
    assert set(mounts) == expected
    assert "volumes" not in compose
    rendered = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "${" not in rendered.replace("${ALYX_", "")
    assert ":-./" not in rendered
    assert "ALYX_LEGACY_" not in rendered
    assert "ALYX_WINDOWS_REPO_ROOT" not in rendered
    assert "ALYX_WINDOWS_RUNTIME_ROOT" not in rendered
    assert "ALYX_RUNNER_REQUEST_ROOT" not in rendered
    assert "/opt/alyx/host-runtime" not in rendered
    assert "/var/lib/alyx/host-runner" not in rendered
    assert air["environment"]["ALYX_TASK_DB_PATH"] == "/var/lib/alyx/hot/air_tasks.sqlite3"
    assert air["environment"]["ALYX_AUDIT_PATH"] == "/var/log/alyx/audit/audit.jsonl"
    assert air["environment"]["ALYX_STATE_ROOT"] == "/var/lib/alyx/state"
    assert air["environment"]["ALYX_STATE_ROOT_HOST"] == "${ALYX_STATE_ROOT_HOST:?set ALYX_STATE_ROOT_HOST}"
    assert air["environment"]["ALYX_HOT_STATE_ROOT_HOST"] == "${ALYX_HOT_STATE_ROOT_HOST:?set ALYX_HOT_STATE_ROOT_HOST}"
    assert air["environment"]["ALYX_MEDIA_ROOT_HOST"] == "${ALYX_MEDIA_ROOT_HOST:?set ALYX_MEDIA_ROOT_HOST}"
    assert air["environment"]["ALYX_ARTIFACT_ROOT_HOST"] == "${ALYX_ARTIFACT_ROOT_HOST:?set ALYX_ARTIFACT_ROOT_HOST}"
    assert air["environment"]["ALYX_ECONOMY_STATE_DIR"] == "/var/lib/alyx/state/merit"
    assert air["environment"]["ALYX_SERVICE_LOG_ROOT"] == "/var/log/alyx/service"
    assert air["environment"]["ALYX_ARTIFACT_ROOT"] == "/var/lib/alyx/artifacts"


def test_hot_state_paths_are_environment_owned(monkeypatch, tmp_path) -> None:
    _prepare_openclaw_env(monkeypatch, tmp_path)
    from alyx_interaction_runtime.app import air_task_runtime, audit_logger

    task_path = tmp_path / "hot" / "tasks.sqlite3"
    audit_path = tmp_path / "audit" / "audit.jsonl"
    monkeypatch.setenv("ALYX_TASK_DB_PATH", str(task_path))
    monkeypatch.setenv("ALYX_AUDIT_PATH", str(audit_path))
    assert air_task_runtime.default_task_database_path() == task_path
    assert audit_logger.default_audit_path() == audit_path


def test_mcp_is_official_authenticated_and_not_a_private_dsh_protocol() -> None:
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    source = (ROOT / "alyx_interaction_runtime/app/air_mcp.py").read_text(encoding="utf-8")
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "mcp>=2,<3" in requirements
    assert "from mcp.server import MCPServer" in source
    assert 'streamable_http_path="/mcp"' in source
    assert "stateless_http=True" in source
    assert "ALYX_MCP_TOKEN" in source and "hmac.compare_digest" in source
    assert "AIR_DSH_TOKEN" not in source + compose
    assert not (ROOT / "compose.dsh.yaml").exists()


def test_retired_memory_plugin_is_not_shipped_or_configured() -> None:
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    plugin_config = (ROOT / "alyx_interaction_runtime/config/plugins.yaml").read_text(encoding="utf-8")
    template = ROOT / "release/alyx-runtime/templates/alyx-runtime.runtime-config.yaml.template"
    template_text = template.read_text(encoding="utf-8")
    assert "plugins/memory/" in dockerignore
    assert "module: plugins.memory" not in plugin_config
    assert "- name: memory" not in plugin_config
    assert "/state/plugins/memory" not in template_text
    assert "persona_state_root:" not in template_text
    assert "arsenal_knowledge_root:" in template_text
    assert "weekly_report_context_root:" in template_text
    trigger_plugin = (ROOT / "plugins/interaction_trigger/plugin.py").read_text(encoding="utf-8")
    trigger_runtime = (ROOT / "plugins/interaction_trigger/runtime.py").read_text(encoding="utf-8")
    assert "memory_service_provider" not in trigger_plugin
    assert "_MEMORY_SERVICE_PROVIDER" not in trigger_runtime
    assert "qqma_group_tick10_l2_" not in trigger_runtime


def test_selected_agent_owns_its_session_keys_and_model_policy(monkeypatch, tmp_path) -> None:
    import pytest
    path = _prepare_openclaw_env(monkeypatch, tmp_path)
    from alyx_interaction_runtime.app import config_service, qqma_session_routes

    path.write_text(json.dumps({"agents": {"entries": {
        "qqmanageragent": {"modelPolicy": {"allow": ["first/model"]}, "model": {"primary": "first/model"}},
        "leonyellow": {"modelPolicy": {"allow": ["second/model", "second/new"]}, "model": {"primary": "second/model"}},
    }}}), encoding="utf-8")
    monkeypatch.setattr(config_service, "OPENCLAW_CONFIG_PATH", path)
    agent = {"active_agent_id": "LeonYellow"}
    monkeypatch.setattr(config_service, "get_feature_config", lambda name: agent if name == "agent_runtime" else {})
    assert config_service.get_active_chat_agent_id() == "leonyellow"
    monkeypatch.setattr(config_service, "load_runtime_config", lambda: {})
    dependency_roots = config_service.get_external_dependency_roots()
    assert dependency_roots["memory_root"].parts[-4:] == ("agents", "leonyellow", "workspace", "memory")
    assert config_service.available_qqma_models() == ["second/model", "second/new"]
    assert config_service.set_qqma_primary_model("second/new")
    entries = json.loads(path.read_text(encoding="utf-8"))["agents"]["entries"]
    assert entries["leonyellow"]["model"]["primary"] == "second/new"
    assert entries["qqmanageragent"]["model"]["primary"] == "first/model"
    second = qqma_session_routes.session_key_for_route("group:12345")
    agent["active_agent_id"] = "qqmanageragent"
    first = qqma_session_routes.session_key_for_route("group:12345")
    assert second == "agent:leonyellow:qqbot:group:12345"
    assert first == "agent:qqmanageragent:qqbot:group:12345"
    agent["active_agent_id"] = "../escape"
    with pytest.raises(ValueError):
        config_service.get_active_chat_agent_id()


def test_snowluma_lifecycle_rejects_cross_account(monkeypatch, tmp_path) -> None:
    _prepare_openclaw_env(monkeypatch, tmp_path)
    from alyx_interaction_runtime.app import snowluma_account_lifecycle as lifecycle
    from alyx_interaction_runtime.app import snowluma_account_runtime

    state_path = tmp_path / "snowluma_active_account.json"
    monkeypatch.setattr(lifecycle, "STATE_PATH", state_path)
    monkeypatch.setattr(snowluma_account_runtime, "STATE_PATH", state_path)
    monkeypatch.setattr(lifecycle, "snowluma_connection", lambda: {
        "webui_base": "http://example.invalid",
        "onebot_base": "http://example.invalid",
        "configured_account_id": "10001",
        "access_token": "",
    })

    def own_probe(action, _payload, _timeout=5.0):
        return {"status": "ok", "data": {"user_id": "10001", "nickname": "bot"}} if action == "get_login_info" else {"status": "ok", "data": {"online": True, "good": True}}

    monkeypatch.setattr(lifecycle, "_action", own_probe)
    result = lifecycle.reconcile_once()
    assert result["api_ready"] is True and result["active_self_id"] == "10001"
    assert snowluma_account_runtime.validate_snowluma_inbound_account("10001")[0]
    assert not snowluma_account_runtime.validate_snowluma_inbound_account("10002")[0]

    def foreign_probe(action, _payload, _timeout=5.0):
        return {"status": "ok", "data": {"user_id": "10002"}} if action == "get_login_info" else {"status": "ok", "data": {"online": True, "good": True}}

    monkeypatch.setattr(lifecycle, "_action", foreign_probe)
    mismatch = lifecycle.reconcile_once()
    assert mismatch["api_ready"] is False
    assert mismatch["reconcile_status"] == "snowluma_configured_account_mismatch"


def test_probe_failure_pauses_processing_without_erasing_account_identity() -> None:
    import tempfile
    import httpx
    from unittest.mock import patch
    from alyx_interaction_runtime.app import snowluma_account_lifecycle as lifecycle
    from alyx_interaction_runtime.app import snowluma_account_runtime as account

    with tempfile.TemporaryDirectory() as td, patch.object(lifecycle, 'STATE_PATH', Path(td) / 'account.json'), patch.object(account, 'STATE_PATH', Path(td) / 'account.json'), patch.object(lifecycle.time, 'time', return_value=1000):
        lifecycle.write_state(active_self_id='10001', api_ready=True, last_verified_epoch=990)
        failed = lifecycle.record_error(httpx.ReadTimeout('probe'))
        assert failed['api_ready'] is False and failed['reconcile_status'] == 'probe_degraded'
        assert failed['active_self_id'] == '10001'
        assert account.validate_snowluma_inbound_account('10001')[1] == 'snowluma_account_not_ready'
        assert account.validate_snowluma_inbound_account('10002')[0] is False
        lifecycle.write_state(last_verified_epoch=939)
        assert lifecycle.record_error(httpx.ReadTimeout('probe'))['api_ready'] is False
        lifecycle.write_state(api_ready=False, last_verified_epoch=999)
        assert lifecycle.record_error(httpx.ReadTimeout('probe'))['api_ready'] is False
        lifecycle.write_state(api_ready=True)
        assert lifecycle.record_error(ValueError('invalid probe'))['api_ready'] is False


def main() -> None:
    test_one_air_service_exposes_exactly_two_listeners()
    test_container_has_one_runtime_owner()
    test_mcp_is_official_authenticated_and_not_a_private_dsh_protocol()
    print("OK: one AIR container owns exactly SnowLuma ingress and authenticated AIR MCP listeners")


if __name__ == "__main__":
    main()
