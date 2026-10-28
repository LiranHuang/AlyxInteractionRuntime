"""Focused regression checks for QQMA-owned group moderation dispatch."""
from __future__ import annotations

from plugins.moderation import actions
from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
from plugins.interaction_trigger import runtime
from qq_agent_service.app.openclaw_persistent_backend import _message_text_for_payload
from qq_agent_service.app.plugin_dispatch import collect_qqma_prompt_fragments
from plugins.moderation.plugin import QQMA_GROUP_MODERATION_CONTEXT_BLOCK
from qqa_core import load_plugin_manifests
from qqa_plugin_sdk import PluginServices


def _topic_payload() -> dict:
    InteractionTriggerPlugin().setup(PluginServices(
        qqma_prompt_fragment_collector=collect_qqma_prompt_fragments,
    ))
    return runtime._topic_payload("123456789", {"entries": []})


def _moderation_prompt_manifest_position() -> int:
    manifests = load_plugin_manifests()
    position, moderation = next(
        (position, manifest)
        for position, manifest in enumerate(manifests)
        if manifest.name == "moderation"
    )
    assert moderation.enabled is True
    assert moderation.qqma_prompt_injection == {
        "operation": "moderation.qqma_prompt_fragments.v1",
    }
    return position


def test_direct_group_carries_manifest_moderation_fragment_once() -> None:
    payload = {
        'task_type': 'chat', 'scene': 'group', 'group_id': '123456789', 'user_id': 'u1',
        'current_text': '普通群消息', 'current_user_message': '普通群消息',
        'current_speaker': {'user_id': 'u1', 'group_id': '123456789'},
        'plugin_prompt_fragments': collect_qqma_prompt_fragments({
            'task_type': 'chat', 'scene': 'group', 'group_id': '123456789', 'user_id': 'u1',
            'current_text': '普通群消息', 'current_user_message': '普通群消息',
        }),
    }
    moderation_fragments = [fragment for fragment in payload['plugin_prompt_fragments'] if fragment.get('owner') == 'moderation']
    assert len(moderation_fragments) == 1
    assert moderation_fragments[0]['priority'] == 10
    assert moderation_fragments[0]['lines'] == QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines()
    assert _message_text_for_payload(payload).count('【QQMA群管上下文】') == 1


def test_root_runtime_exposes_the_single_prompt_fragment_collector() -> None:
    from qq_agent_service.app import plugin_dispatch

    services = plugin_dispatch.plugin_runtime().services
    assert services.qqma_prompt_fragment_collector is plugin_dispatch._configured_qqma_prompt_fragment_collector


def test_tick_carries_plugin_moderation_fragment_and_executes_model_actions() -> None:
    payload = _topic_payload()
    assert "moderation_capability" not in payload
    assert "meme_learning_prompt_context" not in payload
    moderation_fragments = [
        fragment for fragment in payload["plugin_prompt_fragments"]
        if fragment.get("owner") == "moderation"
    ]
    assert moderation_fragments == [{
        "slot": "group_moderation", "priority": 20,
        "lines": QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines(),
        "owner": "moderation", "manifest_position": _moderation_prompt_manifest_position(),
    }]
    rendered = _message_text_for_payload(payload)
    assert rendered.count("【QQMA群管上下文】") == 1
    assert payload["quoted_context"]["present"] is False

    executed = []
    old_generate = runtime.generate_model_reply
    old_apply = runtime.apply_qqma_moderation_actions
    try:
        runtime.generate_model_reply = lambda payload, timeout_seconds: {
            "session_key": "group:123456789:tick",
            "run_id": "run-1",
            "reply": "NO_REPLY",
            "metadata": {"moderation_actions": [{"action": "mute", "target_user_id": "12345"}]},
        }
        runtime.apply_qqma_moderation_actions = lambda value, **kwargs: executed.append((value, kwargs)) or [{"ok": True}]
        result = runtime._submit_payload(payload, source="test_tick")
    finally:
        runtime.generate_model_reply = old_generate
        runtime.apply_qqma_moderation_actions = old_apply
    assert result["submitted"] is True
    assert executed and executed[0][0][0]["action"] == "mute"


def test_tick_isolates_prompt_fragment_collection_failure() -> None:
    captured = []

    def _broken_collector(payload: dict) -> list[dict]:
        captured.append(payload)
        raise RuntimeError("collector unavailable")

    runtime.configure({}, prompt_fragment_collector=_broken_collector)
    try:
        payload = runtime._topic_payload("123456789", {"entries": []})
    finally:
        InteractionTriggerPlugin().setup(PluginServices())

    assert len(captured) == 1
    assert captured[0]["task_type"] == "group_proactive_topic"
    assert captured[0]["scene"] == "group"
    assert payload["plugin_prompt_fragments"] == []


def test_tick_without_model_actions_does_not_execute_group_moderation() -> None:
    payload = _topic_payload()
    called = []
    old_generate = runtime.generate_model_reply
    old_apply = runtime.apply_qqma_moderation_actions
    try:
        runtime.generate_model_reply = lambda payload, timeout_seconds: {
            "session_key": "group:123456789:tick",
            "run_id": "run-2",
            "reply": "NO_REPLY",
            "metadata": {},
        }
        runtime.apply_qqma_moderation_actions = lambda *args, **kwargs: called.append(True) or []
        runtime._submit_payload(payload, source="test_tick_no_action")
    finally:
        runtime.generate_model_reply = old_generate
        runtime.apply_qqma_moderation_actions = old_apply
    assert called == []
    assert actions.normalize_moderation_actions(None) == []


if __name__ == "__main__":
    test_direct_group_carries_manifest_moderation_fragment_once()
    test_root_runtime_exposes_the_single_prompt_fragment_collector()
    test_tick_carries_plugin_moderation_fragment_and_executes_model_actions()
    test_tick_isolates_prompt_fragment_collection_failure()
    test_tick_without_model_actions_does_not_execute_group_moderation()
    print("OK: QQMA tick moderation dispatch and no-action behavior")
