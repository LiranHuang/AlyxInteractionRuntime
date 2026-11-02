from __future__ import annotations

import re
from typing import Any

from plugins.economy.state import asset_service
from plugins.economy import cat_feeding
from plugins.economy.state.merit_economy import fund_receive_user
from plugins.economy.state.user_warehouse import item_category, item_label

NIUNIU_ITEM_PRICES: dict[str, int] = {
    'viagra': 3,
    'guard': 2,
    'steal': 3,
    'lock': 3,
    'reflect': 5,
}
NIUNIU_ITEM_CAP = 3

NIUNIU_ITEM_ALIASES: dict[str, tuple[str, ...]] = {
    'viagra': ('伟哥',),
    'guard': ('护裆', '护裆卡'),
    'steal': ('偷牛卡',),
    'lock': ('锁长卡', '锁牛卡', '锁长', '锁牛'),
    'reflect': ('反转卡',),
}

PALOU_ITEM_PRICES: dict[str, int] = {
    'ball:normal': 10,
    'ball:advanced': 30,
    'ball:super': 60,
    'ball:master': 999,
    'tm:40': 20,
    'tm:60': 40,
    'tm:90': 60,
    'tm:120': 80,
    'tm:200': 120,
    'tm:mowan:40': 20,
    'tm:mowan:60': 40,
    'tm:mowan:90': 60,
    'tm:mowan:120': 80,
    'tm:mowan:200': 120,
    'tm:maodie:40': 20,
    'tm:maodie:60': 40,
    'tm:maodie:90': 60,
    'tm:maodie:120': 80,
    'tm:maodie:200': 120,
    'item:level_elixir': 50,
    'item:release_contract': 300,
    'item:defense_stance': 60,
}

PALOU_ITEM_ALIASES: dict[str, tuple[str, ...]] = {
    'ball:normal': ('帕佬球', '帕鲁球', '普通帕佬球', '普通帕鲁球'),
    'ball:advanced': ('高级帕佬球', '高级帕鲁球'),
    'ball:super': ('超级帕佬球', '超级帕鲁球'),
    'ball:master': ('大师帕佬球', '大师帕鲁球', '大师球'),
    'tm:40': ('牛马40技能机',),
    'tm:60': ('牛马60技能机',),
    'tm:90': ('牛马90技能机',),
    'tm:120': ('牛马120技能机',),
    'tm:200': ('牛马200技能机',),
    'tm:mowan:40': ('魔丸40技能机',),
    'tm:mowan:60': ('魔丸60技能机',),
    'tm:mowan:90': ('魔丸90技能机',),
    'tm:mowan:120': ('魔丸120技能机',),
    'tm:mowan:200': ('魔丸200技能机',),
    'tm:maodie:40': ('耄耋40技能机',),
    'tm:maodie:60': ('耄耋60技能机',),
    'tm:maodie:90': ('耄耋90技能机',),
    'tm:maodie:120': ('耄耋120技能机',),
    'tm:maodie:200': ('耄耋200技能机',),
    'item:level_elixir': ('初级经验秘药', '经验秘药', '初级经验提升秘药', '经验提升秘药', '初级秘药', '秘药'),
    'item:release_contract': ('赎身契',),
    'item:defense_stance': ('防御立场',),
}


def niuniu_item_id(slug: str) -> str:
    return f'niuniu:{str(slug or "").strip()}'


def palou_item_id(slug: str) -> str:
    return f'palou:{str(slug or "").strip()}'


def _normalize_lookup(text: str) -> str:
    return re.sub(r'\s+', '', str(text or '').strip())


def _cat_products() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for product in cat_feeding.CAT_FEEDING_PRODUCTS:
        rows.append({
            'kind': 'cat_feed',
            'item_id': cat_feeding.item_id(str(product['slug'])),
            'name': str(product['name']),
            'price': int(product['price']),
            'category': cat_feeding.CAT_FEEDING_CATEGORY,
            'aliases': tuple(str(x) for x in product.get('aliases', ())),
            'store': cat_feeding.CAT_STORE_NAME,
        })
    return rows


def _niuniu_products() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for slug, price in NIUNIU_ITEM_PRICES.items():
        iid = niuniu_item_id(slug)
        rows.append({
            'kind': 'niuniu',
            'item_id': iid,
            'name': item_label(iid),
            'price': int(price),
            'category': item_category(iid),
            'aliases': NIUNIU_ITEM_ALIASES.get(slug, ()),
            'store': '牛牛商店',
        })
    return rows


def _palou_products() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for slug, price in PALOU_ITEM_PRICES.items():
        iid = palou_item_id(slug)
        rows.append({
            'kind': 'palou',
            'item_id': iid,
            'name': item_label(iid),
            'price': int(price),
            'category': item_category(iid),
            'aliases': PALOU_ITEM_ALIASES.get(slug, ()),
            'store': '帕佬商店',
        })
    return rows


