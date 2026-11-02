from __future__ import annotations

from alyx_plugin_sdk import FrameworkBridge
from plugins.join_workflows import review


_FRAMEWORK: FrameworkBridge | None = None


def configure(*, framework: FrameworkBridge | None = None) -> None:
    global _FRAMEWORK
    _FRAMEWORK = framework


def _framework() -> FrameworkBridge:
    if _FRAMEWORK is None:
        raise RuntimeError('join request admin framework bridge is not configured')
    return _FRAMEWORK


def try_handle(content: str, context: dict | None = None):
    text = str(content or '').strip()
    if text not in {'查看加群审核记录', '查看待设置名片', '清理过期加群记录'}:
        return None
    uid = str((context or {}).get('user_id') or '')
    if not _framework().is_leader_or_above(uid):
        return {'handled': True, 'reply': '该功能仅团长/副团长可用喵。'}
    return review.operator_command(text)
