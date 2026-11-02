from __future__ import annotations

from typing import Any

from alyx_plugin_sdk import PluginServices
from plugins.help import policy



def try_handle(
    content: str,
    context: dict[str, Any] | None = None,
    *,
    services: PluginServices,
) -> dict[str, Any] | None:
    text = str(content or '').strip()
    if text == 'Alyx帮助':
        text = 'help'
    parsed = policy.parse_help_command(text, services=services)
    if not bool(parsed.get('is_help')):
        return None
    reply, kind = policy.get_help_reply(
        text,
        str((context or {}).get('user_id') or ''),
        services,
    )
    return {
        'handled': True,
        'reply': reply or policy.BRIEF_HELP,
        'action': 'help',
        'kind': kind or 'help',
    }
