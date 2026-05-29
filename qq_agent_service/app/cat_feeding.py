from __future__ import annotations

from typing import Any

from qq_agent_service.app import asset_service
from qq_agent_service.app.merit_economy import fund_receive_user

CAT_FEEDING_CATEGORY = '猫娘道具'
CAT_STORE_NAME = '猫猫士多店'

CAT_FEEDING_PRODUCTS: tuple[dict[str, Any], ...] = (
    {'slug': 'dried_fish', 'name': '小鱼干', 'price': 1, 'section': '猫猫投喂', 'aliases': ('鱼干',), 'note': '基础投喂零食', 'affinity_hint': '低概率小幅好感：通常 delta=0，接受且氛围好时可 +1'},
    {'slug': 'cat_stick', 'name': '猫条', 'price': 2, 'section': '猫猫投喂', 'aliases': ('猫条条',), 'note': '顺滑猫条', 'affinity_hint': '中概率小幅好感：通常 delta=0 或 +1'},
    {'slug': 'cat_can', 'name': '猫罐头', 'price': 3, 'section': '猫猫投喂', 'aliases': ('罐头',), 'note': '正餐级投喂', 'affinity_hint': '较高概率好感：接受且态度友好时可 +1'},
    {'slug': 'freeze_dried', 'name': '冻干', 'price': 4, 'section': '猫猫投喂', 'aliases': ('猫冻干',), 'note': '高蛋白小零食', 'affinity_hint': '较高概率好感：接受且互动自然时可 +1'},
    {'slug': 'tuna_can', 'name': '金枪鱼罐头', 'price': 5, 'section': '猫猫投喂', 'aliases': ('金枪鱼', '吞拿鱼罐头'), 'note': '高级罐头', 'affinity_hint': '高概率好感：接受且关系不紧张时可 +1，特别贴合时可 +2'},
    {'slug': 'catnip_cookie', 'name': '猫薄荷饼干', 'price': 6, 'section': '猫猫投喂', 'aliases': ('猫薄荷', '薄荷饼干'), 'note': '会让猫耳抖一下的薄荷点心', 'affinity_hint': '特殊投喂：玩笑/放松语境可 +1，过度逗弄或越界时 delta=0'},
    {'slug': 'salmon_cube', 'name': '三文鱼小方', 'price': 6, 'section': '猫猫投喂', 'aliases': ('三文鱼', '鲑鱼小方'), 'note': '鲜切三文鱼小点', 'affinity_hint': '高概率好感：接受且氛围轻松时可 +1，亲近互动可 +2'},
    {'slug': 'cream_pudding', 'name': '奶油布丁', 'price': 6, 'section': '猫猫投喂', 'aliases': ('布丁', '猫猫布丁'), 'note': '甜口安抚小甜品', 'affinity_hint': '安抚向投喂：温柔照顾语境可 +1 或 +2'},
    {'slug': 'premium_cat_meal', 'name': '豪华猫饭', 'price': 9, 'section': '猫猫投喂', 'aliases': ('猫饭', '豪华猫餐'), 'note': '豪华投喂套餐', 'affinity_hint': '高价值投喂：接受且上下文亲近时可 +2，极少数特别场景可 +3'},
    {'slug': 'seafood_platter', 'name': '深海拼盘', 'price': 15, 'section': '猫猫投喂', 'aliases': ('海鲜拼盘', '深海猫饭'), 'note': '金枪鱼、虾仁和鱼籽拼盘', 'affinity_hint': '高价值投喂：关系友好且认真投喂时可 +2，特别场景可 +3'},
    {'slug': 'milk_tea_hk', 'name': '港奶茶', 'price': 4, 'section': '冰室饮品', 'aliases': ('港式奶茶', '奶茶', '港奶'), 'note': '茶底厚实的冰室奶茶', 'affinity_hint': '日常饮品：轻松聊天场景可 +1'},
    {'slug': 'lemon_tea_hk', 'name': '冻柠茶', 'price': 4, 'section': '冰室饮品', 'aliases': ('柠茶', '冻柠'), 'note': '酸甜解腻的冰柠檬茶', 'affinity_hint': '清爽饮品：互动自然时可 +1'},
    {'slug': 'yin_yang', 'name': '鸳鸯茶', 'price': 5, 'section': '冰室饮品', 'aliases': ('鸳鸯', '港式鸳鸯'), 'note': '咖啡和奶茶的经典拼配', 'affinity_hint': '偏好向饮品：投其所好可 +1'},
    {'slug': 'red_bean_ice', 'name': '红豆冰', 'price': 6, 'section': '冰室饮品', 'aliases': ('红豆冰沙',), 'note': '绵密红豆配冰沙', 'affinity_hint': '安抚向甜饮：氛围友好时可 +1'},
    {'slug': 'vanilla_cone', 'name': '香草雪糕', 'price': 5, 'section': '冰室雪糕', 'aliases': ('云呢拿雪糕筒', '香草雪糕筒', '雪糕筒'), 'note': '经典云呢拿口味', 'affinity_hint': '甜品投喂：轻松场景可 +1'},
    {'slug': 'chocolate_sundae', 'name': '巧克力新地', 'price': 7, 'section': '冰室雪糕', 'aliases': ('朱古力新地', '新地'), 'note': '朱古力酱加双球雪糕', 'affinity_hint': '高满足甜品：亲近互动可 +1 或 +2'},
    {'slug': 'strawberry_icecream', 'name': '草莓雪糕', 'price': 7, 'section': '冰室雪糕', 'aliases': ('士多啤梨雪糕',), 'note': '果香明显的草莓雪糕', 'affinity_hint': '甜品投喂：温柔照顾语境可 +1'},
    {'slug': 'teaser_wand', 'name': '逗猫棒', 'price': 2, 'section': '猫猫玩具', 'aliases': ('羽毛逗猫棒',), 'note': '经典高互动玩具', 'affinity_hint': '互动玩具：轻松玩闹可 +1，命令式/烦人使用 delta=0'},
    {'slug': 'yarn_ball', 'name': '毛线球', 'price': 3, 'section': '猫猫玩具', 'aliases': ('毛线团',), 'note': '滚来滚去的彩色毛线球', 'affinity_hint': '陪伴玩具：自然玩耍可 +1'},
    {'slug': 'laser_pointer', 'name': '激光笔', 'price': 4, 'section': '猫猫玩具', 'aliases': ('小红点', '红点笔'), 'note': '追逐小红点专用', 'affinity_hint': '高互动玩具：活泼玩梗可 +1，过度戏弄 delta=0'},
    {'slug': 'bell_mouse', 'name': '铃铛小鼠', 'price': 5, 'section': '猫猫玩具', 'aliases': ('小鼠玩具', '铃铛鼠'), 'note': '会叮铃响的仿真小鼠', 'affinity_hint': '互动玩具：投其所好时可 +1'},
    {'slug': 'feather_bell', 'name': '羽毛铃铛', 'price': 6, 'section': '猫猫玩具', 'aliases': ('羽毛铃',), 'note': '羽毛和铃声双重诱惑', 'affinity_hint': '高互动玩具：气氛合适可 +1 或 +2'},
    {'slug': 'cardboard_castle', 'name': '纸箱城堡', 'price': 9, 'section': '猫猫玩具', 'aliases': ('纸箱', '猫猫城堡'), 'note': '可以占领一整晚的纸箱据点', 'affinity_hint': '高价值陪伴玩具：温柔布置/专属感强时可 +2'},
    {'slug': 'star_bell_keepsake', 'name': '星愿铃铛', 'price': 18, 'section': '猫猫玩具', 'aliases': ('星愿铃', '纪念铃铛', '专属铃铛'), 'note': '只属于特别回忆的小铃铛', 'affinity_hint': 'C5剧情道具：专属纪念互动，真心接受时推进专属回忆'},
    {'slug': 'purple_mood', 'name': '紫色心情', 'price': 999, 'section': '猫猫玩具', 'aliases': ('紫麦', '紫色麦克风', '震动棒', '紫色震动棒'), 'note': '神秘的紫色震动棒', 'affinity_hint': '超高价值特殊道具：若 Alyx 真正接受，通常 +2，可在强情绪/特殊纪念场景 +3；仍可因越界或语境不合拒绝'},
)


