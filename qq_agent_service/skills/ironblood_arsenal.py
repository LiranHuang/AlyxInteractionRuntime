from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from qq_agent_service.app.acl import is_deputy_or_above, is_leader_or_above, is_system_master, role_members
from qq_agent_service.app import arsenal_catalog, arsenal_giftcard_market, arsenal_orders, asset_service, qqma_recharge_dispatcher, qqma_recharge_runner, wotb_binding
from qq_agent_service.app.merit_economy import EconomyError, fund_grant_user
from qq_agent_service.app.time_service import beijing_iso, beijing_now
from qq_agent_service.app.outbound_service import send_private_file, send_private_reply
from qq_agent_service.skills import help_command, merit_system

MERIT_RECHARGE_CNY_OPTIONS = (5, 10, 20, 50, 100)
GIFTCARD_COMMANDS = ('礼品卡比价', '刷新礼品卡比价', '礼品卡比价源')
MASTER_COMMANDS = ('军火库订单', '确认收款', '开始处理', '完成订单', '驳回付款', '取消订单', '清除凭据', '查看订单', *GIFTCARD_COMMANDS)
AUTO_PAYMENT_CONFIRM_START_HOUR = 6
AUTO_PAYMENT_CONFIRM_END_HOUR = 14
AUTO_PAYMENT_CONFIRM_OPERATOR = 'auto_payment_window'
QQMA_KNOWLEDGE_BASE_ROOT = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/knowledge_base')
CREED_DIR = QQMA_KNOWLEDGE_BASE_ROOT / '军团信条'
CHRONICLE_DIR = QQMA_KNOWLEDGE_BASE_ROOT / '军团编年史'
LEGION_GIFT_CODE_PATH = asset_service.STATE_DIR / 'legion_gift_codes.json'
LEGION_GIFT_CODE_LOCK_PATH = asset_service.STATE_DIR / 'legion_gift_codes.lock'
PRIVATE_DOCUMENT_DIR = asset_service.STATE_DIR / 'private_documents'
LEGION_GIFT_CODES = {
    'ILOVEALYX': {'amount': 50, 'label': 'ILOVEALYX', 'enabled': True},
}
CREED_ORDER = {
    '总览': 0,
    '一': 1,
    '二': 2,
    '三': 3,
    '四': 4,
    '五': 5,
    '六': 6,
    '七': 7,
    '八': 8,
    '九': 9,
    '十': 10,
    '十一': 11,
}
PRIVATE_MAIN_MENU_DIGITS = {str(i) for i in range(1, 14)}
PRIVATE_QQMA_CHAT_CLOSE_COMMAND = '88'


def private_main_menu_reply() -> str:
    return (
        '你好呀！我是Alyx，你的军团助手 (≧ω≦)/~\n'
        '有什么需要帮助喵？\n\n'
        '☕️【军团服务】\n'
        '1. Alyx聊天与养成\n'
        '2. 绑定WOTB账号\n'
        '3. WOTB战绩查询\n'
        '4. 兑换军团礼品码\n'
        '5. 猫猫士多店\n'
        '6. 军火库代充\n'
        '7. 基础指令\n\n'
        '🎮【军团小游戏】\n'
        '8. 铁血农场\n'
        '9. 牛牛决斗\n'
        '10. 末日生存\n\n'
        '📚【军团QA】\n'
        '11. 军团信条\n'
        '12. 军团编年史\n'
        '13. 军团功勋系统\n\n'
        '回复数字使用服务\n'
        '回复#返回当前主菜单\n'
        '回复88关闭聊天模式\n'
        '即将进入Alyx聊天模式❤️'
    )


def arsenal_menu_reply() -> str:
    return (
        '【铁血军火库】Alyx 已把货架擦亮啦喵。\n'
        '1. 查看商品\n'
        '2. 我的订单\n'
        '3. 订单帮助\n'
        '0. 返回主菜单\n\n'
        f'抵扣规则：每{arsenal_orders.MERIT_PER_CNY}功勋可抵扣1元\n'
        f'抵扣上限{_format_money(arsenal_orders.MAX_DISCOUNT_CNY)}元，本单最多用到这里喵。'
    )


def _group_safety_reply() -> str:
    return '铁血军火库涉及付款和账号信息，为保护安全，只支持私聊 Alyx 办理喵。\n请私聊发送任意消息打开军团助手主菜单。'


def _is_group_safety_command(text: str) -> bool:
    if text in {'功勋充值', '充值功勋', '我的订单', '查看我的订单'}:
        return True
    if text in {'我已付款', '付款', '取消订单', '查看订单', '军火库订单'}:
        return True
    return bool(re.match(r'^(确认收款|开始处理|完成订单|驳回付款|清除凭据)\s+\S+', text))


def _help_reply() -> str:
    return (
        '【铁血军火库帮助】\n'
        '1. 私聊发送“军火库”，Alyx 会打开商品货架喵。\n'
        '2. 按数字选择商品和功勋抵扣方式。\n'
        '3. 付款后回复“我已付款”，再按提示提交登录账号和登录密码；服务器默认 ASIA，需要时可切换。\n'
        '4. 付款会等待 master 核验；订单完成/取消后会清除账号凭据。'
    )


def _shop_front_title(entry: dict[str, Any], product: dict[str, Any] | None = None) -> str:
    explicit = str(entry.get('title') or '').strip()
    if explicit:
        return explicit
    if product:
        return str(product.get('name') or '').strip()
    return str(entry.get('series_key') or '').strip() or '商品'


def _format_money(value: Any) -> str:
    try:
        num = float(value or 0)
    except Exception:
        num = 0.0
    if num.is_integer():
        return str(int(num))
    return f'{num:.2f}'.rstrip('0').rstrip('.')


def _format_minutes(value: Any) -> str:
    try:
        minutes = max(1, int(round(float(value or 0))))
    except Exception:
        minutes = arsenal_orders.RECHARGE_MINUTES_PER_ORDER
    if minutes < 60:
        return f'约{minutes}分钟'
    hours = minutes // 60
    rest = minutes % 60
    if rest == 0:
        return f'约{hours}小时'
    return f'约{hours}小时{rest}分钟'


def _format_contents(value: Any) -> str:
    return '；'.join(_content_items(value))


def _format_offer_meta(product: dict[str, Any]) -> str:
    parts: list[str] = []
    remaining = product.get('purchase_limit_remaining')
    try:
        remaining_count = int(remaining)
    except (TypeError, ValueError):
        remaining_count = -1
    if remaining_count >= 0:
        parts.append(f'可购：剩余{remaining_count}')
    return '；'.join(parts)


def _product_for_user(user_id: str, product: dict[str, Any]) -> dict[str, Any]:
    row = dict(product)
    remaining = arsenal_orders.user_product_purchase_remaining(user_id, row)
    if remaining is not None:
        row['purchase_limit_remaining'] = remaining
    return row


def _product_remaining_count(product: dict[str, Any]) -> int | None:
    if 'purchase_limit_remaining' not in product:
        return None
    try:
        return max(0, int(product.get('purchase_limit_remaining')))
    except (TypeError, ValueError):
        return None


def _content_items(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value or '').strip()
    return [text] if text else []


def _normalize_product_text(value: Any) -> str:
    text = str(value or '').casefold()
    for token in (' ', '\t', '\n', '\r', '｜', '|', '（', '）', '(', ')', '，', ',', '；', ';', '坦克', '集装箱'):
        text = text.replace(token, '')
    return text


def _content_already_in_title(name: str, item: str) -> bool:
    title = _normalize_product_text(name)
    content = _normalize_product_text(item)
    return bool(title and content and (title in content or content in title))


def _product_title(product: dict[str, Any]) -> str:
    name = str(product.get('name') or '').strip()
    details = [item for item in _content_items(product.get('contents')) if not _content_already_in_title(name, item)]
    if not details:
        return name
    return f"{name}（{_format_contents(details)}）"


def _product_menu(category: str, user_id: str = '') -> str:
    rows = arsenal_catalog.list_products(category)
    label = arsenal_catalog.category_label(category)
    title = f'【{label}】' if category == 'gold' else f'【{label}商品】'
    if not rows:
        return f'{title}\n当前没有可售商品。\n0. 返回'
    lines = [title]
    current_group = ''
    for idx, product in enumerate((_product_for_user(user_id, row) for row in rows), start=1):
        if category == 'gold':
            group = arsenal_catalog.gold_product_group(product)
            if group != current_group:
                current_group = group
                if len(lines) > 1 and lines[-1] != '':
                    lines.append('')
                lines.append(f'【{arsenal_catalog.gold_product_group_label(group)}】')
        price = '待定' if product.get('display_price_pending') else f"¥{_format_money(product.get('base_price_cny'))}"
        lines.append(f"{idx}. {_product_title(product)}｜{price}")
        lines.append('')
    if category == 'gold':
        if lines[-1] != '':
            lines.append('')
        lines.append('提示：金币/金券首次购买可能触发游戏内双倍活动，具体以游戏内结算为准。')
    elif lines[-1] == '':
        lines.pop()
    lines.append('0. 返回')
    lines.append('')
    lines.append('回复数字选择商品。')
    return '\n'.join(lines)


