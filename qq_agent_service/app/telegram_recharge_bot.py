from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx

from qq_agent_service.app import arsenal_catalog
from qq_agent_service.app.audit_logger import audit

TELEGRAM_RECHARGE_ENV_PATH = Path('/home/leon/.config/qqagent-telegram-recharge.env')
TELEGRAM_API_BASE = 'https://api.telegram.org'
CALLBACK_PREFIX = 'ars:v1'
PAGE_SIZE = 8
PRIVATE_CHAT_TYPES = {'private'}
MAIN_CATEGORIES = ('hot', 'discount', 'push', 'tank', 'gold', 'container', 'premium')


class TelegramRechargeError(ValueError):
    pass


def _read_secret_env(path: Path = TELEGRAM_RECHARGE_ENV_PATH) -> dict[str, str]:
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def recharge_bot_token() -> str:
    env = _read_secret_env()
    token = str(os.getenv('TELEGRAM_RECHARGE_BOT_TOKEN') or env.get('TELEGRAM_RECHARGE_BOT_TOKEN') or '').strip()
    if not token:
        raise TelegramRechargeError('missing TELEGRAM_RECHARGE_BOT_TOKEN')
    return token


def _callback(action: str, *parts: Any) -> str:
    values = [CALLBACK_PREFIX, str(action)]
    values.extend(str(part) for part in parts if str(part) != '')
    return ':'.join(values)


def _button(text: str, callback_data: str) -> dict[str, str]:
    return {'text': text, 'callback_data': callback_data[:64]}


def _keyboard(rows: list[list[dict[str, str]]]) -> dict[str, Any]:
    return {'inline_keyboard': rows}


def _format_cny(value: Any) -> str:
    try:
        amount = float(value or 0)
    except (TypeError, ValueError):
        return str(value or '').strip()
    if amount.is_integer():
        return str(int(amount))
    return f'{amount:.2f}'.rstrip('0').rstrip('.')


def _frontend_category(product: dict[str, Any]) -> str:
    return arsenal_catalog.frontend_category(product)


def _available_products_for_category(category: str) -> list[dict[str, Any]]:
    key = str(category or '').strip()
    products = []
    for product in arsenal_catalog.list_products():
        if not arsenal_catalog.product_is_available(product):
            continue
        if _frontend_category(product) == key or str(product.get('category') or '').strip() == key:
            products.append(product)
    return sorted(products, key=lambda row: (float(row.get('base_price_cny') or 0), str(row.get('name') or '')))


def render_main_menu() -> dict[str, Any]:
    rows: list[list[dict[str, str]]] = []
    category_buttons = [
        _button(arsenal_catalog.category_label(category), _callback('cat', category, 1))
        for category in MAIN_CATEGORIES
    ]
    for i in range(0, len(category_buttons), 2):
        rows.append(category_buttons[i:i + 2])
    rows.append([
        _button('我的订单', _callback('orders')),
        _button('联系客服', _callback('support')),
    ])
    return {
        'text': '【铁血军火库】\n请选择商品分类。',
        'reply_markup': _keyboard(rows),
    }


