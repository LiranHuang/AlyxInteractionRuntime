from __future__ import annotations

import base64
from pathlib import Path

import yaml

from qq_agent_service.app.air_model_request import (
    MODEL_REQUEST_CONTRACT,
    MODEL_RESPONSE_CONTRACT,
    build_model_request,
    model_response_contract,
    validate_model_response,
)
from qq_agent_service.app.air_task_runtime import AirTaskRuntime
from qqa_core import PluginHost, PluginRuntime, load_plugin_manifests
from qqa_plugin_sdk import PluginManifest, PluginServices


def _affinity_output_field() -> dict:
    return {
        "plugin": "persona_progression",
        "field": "affinity",
        "manifest_position": 1,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["delta_affinity", "confidence"],
            "properties": {
                "delta_affinity": {"type": "integer", "minimum": -3, "maximum": 3},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            },
        },
    }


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
    assert request["extra_system_prompt"].startswith("只输出最终回复\n\n【AIR 模型回复契约】")
    assert MODEL_RESPONSE_CONTRACT in request["extra_system_prompt"]
    assert request["response_contract"] == model_response_contract()
    assert [block["type"] for block in request["content"]] == ["text"]
    text = request["content"][0]["text"]
    assert text.index("【记忆】") < text.index("【被引用内容】") < text.index("【当前发言人】") < text.index("【当前用户消息】")
    assert "【当前发言人】\nuid=42;gid=100;qq=tester;role=member" in text
    assert "【当前发言人】uid=" not in text
    assert "蓝色的猫" in text and "被引用文本" in text and "回答当前问题" in text
    assert [block["block_id"] for block in request["prompt_plan"]["blocks"]] == [
        "plugin:memory", "quoted_context", "speaker_identity", "current_message",
    ]


def test_task_tail_fragment_follows_current_task_while_user_message_remains_terminal() -> None:
    tail = {
        "slot": "recent_unread_context",
        "priority": 99,
        "lines": ["【近期未读上下文】", "- message_id=1; user_id=2; text=未读消息"],
        "owner": "interaction_trigger",
        "manifest_position": 1,
    }
    task_payload = {
        "task_type": "group_proactive_topic",
        "current_user_message": "压缩后的任务说明",
        "current_speaker": {},
        "plugin_prompt_fragments": [tail],
        "_air_execution_profile": {},
    }
    task_request = build_model_request(task_payload)
    task_text = task_request["content"][0]["text"]
    assert task_text.index("【当前任务消息】") < task_text.index("【近期未读上下文】")
    assert task_request["prompt_plan"]["blocks"][-1]["block_id"] == "plugin:recent_unread_context"

    chat_payload = {
        "task_type": "chat",
        "current_user_message": "当前问题",
        "current_speaker": {"user_id": "2", "group_id": "1"},
        "plugin_prompt_fragments": [tail],
        "_air_execution_profile": {},
    }
    chat_request = build_model_request(chat_payload)
    chat_text = chat_request["content"][0]["text"]
    assert chat_text.index("【近期未读上下文】") < chat_text.index("【当前用户消息】")
    assert chat_request["prompt_plan"]["blocks"][-1]["block_id"] == "current_message"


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


def test_model_response_contract_rejects_missing_or_unknown_fields() -> None:
    valid = {
        "contract": MODEL_RESPONSE_CONTRACT,
        "reply": "结构化回复",
        "safety": "ok",
        "reason": "",
        "metadata": {},
    }
    assert validate_model_response(valid) is valid

    for invalid in (
        {key: value for key, value in valid.items() if key != "metadata"},
        {**valid, "unexpected": True},
        {**valid, "safety": "unknown"},
        {
            **valid,
            "reply": (
                "话题动作：user_id=534612161；message_id=-772505911；"
                "reply=好，等你拿到功勋商店名单，我们再一起挑喵"
            ),
        },
    ):
        try:
            validate_model_response(invalid)
        except ValueError as exc:
            assert "AIR model response schema mismatch" in str(exc)
        else:
            raise AssertionError("invalid AIR model response was accepted")

    ordinary_text = {
        **valid,
        "reply": "不要把 user_id=1；message_id=2；reply=3 这种调试文本当作真正字段。",
    }
    assert validate_model_response(ordinary_text) is ordinary_text


def test_plugin_declarations_extend_the_same_strict_response_contract() -> None:
    fields = [_affinity_output_field()]
    contract = model_response_contract(fields)
    assert contract["field_owners"] == {"metadata.affinity": "persona_progression"}
    assert contract["schema"]["properties"]["metadata"] == {
        "type": "object",
        "additionalProperties": False,
        "properties": {"affinity": fields[0]["schema"]},
    }
    valid = {
        "contract": MODEL_RESPONSE_CONTRACT,
        "reply": "结构化回复",
        "safety": "ok",
        "reason": "",
        "metadata": {"affinity": {"delta_affinity": 1, "confidence": 0.9}},
    }
    assert validate_model_response(valid, contract) is valid
    for invalid in (
        {**valid, "metadata": {"affinity": {"delta_affinity": 9, "confidence": 0.9}}},
        {**valid, "metadata": {"moderation_actions": []}},
    ):
        try:
            validate_model_response(invalid, contract)
        except ValueError as exc:
            assert "AIR model response schema mismatch" in str(exc)
        else:
            raise AssertionError("invalid plugin output was accepted")


