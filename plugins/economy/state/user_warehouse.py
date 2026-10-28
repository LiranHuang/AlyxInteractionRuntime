from __future__ import annotations

import json
from typing import Any

from plugins.economy.state import asset_service
from qq_agent_service.app.cat_feeding import CAT_FEEDING_CATEGORY, CAT_FEEDING_NAMES_BY_ID

WAREHOUSE_PATH = asset_service.LEGACY_WAREHOUSE_PATH
LOCK_PATH = asset_service.LOCK_PATH

FARM_CATEGORY = '农场仓库'
SPECIAL_CATEGORY = '特殊仓库'

FARM_ITEM_DESCRIPTIONS: dict[str, str] = {
    '普通鱼饵': '接下来10次钓鱼小幅提高稳定性',
    '高级鱼饵': '接下来10次钓鱼稀有率提升',
    '夜光鱼饵': '接下来10次深水区鱼王感提升',
    '军需鱼饵': '接下来10次废弃码头大鱼/补给感提升',
    '丰收肥料': '下次收获只提升稀有率',
    '幸运水桶': '今日钓鱼垃圾率下降',
    '温室券': '下次播种立即成熟',
    '自动照料卡': '今日前 3 次种田不消耗行动力',
    '活力饮料': '使用后恢复 1 点行动力',
    '补给箱': '可使用：高概率开出基础种子或普通鱼饵，低概率开出高级种子、加工品或高级鱼饵',
    '金色鱼竿': '高级鱼竿，永久提升钓鱼品质',
    '军需面包': '小麦制成的便携军需干粮',
    '番茄鱼汤': '番茄和鱼熬成的暖胃汤品',
    '战地炖菜': '土豆与玉米炖成的热乎补给',
    '锦鲤便当': '锦鲤料理成的高价值便当',
    '丰收餐包': '军需面包和战地炖菜组合餐包',
    '军需饭团': '水稻压成的便携饭团',
    '胡萝卜浓汤': '胡萝卜熬制的香甜浓汤',
    '甜菜糖浆': '甜菜熬出的浓缩糖浆',
    '铁血豆罐头': '军需豆加工成的铁血罐头',
    '草莓果酱': '草莓和甜菜熬成的甜品补给',
    '突击口粮': '高阶加工补给，适合长线行动',
    '南瓜派': '南瓜和小麦烤成的甜品补给',
    '辣椒炖鱼': '铁血辣椒和鲈鱼炖成的热辣料理',
    '银叶菜卷': '银叶白菜卷起军需豆制成的蔬菜补给',
    '黄金麦穗饼': '黄金麦穗和小麦烤成的高阶饼干',
    '泥鳅豆腐汤': '泥鳅和军需豆熬成的热汤',
    '青鱼饭盒': '青鱼和水稻制成的便携饭盒',
    '黑鱼煲': '黑鱼和胡萝卜煲成的营养料理',
    '鳗鱼饭': '鳗鱼和水稻制成的高能饭食',
    '虹鳟沙拉': '虹鳟和银叶白菜制成的清爽料理',
    '银鳞鱼排': '银鳞鱼和玉米煎成的鱼排',
    '军港鲶锅': '军港鲶和土豆炖成的大锅料理',
    '河豚刺身': '炮弹河豚处理成的稀有刺身',
    '夜光鳐烧': '夜光鳐和铁血辣椒烤成的高级料理',
    '蓝晶鲑排': '蓝晶鲑和银叶白菜制成的高级鱼排',
    '铁血锦鲤宴': '铁血锦鲤与草莓制成的珍稀宴席',
    '装甲鲟鱼排': '装甲鲟鱼和黄金麦穗制成的顶级鱼排',
}

