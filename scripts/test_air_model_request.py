from __future__ import annotations

import base64
import json
from pathlib import Path
from unittest.mock import patch

import yaml

from alyx_interaction_runtime.app.air_model_request import (
    MODEL_REQUEST_CONTRACT,
    MODEL_RESPONSE_CONTRACT,
    build_model_request,
    model_response_contract,
    model_response_system_prompt,
    validate_model_response,
)
from alyx_interaction_runtime.app.air_task_runtime import AirTaskRuntime
from plugins.interaction_trigger.plugin import InteractionTriggerPlugin
from alyx_interaction_runtime.app.plugin_dispatch import collect_qqma_prompt_fragments
from alyx_plugin_runtime import PluginHost, PluginRuntime, load_plugin_manifests
from alyx_plugin_sdk import PluginContext, PluginManifest, PluginServices


def test_news_review_uses_its_json_prompt_without_chat_send_instructions():
    from plugins.wotb.news_watcher import _qqma_prompt
    prompt = _qqma_prompt({'id': 'test-news', 'title': '活动更新'}, min_confidence=0.75)
    request = build_model_request({'task_type': 'wotb_news_review', 'current_user_message': prompt})
    assert request['extra_system_prompt'] == request['response_instructions'] == ''
    assert '输出必须是严格 JSON' in request['content'][0]['text']
    chat = build_model_request({'task_type': 'chat', 'current_user_message': '你好'})
    assert 'AIR_message_send' in chat['extra_system_prompt']


def test_private_instruction_history_reaches_model_without_credentials(tmp_path, monkeypatch):
    from alyx_interaction_runtime.app import state
    from alyx_interaction_runtime.app import router
    monkeypatch.setattr(state, 'STATE_PATH', tmp_path / 'conversation.json')
    monkeypatch.setattr(router, 'shared_dispatch_configured_admitted_message_action', lambda *_: False)
    router._append_conversation_turn('42', '', 'user', '13', message_id='123')
    router._record_plugin_instruction_interaction({'qqma_unread_instruction_interaction': True},
        user_id='42', group_id='', user_text='13', message_id='123')
    router._append_conversation_turn('42', '', 'assistant', 'Alyx 已选中：Lion，原价 ¥196', instruction_interaction=True)
    state.append_turn('42', '', 'user', 'secret-account-123')
    state.append_turn('42', '', 'assistant', '请输入密码', instruction_interaction=True)
    rows = state.private_unread_instruction_turns('42')
    payload = {'task_type': 'chat', 'current_user_message': '我刚才选了什么？',
               'current_speaker': {'user_id': '42', 'group_id': ''},
               'private_instruction_context': rows, 'plugin_prompt_fragments': [], '_air_execution_profile': {}}
    request = build_model_request(payload)
    text = request['content'][0]['text']
    assert '【未读消息】\ngid=private' in text
    assert 'uid=42; role=user; text_json="13"' in text and 'role=assistant; text_json="Alyx 已选中：Lion' in text
    assert '【近期未读指令交互】' not in text
    assert 'secret-account-123' not in text and '密码' not in text
    assert state.private_unread_instruction_turns('99') == []
    state.consume_private_instruction_turns('42', [x['id'] for x in rows])
    assert state.private_unread_instruction_turns('42') == []
    group_text = build_model_request({**payload, 'current_speaker': {'user_id': '42', 'group_id': '12345'}})['content'][0]['text']
    assert '【近期未读指令交互】' not in group_text
    assert '【未读消息】' not in group_text
    empty_text = build_model_request({**payload, 'private_instruction_context': [{'role': 'system', 'text': '  '}]})['content'][0]['text']
    assert '【未读消息】' not in empty_text