def render_category_page(category: str, page: int = 1) -> dict[str, Any]:
    key = str(category or '').strip()
    products = _available_products_for_category(key)
    total_pages = max(1, (len(products) + PAGE_SIZE - 1) // PAGE_SIZE)
    current = min(max(1, int(page or 1)), total_pages)
    start = (current - 1) * PAGE_SIZE
    page_products = products[start:start + PAGE_SIZE]
    rows: list[list[dict[str, str]]] = []
    for product in page_products:
        sku = str(product.get('sku') or '').strip()
        name = str(product.get('name') or '').strip() or sku
        price = _format_cny(product.get('base_price_cny'))
        rows.append([_button(f'{name} | ¥{price}', _callback('prd', sku))])
    nav: list[dict[str, str]] = []
    if current > 1:
        nav.append(_button('上一页', _callback('cat', key, current - 1)))
    if current < total_pages:
        nav.append(_button('下一页', _callback('cat', key, current + 1)))
    if nav:
        rows.append(nav)
    rows.append([_button('返回', _callback('menu'))])
    label = arsenal_catalog.category_label(key)
    empty = '\n当前分类暂无可售商品。' if not products else ''
    return {
        'text': f'【铁血军火库｜{label}】\n第 {current}/{total_pages} 页{empty}',
        'reply_markup': _keyboard(rows),
    }


def _content_summary(product: dict[str, Any]) -> str:
    for key in ('content_summary', 'contents_text', 'description', 'contents'):
        value = product.get(key)
        if isinstance(value, list):
            text = '、'.join(str(item).strip() for item in value if str(item).strip())
        else:
            text = str(value or '').strip()
        if text:
            return text[:800]
    return ''


def render_product_detail(sku: str) -> dict[str, Any]:
    product = arsenal_catalog.get_product(sku)
    if not product or not arsenal_catalog.product_is_available(product):
        return {
            'text': '该商品当前不可售或已下架。',
            'reply_markup': _keyboard([[_button('返回军火库', _callback('menu'))]]),
        }
    name = str(product.get('name') or sku).strip()
    category = arsenal_catalog.category_label(_frontend_category(product))
    price = _format_cny(product.get('base_price_cny'))
    lines = [
        f'【{name}】',
        f'分类：{category}',
        f'价格：¥{price}',
    ]
    stock = product.get('observed_remaining') or product.get('remaining') or product.get('stock')
    if stock not in (None, ''):
        lines.append(f'库存/剩余：{stock}')
    summary = _content_summary(product)
    if summary:
        lines.extend(['', f'内容：{summary}'])
    rows = [
        [_button('下单', _callback('buy', str(product.get('sku') or sku)))],
        [_button('返回列表', _callback('cat', _frontend_category(product), 1)), _button('联系客服', _callback('support'))],
    ]
    return {'text': '\n'.join(lines), 'reply_markup': _keyboard(rows)}


def render_placeholder(action: str) -> dict[str, Any]:
    if action == 'orders':
        text = '我的订单功能正在接入 Telegram 私聊链路。'
    elif action == 'support':
        text = '请直接在当前私聊发送需要人工处理的问题。'
    elif action == 'buy':
        text = 'Telegram 下单闭环正在接入。当前先支持商品浏览与详情确认。'
    else:
        text = '暂未支持该操作。'
    return {'text': text, 'reply_markup': _keyboard([[_button('返回军火库', _callback('menu'))]])}


def render_callback(callback_data: str) -> dict[str, Any]:
    parts = str(callback_data or '').split(':')
    if len(parts) < 3 or ':'.join(parts[:2]) != CALLBACK_PREFIX:
        return render_main_menu()
    action = parts[2]
    if action == 'menu':
        return render_main_menu()
    if action == 'cat':
        category = parts[3] if len(parts) > 3 else 'hot'
        page = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else 1
        return render_category_page(category, page)
    if action == 'prd':
        return render_product_detail(parts[3] if len(parts) > 3 else '')
    if action in {'buy', 'orders', 'support'}:
        return render_placeholder(action)
    return render_placeholder(action)


def _chat_from_update(update: dict[str, Any]) -> dict[str, Any]:
    message = update.get('message') if isinstance(update.get('message'), dict) else {}
    callback = update.get('callback_query') if isinstance(update.get('callback_query'), dict) else {}
    callback_message = callback.get('message') if isinstance(callback.get('message'), dict) else {}
    chat = message.get('chat') if isinstance(message.get('chat'), dict) else callback_message.get('chat')
    return chat if isinstance(chat, dict) else {}


def _is_private_update(update: dict[str, Any]) -> bool:
    chat = _chat_from_update(update)
    return str(chat.get('type') or '') in PRIVATE_CHAT_TYPES


def _message_text(update: dict[str, Any]) -> str:
    message = update.get('message') if isinstance(update.get('message'), dict) else {}
    return str(message.get('text') or '').strip()


def render_update(update: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(update, dict) or not _is_private_update(update):
        return None
    callback = update.get('callback_query') if isinstance(update.get('callback_query'), dict) else None
    if callback:
        return render_callback(str(callback.get('data') or ''))
    text = _message_text(update)
    if text.startswith('/start') or text.startswith('/arsenal') or text in {'军火库', '菜单'}:
        return render_main_menu()
    return render_main_menu()


def _telegram_api(method: str, payload: dict[str, Any], *, token: str | None = None) -> dict[str, Any]:
    bot_token = token or recharge_bot_token()
    url = f'{TELEGRAM_API_BASE}/bot{bot_token}/{method}'
    with httpx.Client(timeout=10) as client:
        response = client.post(url, json=payload)
    try:
        data = response.json()
    except Exception:
        data = {'ok': False, 'description': response.text[:200]}
    if response.status_code >= 400 or not bool(data.get('ok', response.status_code < 400)):
        raise TelegramRechargeError(str(data.get('description') or f'telegram api failed: {response.status_code}')[:300])
    return data


def handle_telegram_update(update: dict[str, Any], *, token: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    if not isinstance(update, dict):
        return {'ok': False, 'handled': False, 'reason': 'invalid_update'}
    if not _is_private_update(update):
        audit('telegram_recharge_update_skipped', reason='non_private_chat')
        return {'ok': True, 'handled': False, 'reason': 'non_private_chat'}
    rendered = render_update(update)
    if not rendered:
        return {'ok': True, 'handled': False, 'reason': 'no_rendered_response'}
    callback = update.get('callback_query') if isinstance(update.get('callback_query'), dict) else None
    if callback:
        message = callback.get('message') if isinstance(callback.get('message'), dict) else {}
        chat = message.get('chat') if isinstance(message.get('chat'), dict) else {}
        payload = {
            'chat_id': chat.get('id'),
            'message_id': message.get('message_id'),
            'text': rendered['text'],
            'reply_markup': rendered.get('reply_markup'),
        }
        if dry_run:
            return {'ok': True, 'handled': True, 'method': 'editMessageText', 'payload': payload}
        _telegram_api('answerCallbackQuery', {'callback_query_id': callback.get('id')}, token=token)
        result = _telegram_api('editMessageText', payload, token=token)
        return {'ok': True, 'handled': True, 'method': 'editMessageText', 'telegram_result': result}
    chat = _chat_from_update(update)
    payload = {
        'chat_id': chat.get('id'),
        'text': rendered['text'],
        'reply_markup': rendered.get('reply_markup'),
    }
    if dry_run:
        return {'ok': True, 'handled': True, 'method': 'sendMessage', 'payload': payload}
    result = _telegram_api('sendMessage', payload, token=token)
    return {'ok': True, 'handled': True, 'method': 'sendMessage', 'telegram_result': result}