def item_id(slug: str) -> str:
    return f'cat_feed:{str(slug or "").strip()}'


_CAT_PRODUCTS_BY_NAME: dict[str, dict[str, Any]] = {}
for _product in CAT_FEEDING_PRODUCTS:
    _CAT_PRODUCTS_BY_NAME[str(_product['name'])] = _product
    for _alias in _product.get('aliases', ()):
        _CAT_PRODUCTS_BY_NAME[str(_alias)] = _product

CAT_FEEDING_ITEM_IDS = {item_id(str(p['slug'])) for p in CAT_FEEDING_PRODUCTS}
CAT_FEEDING_NAMES_BY_ID = {item_id(str(p['slug'])): str(p['name']) for p in CAT_FEEDING_PRODUCTS}


_V3_PROGRESS_HINT_BY_SLUG = {
    'dried_fish': 5,
    'cat_stick': 8,
    'cat_can': 10,
    'freeze_dried': 12,
    'tuna_can': 15,
    'catnip_cookie': 18,
    'salmon_cube': 18,
    'cream_pudding': 20,
    'premium_cat_meal': 25,
    'seafood_platter': 30,
    'milk_tea_hk': 12,
    'lemon_tea_hk': 12,
    'yin_yang': 14,
    'red_bean_ice': 16,
    'vanilla_cone': 14,
    'chocolate_sundae': 18,
    'strawberry_icecream': 18,
    'teaser_wand': 8,
    'yarn_ball': 10,
    'laser_pointer': 12,
    'bell_mouse': 14,
    'feather_bell': 16,
    'cardboard_castle': 24,
    'purple_mood': 40,
}


