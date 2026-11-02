from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any

from plugins.economy import asset_market
from plugins.economy.state import asset_service
from plugins.economy import cat_feeding
from alyx_interaction_runtime.app.acl import is_deputy_or_above, is_leader_or_above, is_system_master, user_role
from plugins.economy.state.merit_ledger import STATE_DIR, append_audit, read_ledger_for_user
from plugins.economy.state.merit_economy import get_economy_summary, get_fund_monthly_flow, get_fund_recent_flow
from plugins.economy.merit_messages import append_merit_balance_hint
from plugins.economy.merit_orders import MeritOrderError, cancel_order, complete_order, get_order, list_orders, refund_order
from plugins.economy.merit_products import find_product, list_products
from plugins.economy.state.merit_wallet import MeritError, deduct_merit, get_wallet, grant_merit, list_wallets
from alyx_interaction_runtime.app.snowluma_account_runtime import is_bot_user_id
from alyx_interaction_runtime.app.time_service import beijing_now, beijing_iso
from plugins.economy.state.user_warehouse import WarehouseError, get_warehouse, item_category as warehouse_item_category, item_description as warehouse_item_description, item_label as warehouse_item_label, summary as warehouse_summary
from plugins.title import runtime as title_customization
from plugins.farm.render import render_farm_inventory_template

BOT_QQ_IDS = {'2267236706'}  # Legacy public constant; runtime checks use is_bot_user_id().

WEEKLY_SALARY_PATH = STATE_DIR / 'weekly_salary.json'
MISC_LOCK_PATH = STATE_DIR / 'merit_misc.lock'

MERIT_COMMAND_HINTS = (
    '资产', '功勋', '仓库', '签到', '每日签到', '订单',
    '猫猫士多店', '猫娘道具', '士多店', '投喂道具',
    '购买', '购买道具', '买', '出售',
    '军团基金收入', '军团基金支出',
    '发放本周干部工资', '完成订单', '退款订单', '取消订单', '军团基金', '分团账户', '军团经济', '收支明细', '资产明细', '资产流水'
)

def _strip_bot_at(text: str, ctx: dict[str, Any]) -> str:
    result = str(text or '').strip()
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip()
        if is_bot_user_id(qq):
            for token in (str(data.get('name') or ''), qq, str(data.get('display') or '')):
                token = token.strip()
                if token:
                    result = result.replace(f'@{token}', '').strip()
    return result.strip()


def _mentioned_user_ids(ctx: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or data.get('id') or '').strip()
        if qq and not is_bot_user_id(qq) and qq not in ids:
            ids.append(qq)
    return ids


def _target_user(text: str, ctx: dict[str, Any]) -> str | None:
    mentions = _mentioned_user_ids(ctx)
    if mentions:
        return mentions[0]
    m = re.search(r'(?:QQ|用户)?\s*(\d{5,})', text)
    return m.group(1) if m else None


def _amount(text: str) -> int | None:
    head = re.split(r'\s原因\s*', str(text or ''), maxsplit=1)[0]
    nums = re.findall(r'(?<!\d)(\d{1,7})(?!\d)', head)
    if not nums:
        return None
    # Commands may target by raw QQ id before the amount; the amount is the
    # final numeric token before “原因”. @ mentions usually carry the id in
    # message_segments instead of visible text, but this keeps raw-id input safe.
    try:
        return int(nums[-1])
    except Exception:
        return None


def _reason(text: str) -> str:
    m = re.search(r'原因\s*(.+)$', text)
    return (m.group(1).strip() if m else '').strip()


def _load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else dict(default)
    except Exception:
        return dict(default)


def _save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.stem + '.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp): os.unlink(tmp)
        except Exception: pass


