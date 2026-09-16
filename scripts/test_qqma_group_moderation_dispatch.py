"""Focused regression checks for QQMA-owned group moderation dispatch."""
from __future__ import annotations

from plugins.moderation import actions
from plugins.proactive import runtime


def test_tick_carries_shared_capability_and_executes_model_actions() -> None:
    payload = runtime._topic_payload("123456789", {"entries": []})
    assert payload["moderation_capability"]["schema_version"] == "qqma_group_moderation_v1"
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


def test_tick_without_model_actions_does_not_execute_group_moderation() -> None:
    payload = runtime._topic_payload("123456789", {"entries": []})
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
    assert called == [True]
    assert actions.normalize_moderation_actions(None) == []


if __name__ == "__main__":
    test_tick_carries_shared_capability_and_executes_model_actions()
    test_tick_without_model_actions_does_not_execute_group_moderation()
    print("OK: QQMA tick moderation dispatch and no-action behavior")
