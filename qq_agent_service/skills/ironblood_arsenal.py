from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from qq_agent_service.app.acl import is_deputy_or_above, is_leader_or_above, is_system_master, role_members
from qq_agent_service.app import arsenal_catalog, arsenal_giftcard_market, arsenal_orders, asset_service, wotb_binding
from qq_agent_service.app.outbound_service import send_private_file, send_private_reply
from qq_agent_service.skills import merit_system

TRIGGER_WORDS = ('铁血军火库', '军火库', '代充', '下单', '充值', '金币', '高级账号', '通行证')
GIFTCARD_COMMANDS = ('礼品卡比价', '刷新礼品卡比价', '礼品卡比价源', '记录礼品卡比价', '设置礼品卡比价', '录入礼品卡比价')
MASTER_COMMANDS = ('军火库订单', '确认收款', '开始处理', '完成订单', '驳回付款', '取消订单', '清除凭据', '查看订单', *GIFTCARD_COMMANDS)
QQMA_KNOWLEDGE_BASE_ROOT = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/knowledge_base')
CREED_DIR = QQMA_KNOWLEDGE_BASE_ROOT / '军团信条'
CHRONICLE_DIR = QQMA_KNOWLEDGE_BASE_ROOT / '军团编年史'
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


def private_main_menu_reply() -> str:
    return (
        '你好呀！我是Alyx，你的军团助手~\n'
        '有什么需要帮助喵？\n\n'
        '【军团服务】\n'
        '1. Alyx对话/养成\n'
        '2. WOTB战绩查询\n'
        '3. 猫猫士多店\n\n'
        '【军团小游戏】\n'
        '4. 铁血农场\n'
        '5. 牛牛决斗\n'
        '6. 末日生存\n\n'
        '【军团QA】\n'
        '7. 军团信条\n'
        '8. 军团编年史\n'
        '9. 军团功勋系统\n\n'
        '回复数字使用服务\n'
        '回复#返回当前主菜单'
    )


def arsenal_menu_reply() -> str:
    return '【铁血军火库】\n请选择服务：\n1. 查看商品\n2. 我的订单\n3. 订单帮助\n0. 返回主菜单'


def _group_safety_reply() -> str:
    return '铁血军火库涉及付款和账号信息，为保护安全，只支持私聊 Alyx 办理喵。\n请私聊发送任意消息打开军团助手主菜单。'


def _help_reply() -> str:
    return (
        '【铁血军火库帮助】\n'
        '1. 私聊发送“军火库”进入军火库。\n'
        '2. 按数字选择分类、商品和功勋抵扣。\n'
        '3. 付款后回复“我已付款”，再按提示提交服务器、昵称、登录账号、登录密码。\n'
        '4. master 人工核验收款并代充；订单完成/取消后会清除账号凭据。\n'
        '说明：V1 不自动采购、不自动上号、不自动识别到账。'
    )


def _category_menu() -> str:
    return '请选择商品分类：\n1. 金币\n2. 高级账号\n3. 坦克礼包\n4. 通行证\n5. 限时活动/其他\n0. 返回'


def _category_by_digit(text: str) -> str:
    return {'1': 'gold', '2': 'premium', '3': 'bundle', '4': 'pass', '5': 'other'}.get(str(text).strip(), '')


def _format_money(value: Any) -> str:
    try:
        num = float(value or 0)
    except Exception:
        num = 0.0
    if num.is_integer():
        return str(int(num))
    return f'{num:.2f}'.rstrip('0').rstrip('.')


def _product_menu(category: str) -> str:
    rows = arsenal_catalog.list_products(category)
    label = arsenal_catalog.category_label(category)
    if not rows:
        return f'【{label}商品】\n当前没有可售商品。\n0. 返回'
    lines = [f'【{label}商品】']
    for idx, product in enumerate(rows, start=1):
        lines.append(f"{idx}. {product.get('name')} ¥{_format_money(product.get('base_price_cny'))}")
    lines.append('0. 返回')
    lines.append('')
    lines.append('回复数字选择商品。')
    return '\n'.join(lines)


def _session(user_id: str) -> dict[str, Any] | None:
    return arsenal_orders.get_session(user_id)


def _set_session(user_id: str, step: str, **values: Any) -> None:
    payload = {'step': step, **values}
    arsenal_orders.set_session(user_id, payload)