def _product_price_label(product: dict[str, Any]) -> str:
    if product.get('display_price_pending'):
        return '待定'
    return f"¥{_format_money(product.get('base_price_cny'))}"


def _shop_front_product_section(product: dict[str, Any]) -> str:
    category = str(product.get('category') or '').strip()
    sku = str(product.get('sku') or '').strip()
    if category == 'tank' or (category == 'container' and 'bundle_' not in sku):
        return 'tank_container'
    if category == 'gold':
        return 'gold_other'
    return 'pass_bundle'


def _shop_front_entry_section(entry: dict[str, Any], product: dict[str, Any] | None) -> str:
    entry_type = str(entry.get('type') or '').strip()
    if entry_type == 'product' and product:
        return _shop_front_product_section(product)
    if entry_type == 'series':
        if str(entry.get('series_key') or '').strip() == 'fortune_machine':
            return 'pass_bundle'
        return 'tank_container'
    return 'gold_other'


def _shop_front_price_sort(product: dict[str, Any] | None) -> float:
    if not product or product.get('display_price_pending'):
        return float('inf')
    try:
        return float(product.get('base_price_cny') or 0)
    except Exception:
        return float('inf')


def _shop_front_family_sort(entry: dict[str, Any], product: dict[str, Any] | None) -> tuple[int, float, int]:
    slot = int(entry.get('slot') or 0)
    entry_type = str(entry.get('type') or '').strip()
    if entry_type != 'product':
        return (2, float(slot), slot)
    sku = str(entry.get('sku') or product.get('sku') if product else '').strip()
    if 'pass_' in sku:
        return (0, 0.0, slot)
    return (1, float(slot), slot)


def _shop_front_menu(user_id: str = '') -> str:
    lines = ['【铁血军火库｜精选商品】']
    grouped: dict[str, list[tuple[dict[str, Any], dict[str, Any] | None]]] = {
        'pass_bundle': [],
        'tank_container': [],
        'gold_other': [],
    }
    for entry in arsenal_catalog.shop_front_entries():
        entry_type = str(entry.get('type') or '').strip()
        product: dict[str, Any] | None = None
        if entry_type == 'product':
            product = arsenal_catalog.get_product(str(entry.get('sku') or ''))
            if not product or not arsenal_catalog.product_is_available(product):
                continue
            product = _product_for_user(user_id, product)
        grouped[_shop_front_entry_section(entry, product)].append((entry, product))
    section_titles = (
        ('pass_bundle', '--战令/礼包--'),
        ('tank_container', '--坦克/集装箱--'),
        ('gold_other', '--金币/其他--'),
    )
    for section_key, section_title in section_titles:
        rows = grouped[section_key]
        if not rows:
            continue
        rows.sort(key=lambda item: _shop_front_family_sort(item[0], item[1]))
        if lines[-1] != '':
            lines.append('')
        lines.append(section_title)
        for entry, product in rows:
            slot = int(entry.get('slot') or 0)
            entry_type = str(entry.get('type') or '').strip()
            if entry_type == 'product' and product:
                title = _shop_front_title(entry, product)
                lines.append(f"{slot}. 【{title}】{_product_price_label(product)}")
                if bool(entry.get('show_contents')):
                    contents = _format_contents([item for item in _content_items(product.get('contents')) if not _content_already_in_title(title, item)])
                    if contents:
                        lines.append(contents)
                meta = _format_offer_meta(product)
                if meta:
                    lines.append(meta)
                lines.append('')
                continue
            title = _shop_front_title(entry, product)
            lines.append(f'{slot}. 【{title}】')
            lines.append('')
    if lines[-1] == '':
        lines.pop()
    lines.append('0. 返回')
    lines.append('')
    lines.append('回复数字选择商品。')
    lines.append(f'商品收录标准：{arsenal_catalog.shop_front_collection_standard()}')
    return '\n'.join(lines)


def _shop_series_menu(series_key: str, user_id: str = '') -> str:
    entry = next((item for item in arsenal_catalog.shop_front_entries() if str(item.get('series_key') or '') == series_key), None)
    if str((entry or {}).get('type') or '') == 'category_series' and str((entry or {}).get('category') or '') == 'gold':
        return _product_menu('gold', user_id)
    title = _shop_front_title(entry or {})
    rows = [_product_for_user(user_id, product) for product in arsenal_catalog.shop_front_series_products(series_key)]
    if not rows:
        return f'【{title}】\n当前没有可售商品。\n0. 返回'
    lines = [f'【{title}】']
    for idx, product in enumerate(rows, start=1):
        lines.append(f'{idx}. {_product_title(product)}｜{_product_price_label(product)}')
        meta = _format_offer_meta(product)
        if meta:
            lines.append(meta)
        lines.append('')
    if lines[-1] == '':
        lines.pop()
    lines.append('0. 返回')
    lines.append('')
    lines.append('回复数字选择商品。')
    return '\n'.join(lines)


def _shop_front_series_reply(user_id: str, series_key: str, action: str) -> dict[str, Any]:
    _set_session(user_id, 'shop_front_series', series_key=series_key)
    return {'handled': True, 'reply': _shop_series_menu(series_key, user_id), 'action': action}


def _product_image_media_lines(product: dict[str, Any]) -> list[str]:
    raw = product.get('image_paths') if isinstance(product.get('image_paths'), list) else []
    lines = []
    for item in raw:
        image_path = str(item or '').strip()
        if image_path:
            lines.append(f'MEDIA:{image_path}')
    return lines


def _with_product_media(text: str, product: dict[str, Any]) -> str:
    media_lines = _product_image_media_lines(product)
    if not media_lines:
        return text
    return text.rstrip() + '\n' + '\n'.join(media_lines)


def _select_product_reply(
    user_id: str,
    product: dict[str, Any],
    *,
    origin: str = '',
    series_key: str = '',
) -> dict[str, Any]:
    product = _product_for_user(user_id, product)
    if _product_remaining_count(product) == 0:
        reply = f"{product.get('name')} 你当前可购买数量已经是 0 喵。\n这件商品暂时不能继续下单啦。\n回复 0 返回。"
        return {'handled': True, 'reply': _with_product_media(reply, product), 'action': 'arsenal_product_purchase_limit_reached'}
    if product.get('display_price_pending'):
        reply = f"{product.get('name')} 当前报价待定，暂不开放自助下单。\n回复 0 返回。"
        return {'handled': True, 'reply': _with_product_media(reply, product), 'action': 'arsenal_product_price_pending'}
    if product.get('order_enabled') is False:
        reply = f"{product.get('name')} 当前价格：¥{_format_money(product.get('base_price_cny'))}，暂不开放自助下单。\n回复 0 返回。"
        return {'handled': True, 'reply': _with_product_media(reply, product), 'action': 'arsenal_product_order_disabled'}
    payload = {'category': str(product.get('category') or ''), 'sku': str(product.get('sku') or '')}
    if origin:
        payload['origin'] = origin
    if series_key:
        payload['series_key'] = series_key
    _set_session(user_id, 'discount', **payload)
    return {'handled': True, 'reply': _with_product_media(_discount_menu(user_id, product), product), 'action': 'arsenal_discount'}


def _merit_recharge_menu() -> str:
    lines = ['【功勋充值】Alyx 可以帮你把功勋补满喵。', f'汇率：1元 = {arsenal_orders.MERIT_RECHARGE_PER_CNY}功勋']
    for idx, amount in enumerate(MERIT_RECHARGE_CNY_OPTIONS, start=1):
        lines.append(f'{idx}. {amount}元（{amount * arsenal_orders.MERIT_RECHARGE_PER_CNY}功勋）')
    lines.append('6. 自定义充值')
    lines.append('0. 返回')
    lines.append('')
    lines.append('回复数字选择充值档位。')
    return '\n'.join(lines)


def _merit_recharge_payment_reply(order: dict[str, Any]) -> str:
    qr = arsenal_catalog.payment_qr()
    msg = (
        f"订单已创建：{order.get('order_id')}，Alyx 先帮你收好喵。\n"
        f"应付：¥{_format_money(order.get('payable_cny'))}\n"
        f"充值到账：{int(order.get('merit_credit') or 0)}功勋\n"
        '请扫码付款：\n'
        f"{str(qr.get('display_text') or '').strip()}\n\n"
        '付款后告诉 Alyx：\n'
        '1. 我已付款\n'
        '2. 取消订单\n\n'
        '付款核验后会入账喵。'
    )
    image_paths = qr.get('image_paths') if isinstance(qr.get('image_paths'), list) else []
    for image in image_paths:
        image_path = str(image or '').strip()
        if image_path:
            msg += f'\nMEDIA:{image_path}'
    return msg


def _create_merit_recharge_order(user_id: str, ctx: dict[str, Any], amount_cny: int) -> dict[str, Any]:
    return arsenal_orders.create_merit_recharge_order(user_id, _display_name(ctx, user_id), amount_cny)


def _session(user_id: str) -> dict[str, Any] | None:
    return arsenal_orders.get_session(user_id)