def purchase_products() -> list[dict[str, Any]]:
    return [*_cat_products(), *_niuniu_products(), *_palou_products()]


def find_purchase_product(name: str) -> dict[str, Any] | None:
    needle = _normalize_lookup(name)
    if not needle:
        return None
    for product in purchase_products():
        candidates = [str(product.get('name') or ''), *(str(x) for x in product.get('aliases', ()) or ())]
        if needle in {_normalize_lookup(x) for x in candidates}:
            return dict(product)
    return None


def parse_trade_request(text: str, *, action_words: tuple[str, ...]) -> tuple[str, int]:
    body = str(text or '').strip()
    prefix_pattern = '|'.join(re.escape(x) for x in sorted(action_words, key=len, reverse=True))
    body = re.sub(rf'^(?:{prefix_pattern})\s*', '', body).strip()
    body = re.sub(r'^(?:猫猫士多店|猫娘道具|投喂道具|牛牛商店|牛牛道具|牛子商店|牛子道具|帕佬商店|口袋帕佬商店|帕佬道具)\s*', '', body).strip()
    body = re.sub(rf'^(?:{prefix_pattern})\s*', '', body).strip()
    if not body:
        return '', 1
    if find_purchase_product(body):
        return body, 1
    count = 1
    m = re.search(r'(?:\s+|[×xX*])([1-9]\d{0,1})\s*$', body)
    if m:
        count = int(m.group(1))
        body = body[:m.start()].strip()
    m = re.match(r'^([1-9]\d{0,1})\s*(.+)$', body)
    if m:
        count = int(m.group(1))
        body = m.group(2).strip()
    m = re.match(r'^(.+?)([1-9]\d{0,1})\s*(?:个|份|条|罐|张)?$', body)
    if m and find_purchase_product(m.group(1).strip()):
        body = m.group(1).strip()
        count = int(m.group(2))
    return body, max(1, min(99, count))


def purchase(user_id: str, product_name: str, *, count: int = 1) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    product = find_purchase_product(product_name)
    qty = max(1, min(99, int(count or 1)))
    if not product:
        raise asset_service.AssetError('unknown purchase item')
    requested_qty = qty
    if str(product.get('kind') or '') == 'niuniu':
        row = asset_service.get_items(user_id, label_fn=item_label, category_fn=item_category)
        rec = (row.get('items') or {}).get(str(product.get('item_id') or ''))
        current = int((rec or {}).get('count', 0) or 0) if isinstance(rec, dict) else 0
        remaining = max(0, NIUNIU_ITEM_CAP - current)
        if remaining <= 0:
            raise asset_service.AssetError('niuniu item cap reached')
        qty = min(qty, remaining)
    price = int(product['price']) * qty
    reason = f"商店购买：{product['store']} {product['name']}×{qty}"
    if str(product.get('kind') or '') == 'palou':
        try:
            from alyx_interaction_runtime.app.plugin_dispatch import request_plugin_decision
            decision = request_plugin_decision('pocket_palou', 'pocket_palou.purchase_spend.v1', {'user_id': str(user_id or ''), 'amount': price, 'reason': reason})
            if not isinstance(decision, dict):
                raise RuntimeError('pocket_palou_plugin_unavailable')
            if decision.get('ok') is False and isinstance(decision.get('error'), str) and decision['error']:
                raise RuntimeError(decision['error'])
            wallet, tx = decision.get('wallet'), decision.get('tx')
            if decision.get('ok') is not True or not isinstance(wallet, dict) or not isinstance(wallet.get('palou_coins'), int) or isinstance(wallet.get('palou_coins'), bool) or int(wallet['palou_coins']) < 0 or not isinstance(tx, dict) or not isinstance(tx.get('tx_id'), str) or not tx['tx_id'].strip():
                raise RuntimeError('pocket_palou_plugin_unavailable')
        except Exception as exc:
            raise asset_service.AssetError(str(exc))
        product['currency'] = 'palou_coin'
        product['palou_coin_balance'] = int(wallet.get('palou_coins', 0) or 0)
    else:
        wallet, tx = fund_receive_user(user_id, price, reason, operator_user_id='asset_market', tx_type='store_purchase')
        product['currency'] = 'merit'
    asset_service.apply_item_changes(
        user_id,
        adds={str(product['item_id']): qty},
        source='store_purchase',
        reason=reason,
        meta={'fund_tx_id': tx.get('tx_id'), 'store': product.get('store'), 'price': price, 'currency': product.get('currency')},
        label_fn=item_label,
        category_fn=item_category,
    )
    product['purchased_count'] = qty
    product['requested_count'] = requested_qty
    return wallet, tx, product


def find_tradeable_item(name: str) -> dict[str, Any] | None:
    return find_purchase_product(name)
