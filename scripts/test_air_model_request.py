from __future__ import annotations

import base64
from pathlib import Path

from qq_agent_service.app.air_model_request import MODEL_REQUEST_CONTRACT, build_model_request
from qq_agent_service.app.air_task_runtime import AirTaskRuntime


def test_model_request_compiles_plugin_blocks_identity_quote_and_system_prompt() -> None:
    payload = {
        "task_type": "chat",
        "current_user_message": "回答当前问题",
        "current_speaker": {
            "user_id": "42",
            "group_id": "100",
            "nickname": "tester",
            "roles": ["member"],
        },
        "quoted_context": {"present": True, "user_id": "7", "text": "被引用文本"},
        "plugin_prompt_fragments": [{
            "slot": "memory",
            "priority": 20,
            "lines": ["【记忆】", "蓝色的猫"],
            "owner": "memory",
            "manifest_position": 1,
        }],
        "_air_execution_profile": {"extra_system_prompt": "只输出最终回复"},
    }

    request = build_model_request(payload)

    assert request["contract"] == MODEL_REQUEST_CONTRACT
    assert request["task_type"] == "chat"
    assert request["extra_system_prompt"] == "只输出最终回复"
    assert [block["type"] for block in request["content"]] == ["text"]
    text = request["content"][0]["text"]
    assert text.index("【记忆】") < text.index("【被引用内容】") < text.index("【当前发言人】") < text.index("【当前用户消息】")
    assert "蓝色的猫" in text and "被引用文本" in text and "回答当前问题" in text
    assert [block["block_id"] for block in request["prompt_plan"]["blocks"]] == [
        "plugin:memory", "quoted_context", "speaker_identity", "current_message",
    ]


def test_model_request_inlines_images_inside_the_same_turn_contract(tmp_path: Path) -> None:
    image = tmp_path / "probe.png"
    raw = b"\x89PNG\r\n\x1a\nAIR-image-probe"
    image.write_bytes(raw)
    payload = {
        "task_type": "chat",
        "current_user_message": "请描述这张图",
        "current_speaker": {"user_id": "42", "group_id": "100"},
        "source_facts": [{"type": "qq_chat_image_path", "path": str(image)}],
        "_air_execution_profile": {},
    }

    request = build_model_request(payload)

    assert [block["type"] for block in request["content"]] == ["text", "image"]
    assert "图片已作为模型附件提供" not in request["content"][0]["text"]
    attachment = request["content"][1]
    assert attachment["mediaType"] == "image/png"
    assert attachment["name"] == "probe.png"
    assert base64.b64decode(attachment["data"]) == raw


def test_model_request_fails_closed_when_declared_image_is_unreadable(tmp_path: Path) -> None:
    missing = tmp_path / "missing.jpg"
    payload = {
        "task_type": "chat",
        "content": "read image",
        "source_facts": [{"type": "qq_chat_image_path", "path": str(missing)}],
        "_air_execution_profile": {},
    }

    try:
        build_model_request(payload)
    except ValueError as exc:
        assert str(exc) == "AIR image attachment preparation was incomplete"
    else:
        raise AssertionError("unreadable AIR image was silently dropped")


def test_task_runtime_persists_the_compiled_request_for_external_adapters(tmp_path: Path) -> None:
    runtime = AirTaskRuntime(tmp_path / "tasks.sqlite3")
    try:
        submitted = runtime.submit_model_task({
            "message_id": "message-1",
            "task_type": "chat",
            "content": "hello adapter",
            "_openclaw_ingress": {"account_id": "10001"},
            "_air_session_id": "g:1:u:2",
            "_air_delivery_context": {"scene": "group"},
        }, {"scene": "group"})
        task = runtime.claim("10001", "dsh")
    finally:
        runtime.close()

    assert task is not None
    assert task["task_id"] == submitted["task_id"]
    assert task["payload"]["model_request"] == {
        "contract": MODEL_REQUEST_CONTRACT,
        "task_type": "chat",
        "content": [{"type": "text", "text": "hello adapter"}],
        "extra_system_prompt": "",
        "prompt_plan": {},
    }
