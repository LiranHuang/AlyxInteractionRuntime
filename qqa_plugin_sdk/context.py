from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class PluginContext:
    """Normalized message context passed from QQA Core into plugins."""

    content: str
    scene: str = ''
    user_id: str = ''
    group_id: str = ''
    message_id: str = ''
    raw_text: str = ''
    display_name: str = ''
    sender_card: str = ''
    nickname: str = ''
    sender_title: str = ''
    sender_role: str = ''
    timestamp: str = ''
    recent: list[Any] = field(default_factory=list)
    media: dict[str, Any] = field(default_factory=dict)
    message_segments: list[dict[str, Any]] = field(default_factory=list)
    flags: dict[str, Any] = field(default_factory=dict)
    extras: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_legacy(cls, content: str, context: dict[str, Any] | None = None) -> 'PluginContext':
        ctx = context or {}
        known = {
            'recent', 'scene', 'user_id', 'group_id', 'display_name', 'sender_card',
            'nickname', 'sender_title', 'sender_role', 'raw_text', 'media',
            'message_segments', 'message_id', 'timestamp', 'content',
        }
        flags = {
            'dry_run': bool(ctx.get('dry_run', False)),
            'transport': str(ctx.get('transport') or ''),
            'identity_trusted': bool(ctx.get('identity_trusted', False)),
        }
        extras = {str(k): v for k, v in ctx.items() if k not in known and k not in flags}
        return cls(
            content=str(ctx.get('content') if ctx.get('content') is not None else content),
            scene=str(ctx.get('scene') or ''),
            user_id=str(ctx.get('user_id') or ''),
            group_id=str(ctx.get('group_id') or ''),
            message_id=str(ctx.get('message_id') or ''),
            raw_text=str(ctx.get('raw_text') or ''),
            display_name=str(ctx.get('display_name') or ''),
            sender_card=str(ctx.get('sender_card') or ''),
            nickname=str(ctx.get('nickname') or ''),
            sender_title=str(ctx.get('sender_title') or ''),
            sender_role=str(ctx.get('sender_role') or ''),
            timestamp=str(ctx.get('timestamp') or ''),
            recent=list(ctx.get('recent') or []),
            media=dict(ctx.get('media') or {}),
            message_segments=list(ctx.get('message_segments') or []),
            flags=flags,
            extras=extras,
        )

    def to_legacy(self) -> dict[str, Any]:
        data = {
            'recent': self.recent,
            'scene': self.scene,
            'user_id': self.user_id,
            'group_id': self.group_id,
            'display_name': self.display_name,
            'sender_card': self.sender_card,
            'nickname': self.nickname,
            'sender_title': self.sender_title,
            'sender_role': self.sender_role,
            'raw_text': self.raw_text,
            'media': self.media,
            'message_segments': self.message_segments,
            'message_id': self.message_id,
            'timestamp': self.timestamp,
            'content': self.content,
        }
        data.update(self.flags)
        data.update(self.extras)
        return data
