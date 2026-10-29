"""Canonical backend-neutral model request compiler owned by AIR."""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import mimetypes
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from qqa_plugin_sdk.multimodal import IMAGE_TOOL_SOURCE_LIMIT


LOG_PATH = Path(__file__).resolve().parents[1] / "logs/qqagent.log"
DIRECT_IMAGE_INLINE_MAX_BYTES = 1_900_000
MODEL_REQUEST_CONTRACT = "air-model-request.v1"
MODEL_RESPONSE_CONTRACT = "air-model-response.v1"
MODEL_RESPONSE_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "urn:alyx:air:model-response:v1",
    "title": "AIR model response v1",
    "type": "object",
    "additionalProperties": False,
    "required": ["contract", "reply", "safety", "reason", "metadata"],
    "properties": {
        "contract": {"const": MODEL_RESPONSE_CONTRACT},
        "reply": {
            "type": "string",
            "minLength": 1,
            "maxLength": 100_000,
            "description": (
                "Only user-visible reply text or one exact control token such as "
                "NO_REPLY or POKE. Never serialize metadata fields inside this string."
            ),
            "not": {
                "pattern": (
                    r"^\s*(?:话题动作\s*[：:]\s*)?user_id\s*=\s*[^；;\r\n]*[；;]"
                    r"\s*message_id\s*=\s*[^；;\r\n]*[；;]\s*reply\s*="
                ),
            },
        },
        "safety": {"type": "string", "enum": ["ok", "refused"]},
        "reason": {"type": "string", "maxLength": 2_000},
        "metadata": {
            "type": "object",
            "additionalProperties": False,
            "properties": {},
        },
        "profile": {"type": "object"},
        "backend_used": {"type": "string", "minLength": 1, "maxLength": 128},
    },
}
_MODEL_OUTPUT_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MODEL_RESPONSE_CONTRACT_MAX_BYTES = 128_000


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"event_type": event_type, "payload": payload}, ensure_ascii=False) + "\n")


@dataclass(frozen=True)
class PromptBlock:
    block_id: str
    content: str
    source: str
    priority: int = 100
    selected_reason: str = "scene_contract"
    budget_chars: int = 0


@dataclass
class PromptPlan:
    scene: str
    blocks: list[PromptBlock] = field(default_factory=list)

    def add(
        self,
        block_id: str,
        lines: list[str] | tuple[str, ...],
        *,
        source: str,
        priority: int = 100,
        selected_reason: str = "scene_contract",
        budget_chars: int = 0,
    ) -> None:
        content = "\n".join(str(line) for line in lines if str(line).strip()).strip()
        if not content:
            return
        if any(block.block_id == block_id for block in self.blocks):
            raise ValueError(f"duplicate prompt block: {block_id}")
        self.blocks.append(PromptBlock(
            block_id=block_id,
            content=content,
            source=source,
            priority=priority,
            selected_reason=selected_reason,
            budget_chars=max(0, int(budget_chars or 0)),
        ))

    def render(self) -> str:
        return "\n".join(block.content for block in sorted(self.blocks, key=lambda item: item.priority))

    def audit(self) -> dict[str, Any]:
        ordered = sorted(self.blocks, key=lambda item: item.priority)
        return {
            "scene": self.scene,
            "total_chars": len("\n".join(block.content for block in ordered)),
            "blocks": [
                {
                    "block_id": block.block_id,
                    "source": block.source,
                    "priority": block.priority,
                    "selected_reason": block.selected_reason,
                    "budget_chars": block.budget_chars,
                    "chars": len(block.content),
                    "sha256": hashlib.sha256(block.content.encode("utf-8")).hexdigest()[:12],
                }
                for block in ordered
            ],
        }


def execution_profile_for_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    value = (payload or {}).get("_air_execution_profile") if isinstance(payload, dict) else None
    return dict(value) if isinstance(value, dict) else {}


def canonical_group_id(group_id: Any) -> str:
    value = str(group_id or "").strip()
    return "" if value.lower() == "private" else value


def _current_user_id_from_payload(payload: dict[str, Any]) -> str:
    speaker = payload.get("current_speaker") if isinstance(payload.get("current_speaker"), dict) else {}
    return str(speaker.get("user_id") or "").strip()


