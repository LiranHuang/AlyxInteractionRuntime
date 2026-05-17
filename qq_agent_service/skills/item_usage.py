from __future__ import annotations

import re
from typing import Any

from qq_agent_service.app.group_registry import is_feature_enabled
from qq_agent_service.skills import ironblood_farm, niuniu_duel

PREFIXES = ('使用道具', '用道具')


def _strip_bot_at(text: str, ctx: dict[str, Any]) -> str:
    result = str(text or '').strip()
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip()
        if qq in {'2267236706'}:
            for token in (str(data.get('name') or ''), qq, str(data.get('display') or '')):
                token = token.strip()
                if token:
                    result = result.replace(f'@{token}', '').strip()
    return result.strip()


def _item_text(text: str) -> str | None:
    compact = re.sub(r'\s+', '', str(text or '').strip())
    for prefix in PREFIXES:
        normalized = re.sub(r'\s+', '', prefix)
        if compact.startswith(normalized):
            return compact[len(normalized):].strip()
    return None


def try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ctx = context or {}
    text = _strip_bot_at(str(content or '').strip(), ctx)
    item = _item_text(text)
    if item is None:
        return None
    user_id = str(ctx.get('user_id') or '').strip()
    if not user_id:
        return {'handled': True, 'reply': '用户信息不完整，不能使用道具喵。'}
    if not item:
        return {'handled': True, 'reply': '格式：使用道具 <道具名>，例如：使用道具 护裆 / 使用道具 高级鱼饵。'}
    name = str(ctx.get('display_name') or ctx.get('sender_name') or user_id)

    scene = str(ctx.get('scene') or '')
    group_id = str(ctx.get('group_id') or '').strip()

    if item in niuniu_duel.SHOP_ITEM_ALIASES:
        if scene == 'group' and not is_feature_enabled(group_id, niuniu_duel.FEATURE_NAME):
            return {'handled': True, 'reply': '本群暂未开启牛牛决斗喵。', 'mentions': [user_id], 'action': 'use_item_niuniu_disabled'}
        return {'handled': True, 'reply': niuniu_duel._use_item_reply(group_id or niuniu_duel.GLOBAL_GROUP_ID, user_id, name, item), 'mentions': [user_id], 'action': 'use_item_niuniu'}

    if item in ironblood_farm.usable_item_names() and scene == 'group' and not is_feature_enabled(group_id, 'ironblood_farm'):
        return {'handled': True, 'reply': '铁血农场暂未在本群开启喵。', 'mentions': [user_id], 'action': 'use_item_farm_disabled'}
    farm_reply = ironblood_farm.use_global_item(user_id, item, name)
    if farm_reply is not None:
        return {'handled': True, 'reply': farm_reply, 'mentions': [user_id], 'action': 'use_item_farm'}

    return {'handled': True, 'reply': f'没找到可使用的道具“{item}”喵。请先用“我的资产”确认道具名称。', 'mentions': [user_id], 'action': 'use_item_unknown'}
