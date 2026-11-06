"""Validated media ingress for the AIR MCP surface.

Adapters upload bytes because their host filesystem is not shared with the AIR
container. AIR owns validation and durable storage; the existing MEDIA/AUDIO/
VIDEO/FILE directives remain the only outbound delivery mechanism.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import os
import re
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

DIRECTIVE_RE = re.compile(r"^\s*(MEDIA|AUDIO|VIDEO|FILE)\s*:\s*(.+?)\s*$", re.IGNORECASE)
MEDIA_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/amr": ".amr",
    "audio/webm": ".weba",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "application/octet-stream": ".bin",
}
KIND_PREFIX = {"image": "MEDIA", "audio": "AUDIO", "video": "VIDEO", "file": "FILE"}
MAX_MEDIA_ITEMS = 6
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_AUDIO_BYTES = 16 * 1024 * 1024
MAX_VIDEO_BYTES = 16 * 1024 * 1024
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_BASE64_CHARS = 4 * ((max(MAX_IMAGE_BYTES, MAX_AUDIO_BYTES, MAX_VIDEO_BYTES, MAX_FILE_BYTES) + 2) // 3)
DEFAULT_MEDIA_ROOT = "/var/lib/alyx/media"
_ACCOUNT_RE = re.compile(r"[^A-Za-z0-9_-]")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]")


def media_root(root: str | Path | None = None) -> Path:
    if root is not None:
        return Path(root)
    return Path(os.environ.get("ALYX_MEDIA_ROOT") or DEFAULT_MEDIA_ROOT)


def _sniff_image_type(raw: bytes) -> str | None:
    if len(raw) >= 8 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(raw) >= 3 and raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(raw) >= 6 and raw[:6] in {b"GIF87a", b"GIF89a"}:
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def _kind_for(media_type: str, kind: Any) -> str:
    if isinstance(kind, str) and kind in KIND_PREFIX:
        return kind
    prefix = str(media_type or "").split("/", 1)[0].lower()
    return prefix if prefix in KIND_PREFIX else "file"


def _limit_for(kind: str) -> int:
    return {
        "image": MAX_IMAGE_BYTES,
        "audio": MAX_AUDIO_BYTES,
        "video": MAX_VIDEO_BYTES,
        "file": MAX_FILE_BYTES,
    }[kind]


def _decode_item(item: Any) -> tuple[bytes, str, str, str]:
    if not isinstance(item, dict) or set(item) - {"kind", "mediaType", "data", "name"}:
        raise ValueError("invalid AIR media item")
    encoded = item.get("data")
    media_type = str(item.get("mediaType") or "").strip().lower()
    name = str(item.get("name") or "").strip()
    if not isinstance(encoded, str) or not encoded or len(encoded) > MAX_BASE64_CHARS:
        raise ValueError("AIR media item is too large or not base64")
    if not media_type and item.get("kind") == "file":
        media_type = "application/octet-stream"
    if "/" not in media_type:
        raise ValueError("AIR media item has no media type")
    kind = _kind_for(media_type, item.get("kind"))
    limit = _limit_for(kind)
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("AIR media item is not valid base64") from exc
    if not raw or len(raw) > limit:
        raise ValueError("AIR media item is too large")
    if kind == "image":
        actual = _sniff_image_type(raw)
        if actual is None or actual != media_type:
            raise ValueError("AIR media image type mismatch")
        try:
            with Image.open(io.BytesIO(raw)) as image:
                image.verify()
        except Exception as exc:
            raise ValueError("AIR media image is invalid") from exc
    if not name:
        name = f"{kind}-{hashlib.sha256(raw).hexdigest()[:12]}{MEDIA_EXTENSIONS.get(media_type, '.bin')}"
    name = _SAFE_NAME_RE.sub("_", name)[:160] or f"{kind}.bin"
    return raw, kind, media_type, name


def store_outbound_media(
    account: str,
    items: Any,
    *,
    root: str | Path | None = None,
) -> list[dict[str, str]]:
    """Validate and durably store uploaded media; return runtime descriptors."""
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > MAX_MEDIA_ITEMS:
        raise ValueError("invalid AIR media list")
    if not items:
        return []
    account_text = str(account or "").strip()
    if not account_text:
        raise ValueError("AIR media account is missing")
    account_key = _ACCOUNT_RE.sub("", account_text) or hashlib.sha256(account_text.encode("utf-8")).hexdigest()[:16]
    decoded = [_decode_item(item) for item in items]
    if sum(len(item[0]) for item in decoded) > MAX_TOTAL_BYTES:
        raise ValueError("AIR media total size is too large")
    stored: list[dict[str, str]] = []
    for raw, kind, media_type, name in decoded:
        directory = media_root(root) / "outbound" / account_key / kind
        directory.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(raw).hexdigest()
        target = directory / f"{digest}{MEDIA_EXTENSIONS.get(media_type, '.bin')}"
        if not target.is_file():
            temporary = target.with_name(f"{target.name}.{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_bytes(raw)
                os.replace(temporary, target)
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        stored.append({"kind": kind, "mediaType": media_type, "name": name, "path": str(target)})
    return stored


def store_outbound_images(account: str, items: Any, *, root: str | Path | None = None) -> list[str]:
    """Compatibility wrapper for callers that only send images."""
    return [item["path"] for item in store_outbound_media(account, items, root=root) if item["kind"] == "image"]


def _descriptor(raw: Any) -> tuple[str, str, str]:
    if isinstance(raw, dict):
        kind = str(raw.get("kind") or "image")
        return (
            kind if kind in KIND_PREFIX else "file",
            str(raw.get("path") or "").strip(),
            str(raw.get("name") or "").strip(),
        )
    return "image", str(raw or "").strip(), ""


def append_media_directives(reply: str, media: list[Any] | None) -> str:
    """Append one idempotent typed directive per stored runtime path."""
    body = str(reply or "").strip()
    lines = body.splitlines() if body else []
    present = {
        match.group(2).split("|", 1)[0].strip().strip('"\'')
        for line in lines
        if (match := DIRECTIVE_RE.match(line))
    }
    for raw in media or []:
        kind, path, name = _descriptor(raw)
        if not path or path in present:
            continue
        present.add(path)
        value = f"{path}|{name}" if kind == "file" and name else path
        lines.append(f"{KIND_PREFIX[kind]}:{value}")
    return "\n".join(lines).strip()
