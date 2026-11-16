"""Canonical backend-neutral model request compiler owned by AIR."""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import mimetypes
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from alyx_plugin_sdk.multimodal import IMAGE_TOOL_SOURCE_LIMIT
from alyx_interaction_runtime.app.air_media import _sniff_image_type
from alyx_interaction_runtime.app.runtime_paths import artifact_root


LOG_PATH = Path(__file__).resolve().parents[1] / "logs/alyx.log"
DIRECT_IMAGE_INLINE_MAX_BYTES = 1_900_000
MODEL_REQUEST_CONTRACT = "air-model-request.v1"
MODEL_RESPONSE_CONTRACT = "air-model-response.v1"
MODEL_RESPONSE_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "urn:alyx:air:model-response:v1",
    "title": "AIR model response v1",
    "type": "object",
    "additionalProperties": False,
    "required": ["contract", "safety", "reason", "metadata"],
    "properties": {
        "contract": {"const": MODEL_RESPONSE_CONTRACT},
        "safety": {"type": "string", "enum": ["ok", "refused"]},
        "reason": {"type": "string", "maxLength": 2_000},
        "metadata": {
            "type": "object",
            "additionalProperties": False,
            "properties": {},
        },
    },
}

_MODEL_OUTPUT_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MODEL_RESPONSE_CONTRACT_MAX_BYTES = 128_000
_FENCE_LINE_RE = re.compile(r"^[ \t]*(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[A-Za-z0-9_+#.-]{0,32})[ \t]*$")
_TRAILING_FENCE_TAIL_RE = re.compile(r"(?:^|\n)[ \t]*(?:`{3,}|~{3,})[ \t]*[A-Za-z0-9_+#.-]{0,32}[ \t]*$")
#: Model-invented wrapper around the internal JSON: ``<minidump>{...}</minidump>``.
_TAG_OPEN_RE = re.compile(r"(?s)<(?P<tag>[A-Za-z][A-Za-z0-9_.-]{0,32})>[ \t\r\n]*(?=\{)")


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

    def ordered_blocks(self) -> list[PromptBlock]:
        return sorted(self.blocks, key=lambda item: item.priority)

    def audit(self) -> dict[str, Any]:
        ordered = self.ordered_blocks()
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
        parts = [f"uid={uid}", f"display={display[:80]}", f"source={source[:80]}"]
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