ITEM_CATALOG: dict[str, dict[str, str]] = {
    'niuniu:viagra': {'name': '伟哥', 'category': '牛牛决斗', 'desc': '下次决斗临场长度提升'},
    'niuniu:guard': {'name': '护裆', 'category': '牛牛决斗'},
    'niuniu:reflect': {'name': '反转卡', 'category': '牛牛决斗'},
    'niuniu:lock': {'name': '锁长卡', 'category': '牛牛决斗'},
    'niuniu:steal': {'name': '偷牛卡', 'category': '牛牛决斗'},
    'palou:ball:normal': {'name': '帕佬球', 'category': '口袋帕佬', 'desc': '基础捕捉球，基础捕捉率40%'},
    'palou:ball:advanced': {'name': '高级帕佬球', 'category': '口袋帕佬', 'desc': '高级捕捉球，基础捕捉率60%'},
    'palou:ball:super': {'name': '超级帕佬球', 'category': '口袋帕佬', 'desc': '超级捕捉球，基础捕捉率80%'},
    'palou:ball:master': {'name': '大师帕佬球', 'category': '口袋帕佬', 'desc': '基础捕捉率100%，但仍会被牛牛长度和等级抵抗'},
    'palou:tm:40': {'name': '牛马40技能机', 'category': '口袋帕佬', 'desc': '随机学习一个40威力牛马系帕佬技能'},
    'palou:tm:60': {'name': '牛马60技能机', 'category': '口袋帕佬', 'desc': '随机学习一个60威力牛马系帕佬技能，需要Lv20'},
    'palou:tm:90': {'name': '牛马90技能机', 'category': '口袋帕佬', 'desc': '随机学习一个90威力牛马系帕佬技能，需要Lv30'},
    'palou:tm:120': {'name': '牛马120技能机', 'category': '口袋帕佬', 'desc': '随机学习一个120威力牛马系帕佬技能，需要Lv40'},
    'palou:tm:200': {'name': '牛马200技能机', 'category': '口袋帕佬', 'desc': '随机学习一个200威力牛马系帕佬技能，需要Lv50'},
    'palou:tm:mowan:40': {'name': '魔丸40技能机', 'category': '口袋帕佬', 'desc': '随机学习一个40威力魔丸系帕佬技能'},
    'palou:tm:mowan:60': {'name': '魔丸60技能机', 'category': '口袋帕佬', 'desc': '随机学习一个60威力魔丸系帕佬技能，需要Lv20'},
    'palou:tm:mowan:90': {'name': '魔丸90技能机', 'category': '口袋帕佬', 'desc': '随机学习一个90威力魔丸系帕佬技能，需要Lv30'},
    'palou:tm:mowan:120': {'name': '魔丸120技能机', 'category': '口袋帕佬', 'desc': '随机学习一个120威力魔丸系帕佬技能，需要Lv40'},
    'palou:tm:mowan:200': {'name': '魔丸200技能机', 'category': '口袋帕佬', 'desc': '随机学习一个200威力魔丸系帕佬技能，需要Lv50'},
    'palou:tm:maodie:40': {'name': '耄耋40技能机', 'category': '口袋帕佬', 'desc': '随机学习一个40威力耄耋系帕佬技能'},
    'palou:tm:maodie:60': {'name': '耄耋60技能机', 'category': '口袋帕佬', 'desc': '随机学习一个60威力耄耋系帕佬技能，需要Lv20'},
    'palou:tm:maodie:90': {'name': '耄耋90技能机', 'category': '口袋帕佬', 'desc': '随机学习一个90威力耄耋系帕佬技能，需要Lv30'},
    'palou:tm:maodie:120': {'name': '耄耋120技能机', 'category': '口袋帕佬', 'desc': '随机学习一个120威力耄耋系帕佬技能，需要Lv40'},
    'palou:tm:maodie:200': {'name': '耄耋200技能机', 'category': '口袋帕佬', 'desc': '随机学习一个200威力耄耋系帕佬技能，需要Lv50'},
    'palou:item:level_elixir': {'name': '初级经验秘药', 'category': '口袋帕佬', 'desc': '使用后帕佬经验增加20exp'},
    'palou:item:release_contract': {'name': '赎身契', 'category': '口袋帕佬', 'desc': '100%逃离主人，等级减半并回滚技能'},
    'palou:item:defense_stance': {'name': '防御立场', 'category': '口袋帕佬', 'desc': '24小时内无法被捕捉'},
    'arsenal:title_card_7d': {'name': '定制头衔卡(7天)', 'category': '铁血军火库'},
    'arsenal:title_card_30d': {'name': '定制头衔卡(30天)', 'category': '铁血军火库'},
    'qqa:event_signup_ticket': {'name': '活动报名券', 'category': 'Alyx 道具'},
    'qqa:group_card_decoration_ticket': {'name': '群名片装饰券', 'category': 'Alyx 道具'},
}
for _item_id, _name in CAT_FEEDING_NAMES_BY_ID.items():
    ITEM_CATALOG[_item_id] = {'name': _name, 'category': CAT_FEEDING_CATEGORY}

for _name in ('小麦', '土豆', '番茄', '玉米', '南瓜', '草莓', '铁血辣椒', '银叶白菜', '黄金麦穗', '水稻', '胡萝卜', '甜菜', '军需豆'):
    ITEM_CATALOG[f'farm:seed:{_name}'] = {'name': f'{_name}种子', 'category': FARM_CATEGORY, 'desc': f'可在铁血农场播种，成熟后收获{_name}'}
    ITEM_CATALOG[f'farm:crop:{_name}'] = {'name': _name, 'category': FARM_CATEGORY, 'desc': f'铁血农场收成，可出售、加工或提交委托'}
    for _quality in ('优质', '精品', '极品'):
        ITEM_CATALOG[f'farm:cropq:{_quality}:{_name}'] = {'name': f'{_quality}{_name}', 'category': FARM_CATEGORY, 'desc': f'{_quality}品质农场收成，出售价值更高'}