def _mentioned_user_context_lines(payload: dict[str, Any]) -> list[str]:
    mentioned = payload.get("mentioned_users") if isinstance(payload.get("mentioned_users"), list) else []
    current_uid = _current_user_id_from_payload(payload)
    rows: list[str] = []
    for raw in mentioned[:8]:
        if not isinstance(raw, dict):
            continue
        uid = str(raw.get("user_id") or "").strip()
        if not uid or uid == current_uid:
            continue
        display = str(raw.get("display") or uid).strip()
        source = str(raw.get("source") or "explicit_at").strip()
        matched_alias = str(raw.get("matched_alias") or "").strip()
        confidence = str(raw.get("confidence") or "").strip()
        parts = [f"user_id={uid}", f"display={display[:80]}", f"source={source[:80]}"]
        if matched_alias:
            parts.append(f"matched_alias={matched_alias[:80]}")
        if confidence:
            parts.append(f"confidence={confidence[:16]}")
        rows.append("- " + "; ".join(parts))
    if not rows:
        return []
    return [
        "【可引用用户】",
        "用途: 仅用于识别当前消息明确指向的用户及生成准确回复/@；不得据此直接修改用户数据。",
        *rows,
    ]


def _plugin_prompt_fragments(payload: dict[str, Any]) -> list[dict[str, Any]]:
    fragments = payload.get("plugin_prompt_fragments")
    if not isinstance(fragments, list):
        return []
    accepted: list[dict[str, Any]] = []
    seen_slots: set[str] = set()
    for fragment in fragments[:16]:
        if not isinstance(fragment, dict) or set(fragment) != {"slot", "priority", "lines", "owner", "manifest_position"}:
            continue
        slot = fragment.get("slot")
        priority = fragment.get("priority")
        lines = fragment.get("lines")
        owner = fragment.get("owner")
        position = fragment.get("manifest_position")
        if (
            not isinstance(slot, str)
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", slot)
            or slot in seen_slots
            or isinstance(priority, bool)
            or not isinstance(priority, int)
            or not 1 <= priority <= 99
            or not isinstance(lines, list)
            or len(lines) > 19
            or any(not isinstance(line, str) or not line.strip() or len(line) > 600 for line in lines)
            or not isinstance(owner, str)
            or not owner.strip()
            or isinstance(position, bool)
            or not isinstance(position, int)
            or position < 0
        ):
            continue
        seen_slots.add(slot)
        accepted.append({
            "slot": slot,
            "priority": priority,
            "lines": list(lines),
            "owner": owner,
            "manifest_position": position,
        })
    return sorted(accepted, key=lambda fragment: (
        int(fragment["priority"]),
        int(fragment["manifest_position"]),
        str(fragment["owner"]),
        str(fragment["slot"]),
    ))


def prompt_fragments_for_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    merged = dict(payload)
    fragments = list(merged.get("plugin_prompt_fragments") or [])
    profile = execution_profile_for_payload(payload)
    owner = str(profile.get("owner") or "").strip()
    position = profile.get("manifest_position")
    if owner and isinstance(position, int):
        declared = profile.get("prompt_fragments") if isinstance(profile.get("prompt_fragments"), list) else []
        for fragment in declared:
            if isinstance(fragment, dict):
                fragments.append({**fragment, "owner": owner, "manifest_position": position})
    merged["plugin_prompt_fragments"] = fragments
    return _plugin_prompt_fragments(merged)