def v3_affinity_event(product: dict[str, Any]) -> dict[str, Any]:
    slug = str(product.get('slug') or '').strip()
    section = str(product.get('section') or '')
    is_toy = section == '猫猫玩具'
    reason_tag = 'quality_companionship' if is_toy else 'gift_feed'
    branch_kind = 'cat_toy' if is_toy else 'cat_feed'
    return {
        'event_type': 'relationship_positive',
        'reason_tag': reason_tag,
        'scene_id': f'{branch_kind}_{slug}',
        'branch_flag': f'{branch_kind}_accepted',
        'chapter_progress_hint': int(_V3_PROGRESS_HINT_BY_SLUG.get(slug, 10)),
        'rule': '仅当确实消耗该库存道具且 Alyx 在上下文中真心接受/享受时使用；普通、敷衍、越界、刷屏或库存不匹配时保持 casual/0。',
    }


def canonicalize_cat_store_terms(text: str) -> str:
    value = str(text or '')
    if not value:
        return ''
    replacements = {
        '猫猫商店': CAT_STORE_NAME,
        '猫娘商店': CAT_STORE_NAME,
        '猫咪商店': CAT_STORE_NAME,
        '投喂商店': CAT_STORE_NAME,
    }
    for old, new in replacements.items():
        value = value.replace(old, new)
    return value


def cat_feed_item_label(iid: str) -> str:
    key = str(iid or '').strip()
    return CAT_FEEDING_NAMES_BY_ID.get(key, key)


def cat_feed_item_category(iid: str) -> str:
    key = str(iid or '').strip()
    if key in CAT_FEEDING_ITEM_IDS:
        return CAT_FEEDING_CATEGORY
    return '其他'


def find_product(name: str) -> dict[str, Any] | None:
    text = str(name or '').strip()
    if not text:
        return None
    return _CAT_PRODUCTS_BY_NAME.get(text)


def format_shop() -> str:
    lines = [f'【{CAT_STORE_NAME}】']
    current_section = ''
    for product in CAT_FEEDING_PRODUCTS:
        section = str(product.get('section') or '猫猫投喂')
        if section != current_section:
            if current_section:
                lines.append('')
            lines.append(f'【{section}】')
            current_section = section
        lines.append(f"- {product['name']}：{int(product['price'])} 功勋｜{product.get('note') or ''}")
    lines.append('')
    lines.append('购买：购买 <名称> [数量]，例如：购买 小鱼干 3')
    return '\n'.join(lines)[:2200]