def test_private_instruction_history_renders_every_supplied_turn():
    rows = [{'id': str(i), 'role': 'user' if i % 2 else 'assistant', 'text': f'turn-{i:02d}'} for i in range(15)]
    rows[1]['role'] = 'system'
    payload = {'current_user_message': '当前消息', 'current_speaker': {'user_id': '42'},
               'private_instruction_context': rows}
    text = build_model_request(payload)['content'][0]['text']
    assert all(f'text_json="turn-{i:02d}"' in text for i in range(15))
    assert 'role=other; text_json="turn-01"' in text
    assert text.index('text_json="turn-00"') < text.index('text_json="turn-14"')


def test_current_message_profile_preserves_private_history_only_for_private_speaker():
    payload = {
        'current_user_message': '当前消息',
        'current_speaker': {'user_id': '42'},
        'private_instruction_context': [{'id': '1', 'role': 'user', 'text': '先前消息'}],
        '_air_execution_profile': {'message_mode': 'current_user_message'},
    }
    text = build_model_request(payload)['content'][0]['text']
    assert 'text_json="先前消息"' in text and '【主动对话消息】' in text
    for speaker in ({}, {'group_id': 'private'}, {'user_id': '42', 'group_id': '123'}):
        request = build_model_request({**payload, 'current_speaker': speaker})
        assert request['content'][0]['text'] == '当前消息'
    assert build_model_request({**payload, 'private_instruction_context': []})['content'][0]['text'] == '当前消息'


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
    speaker = {
        "user_id": "42",
        "group_id": "100",
        "nickname": "tester",
        "roles": ["member"],
    }
    payload = {
        "task_type": "chat",
        "current_user_message": "回答当前问题",
        "current_speaker": speaker,
        "quoted_context": {"present": True, "user_id": "7", "text": "被引用文本"},
        "plugin_prompt_fragments": [
            {
                "slot": "memory",
                "priority": 20,
                "lines": ["【记忆】", "蓝色的猫"],
                "owner": "memory",
                "manifest_position": 1,
            },
        ],
        "_air_execution_profile": {"extra_system_prompt": "只输出最终回复"},
    }

    request = build_model_request(payload)

    assert request["contract"] == MODEL_REQUEST_CONTRACT
    assert request["task_type"] == "chat"
    assert request["task_id"] == ""
    assert request["extra_system_prompt"].startswith("只输出最终回复\n\n【AIR 模型回复契约】")
    assert request["business_instructions"] == "只输出最终回复"
    assert request["response_instructions"].startswith("【AIR 模型回复契约】")
    assert MODEL_RESPONSE_CONTRACT in request["extra_system_prompt"]
    assert request["response_contract"] == model_response_contract()
    assert [block["type"] for block in request["content"]] == ["text"]
    text = request["content"][0]["text"]
    assert text.startswith("【记忆】\n蓝色的猫")
    assert "【主动对话消息】\nuid=42;gid=100;username=tester;role=member\n回答当前问题" in text
    assert "被引用文本" in text
    assert text.endswith("回答当前问题")
    assert request["context_sections"] == []
    assert [block["block_id"] for block in request["prompt_plan"]["blocks"]] == [
        "plugin:memory", "quoted_context", "current_message",
    ]


def test_active_dialogue_group_and_private_fields() -> None:
    speaker = {"user_id": "534612161", "message_id": "123", "group_id": "456", "card": "名片", "title": "头衔", "group_role": "admin", "nickname": "昵称", "roles": ["member"]}
    group = build_model_request({"current_speaker": speaker, "current_user_message": "正文"})["content"][0]["text"]
    assert group == "【主动对话消息】\nuid=534612161;message_id=123;gid=456;card=名片;title=头衔;groler=admin;username=昵称;role=member\n正文"
    private = build_model_request({"current_speaker": {**speaker, "group_id": "private"}, "current_user_message": "私聊"})["content"][0]["text"]
    assert private == "【主动对话消息】\nuid=534612161;message_id=123;username=昵称\n私聊"
    assert "is_owner=" not in group and "is_owner=" not in private


