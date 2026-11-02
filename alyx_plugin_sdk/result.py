from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class PluginResultType(str, Enum):
    PASS = 'PASS'
    REPLY = 'REPLY'
    BLOCK = 'BLOCK'
    DEFER = 'DEFER'
    HANDOFF = 'HANDOFF'
    ERROR = 'ERROR'


@dataclass(slots=True)
class PluginResult:
    type: PluginResultType
    reply: str = ''
    payload: dict[str, Any] = field(default_factory=dict)
    reason: str = ''
    plugin: str = ''

    @classmethod
    def pass_(cls, *, plugin: str = '', reason: str = '') -> 'PluginResult':
        return cls(PluginResultType.PASS, plugin=plugin, reason=reason)

    @classmethod
    def reply_(cls, reply: str, *, plugin: str = '', payload: dict[str, Any] | None = None) -> 'PluginResult':
        return cls(PluginResultType.REPLY, reply=str(reply or ''), payload=payload or {}, plugin=plugin)

    @classmethod
    def block(cls, *, plugin: str = '', reason: str = '', reply: str = '') -> 'PluginResult':
        return cls(PluginResultType.BLOCK, reply=str(reply or ''), plugin=plugin, reason=reason)

    @classmethod
    def handoff(cls, *, plugin: str = '', reason: str = '', payload: dict[str, Any] | None = None) -> 'PluginResult':
        return cls(PluginResultType.HANDOFF, payload=payload or {}, plugin=plugin, reason=reason)

    @classmethod
    def from_legacy(cls, value: Any, *, plugin: str = '') -> 'PluginResult':
        if isinstance(value, dict) and value.get('handled'):
            return cls.reply_(str(value.get('reply') or ''), plugin=plugin, payload=value)
        if isinstance(value, str) and value:
            return cls.reply_(value, plugin=plugin)
        return cls.pass_(plugin=plugin)

    def to_legacy(self) -> str | dict[str, Any] | None:
        if self.type == PluginResultType.PASS:
            return None
        if self.type == PluginResultType.REPLY:
            if self.payload:
                merged = dict(self.payload)
                merged.setdefault('handled', True)
                merged.setdefault('reply', self.reply)
                merged.setdefault('plugin', self.plugin)
                return merged
            return self.reply
        if self.type == PluginResultType.BLOCK:
            return {'handled': True, 'reply': self.reply, 'blocked': True, 'reason': self.reason, 'plugin': self.plugin}
        if self.type == PluginResultType.DEFER:
            return {'handled': True, 'reply': self.reply, 'deferred': True, 'reason': self.reason, 'plugin': self.plugin}
        if self.type == PluginResultType.HANDOFF:
            return None
        if self.type == PluginResultType.ERROR:
            return None
        return None
