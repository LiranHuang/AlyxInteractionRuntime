from __future__ import annotations

import threading
import time
from collections.abc import Callable
import re
from typing import Any


class MentionedImageTextPairer:
    """Keep a short-lived explicit-mention image hold until its text arrives.

    This is an in-process inbound transport compatibility adapter.  It neither
    decides whether a message is eligible nor performs audit, routing, or
    delivery; the webhook owns those concerns.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = 300,
        max_entries: int = 200,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._ttl_seconds = float(ttl_seconds)
        self._max_entries = int(max_entries)
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str], dict[str, Any]] = {}

    @staticmethod
    def _key(group_id: str, user_id: str) -> tuple[str, str]:
        return (str(group_id or '').strip(), str(user_id or '').strip())

    @staticmethod
    def is_explicit_self_mention_image_only(message_segments: list[dict] | None, self_id: str) -> bool:
        """Recognize the standard OneBot ``@self + image`` array form exactly."""
        sid = str(self_id or '').strip()
        if not sid:
            return False
        saw_image = False
        saw_self_at = False
        sticker_markers = {
            'emoji_id', 'emojiId', 'emoji_package_id', 'emojiPackageId',
            'key', 'summary', 'face_id', 'faceId', 'template_id', 'templateId',
        }
        sticker_subtypes = {'sticker', 'emoji', 'mface', 'market_face', 'marketface', 'face'}
        for segment in message_segments or []:
            if not isinstance(segment, dict):
                return False
            segment_type = str(segment.get('type') or '').strip().lower()
            data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
            if segment_type == 'image':
                subtype = str(data.get('sub_type') or data.get('subType') or data.get('subtype') or '').strip().lower()
                if any(str(data.get(key) or '').strip() for key in sticker_markers) or subtype in sticker_subtypes:
                    return False
                saw_image = True
            elif segment_type == 'at':
                if str(data.get('qq') or '').strip() != sid:
                    return False
                saw_self_at = True
            elif segment_type == 'text':
                if str(data.get('text') or '').strip():
                    return False
            else:
                return False
        return saw_self_at and saw_image

    @staticmethod
    def text_without_explicit_self_mentions(message_segments: list[dict] | None, self_id: str, fallback: str) -> str:
        """Render text segments while omitting transport-only mentions of this bot."""
        sid = str(self_id or '').strip()
        parts: list[str] = []
        for segment in message_segments or []:
            if not isinstance(segment, dict):
                continue
            segment_type = str(segment.get('type') or '').strip().lower()
            data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
            if segment_type == 'text':
                parts.append(str(data.get('text') or ''))
            elif segment_type == 'at' and str(data.get('qq') or '').strip() != sid:
                label = str(data.get('name') or data.get('display') or data.get('qq') or '').strip()
                if label:
                    parts.append(f' @{label} ')
        rendered = re.sub(r'\s+', ' ', ''.join(parts)).strip()
        return rendered or str(fallback or '').strip()

    def _prune_locked(self, now: float | None = None) -> None:
        ts = float(now if now is not None else self._clock())
        expired = [
            key for key, item in self._entries.items()
            if ts - float(item.get('created_at', 0) or 0) > self._ttl_seconds
        ]
        for key in expired:
            self._entries.pop(key, None)
        if len(self._entries) > self._max_entries:
            oldest = sorted(
                self._entries.items(),
                key=lambda pair: float(pair[1].get('created_at', 0) or 0),
            )
            for key, _ in oldest[:len(self._entries) - self._max_entries]:
                self._entries.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def hold(
        self,
        envelope: dict[str, Any],
        body: dict[str, Any],
        raw_text: str,
        clean_content: str,
        message_segments: list[dict],
        *,
        group_id: str,
        user_id: str,
        display_name: str,
        sender_card: str,
        nickname: str,
        sender_title: str,
        sender_role: str,
        ingress_started_at: float,
        group_memory_recorded: bool,
        suppress_transport_only_self_mention: bool = False,
    ) -> dict[str, Any] | None:
        key = self._key(group_id, user_id)
        if not key[0] or not key[1]:
            return None
        message_id = str((envelope or {}).get('message_id') or '').strip()
        item = {
            'envelope': dict(envelope or {}),
            'body': dict(body or {}),
            'raw_text': '' if suppress_transport_only_self_mention else str(raw_text or ''),
            'clean_content': '' if suppress_transport_only_self_mention else str(clean_content or ''),
            'message_segments': list(message_segments or []),
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'display_name': str(display_name or ''),
            'sender_card': str(sender_card or ''),
            'nickname': str(nickname or ''),
            'sender_title': str(sender_title or ''),
            'sender_role': str(sender_role or ''),
            'ingress_started_at': float(ingress_started_at or self._clock()),
            'group_memory_recorded': bool(group_memory_recorded),
            'image_message_ids': [message_id] if message_id else [],
            'created_at': self._clock(),
        }
        with self._lock:
            self._prune_locked()
            previous = self._entries.get(key)
            if isinstance(previous, dict):
                previous_envelope = previous.get('envelope') if isinstance(previous.get('envelope'), dict) else {}
                previous_media = previous_envelope.get('media') if isinstance(previous_envelope.get('media'), dict) else {}
                next_media = item['envelope'].get('media') if isinstance(item['envelope'].get('media'), dict) else {}
                previous_envelope['media'] = {
                    'images': list(previous_media.get('images') or []) + list(next_media.get('images') or []),
                    'audio': list(previous_media.get('audio') or []),
                    'files': list(previous_media.get('files') or []),
                }
                for media_key, value in next_media.items():
                    previous_envelope['media'].setdefault(media_key, value)
                previous['envelope'] = previous_envelope
                previous['message_segments'] = list(previous.get('message_segments') or []) + list(item.get('message_segments') or [])
                previous['group_memory_recorded'] = bool(previous.get('group_memory_recorded')) or bool(item.get('group_memory_recorded'))
                previous_ids = [str(mid) for mid in list(previous.get('image_message_ids') or []) if str(mid)]
                for mid in item['image_message_ids']:
                    if mid not in previous_ids:
                        previous_ids.append(mid)
                previous['image_message_ids'] = previous_ids
                previous['created_at'] = item['created_at']
                item = previous
            self._entries[key] = item
        return item

    def pop(self, group_id: str, user_id: str) -> dict[str, Any] | None:
        key = self._key(group_id, user_id)
        if not key[0] or not key[1]:
            return None
        with self._lock:
            self._prune_locked()
            return self._entries.pop(key, None)

    @staticmethod
    def merge(
        text_envelope: dict[str, Any],
        text_body: dict[str, Any],
        text_raw: str,
        text_clean: str,
        text_segments: list[dict],
        held: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], str, str, list[dict], bool]:
        image_envelope = held.get('envelope') if isinstance(held.get('envelope'), dict) else {}
        merged_envelope = dict(text_envelope or {})
        text_media = merged_envelope.get('media') if isinstance(merged_envelope.get('media'), dict) else {}
        image_media = image_envelope.get('media') if isinstance(image_envelope.get('media'), dict) else {}
        merged_media = {
            'images': list(image_media.get('images') or []) + list(text_media.get('images') or []),
            'audio': list(text_media.get('audio') or []),
            'files': list(text_media.get('files') or []),
        }
        for key, value in text_media.items():
            merged_media.setdefault(key, value)
        merged_envelope['media'] = merged_media
        image_segments = [segment for segment in list(held.get('message_segments') or []) if isinstance(segment, dict)]
        merged_segments = image_segments + list(text_segments or [])
        merged_body = dict(text_body or {})
        merged_body['paired_image_message_id'] = str(image_envelope.get('message_id') or '')
        merged_body['paired_image_message_ids'] = [str(message_id) for message_id in list(held.get('image_message_ids') or []) if str(message_id)]
        placeholders = {'[图片]', '[CQ:image]', '【图片】', '图片'}
        held_raw = str(held.get('raw_text') or held.get('clean_content') or '').strip()
        held_clean = str(held.get('clean_content') or held.get('raw_text') or '').strip()
        if held_raw in placeholders:
            held_raw = ''
        if held_clean in placeholders:
            held_clean = ''
        raw = '\n'.join(value for value in (held_raw, str(text_raw or text_clean or '').strip()) if value)
        clean = '\n'.join(value for value in (held_clean, str(text_clean or text_raw or '').strip()) if value)
        return merged_envelope, merged_body, raw, clean, merged_segments, bool(held.get('group_memory_recorded'))