def _clear_session(user_id: str) -> None:
    arsenal_orders.set_session(user_id, None)


def is_passthrough_chat(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    session = _session(uid)
    return bool(session and str(session.get('step') or '') == 'qqma_chat')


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
        return '【功勋有什么用】\n功勋可用于铁血军火库抵扣、猫猫士多店/道具消耗，以及后续军团活动、奖励兑换等功能。'
    if text == '3':
        return '【如何获取功勋】\n可通过每日签到、军团活动、周任务贡献奖励、管理发放、特殊任务奖励等方式获得。'
    return ''


def _send_private_document(user_id: str, path: Path, *, dry_run: bool, source: str) -> dict[str, Any]:
    if dry_run:
        return {'success': True, 'dry_run': True, 'file_path': str(path), 'file_name': path.name}
    return send_private_file(user_id, path, name=path.name, source=source, context={'file_path': str(path), 'title': _document_title(path)})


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
    return {'handled': True, 'reply': '已进入 Alyx 对话模式。\n可发送 我的好感度 查看关系进度。\n【回复 # 返回主菜单】', 'action': 'main_menu_qqma'}


def _cat_store_reply(ctx: dict[str, Any], user_id: str) -> dict[str, Any]:
    routed = merit_system.try_handle('猫猫士多店', {**ctx, 'user_id': user_id})
    if isinstance(routed, dict) and routed.get('handled') and str(routed.get('reply') or '').strip():
        return {'handled': True, 'reply': str(routed.get('reply') or ''), 'action': 'main_menu_cat_store'}
    return {'handled': True, 'reply': '猫猫士多店暂时不可用喵。', 'action': 'main_menu_cat_store_unavailable'}


def _display_name(ctx: dict[str, Any], user_id: str) -> str:
    return str(ctx.get('display_name') or ctx.get('sender_card') or ctx.get('nickname') or user_id)[:80]


def _selected_product(session: dict[str, Any]) -> dict[str, Any] | None:
    return arsenal_catalog.get_product(str(session.get('sku') or ''))


def _discount_menu(user_id: str, product: dict[str, Any]) -> str:
    wallet = arsenal_orders.get_wallet(user_id)
    available = int(wallet.get('available') or 0)
    max_discount = arsenal_orders.calculate_discount(float(product.get('base_price_cny') or 0), available)
    return (
        f"你选择了：{product.get('name')}\n"
        f"原价：¥{_format_money(product.get('base_price_cny'))}\n"
        f"当前可用功勋：{available}\n"
        f"最多可抵扣：¥{_format_money(max_discount.get('discount_cny'))}\n"
        f"预计实付：¥{_format_money(max_discount.get('payable_cny'))}\n\n"
        '请选择：\n'
        '1. 使用最多功勋抵扣并下单\n'
        '2. 不使用功勋下单\n'
        '3. 自定义功勋抵扣\n'
        '0. 返回'
    )


def _payment_reply(order: dict[str, Any]) -> str:
    qr = arsenal_catalog.payment_qr()
    msg = (
        f"订单已创建：{order.get('order_id')}\n"
        f"应付：¥{_format_money(order.get('payable_cny'))}\n"
        f"功勋抵扣：{int(order.get('merit_used') or 0)}功勋 / ¥{_format_money(order.get('discount_cny'))}\n"
        '请扫码付款：\n'
        f"{str(qr.get('display_text') or '').strip()}\n\n"
        '付款后回复：\n'
        '1. 我已付款\n'
        '2. 取消订单'
    )
    image_paths = qr.get('image_paths') if isinstance(qr.get('image_paths'), list) else []
    for image in image_paths:
        image_path = str(image or '').strip()
        if image_path:
            msg += f'\nMEDIA:{image_path}'
    return msg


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
            f"游戏昵称：{acct.get('nickname') or ''}",
            f"登录账号：{acct.get('login_account') or pw.get('login_account') or ''}",
        ])
        if include_secret and str(pw.get('password_ciphertext') or '').strip():
            lines.append(f"登录密码：{arsenal_orders.decrypted_password(order)}")
        elif pw:
            lines.append(f"登录密码：{pw.get('password_hint') or '已加密保存'}")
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
    text = '【铁血军火库待处理订单】\n' + _order_detail(order, include_secret=True, include_master_actions=True) + '\n\n状态：待核验付款 + 人工代充'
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


