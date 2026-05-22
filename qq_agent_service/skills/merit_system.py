from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any

from qq_agent_service.app import asset_service, cat_feeding
from qq_agent_service.app.acl import is_deputy_or_above, is_leader_or_above, is_system_master, user_role
from qq_agent_service.app.merit_ledger import STATE_DIR, append_audit, read_ledger_for_user
from qq_agent_service.app.merit_economy import get_economy_summary, get_fund_monthly_flow, get_fund_recent_flow
from qq_agent_service.app.merit_orders import MeritOrderError, cancel_order, complete_order, get_order, list_orders, refund_order
from qq_agent_service.app.merit_products import find_product, list_products
from qq_agent_service.app.merit_wallet import MeritError, deduct_merit, get_wallet, grant_merit, list_wallets
from qq_agent_service.app.time_service import beijing_now, beijing_iso
from qq_agent_service.app.user_warehouse import WarehouseError, summary as warehouse_summary

WEEKLY_SALARY_PATH = STATE_DIR / 'weekly_salary.json'
MISC_LOCK_PATH = STATE_DIR / 'merit_misc.lock'
BOT_QQ_IDS = {'2267236706'}

MERIT_COMMAND_HINTS = (
    '资产', '功勋', '仓库', '铁血军火库', '军火库', '签到', '每日签到', '订单',
    '猫猫士多店', '猫娘投喂', '士多店', '投喂道具',
    '购买', '购买道具', '买',
    '军团基金收入', '军团基金支出',
    '发放本周干部工资', '查看商品', '完成订单', '退款订单', '取消订单', '军团基金', '分团账户', '军团经济', '收支明细', '资产明细', '资产流水'
)

def _strip_bot_at(text: str, ctx: dict[str, Any]) -> str:
    result = str(text or '').strip()
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip()
        if qq in BOT_QQ_IDS:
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
        if qq and qq not in BOT_QQ_IDS and qq not in ids:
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
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.stem + '.', suffix='.tmp', dir=str(STATE_DIR))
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
        from qq_agent_service.skills.ironblood_farm import asset_snapshot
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


def _fmt_assets(user_id: str) -> str:
    w = get_wallet(user_id)
    try:
        item_summary = warehouse_summary(user_id)
    except WarehouseError:
        item_summary = '暂无道具'
    item_summary = _merge_farm_assets(item_summary, _farm_coin_line(user_id))
    sections = [
        f'【我的资产】{user_id}',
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


def _parse_cat_purchase(text: str) -> tuple[str, int]:
    body = re.sub(r'^(?:购买道具|购买|买)\s*', '', str(text or '').strip()).strip()
    body = re.sub(r'^(?:猫猫士多店|猫娘投喂|投喂道具)\s*', '', body).strip()
    if not body:
        return '', 1
    count = 1
    m = re.search(r'(?:\s+|[×xX*])([1-9]\d{0,1})\s*$', body)
    if m:
        count = int(m.group(1))
        body = body[:m.start()].strip()
    m = re.match(r'^([1-9]\d{0,1})\s*(.+)$', body)
    if m:
        count = int(m.group(1))
        body = m.group(2).strip()
    m = re.match(r'^(.+?)([1-9]\d{0,1})\s*(?:个|份|条|罐)?$', body)
    if m and cat_feeding.find_product(m.group(1).strip()):
        body = m.group(1).strip()
        count = int(m.group(2))
    return body, max(1, min(99, count))


def _buy_cat_feeding_item(user_id: str, text: str) -> str:
    product_name, count = _parse_cat_purchase(text)
    product = cat_feeding.find_product(product_name)
    if not product:
        return '没找到这个投喂道具喵。发送“猫猫士多店”查看可购买的小鱼干、猫条、猫罐头、冻干等道具。'
    try:
        wallet, _tx, product = cat_feeding.purchase_item(user_id, product_name, count=count)
    except asset_service.AssetError as exc:
        if 'insufficient available merit' in str(exc):
            return f'功勋不足喵。{product.get("name")}×{count} 需要 {int(product.get("price") or 0) * count} 功勋。'
        return f'购买失败：{exc}'
    return f'购买成功：{product.get("name")}×{count} 已放入“我的资产”的【{cat_feeding.CAT_FEEDING_CATEGORY}】。剩余功勋：{int(wallet.get("available", 0) or 0)}。Alyx 是否接受投喂、好感是否变化，会由 QQMA 根据上下文判断喵。'


def _fmt_products() -> str:
    cats = {'arsenal_topup': '铁血军火库代充', 'qqa_item': 'Alyx 道具'}
    rows = list_products(enabled_only=True)
    lines = ['铁血军火库商品展示：', '说明：铁血军火库自助购买入口已关闭；当前仅保留商品展示、订单查询和管理员订单处理。Alyx 对话次数不再出售；master 不限额度，团长每日 10 次、副团长每日 5 次免费额度，其他群友当天第 1、6、11… 次 Alyx 对话各自动扣除 1 功勋。']
    for cat, title in cats.items():
        lines.append(f'【{title}】')
        for p in [x for x in rows if x.get('category') == cat]:
            mode = '人工处理' if p.get('delivery_mode') == 'manual' else '自动发放'
            lines.append(f"- {p.get('name')}：{p.get('price_merit')} 功勋（{mode}）")
    return '\n'.join(lines)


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
        return {'handled': True, 'reply': _fmt_assets(user_id)}
    if text in {'功勋账单', '我的功勋流水'}:
        return {'handled': True, 'reply': _fmt_ledger(user_id)}
    if text in {'我的资产明细', '资产明细', '我的收支明细', '收支明细', '个人资产收支', '资产收支明细', '资产流水', '我的资产流水'}:
        return {'handled': True, 'reply': _fmt_asset_flow_detail(user_id)}
    if text in {'签到', '每日签到'}:
        return {'handled': True, 'reply': _checkin_removed()}
    if text in {'猫猫士多店', '猫娘投喂商店', '投喂道具商店', '士多店'}:
        return {'handled': True, 'reply': cat_feeding.format_shop()}
    if text in {'铁血军火库', '军火库', '查看商品'}:
        return {'handled': True, 'reply': _fmt_products()}
    if text in {'我的订单', '查看我的订单'}:
        return {'handled': True, 'reply': _fmt_orders(list_orders(user_id=user_id, limit=8))}
    if text.startswith(('购买道具', '购买', '买')):
        cat_name, _cat_count = _parse_cat_purchase(text)
        if cat_feeding.find_product(cat_name):
            return {'handled': True, 'reply': _buy_cat_feeding_item(user_id, text)}
        product_name = re.sub(r'^(购买|买)\s*', '', text).strip()
        if product_name and find_product(product_name):
            return {'handled': True, 'reply': '铁血军火库自助购买入口已关闭喵。当前仅保留商品展示、订单查询和管理员订单处理。'}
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