FARM_RARE_FISH = {'铁血锦鲤', '装甲鲟鱼', '春潮鱼王', '炎夏鱼王', '秋汛鱼王', '寒渊鱼王'}
FARM_MUTATED_CROPS = {'金芒小麦', '爆裂玉米', '巨型南瓜', '水晶草莓', '月光稻', '装甲胡萝卜', '赤晶甜菜', '铁血军需豆'}

for _name in FARM_MUTATED_CROPS:
    ITEM_CATALOG[f'farm:cropm:{_name}'] = {'name': _name, 'category': SPECIAL_CATEGORY, 'desc': '稀有变异作物，可收藏、出售或用于高阶委托'}

FARM_FISH_NAMES = (
    '泥鳅', '鲫鱼', '鲤鱼', '青鱼', '鲈鱼', '黑鱼', '鳗鱼', '锦鲤',
    '虹鳟', '银鳞鱼', '军港鲶', '炮弹河豚', '夜光鳐', '蓝晶鲑',
    '铁血锦鲤', '装甲鲟鱼', '春潮鱼王', '炎夏鱼王', '秋汛鱼王', '寒渊鱼王',
)

for _name in FARM_FISH_NAMES:
    _category = SPECIAL_CATEGORY if _name in FARM_RARE_FISH else FARM_CATEGORY
    _desc = '稀有渔获，可收藏、出售或提交特殊委托' if _name in FARM_RARE_FISH else '农场钓鱼渔获，可出售、加工或提交委托'
    ITEM_CATALOG[f'farm:fish:{_name}'] = {'name': _name, 'category': _category, 'desc': _desc}
    for _quality in ('优质', '精品', '极品'):
        ITEM_CATALOG[f'farm:fishq:{_quality}:{_name}'] = {'name': f'{_quality}{_name}', 'category': _category, 'desc': f'{_quality}品质渔获，出售价值更高'}
for _name in ('破履带', '旧靴子', '螺丝', '旧战报', '补给箱'):
    _desc = FARM_ITEM_DESCRIPTIONS.get(_name) if _name == '补给箱' else '钓鱼捞起的杂物，可出售或用于部分委托'
    ITEM_CATALOG[f'farm:junk:{_name}'] = {'name': _name, 'category': FARM_CATEGORY, 'desc': _desc}
for _name in ('普通鱼饵', '高级鱼饵', '夜光鱼饵', '军需鱼饵', '丰收肥料', '幸运水桶', '温室券', '自动照料卡', '活力饮料', '金色鱼竿'):
    ITEM_CATALOG[f'farm:item:{_name}'] = {'name': _name, 'category': FARM_CATEGORY, 'desc': FARM_ITEM_DESCRIPTIONS.get(_name, '')}
FARM_PROCESSED_ITEM_NAMES = (
    '军需面包', '番茄鱼汤', '军需饭团',
    '泥鳅豆腐汤', '战地炖菜', '青鱼饭盒', '黑鱼煲', '南瓜派', '草莓果酱', '胡萝卜浓汤', '甜菜糖浆',
    '锦鲤便当', '鳗鱼饭', '虹鳟沙拉', '铁血豆罐头', '丰收餐包',
    '辣椒炖鱼', '银叶菜卷', '银鳞鱼排', '军港鲶锅', '河豚刺身',
    '夜光鳐烧', '蓝晶鲑排', '铁血锦鲤宴', '装甲鲟鱼排', '黄金麦穗饼', '突击口粮',
)
for _name in FARM_PROCESSED_ITEM_NAMES:
    ITEM_CATALOG[f'farm:item:{_name}'] = {'name': _name, 'category': FARM_CATEGORY, 'desc': FARM_ITEM_DESCRIPTIONS.get(_name, '铁血农场加工品，可出售或提交委托')}


class WarehouseError(ValueError):
    pass


WarehouseLock = asset_service.AssetLock


def _convert_error(exc: Exception) -> WarehouseError:
    return WarehouseError(str(exc))


def _empty() -> dict[str, Any]:
    return {'version': 1, 'users': {}}


def item_label(item_id: str) -> str:
    item = ITEM_CATALOG.get(str(item_id or '').strip()) or {}
    return str(item.get('name') or item_id)