def _server_from_digit(text: str) -> str:
    return {'1': 'asia', '2': 'eu', '3': 'na'}.get(str(text).strip(), '')


def _handle_session(text: str, ctx: dict[str, Any], user_id: str, session: dict[str, Any]) -> dict[str, Any]:
    step = str(session.get('step') or '')
    if text == '#':
        _clear_session(user_id)
        return {'handled': True, 'reply': private_main_menu_reply(), 'action': 'arsenal_main_menu'}
    if step == 'qqma_chat':
        return {'handled': False, 'action': 'qqma_passthrough'}
    if step == 'creed_menu':
        docs = _creed_documents()
        if text == '0':
            _clear_session(user_id)
            return {'handled': True, 'reply': private_main_menu_reply(), 'action': 'arsenal_main_menu'}
        try:
            path = docs[int(text) - 1]
        except Exception:
            return {'handled': True, 'reply': _creed_menu_reply(), 'action': 'main_menu_creed'}
        return _file_reply(user_id, path, ctx, source='main_menu_creed_file')
    if step == 'merit_qa_menu':
        if text == '0':
            _clear_session(user_id)
            return {'handled': True, 'reply': private_main_menu_reply(), 'action': 'arsenal_main_menu'}
        detail = _merit_qa_detail(text)
        if detail:
            return {'handled': True, 'reply': detail, 'action': 'main_menu_merit_detail'}
        return {'handled': True, 'reply': _merit_qa_menu_reply(), 'action': 'main_menu_merit'}
    if text == '0':
        if step in {'category', 'product', 'discount'}:
            _set_session(user_id, 'arsenal_menu')
            return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_menu'}
        _clear_session(user_id)
        return {'handled': True, 'reply': private_main_menu_reply(), 'action': 'arsenal_main_menu'}
    if step == 'arsenal_menu':
        if text == '1':
            _set_session(user_id, 'category')
            return {'handled': True, 'reply': _category_menu(), 'action': 'arsenal_categories'}
        if text == '2':
            return {'handled': True, 'reply': _my_orders(user_id), 'action': 'arsenal_my_orders'}
        if text == '3':
            return {'handled': True, 'reply': _help_reply(), 'action': 'arsenal_help'}
        return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_menu'}
    if step == 'category':
        category = _category_by_digit(text)
        if not category:
            return {'handled': True, 'reply': _category_menu(), 'action': 'arsenal_categories'}
        _set_session(user_id, 'product', category=category)
        return {'handled': True, 'reply': _product_menu(category), 'action': 'arsenal_products'}
    if step == 'product':
        category = str(session.get('category') or '')
        rows = arsenal_catalog.list_products(category)
        try:
            product = rows[int(text) - 1]
        except Exception:
            return {'handled': True, 'reply': _product_menu(category), 'action': 'arsenal_products'}
        _set_session(user_id, 'discount', category=category, sku=str(product.get('sku') or ''))
        return {'handled': True, 'reply': _discount_menu(user_id, product), 'action': 'arsenal_discount'}
    if step == 'discount':
        product = _selected_product(session)
        if not product:
            _clear_session(user_id)
            return {'handled': True, 'reply': '商品已下架，请重新进入军火库喵。', 'action': 'arsenal_product_missing'}
        wallet = arsenal_orders.get_wallet(user_id)
        if text == '3':
            _set_session(user_id, 'custom_discount', sku=str(product.get('sku') or ''))
            return {'handled': True, 'reply': '请输入要抵扣的功勋数量，最多 50 功勋。回复 0 返回。', 'action': 'arsenal_custom_discount'}
        merit = 0
        if text == '1':
            merit = int(arsenal_orders.calculate_discount(float(product.get('base_price_cny') or 0), int(wallet.get('available') or 0)).get('merit_used') or 0)
        elif text != '2':
            return {'handled': True, 'reply': _discount_menu(user_id, product), 'action': 'arsenal_discount'}
        order = arsenal_orders.create_order(user_id, _display_name(ctx, user_id), str(product.get('sku') or ''), merit)
        _set_session(user_id, 'payment', order_id=str(order.get('order_id') or ''))
        return {'handled': True, 'reply': _payment_reply(order), 'action': 'arsenal_order_created', 'allow_group_media_caption': True}
    if step == 'custom_discount':
        product = _selected_product(session)
        if not product:
            _clear_session(user_id)
            return {'handled': True, 'reply': '商品已下架，请重新进入军火库喵。', 'action': 'arsenal_product_missing'}
        try:
            merit = max(0, int(re.findall(r'\d+', text)[0]))
        except Exception:
            return {'handled': True, 'reply': '请输入数字功勋数量，最多 50 功勋。回复 0 返回。', 'action': 'arsenal_custom_discount'}
        if merit == 0:
            _set_session(user_id, 'discount', sku=str(product.get('sku') or ''))
            return {'handled': True, 'reply': _discount_menu(user_id, product), 'action': 'arsenal_discount'}
        order = arsenal_orders.create_order(user_id, _display_name(ctx, user_id), str(product.get('sku') or ''), merit)
        _set_session(user_id, 'payment', order_id=str(order.get('order_id') or ''))
        return {'handled': True, 'reply': _payment_reply(order), 'action': 'arsenal_order_created', 'allow_group_media_caption': True}
    if step == 'payment':
        order_id = str(session.get('order_id') or '')
        if text in {'1', '我已付款', '已付款'}:
            order = arsenal_orders.declare_paid(order_id, user_id)
            _set_session(user_id, 'collect_server', order_id=order_id)
            return {'handled': True, 'reply': '请继续提交代充所需账号信息。\n为保护账号安全，以下信息只允许私聊提交，订单完成后会清除密码。\n\n请选择服务器：\n1. ASIA\n2. EU\n3. NA\n0. 返回', 'action': 'arsenal_collect_server'}
        if text in {'2', '取消订单'}:
            order = arsenal_orders.cancel_order(order_id, user_id, '用户取消订单')
            _clear_session(user_id)
            return {'handled': True, 'reply': '订单已取消。\n' + _order_line(order), 'action': 'arsenal_cancelled'}
        return {'handled': True, 'reply': '付款后回复 1；取消订单回复 2。', 'action': 'arsenal_payment_wait'}
    if step == 'collect_server':
        server = _server_from_digit(text)
        if not server:
            return {'handled': True, 'reply': '请选择服务器：\n1. ASIA\n2. EU\n3. NA\n0. 返回', 'action': 'arsenal_collect_server'}
        arsenal_orders.set_account_field(str(session.get('order_id') or ''), user_id, 'server', server)
        _set_session(user_id, 'collect_nickname', order_id=str(session.get('order_id') or ''))
        return {'handled': True, 'reply': '请发送游戏昵称。', 'action': 'arsenal_collect_nickname'}
    if step == 'collect_nickname':
        arsenal_orders.set_account_field(str(session.get('order_id') or ''), user_id, 'nickname', text)
        _set_session(user_id, 'collect_login_account', order_id=str(session.get('order_id') or ''))
        return {'handled': True, 'reply': '请发送登录账号。', 'action': 'arsenal_collect_login_account'}
    if step == 'collect_login_account':
        arsenal_orders.set_account_field(str(session.get('order_id') or ''), user_id, 'login_account', text)
        _set_session(user_id, 'collect_password', order_id=str(session.get('order_id') or ''))
        return {'handled': True, 'reply': '请发送登录密码。密码会加密保存，订单完成/取消后清除。', 'action': 'arsenal_collect_password'}
    if step == 'collect_password':
        order = arsenal_orders.set_account_field(str(session.get('order_id') or ''), user_id, 'password', text)
        _clear_session(user_id)
        notice = _notify_master(order, dry_run=bool(ctx.get('dry_run')))
        return {'handled': True, 'reply': '账号信息已收到。\n订单状态：等待 master 核验付款并人工处理。\n为安全起见，订单完成后账号密码会自动清除。', 'action': 'arsenal_credentials_submitted', 'master_notice': notice}
    _clear_session(user_id)
    return {'handled': True, 'reply': private_main_menu_reply(), 'action': 'arsenal_main_menu'}