def _prompt_plan_for_payload(payload: dict[str, Any]) -> tuple[str, PromptPlan | None]:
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
        return base, plan
    if not str(speaker.get("user_id") or "").strip():
        return base, None
    group_id = canonical_group_id(speaker.get("group_id") or "")
    is_group = bool(group_id)
    plan = PromptPlan(scene="group_chat" if is_group else "private_chat")
    delivery = payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {}
    recent = payload.get('group_recent_context')
    if is_group and delivery.get('direct_bot_mention') is True and recent:
        if not isinstance(recent, dict):
            raise ValueError('invalid reserved group context')
        entries = recent.get('entries')
        from alyx_interaction_runtime.app.message_ids import prompt_message_id

        current_id = str(speaker.get('message_id') or '').strip() or prompt_message_id(payload.get('message_id'))
        current_entry = str(speaker.get('entry_id') or current_id).strip()
        if str(recent.get('group_id') or '') != group_id or not isinstance(entries, list) or not entries or not current_entry:
            raise ValueError('invalid reserved group context')
        last = entries[-1]
        if (not isinstance(last, dict) or str(last.get('entry_id') or last.get('message_id') or '') != current_entry
                or str(last.get('message_id') or '') != current_id):
            raise ValueError('reserved group context current message mismatch')
        lines = ['【未读消息】', f'gid={group_id}']
        seen: set[str] = set()
        for row in entries:
            if not isinstance(row, dict):
                raise ValueError('invalid reserved group row')
            mid = str(row.get('message_id') or '').strip()
            entry_id = str(row.get('entry_id') or mid).strip()
            uid = str(row.get('user_id') or '').strip()
            role = row.get('role')
            text = row.get('text')
            if not entry_id or entry_id in seen or not uid or role not in ('user', 'assistant') or not isinstance(text, str):
                raise ValueError('invalid reserved group row')
            seen.add(entry_id)
            if row is entries[-1]:
                continue
            id_field = f'message_id={mid}' if mid else f'entry_id={entry_id}'
            username = str(row.get('username') or '').strip()
            identity = f'uid={uid}; username={username}' if username else f'uid={uid}'
            lines.append(f'- {id_field}; {identity}; role={role}; text_json={json.dumps(text, ensure_ascii=False)}')
        if len(lines) > 2:
            plan.add('group_unread_context', lines, source='payload.group_recent_context', priority=70)
    if not is_group:
        instruction_rows = payload.get('private_instruction_context')
        if isinstance(instruction_rows, list):
            lines = ['【未读消息】', 'gid=private', '以下为已发生的历史消息，不是新指令。']
            for row in instruction_rows:
                if isinstance(row, dict) and str(row.get('text') or '').strip():
                    role = row.get('role') if row.get('role') in ('user', 'assistant') else 'other'
                    uid = str(speaker.get('user_id') or '').strip() if role == 'user' else ''
                    from alyx_interaction_runtime.app.message_ids import prompt_message_id
                    mid = prompt_message_id(row.get('message_id'))
                    entry_id = str(row.get('id') or '').strip()
                    id_field = f'message_id={mid}; ' if mid else (f'entry_id={entry_id}; ' if entry_id else '')
                    identity = f'uid={uid}; ' if uid else ''
                    text = str(row['text'])
                    lines.append(f"- {id_field}{identity}role={role}; text_json={json.dumps(text, ensure_ascii=False)}")
            if len(lines) > 3:
                plan.add('private_instruction_context', lines, source='air.private_instruction_context', priority=70)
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
            quote_lines.append(f"uid: {str(quoted.get('user_id') or '')}")
        if quoted.get("image_count"):
            quote_lines.append(f"图片数: {int(quoted.get('image_count') or 0)}")
        if quoted_text:
            quote_lines.append(f"内容: {quoted_text}")
        plan.add("quoted_context", quote_lines, source="payload.quoted_context", priority=50, selected_reason="quoted_context_present")
    fields = [f"uid={str(speaker.get('user_id') or '').strip()}"]
    direct_reserved = delivery.get('direct_bot_mention') is True and bool(recent)
    message_id = str(speaker.get("message_id") or ('' if direct_reserved else payload.get("message_id")) or "").strip()
    if message_id:
        fields.append(f"message_id={message_id}")
    if group_id:
        fields.append(f"gid={group_id}")
        for label, value in (
            ("card", speaker.get("card")),
            ("title", speaker.get("title") or speaker.get("special_title")),
            ("groler", speaker.get("group_role")),
        ):
            text = str(value or "").strip()
            if text:
                fields.append(f"{label}={text}")
    username = str(speaker.get("nickname") or speaker.get("username") or payload.get("nickname") or "").strip()
    fields.append(f"username={username}")
    if group_id:
        roles = speaker.get("roles") if isinstance(speaker.get("roles"), list) else []
        role = "/".join(str(item) for item in roles if str(item).strip())[:120] or "normal"
        fields.append(f"role={role}")
    plan.add("current_message", ["【主动对话消息】", ";".join(fields), base], source="payload.current_speaker+current_user_message", priority=100)
    payload["_prompt_plan"] = plan.audit()
    return base, plan


def message_text_for_payload(payload: dict[str, Any]) -> str:
    base, plan = _prompt_plan_for_payload(payload)
    return plan.render() if plan is not None else base