def purchase_item(user_id: str, product_name: str, *, count: int = 1) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    uid = str(user_id or '').strip()
    product = find_product(product_name)
    qty = max(1, min(99, int(count or 1)))
    if not uid:
        raise asset_service.AssetError('missing user_id')
    if not product:
        raise asset_service.AssetError('unknown cat feeding item')
    price = int(product['price']) * qty
    iid = item_id(str(product['slug']))
    reason = f"商店购买：{CAT_STORE_NAME} {product['name']}×{qty}"
    wallet, tx = fund_receive_user(uid, price, reason, operator_user_id='cat_feeding', tx_type='store_purchase')
    asset_service.apply_item_changes(
        uid,
        adds={iid: qty},
        source='store_purchase',
        reason=reason,
        meta={'fund_tx_id': tx.get('tx_id'), 'store': CAT_STORE_NAME, 'price_merit': price},
        label_fn=cat_feed_item_label,
        category_fn=cat_feed_item_category,
    )
    return wallet, tx, product


def inventory(user_id: str) -> list[dict[str, Any]]:
    uid = str(user_id or '').strip()
    if not uid:
        return []
    try:
        row = asset_service.get_items(uid, label_fn=cat_feed_item_label, category_fn=cat_feed_item_category)
    except asset_service.AssetError:
        return []
    items = row.get('items') if isinstance(row.get('items'), dict) else {}
    out: list[dict[str, Any]] = []
    for product in CAT_FEEDING_PRODUCTS:
        iid = item_id(str(product['slug']))
        rec = items.get(iid) if isinstance(items.get(iid), dict) else {}
        count = int((rec or {}).get('count', 0) or 0)
        if count > 0:
            out.append({
                'item_id': iid,
                'name': str(product['name']),
                'count': count,
                'price': int(product['price']),
                'affinity_hint': str(product.get('affinity_hint') or ''),
                'v3_affinity_event': v3_affinity_event(product),
            })
    return out


def injection_context(user_id: str) -> dict[str, Any]:
    items = inventory(user_id)
    return {
        'enabled': True,
        'user_id': str(user_id or '').strip(),
        'store': CAT_STORE_NAME,
        'category': CAT_FEEDING_CATEGORY,
        'items': items,
        'total_count': sum(int(x.get('count', 0) or 0) for x in items),
        'policy': 'Only purchased cat-feeding items in this inventory are valid evidence for a feeding attempt. Users may normally buy snacks/toys and use them for everyday Alyx feeding/play interactions. Inventory presence permits QQMA to accept feeding in context, but does not force affinity changes. V3 only governs whether an accepted interaction becomes an affinity/story event. Do not虚空投喂: if the current 【猫娘道具库存】 has no matching item, treat the feeding as not actually happened and do not invent item usage or affinity gain.',
    }


def _product_for_change(row: dict[str, Any]) -> dict[str, Any] | None:
    item_key = str(row.get('item_id') or '').strip()
    if item_key in CAT_FEEDING_ITEM_IDS:
        slug = item_key.split(':', 1)[1]
        return next((p for p in CAT_FEEDING_PRODUCTS if str(p.get('slug') or '') == slug), None)
    # compatibility: accept both legacy and newer key styles
    return find_product(str(row.get('name') or row.get('item') or row.get('item_name') or '').strip())


def normalize_item_changes(value: Any) -> list[dict[str, Any]]:
    rows = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    for raw in rows[:8]:
        if not isinstance(raw, dict):
            continue
        product = _product_for_change(raw)
        if not product:
            continue
        try:
            delta = int(raw.get('delta', raw.get('count_delta', raw.get('change', 0))) or 0)
        except Exception:
            delta = 0
        if delta == 0:
            continue
        delta = max(-99, min(99, delta))
        iid = item_id(str(product['slug']))
        out.append({
            'item_id': iid,
            'name': str(product['name']),
            'delta': delta,
            'reason': str(raw.get('reason') or raw.get('reason_tag') or 'qqma_item_change')[:120],
        })
    return out


