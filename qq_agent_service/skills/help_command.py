from __future__ import annotations

from typing import Any

BRIEF_HELP = (
    'Alyx功能指南喵！\n'
    '━━━━━━━━━━━━━━━━\n'
    '🏆 WOTB战绩 — 绑定账号 <昵称>、我的战绩、查战绩 <昵称>\n'
    '🦌 鹿管签到 — 鹿、鹿榜、补鹿\n'
    '🐂 牛牛决斗 — 我的牛牛、牛牛决斗 @用户\n'
    '🌾 铁血农场 — 我的农场、农场种田、钓鱼\n'
    '🧟 最后据点 — 基地、探索、建设、救援\n'
    '🤝 组队匹配 — 有人组队吗、我来\n'
    '💰 资产功勋 — 我的资产、铁血军火库\n'
    '📊 群等级 — 我的群等级\n'
    '📋 军团周报 — 在分团群发任务截图\n'
    '━━━━━━━━━━━━━━━━\n'
    '详细玩法可以直接问我喵！比如「铁血农场怎么种田」「牛牛道具怎么用」～\n'
    '发送 help <专题名> 也可以看专题说明喵❤️'
)


def try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    text = str(content or '').strip()
    if text not in {'help', '帮助', '指令', '功能', '菜单', 'Alyx帮助'}:
        return None
    return {
        'handled': True,
        'reply': BRIEF_HELP,
        'action': 'help',
        'kind': 'help',
    }