class _MiscLock:
    def __enter__(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._fh = MISC_LOCK_PATH.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self
    def __exit__(self, exc_type, exc, tb):
        try: fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally: self._fh.close()


def _farm_coin_line(user_id: str) -> str:
    try:
        from plugins.farm.runtime import asset_snapshot
        snapshot = asset_snapshot(user_id)
    except Exception:
        snapshot = None
    if not isinstance(snapshot, dict):
        return ''
    return f'农场币：{int(snapshot.get("farm_coins", 0) or 0)}'


def _merge_farm_assets(item_summary: str, farm_coin_line: str) -> str:
    text = str(item_summary or '').strip() or '暂无道具'
    coin_line = str(farm_coin_line or '').strip()
    if not coin_line:
        return text.replace('【铁血农场】', '【农场仓库】')
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if line.startswith('【农场仓库】') or line.startswith('【铁血农场】'):
            rest = line.replace('【农场仓库】', '', 1).replace('【铁血农场】', '', 1).strip() or '暂无道具'
            lines[idx] = f'【农场仓库】\n{coin_line}\n{rest}'
            return '\n'.join(lines).replace('【铁血农场】', '【农场仓库】')
    farm_block = f'【农场仓库】\n{coin_line}\n暂无道具'
    if text == '暂无道具':
        return farm_block
    return f'{farm_block}\n{text.replace("【铁血农场】", "【农场仓库】")}'


SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
ASSET_ICON_DIR = SERVICE_ROOT / 'assets' / 'farm' / 'asset_items'
ASSET_ICON_MANIFEST_PATH = ASSET_ICON_DIR / 'manifest.json'
CAT_STORE_ICON_DIR = SERVICE_ROOT / 'assets' / 'farm' / 'cat_store_items'
CAT_STORE_ICON_MANIFEST_PATH = CAT_STORE_ICON_DIR / 'manifest.json'
_ASSET_ICON_MANIFEST_CACHE: dict[str, Any] | None = None
_CAT_STORE_ICON_MANIFEST_CACHE: dict[str, Any] | None = None


def _asset_icon_manifest() -> dict[str, Any]:
    global _ASSET_ICON_MANIFEST_CACHE
    if _ASSET_ICON_MANIFEST_CACHE is not None:
        return _ASSET_ICON_MANIFEST_CACHE
    try:
        raw = json.loads(ASSET_ICON_MANIFEST_PATH.read_text(encoding='utf-8'))
    except Exception:
        raw = {}
    _ASSET_ICON_MANIFEST_CACHE = raw if isinstance(raw, dict) else {}
    return _ASSET_ICON_MANIFEST_CACHE


def _asset_base_icon_name(item_name: str) -> str:
    text = str(item_name or '').strip()
    for prefix in ('优质', '精品', '极品'):
        if text.startswith(prefix) and len(text) > len(prefix):
            return text[len(prefix):]
    return text


def _asset_icon_path(item_name: str) -> str:
    name = str(item_name or '').strip()
    for key in (name, _asset_base_icon_name(name)):
        row = _asset_icon_manifest().get(key)
        if isinstance(row, dict):
            file_name = str(row.get('file') or '').strip()
            path = ASSET_ICON_DIR / file_name if file_name else None
            if path and path.exists():
                return str(path)
    try:
        from plugins.farm import runtime as ironblood_farm
        if hasattr(ironblood_farm, '_shop_icon_path'):
            path = ironblood_farm._shop_icon_path(name)
            if path:
                return path
    except Exception:
        return ''
    return ''


def _cat_store_icon_manifest() -> dict[str, Any]:
    global _CAT_STORE_ICON_MANIFEST_CACHE
    if _CAT_STORE_ICON_MANIFEST_CACHE is not None:
        return _CAT_STORE_ICON_MANIFEST_CACHE
    try:
        raw = json.loads(CAT_STORE_ICON_MANIFEST_PATH.read_text(encoding='utf-8'))
    except Exception:
        raw = {}
    _CAT_STORE_ICON_MANIFEST_CACHE = raw if isinstance(raw, dict) else {}
    return _CAT_STORE_ICON_MANIFEST_CACHE


def _cat_store_icon_path(item_name: str) -> str:
    row = _cat_store_icon_manifest().get(str(item_name or '').strip())
    if not isinstance(row, dict):
        return ''
    file_name = str(row.get('file') or '').strip()
    path = CAT_STORE_ICON_DIR / file_name if file_name else None
    return str(path) if path and path.exists() else ''


def _purchase_icon_path(product: dict[str, Any]) -> str:
    name = str(product.get('name') or '').strip()
    if str(product.get('kind') or '') == 'cat_feed':
        return _cat_store_icon_path(name)
    return _asset_icon_path(name)


def _with_purchase_icon(reply: str, product: dict[str, Any]) -> tuple[str, bool]:
    icon_path = _purchase_icon_path(product)
    if not icon_path:
        return reply, False
    return f'{reply}\nMEDIA:{icon_path}', True


def _cat_store_template_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    tag_by_section = {'猫猫投喂': '投喂', '冰室饮品': '饮品', '冰室雪糕': '雪糕', '猫猫玩具': '玩具'}
    for product in cat_feeding.CAT_FEEDING_PRODUCTS:
        name = str(product.get('name') or '')
        section = str(product.get('section') or '猫猫投喂')
        rows.append({
            'section': section,
            'name': name,
            'meta': str(product.get('note') or ''),
            'price': f"{int(product.get('price', 0) or 0)} 功勋",
            'desc': str(product.get('affinity_hint') or ''),
            'tag': tag_by_section.get(section, section),
            'owned': '',
            'icon': _cat_store_icon_path(name),
        })
    return rows


def _render_cat_store() -> str:
    try:
        media_path = render_farm_inventory_template(
            cat_feeding.CAT_STORE_NAME,
            _cat_store_template_rows(),
            subtitle='猫娘道具｜功勋购买',
            footer='购买 <名称> [数量]，例如：购买 小鱼干 3',
            columns=3,
        )
    except Exception:
        media_path = ''
    return f'MEDIA:{media_path}' if media_path else cat_feeding.format_shop()


def _asset_owner_name(user_id: str, ctx: dict[str, Any] | None = None) -> str:
    data = ctx if isinstance(ctx, dict) else {}
    for key in ('sender_card', 'card', 'display_name', 'sender_name', 'nickname', 'name'):
        value = str(data.get(key) or '').strip()
        if value:
            return value[:24]
    return str(user_id or '我')[:24]


def _asset_display_description(item_id: str, name: str, category: str) -> str:
    desc = warehouse_item_description(str(item_id or '')).strip()
    if desc:
        return desc
    cat = str(category or '').strip()
    if cat == '铁血农场':
        return '铁血农场道具，可在农场系统中使用、出售或提交委托'
    if cat and cat != '其他':
        return f'{cat}道具'
    return str(name or '资产道具')


def _asset_template_rows(user_id: str) -> list[dict[str, Any]]:
    try:
        row = get_warehouse(user_id)
    except WarehouseError:
        return []
    items = row.get('items') if isinstance(row.get('items'), dict) else {}
    order = ['农场仓库', '特殊仓库', '牛牛决斗', '铁血军火库', 'Alyx 道具', '猫娘投喂', '其他']
    rows: list[dict[str, Any]] = []
    for item_id, rec in sorted(items.items(), key=lambda kv: (order.index(warehouse_item_category(str(kv[0]))) if warehouse_item_category(str(kv[0])) in order else 99, str((kv[1] or {}).get('name') or kv[0]))):
        if not isinstance(rec, dict):
            continue
        count = int(rec.get('count', 0) or 0)
        if count <= 0:
            continue
        name = warehouse_item_label(str(item_id))
        category = warehouse_item_category(str(item_id))
        rows.append({
            'section': '农场仓库' if category == '铁血农场' else category,
            'name': name,
            'meta': f'持有 {count}',
            'price': '',
            'desc': _asset_display_description(str(item_id), name, category),
            'tag': '资产',
            'owned': f'×{count}',
            'icon': _asset_icon_path(name),
        })
    return rows


def _render_assets_inventory(user_id: str, wallet: dict[str, Any], ctx: dict[str, Any] | None = None) -> str:
    rows = _asset_template_rows(user_id)
    if not rows:
        rows = [{'section': '资产', 'name': '暂无道具', 'meta': '空仓库', 'price': '', 'desc': '可以通过商店、农场、活动获得道具。', 'tag': '资产', 'owned': '', 'icon': ''}]
    farm_coin = _farm_coin_line(user_id)
    subtitle = f'功勋 可用 {wallet["available"]}｜冻结 {wallet["frozen"]}｜{farm_coin}' if farm_coin else f'功勋 可用 {wallet["available"]}｜冻结 {wallet["frozen"]}'
    footer = f'累计获得 {wallet["lifetime_earned"]}｜累计消耗 {wallet["lifetime_spent"]}｜资产流水：我的资产流水'
    try:
        path = render_farm_inventory_template(f'{_asset_owner_name(user_id, ctx)}的资产', rows, subtitle=subtitle, footer=footer, columns=3)
    except Exception:
        path = ''
    return f'MEDIA:{path}' if path else ''


def _fmt_assets(user_id: str, ctx: dict[str, Any] | None = None) -> str:
    w = get_wallet(user_id)
    media = _render_assets_inventory(user_id, w, ctx)
    if media:
        return media
    try:
        item_summary = warehouse_summary(user_id)
    except WarehouseError:
        item_summary = '暂无道具'
    item_summary = _merge_farm_assets(item_summary, _farm_coin_line(user_id))
    sections = [
        f'【{_asset_owner_name(user_id, ctx)}的资产】{user_id}',
        f'【军团功勋】可用：{w["available"]}｜冻结：{w["frozen"]}｜累计获得：{w["lifetime_earned"]}｜累计消耗：{w["lifetime_spent"]}',
    ]
    sections.append(item_summary)
    return '\n'.join(sections)[:1500]


def _fmt_wallet(user_id: str) -> str:
    return _fmt_assets(user_id)


def _fmt_ledger(user_id: str) -> str:
    rows = read_ledger_for_user(user_id, limit=8)
    if not rows:
        return '还没有功勋流水喵。'
    lines = ['最近功勋流水：']
    for r in rows:
        lines.append(f"{str(r.get('created_at') or '')[:19]} {r.get('type')} {r.get('amount')}｜余额 {r.get('balance_before')}→{r.get('balance_after')}｜{r.get('reason')}")
    return '\n'.join(lines)


def _asset_item_delta_text(row: dict[str, Any]) -> str:
    parts: list[str] = []
    adds = row.get('item_adds') if isinstance(row.get('item_adds'), dict) else {}
    removes = row.get('item_removes') if isinstance(row.get('item_removes'), dict) else {}
    if adds:
        text = '、'.join([f'+{int(v)} {str(k)}' for k, v in list(adds.items())[:4] if int(v or 0) > 0])
        if text:
            parts.append(f'道具收入 {text}')
    if removes:
        text = '、'.join([f'-{int(v)} {str(k)}' for k, v in list(removes.items())[:4] if int(v or 0) > 0])
        if text:
            parts.append(f'道具支出 {text}')
    return '；'.join(parts)


def _asset_flow_delta(row: dict[str, Any]) -> tuple[int, int]:
    try:
        available_delta = int(row.get('balance_after', 0) or 0) - int(row.get('balance_before', 0) or 0)
    except Exception:
        available_delta = 0
    try:
        frozen_delta = int(row.get('frozen_after', 0) or 0) - int(row.get('frozen_before', 0) or 0)
    except Exception:
        frozen_delta = 0
    return available_delta, frozen_delta


def _fmt_asset_flow_detail(user_id: str, *, limit: int = 12) -> str:
    rows = read_ledger_for_user(user_id, limit=limit)
    wallet = get_wallet(user_id)
    if not rows:
        return f'【个人资产收支明细】{user_id}\n当前功勋：可用 {wallet["available"]}｜冻结 {wallet["frozen"]}\n暂无资产流水喵。'
    income = 0
    expense = 0
    item_income = 0
    item_expense = 0
    lines = [
        f'【个人资产收支明细】{user_id}',
        f'当前功勋：可用 {wallet["available"]}｜冻结 {wallet["frozen"]}｜累计获得 {wallet["lifetime_earned"]}｜累计消耗 {wallet["lifetime_spent"]}',
        f'最近 {len(rows)} 条：',
    ]
    for row in reversed(rows):
        available_delta, frozen_delta = _asset_flow_delta(row)
        if available_delta > 0:
            income += available_delta
        elif available_delta < 0:
            expense += abs(available_delta)
        adds = row.get('item_adds') if isinstance(row.get('item_adds'), dict) else {}
        removes = row.get('item_removes') if isinstance(row.get('item_removes'), dict) else {}
        item_income += sum(max(0, int(v or 0)) for v in adds.values())
        item_expense += sum(max(0, int(v or 0)) for v in removes.values())
        merit_parts: list[str] = []
        if available_delta:
            merit_parts.append(f'功勋{available_delta:+d}')
        if frozen_delta:
            merit_parts.append(f'冻结{frozen_delta:+d}')
        item_text = _asset_item_delta_text(row)
        detail = '；'.join([x for x in ['，'.join(merit_parts), item_text] if x]) or '资产状态记录'
        reason = str(row.get('reason') or row.get('type') or '').strip()
        lines.append(f"{str(row.get('created_at') or '')[:16]}｜{detail}｜余额 {row.get('balance_before')}→{row.get('balance_after')}｜{reason}")
    lines.insert(2, f'本页合计：功勋收入 +{income}｜功勋支出 -{expense}｜道具收入 +{item_income}｜道具支出 -{item_expense}')
    return '\n'.join(lines)[:1800]


def _parse_asset_purchase(text: str) -> tuple[str, int]:
    return asset_market.parse_trade_request(text, action_words=('购买道具', '购买', '买'))


def _buy_asset_item(user_id: str, text: str) -> str | None:
    product_name, count = _parse_asset_purchase(text)
    product = asset_market.find_purchase_product(product_name)
    if not product:
        return None
    try:
        wallet, _tx, product = asset_market.purchase(user_id, product_name, count=count)
    except asset_service.AssetError as exc:
        if 'insufficient palou coins' in str(exc):
            return f'帕佬币不足喵。{product.get("name")}×{count} 需要 {int(product.get("price") or 0) * count} 帕佬币。发送“帕佬币充值 <功勋数>”兑换。'
        if 'insufficient available merit' in str(exc):
            return append_merit_balance_hint(f'功勋不足喵。{product.get("name")}×{count} 需要 {int(product.get("price") or 0) * count} 功勋。')
        if 'niuniu item cap reached' in str(exc):
            return f'{product.get("name")} 每人最多持有 {asset_market.NIUNIU_ITEM_CAP} 个喵，多的牛牛道具会被收回。'
        return f'购买失败：{exc}'
    actual_count = int(product.get('purchased_count') or count)
    requested_count = int(product.get('requested_count') or count)
    cap_text = f' 每人最多 {asset_market.NIUNIU_ITEM_CAP} 个，本次只购买 {actual_count} 个。' if actual_count < requested_count and str(product.get('kind') or '') == 'niuniu' else ''
    if str(product.get('kind') or '') == 'palou':
        reply = f'购买成功：{product.get("name")}×{actual_count} 已放入“我的资产”的【{product.get("category")}】。剩余帕佬币：{int(product.get("palou_coin_balance", wallet.get("palou_coins", 0)) or 0)}。{cap_text}'
    else:
        reply = f'购买成功：{product.get("name")}×{actual_count} 已放入“我的资产”的【{product.get("category")}】。剩余功勋：{int(wallet.get("available", 0) or 0)}。{cap_text}'
    return _with_purchase_icon(reply, product)[0]


def _sell_asset_item(user_id: str, text: str) -> str | None:
    product_name, count = asset_market.parse_trade_request(text, action_words=('出售', '卖'))
    product = asset_market.find_tradeable_item(product_name)
    if not product:
        return None
    return f'{product.get("name")} 暂不支持出售喵；当前非农场道具统一在“我的资产”里保管和使用。'


def _fmt_order(order: dict[str, Any]) -> str:
    return f"订单 {order.get('order_id')}\n商品：{order.get('product_name')}\n状态：{order.get('status')}\n价格：{order.get('price_merit')} 功勋\n创建：{str(order.get('created_at') or '')[:19]}"


def _fmt_orders(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return '暂无订单喵。'
    lines = ['最近订单：']
    for o in rows:
        lines.append(f"{o.get('order_id')}｜{o.get('product_name')}｜{o.get('status')}｜{o.get('price_merit')}功勋")
    return '\n'.join(lines)


def _checkin_removed() -> str:
    return '功勋签到已合并到鹿管签到啦。请发送“鹿”“🦌”或“鹿管”完成每日签到并领取功勋。'

def _week_key() -> str:
    d = beijing_now().date()
    year, week, _ = d.isocalendar()
    return f'{year}-W{week:02d}'


def _salary() -> str:
    return '干部工资已改为每周周报结算自动发放：团长 5 功勋，副团长 3 功勋，从分团账户余额扣除。'


def _handle_admin(text: str, ctx: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    if text.startswith(('发放功勋', '授予功勋')):
        return {'handled': True, 'reply': '团长直接发放功勋已禁用喵。现在功勋发放统一由军团基金执行：鹿管签到、周报贡献奖励、周报结算工资等自动路径会从对应账户出账。'}
    if text.startswith('扣除功勋'):
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以扣除功勋喵。'}
        target = _target_user(text, ctx); amount = _amount(text); reason = _reason(text)
        if not target or not amount or not reason:
            return {'handled': True, 'reply': '格式：扣除功勋 @用户 <数量> 原因 <原因>'}
        try:
            wallet, _ = deduct_merit(target, amount, f'团长扣除：{reason}', user_id, tx_type='deduct')
        except MeritError as exc:
            return {'handled': True, 'reply': f'扣除失败：{exc}'}
        return {'handled': True, 'reply': f'已扣除 {target} 的 {amount} 功勋。当前可用：{wallet["available"]}'}
    if text.startswith('查看 ') and '功勋' in text:
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以查看他人功勋喵。'}
        target = _target_user(text, ctx)
        if not target:
            return {'handled': True, 'reply': '请 @一个成员或写 QQ 号喵。'}
        return {'handled': True, 'reply': _fmt_wallet(target)}
    if text.startswith('查看功勋流水'):
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以查看他人流水喵。'}
        target = _target_user(text, ctx) or user_id
        return {'handled': True, 'reply': _fmt_ledger(target)}
    if text == '查看功勋排行榜':
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以查看排行榜喵。'}
        rows = list_wallets()[:10]
        if not rows:
            return {'handled': True, 'reply': '暂无功勋账户喵。'}
        return {'handled': True, 'reply': '功勋排行榜：\n' + '\n'.join([f"{i+1}. {w['user_id']}：{w['available']} 可用 / {w['frozen']} 冻结" for i, w in enumerate(rows)])}
    if text == '查看军火库订单':
        if not is_deputy_or_above(user_id):
            return {'handled': True, 'reply': '只有副团长及以上可以查看军火库订单喵。'}
        return {'handled': True, 'reply': _fmt_orders(list_orders(limit=12, open_only=True))}
    if text.startswith('完成订单'):
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以完成订单喵。'}
        oid = text.replace('完成订单', '', 1).strip().split()[0] if text.replace('完成订单', '', 1).strip() else ''
        try:
            return {'handled': True, 'reply': '订单已完成。\n' + _fmt_order(complete_order(oid, user_id))}
        except (MeritOrderError, MeritError) as exc:
            return {'handled': True, 'reply': f'完成订单失败：{exc}'}
    if text.startswith('退款订单'):
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以退款订单喵。'}
        oid = text.replace('退款订单', '', 1).strip().split()[0] if text.replace('退款订单', '', 1).strip() else ''
        try:
            return {'handled': True, 'reply': '订单已退款。\n' + _fmt_order(refund_order(oid, user_id))}
        except (MeritOrderError, MeritError) as exc:
            return {'handled': True, 'reply': f'退款订单失败：{exc}'}
    if text == '发放本周干部工资':
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以发放干部工资喵。'}
        return {'handled': True, 'reply': _salary()}
    return None


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    ctx = context or {}
    text = _strip_bot_at(str(content or '').strip(), ctx)
    user_id = str(ctx.get('user_id') or '').strip()
    if not user_id:
        return None
    if not any(h in text for h in MERIT_COMMAND_HINTS):
        return None

    admin = _handle_admin(text, ctx, user_id)
    if admin:
        return admin

    if text in {'军团基金支出', '查看军团基金支出', '基金支出', '查看基金支出'}:
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以查看军团基金支出喵。'}
        return {'handled': True, 'reply': get_fund_recent_flow('expense')}
    if text in {'军团基金收入', '查看军团基金收入', '基金收入', '查看基金收入'}:
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以查看军团基金收入喵。'}
        return {'handled': True, 'reply': get_fund_recent_flow('income')}
    if text in {'查看军团基金流水', '军团基金流水', '查看军团基金每月流水', '军团基金每月流水', '军团基金收支', '查看军团基金收支'}:
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以查看军团基金流水喵。'}
        return {'handled': True, 'reply': get_fund_monthly_flow()}
    if text in {'查看军团基金', '军团基金', '查看分团账户', '分团账户', '查看军团经济', '军团经济'}:
        if not is_leader_or_above(user_id):
            return {'handled': True, 'reply': '只有团长及以上可以查看军团经济账户喵。'}
        return {'handled': True, 'reply': get_economy_summary()}
    if text in {'我的资产', '查看我的资产', '我的仓库', '我的功勋', '查看我的功勋'}:
        return {'handled': True, 'reply': _fmt_assets(user_id, ctx)}
    if text in {'功勋账单', '我的功勋流水'}:
        return {'handled': True, 'reply': _fmt_ledger(user_id)}
    if text in {'我的资产明细', '资产明细', '我的收支明细', '收支明细', '个人资产收支', '资产收支明细', '资产流水', '我的资产流水'}:
        return {'handled': True, 'reply': _fmt_asset_flow_detail(user_id)}
    if text in {'签到', '每日签到'}:
        return {'handled': True, 'reply': _checkin_removed()}
    if text in {'猫猫士多店', '猫娘道具', '猫娘道具商店', '投喂道具商店', '士多店'}:
        return {'handled': True, 'reply': _render_cat_store()}
    if text in {'我的订单', '查看我的订单'}:
        return {'handled': True, 'reply': _fmt_orders(list_orders(user_id=user_id, limit=8))}
    if text.startswith(('购买道具', '购买', '买')):
        product_name = re.sub(r'^(购买道具|购买|买)\s*', '', text).strip()
        title_reply = title_customization.start_purchase(user_id, str(ctx.get('group_id') or ''), product_name)
        if title_reply:
            return {'handled': True, 'reply': title_reply}
        asset_reply = _buy_asset_item(user_id, text)
        if asset_reply:
            return {'handled': True, 'reply': asset_reply}
        if product_name and find_product(product_name):
            return {'handled': True, 'reply': '这个军火库商品暂不支持购买喵。发送“铁血军火库”查看当前商品。'}
        return None
    if text.startswith(('出售', '卖')):
        sell_reply = _sell_asset_item(user_id, text)
        if sell_reply:
            return {'handled': True, 'reply': sell_reply}
        return None
    if text.startswith('查看订单'):
        oid = text.replace('查看订单', '', 1).strip().split()[0] if text.replace('查看订单', '', 1).strip() else ''
        order = get_order(oid)
        if not order:
            return {'handled': True, 'reply': '没找到这个订单喵。'}
        if str(order.get('user_id')) != user_id and not is_deputy_or_above(user_id):
            return {'handled': True, 'reply': '只能查看自己的订单喵。'}
        return {'handled': True, 'reply': _fmt_order(order)}
    if text.startswith('取消订单'):
        oid = text.replace('取消订单', '', 1).strip().split()[0] if text.replace('取消订单', '', 1).strip() else ''
        try:
            order = cancel_order(oid, user_id)
            return {'handled': True, 'reply': '订单已取消并返还冻结功勋。\n' + _fmt_order(order)}
        except (MeritOrderError, MeritError) as exc:
            return {'handled': True, 'reply': f'取消订单失败：{exc}'}
    return None