def apply_item_changes_from_qqma(user_id: str, changes: Any, *, source: str = 'qqma_cat_feeding') -> dict[str, Any]:
    uid = str(user_id or '').strip()
    normalized = normalize_item_changes(changes)
    removes: dict[str, int] = {}
    for row in normalized:
        iid = str(row.get('item_id') or '')
        delta = int(row.get('delta') or 0)
        if delta < 0:
            removes[iid] = removes.get(iid, 0) + abs(delta)
    if not uid:
        return {'applied': False, 'reason': 'missing_user_id', 'changes': normalized}
    if not removes:
        return {'applied': True, 'reason': 'no_consumable_item_changes', 'changes': normalized}
    try:
        row = asset_service.apply_item_changes(
            uid,
            adds={},
            removes=removes,
            source=source,
            reason='QQMA猫娘道具变化',
            meta={'source': source},
            label_fn=cat_feed_item_label,
            category_fn=cat_feed_item_category,
        )
    except asset_service.AssetError as exc:
        return {'applied': False, 'reason': str(exc), 'changes': normalized, 'removes': removes}
    return {'applied': True, 'reason': 'applied', 'changes': normalized, 'removes': removes, 'items': row.get('items') if isinstance(row, dict) else {}}


def _v3_item_event_summary(row: dict[str, Any]) -> str:
    event = row.get('v3_affinity_event') if isinstance(row.get('v3_affinity_event'), dict) else {}
    name = str(row.get('name') or '').strip()
    scene_id = str(event.get('scene_id') or '').strip()
    branch_flag = str(event.get('branch_flag') or '').strip()
    progress = int(event.get('chapter_progress_hint') or 0)
    if not name or not scene_id or not branch_flag:
        return ''
    return f'{name}→{scene_id}/{branch_flag}/progress≤{progress}'


def injection_lines(ctx: dict[str, Any]) -> list[str]:
    if not isinstance(ctx, dict) or not bool(ctx.get('enabled')):
        return []
    uid = str(ctx.get('user_id') or '').strip()
    items = ctx.get('items') if isinstance(ctx.get('items'), list) else []
    lines = [
        '【猫娘道具库存】',
        f'user_id: {uid}',
        f'官方商店: {CAT_STORE_NAME}',
    ]
    if items:
        lines.append('当前库存: ' + '、'.join([f"{str(x.get('name') or '')}×{int(x.get('count', 0) or 0)}" for x in items if int(x.get('count', 0) or 0) > 0]))
    else:
        lines.append('当前库存: 无')
    lines.extend([
        '使用说明: 只能使用当前库存里已购买且确实存在的道具；无匹配库存时不要虚空投喂、不要虚构消耗或好感变化。',
        '使用说明: 若用户只说“喂你/投喂你”但库存为空或不匹配，应视为未实际投喂，并提示先去猫猫士多店购买对应道具。',
        '日常互动: 已购零食/玩具可用于投喂、逗猫、陪 Alyx 玩；可正常接受、消耗库存并回复可爱互动。',
        'V3说明: V3 只决定是否把已接受互动记录为好感/剧情事件，不是投喂权限；普通日常投喂可只消耗 item_changes，affinity 保持 casual/0。',
        'V3说明: 确实消耗库存且 Alyx 真心接受/享受时，可同时输出 item_changes 和 affinity；投喂 reason_tag=gift_feed，玩具互动 reason_tag=quality_companionship。',
        'V3章节进度: progress≤ 是绝对节点上限提示，不是增量；若当前 chapter_progress 已达到或超过该值，不要输出这个较低 chapter_progress。',
    ])
    if items:
        summaries = [summary for summary in (_v3_item_event_summary(x) for x in items[:8] if isinstance(x, dict)) if summary]
        if summaries:
            lines.append(('可用V3事件: ' + '；'.join(summaries))[:600])
    return lines