def _handle_giftcard_market(text: str, ctx: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    if not any(text.startswith(cmd) for cmd in GIFTCARD_COMMANDS):
        return None
    if not is_system_master(user_id):
        return {'handled': True, 'reply': '礼品卡联网比价仅限 system master 使用喵。', 'action': 'arsenal_giftcard_denied'}
    manual_match = re.match(r'^(?:记录|设置|录入)礼品卡比价\s+([0-9]+(?:\.[0-9]{1,2})?)\s+([0-9]+(?:\.[0-9]{1,2})?)(?:\s+(.+))?$', text)
    if manual_match:
        face, price, note = manual_match.group(1), manual_match.group(2), (manual_match.group(3) or '').strip()
        row = arsenal_giftcard_market.upsert_manual_quote(face_value_cny=float(face), market_price_cny=float(price), platform=note or 'master手动录入')
        market = arsenal_giftcard_market.refresh_market(include_network=False)
        return {
            'handled': True,
            'reply': (
                f"已记录礼品卡人工报价：{row.get('card_type')} 面值¥{arsenal_giftcard_market._money(row.get('face_value_cny'))} "
                f"候选¥{arsenal_giftcard_market._money(row.get('static_price_cny'))}\n"
                f"刷新结果：候选 {len(market.get('candidates') or [])}，阻塞 {len(market.get('blocked_sources') or [])}"
            ),
            'action': 'arsenal_giftcard_manual_quote_recorded',
        }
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
            _notify_user(str(order.get('user_id') or ''), f"你的铁血军火库订单已确认收款：{oid}\nmaster 即将人工处理。", dry_run=bool(ctx.get('dry_run')))
            return {'handled': True, 'reply': '已确认收款。\n' + _order_detail(order), 'action': 'arsenal_payment_confirmed'}
        if action == '开始处理':
            order = arsenal_orders.start_processing(oid, user_id, note)
            _notify_user(str(order.get('user_id') or ''), f"你的铁血军火库订单已开始处理：{oid}", dry_run=bool(ctx.get('dry_run')))
            return {'handled': True, 'reply': '已标记开始处理。\n' + _order_detail(order), 'action': 'arsenal_processing'}
        if action == '完成订单':
            order = arsenal_orders.complete_order(oid, user_id, note)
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
    text = re.sub(r'\s+', ' ', str(content or '').strip())
    scene = str(ctx.get('scene') or '').strip() or ('group' if str(ctx.get('group_id') or '').strip() else 'private')
    user_id = str(ctx.get('user_id') or '').strip()
    if not user_id:
        return None
    if scene == 'group':
        giftcard = _handle_giftcard_market(text, ctx, user_id)
        if giftcard:
            return giftcard
        if any(word in text for word in TRIGGER_WORDS):
            return {'handled': True, 'reply': _group_safety_reply(), 'action': 'arsenal_group_safety'}
        return None
    master = _handle_master(text, ctx, user_id)
    if master:
        return master
    session = _session(user_id)
    if session:
        if str(session.get('step') or '') == 'qqma_chat' and text != '#':
            return None
        return _handle_session(text, ctx, user_id, session)
    if text in {'#', '菜单', '主菜单', '0'}:
        _clear_session(user_id)
        return {'handled': True, 'reply': private_main_menu_reply(), 'action': 'arsenal_main_menu'}
    if text in {'铁血军火库', '军火库', '代充', '充值'}:
        _set_session(user_id, 'arsenal_menu')
        return {'handled': True, 'reply': arsenal_menu_reply(), 'action': 'arsenal_menu'}
    if text == '2':
        return {'handled': True, 'reply': 'WOTB 查询请直接发送：战绩 <游戏昵称>，或发送“绑定WOTB账号 <游戏昵称>”。', 'action': 'main_menu_wotb'}
    if text == '1':
        return _enter_qqma_chat(ctx, user_id)
    if text == '3':
        return _cat_store_reply(ctx, user_id)
    if text == '4':
        return {'handled': True, 'reply': '铁血农场请发送“农场”或“农场帮助”。', 'action': 'main_menu_farm'}
    if text == '5':
        return {'handled': True, 'reply': '牛牛决斗请发送“牛牛帮助”。', 'action': 'main_menu_niuniu'}
    if text == '6' or text in {'末日', '末日生存'}:
        return {'handled': True, 'reply': '末日生存请发送“末日帮助”。', 'action': 'main_menu_zombie'}
    if text == '7':
        _set_session(user_id, 'creed_menu')
        return {'handled': True, 'reply': _creed_menu_reply(), 'action': 'main_menu_creed'}
    if text == '8':
        return _file_reply(user_id, _latest_chronicle_document(), ctx, source='main_menu_chronicle_file')
    if text == '9':
        _set_session(user_id, 'merit_qa_menu')
        return {'handled': True, 'reply': _merit_qa_menu_reply(), 'action': 'main_menu_merit'}
    return None
