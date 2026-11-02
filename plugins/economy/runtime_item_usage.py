from __future__ import annotations

import re
from typing import Any

from alyx_interaction_runtime.app.group_registry import is_feature_enabled
from plugins.farm import runtime as ironblood_farm
from plugins.niuniu import runtime as niuniu_duel
from plugins.pocket_palou import runtime as pocket_palou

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


def _split_item_and_count(body: str) -> tuple[str, int]:
    raw = str(body or '').strip()
    match = re.match(r'^(?P<name>.+?)[\s:：]+(?P<count>[0-9０-９]+)$', raw)
    if not match:
        compact = re.sub(r'\s+', '', raw)
        suffix = re.match(r'^(?P<name>.+?)(?P<count>[0-9０-９]+)$', compact)
        if suffix:
            name = str(suffix.group('name') or '').strip()
            if _known_usable_item(name):
                digits = str(suffix.group('count') or '')
                trans = str.maketrans('０１２３４５６７８９', '0123456789')
                count = int(digits.translate(trans) or '1')
                return name, max(1, min(count, 50))
        return compact, 1
    digits = str(match.group('count') or '')
    trans = str.maketrans('０１２３４５６７８９', '0123456789')
    count = int(digits.translate(trans) or '1')
    return re.sub(r'\s+', '', str(match.group('name') or '').strip()), max(1, min(count, 50))


def _known_usable_item(item: str) -> bool:
    name = re.sub(r'\s+', '', str(item or '').strip())
    return bool(
        name in niuniu_duel.SHOP_ITEM_ALIASES
        or name in pocket_palou.usable_item_names()
        or name in ironblood_farm.usable_item_names()
    )


def _item_request(text: str) -> tuple[str, int] | None:
    raw = str(text or '').strip()
    for prefix in PREFIXES:
        match = re.match(rf'^{re.escape(prefix)}[\s:：]*(?P<body>.+)$', raw)
        if match:
            return _split_item_and_count(str(match.group('body') or ''))

    # Short alias for the same command: "使用 <道具名>".
    # Require visible spacing after "使用" so ordinary phrases like "使用方法" do not get
    # hijacked by the item command precheck.
    match = re.match(r'^使用[\s:：]+(.+)$', raw)
    if match:
        return _split_item_and_count(str(match.group(1) or ''))
    match = re.match(r'^使用(?P<body>.+)$', raw)
    if match:
        item, count = _split_item_and_count(str(match.group('body') or ''))
        if _known_usable_item(item):
            return item, count
    return None



def _farm_batch_should_stop(reply: str) -> bool:
    text = str(reply or '')
    stop_markers = ('已经', '没有', '不足', '暂未', '不能', '不支持', '先不用', '明天再')
    return any(marker in text for marker in stop_markers)


def _palou_batch_should_stop(reply: str) -> bool:
    text = str(reply or '')
    stop_markers = ('已经', '没有', '不足', '暂未', '不能', '不支持', '先收着', '还没有', '不再生效')
    return any(marker in text for marker in stop_markers)


def _format_batch_reply(item: str, requested_count: int, replies: list[str]) -> str:
    handled_count = len(replies)
    header = f'批量使用 {item}：已处理 {handled_count}/{requested_count}'
    lines = [f'{idx}. {reply}' for idx, reply in enumerate(replies, 1)]
    return header + '\n' + '\n'.join(lines[:20])

