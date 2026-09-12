from __future__ import annotations

from typing import Any

BRIEF_HELP = (
    '📌【Alyx 基础指令】\n'
    '🎯 WOTB：绑定账号、我的战绩、查战绩、查军团、对比战绩\n'
    '🎮 日常：鹿管签到、牛牛决斗、口袋帕佬、铁血农场、最后据点\n'
    '💎 资产：我的资产、功勋账单、猫猫士多店、铁血军火库\n'
    '📚 群功能：组队匹配、群等级、用户画像/好感度、联网查询\n'
    '🛠️ 管理：军团周报、入群审核/改名片、军团经济、干部权限\n'
    '🔎 更多：help 展开\n'
    '🧭 专题：help WOTB账号 / 鹿管签到 / 牛牛决斗 / 口袋帕佬 / 铁血农场 / 末日 / 军团功勋 / 组队匹配 / 群等级 / 用户画像与好感度 / 军团周报 / 入群审核 / 管理'
)



def try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    text = str(content or '').strip()
    if text == 'Alyx帮助':
        text = 'help'
    from qq_agent_service.app.manager_core import get_help_reply, parse_help_command

    parsed = parse_help_command(text)
    if not bool(parsed.get('is_help')):
        return None
    reply, kind = get_help_reply(text, str((context or {}).get('user_id') or ''))
    return {
        'handled': True,
        'reply': reply or BRIEF_HELP,
        'action': 'help',
        'kind': kind or 'help',
    }