def message_text_for_payload(payload: dict[str, Any]) -> str:
    current = str(payload.get("current_user_message", "") or "").strip()
    base = current or str(payload.get("user_input_with_ids", "") or payload.get("user_input_with_user_id", "") or payload.get("content", "") or "")
    speaker = payload.get("current_speaker") if isinstance(payload.get("current_speaker"), dict) else {}
    quoted = payload.get("quoted_context") if isinstance(payload.get("quoted_context"), dict) else {}
    quoted_text = str(quoted.get("text") or payload.get("quoted_context_text") or "").strip()
    quoted_author = str(quoted.get("author") or quoted.get("sender") or quoted.get("nickname") or quoted.get("user_id") or "").strip()
    quoted_present = bool(quoted.get("present")) or bool(quoted_text)
    fragments = prompt_fragments_for_payload(payload)
    if not str(speaker.get("user_id") or "").strip() and fragments:
        plan = PromptPlan(scene="task")
        for fragment in fragments:
            plan.add(
                f"plugin:{str(fragment['slot'])}",
                list(fragment["lines"]),
                source=f"plugin_prompt_fragment:{str(fragment['owner'])}",
                priority=int(fragment["priority"]),
                selected_reason="plugin_declared_qqma_prompt_fragment",
            )
        plan.add("current_task", ["【当前任务消息】", base], source="payload.current_user_message", priority=90)
        payload["_prompt_plan"] = plan.audit()
        return plan.render()
    if not str(speaker.get("user_id") or "").strip():
        return base
    roles = speaker.get("roles") if isinstance(speaker.get("roles"), list) else []
    role_text = "/".join([str(item) for item in roles if str(item).strip()][:3]) or "normal"
    group_id = canonical_group_id(speaker.get("group_id") or "")
    is_group = bool(group_id)
    plan = PromptPlan(scene="group_chat" if is_group else "private_chat")
    for fragment in fragments:
        plan.add(
            f"plugin:{str(fragment['slot'])}",
            list(fragment["lines"]),
            source=f"plugin_prompt_fragment:{str(fragment['owner'])}",
            priority=int(fragment["priority"]),
            selected_reason="plugin_declared_qqma_prompt_fragment",
        )
    plan.add("mentioned_users", _mentioned_user_context_lines(payload), source="payload.mentioned_users", priority=40)
    if quoted_present:
        quote_lines = ["【被引用内容】", f"发送人: {quoted_author or '未知'}"]
        if quoted.get("quoted_message_id"):
            quote_lines.append(f"message_id: {str(quoted.get('quoted_message_id') or '')}")
        if quoted.get("user_id"):
            quote_lines.append(f"user_id: {str(quoted.get('user_id') or '')}")
        if quoted.get("image_count"):
            quote_lines.append(f"图片数: {int(quoted.get('image_count') or 0)}")
        if quoted_text:
            quote_lines.append(f"内容: {quoted_text}")
        plan.add("quoted_context", quote_lines, source="payload.quoted_context", priority=50, selected_reason="quoted_context_present")
    speaker_fields = [f"uid={str(speaker.get('user_id') or '')}"]
    if is_group:
        speaker_fields.append(f"gid={group_id}")
        for label, value in (("card", speaker.get("card")), ("title", speaker.get("title") or speaker.get("special_title")), ("grole", speaker.get("group_role"))):
            if str(value or "").strip():
                speaker_fields.append(f"{label}={str(value).strip()}")
    if str(speaker.get("nickname") or "").strip():
        speaker_fields.append(f"qq={str(speaker.get('nickname') or '').strip()}")
    speaker_fields.append(f"role={role_text}")
    plan.add("speaker_identity", ["【当前发言人】", ";".join(speaker_fields)], source="payload.current_speaker", priority=60)
    plan.add("current_message", ["【当前用户消息】", base], source="payload.current_user_message", priority=100)
    payload["_prompt_plan"] = plan.audit()
    return plan.render()


def image_facts_for_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    source_facts = payload.get("source_facts") if isinstance(payload.get("source_facts"), list) else []
    attachment_facts = payload.get("attachments") if isinstance(payload.get("attachments"), list) else []
    image_source_role = str(execution_profile_for_payload(payload).get("image_source_role") or "").strip()
    facts: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in [*source_facts, *attachment_facts]:
        if not isinstance(item, dict) or not str(item.get("path") or "").strip():
            continue
        fact_type = str(item.get("type") or "").strip()
        if fact_type and fact_type != "qq_chat_image_path":
            continue
        key = (str(item.get("path") or "").strip(), str(item.get("media_ref") or "").strip())
        if key in seen:
            continue
        seen.add(key)
        facts.append(item)
        if not image_source_role and len(facts) >= IMAGE_TOOL_SOURCE_LIMIT:
            break
    if image_source_role:
        return [item for item in facts if str(item.get("role") or "") == image_source_role][-1:]
    return facts


def should_force_direct_image_read(payload: dict[str, Any]) -> bool:
    return bool(execution_profile_for_payload(payload).get("force_direct_image") is True and payload.get("source_facts"))


def requires_final_reply_only(payload: dict[str, Any]) -> bool:
    return bool(image_facts_for_payload(payload))


def _mime_for_image_path(path: str) -> str:
    mime = str(mimetypes.guess_type(str(path or ""))[0] or "").strip()
    return mime if mime.startswith("image/") else "image/jpeg"


def _model_direct_image_bytes(path: Path, mime_type: str) -> tuple[bytes, str, str]:
    raw = path.read_bytes()
    if len(raw) <= DIRECT_IMAGE_INLINE_MAX_BYTES:
        return raw, mime_type, path.name
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as image:
            rgb = image.convert("RGB")
            best: bytes | None = None
            for quality in (85, 80, 75, 70):
                buffer = io.BytesIO()
                rgb.save(buffer, format="JPEG", quality=quality, optimize=True)
                candidate = buffer.getvalue()
                if best is None or len(candidate) < len(best):
                    best = candidate
                if len(candidate) <= DIRECT_IMAGE_INLINE_MAX_BYTES:
                    return candidate, "image/jpeg", f"{path.stem}.inline.jpg"
            if best:
                return best, "image/jpeg", f"{path.stem}.inline.jpg"
    except Exception as exc:
        _log("image_direct_attachment_compress_failed", {"path_name": path.name[:120], "error_type": exc.__class__.__name__})
    return raw, mime_type, path.name