def test_model_request_exposes_business_task_identity() -> None:
    request = build_model_request({
        "task_type": "arsenal_catalog_update_dispatch",
        "run_id": "catalog-run-1",
        "content": "scan",
    })
    assert request["task_id"] == "catalog-run-1"


def test_active_dialogue_message_is_compiled_once() -> None:
    plugin = InteractionTriggerPlugin()

    class Runtime:
        def qqma_prompt_contributors(self):
            return [{
                "plugin": "interaction_trigger",
                "operation": "interaction_trigger.qqma_prompt_fragments.v1",
                "enabled": True,
                "manifest_position": 0,
            }]

        def dispatch_named_legacy(self, name, content, context):
            assert name == "interaction_trigger"
            return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()

    payload = {
        "task_type": "chat",
        "current_user_message": "你好",
        "current_speaker": {
            "user_id": "42", "group_id": "100", "nickname": "tester", "roles": ["member"],
        },
    }
    fragments = collect_qqma_prompt_fragments(payload, runtime=Runtime())
    by_slot = {fragment["slot"]: fragment for fragment in fragments}
    assert "speaker_identity" not in by_slot
    assert "reply_target_contract" not in by_slot, "reply-target routing has one owner: the response contract"
    payload["plugin_prompt_fragments"] = fragments
    request = build_model_request(payload)
    # Every declared block travels inside the visible message: the deployed
    # adapter does not inject context_sections, so nothing may rely on them.
    visible_text = request["content"][0]["text"]
    assert visible_text.count("【主动对话消息】") == 1
    assert "uid=42;gid=100;username=tester;role=member" in visible_text
    assert "【当前发言人】" not in visible_text
    assert "is_owner=" not in visible_text
    assert "JSON目标字段" not in visible_text
    assert "uid、message_id 默认留空" in request["response_instructions"]
    assert request["context_sections"] == []


def test_task_business_rules_are_implicit_while_recent_context_is_visible() -> None:
    tail = {
        "slot": "recent_unread_context",
        "priority": 99,
        "lines": ["【未读群聊消息】", "- message_id=1; user_id=2; text=未读消息"],
        "owner": "interaction_trigger",
        "manifest_position": 1,
    }
    task_payload = {
        "task_type": "group_proactive_topic",
        "current_user_message": "【未读群聊消息】\n- message_id=1; user_id=2; text=未读消息",
        "air_business_instructions": "压缩后的任务说明",
        "current_speaker": {},
        "plugin_prompt_fragments": [],
        "_air_execution_profile": {},
    }
    task_request = build_model_request(task_payload)
    task_text = task_request["content"][0]["text"]
    assert task_text.startswith("【未读群聊消息】")
    assert "未读消息" in task_text
    assert "压缩后的任务说明" not in task_text
    assert task_request["context_sections"] == []
    assert "压缩后的任务说明" in task_request["business_instructions"]

    chat_payload = {
        "task_type": "chat",
        "current_user_message": "当前问题",
        "current_speaker": {"user_id": "2", "group_id": "1"},
        "plugin_prompt_fragments": [tail],
        "_air_execution_profile": {},
    }
    chat_request = build_model_request(chat_payload)
    chat_text = chat_request["content"][0]["text"]
    assert chat_text.startswith("【未读群聊消息】")
    assert chat_text.strip().endswith("【主动对话消息】\nuid=2;gid=1;username=;role=normal\n当前问题")
    assert chat_request["context_sections"] == []
    assert chat_request["prompt_plan"]["blocks"][-1]["block_id"] == "current_message"

    direct_payload = {
        **chat_payload,
        "plugin_prompt_fragments": [{**tail, "slot": "tick_batch_context"}],
        "reply_delivery": {"direct_bot_mention": True},
    }
    direct_request = build_model_request(direct_payload)
    direct_text = direct_request["content"][0]["text"]
    assert direct_text.startswith("【未读群聊消息】")
    assert "【主动对话消息】\nuid=2;gid=1;username=;role=normal\n当前问题" in direct_text
    assert all(section["id"] != "plugin:tick_batch_context" for section in direct_request["context_sections"])

    direct_payload["_air_execution_profile"] = {"message_mode": "current_user_message"}
    profiled_request = build_model_request(direct_payload)
    assert profiled_request["content"][0]["text"] == direct_text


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