def item_category(item_id: str) -> str:
    item = ITEM_CATALOG.get(str(item_id or '').strip()) or {}
    return str(item.get('category') or '其他')


def item_description(item_id: str) -> str:
    item = ITEM_CATALOG.get(str(item_id or '').strip()) or {}
    return str(item.get('desc') or '')


def _normalize_item_record(item_id: str, rec: Any) -> dict[str, Any]:
    return asset_service._normalize_item(item_id, rec, label_fn=item_label, category_fn=item_category)


def load_unlocked() -> dict[str, Any]:
    data = asset_service.load_unlocked()
    users = {}
    for uid, row in (data.get('users') or {}).items():
        if isinstance(row, dict):
            users[str(uid)] = {'items': row.get('items') or {}, 'created_at': row.get('created_at'), 'updated_at': row.get('updated_at')}
    return {'version': 1, 'users': users}


def save_unlocked(data: dict[str, Any]) -> None:
    assets = asset_service.load_unlocked()
    for uid, row in (data.get('users') or {}).items() if isinstance(data.get('users'), dict) else []:
        asset_row = asset_service._normalize_user(assets, str(uid), label_fn=item_label, category_fn=item_category)
        asset_row['items'] = {}
        for iid, rec in ((row.get('items') or {}).items() if isinstance(row, dict) and isinstance(row.get('items'), dict) else []):
            normalized = _normalize_item_record(str(iid), rec)
            if int(normalized.get('count', 0) or 0) > 0:
                asset_row['items'][str(iid)] = normalized
    asset_service.save_unlocked(assets)


def add_item(user_id: str, item_id: str, amount: int = 1, *, source: str = '', meta: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        row = asset_service.apply_item_changes(user_id, adds={str(item_id or '').strip(): int(amount or 0)}, source=source, meta=meta, label_fn=item_label, category_fn=item_category)
        return json.loads(json.dumps((row.get('items') or {}).get(str(item_id or '').strip(), {}), ensure_ascii=False))
    except asset_service.AssetError as exc:
        raise _convert_error(exc)


def remove_item(user_id: str, item_id: str, amount: int = 1, *, reason: str = '') -> dict[str, Any]:
    try:
        asset_service.apply_item_changes(user_id, removes={str(item_id or '').strip(): int(amount or 0)}, reason=reason, label_fn=item_label, category_fn=item_category)
        return get_warehouse(user_id)
    except asset_service.AssetError as exc:
        raise _convert_error(exc)


def apply_changes(
    user_id: str,
    *,
    adds: dict[str, int] | None = None,
    removes: dict[str, int] | None = None,
    source: str = '',
    reason: str = '',
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        return asset_service.apply_item_changes(user_id, adds=adds, removes=removes, source=source, reason=reason, meta=meta, label_fn=item_label, category_fn=item_category)
    except asset_service.AssetError as exc:
        raise _convert_error(exc)


def get_warehouse(user_id: str) -> dict[str, Any]:
    try:
        return asset_service.get_items(user_id, label_fn=item_label, category_fn=item_category)
    except asset_service.AssetError as exc:
        raise _convert_error(exc)


def item_count(user_id: str, item_id: str) -> int:
    try:
        row = get_warehouse(user_id)
        rec = (row.get('items') or {}).get(str(item_id or '').strip())
        return int((rec or {}).get('count', 0) or 0) if isinstance(rec, dict) else 0
    except WarehouseError:
        return 0


def summary(user_id: str, *, category: str | None = None) -> str:
    row = get_warehouse(user_id)
    items = row.get('items') if isinstance(row.get('items'), dict) else {}
    groups: dict[str, list[str]] = {}
    for iid, rec in sorted(items.items(), key=lambda kv: (item_category(str(kv[0] or '')), item_label(str(kv[0] or '')))):
        item_id = str(iid or '')
        normalized = _normalize_item_record(item_id, rec)
        count = int(normalized.get('count', 0) or 0)
        if count <= 0:
            continue
        cat = item_category(item_id)
        if category and cat != category:
            continue
        groups.setdefault(cat, []).append(f'{item_label(item_id)}×{count}')
    if not groups:
        return '暂无道具'
    if category:
        return '、'.join(groups.get(str(category), [])) or '暂无道具'
    order = ['牛牛决斗', '口袋帕佬', FARM_CATEGORY, SPECIAL_CATEGORY, '铁血军火库', 'Alyx 道具', CAT_FEEDING_CATEGORY, '其他']
    lines = []
    for cat in order + sorted(x for x in groups if x not in order):
        if cat in groups:
            lines.append(f'【{cat}】' + '、'.join(groups[cat]))
    return '\n'.join(lines)[:1200]