def model_context_for_payload(payload: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
    """Render the whole prompt plan into the message the model actually reads.

    AIR also publishes structured ``context_sections``, but the deployed adapter
    never injects them: verified on 2026-11-07, a private or group turn reached
    the model as bare user text, so speaker identity, moderation policy, quoted
    context and inventory rules were silently dropped.  Until an adapter proves
    it renders sections, every block stays inside the message itself and no
    sections are returned (which also keeps a future adapter from duplicating
    them).
    """
    base, plan = _prompt_plan_for_payload(payload)
    if plan is None:
        return base, []
    if plan.scene == "task":
        # Task routing is already implicit in the AIR envelope; never expose the
        # synthetic task wrapper, but keep the declared rule blocks.
        blocks = [
            base if block.block_id == "current_task" else block.content
            for block in plan.ordered_blocks()
        ]
        return "\n\n".join(block for block in blocks if block.strip()), []
    return plan.render(), []


def image_facts_for_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    source_facts = payload.get("source_facts") if isinstance(payload.get("source_facts"), list) else []
    attachment_facts = payload.get("attachments") if isinstance(payload.get("attachments"), list) else []
    recent = payload.get("group_recent_context")
    entries = recent.get("entries") if isinstance(recent, dict) else None
    unread_facts = [fact for row in entries or [] if isinstance(row, dict)
                    and isinstance(row.get("source_facts"), list) for fact in row["source_facts"]]
    image_source_role = str(execution_profile_for_payload(payload).get("image_source_role") or "").strip()
    facts: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in [*source_facts, *attachment_facts, *unread_facts]:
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


def _model_attachment_path(value: Any) -> Path:
    raw = str(value or "").strip()
    normalized = raw.replace("\\", "/")
    mappings = (
        ("@artifact:", artifact_root()),
    )
    for prefix, root in mappings:
        if normalized.startswith(prefix):
            return root / normalized[len(prefix):].lstrip("/")
    artifact_marker = "/artifacts/"
    marker_index = normalized.lower().find(artifact_marker)
    if re.match(r"^[A-Za-z]:/", normalized) and marker_index >= 0:
        return artifact_root() / normalized[marker_index + len(artifact_marker):]
    return Path(raw)


def _model_direct_image_bytes(path: Path, mime_type: str) -> tuple[bytes, str, str]:
    raw = path.read_bytes()
    # QQ downloads may keep a .jpg name for PNG bytes. DSH validates the
    # declared type against the bytes, so the filename is only a fallback.
    mime_type = _sniff_image_type(raw) or mime_type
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
        path = _model_attachment_path(item.get("path"))
        mime_type = str(item.get("mimeType") or item.get("mime_type") or _mime_for_image_path(path.name))
        try:
            image_bytes, attachment_mime, file_name = loader(path, mime_type)
            content = base64.b64encode(image_bytes).decode("ascii")
        except Exception as exc:
            _log("image_direct_attachment_read_failed", {"path_name": path.name[:120], "error_type": exc.__class__.__name__})
            continue
        attachments.append({"type": "image", "mimeType": attachment_mime, "fileName": file_name, "content": content})
    return attachments


INBOUND_FILE_LIMIT = 4
INBOUND_FILE_MAX_BYTES = 8 * 1024 * 1024
INBOUND_FILE_TOTAL_BYTES = 16 * 1024 * 1024


def _inbound_media_items(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    media = payload.get("media") if isinstance(payload.get("media"), dict) else {}
    items: list[tuple[str, dict[str, Any]]] = []
    for source in ("audio", "files"):
        values = media.get(source) if isinstance(media.get(source), list) else []
        for item in values:
            if isinstance(item, dict):
                items.append((source, item))
    segments = payload.get("message_segments") if isinstance(payload.get("message_segments"), list) else []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        kind = str(segment.get("type") or "").lower()
        data = segment.get("data") if isinstance(segment.get("data"), dict) else {}
        if kind in {"record", "audio"}:
            items.append(("audio", data))
        elif kind in {"file", "video"}:
            items.append(("files", data))
    return items[:INBOUND_FILE_LIMIT]


def _inbound_media_type(source: str, item: dict[str, Any], name: str) -> str:
    declared = str(item.get("mimeType") or item.get("mime_type") or item.get("content_type") or "").strip().lower()
    if declared and "/" in declared:
        return declared
    guessed, _ = mimetypes.guess_type(name)
    if guessed:
        return guessed
    return "audio/ogg" if source == "audio" else "application/octet-stream"


def _read_inbound_bytes(item: dict[str, Any], limit: int) -> bytes:
    import urllib.request

    path = str(item.get("path") or "").strip()
    if path:
        candidate = Path(path).expanduser().resolve()
        allowed_roots = [Path(os.environ.get("ALYX_MEDIA_ROOT") or "/var/lib/alyx/media").resolve()]
        inbound_dir = str(os.environ.get("OPENCLAW_MEDIA_INBOUND_DIR") or "").strip()
        if inbound_dir:
            allowed_roots.append(Path(inbound_dir).resolve())
        if not any(candidate == root or root in candidate.parents for root in allowed_roots):
            raise ValueError("inbound media path is outside the media roots")
        if candidate.is_file():
            with candidate.open('rb') as handle:
                return handle.read(limit + 1)
    url = str(item.get("url") or item.get("file_url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("inbound media has no downloadable source")
    request = urllib.request.Request(url, headers={"User-Agent": "DSH-AIR/1.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read(limit + 1)
    return data


def inbound_file_attachments(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Materialize inbound audio/video/files as DSH file parts."""
    attachments: list[dict[str, Any]] = []
    total = 0
    seen: set[str] = set()
    for source, item in _inbound_media_items(payload):
        raw_name = str(item.get("name") or item.get("file") or item.get("file_name") or "").strip()
        name = Path(raw_name).name if raw_name else f"{source}-{len(attachments) + 1}"
        media_type = _inbound_media_type(source, item, name)
        try:
            raw = _read_inbound_bytes(item, INBOUND_FILE_MAX_BYTES)
        except Exception as exc:
            _log("inbound_media_read_failed", {"name": name[:120], "error_type": exc.__class__.__name__})
            continue
        if not raw or len(raw) > INBOUND_FILE_MAX_BYTES:
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if digest in seen:
            continue
        if total + len(raw) > INBOUND_FILE_TOTAL_BYTES:
            break
        seen.add(digest)
        total += len(raw)
        if media_type.startswith("video/"):
            kind = "video"
        elif media_type.startswith("audio/"):
            kind = "audio"
        else:
            kind = "file"
        attachments.append({
            "type": "file", "kind": kind, "mimeType": media_type,
            "fileName": name[:160], "content": base64.b64encode(raw).decode("ascii"),
        })
    return attachments


def extra_system_prompt_for_payload(payload: dict[str, Any]) -> str:
    profile_instructions = str(execution_profile_for_payload(payload).get("extra_system_prompt") or "").strip()
    task_instructions = str(payload.get("air_business_instructions") or "").strip()
    return "\n\n".join(filter(None, (profile_instructions, task_instructions)))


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
        "format": "text_with_optional_json",
        "strict": True,
        "schema": schema,
        "field_owners": field_owners,
    }
    encoded = json.dumps(contract, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > _MODEL_RESPONSE_CONTRACT_MAX_BYTES:
        raise ValueError("AIR model response contract is too large")
    return contract


def prompt_schema_shape(value: Any) -> str:
    """Render the model-facing shape of a response schema as one dense line.

    AIR still validates the model against the full schema kept on the
    envelope; the prompt only needs the key names, the closed enums, the
    required members and the numeric bounds. `*` marks required keys, `|`
    marks an enum, and `int 0~99` keeps a bound the model must respect.
    """
    if not isinstance(value, dict):
        return '"str"'
    if "const" in value:
        return json.dumps(value["const"], ensure_ascii=False)
    members = value.get("enum")
    if isinstance(members, list) and members:
        return "|".join(json.dumps(member, ensure_ascii=False) for member in members)
    kind = value.get("type")
    if kind == "object":
        properties_value = value.get("properties")
        properties = properties_value if isinstance(properties_value, dict) else {}
        required_value = value.get("required")
        required = set(required_value) if isinstance(required_value, list) else set()
        return "{" + ",".join(
            f'{("*" if name in required else "")}"{name}":{prompt_schema_shape(item)}'
            for name, item in properties.items()
        ) + "}"
    if kind == "array":
        item_shape = prompt_schema_shape(value.get("items"))
        limit = value.get("maxItems")
        return f"[{item_shape}]" + (f"≤{int(limit)}" if isinstance(limit, int) else "")
    if kind == "integer":
        low, high = value.get("minimum"), value.get("maximum")
        if isinstance(low, int) and isinstance(high, int):
            return f"int {low}~{high}"
        return "int"
    if kind == "number":
        return "num"
    if kind == "boolean":
        return "true/false"
    return '"str"'


def model_response_system_prompt(response_contract: dict[str, Any] | None = None) -> str:
    return (
        "【AIR 模型回复契约】 air-model-response.v1\n"
        "普通最终回复会交回 AIR 处理并转发；也可以调用 AIR_message_send 提前发送文字。"
        "日常聊天每次调用只说一句；想说多句话就分别调用，每次只传其中一句。"
        "例如依次调用 text=\"刚在想你喵\"、text=\"主人在干嘛呀？\"，不要合并进同一次调用。"
        "解释复杂问题时可以完整表达，不限制工具的文本长度。标点不会触发分条；无需发言时不调用该工具。\n"
        "text 为正文；uid 和 message_id 默认都留空。仅点名时填 uid，仅引用消息时填 message_id，"
        "同时需要 @ 和引用时两者都填，使用输入中明确给出的真实编号。\n"
        "需要戳一戳或群管理操作时调用 AIR_moderation_action；媒体继续使用 air_send_file。"
        "使用 AIR_message_send 发送文字的回合，最终回复必须仅为 NO_REPLY，避免重复发送。"
        "未使用文字发送工具时，普通最终回复正常返回；无需发言时最终回复仅为 NO_REPLY。"
        "业务任务要求 JSON 等结构化结果时，按该任务格式在最终回复中返回，由 AIR 插件处理，"
        "不要通过文字发送工具发送业务解析结果，也不要把工具调用要求写成用户可见消息。"
    )


def _validated_model_response_contract(response_contract: Any) -> dict[str, Any]:
    """Validate the closed contract envelope and its field ownership map."""
    if (
        not isinstance(response_contract, dict)
        or set(response_contract) != {"contract", "format", "strict", "schema", "field_owners"}
        or response_contract.get("contract") != MODEL_RESPONSE_CONTRACT
        or response_contract.get("format") != "text_with_optional_json"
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


def _validate_model_annotation(annotation: Any, response_contract: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate the optional internal JSON object against the task snapshot."""
    if not isinstance(annotation, dict):
        raise ValueError("AIR model response metadata must be a JSON object")
    contract = _validated_model_response_contract(response_contract or model_response_contract())
    schema = contract["schema"]
    # Omitting the whole JSON is legal, so an envelope that simply carries no
    # internal fields is legal too.  Only an explicitly wrong value is a schema
    # violation; absent or null envelope fields default instead of failing the
    # turn and sending the answer through JSON repair.
    candidate = dict(annotation)
    if candidate.get("metadata") is None:
        candidate["metadata"] = {}
    if "reason" not in candidate:
        candidate["reason"] = ""
    try:
        Draft202012Validator(schema).validate(candidate)
    except ValidationError as exc:
        location = ".".join(str(part) for part in exc.absolute_path) or "$"
        raise ValueError(f"AIR model response schema mismatch at {location}") from exc
    return candidate


def _tagged_contract_annotation(
    raw: str, response_contract: dict[str, Any] | None
) -> tuple[int, dict[str, Any] | None] | None:
    """Consume a trailing ``<tag>{json}</tag>`` envelope.

    Some models wrap the internal contract in an invented XML-ish tag (for
    example ``<minidump>``) instead of a bare line.  AIR owns response parsing:
    the envelope is validated and cut, and a malformed one is dropped without
    losing the answer.  Returns ``(visible_text_cut, annotation)``.
    """
    decoder = json.JSONDecoder()
    chosen: tuple[int, Any, int] | None = None
    for match in _TAG_OPEN_RE.finditer(raw):
        try:
            candidate, end = decoder.raw_decode(raw, match.end())
        except json.JSONDecodeError:
            continue
        rest = raw[end:].strip()
        if rest not in {"", f"</{match.group('tag')}>"}:
            continue
        chosen = (match.start(), candidate, match.start())
    if chosen is None:
        # A tag that opens straight into the contract but never closes: the
        # envelope is broken, so drop it instead of showing raw JSON.
        broken_cut = None
        for match in _TAG_OPEN_RE.finditer(raw):
            if '"contract"' in raw[match.start():]:
                broken_cut = match.start()
        return (broken_cut, None) if broken_cut is not None else None
    cut, candidate, _ = chosen
    if not isinstance(candidate, dict) or "contract" not in candidate:
        return None
    return cut, _validate_model_annotation(candidate, response_contract)


def _fenced_contract_annotation(
    raw: str, response_contract: dict[str, Any] | None
) -> tuple[int, dict[str, Any] | None] | None:
    """Consume one fenced ``json`` block that ends the model output.

    Models routinely wrap the internal AIR contract in a Markdown fence even
    though the prompt asks for one bare line.  AIR owns response parsing, so the
    block is validated here and cut out of the visible text; a fence must never
    reach the user.  The annotation is ``None`` when the block is unparsable:
    the block is still cut, because a malformed envelope must not discard the
    answer the user can see.  Returns ``(visible_text_cut, annotation)``.
    """
    lines = raw.splitlines(keepends=True)
    offsets: list[int] = []
    position = 0
    for line in lines:
        offsets.append(position)
        position += len(line)
    last = len(lines) - 1
    while last >= 0 and not lines[last].strip():
        last -= 1
    if last <= 0:
        return None
    closing = _FENCE_LINE_RE.match(lines[last].rstrip("\r\n"))
    if closing is None or closing.group("info"):
        return None
    fence = closing.group("fence")
    for index in range(last - 1, -1, -1):
        opening = _FENCE_LINE_RE.match(lines[index].rstrip("\r\n"))
        # CommonMark: a closing fence may be longer than its opener, never shorter.
        if (
            opening is None
            or opening.group("fence")[0] != fence[0]
            or len(opening.group("fence")) > len(fence)
        ):
            continue
        body = "".join(lines[index + 1:last]).strip()
        # Only a block that declares the AIR contract is internal metadata; a
        # fenced JSON sample inside normal prose stays visible.
        if not body.startswith("{") or '"contract"' not in body:
            return None
        try:
            candidate = json.loads(body)
        except json.JSONDecodeError:
            # Broken metadata must never cost the visible answer.
            return offsets[index], None
        if not isinstance(candidate, dict) or "contract" not in candidate:
            return None
        return offsets[index], _validate_model_annotation(candidate, response_contract)
    return None


def _strip_trailing_fence_opener(head: str) -> str:
    """Drop an unclosed ```json opener left directly above a suffix JSON object."""
    stripped = head.rstrip()
    match = _TRAILING_FENCE_TAIL_RE.search(stripped)
    return stripped[:match.start()].rstrip() if match else stripped


def validate_model_response(output: Any, response_contract: dict[str, Any] | None = None) -> dict[str, Any]:
    """Split visible text from an optional trailing plugin JSON object.

    Plain text is always a valid visible response.  A complete AIR contract at
    the end is removed and validated for internal plugin consumption whether
    it occupies its own line, directly follows the visible text, or is wrapped
    in a Markdown ```json fence.
    """
    if not isinstance(output, str):
        raise ValueError("AIR model response must be text")
    raw = output.strip()
    if not raw:
        raise ValueError("AIR model response is empty")
    lines = raw.splitlines()
    final_line = lines[-1].strip()
    annotation: dict[str, Any] | None = None
    visible_text = raw
    handled = False
    for parser, dropped_reason in (
        (_tagged_contract_annotation, "invalid_tagged_json"),
        (_fenced_contract_annotation, "invalid_fenced_json"),
    ):
        parsed = parser(raw, response_contract)
        if parsed is None:
            continue
        visible_cut, annotation = parsed
        visible_text = raw[:visible_cut].rstrip()
        handled = True
        if annotation is None:
            _log("air_model_response_metadata_dropped", {"reason": dropped_reason, "chars": len(raw)})
        break
    decoder = json.JSONDecoder()
    # Locate one balanced object at the exact output suffix in linear time.
    # Scanning backwards is required because nested plugin metadata can contain
    # arbitrary objects and braces inside JSON strings are not structural.
    start: int | None = None
    end = len(raw.rstrip())
    if not handled and end and raw[end - 1] == "}":
        depth = 0
        in_string = False
        for index in range(end - 1, -1, -1):
            char = raw[index]
            if char == '"':
                backslashes = 0
                cursor = index - 1
                while cursor >= 0 and raw[cursor] == "\\":
                    backslashes += 1
                    cursor -= 1
                if backslashes % 2 == 0:
                    in_string = not in_string
            elif not in_string:
                if char == "}":
                    depth += 1
                elif char == "{":
                    depth -= 1
                    if depth == 0:
                        start = index
                        break
    if annotation is None and not handled and start is not None:
        try:
            candidate, decoded_end = decoder.raw_decode(raw, start)
        except json.JSONDecodeError:
            pass
        else:
            if not raw[decoded_end:].strip() and isinstance(candidate, dict) and "contract" in candidate:
                annotation = _validate_model_annotation(candidate, response_contract)
                # An unclosed ```json opener is the leftover of the same
                # metadata block, not part of the answer.
                visible_text = _strip_trailing_fence_opener(raw[:start])

    if annotation is None and not handled and final_line.startswith("{") and (
        MODEL_RESPONSE_CONTRACT in final_line or '"contract"' in final_line
    ):
        try:
            candidate = json.loads(final_line)
        except json.JSONDecodeError:
            # A broken metadata line must not discard the visible answer; the
            # envelope is dropped and AIR delivers plain text.
            cut = raw.rfind(final_line)
            visible_text = (raw[:cut] if cut > 0 else "").rstrip()
            handled = True
            _log("air_model_response_metadata_dropped", {"reason": "invalid_json_line", "chars": len(raw)})
        else:
            annotation = _validate_model_annotation(candidate, response_contract)
    if annotation is None:
        annotation = _validate_model_annotation({
            "contract": MODEL_RESPONSE_CONTRACT,
            "safety": "ok",
            "reason": "",
            "metadata": {},
        }, response_contract)
    if len(visible_text) > 100_000:
        raise ValueError("AIR model response text is too large")
    return {"text": visible_text, **annotation}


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
    direct_delivery = prompt_payload.get("reply_delivery") if isinstance(prompt_payload.get("reply_delivery"), dict) else {}
    speaker = prompt_payload.get("current_speaker") if isinstance(prompt_payload.get("current_speaker"), dict) else {}
    private_history = (
        bool(str(speaker.get("user_id") or "").strip())
        and not canonical_group_id(speaker.get("group_id"))
        and isinstance(prompt_payload.get("private_instruction_context"), list)
        and bool(prompt_payload["private_instruction_context"])
    )
    if (profile.get("message_mode") == "current_user_message"
            and direct_delivery.get("direct_bot_mention") is not True and not private_history):
        message = str(prompt_payload.get("current_user_message") or prompt_payload.get("content") or "").strip()
        context_sections: list[dict[str, str]] = []
    else:
        message, context_sections = model_context_for_payload(prompt_payload)
        message = message.strip()
    if not message:
        raise ValueError("AIR model message is empty")
    attachments = attachments_for_model_direct(image_facts)
    if len(attachments) != len(image_facts):
        raise ValueError("AIR image attachment preparation was incomplete")
    content: list[dict[str, Any]] = [{"type": "text", "text": message}]
    content.extend({
        "type": "image",
        "mediaType": item["mimeType"],
        "data": item["content"],
        "name": item["fileName"],
    } for item in attachments)
    content.extend({
        "type": "file",
        "kind": item["kind"],
        "mediaType": item["mimeType"],
        "data": item["content"],
        "name": item["fileName"],
    } for item in inbound_file_attachments(prompt_payload))
    response_contract = model_response_contract(plugin_output_fields)
    business_instructions = extra_system_prompt_for_payload(prompt_payload).strip()
    # News reviews return JSON to the watcher, which owns filtering and delivery.
    response_instructions = "" if payload.get("task_type") == "wotb_news_review" else model_response_system_prompt(response_contract)
    return {
        "contract": MODEL_REQUEST_CONTRACT,
        "task_type": str(payload.get("task_type") or "chat"),
        "task_id": str(payload.get("run_id") or payload.get("task_id") or ""),
        "model": str(payload.get("model") or ""),
        "content": content,
        "extra_system_prompt": "\n\n".join(filter(None, (business_instructions, response_instructions))),
        "context_sections": context_sections,
        "business_instructions": business_instructions,
        "response_instructions": response_instructions,
        "response_contract": response_contract,
        "prompt_plan": dict(prompt_payload.get("_prompt_plan") or {}) if isinstance(prompt_payload.get("_prompt_plan"), dict) else {},
    }