def attachments_for_model_direct(
    image_facts: list[dict[str, Any]],
    *,
    byte_loader: Any = None,
) -> list[dict[str, Any]]:
    loader = byte_loader or _model_direct_image_bytes
    attachments: list[dict[str, Any]] = []
    for item in image_facts[:IMAGE_TOOL_SOURCE_LIMIT]:
        path = Path(str(item.get("path") or "").strip())
        mime_type = str(item.get("mimeType") or item.get("mime_type") or _mime_for_image_path(path.name))
        try:
            image_bytes, attachment_mime, file_name = loader(path, mime_type)
            content = base64.b64encode(image_bytes).decode("ascii")
        except Exception as exc:
            _log("image_direct_attachment_read_failed", {"path_name": path.name[:120], "error_type": exc.__class__.__name__})
            continue
        attachments.append({"type": "image", "mimeType": attachment_mime, "fileName": file_name, "content": content})
    return attachments


def extra_system_prompt_for_payload(payload: dict[str, Any]) -> str:
    return str(execution_profile_for_payload(payload).get("extra_system_prompt") or "")


def model_response_contract(plugin_output_fields: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Compile the one response contract from enabled plugin declarations."""
    schema = copy.deepcopy(MODEL_RESPONSE_SCHEMA)
    metadata_properties = schema["properties"]["metadata"]["properties"]
    field_owners: dict[str, str] = {}
    for item in plugin_output_fields or []:
        if not isinstance(item, dict) or set(item) - {"plugin", "field", "schema", "manifest_position"}:
            raise ValueError("invalid AIR plugin model-output declaration")
        plugin = str(item.get("plugin") or "").strip()
        field_name = str(item.get("field") or "").strip()
        field_schema = item.get("schema")
        if (
            not plugin
            or not _MODEL_OUTPUT_FIELD.fullmatch(field_name)
            or field_name in metadata_properties
            or not isinstance(field_schema, dict)
        ):
            raise ValueError("invalid AIR plugin model-output declaration")
        try:
            Draft202012Validator.check_schema(field_schema)
        except Exception as exc:
            raise ValueError("invalid AIR plugin model-output schema") from exc
        metadata_properties[field_name] = copy.deepcopy(field_schema)
        field_owners[f"metadata.{field_name}"] = plugin
    contract = {
        "contract": MODEL_RESPONSE_CONTRACT,
        "format": "json_schema",
        "strict": True,
        "schema": schema,
        "field_owners": field_owners,
    }
    encoded = json.dumps(contract, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > _MODEL_RESPONSE_CONTRACT_MAX_BYTES:
        raise ValueError("AIR model response contract is too large")
    return contract


def model_response_system_prompt(response_contract: dict[str, Any] | None = None) -> str:
    contract = response_contract or model_response_contract()
    schema = json.dumps(contract["schema"], ensure_ascii=False, separators=(",", ":"))
    return (
        "【AIR 模型回复契约】\n"
        "本轮最终回复必须只包含一个 JSON 对象，不得添加 Markdown 代码围栏、解释或前后文字。"
        "对象必须严格匹配以下 JSON Schema；即使拒绝回答也必须返回合法对象。"
        "reply 只能放最终展示给用户的正文或精确控制词；任何结构化字段都必须放入 metadata，"
        "禁止把 user_id、message_id、reply 等键再次拼成字符串塞回 reply。\n"
        f"{schema}"
    )


def model_response_serialization_reminder() -> str:
    """Keep the transport contract visible at the final user-message boundary."""
    return (
        "【AIR 输出格式提醒】本轮最终输出只能是符合已注入 AIR JSON Schema 的一个 JSON 对象；"
        "不得输出 Markdown、解释或对象外文字。NO_REPLY、POKE 等控制词只能作为 JSON 的 reply 字段值，"
        "不得裸输出。"
    )


def _validated_model_response_contract(response_contract: Any) -> dict[str, Any]:
    """Validate the closed contract envelope and its field ownership map."""
    if (
        not isinstance(response_contract, dict)
        or set(response_contract) != {"contract", "format", "strict", "schema", "field_owners"}
        or response_contract.get("contract") != MODEL_RESPONSE_CONTRACT
        or response_contract.get("format") != "json_schema"
        or response_contract.get("strict") is not True
        or not isinstance(response_contract.get("schema"), dict)
        or not isinstance(response_contract.get("field_owners"), dict)
    ):
        raise ValueError("invalid AIR model response contract")
    schema = response_contract["schema"]
    metadata_schema = (
        schema.get("properties", {}).get("metadata")
        if isinstance(schema.get("properties"), dict) else None
    )
    metadata_properties = (
        metadata_schema.get("properties")
        if isinstance(metadata_schema, dict) else None
    )
    owners = response_contract["field_owners"]
    expected_paths = {
        f"metadata.{field_name}"
        for field_name in metadata_properties or {}
    } if isinstance(metadata_properties, dict) else set()
    if (
        not isinstance(metadata_schema, dict)
        or metadata_schema.get("type") != "object"
        or metadata_schema.get("additionalProperties") is not False
        or not isinstance(metadata_properties, dict)
        or set(owners) != expected_paths
        or any(
            not isinstance(owner, str)
            or not owner.strip()
            or not _MODEL_OUTPUT_FIELD.fullmatch(path.removeprefix("metadata."))
            for path, owner in owners.items()
        )
    ):
        raise ValueError("invalid AIR model response contract")
    try:
        Draft202012Validator.check_schema(schema)
    except Exception as exc:
        raise ValueError("invalid AIR model response contract") from exc
    reconstructed = model_response_contract([
        {
            "plugin": owners[f"metadata.{field_name}"],
            "field": field_name,
            "schema": field_schema,
        }
        for field_name, field_schema in metadata_properties.items()
    ])
    if response_contract != reconstructed:
        raise ValueError("invalid AIR model response contract")
    return response_contract


def validate_model_response(reply: Any, response_contract: dict[str, Any] | None = None) -> dict[str, Any]:
    """Reject any adapter completion that does not match AIR's canonical schema."""
    if not isinstance(reply, dict):
        raise ValueError("AIR model response must be a JSON object")
    contract = _validated_model_response_contract(response_contract or model_response_contract())
    schema = contract["schema"]
    try:
        Draft202012Validator(schema).validate(reply)
    except ValidationError as exc:
        location = ".".join(str(part) for part in exc.absolute_path) or "$"
        raise ValueError(f"AIR model response schema mismatch at {location}") from exc
    return reply


def direct_image_payload(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    out["model_direct_image_read"] = True
    message = str(out.get("current_user_message") or "")
    if message:
        out["current_user_message"] = message.replace(
            "请调用 image 工具读取这些本地图片路径，并结合当前文字作答",
            "图片已作为模型附件提供，请直接查看附件并结合当前文字作答",
        )
    return out


def build_model_request(
    payload: dict[str, Any],
    *,
    plugin_output_fields: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compile one already-routed AIR turn for any external model adapter."""
    if not isinstance(payload, dict):
        raise ValueError("invalid AIR model payload")
    image_facts = image_facts_for_payload(payload)
    prompt_payload = direct_image_payload(payload) if image_facts else dict(payload)
    profile = execution_profile_for_payload(prompt_payload)
    if profile.get("message_mode") == "current_user_message":
        message = str(prompt_payload.get("current_user_message") or prompt_payload.get("content") or "").strip()
    else:
        message = message_text_for_payload(prompt_payload).strip()
    if not message:
        raise ValueError("AIR model message is empty")
    attachments = attachments_for_model_direct(image_facts)
    if len(attachments) != len(image_facts):
        raise ValueError("AIR image attachment preparation was incomplete")
    message = f"{message}\n\n{model_response_serialization_reminder()}"
    content: list[dict[str, Any]] = [{"type": "text", "text": message}]
    content.extend({
        "type": "image",
        "mediaType": item["mimeType"],
        "data": item["content"],
        "name": item["fileName"],
    } for item in attachments)
    response_contract = model_response_contract(plugin_output_fields)
    extra_system_prompt = "\n\n".join(filter(None, (
        extra_system_prompt_for_payload(prompt_payload).strip(),
        model_response_system_prompt(response_contract),
    )))
    return {
        "contract": MODEL_REQUEST_CONTRACT,
        "task_type": str(payload.get("task_type") or "chat"),
        "model": str(payload.get("model") or ""),
        "content": content,
        "extra_system_prompt": extra_system_prompt,
        "response_contract": response_contract,
        "prompt_plan": dict(prompt_payload.get("_prompt_plan") or {}) if isinstance(prompt_payload.get("_prompt_plan"), dict) else {},
    }