def _set_session(user_id: str, step: str, **values: Any) -> None:
    payload = {'step': step, **values}
    arsenal_orders.set_session(user_id, payload)


def _clear_session(user_id: str) -> None:
    arsenal_orders.set_session(user_id, None)


class _GiftCodeLock:
    def __enter__(self):
        asset_service.STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._fh = LEGION_GIFT_CODE_LOCK_PATH.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


def _default_gift_code_state() -> dict[str, Any]:
    return {
        'version': 1,
        'codes': {code: dict(config) for code, config in LEGION_GIFT_CODES.items()},
        'redemptions': {},
    }


def _load_gift_code_state_unlocked() -> dict[str, Any]:
    data = _default_gift_code_state()
    if LEGION_GIFT_CODE_PATH.exists():
        try:
            raw = json.loads(LEGION_GIFT_CODE_PATH.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                data.update(raw)
        except Exception:
            pass
    codes = data.get('codes') if isinstance(data.get('codes'), dict) else {}
    for code, config in LEGION_GIFT_CODES.items():
        codes.setdefault(code, dict(config))
    data['codes'] = codes
    if not isinstance(data.get('redemptions'), dict):
        data['redemptions'] = {}
    return data


def _save_gift_code_state_unlocked(data: dict[str, Any]) -> None:
    asset_service.STATE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=LEGION_GIFT_CODE_PATH.stem + '.', suffix='.tmp', dir=str(asset_service.STATE_DIR))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp, LEGION_GIFT_CODE_PATH)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def _normalize_gift_code(text: str) -> str:
    code = re.sub(r'\s+', '', str(text or '').strip()).strip('【】[]()（）')
    return code.upper()


def _gift_code_entry_reply() -> str:
    return '请发送军团礼品码喵。\n回复 0 返回主菜单'


def _redeem_gift_code(user_id: str, raw_code: str) -> dict[str, Any]:
    code = _normalize_gift_code(raw_code)
    if not code:
        return {'handled': True, 'reply': _gift_code_entry_reply(), 'action': 'legion_gift_code_prompt'}
    with _GiftCodeLock():
        data = _load_gift_code_state_unlocked()
        config = data['codes'].get(code)
        if not isinstance(config, dict) or not bool(config.get('enabled', True)):
            return {'handled': True, 'reply': '这个军团礼品码不存在或已失效喵。', 'action': 'legion_gift_code_invalid'}
        redeemed = data['redemptions'].setdefault(code, {})
        if isinstance(redeemed, dict) and str(user_id) in redeemed:
            return {'handled': True, 'reply': '你已经兑换过这个军团礼品码啦，每个用户只能使用一次喵。', 'action': 'legion_gift_code_already_redeemed'}
        amount = int(config.get('amount') or 0)
        try:
            wallet, tx = fund_grant_user(user_id, amount, f'军团礼品码兑换：{code}', user_id, tx_type='legion_gift_code')
        except (EconomyError, ValueError):
            return {'handled': True, 'reply': '礼品码兑换暂时失败喵，请稍后再试。', 'action': 'legion_gift_code_failed'}
        redeemed[str(user_id)] = {
            'redeemed_at': beijing_iso(),
            'amount': amount,
            'tx_id': str(tx.get('tx_id') or ''),
        }
        data['redemptions'][code] = redeemed
        _save_gift_code_state_unlocked(data)
    return {
        'handled': True,
        'reply': f'兑换成功：{code} 已到账 {amount} 功勋。\n当前可用功勋：{int(wallet.get("available", 0) or 0)}',
        'action': 'legion_gift_code_redeemed',
    }


def _wotb_bind_entry(ctx: dict[str, Any]) -> dict[str, Any]:
    from qq_agent_service.skills import wotb_stats

    result = wotb_stats.try_handle('绑定WOTB账号', ctx)
    if isinstance(result, dict):
        return result
    if isinstance(result, str) and result.strip():
        return {'handled': True, 'reply': result, 'action': 'main_menu_wotb_bind'}
    return {'handled': True, 'reply': '请发送：绑定WOTB账号 <游戏昵称>', 'action': 'main_menu_wotb_bind'}


def _basic_help_entry(ctx: dict[str, Any]) -> dict[str, Any]:
    result = help_command.try_handle('help', ctx)
    if isinstance(result, dict) and result.get('handled'):
        return {**result, 'action': 'main_menu_basic_help'}
    return {'handled': True, 'reply': help_command.BRIEF_HELP, 'action': 'main_menu_basic_help'}