def test_model_image_type_follows_bytes_with_wrong_filename(tmp_path: Path) -> None:
    import io
    from PIL import Image

    for image_format, suffix, declared, expected in (
        ('PNG', '.jpg', 'image/jpeg', 'image/png'),
        ('JPEG', '.png', 'image/png', 'image/jpeg'),
        ('WEBP', '.jpg', 'image/jpeg', 'image/webp'),
        ('GIF', '.jpg', 'image/jpeg', 'image/gif'),
    ):
        buffer = io.BytesIO()
        Image.new('RGB', (4, 4), 'green').save(buffer, format=image_format)
        raw = buffer.getvalue()
        image = tmp_path / f'{image_format}{suffix}'
        image.write_bytes(raw)
        request = build_model_request({
            'task_type': 'weekly_report_image_parse',
            'current_user_message': '解析周报进度',
            'source_facts': [{'type': 'qq_chat_image_path', 'path': str(image), 'mimeType': declared}],
            '_air_execution_profile': {},
        })
        attachment = request['content'][1]
        assert attachment['mediaType'] == expected
        assert base64.b64decode(attachment['data']) == raw


def test_unread_images_reach_the_model_for_mentions_replies_and_ticks(tmp_path: Path) -> None:
    images = []
    for name in ('current', 'quoted', 'unread'):
        path = tmp_path / f'{name}.png'
        raw = b'\x89PNG\r\n\x1a\n' + name.encode()
        path.write_bytes(raw)
        images.append(({'type': 'qq_chat_image_path', 'path': str(path), 'media_ref': name}, raw))
    current, quoted, unread = [item[0] for item in images]
    recent = {'group_id': '100', 'entries': [
        {'message_id': '11', 'user_id': '43', 'role': 'user', 'text': '图片', 'source_facts': [unread]},
        {'message_id': '12', 'user_id': '42', 'role': 'user', 'text': '看看未读图片', 'source_facts': []},
    ]}
    for trigger in ('mention', 'reply', 'tick'):
        payload = {
            'task_type': 'chat', 'current_user_message': '看看未读图片', 'message_id': '12',
            'current_speaker': {'user_id': '42', 'group_id': '100', 'message_id': '12'},
            'source_facts': [current, quoted] + ([unread] if trigger == 'tick' else []),
            'attachments': [current], 'group_recent_context': recent,
            'reply_delivery': {'direct_bot_mention': trigger != 'tick'},
            'plugin_prompt_fragments': [],
        }
        if trigger == 'reply':
            payload['quoted_message'] = {'message_id': '10', 'text': '机器人先前的回复'}
        request = build_model_request(payload)
        actual = [base64.b64decode(block['data']) for block in request['content'] if block['type'] == 'image']
        assert actual == [raw for _, raw in images], trigger
        assert payload['group_recent_context'] is recent


def test_unread_images_are_inlined_when_the_trigger_message_has_no_image(tmp_path: Path) -> None:
    path = tmp_path / 'unread-only.png'
    raw = b'\x89PNG\r\n\x1a\nunread-only'
    path.write_bytes(raw)
    payload = {
        'task_type': 'chat', 'current_user_message': '这张图是什么',
        'current_speaker': {'user_id': '42', 'group_id': '100'},
        'group_recent_context': {'group_id': '100', 'entries': [
            {'message_id': '11', 'user_id': '43', 'role': 'user', 'text': '图片',
             'source_facts': [{'type': 'qq_chat_image_path', 'path': str(path)}]},
        ]},
    }
    request = build_model_request(payload)
    assert [block['type'] for block in request['content']] == ['text', 'image']
    assert base64.b64decode(request['content'][1]['data']) == raw