def test_response_contract_rejects_inconsistent_field_ownership() -> None:
    contract = model_response_contract([_affinity_output_field()])
    for invalid in (
        {**contract, "field_owners": {}},
        {**contract, "field_owners": {"metadata.affinity": ""}},
        {**contract, "field_owners": {**contract["field_owners"], "metadata.ghost": "ghost"}},
        {
            **contract,
            "schema": {
                **contract["schema"],
                "properties": {
                    **contract["schema"]["properties"],
                    "reply": {"type": "string"},
                },
            },
        },
    ):
        try:
            validate_model_response({
                "contract": MODEL_RESPONSE_CONTRACT,
                "reply": "结构化回复",
                "safety": "ok",
                "reason": "",
                "metadata": {"affinity": {"delta_affinity": 1, "confidence": 0.9}},
            }, invalid)
        except ValueError as exc:
            assert str(exc) == "invalid AIR model response contract"
        else:
            raise AssertionError("inconsistent AIR field ownership was accepted")


def test_plugin_runtime_reset_reloads_enabled_model_output_schema(tmp_path: Path) -> None:
    config_path = tmp_path / "plugins.yaml"
    entry = {
        "name": "dynamic_plugin",
        "module": "tests.dynamic_plugin_not_loaded",
        "enabled": False,
        "qqma_event_metadata_keys": ["dynamic_value"],
        "qqma_model_output_schema": {"dynamic_value": {"type": "integer"}},
    }
    config_path.write_text(yaml.safe_dump({"plugins": [entry]}, sort_keys=False), encoding="utf-8")
    runtime = PluginRuntime(config_path=config_path, services=PluginServices())

    assert runtime.qqma_model_output_fields() == []
    entry["enabled"] = True
    entry["qqma_model_output_schema"]["dynamic_value"] = {
        "type": "integer", "minimum": 1, "maximum": 9,
    }
    config_path.write_text(yaml.safe_dump({"plugins": [entry]}, sort_keys=False), encoding="utf-8")
    runtime.reset()

    assert runtime.qqma_model_output_fields() == [{
        "plugin": "dynamic_plugin",
        "field": "dynamic_value",
        "schema": {"type": "integer", "minimum": 1, "maximum": 9},
        "manifest_position": 0,
    }]


def test_plugin_host_rejects_ambiguous_model_output_ownership() -> None:
    schema = _affinity_output_field()["schema"]
    manifests = [
        PluginManifest(
            name="first", module="plugins.first",
            qqma_model_output_schema={"affinity": schema},
            qqma_event_metadata_keys=["affinity"],
        ),
        PluginManifest(
            name="second", module="plugins.second",
            qqma_model_output_schema={"affinity": schema},
            qqma_event_metadata_keys=["affinity"],
        ),
    ]
    host = PluginHost(manifests=manifests, services=PluginServices())
    assert host.qqma_model_output_fields() == []


def test_plugin_host_rejects_model_output_without_same_plugin_consumer() -> None:
    audits: list[tuple[str, dict]] = []
    manifest = PluginManifest(
        name="orphan", module="plugins.orphan",
        qqma_model_output_schema={"orphan_value": {"type": "integer"}},
    )
    host = PluginHost(
        manifests=[manifest],
        services=PluginServices(logger=lambda event, payload: audits.append((event, payload))),
    )
    assert host.qqma_model_output_fields() == []
    assert audits == [(
        "qqma_model_output_schema_consumer_missing",
        {"plugin": "orphan", "fields": ["orphan_value"]},
    )]


def test_configured_plugins_compile_one_owned_model_output_contract() -> None:
    host = PluginHost(load_plugin_manifests(), PluginServices())
    contract = model_response_contract(host.qqma_model_output_fields())
    assert contract["field_owners"] == {
        "metadata.item_changes": "economy",
        "metadata.meme_learning": "meme_learning",
        "metadata.memory_build_evidence": "memory",
        "metadata.user_id": "interaction_trigger",
        "metadata.message_id": "interaction_trigger",
        "metadata.affinity": "persona_progression",
        "metadata.scene": "persona_progression",
        "metadata.moderation_actions": "moderation",
    }

    response = {
        "contract": MODEL_RESPONSE_CONTRACT,
        "reply": "好，等你拿到功勋商店名单，我们再一起挑喵",
        "safety": "ok",
        "reason": "",
        "metadata": {
            "user_id": "534612161",
            "message_id": "-772505911",
        },
    }
    assert validate_model_response(response, contract) is response


def test_task_runtime_persists_the_compiled_request_for_external_adapters(tmp_path: Path) -> None:
    fields = [_affinity_output_field()]
    runtime = AirTaskRuntime(
        tmp_path / "tasks.sqlite3",
        model_output_fields_provider=lambda: fields,
    )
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
    request = task["payload"]["model_request"]
    assert request["contract"] == MODEL_REQUEST_CONTRACT
    assert request["task_type"] == "chat"
    assert len(request["content"]) == 1
    assert request["content"][0]["type"] == "text"
    assert request["content"][0]["text"].startswith("hello adapter\n\n【AIR 输出格式提醒】")
    assert "NO_REPLY" in request["content"][0]["text"]
    assert request["extra_system_prompt"].startswith("【AIR 模型回复契约】")
    assert request["response_contract"] == model_response_contract(fields)
    assert request["prompt_plan"] == {}