def try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ctx = context or {}
    text = _strip_bot_at(str(content or '').strip(), ctx)
    request = _item_request(text)
    if request is None:
        return None
    user_id = str(ctx.get('user_id') or '').strip()
    if not user_id:
        return {'handled': True, 'reply': '用户信息不完整，不能使用道具喵。'}
    scene = str(ctx.get('scene') or '')
    group_id = str(ctx.get('group_id') or '').strip()
    niuniu_parsed = niuniu_duel._parse(text, ctx)
    if niuniu_parsed and niuniu_parsed.get('kind') == 'use_item' and str(niuniu_parsed.get('item_text') or '') in niuniu_duel.SHOP_ITEM_ALIASES:
        if scene == 'group' and not is_feature_enabled(group_id, niuniu_duel.FEATURE_NAME):
            return {'handled': True, 'reply': '本群暂未开启牛牛决斗喵。', 'mentions': [user_id], 'action': 'use_item_niuniu_disabled'}
        niuniu_result = niuniu_duel.try_handle(text, ctx)
        if niuniu_result is not None:
            if isinstance(niuniu_result, dict):
                niuniu_result.setdefault('action', 'use_item_niuniu')
            return niuniu_result
    item, count = request
    if not item:
        return {'handled': True, 'reply': '格式：使用道具 <道具名> 或 使用 <道具名>，例如：使用 护裆 / 使用 高级鱼饵。'}
    name = str(ctx.get('display_name') or ctx.get('sender_name') or user_id)

    if item in niuniu_duel.SHOP_ITEM_ALIASES:
        if scene == 'group' and not is_feature_enabled(group_id, niuniu_duel.FEATURE_NAME):
            return {'handled': True, 'reply': '本群暂未开启牛牛决斗喵。', 'mentions': [user_id], 'action': 'use_item_niuniu_disabled'}
        if count > 1:
            return {'handled': True, 'reply': '牛牛道具暂不支持批量使用喵。', 'mentions': [user_id], 'action': 'use_item_niuniu'}
        return {'handled': True, 'reply': niuniu_duel._use_item_reply(group_id or niuniu_duel.GLOBAL_GROUP_ID, user_id, name, item), 'mentions': [user_id], 'action': 'use_item_niuniu'}

    if item in pocket_palou.usable_item_names():
        if scene == 'group' and not is_feature_enabled(group_id, pocket_palou.FEATURE_NAME):
            return {'handled': True, 'reply': '本群暂未开启口袋帕佬喵。', 'mentions': [user_id], 'action': 'use_item_palou_disabled'}
        replies: list[str] = []
        for _ in range(count):
            palou_reply = pocket_palou.use_global_item(user_id, item, name)
            if palou_reply is None:
                if not replies:
                    return {'handled': True, 'reply': f'没找到可使用的道具“{item}”喵。请先用“我的资产”确认道具名称。', 'mentions': [user_id], 'action': 'use_item_unknown'}
                break
            replies.append(str(palou_reply))
            if _palou_batch_should_stop(str(palou_reply)):
                break
        reply = replies[0] if count == 1 else _format_batch_reply(item, count, replies)
        return {'handled': True, 'reply': reply, 'mentions': [user_id], 'action': 'use_item_palou'}

    if item in ironblood_farm.usable_item_names() and scene == 'group' and not is_feature_enabled(group_id, 'ironblood_farm'):
        return {'handled': True, 'reply': '铁血农场暂未在本群开启喵。', 'mentions': [user_id], 'action': 'use_item_farm_disabled'}
    replies: list[str] = []
    for _ in range(count):
        farm_reply = ironblood_farm.use_global_item(user_id, item, name)
        if farm_reply is None:
            if not replies:
                return {'handled': True, 'reply': f'没找到可使用的道具“{item}”喵。请先用“我的资产”确认道具名称。', 'mentions': [user_id], 'action': 'use_item_unknown'}
            break
        replies.append(str(farm_reply))
        if _farm_batch_should_stop(str(farm_reply)):
            break
    if replies:
        reply = replies[0] if count == 1 else _format_batch_reply(item, count, replies)
        return {'handled': True, 'reply': reply, 'mentions': [user_id], 'action': 'use_item_farm'}

    return {'handled': True, 'reply': f'没找到可使用的道具“{item}”喵。请先用“我的资产”确认道具名称。', 'mentions': [user_id], 'action': 'use_item_unknown'}