def test_model_request_resolves_windows_artifact_path_inside_air_container(tmp_path: Path) -> None:
    artifact = tmp_path / "artifacts"
    image = artifact / "run" / "probe.png"
    image.parent.mkdir(parents=True)
    raw = b"\x89PNG\r\n\x1a\nAIR-artifact-probe"
    image.write_bytes(raw)
    payload = {
        "task_type": "arsenal_catalog_update_dispatch",
        "content": "read grid",
        "source_facts": [{
            "type": "qq_chat_image_path",
            "path": r"D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\run\probe.png",
        }],
        "_air_execution_profile": {},
    }

    with patch("alyx_interaction_runtime.app.air_model_request.artifact_root", return_value=artifact):
        request = build_model_request(payload)

    assert base64.b64decode(request["content"][1]["data"]) == raw

    payload["source_facts"][0]["path"] = r"D:\AIRInstances\alyx\artifacts\run\probe.png"
    with patch("alyx_interaction_runtime.app.air_model_request.artifact_root", return_value=artifact):
        request = build_model_request(payload)
    assert base64.b64decode(request["content"][1]["data"]) == raw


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
    plain = validate_model_response("结构化回复")
    assert plain == {
        "text": "结构化回复", "contract": MODEL_RESPONSE_CONTRACT,
        "safety": "ok", "reason": "", "metadata": {},
    }

    annotation = {
        "contract": MODEL_RESPONSE_CONTRACT, "safety": "ok", "reason": "", "metadata": {},
    }
    valid = "结构化回复\n" + json.dumps(annotation, ensure_ascii=False)
    assert validate_model_response(valid)["text"] == "结构化回复"

    adjacent_annotation = {
        **annotation,
        "reason": '内部字符串包含 {花括号} 和 "引号"',
    }
    adjacent = "紧邻结构化回复" + json.dumps(adjacent_annotation, ensure_ascii=False)
    assert validate_model_response(adjacent) == {
        "text": "紧邻结构化回复", **adjacent_annotation,
    }

    ordinary_json = '普通正文紧邻 {"example":{"contract":"not-an-air-contract"}}'
    assert validate_model_response(ordinary_json)["text"] == ordinary_json

    incomplete = '普通正文紧邻 {"contract":"air-model-response.v1"'
    assert validate_model_response(incomplete)["text"] == incomplete

    for invalid in (
        {**annotation, "unexpected": True},
        {**annotation, "safety": "unknown"},
        {**annotation, "reply": "正文不能放在 JSON"},
    ):
        try:
            validate_model_response("正文\n" + json.dumps(invalid, ensure_ascii=False))
        except ValueError as exc:
            assert "AIR model response schema mismatch" in str(exc)
        else:
            raise AssertionError("invalid AIR model response was accepted")

    # Omitting the whole JSON is legal, so an envelope with no internal fields
    # is legal too; AIR must not bounce the visible answer into JSON repair.
    no_metadata = {"contract": MODEL_RESPONSE_CONTRACT, "safety": "ok", "reason": ""}
    assert validate_model_response("正文\n" + json.dumps(no_metadata, ensure_ascii=False)) == {
        "text": "正文", **no_metadata, "metadata": {},
    }
    null_metadata = {**no_metadata, "metadata": None}
    assert validate_model_response("正文\n" + json.dumps(null_metadata, ensure_ascii=False))["metadata"] == {}

    ordinary_text = "不要把 user_id=1；message_id=2；reply=3 这种调试文本当作真正字段。"
    assert validate_model_response(ordinary_text)["text"] == ordinary_text


