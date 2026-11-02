from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
RETIRED = {
    "comfyui_wai",
    "soulx_singing",
    "cosyvoice_tts",
    "multimodal_companion",
    "alyx_daily_welfare",
    "persona_progression",
}


def test_retired_plugins_are_absent_from_the_runtime_manifest() -> None:
    payload = yaml.safe_load(
        (ROOT / "alyx_interaction_runtime/config/plugins.yaml").read_text(encoding="utf-8")
    )
    names = {str(item.get("name") or "") for item in payload["plugins"]}

    assert not (names & RETIRED)
    assert {"interaction_trigger", "moderation", "weekly_legion_report"} <= names


def test_retired_plugin_sources_are_excluded_from_container_images() -> None:
    ignored = {
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    }
    assert {f"plugins/{name}/" for name in RETIRED} <= ignored


def test_release_template_has_no_persona_state_dependency() -> None:
    template = (
        ROOT / "release/alyx-runtime/templates/alyx-runtime.runtime-config.yaml.template"
    ).read_text(encoding="utf-8")
    assert "persona_state_root" not in template
    assert "plugins/persona_progression" not in template


def test_weekly_reports_do_not_resolve_the_retired_image_plugin() -> None:
    source = (ROOT / "plugins/weekly_legion_report/plugin.py").read_text(encoding="utf-8")
    assert "plugin_service('comfyui_wai')" not in source
    assert "configure_wai_service(None)" in source