def is_passthrough_chat(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    session = _session(uid)
    return bool(session and str(session.get('step') or '') == 'qqma_chat')


def activate_private_main_menu_chat(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    _set_session(uid, 'qqma_chat', auto_entered=True)
    return True


def _close_qqma_chat(user_id: str) -> dict[str, Any]:
    _clear_session(user_id)
    return {
        'handled': True,
        'reply': '已关闭 Alyx 对话模式。\n发送 1 可重新进入，发送 # 可返回主菜单。',
        'action': 'main_menu_qqma_closed',
    }


def _main_menu_response(user_id: str) -> dict[str, Any]:
    activate_private_main_menu_chat(user_id)
    return {
        'handled': True,
        'reply': private_main_menu_reply(),
        'action': 'arsenal_main_menu',
        'proactive_qqma_after_menu': True,
    }


def _has_wotb_binding(ctx: dict[str, Any], user_id: str) -> bool:
    return bool(wotb_binding.has_user_binding(ctx, user_id))


def _has_merit_account(user_id: str) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    try:
        with asset_service.AssetLock():
            data = asset_service.load_unlocked()
            users = data.get('users') if isinstance(data.get('users'), dict) else {}
            row = users.get(uid)
            return isinstance(row, dict) and isinstance(row.get('wallet'), dict)
    except Exception:
        return False


def _document_title(path: Path) -> str:
    title = path.stem.replace('_', ' ').strip()
    title = re.sub(r'\s+', ' ', title)
    return title


def _creed_order_value(path: Path) -> tuple[int, str]:
    title = path.stem
    for key in sorted(CREED_ORDER, key=len, reverse=True):
        if f'_{key}_' in title or title.endswith(f'_{key}') or f'信条_{key}' in title:
            return CREED_ORDER[key], title
    return 99, title


def _is_creed_overview(path: Path) -> bool:
    title = path.stem
    return title.endswith('_总览') or '信条_总览' in title


def _creed_documents() -> list[Path]:
    if not CREED_DIR.exists():
        return []
    return sorted((p for p in CREED_DIR.glob('*.md') if p.is_file() and not _is_creed_overview(p)), key=_creed_order_value)


def _creed_menu_reply() -> str:
    docs = _creed_documents()
    if not docs:
        return '军团信条目录暂时没有可用文件喵。'
    lines = ['【军团信条目录】']
    for idx, path in enumerate(docs, start=1):
        lines.append(f'{idx}. {_document_title(path)}')
    lines.append('0. 返回主菜单')
    lines.append('')
    lines.append('回复数字获取对应文件。')
    return '\n'.join(lines)


def _latest_chronicle_document() -> Path | None:
    if not CHRONICLE_DIR.exists():
        return None
    docs = [p for p in CHRONICLE_DIR.glob('*.md') if p.is_file()]
    if not docs:
        return None
    return max(docs, key=lambda p: (max([int(y) for y in re.findall(r'20\d{2}', p.stem)] or [0]), p.name))


def _merit_qa_menu_reply() -> str:
    return '【军团功勋说明】\n1. 功勋是什么\n2. 功勋有什么用\n3. 如何获取功勋\n0. 返回主菜单'


def _merit_qa_detail(text: str) -> str:
    if text == '1':
        return '【功勋是什么】\n功勋是军团内部贡献积分，用来记录成员参与签到、活动、周任务、管理协作等行为获得的贡献。'
    if text == '2':
        return (
            '【功勋有什么用】\n'
            '1. 军团服务：Alyx/QQMA 对话、WOTB 战绩查询等\n'
            '2. 铁血军火库抵扣\n'
            '3. 猫猫士多店/道具消耗\n'
            '4. 军团活动参与与后续奖励兑换'
        )
    if text == '3':
        return (
            '【如何获取功勋】\n'
            '1. 每日签到\n'
            '2. 军团活动\n'
            '3. 周任务贡献奖励\n'
            '4. 干部每周奖励\n'
            '5. 军团小游戏（如铁血农场农场币提现）\n'
            '6. 管理发放\n'
            '7. 特殊任务奖励'
        )
    return ''


def _send_private_document(user_id: str, path: Path, *, dry_run: bool, source: str) -> dict[str, Any]:
    if dry_run:
        return {'success': True, 'dry_run': True, 'file_path': str(path), 'file_name': path.name}
    outbound_path = path
    outbound_name = path.name
    if path.suffix.lower() == '.md':
        outbound_name = f'{path.stem}.txt'
        PRIVATE_DOCUMENT_DIR.mkdir(parents=True, exist_ok=True)
        outbound_path = PRIVATE_DOCUMENT_DIR / outbound_name
        outbound_path.write_text(path.read_text(encoding='utf-8'), encoding='utf-8')
    return send_private_file(user_id, outbound_path, name=outbound_name, source=source, context={'file_path': str(path), 'title': _document_title(path), 'source_file_name': path.name})


def _file_reply(user_id: str, path: Path | None, ctx: dict[str, Any], *, source: str) -> dict[str, Any]:
    if not path or not path.exists() or not path.is_file():
        return {'handled': True, 'reply': '没有找到对应文件喵。', 'action': f'{source}_missing'}
    sent = _send_private_document(user_id, path, dry_run=bool(ctx.get('dry_run')), source=source)
    status = '已发送' if bool(sent.get('success')) else '发送失败'
    return {'handled': True, 'reply': f'{status}：{_document_title(path)}', 'action': source, 'file_sent': sent, 'file_path': str(path)}


def _enter_qqma_chat(ctx: dict[str, Any], user_id: str) -> dict[str, Any]:
    if not _has_wotb_binding(ctx, user_id):
        return {
            'handled': True,
            'reply': '进入 Alyx 对话/养成前需要先绑定 WOTB 账号喵。\n请发送：绑定WOTB账号 <游戏昵称>',
            'action': 'main_menu_qqma_wotb_required',
        }
    if not _has_merit_account(user_id):
        return {
            'handled': True,
            'reply': '进入 Alyx 对话/养成前需要先有功勋账户喵。\n发送“签到/鹿/🦌”可获得今日功勋并创建账户。',
            'action': 'main_menu_qqma_merit_required',
        }
    _set_session(user_id, 'qqma_chat')
    return {'handled': True, 'reply': '已进入 Alyx 对话模式。\n可发送 我的好感度 查看关系进度。\n【回复 # 返回主菜单｜回复 88 关闭聊天模式】', 'action': 'main_menu_qqma'}


def _cat_store_reply(ctx: dict[str, Any], user_id: str) -> dict[str, Any]:
    routed = merit_system.try_handle('猫猫士多店', {**ctx, 'user_id': user_id})
    if isinstance(routed, dict) and routed.get('handled') and str(routed.get('reply') or '').strip():
        return {'handled': True, 'reply': str(routed.get('reply') or ''), 'action': 'main_menu_cat_store'}
    return {'handled': True, 'reply': '猫猫士多店暂时不可用喵。', 'action': 'main_menu_cat_store_unavailable'}


def _handle_private_main_menu_digit(text: str, ctx: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    if text == '1':
        return _enter_qqma_chat(ctx, user_id)
    if text == '2':
        return _wotb_bind_entry(ctx)
    if text == '3':
        return {'handled': True, 'reply': 'WOTB 查询请直接发送：战绩 <游戏昵称>，或发送“绑定WOTB账号 <游戏昵称>”。', 'action': 'main_menu_wotb'}
    if text == '4':
        _set_session(user_id, 'legion_gift_code')
        return {'handled': True, 'reply': _gift_code_entry_reply(), 'action': 'legion_gift_code_prompt'}
    if text == '5':
        return _cat_store_reply(ctx, user_id)
    if text == '6':
        _set_session(user_id, 'arsenal_menu')
        return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_menu'}
    if text == '7':
        return _basic_help_entry(ctx)
    if text == '8':
        return {'handled': True, 'reply': '铁血农场请发送“农场”或“农场帮助”。', 'action': 'main_menu_farm'}
    if text == '9':
        return {'handled': True, 'reply': '牛牛决斗请发送“牛牛帮助”。', 'action': 'main_menu_niuniu'}
    if text == '10':
        return {'handled': True, 'reply': '末日生存请发送“末日帮助”。', 'action': 'main_menu_zombie'}
    if text == '11':
        _set_session(user_id, 'creed_menu')
        return {'handled': True, 'reply': _creed_menu_reply(), 'action': 'main_menu_creed'}
    if text == '12':
        return _file_reply(user_id, _latest_chronicle_document(), ctx, source='main_menu_chronicle_file')
    if text == '13':
        _set_session(user_id, 'merit_qa_menu')
        return {'handled': True, 'reply': _merit_qa_menu_reply(), 'action': 'main_menu_merit'}
    return None


def _is_private_local_command(text: str) -> bool:
    if text == PRIVATE_QQMA_CHAT_CLOSE_COMMAND:
        return True
    if text in {
        '功勋充值',
        '充值功勋',
        '限时礼包',
        '当红爆款',
        '查看商品',
        '军火库商品',
        '我的订单',
        '查看我的订单',
        '订单帮助',
        '军火库帮助',
        '铁血军火库',
        '军火库',
        '代充',
        '充值',
        '基础指令',
        '指令',
        '功能',
        '帮助',
        'help',
        '末日',
        '末日生存',
    }:
        return True
    return text.startswith('兑换军团礼品码')


def _display_name(ctx: dict[str, Any], user_id: str) -> str:
    return str(ctx.get('display_name') or ctx.get('sender_card') or ctx.get('nickname') or user_id)[:80]


def _selected_product(session: dict[str, Any]) -> dict[str, Any] | None:
    return arsenal_catalog.get_product(str(session.get('sku') or ''))


def _discount_menu(user_id: str, product: dict[str, Any]) -> str:
    wallet = arsenal_orders.get_wallet(user_id)
    available = int(wallet.get('available') or 0)
    meta = _format_offer_meta(product)
    meta_line = f'{meta}\n' if meta else ''
    choices = [
        '1. 使用最多功勋抵扣并下单',
        '2. 不使用功勋下单',
        '3. 自定义功勋抵扣',
    ]
    if arsenal_orders.first_order_discount_available(user_id):
        choices.append('4. 首单九折购买')
    choices.append('0. 返回')
    return (
        f"Alyx 已选中：{product.get('name')} 喵。\n"
        f"原价：¥{_format_money(product.get('base_price_cny'))}\n"
        f"{meta_line}"
        f"当前可用功勋：{available}\n\n"
        '请选择下单方式：\n'
        + '\n'.join(choices)
    )


def _custom_discount_prompt() -> str:
    return f'想抵扣多少功勋呢？最多 {arsenal_orders.MAX_DISCOUNT_MERIT} 功勋喵。\n回复 0 返回。'


def _payment_reply(order: dict[str, Any]) -> str:
    qr = arsenal_catalog.payment_qr()
    if bool(order.get('first_order_discount')) or str(order.get('pricing_strategy') or '') == arsenal_orders.FIRST_ORDER_DISCOUNT_STRATEGY:
        discount_line = f"首单九折：-¥{_format_money(order.get('discount_cny'))}"
    else:
        discount_line = f"功勋抵扣：{int(order.get('merit_used') or 0)}功勋 / ¥{_format_money(order.get('discount_cny'))}"
    msg = (
        f"订单已创建：{order.get('order_id')}，Alyx 先帮你收好喵。\n"
        f"应付：¥{_format_money(order.get('payable_cny'))}\n"
        f"{discount_line}\n"
        '请扫码付款：\n'
        f"{str(qr.get('display_text') or '').strip()}\n"
        '付款备注请填写登录账号，方便 Alyx 核验喵。\n\n'
        '付款后告诉 Alyx：\n'
        '1. 我已付款\n'
        '2. 取消订单'
    )
    image_paths = qr.get('image_paths') if isinstance(qr.get('image_paths'), list) else []
    for image in image_paths:
        image_path = str(image or '').strip()
        if image_path:
            msg += f'\nMEDIA:{image_path}'
    return msg


def _order_create_error_reply(exc: Exception) -> str:
    if str(exc) == 'product purchase limit reached':
        return '你当前可购买数量已经是 0 喵，这件商品不能继续下单啦。\n回复 0 返回。'
    return f'下单失败：{exc}'


def _recharge_queue_notice(order: dict[str, Any]) -> str:
    queue = arsenal_orders.recharge_queue_estimate(order)
    return (
        f"当前排队用户：{int(queue.get('queue_user_count') or 0)}人\n"
        f"预计用时：{_format_minutes(queue.get('estimated_minutes'))}，Alyx 会盯着进度喵。"
    )


def _order_line(order: dict[str, Any]) -> str:
    return f"{order.get('order_id')}｜{order.get('item_name')}｜{order.get('status')}｜应付¥{_format_money(order.get('payable_cny'))}"


def _my_orders(user_id: str) -> str:
    rows = arsenal_orders.list_orders(user_id=user_id, limit=8)
    if not rows:
        return '暂无铁血军火库订单喵。'
    return '最近订单：\n' + '\n'.join(_order_line(row) for row in rows)


def _master_action_hint(order: dict[str, Any]) -> str:
    order_id = str(order.get('order_id') or '').strip()
    if not order_id:
        return ''
    status = str(order.get('status') or '').strip()
    if status in {'pending_pay', 'paid_declared', 'credentials_submitted'}:
        return (
            'master可用指令：\n'
            f'确认收款 {order_id}\n'
            f'开始处理 {order_id}\n'
            f'完成订单 {order_id}'
        )
    if status in {'paid_confirmed', 'processing'}:
        return (
            'master可用指令：\n'
            f'开始处理 {order_id}\n'
            f'完成订单 {order_id}'
        )
    return ''


def _order_detail(order: dict[str, Any], *, include_secret: bool = False, include_master_actions: bool = False) -> str:
    acct = order.get('wotb_account') if isinstance(order.get('wotb_account'), dict) else {}
    pw = acct.get('account_passwords') if isinstance(acct.get('account_passwords'), dict) else {}
    lines = [
        f"订单：{order.get('order_id')}",
        f"用户：{order.get('user_id')} / {order.get('user_display')}",
        f"商品：{order.get('item_name')}",
        f"原价：¥{_format_money(order.get('price_cny'))}",
        f"功勋抵扣：{int(order.get('merit_used') or 0)}功勋 / ¥{_format_money(order.get('discount_cny'))}",
        f"实付：¥{_format_money(order.get('payable_cny'))}",
        f"状态：{order.get('status')}",
    ]
    if acct:
        lines.extend([
            f"服务器：{str(acct.get('server') or '').upper()}",
            f"登录账号：{acct.get('login_account') or pw.get('login_account') or ''}",
        ])
        if include_secret and str(pw.get('password_ciphertext') or '').strip():
            lines.append(f"登录密码：{arsenal_orders.decrypted_password(order)}")
        elif pw:
            lines.append(f"登录密码：{pw.get('password_hint') or '已加密保存'}")
    if str(order.get('order_type') or '') == 'merit_recharge':
        lines.append(f"充值功勋：{int(order.get('merit_credit') or 0)}")
        lines.append(f"入账状态：{'已入账' if bool(order.get('merit_credit_granted')) else '待入账'}")
    note = str(order.get('master_note') or '').strip()
    if note:
        lines.append(f'备注：{note}')
    if include_master_actions:
        lines.append(arsenal_giftcard_market.render_order_hint(order))
        hint = _master_action_hint(order)
        if hint:
            lines.append(hint)
    return '\n'.join(lines)


def _notify_master(order: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
    text = '【铁血军火库待处理订单】\n' + _order_detail(order, include_secret=True, include_master_actions=True) + '\n\n状态：等待核验付款'
    masters = role_members('system_master') or ['534612161']
    sent: list[dict[str, Any]] = []
    for uid in masters:
        if dry_run:
            sent.append({'success': True, 'dry_run': True, 'user_id': uid})
            continue
        sent.append(send_private_reply(uid, text, source='ironblood_arsenal_master_notice', context={'order_id': order.get('order_id')}))
    return {'sent': sent, 'target_count': len(masters)}


def _notify_user(user_id: str, text: str, *, dry_run: bool = False) -> dict[str, Any]:
    if dry_run:
        return {'success': True, 'dry_run': True}
    return send_private_reply(user_id, text, source='ironblood_arsenal_user_notice')


def _auto_payment_confirm_window_open() -> bool:
    hour = int(beijing_now().hour)
    return AUTO_PAYMENT_CONFIRM_START_HOUR <= hour < AUTO_PAYMENT_CONFIRM_END_HOUR


def _dispatch_confirmed_recharge_order(
    order_id: str,
    operator_user_id: str,
    *,
    skip_final_authorization_click: bool = False,
    dry_run: bool = False,
    include_runtime_notice: bool = True,
) -> str:
    dispatch = arsenal_orders.create_qqma_recharge_dispatch(
        order_id,
        operator_user_id,
        skip_final_authorization_click=skip_final_authorization_click,
    )
    if dry_run:
        if not include_runtime_notice:
            return ''
        return f"\n\nQQMA派发JSON已生成：{dispatch.get('task_id')}\nQQMA主体执行会话未提交：dry_run"
    runner = qqma_recharge_runner.start_login_runner(dispatch, operator_user_id=operator_user_id)
    submit = qqma_recharge_dispatcher.submit_recharge_dispatch(dispatch, operator_user_id=operator_user_id, runner_info=runner)
    if not include_runtime_notice:
        return ''
    runner_text = f"\nrunner工具宿主已启动：pid={runner.get('pid')}" if runner.get('started') else f"\nrunner工具宿主未启动：{runner.get('reason')}"
    if submit.get('submitted'):
        return f"\n\nQQMA派发JSON已生成：{dispatch.get('task_id')}\nQQMA主体执行会话已提交：{submit.get('session_key')}{runner_text}"
    return f"\n\nQQMA派发JSON已生成：{dispatch.get('task_id')}\nQQMA主体执行会话未提交：{submit.get('reason')}{runner_text}"


def _auto_confirm_and_dispatch_if_allowed(order: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any] | None:
    if str(order.get('order_type') or '') == 'merit_recharge':
        return None
    if not _auto_payment_confirm_window_open():
        return None
    order_id = str(order.get('order_id') or '')
    confirmed = arsenal_orders.confirm_payment(order_id, AUTO_PAYMENT_CONFIRM_OPERATOR, '北京时间 06:00-14:00 自动确认收款')
    dispatch_text = _dispatch_confirmed_recharge_order(
        order_id,
        AUTO_PAYMENT_CONFIRM_OPERATOR,
        skip_final_authorization_click=False,
        dry_run=dry_run,
        include_runtime_notice=False,
    )
    return {'order': confirmed, 'dispatch_text': dispatch_text}


def _server_from_digit(text: str) -> str:
    return {'1': 'asia', '2': 'eu', '3': 'na'}.get(str(text).strip(), '')


def _server_menu_reply() -> str:
    return '请选择服务器：\n1. ASIA\n2. EU\n3. NA\n0. 返回'


def _credential_prompt(*, server: str = 'asia') -> str:
    return (
        'Alyx 需要登录信息才能继续代充喵。\n'
        '请按两行发送登录账号和登录密码：\n'
        '第一行：登录账号\n'
        '第二行：登录密码\n\n'
        f'服务器默认：{str(server or "asia").upper()}\n'
        '如需切换服务器，回复 3 或“切换服务器”。\n'
        '密码会加密保存，订单完成/取消后会自动清除。'
    )


def _wants_server_switch(text: str) -> bool:
    normalized = str(text or '').strip().casefold()
    return normalized in {'3', '切换服务器', '更换服务器', '修改服务器', '选择服务器', '服务器', 'server'}


def _parse_login_credentials(text: str) -> tuple[str, str] | None:
    lines = [line.strip() for line in str(text or '').splitlines() if line.strip()]
    if len(lines) != 2:
        return None
    return lines[0], lines[1]


def _handle_back(user_id: str, session: dict[str, Any]) -> dict[str, Any]:
    step = str(session.get('step') or '')
    if step == 'arsenal_menu':
        _clear_session(user_id)
        return _main_menu_response(user_id)
    if step == 'shop_front':
        _set_session(user_id, 'arsenal_menu')
        return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_menu'}
    if step == 'shop_front_series':
        _set_session(user_id, 'shop_front')
        return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_shop_front'}
    if step == 'product':
        _set_session(user_id, 'shop_front')
        return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_shop_front'}
    if step == 'discount':
        if str(session.get('origin') or '') == 'shop_front_series':
            series_key = str(session.get('series_key') or '')
            _set_session(user_id, 'shop_front_series', series_key=series_key)
            return {'handled': True, 'reply': _shop_series_menu(series_key, user_id), 'action': 'arsenal_shop_series'}
        if str(session.get('origin') or '') == 'shop_front':
            _set_session(user_id, 'shop_front')
            return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_shop_front'}
        _set_session(user_id, 'shop_front')
        return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_shop_front'}
    if step == 'custom_discount':
        product = _selected_product(session)
        if not product:
            _clear_session(user_id)
            return {'handled': True, 'reply': '商品已下架，请重新进入军火库喵。', 'action': 'arsenal_product_missing'}
        category = str(product.get('category') or '')
        _set_session(user_id, 'discount', category=category, sku=str(product.get('sku') or ''))
        return {'handled': True, 'reply': _discount_menu(user_id, product), 'action': 'arsenal_discount'}
    if step == 'collect_server':
        order_id = str(session.get('order_id') or '')
        _set_session(user_id, 'collect_credentials', order_id=order_id)
        order = arsenal_orders.get_order(order_id) or {}
        acct = order.get('wotb_account') if isinstance(order.get('wotb_account'), dict) else {}
        return {'handled': True, 'reply': _credential_prompt(server=str(acct.get('server') or 'asia')), 'action': 'arsenal_collect_credentials'}
    if step in {'merit_recharge', 'custom_merit_recharge'}:
        _set_session(user_id, 'shop_front')
        return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_shop_front'}
    _clear_session(user_id)
    return _main_menu_response(user_id)


def _forward_private_normal_text_to_qqma(user_id: str) -> None:
    _set_session(user_id, 'qqma_chat')


def _handle_session(text: str, ctx: dict[str, Any], user_id: str, session: dict[str, Any], *, raw_text: str | None = None) -> dict[str, Any] | None:
    step = str(session.get('step') or '')
    if text == PRIVATE_QQMA_CHAT_CLOSE_COMMAND:
        return _close_qqma_chat(user_id)
    if text == '#':
        _clear_session(user_id)
        return _main_menu_response(user_id)
    if step == 'qqma_chat':
        if text in PRIVATE_MAIN_MENU_DIGITS:
            _clear_session(user_id)
            result = _handle_private_main_menu_digit(text, ctx, user_id)
            if result:
                result['action'] = f"{result.get('action', 'main_menu')}_from_qqma_chat"
                return result
        return None
    if step == 'creed_menu':
        docs = _creed_documents()
        if text == '0':
            _clear_session(user_id)
            return _main_menu_response(user_id)
        try:
            path = docs[int(text) - 1]
        except Exception:
            return {'handled': True, 'reply': _creed_menu_reply(), 'action': 'main_menu_creed'}
        return _file_reply(user_id, path, ctx, source='main_menu_creed_file')
    if step == 'merit_qa_menu':
        if text == '0':
            _clear_session(user_id)
            return _main_menu_response(user_id)
        detail = _merit_qa_detail(text)
        if detail:
            return {'handled': True, 'reply': detail, 'action': 'main_menu_merit_detail'}
        return {'handled': True, 'reply': _merit_qa_menu_reply(), 'action': 'main_menu_merit'}
    if step == 'legion_gift_code':
        if text == '0':
            _clear_session(user_id)
            return _main_menu_response(user_id)
        result = _redeem_gift_code(user_id, text)
        if result.get('action') == 'legion_gift_code_redeemed':
            _clear_session(user_id)
        return result
    if text == '0':
        return _handle_back(user_id, session)
    if step == 'arsenal_menu':
        if text in {'铁血军火库', '军火库', '代充', '充值'}:
            return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_menu'}
        if text in {'1', '查看商品', '军火库商品'}:
            _set_session(user_id, 'shop_front')
            return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_shop_front'}
        if text == '商品分类':
            return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_menu'}
        if text in {'金币商品', '金币/金券'}:
            return _shop_front_series_reply(user_id, 'gold', 'arsenal_shop_series')
        if text in {'功勋充值', '充值功勋'}:
            _set_session(user_id, 'merit_recharge')
            return {'handled': True, 'reply': _merit_recharge_menu(), 'action': 'arsenal_merit_recharge'}
        if text in {'2', '我的订单', '查看我的订单'}:
            return {'handled': True, 'reply': _my_orders(user_id), 'action': 'arsenal_my_orders'}
        if text in {'3', '订单帮助', '军火库帮助', '帮助'}:
            return {'handled': True, 'reply': _help_reply(), 'action': 'arsenal_help'}
        if not text.isdigit():
            _forward_private_normal_text_to_qqma(user_id)
            return None
        return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_menu'}
    if step == 'shop_front':
        if text in {'金币商品', '金币/金券'}:
            return _shop_front_series_reply(user_id, 'gold', 'arsenal_shop_series')
        entry = arsenal_catalog.shop_front_entry_by_slot(text)
        if not entry:
            if not text.isdigit():
                _forward_private_normal_text_to_qqma(user_id)
                return None
            return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_shop_front'}
        entry_type = str(entry.get('type') or '').strip()
        if entry_type == 'merit_recharge':
            _set_session(user_id, 'merit_recharge')
            return {'handled': True, 'reply': _merit_recharge_menu(), 'action': 'arsenal_merit_recharge'}
        if entry_type in {'series', 'category_series'}:
            series_key = str(entry.get('series_key') or '')
            return _shop_front_series_reply(user_id, series_key, 'arsenal_shop_series')
        product = arsenal_catalog.get_product(str(entry.get('sku') or ''))
        if not product or not arsenal_catalog.product_is_available(product):
            return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_shop_front'}
        return _select_product_reply(user_id, product, origin='shop_front')
    if step == 'shop_front_series':
        series_key = str(session.get('series_key') or '')
        rows = arsenal_catalog.shop_front_series_products(series_key)
        try:
            product = rows[int(text) - 1]
        except Exception:
            if not text.isdigit():
                _forward_private_normal_text_to_qqma(user_id)
                return None
            return {'handled': True, 'reply': _shop_series_menu(series_key, user_id), 'action': 'arsenal_shop_series'}
        return _select_product_reply(user_id, product, origin='shop_front_series', series_key=series_key)
    if step == 'merit_recharge':
        if text == '6':
            _set_session(user_id, 'custom_merit_recharge')
            return {'handled': True, 'reply': f'请输入充值金额，1元 = {arsenal_orders.MERIT_RECHARGE_PER_CNY}功勋。回复 0 返回。', 'action': 'arsenal_custom_merit_recharge'}
        try:
            amount = MERIT_RECHARGE_CNY_OPTIONS[int(text) - 1]
        except Exception:
            if not text.isdigit():
                _forward_private_normal_text_to_qqma(user_id)
                return None
            return {'handled': True, 'reply': _merit_recharge_menu(), 'action': 'arsenal_merit_recharge'}
        order = _create_merit_recharge_order(user_id, ctx, amount)
        _set_session(user_id, 'payment', order_id=str(order.get('order_id') or ''))
        return {'handled': True, 'reply': _merit_recharge_payment_reply(order), 'action': 'arsenal_merit_recharge_order_created'}
    if step == 'custom_merit_recharge':
        try:
            amount = int(re.findall(r'\d+', text)[0])
        except Exception:
            return {'handled': True, 'reply': f'请输入充值金额，1元 = {arsenal_orders.MERIT_RECHARGE_PER_CNY}功勋。回复 0 返回。', 'action': 'arsenal_custom_merit_recharge'}
        if amount <= 0:
            return {'handled': True, 'reply': f'请输入大于 0 的充值金额，1元 = {arsenal_orders.MERIT_RECHARGE_PER_CNY}功勋。回复 0 返回。', 'action': 'arsenal_custom_merit_recharge'}
        order = _create_merit_recharge_order(user_id, ctx, amount)
        _set_session(user_id, 'payment', order_id=str(order.get('order_id') or ''))
        return {'handled': True, 'reply': _merit_recharge_payment_reply(order), 'action': 'arsenal_merit_recharge_order_created'}
    if step == 'product':
        category = str(session.get('category') or '')
        rows = arsenal_catalog.list_products(category)
        try:
            product = rows[int(text) - 1]
        except Exception:
            if not text.isdigit():
                _forward_private_normal_text_to_qqma(user_id)
                return None
            return {'handled': True, 'reply': _product_menu(category, user_id), 'action': 'arsenal_products'}
        return _select_product_reply(user_id, product)
    if step == 'discount':
        product = _selected_product(session)
        if not product:
            _clear_session(user_id)
            return {'handled': True, 'reply': '商品已下架，请重新进入军火库喵。', 'action': 'arsenal_product_missing'}
        wallet = arsenal_orders.get_wallet(user_id)
        if text == '3':
            _set_session(user_id, 'custom_discount', sku=str(product.get('sku') or ''))
            return {'handled': True, 'reply': _custom_discount_prompt(), 'action': 'arsenal_custom_discount'}
        merit = 0
        if text == '1':
            merit = int(arsenal_orders.calculate_discount(float(product.get('base_price_cny') or 0), int(wallet.get('available') or 0)).get('merit_used') or 0)
        elif text == '4' and arsenal_orders.first_order_discount_available(user_id):
            try:
                order = arsenal_orders.create_order(
                    user_id,
                    _display_name(ctx, user_id),
                    str(product.get('sku') or ''),
                    0,
                    pricing_strategy=arsenal_orders.FIRST_ORDER_DISCOUNT_STRATEGY,
                )
            except arsenal_orders.ArsenalOrderError as exc:
                return {'handled': True, 'reply': _order_create_error_reply(exc), 'action': 'arsenal_order_create_failed'}
            _set_session(user_id, 'payment', order_id=str(order.get('order_id') or ''))
            return {'handled': True, 'reply': _payment_reply(order), 'action': 'arsenal_order_created'}
        elif text != '2':
            if not text.isdigit():
                _forward_private_normal_text_to_qqma(user_id)
                return None
            return {'handled': True, 'reply': _discount_menu(user_id, product), 'action': 'arsenal_discount'}
        try:
            order = arsenal_orders.create_order(user_id, _display_name(ctx, user_id), str(product.get('sku') or ''), merit)
        except arsenal_orders.ArsenalOrderError as exc:
            return {'handled': True, 'reply': _order_create_error_reply(exc), 'action': 'arsenal_order_create_failed'}
        _set_session(user_id, 'payment', order_id=str(order.get('order_id') or ''))
        return {'handled': True, 'reply': _payment_reply(order), 'action': 'arsenal_order_created'}
    if step == 'custom_discount':
        product = _selected_product(session)
        if not product:
            _clear_session(user_id)
            return {'handled': True, 'reply': '商品已下架，请重新进入军火库喵。', 'action': 'arsenal_product_missing'}
        try:
            merit = max(0, int(re.findall(r'\d+', text)[0]))
        except Exception:
            return {'handled': True, 'reply': _custom_discount_prompt(), 'action': 'arsenal_custom_discount'}
        if merit == 0:
            _set_session(user_id, 'discount', sku=str(product.get('sku') or ''))
            return {'handled': True, 'reply': _discount_menu(user_id, product), 'action': 'arsenal_discount'}
        try:
            order = arsenal_orders.create_order(user_id, _display_name(ctx, user_id), str(product.get('sku') or ''), merit)
        except arsenal_orders.ArsenalOrderError as exc:
            return {'handled': True, 'reply': _order_create_error_reply(exc), 'action': 'arsenal_order_create_failed'}
        _set_session(user_id, 'payment', order_id=str(order.get('order_id') or ''))
        return {'handled': True, 'reply': _payment_reply(order), 'action': 'arsenal_order_created'}
    if step == 'payment':
        order_id = str(session.get('order_id') or '')
        if text in {'1', '我已付款', '已付款'}:
            order = arsenal_orders.declare_paid(order_id, user_id)
            if str(order.get('order_type') or '') == 'merit_recharge':
                _set_session(user_id, 'qqma_chat', post_order_id=str(order.get('order_id') or order_id))
                notice = _notify_master(order, dry_run=bool(ctx.get('dry_run')))
                return {'handled': True, 'reply': f"Alyx 已记录付款声明喵。\n充值金额：¥{_format_money(order.get('payable_cny'))}\n预计到账：{int(order.get('merit_credit') or 0)}功勋\n订单状态：等待 master 核验收款并入账。", 'action': 'arsenal_merit_recharge_paid_declared', 'master_notice': notice}
            _set_session(user_id, 'collect_credentials', order_id=order_id)
            acct = order.get('wotb_account') if isinstance(order.get('wotb_account'), dict) else {}
            return {'handled': True, 'reply': _credential_prompt(server=str(acct.get('server') or 'asia')), 'action': 'arsenal_collect_credentials'}
        if text in {'2', '取消订单'}:
            order = arsenal_orders.cancel_order(order_id, user_id, '用户取消订单')
            _clear_session(user_id)
            return {'handled': True, 'reply': '订单已取消，Alyx 已收起这张小票喵。\n' + _order_line(order), 'action': 'arsenal_cancelled'}
        return {'handled': True, 'reply': '付款后回复 1 或“我已付款”；要取消订单就回复 2 喵。', 'action': 'arsenal_payment_wait'}
    if step == 'collect_server':
        server = _server_from_digit(text)
        if not server:
            return {'handled': True, 'reply': _server_menu_reply(), 'action': 'arsenal_collect_server'}
        arsenal_orders.set_account_field(str(session.get('order_id') or ''), user_id, 'server', server)
        _set_session(user_id, 'collect_credentials', order_id=str(session.get('order_id') or ''))
        return {'handled': True, 'reply': _credential_prompt(server=server), 'action': 'arsenal_collect_credentials'}
    if step == 'collect_credentials':
        if _wants_server_switch(text):
            _set_session(user_id, 'collect_server', order_id=str(session.get('order_id') or ''))
            return {'handled': True, 'reply': _server_menu_reply(), 'action': 'arsenal_collect_server'}
        parsed = _parse_login_credentials(raw_text if raw_text is not None else text)
        if not parsed:
            order = arsenal_orders.get_order(str(session.get('order_id') or '')) or {}
            acct = order.get('wotb_account') if isinstance(order.get('wotb_account'), dict) else {}
            return {'handled': True, 'reply': _credential_prompt(server=str(acct.get('server') or 'asia')), 'action': 'arsenal_collect_credentials'}
        order = arsenal_orders.set_login_credentials(str(session.get('order_id') or ''), user_id, parsed[0], parsed[1])
        _set_session(user_id, 'qqma_chat', post_order_id=str(order.get('order_id') or ''))
        try:
            auto = _auto_confirm_and_dispatch_if_allowed(order, dry_run=bool(ctx.get('dry_run')))
        except arsenal_orders.ArsenalOrderError as exc:
            auto = None
            notice = _notify_master(order, dry_run=bool(ctx.get('dry_run')))
            return {'handled': True, 'reply': f'账号信息已收到，Alyx 已加密收好喵。\n自动确认收款暂时失败：{exc}\n订单状态：等待 master 核验付款。', 'action': 'arsenal_credentials_submitted_auto_confirm_failed', 'master_notice': notice}
        if auto:
            confirmed = dict(auto.get('order') or order)
            return {
                'handled': True,
                'reply': (
                    '账号信息已收到，Alyx 已加密收好喵。\n'
                    '订单状态：已自动确认收款，正在拉起游戏内购买。\n'
                    + _recharge_queue_notice(confirmed)
                    + str(auto.get('dispatch_text') or '')
                ),
                'action': 'arsenal_credentials_submitted_auto_confirmed',
                'order': confirmed,
                'auto_dispatch': auto,
            }
        notice = _notify_master(order, dry_run=bool(ctx.get('dry_run')))
        return {'handled': True, 'reply': '账号信息已收到，Alyx 已加密收好喵。\n订单状态：等待 master 核验付款。\n为安全起见，订单完成后账号密码会自动清除。', 'action': 'arsenal_credentials_submitted', 'master_notice': notice}
    _clear_session(user_id)
    return _main_menu_response(user_id)


def _handle_group_session(text: str, ctx: dict[str, Any], user_id: str, session: dict[str, Any]) -> dict[str, Any]:
    step = str(session.get('step') or '')
    if text == '#':
        _clear_session(user_id)
        return {'handled': True, 'reply': '已退出铁血军火库。', 'action': 'arsenal_group_exit'}
    if text == '0':
        if step == 'arsenal_menu':
            _clear_session(user_id)
            return {'handled': True, 'reply': '已退出铁血军火库。', 'action': 'arsenal_group_exit'}
        if step == 'shop_front':
            _set_session(user_id, 'arsenal_menu')
            return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_group_menu'}
        if step == 'shop_front_series':
            _set_session(user_id, 'shop_front')
            return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_group_shop_front'}
        if step == 'product':
            _set_session(user_id, 'shop_front')
            return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_group_shop_front'}
    if step == 'arsenal_menu':
        if text == '1':
            _set_session(user_id, 'shop_front')
            return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_group_shop_front'}
        if text in {'金币商品', '金币/金券'}:
            return _shop_front_series_reply(user_id, 'gold', 'arsenal_group_shop_series')
        if text in {'功勋充值', '充值功勋'}:
            return {'handled': True, 'reply': _group_safety_reply(), 'action': 'arsenal_group_safety'}
        if text == '2':
            return {'handled': True, 'reply': _group_safety_reply(), 'action': 'arsenal_group_safety'}
        if text == '3':
            return {'handled': True, 'reply': _help_reply(), 'action': 'arsenal_group_help'}
        return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_group_menu'}
    if step == 'shop_front':
        if text in {'金币商品', '金币/金券'}:
            return _shop_front_series_reply(user_id, 'gold', 'arsenal_group_shop_series')
        entry = arsenal_catalog.shop_front_entry_by_slot(text)
        if not entry:
            return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_group_shop_front'}
        entry_type = str(entry.get('type') or '').strip()
        if entry_type in {'series', 'category_series'}:
            series_key = str(entry.get('series_key') or '')
            return _shop_front_series_reply(user_id, series_key, 'arsenal_group_shop_series')
        return {'handled': True, 'reply': _group_safety_reply(), 'action': 'arsenal_group_safety'}
    if step == 'shop_front_series':
        return {'handled': True, 'reply': _group_safety_reply(), 'action': 'arsenal_group_safety'}
    if step == 'product':
        if text == '0':
            _set_session(user_id, 'shop_front')
            return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_group_shop_front'}
        return {'handled': True, 'reply': _group_safety_reply(), 'action': 'arsenal_group_safety'}
    _clear_session(user_id)
    return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_group_menu'}


def _handle_giftcard_market(text: str, ctx: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    if not any(text.startswith(cmd) for cmd in GIFTCARD_COMMANDS):
        return None
    if not is_system_master(user_id):
        return {'handled': True, 'reply': '礼品卡联网比价仅限 system master 使用喵。', 'action': 'arsenal_giftcard_denied'}
    if text.startswith('刷新礼品卡比价'):
        market = arsenal_giftcard_market.refresh_market()
        return {'handled': True, 'reply': arsenal_giftcard_market.render_market_report() + f"\n刷新结果：候选 {len(market.get('candidates') or [])}，阻塞 {len(market.get('blocked_sources') or [])}", 'action': 'arsenal_giftcard_refreshed'}
    if text.startswith('礼品卡比价源'):
        return {'handled': True, 'reply': arsenal_giftcard_market.render_sources_report(), 'action': 'arsenal_giftcard_sources'}
    return {'handled': True, 'reply': arsenal_giftcard_market.render_market_report(), 'action': 'arsenal_giftcard_report'}


def _handle_master(text: str, ctx: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    if not any(text.startswith(cmd) for cmd in MASTER_COMMANDS):
        return None
    giftcard = _handle_giftcard_market(text, ctx, user_id)
    if giftcard:
        return giftcard
    if not is_deputy_or_above(user_id):
        return {'handled': True, 'reply': '铁血军火库订单管理仅限副团长及以上使用喵。', 'action': 'arsenal_master_denied'}
    if text == '军火库订单':
        return {'handled': True, 'reply': _format_master_orders(), 'action': 'arsenal_master_orders'}
    if text.startswith('查看订单'):
        oid = text.replace('查看订单', '', 1).strip().split()[0] if text.replace('查看订单', '', 1).strip() else ''
        order = arsenal_orders.get_order(oid)
        if not order:
            return {'handled': True, 'reply': '没找到这个订单喵。', 'action': 'arsenal_order_missing'}
        return {'handled': True, 'reply': _order_detail(order, include_secret=is_deputy_or_above(user_id), include_master_actions=True), 'action': 'arsenal_order_detail'}
    match = re.match(r'^(确认收款|开始处理|完成订单|驳回付款|取消订单|清除凭据)\s+(\S+)(?:\s+(.+))?$', text)
    if not match:
        return {'handled': True, 'reply': '格式：确认收款/开始处理/完成订单/驳回付款/取消订单/清除凭据 <订单号> [备注]', 'action': 'arsenal_master_format'}
    action, oid, note = match.group(1), match.group(2), (match.group(3) or '').strip()
    try:
        if action == '确认收款':
            order = arsenal_orders.confirm_payment(oid, user_id, note)
            user_notice = f"你的铁血军火库订单已确认收款：{oid}"
            if str(order.get('order_type') or '') != 'merit_recharge':
                user_notice += '\n' + _recharge_queue_notice(order)
            _notify_user(str(order.get('user_id') or ''), user_notice, dry_run=bool(ctx.get('dry_run')))
            dispatch_text = ''
            if str(order.get('order_type') or '') != 'merit_recharge':
                try:
                    dispatch_text = _dispatch_confirmed_recharge_order(
                        oid,
                        user_id,
                        skip_final_authorization_click=False,
                        dry_run=bool(ctx.get('dry_run')),
                    )
                except arsenal_orders.ArsenalOrderError as exc:
                    dispatch_text = f"\n\nQQMA派发JSON未生成：{exc}"
            return {'handled': True, 'reply': '已确认收款。\n' + _order_detail(order) + dispatch_text, 'action': 'arsenal_payment_confirmed'}
        if action == '开始处理':
            order = arsenal_orders.start_processing(oid, user_id, note)
            _notify_user(str(order.get('user_id') or ''), f"你的铁血军火库订单已开始处理：{oid}", dry_run=bool(ctx.get('dry_run')))
            return {'handled': True, 'reply': '已标记开始处理。\n' + _order_detail(order), 'action': 'arsenal_processing'}
        if action == '完成订单':
            order = arsenal_orders.complete_order(oid, user_id, note)
            if str(order.get('order_type') or '') == 'merit_recharge':
                _notify_user(str(order.get('user_id') or ''), f"你的功勋充值订单已完成：{oid}\n已入账：{int(order.get('merit_credit') or 0)}功勋。", dry_run=bool(ctx.get('dry_run')))
                return {'handled': True, 'reply': '功勋充值订单已完成并入账。\n' + _order_detail(order), 'action': 'arsenal_merit_recharge_completed'}
            _notify_user(str(order.get('user_id') or ''), f"你的铁血军火库订单已完成：{oid}\n账号凭据已清除。", dry_run=bool(ctx.get('dry_run')))
            return {'handled': True, 'reply': '订单已完成并清除凭据。\n' + _order_detail(order), 'action': 'arsenal_completed'}
        if action == '驳回付款':
            order = arsenal_orders.reject_payment(oid, user_id, note)
            _notify_user(str(order.get('user_id') or ''), f"你的铁血军火库订单付款核验未通过：{oid}\n原因：{note or '请联系 master'}", dry_run=bool(ctx.get('dry_run')))
            return {'handled': True, 'reply': '已驳回付款。\n' + _order_detail(order), 'action': 'arsenal_payment_rejected'}
        if action == '取消订单':
            order = arsenal_orders.cancel_order(oid, user_id, note or 'master 取消订单')
            _notify_user(str(order.get('user_id') or ''), f"你的铁血军火库订单已取消：{oid}\n账号凭据已清除。", dry_run=bool(ctx.get('dry_run')))
            return {'handled': True, 'reply': '订单已取消并清除凭据。\n' + _order_detail(order), 'action': 'arsenal_cancelled'}
        if action == '清除凭据':
            order = arsenal_orders.clear_credentials(oid, user_id)
            return {'handled': True, 'reply': '凭据已清除。\n' + _order_detail(order), 'action': 'arsenal_credentials_cleared'}
    except arsenal_orders.ArsenalOrderError as exc:
        return {'handled': True, 'reply': f'订单操作失败：{exc}', 'action': 'arsenal_master_error'}
    return None


def _format_master_orders() -> str:
    rows = arsenal_orders.list_orders(limit=12, open_only=True)
    if not rows:
        return '当前没有待处理铁血军火库订单喵。'
    return '【铁血军火库待处理订单】\n' + '\n'.join(_order_line(row) for row in rows)


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    ctx = context or {}
    raw_text = str(content or '').strip()
    text = re.sub(r'\s+', ' ', raw_text)
    scene = str(ctx.get('scene') or '').strip() or ('group' if str(ctx.get('group_id') or '').strip() else 'private')
    user_id = str(ctx.get('user_id') or '').strip()
    if not user_id:
        return None
    if scene == 'group':
        giftcard = _handle_giftcard_market(text, ctx, user_id)
        if giftcard:
            return giftcard
        session = _session(user_id)
        if session and str(session.get('step') or '') in {'arsenal_menu', 'product', 'shop_front', 'shop_front_series'} and (text in {'#', '0'} or text.isdigit()):
            return _handle_group_session(text, ctx, user_id, session)
        if text in {'铁血军火库', '军火库', '铁血军火库指令', '军火库指令'}:
            _set_session(user_id, 'arsenal_menu')
            return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_group_menu'}
        if text in {'查看商品', '军火库商品'}:
            _set_session(user_id, 'shop_front')
            return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_group_shop_front'}
        if text in {'金币商品', '金币/金券'}:
            return _shop_front_series_reply(user_id, 'gold', 'arsenal_group_shop_series')
        if text in {'订单帮助', '军火库帮助'}:
            return {'handled': True, 'reply': _help_reply(), 'action': 'arsenal_group_help'}
        if _is_group_safety_command(text):
            return {'handled': True, 'reply': _group_safety_reply(), 'action': 'arsenal_group_safety'}
        return None
    master = _handle_master(text, ctx, user_id)
    if master:
        return master
    session = _session(user_id)
    if session:
        result = _handle_session(text, ctx, user_id, session, raw_text=raw_text)
        if result:
            return result
        if str(session.get('step') or '') != 'qqma_chat' or not _is_private_local_command(text):
            return None
        _clear_session(user_id)
    if text == PRIVATE_QQMA_CHAT_CLOSE_COMMAND:
        return _close_qqma_chat(user_id)
    if text in {'#', '菜单', '主菜单', '0'}:
        _clear_session(user_id)
        return _main_menu_response(user_id)
    if text in {'功勋充值', '充值功勋'}:
        _set_session(user_id, 'merit_recharge')
        return {'handled': True, 'reply': _merit_recharge_menu(), 'action': 'arsenal_merit_recharge'}
    if text in {'限时礼包'}:
        _set_session(user_id, 'product', category='limited_bundle')
        return {'handled': True, 'reply': _product_menu('limited_bundle', user_id), 'action': 'arsenal_products'}
    if text in {'当红爆款'}:
        _set_session(user_id, 'product', category='hot')
        return {'handled': True, 'reply': _product_menu('hot', user_id), 'action': 'arsenal_products'}
    if text in {'金币商品', '金币/金券'}:
        return _shop_front_series_reply(user_id, 'gold', 'arsenal_shop_series')
    if text in {'查看商品', '军火库商品'}:
        _set_session(user_id, 'shop_front')
        return {'handled': True, 'reply': _shop_front_menu(user_id), 'action': 'arsenal_shop_front'}
    if text in {'我的订单', '查看我的订单'}:
        return {'handled': True, 'reply': _my_orders(user_id), 'action': 'arsenal_my_orders'}
    if text in {'订单帮助', '军火库帮助'}:
        return {'handled': True, 'reply': _help_reply(), 'action': 'arsenal_help'}
    if text.startswith('兑换军团礼品码'):
        arg = text.removeprefix('兑换军团礼品码').strip()
        if arg:
            return _redeem_gift_code(user_id, arg)
        _set_session(user_id, 'legion_gift_code')
        return {'handled': True, 'reply': _gift_code_entry_reply(), 'action': 'legion_gift_code_prompt'}
    if text in {'铁血军火库', '军火库', '代充', '充值'}:
        _set_session(user_id, 'arsenal_menu')
        return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_menu'}
    digit_reply = _handle_private_main_menu_digit(text, ctx, user_id)
    if digit_reply:
        return digit_reply
    if text in {'基础指令', '指令', '功能', '帮助', 'help'}:
        return _basic_help_entry(ctx)
    if text in {'末日', '末日生存'}:
        return {'handled': True, 'reply': '末日生存请发送“末日帮助”。', 'action': 'main_menu_zombie'}
    return None