def test_model_invented_tag_envelopes_are_consumed_as_metadata() -> None:
    """`正文<minidump>{contract}</minidump>` must never reach the user."""
    annotation = {
        "contract": MODEL_RESPONSE_CONTRACT, "safety": "ok",
        "reason": "讨论游戏倒计时bug，顺便卖个萌", "metadata": {},
    }
    body = "这倒计时卡得也是没谁了喵~"
    compact = json.dumps(annotation, ensure_ascii=False)

    assert validate_model_response(body + "<minidump>" + compact + "</minidump>") == {
        "text": body, **annotation,
    }
    assert validate_model_response(body + "\n<minidump>\n" + compact + "\n</minidump>\n")["text"] == body
    # A closing tag is optional; the trailing object is enough.
    assert validate_model_response(body + "<dump>" + compact)["text"] == body
    # Broken tag content is dropped rather than shown or repaired.
    assert validate_model_response(body + '<minidump>{"contract": "air-model-response.v1", </minidump>')["text"] == body
    # An ordinary XML-ish snippet in prose stays visible.
    sample = body + " <b>加粗</b>"
    assert validate_model_response(sample)["text"] == sample


def test_broken_metadata_envelope_never_discards_the_visible_answer() -> None:
    """A malformed trailing JSON is dropped; the answer still reaches the user."""
    body = "就我？我没事啊喵。你呢，要不要再回床上躺一会儿？"

    # Over-escaped quotes, as some models emit when they quote the schema.
    over_escaped = body + '\n\n{"contract\\":\\"air-model-response.v1\\",\\"safety\\":\\"ok\\"}'
    parsed = validate_model_response(over_escaped)
    assert parsed["text"] == body
    assert parsed["metadata"] == {}

    fenced_broken = body + '\n```json\n{"contract": "air-model-response.v1",\n```'
    assert validate_model_response(fenced_broken)["text"] == body

    # A metadata-only turn with broken JSON hides nothing from the user.
    assert validate_model_response('{"contract\\":\\"air-model-response.v1\\"}')["text"] == ""


def test_markdown_fenced_contract_is_consumed_as_metadata() -> None:
    annotation = {
        "contract": MODEL_RESPONSE_CONTRACT, "safety": "ok",
        "reason": "群友吐槽自己菜 傲娇嘲讽并回复", "metadata": {},
    }
    compact = json.dumps(annotation, ensure_ascii=False)
    body = "哼 自己菜还怪别人喵。"

    fenced = body + "\n```json\n" + compact + "\n```"
    assert validate_model_response(fenced) == {"text": body, **annotation}

    pretty = body + "\n```json\n" + json.dumps(annotation, ensure_ascii=False, indent=2) + "\n```"
    assert validate_model_response(pretty)["text"] == body

    # Windows line endings and tilde fences behave the same.
    assert validate_model_response(body + "\r\n```JSON\r\n" + compact + "\r\n```\r\n")["text"] == body
    assert validate_model_response(body + "\n~~~json\n" + compact + "\n~~~")["text"] == body

    # A closing fence may be longer than its opener.
    assert validate_model_response(body + "\n```json\n" + compact + "\n````")["text"] == body

    # An unterminated fence must not leave its opener behind in the answer.
    assert validate_model_response(body + "\n```json\n" + compact)["text"] == body

    # Metadata-only output forwards no fence to the user.
    assert validate_model_response("```json\n" + compact + "\n```")["text"] == ""

    # A fenced JSON sample that is not the AIR contract stays visible prose.
    sample = body + "\n```json\n{\"example\":1}\n```"
    assert validate_model_response(sample)["text"] == sample

    # The contract still has to satisfy the schema inside a fence.
    for invalid in (
        {**annotation, "safety": "unknown"},
        {**annotation, "reply": "正文不能放在 JSON"},
    ):
        try:
            validate_model_response(body + "\n```json\n" + json.dumps(invalid, ensure_ascii=False) + "\n```")
        except ValueError as exc:
            assert "AIR model response schema mismatch" in str(exc)
        else:
            raise AssertionError("invalid fenced AIR model response was accepted")

    fields = [_affinity_output_field()]
    contract = model_response_contract(fields)
    owned = {
        **annotation,
        "metadata": {"affinity": {"delta_affinity": 2, "confidence": 0.9}},
    }
    parsed = validate_model_response(
        body + "\n```json\n" + json.dumps(owned, ensure_ascii=False) + "\n```", contract,
    )
    assert parsed["text"] == body
    assert parsed["metadata"] == owned["metadata"]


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
        "contract": MODEL_RESPONSE_CONTRACT, "safety": "ok", "reason": "",
        "metadata": {"affinity": {"delta_affinity": 1, "confidence": 0.9}},
    }
    output = "结构化回复\n" + json.dumps(valid, ensure_ascii=False)
    assert validate_model_response(output, contract)["metadata"] == valid["metadata"]
    for invalid in (
        {**valid, "metadata": {"affinity": {"delta_affinity": 9, "confidence": 0.9}}},
        {**valid, "metadata": {"moderation_actions": []}},
    ):
        try:
            validate_model_response("结构化回复\n" + json.dumps(invalid, ensure_ascii=False), contract)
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
            validate_model_response("结构化回复\n" + json.dumps({
                "contract": MODEL_RESPONSE_CONTRACT, "safety": "ok", "reason": "",
                "metadata": {"affinity": {"delta_affinity": 1, "confidence": 0.9}},
            }, ensure_ascii=False), invalid)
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
        "metadata.user_id": "interaction_trigger",
        "metadata.message_id": "interaction_trigger",
        "metadata.moderation_actions": "moderation",
    }

    response = {
        "contract": MODEL_RESPONSE_CONTRACT, "safety": "ok", "reason": "",
        "metadata": {"message_id": "-772505911"},
    }
    output = "好，等你拿到功勋商店名单，我们再一起挑喵\n" + json.dumps(response, ensure_ascii=False)
    normalized = validate_model_response(output, contract)
    assert normalized["text"].startswith("好，等你拿到")
    assert normalized["metadata"] == response["metadata"]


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
    assert request["content"][0]["text"] == "hello adapter"
    assert "AIR 输出格式" not in request["content"][0]["text"]
    assert request["extra_system_prompt"].startswith("【AIR 模型回复契约】")
    assert request["response_contract"] == model_response_contract(fields)
    assert request["prompt_plan"] == {}


def test_prompt_contract_uses_tools_while_preserving_internal_schema() -> None:
    """The model uses tools; the legacy internal envelope remains available."""
    action_enum = ["recall", "mute", "unmute", "kick", "set_group_card",
                   "set_group_special_title", "set_essence", "poke", "niuniu_penalty"]
    field = {
        "plugin": "moderation",
        "field": "moderation_actions",
        "manifest_position": 1,
        "schema": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action", "reason"],
                "properties": {
                    "action": {"type": "string", "enum": action_enum},
                    "reason": {"type": "string", "maxLength": 160, "description": "为什么"},
                    "target_user_id": {"type": "string", "pattern": "^[0-9]{5,20}$"},
                    "duration_seconds": {"type": "integer", "minimum": -1, "maximum": 259200},
                },
            },
        },
    }
    contract = model_response_contract([field])
    prompt = model_response_system_prompt(contract)

    assert prompt.startswith("【AIR 模型回复契约】")
    assert "AIR_message_send" in prompt and "AIR_moderation_action" in prompt
    assert "一次调用只放一句" in prompt
    assert "最终回复只写 NO_REPLY" in prompt
    assert "业务任务要 JSON" in prompt
    assert "无需发言时不调用该工具" not in prompt
    assert prompt.count(MODEL_RESPONSE_CONTRACT) == 1
    assert 'moderation_actions' not in prompt

    # Validation still owns the complete schema and its limits.
    kept = contract["schema"]["properties"]["metadata"]["properties"]["moderation_actions"]
    assert kept["maxItems"] == 8
    assert kept["items"]["properties"]["reason"]["maxLength"] == 160
    assert kept["items"]["properties"]["reason"]["description"] == "为什么"
    assert kept["items"]["properties"]["target_user_id"]["pattern"] == "^[0-9]{5,20}$"
