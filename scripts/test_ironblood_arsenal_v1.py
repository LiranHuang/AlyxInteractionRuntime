from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]

from plugins.arsenal import arsenal_catalog, arsenal_orders, arsenal_steam_balance, qqma_recharge_dispatcher, qqma_recharge_login_worker, qqma_recharge_runner, qqma_recharge_session_lifecycle
from alyx_interaction_runtime.app import router
from plugins.arsenal import giftcard_market as arsenal_giftcard_market
from plugins.arsenal import runtime as ironblood_arsenal


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, exc_type, exc, tb):
        setattr(self.obj, self.name, self.old)


def reset_paths(root: Path) -> None:
    arsenal_catalog.ARSENAL_DIR = root
    arsenal_catalog.SHOP_FRONT_PATH = root / 'shop_front.json'
    arsenal_catalog.PAYMENT_QR_PATH = root / 'payment_qr.json'
    arsenal_giftcard_market.MARKET_PATH = root / 'giftcard_market.json'
    arsenal_giftcard_market.SOURCES_PATH = root / 'giftcard_sources.json'
    arsenal_giftcard_market.LOCK_PATH = root / 'giftcard_market.lock'
    arsenal_orders.ARSENAL_DIR = root
    arsenal_orders.ORDERS_PATH = root / 'orders.json'
    arsenal_orders.SESSIONS_PATH = root / 'user_sessions.json'
    arsenal_orders.AUDIT_PATH = root / 'audit.jsonl'
    arsenal_orders.QQMA_DISPATCHES_PATH = root / 'qqma_dispatches.jsonl'
    arsenal_orders.LOCK_PATH = root / 'orders.lock'
    arsenal_orders.SECRET_PATH = root / 'secret.key'
    arsenal_steam_balance.ARSENAL_DIR = root
    arsenal_steam_balance.ACCOUNT_PATH = root / 'steam_balance_account.json'
    arsenal_steam_balance.LOCK_PATH = root / 'steam_balance_account.lock'
    account = arsenal_steam_balance.ensure_account()
    account['balance_usd'] = 10000.0
    arsenal_steam_balance.ACCOUNT_PATH.write_text(json.dumps(account, ensure_ascii=False), encoding='utf-8')


def ctx(user_id: str = '10001', **extra):
    data = {
        'scene': 'private',
        'user_id': user_id,
        'display_name': 'LeonYellow',
        'dry_run': True,
    }
    data.update(extra)
    return data


def route(text: str, user_id: str = '10001', **extra):
    return ironblood_arsenal.try_handle(text, ctx(user_id, **extra))


def assert_handled(result, needle: str = ''):
    assert isinstance(result, dict) and result.get('handled'), result
    reply = str(result.get('reply') or '')
    if needle:
        assert needle in reply, reply
    return reply


def only_order() -> dict:
    orders = arsenal_orders.load_orders().get('orders') or {}
    assert len(orders) == 1, orders
    return dict(next(iter(orders.values())))


def install_test_wallet_and_notices(calls: dict, *, available: int = 80):
    def wallet(user_id: str):
        return {'user_id': str(user_id), 'available': available}

    def deduct(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'deduct'):
        calls.setdefault('deducts', []).append((str(user_id), int(amount), str(reason), str(operator_user_id or ''), tx_type))
        return wallet(user_id), {'tx_id': 'tx-test'}

    def grant(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'grant'):
        calls.setdefault('grants', []).append((str(user_id), int(amount), str(reason), str(operator_user_id or ''), tx_type))
        return {'user_id': str(user_id), 'available': available + int(amount)}, {'tx_id': 'tx-grant'}

    def send_private(user_id: str, text: str, **kwargs):
        calls.setdefault('private', []).append((str(user_id), str(text), dict(kwargs)))
        return {'success': True}

    return (
        Patch(arsenal_orders, 'get_wallet', wallet),
        Patch(arsenal_orders, 'deduct_merit', deduct),
        Patch(arsenal_orders, 'grant_merit', grant),
        Patch(ironblood_arsenal, 'send_private_reply', send_private),
    )


def test_private_menu_and_full_order_flow():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        time_patch = Patch(
            ironblood_arsenal,
            'berlin_now',
            lambda: datetime(2026, 6, 29, 13, 0, tzinfo=ZoneInfo('Europe/Berlin')),
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, time_patch:
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
            assert_handled(route('金币/金券'), '金币/金券')
            discount = assert_handled(route('1'), '请选择下单方式')
            assert '首单九折' not in discount, discount
            assert '最多可抵扣' not in discount, discount
            assert '预计实付' not in discount, discount
            payment = assert_handled(route('1'), '订单已创建')
            assert '应付：¥63' in payment, payment
            assert '付款备注请填写登录邮箱' in payment, payment
            assert '付款备注请填写登录邮箱或订单号' not in payment, payment
            order = only_order()
            assert order['status'] == 'pending_pay'
            assert order['merit_used'] == 50

            credential_prompt = assert_handled(route('1'), '请发送登录邮箱和登录密码')
            assert '订单状态：等待提交登录邮箱和密码，提交后进入处理。' in credential_prompt
            assert '第一行：登录邮箱' in credential_prompt
            assert '第二行：登录密码' in credential_prompt
            assert '.com 后面的内容会作为密码' in credential_prompt
            assert '服务器默认：ASIA' in credential_prompt
            assert '切换服务器' in credential_prompt
            assert '请选择服务器' not in credential_prompt
            assert 'qqma-test-account@example.com' not in credential_prompt
            assert 'DummyPass1234!' not in credential_prompt
            retry_prompt = assert_handled(route('leon@example.com'), '请发送登录邮箱和登录密码')
            assert '第一行：登录邮箱' in retry_prompt
            assert '第二行：登录密码' in retry_prompt
            assert 'qqma-test-account@example.com' not in retry_prompt
            assert 'DummyPass1234!' not in retry_prompt
            credentials_reply = assert_handled(route('leon@example.com\nsecret-password', dry_run=False), '当前排队订单：0单')
            assert '自动确认收款暂时失败' not in credentials_reply, credentials_reply
            assert '预计用时：约10分钟' in credentials_reply, credentials_reply
            assert '等待 master 核验付款' not in credentials_reply, credentials_reply
            assert '人工处理' not in credentials_reply, credentials_reply

            order = only_order()
            assert order['status'] == 'credentials_submitted'
            assert order['wotb_account']['server'] == 'asia'
            session = arsenal_orders.get_session('10001') or {}
            assert session.get('step') == 'qqma_chat', session
            assert session.get('post_order_id') == order['order_id'], session
            raw = arsenal_orders.ORDERS_PATH.read_text(encoding='utf-8')
            assert 'secret-password' not in raw
            assert 'password_ciphertext' in raw
            assert calls['private'], calls
            assert 'secret-password' in calls['private'][0][1]
            assert '游戏昵称' not in calls['private'][0][1]
            assert '等待核验付款' in calls['private'][0][1]
            assert '人工代充' not in calls['private'][0][1]


def test_cancel_order_refunds_deducted_merit_once():
    calls: dict[str, list[tuple]] = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        order = {
            'order_id': 'ARM-REFUND-TEST',
            'user_id': '10001',
            'status': 'paid_confirmed',
            'item_name': '订阅资源',
            'merit_used': 50,
            'merit_deducted': True,
            'merit_refunded': False,
            'wotb_account': {},
        }
        arsenal_orders.update_order(order, 'test_order_created')

        def refund(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'fund_refund', order_id: str = ''):
            calls.setdefault('refunds', []).append((str(user_id), int(amount), str(reason), str(operator_user_id or ''), tx_type, str(order_id)))
            return {'user_id': str(user_id), 'available': 50}, {'tx_id': 'tx-refund'}

        with Patch(arsenal_orders, 'fund_refund_user', refund):
            cancelled = arsenal_orders.cancel_order(order['order_id'], '534612161', '测试取消')
            cancelled_again = arsenal_orders.cancel_order(order['order_id'], '534612161', '重复取消')
            undeducted = dict(order, order_id='ARM-NO-REFUND-TEST', status='pending_pay', merit_deducted=False)
            arsenal_orders.update_order(undeducted, 'test_undeducted_order_created')
            undeducted_cancelled = arsenal_orders.cancel_order(undeducted['order_id'], '534612161', '未扣款取消')

        assert cancelled['status'] == 'cancelled', cancelled
        assert cancelled['merit_refunded'] is True, cancelled
        assert cancelled_again['merit_refunded'] is True, cancelled_again
        assert undeducted_cancelled['status'] == 'cancelled', undeducted_cancelled
        assert undeducted_cancelled['merit_refunded'] is False, undeducted_cancelled
        assert calls['refunds'] == [
            ('10001', 50, '铁血军火库取消订单退款：订阅资源 ARM-REFUND-TEST', '534612161', 'arsenal_discount_refund', 'ARM-REFUND-TEST'),
        ], calls


def test_fund_refund_reverses_spend_without_counting_new_earnings():
    from plugins.economy.state import asset_service, merit_economy

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        assets_path = root / 'assets.json'
        economy_path = root / 'economy_accounts.json'
        assets_path.write_text(json.dumps({
            'version': 1,
            'users': {
                '10001': {
                    'wallet': {
                        'user_id': '10001',
                        'available': 7,
                        'frozen': 0,
                        'lifetime_earned': 100,
                        'lifetime_spent': 50,
                    },
                    'items': {},
                },
            },
            'orders': {},
            'transactions': [],
            'migrations': {'wallets_v1': 'test', 'warehouse_v1': 'test', 'orders_v1': 'test'},
        }, ensure_ascii=False), encoding='utf-8')
        economy_path.write_text(json.dumps({
            'version': 1,
            'fund': {'balance': 550, 'total_in': 50, 'total_out': 0},
            'subgroups': {},
            'transactions': [],
            'weekly_settlements': {},
        }, ensure_ascii=False), encoding='utf-8')

        patches = (
            Patch(asset_service, 'ASSETS_PATH', assets_path),
            Patch(asset_service, 'LOCK_PATH', root / 'assets.lock'),
            Patch(merit_economy, 'STATE_DIR', root),
            Patch(merit_economy, 'ECONOMY_PATH', economy_path),
            Patch(merit_economy, 'LOCK_PATH', root / 'economy.lock'),
            Patch(merit_economy, 'append_audit', lambda *_args, **_kwargs: None),
        )
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            wallet, tx = merit_economy.fund_refund_user(
                '10001',
                50,
                '铁血军火库取消订单退款：订阅资源 ARM-REFUND-TEST',
                '534612161',
                tx_type='arsenal_discount_refund',
                order_id='ARM-REFUND-TEST',
            )
            economy = merit_economy.load_economy_unlocked()

        assert wallet['available'] == 57, wallet
        assert wallet['lifetime_earned'] == 100, wallet
        assert wallet['lifetime_spent'] == 0, wallet
        assert tx['order_id'] == 'ARM-REFUND-TEST', tx
        assert economy['fund']['balance'] == 500, economy
        assert economy['fund']['total_out'] == 50, economy


def test_arsenal_accepts_single_line_email_com_password_credentials():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        time_patch = Patch(
            ironblood_arsenal,
            'berlin_now',
            lambda: datetime(2026, 6, 29, 13, 0, tzinfo=ZoneInfo('Europe/Berlin')),
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, time_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_gold_8500', 0)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')
            arsenal_orders.set_account_field(oid, '10001', 'server', 'asia')
            arsenal_orders.set_session('10001', {'step': 'collect_credentials', 'order_id': oid})

            result = route('账号 qqma-test-account@example.comDummyPass1234!', dry_run=False)

            assert result.get('action') == 'arsenal_credentials_submitted'
            order = arsenal_orders.get_order(oid)
            acct = order['wotb_account']
            assert acct['login_account'] == 'qqma-test-account@example.com'
            assert arsenal_orders.decrypted_password(order) == 'DummyPass1234!'
            raw = arsenal_orders.ORDERS_PATH.read_text(encoding='utf-8')
            assert 'DummyPass1234!' not in raw
            assert '账号 qqma-test-account@example.comDummyPass1234!' not in raw


def test_arsenal_single_line_email_com_without_password_is_rejected():
    assert ironblood_arsenal._parse_login_credentials('qqma-test-account@example.com') is None
    assert ironblood_arsenal._parse_login_credentials('qqma-test-account@example.com 密码DummyPass1234!') == (
        'qqma-test-account@example.com',
        'DummyPass1234!',
    )


def test_wotb_order_defaults_asia_and_server_menu_is_explicit_only():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        time_patch = Patch(
            ironblood_arsenal,
            'berlin_now',
            lambda: datetime(2026, 6, 29, 13, 0, tzinfo=ZoneInfo('Europe/Berlin')),
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, time_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_gold_8500', 0)
            assert order['wotb_account']['server'] == 'asia'
            arsenal_orders.set_session('10001', {'step': 'payment', 'order_id': order['order_id']})

            prompt = assert_handled(route('1'), '服务器默认：ASIA')
            assert '请选择服务器' not in prompt, prompt
            retry = assert_handled(route('leon@example.com'), '服务器默认：ASIA')
            assert '请选择服务器' not in retry, retry

            menu = assert_handled(route('切换服务器'), '请选择服务器')
            assert '1. ASIA' in menu and '2. EU' in menu and '3. NA' in menu, menu
            switched = assert_handled(route('2'), '服务器默认：EU')
            assert '请选择服务器' not in switched, switched

            assert_handled(route('leon@example.com\nsecret-password', dry_run=False), '当前排队订单：0单')
            saved = arsenal_orders.get_order(order['order_id'])
            assert saved and saved['wotb_account']['server'] == 'eu'


def test_arsenal_entry_menu_includes_discount_policy_once():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        reply = assert_handled(route('军火库'), '【铁血军火库】')
        assert '每10功勋可抵扣1元' in reply, reply
        assert '抵扣上限5元' in reply, reply
        assert reply.count('每10功勋可抵扣1元') == 1, reply
        assert reply.count('抵扣上限5元') == 1, reply
        assert '1. 查看商品' in reply, reply
        assert '2. 我的订单' in reply, reply
        assert '3. 订单帮助' in reply, reply
        assert '查看商品 / 查看商品' not in reply, reply
        assert '我的订单 / 我的订单' not in reply, reply
        assert '订单帮助 / 军火库帮助' not in reply, reply
        assert '快捷：' not in reply, reply
        assert '付款：' not in reply, reply
        assert '查单：' not in reply, reply
        assert '管理：' not in reply, reply
        assert '定制头衔卡' not in reply, reply


def test_arsenal_menu_session_expires_after_twelve_hours_idle():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        assert_handled(route('军火库'), '【铁血军火库】')
        session = arsenal_orders.get_session('10001') or {}
        assert session.get('step') == 'arsenal_menu', session
        assert session.get('updated_at'), session
        assert session.get('expires_at'), session

        data = json.loads(arsenal_orders.SESSIONS_PATH.read_text(encoding='utf-8'))
        data['sessions']['10001']['expires_at'] = '2026-01-01T00:00:00+00:00'
        arsenal_orders.SESSIONS_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

        assert arsenal_orders.get_session('10001') is None
        cleaned = json.loads(arsenal_orders.SESSIONS_PATH.read_text(encoding='utf-8'))
        assert '10001' not in (cleaned.get('sessions') or {}), cleaned


def test_expired_arsenal_return_session_does_not_restore_old_menu_context():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_orders.set_session('10001', {
            'step': 'qqma_chat',
            'return_session': {
                'step': 'shop_front',
                'expires_at': '2026-01-01T00:00:00+00:00',
            },
        })

        reply = assert_handled(route('13'), '【军团功勋说明】')
        assert 'Alyx 已选中' not in reply, reply
        session = arsenal_orders.get_session('10001') or {}
        assert session.get('step') == 'merit_qa_menu', session


def test_arsenal_launch_notice_uses_canonical_new_arrival_format():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog._write_json(
            arsenal_catalog.SHOP_FRONT_PATH,
            {
                'version': 1,
                'products': [
                    {
                        'sku': 'spht_x1',
                        'name': 'SPHT 集装箱 x1',
                        'category': 'discount',
                        'base_price_cny': 27,
                        'price_currency': 'CNY',
                        'status': 'available',
                        'order_enabled': True,
                        'image_paths': ['/tmp/spht.jpg'],
                    },
                    {
                        'sku': 'spht_x5',
                        'name': 'SPHT 集装箱 x5',
                        'category': 'discount',
                        'base_price_cny': 104,
                        'price_currency': 'CNY',
                        'status': 'available',
                        'order_enabled': True,
                        'image_paths': ['/tmp/spht.jpg'],
                    },
                    {
                        'sku': 'm60',
                        'name': 'X M60',
                        'category': 'tank',
                        'base_price_cny': 181,
                        'price_currency': 'CNY',
                        'status': 'available',
                        'order_enabled': True,
                        'contents': ['X M60 坦克', '涂装/外观 x1', '集装箱 x1', '强化/票券道具 x9'],
                        'purchase_limit_remaining': 1,
                        'image_paths': ['/tmp/m60.jpg'],
                    },
                ],
            },
        )

        notice = arsenal_catalog.format_launch_notice(
            [
                {
                    'title': 'SPHT 集装箱系列',
                    'skus': ['spht_x1', 'spht_x5'],
                    'content': '有机会掉落美国 X 级收藏重坦 SPHT，保底进度 0/50。',
                },
                {'title': 'X M60 礼包', 'sku': 'm60'},
            ]
        )

        assert notice.startswith('【铁血军火库｜新品上架】'), notice
        assert '【铁血军火库｜完整新品上架】' not in notice, notice
        assert '- SPHT 集装箱 x1：¥27' in notice, notice
        assert '- SPHT 集装箱 x5：¥104' in notice, notice
        assert 'X M60 礼包：¥181' in notice, notice
        assert '\nX M60 礼包\nX M60 礼包：¥181' not in notice, notice
        assert '内容：有机会掉落美国 X 级收藏重坦 SPHT，保底进度 0/50。' in notice, notice
        assert '内容：X M60 坦克、涂装/外观 x1、集装箱 x1、强化/票券道具 x9；限购剩余 1。' in notice, notice
        assert notice.count('优惠规则：') == 1, notice
        assert '首单九折' not in notice, notice
        assert notice.count('- 功勋可抵扣：每 10 功勋抵 1 元，单笔最高抵 5 元') == 1, notice
        assert notice.count('下单方式：需要的车长私聊 Alyx 发“军火库”。登录邮箱、验证码、付款信息不要发群里喵。') == 1, notice
        assert notice.count('MEDIA:/tmp/spht.jpg') == 1, notice
        assert notice.count('MEDIA:/tmp/m60.jpg') == 1, notice


def test_arsenal_launch_notice_groups_merge_new_series_skus_from_shop_front():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog._write_json(
            arsenal_catalog.SHOP_FRONT_PATH,
            {
                'version': 1,
                'products': [
                    {
                        'sku': 'kame_x1',
                        'name': 'Kame 高级集装箱 x1',
                        'category': 'discount',
                        'series_key': 'kame',
                        'base_price_cny': 22,
                        'status': 'available',
                        'contents': ['5% 概率掉落 IX 级日本收藏中坦 Kame', '金币', '银币'],
                        'image_paths': ['/tmp/kame.jpg'],
                    },
                    {
                        'sku': 'kame_x3',
                        'name': 'Kame 高级集装箱 x3',
                        'category': 'discount',
                        'series_key': 'kame',
                        'base_price_cny': 57,
                        'status': 'available',
                        'contents': ['5% 概率掉落 IX 级日本收藏中坦 Kame', '金币', '银币'],
                        'image_paths': ['/tmp/kame.jpg'],
                    },
                    {
                        'sku': 'lorraine',
                        'name': 'VIII Lorraine 40 t',
                        'category': 'discount',
                        'base_price_cny': 47,
                        'status': 'available',
                        'contents': ['VIII Lorraine 40 t', '超大集装箱 x3'],
                        'image_paths': ['/tmp/lorraine.jpg'],
                    },
                ],
                'entries': [
                    {'slot': 1, 'type': 'series', 'series_key': 'kame', 'title': 'Kame 高级集装箱系列', 'skus': ['kame_x1', 'kame_x3']},
                    {'slot': 2, 'type': 'product', 'sku': 'lorraine', 'show_contents': True},
                ],
            },
        )

        groups = arsenal_catalog.launch_notice_groups_for_skus(['kame_x1', 'lorraine'])
        notice = arsenal_catalog.format_launch_notice(groups)

        assert groups == [
            {'title': 'Kame 高级集装箱系列', 'skus': ['kame_x1', 'kame_x3'], 'content': '5% 概率掉落 IX 级日本收藏中坦 Kame、金币、银币'},
            {'title': 'VIII Lorraine 40 t', 'sku': 'lorraine'},
        ]
        assert notice.startswith('【铁血军火库｜新品上架】'), notice
        assert 'Kame 高级集装箱系列' in notice, notice
        assert '- Kame 高级集装箱 x1：¥22' in notice, notice
        assert '- Kame 高级集装箱 x3：¥57' in notice, notice
        assert 'VIII Lorraine 40 t：¥47' in notice, notice
        assert '内容：VIII Lorraine 40 t、超大集装箱 x3。' in notice, notice
        assert notice.count('MEDIA:/tmp/kame.jpg') == 1, notice
        assert notice.count('MEDIA:/tmp/lorraine.jpg') == 1, notice


def test_arsenal_launch_notice_dedupes_identical_image_content_across_paths():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        root = Path(d)
        image_a = root / 'latest_tank_container_x1.png'
        image_b = root / 'latest_tank_container_x3.png'
        image_a.write_bytes(b'same-family-detail-image')
        image_b.write_bytes(b'same-family-detail-image')
        arsenal_catalog._write_json(
            arsenal_catalog.SHOP_FRONT_PATH,
            {
                'version': 1,
                'products': [
                    {
                        'sku': 'latest_tank_container_x1',
                        'name': '最新坦克集装箱 x1',
                        'category': 'container',
                        'series_key': '最新坦克集装箱',
                        'family_label': '最新坦克集装箱系列',
                        'base_price_cny': 25,
                        'status': 'available',
                        'image_paths': [str(image_a)],
                    },
                    {
                        'sku': 'latest_tank_container_x3',
                        'name': '最新坦克集装箱 x3',
                        'category': 'container',
                        'series_key': '最新坦克集装箱',
                        'family_label': '最新坦克集装箱系列',
                        'base_price_cny': 75,
                        'status': 'available',
                        'image_paths': [str(image_b)],
                    },
                ],
                'entries': [],
            },
        )

        groups = arsenal_catalog.launch_notice_groups_for_skus(['latest_tank_container_x1', 'latest_tank_container_x3'])
        notice = arsenal_catalog.format_launch_notice(groups)

        assert notice.count('MEDIA:') == 1, notice
        assert f'MEDIA:{image_a}' in notice, notice
        assert f'MEDIA:{image_b}' not in notice, notice


def test_arsenal_payment_discount_cap_is_five_cny():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls, available=150)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
            assert_handled(route('金币/金券'), '金币/金券')
            discount = assert_handled(route('1'), '请选择下单方式')
            assert '首单九折' not in discount, discount
            assert '最多可抵扣' not in discount, discount
            assert '预计实付' not in discount, discount
            custom_prompt = assert_handled(route('3'), '最多 50 功勋')
            custom_retry = assert_handled(route('abc'), '最多 50 功勋')
            payment = assert_handled(route('150'), '订单已创建')
            assert '应付：¥63' in payment, payment
            assert '功勋抵扣：50功勋 / ¥5' in payment, payment
            order = only_order()
            assert order['merit_used'] == 50
            assert order['discount_cny'] == 5.0
            assert order['payable_cny'] == 63.0


def test_first_order_discount_campaign_is_cancelled():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls, available=150)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
            assert_handled(route('金币/金券'), '金币/金券')
            discount = assert_handled(route('1'), '请选择下单方式')
            assert '首单九折' not in discount, discount
            assert '最多可抵扣' not in discount, discount
            assert '预计实付' not in discount, discount

            old_choice_reply = assert_handled(route('4'), '请选择下单方式')
            assert '首单九折' not in old_choice_reply, old_choice_reply
            assert not (arsenal_orders.load_orders().get('orders') or {})

            try:
                arsenal_orders.create_order(
                    '10001',
                    'LeonYellow',
                    'wotb_gold_8500',
                    50,
                    pricing_strategy=arsenal_orders.FIRST_ORDER_DISCOUNT_STRATEGY,
                )
            except arsenal_orders.ArsenalOrderError as exc:
                assert 'campaign cancelled' in str(exc), exc
            else:
                raise AssertionError('cancelled first order discount strategy accepted')

            assert arsenal_orders.product_first_order_discount_eligible(arsenal_catalog.get_product('wotb_gold_8500')) is True
            assert arsenal_orders.product_first_order_discount_eligible(arsenal_catalog.get_product('wotb_gold_30000')) is False

            arsenal_orders.create_merit_recharge_order('recharge-user', 'RechargeUser', 5)
            assert arsenal_orders.first_order_discount_available('recharge-user') is False
            pending_order = arsenal_orders.create_order('normal-user', 'NormalUser', 'wotb_gold_8500', 0)
            assert arsenal_orders.first_order_discount_available('normal-user') is False
            pending_order['status'] = 'completed'
            pending_order['completed_at'] = '2026-06-28T12:00:00+08:00'
            arsenal_orders.update_order(pending_order, 'test_completed_in_campaign')
            assert arsenal_orders.first_order_discount_available('normal-user') is False
            assert_handled(route('军火库', user_id='normal-user'), '铁血军火库')
            assert_handled(route('查看商品', user_id='normal-user'), '【铁血军火库｜精选商品】')
            assert_handled(route('金币/金券', user_id='normal-user'), '金币/金券')
            normal_discount = assert_handled(route('1', user_id='normal-user'), '请选择下单方式')
            assert '4. 首单九折购买' not in normal_discount, normal_discount
            try:
                arsenal_orders.create_order(
                    'normal-user',
                    'NormalUser',
                    'wotb_gold_8500',
                    0,
                    pricing_strategy=arsenal_orders.FIRST_ORDER_DISCOUNT_STRATEGY,
                )
            except arsenal_orders.ArsenalOrderError as exc:
                assert 'campaign cancelled' in str(exc), exc
            else:
                raise AssertionError('cancelled first order discount strategy accepted after completed product order')

            before_campaign = arsenal_orders.create_order('old-user', 'OldUser', 'wotb_gold_8500', 0)
            before_campaign['status'] = 'completed'
            before_campaign['completed_at'] = '2026-06-27T23:59:59+08:00'
            arsenal_orders.update_order(before_campaign, 'test_completed_before_campaign')
            assert arsenal_orders.first_order_discount_available('old-user') is False

            after_campaign = arsenal_orders.create_order('late-user', 'LateUser', 'wotb_gold_8500', 0)
            after_campaign['status'] = 'completed'
            after_campaign['completed_at'] = '2026-07-06T00:00:00+08:00'
            arsenal_orders.update_order(after_campaign, 'test_completed_after_campaign')
            assert arsenal_orders.first_order_discount_available('late-user') is False


def test_old_category_menu_is_removed_and_shortcuts_still_work():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        assert_handled(route('军火库'), '铁血军火库')
        reply = assert_handled(route('商品分类'), '【铁血军火库】')
        assert '请选择商品分类' not in reply, reply
        assert '当红爆款\n2. 优惠' not in reply, reply

        assert_handled(route('#'), '军团服务')
        limited = assert_handled(route('限时礼包'), '【限时礼包商品】')
        assert '当前没有可售商品' in limited, limited
        assert '功勋充值' not in limited, limited
        assert_handled(route('#'), '军团服务')
        assert_handled(route('功勋充值'), '【功勋充值】')


def test_hot_category_and_blitz_time_resource_catalog_entries():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'hot_exquisite',
                    'name': '绝妙的选择',
                    'category': 'hot',
                    'base_price_cny': 12,
                    'usd_price': 1.99,
                    'contents': ['5天高级账号', '500金币', '500,000银币'],
                    'status': 'available',
                    'price_currency': 'CNY',
                    'order_enabled': True,
                },
                {
                    'sku': 'hot_gold_reference',
                    'name': '丰厚优惠',
                    'category': 'hot',
                    'base_price_cny': 1000,
                    'contents': ['资源箱 x2', '250,000银币'],
                    'status': 'available',
                    'price_currency': 'gold',
                    'order_enabled': False,
                    'display_price_pending': True,
                    'display_in_catalog': True,
                },
                {
                    'sku': 'blitz_time',
                    'name': '畅爽时光',
                    'category': 'resource',
                    'base_price_cny': 12,
                    'usd_price': 1.99,
                    'contents': ['资源箱 x1', '1天高级账号'],
                    'status': 'available',
                    'price_currency': 'CNY',
                    'order_enabled': True,
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        hot = assert_handled(route('当红爆款'), '【当红爆款商品】')
        assert '丰厚优惠（资源箱 x2；250,000银币）｜待定' in hot, hot
        assert '绝妙的选择（5天高级账号；500金币；500,000银币）｜¥12' in hot, hot
        assert '功勋充值' not in hot, hot
        pending = assert_handled(route('2'), '当前报价待定')
        assert '丰厚优惠' in pending, pending

        rows = arsenal_catalog.list_products('resource')
        assert rows[0]['sku'] == 'blitz_time'
        assert rows[0]['usd_price'] == 1.99


def test_merit_recharge_fixed_and_custom_orders_complete_to_merit_grant():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            assert_handled(route('军火库'), '【铁血军火库】')
            menu = assert_handled(route('功勋充值'), '【功勋充值】')
            assert '汇率：1元 = 10功勋' in menu, menu
            assert '1. 5元（50功勋）' in menu, menu
            assert '5. 100元（1000功勋）' in menu, menu
            assert '6. 自定义充值' in menu, menu

            payment = assert_handled(route('2'), '订单已创建')
            assert '应付：¥10' in payment, payment
            assert '充值到账：100功勋' in payment, payment
            assert '功勋抵扣' not in payment, payment
            order = only_order()
            assert order['order_type'] == 'merit_recharge'
            assert order['merit_credit'] == 100
            assert order['wotb_account'] == {}

            declared = assert_handled(route('1', dry_run=False), '预计到账：100功勋')
            assert '请选择服务器' not in declared, declared
            session = arsenal_orders.get_session('10001') or {}
            assert session.get('step') == 'qqma_chat', session
            assert session.get('post_order_id') == order['order_id'], session
            assert calls['private'], calls
            assert '充值功勋：100' in calls['private'][0][1], calls['private'][0][1]

            completed = assert_handled(route(f"完成订单 {order['order_id']}", user_id='534612161'), '订单已完成')
            assert '登录账号' not in completed, completed
            assert '登录邮箱' not in completed, completed
            assert '邮箱凭据已清除' not in completed, completed
            assert calls['grants'] == [('10001', 100, f"铁血军火库功勋充值：{order['order_id']}", '534612161', 'arsenal_merit_recharge')]
            done = arsenal_orders.get_order(order['order_id'])
            assert done and done['status'] == 'completed'
            assert done['merit_credit_granted'] is True

        reset_paths(Path(d) / 'custom')
        calls.clear()
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            assert_handled(route('军火库'), '【铁血军火库】')
            assert_handled(route('功勋充值'), '【功勋充值】')
            assert_handled(route('6'), '请输入充值金额')
            custom_payment = assert_handled(route('37'), '充值到账：370功勋')
            assert '应付：¥37' in custom_payment, custom_payment

        reset_paths(Path(d) / 'direct')
        assert_handled(route('功勋充值'), '【功勋充值】')
        assert_handled(route('#'), '军团服务')
        assert_handled(route('限时礼包'), '【限时礼包商品】')


def test_merit_recharge_can_complete_after_processing_started():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            order = arsenal_orders.create_merit_recharge_order('10001', 'LeonYellow', 20)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')

            assert_handled(route(f'确认收款 {oid}', user_id='534612161'), '已确认收款')
            assert_handled(route(f'开始处理 {oid}', user_id='534612161'), '已标记开始处理')
            completed = assert_handled(route(f'完成订单 {oid}', user_id='534612161'), '功勋充值订单已完成并入账')
            assert 'order status cannot confirm payment' not in completed, completed

            done = arsenal_orders.get_order(oid)
            assert done and done['status'] == 'completed'
            assert done['merit_credit_granted'] is True
            assert calls['grants'] == [('10001', 200, f'铁血军火库功勋充值：{oid}', '534612161', 'arsenal_merit_recharge')]
            assert not calls.get('deducts'), calls


def test_order_creation_rejects_insufficient_steam_balance_without_writing_order():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        reset_paths(root)
        catalog = {
            'version': 1,
            'products': [
                {
                    'sku': 'wotb_usd_9539',
                    'name': '95.39 USD bundle',
                    'category': 'gold',
                    'base_price_cny': 680,
                    'usd_price': 95.39,
                    'status': 'available',
                }
            ],
        }
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps(catalog, ensure_ascii=False), encoding='utf-8')
        account = arsenal_steam_balance.load_account()
        account['balance_usd'] = 95.38
        arsenal_steam_balance.ACCOUNT_PATH.write_text(json.dumps(account, ensure_ascii=False), encoding='utf-8')

        arsenal_orders.set_session('10001', {'step': 'discount', 'sku': 'wotb_usd_9539'})
        with Patch(arsenal_orders, 'get_wallet', lambda _user_id: {'available': 0}):
            result = route('2', user_id='10001')

        assert result['action'] == 'arsenal_order_create_failed', result
        assert '当前库存不足' in result['reply'], result
        assert 'steam balance insufficient' not in result['reply'], result
        assert arsenal_orders.load_orders()['orders'] == {}


def test_order_creation_allows_price_equal_to_steam_balance():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        reset_paths(root)
        catalog = {
            'version': 1,
            'products': [
                {
                    'sku': 'wotb_usd_9538',
                    'name': '95.38 USD bundle',
                    'category': 'gold',
                    'base_price_cny': 680,
                    'usd_price': 95.38,
                    'status': 'available',
                }
            ],
        }
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps(catalog, ensure_ascii=False), encoding='utf-8')
        account = arsenal_steam_balance.load_account()
        account['balance_usd'] = 95.38
        arsenal_steam_balance.ACCOUNT_PATH.write_text(json.dumps(account, ensure_ascii=False), encoding='utf-8')

        with Patch(arsenal_orders, 'get_wallet', lambda _user_id: {'available': 0}):
            order = arsenal_orders.create_order('10001', 'NormalUser', 'wotb_usd_9538', 0)

        assert order['status'] == 'pending_pay'
        assert len(arsenal_orders.load_orders()['orders']) == 1


def test_completed_non_master_order_deducts_steam_balance_once():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        reset_paths(root)
        catalog = {
            'version': 1,
            'products': [
                {
                    'sku': 'wotb_usd_999',
                    'name': '9.99 USD bundle',
                    'category': 'gold',
                    'base_price_cny': 68,
                    'usd_price': 9.99,
                    'status': 'available',
                }
            ],
        }
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps(catalog, ensure_ascii=False), encoding='utf-8')
        arsenal_steam_balance.ensure_account()
        account = arsenal_steam_balance.load_account()
        account['balance_usd'] = 120.0
        arsenal_steam_balance.ACCOUNT_PATH.write_text(json.dumps(account, ensure_ascii=False), encoding='utf-8')

        with Patch(arsenal_orders, 'get_wallet', lambda _user_id: {'available': 0}):
            order = arsenal_orders.create_order('10001', 'NormalUser', 'wotb_usd_999', 0)
        arsenal_orders.confirm_payment(order['order_id'], '534612161')
        done = arsenal_orders.complete_order(order['order_id'], '534612161')

        assert done['steam_balance_debited_usd'] == 9.99
        assert done['steam_balance_after_usd'] == 110.01
        account = arsenal_steam_balance.load_account()
        assert account['balance_usd'] == 110.01
        assert len(account['ledger']) == 1

        again = arsenal_steam_balance.record_completed_order_debit(done, '534612161')
        assert again['reason'] == 'already_recorded'
        assert arsenal_steam_balance.load_account()['balance_usd'] == 110.01


def test_completed_master_order_is_steam_balance_exempt():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        reset_paths(root)
        catalog = {
            'version': 1,
            'products': [
                {
                    'sku': 'wotb_usd_599',
                    'name': '5.99 USD bundle',
                    'category': 'gold',
                    'base_price_cny': 38,
                    'usd_price': 5.99,
                    'status': 'available',
                }
            ],
        }
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps(catalog, ensure_ascii=False), encoding='utf-8')
        arsenal_steam_balance.ensure_account()
        account = arsenal_steam_balance.load_account()
        account['balance_usd'] = 0.0
        arsenal_steam_balance.ACCOUNT_PATH.write_text(json.dumps(account, ensure_ascii=False), encoding='utf-8')

        with Patch(arsenal_orders, 'get_wallet', lambda _user_id: {'available': 0}):
            order = arsenal_orders.create_order('534612161', 'LeonYellow', 'wotb_usd_599', 0)
        arsenal_orders.confirm_payment(order['order_id'], '534612161')
        done = arsenal_orders.complete_order(order['order_id'], '534612161')

        assert 'steam_balance_debited_usd' not in done
        assert arsenal_steam_balance.load_account()['balance_usd'] == 0.0


def test_master_notice_includes_next_order_commands():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        time_patch = Patch(
            ironblood_arsenal,
            'berlin_now',
            lambda: datetime(2026, 6, 29, 13, 0, tzinfo=ZoneInfo('Europe/Berlin')),
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, time_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_gold_8500', 0)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')
            arsenal_orders.set_account_field(oid, '10001', 'server', 'asia')
            arsenal_orders.set_session('10001', {'step': 'collect_credentials', 'order_id': oid})
            result = route('leon@example.com\nsecret-password', dry_run=False)
            assert result.get('action') == 'arsenal_credentials_submitted'
            assert calls['private'], calls
            notice = calls['private'][0][1]
            assert 'master可用指令：' in notice, notice
            assert f'确认收款 {oid}' in notice, notice
            assert f'开始处理 {oid}' in notice, notice
            assert f'完成订单 {oid}' in notice, notice
            assert notice.count('master可用指令：') == 1, notice
            assert '完成订单 <订单号>' not in notice, notice


def test_master_confirm_generates_qqma_dispatch_json_for_usd_product():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        reset_paths(root)
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [{
                'sku': 'wotb_usd_test',
                'name': '进阶战令',
                'category': 'discount',
                'base_price_cny': 38,
                'usd_price': 6.99,
                'status': 'available',
                'order_enabled': True,
            }],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        runner_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_runner_launcher,
            'start_autonomous_login_runner',
            lambda dispatch, *, operator_user_id: {'started': True, 'pid': 123, 'mode': 'autonomous_login_bootstrap'},
        )
        initial_fact_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_dispatcher,
            '_main_control_initial_screenshot_source_fact',
            lambda _dispatch: {
                'type': 'qq_chat_image_path',
                'path': '/tmp/recharge-first.png',
                'name': 'recharge-first.png',
                'mimeType': 'image/png',
                'mime_type': 'image/png',
                'source': 'qqma_recharge_dispatch_initial_screenshot',
                'image_context': 'current_user_message',
                'page_type': 'waiting_for_judgment',
            },
        )
        persistent_submit_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_dispatcher,
            'submit_recharge_dispatch',
            lambda dispatch, *, operator_user_id, runner_info: {
                'submitted': True,
                'session_key': f"agent:qqmanageragent:recharge:{dispatch['source_order_id']}",
                'run_id': 'run-test',
                'reason': 'submitted_to_qqma_session',
            },
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, runner_patch, initial_fact_patch, persistent_submit_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_usd_test', 0)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')
            arsenal_orders.set_account_field(oid, '10001', 'server', 'asia')
            arsenal_orders.set_login_credentials(oid, '10001', 'leon@example.com', 'secret-password')

            reply = assert_handled(route(f'确认收款 {oid}', user_id='534612161', dry_run=False), 'QQMA派发JSON已生成')
            assert f'qqma-recharge-{oid}' in reply, reply
            assert '订单入口会并行启动 runner 自主链路，并提交 QQMA runner-monitor 介入会话。' in reply, reply
            assert 'QQMA介入会话已提交' in reply, reply
            assert 'runner 自主完整代充链路已启动：pid=123' in reply, reply
            repeated = arsenal_orders.create_qqma_recharge_dispatch(
                oid,
                '534612161',
                flow_mode=ironblood_arsenal.qqma_recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW,
            )
            assert repeated['task_id'] == f'qqma-recharge-{oid}'
            rows = arsenal_orders.QQMA_DISPATCHES_PATH.read_text(encoding='utf-8').splitlines()
            assert len(rows) == 1, rows
            envelope = json.loads(rows[0])
            dispatch = envelope['dispatch_json']
            assert envelope['event_type'] == 'qqma_recharge_dispatch_ready'
            assert dispatch['source_order_id'] == oid
            assert dispatch['product_category'] == 'discount'
            assert dispatch['ingame_shop_category_hint'] == 'discount'
            assert dispatch['shop_category_candidates'] == ['discount']
            assert dispatch['store_entry_hint'] == 'top_right_shop_cart'
            assert dispatch['payment_confirmation']['required_master_reply'] == f'确认收款 {oid}'
            assert dispatch['order_authorization']['authorized'] is True
            assert dispatch['final_purchase_execution']['authorized'] is True
            assert dispatch['final_purchase_execution']['mode'] == 'live'
            assert dispatch['final_purchase_execution'].get('skip_click_execution') is not True
            assert dispatch['username_secret_ref'] == f'arsenal_order:{oid}:login_account'
            assert dispatch['password_secret_ref'] == f'arsenal_order:{oid}:password_ciphertext'
            control = dispatch['qqma_runner_control']
            assert control['owner'] == 'QQMA recharge skill'
            assert control['controller'] == 'QQMA recharge session'
            assert control['runner_role'] == 'login_preparer_and_tool_host'
            assert control['controller_mode'] == 'qqma_runner_monitor'
            assert control['payment_gate_policy'] == 'runner_local_first_with_qqma_intervention_payment_gate'
            assert control['decision_sla_seconds'] == 15
            assert 'stale_event_seconds' not in control
            assert control['scroll_policy']['shop_page_wheel_delta'] == -1800
            assert control['scroll_policy']['payment_page_scrolling'] == 'runner_first_reveal_then_optional_qqma_bounded_followup_scroll'
            assert 'scroll_store' in control['scroll_policy']['wheel_delta_required_for']
            assert control['scroll_policy']['precise_scroll_override'] == 'agent_decision.precise_scroll=true'
            assert str(control['command_history_dir']).endswith(f'qqma-recharge-{oid}_command_history')
            assert str(control['intervention_report_path']).endswith(f'qqma-recharge-{oid}_intervention_report.json')
            assert 'steam_authorize_button_visible' in control['terminal_requirements']
            assert 'steam_authorize_button_clicked_only_after_qqma_dual_signal_confirmation' in control['terminal_requirements']
            assert 'verified_logout_after_purchase_attempt' in control['terminal_requirements']
            assert 'continue_to_shop' not in control['allowed_commands']
            assert 'scroll_store' in control['allowed_commands']
            assert 'select_product' in control['allowed_commands']
            assert 'select_product_variant' in control['allowed_commands']
            assert 'start_login_runner' not in control['allowed_commands']
            assert 'observe_page' not in control['allowed_commands']
            assert 'confirm_steam_payment' not in control['allowed_commands']
            assert control['command_contract']['schema_version'] == 'qqma_bottleneck_intervention_tool_contract_v1'
            assert 'select_product' in control['command_contract']['agent_decision_required_for']
            assert 'select_product_variant' in control['command_contract']['agent_decision_required_for']
            assert 'select_product' in control['command_contract']['geometry_required_for']
            assert 'select_product' in control['command_contract']['target_product_name_required_for']
            assert control['command_contract']['runner_internal_commands'] == []
            assert str(control['event_path']).endswith(f'qqma-recharge-{oid}_runner_event.json')
            assert str(control['flow_state_path']).endswith(f'qqma-recharge-{oid}_flow_state.json')
            assert str(control['event_path']).startswith(str(ROOT / 'artifacts/qqma_recharge_runs'))
            assert 'b11_front_owner' not in str(control['event_path'])
            assert str(control['purchase_planner_script']).endswith('scripts/steam_wotb_purchase_planner.py')
            assert str(control['purchase_planner_script']).startswith(str(ROOT / 'scripts'))
            assert 'b11_front_owner' not in str(control['purchase_planner_script'])
            assert (ROOT / 'scripts/steam_wotb_store_page_runner.py').exists()
            assert (ROOT / 'scripts/steam_wotb_capture_sample.py').exists()
            assert (ROOT / 'scripts/steam_wotb_safe_action_plan.py').exists()
            assert (ROOT / 'scripts/steam_wotb_screen_recognizer.py').exists()


def test_limited_bundle_catalog_category_is_not_ingame_rail_hint():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'limited_without_rail_hint',
                    'name': '跨栏目限时礼包',
                    'category': 'limited_bundle',
                    'base_price_cny': 68,
                    'usd_price': 9.99,
                    'contents': ['限时商品'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'strangers_with_container_hint',
                    'name': '陌生人小队',
                    'category': 'limited_bundle',
                    'ingame_shop_category_hint': 'container',
                    'base_price_cny': 181,
                    'usd_price': 34.99,
                    'contents': ['幸运集装箱组合'],
                    'status': 'available',
                    'order_enabled': True,
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            limited = arsenal_orders.create_order('10001', 'LeonYellow', 'limited_without_rail_hint', 0)
            arsenal_orders.set_account_field(limited['order_id'], '10001', 'server', 'asia')
            arsenal_orders.set_login_credentials(limited['order_id'], '10001', 'leon@example.com', 'secret-password')
            arsenal_orders.confirm_payment(limited['order_id'], '534612161')
            limited_dispatch = arsenal_orders.create_qqma_recharge_dispatch(limited['order_id'], '534612161')

            strangers = arsenal_orders.create_order('10001', 'LeonYellow', 'strangers_with_container_hint', 0)
            arsenal_orders.set_account_field(strangers['order_id'], '10001', 'server', 'asia')
            arsenal_orders.set_login_credentials(strangers['order_id'], '10001', 'leon@example.com', 'secret-password')
            arsenal_orders.confirm_payment(strangers['order_id'], '534612161')
            strangers_dispatch = arsenal_orders.create_qqma_recharge_dispatch(strangers['order_id'], '534612161')

        assert limited_dispatch['product_category'] == 'limited_bundle'
        assert limited_dispatch['ingame_shop_category_hint'] == ''
        assert strangers_dispatch['product_category'] == 'container'
        assert strangers_dispatch['ingame_shop_category_hint'] == 'container'


def test_qqma_recharge_dispatch_includes_shop_category_candidates_from_catalog():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [{
                'sku': 'discount_container_bundle',
                'name': '跨栏集装箱礼包',
                'category': 'discount',
                'shop_category_candidates': ['discount', 'container'],
                'base_price_cny': 68,
                'usd_price': 9.99,
                'status': 'available',
                'order_enabled': True,
            }],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'discount_container_bundle', 0)
            arsenal_orders.set_account_field(order['order_id'], '10001', 'server', 'asia')
            arsenal_orders.set_login_credentials(order['order_id'], '10001', 'leon@example.com', 'secret-password')
            arsenal_orders.confirm_payment(order['order_id'], '534612161')
            dispatch = arsenal_orders.create_qqma_recharge_dispatch(order['order_id'], '534612161')

    assert dispatch['product_category'] == 'discount'
    assert dispatch['ingame_shop_category_hint'] == 'discount'
    assert dispatch['shop_category_candidates'] == ['discount', 'container']


def test_qqma_recharge_dispatch_does_not_reuse_legacy_dispatch_without_category_candidates():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [{
                'sku': 'lorraine_legacy_dispatch',
                'name': 'VIII Lorraine 40 t',
                'category': 'discount',
                'base_price_cny': 47,
                'usd_price': 8.99,
                'status': 'available',
                'order_enabled': True,
            }],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'lorraine_legacy_dispatch', 0)
            arsenal_orders.set_account_field(order['order_id'], '10001', 'server', 'asia')
            arsenal_orders.set_login_credentials(order['order_id'], '10001', 'leon@example.com', 'secret-password')
            arsenal_orders.confirm_payment(order['order_id'], '534612161')
            legacy = {
                'event_type': 'qqma_recharge_dispatch_ready',
                'order_id': order['order_id'],
                'operator_user_id': '534612161',
                'dispatch_json': {
                    'task_id': f"qqma-recharge-{order['order_id']}",
                    'source_order_id': order['order_id'],
                    'recharge_flow_mode': 'autonomous_full_recharge_flow',
                    'final_purchase_execution': {'authorized': True, 'mode': 'live'},
                    'ingame_shop_category_hint': 'discount',
                },
                'created_at': arsenal_orders.beijing_iso(),
            }
            arsenal_orders.QQMA_DISPATCHES_PATH.write_text(json.dumps(legacy, ensure_ascii=False) + '\n', encoding='utf-8')
            dispatch = arsenal_orders.create_qqma_recharge_dispatch(order['order_id'], '534612161')
            rows = arsenal_orders.QQMA_DISPATCHES_PATH.read_text(encoding='utf-8').splitlines()

    assert dispatch['shop_category_candidates'] == ['discount']
    assert len(rows) == 2


def test_push_tagged_product_uses_garage_promo_entry():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [{
                'sku': 'push_extended_pass',
                'name': '扩展战令（Sierra Picada）',
                'category': 'discount',
                'ingame_shop_category_hint': 'push',
                'backend_tags': ['推送'],
                'base_price_cny': 104,
                'usd_price': 19.99,
                'status': 'available',
                'order_enabled': True,
            }],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'push_extended_pass', 0)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')
            arsenal_orders.set_account_field(oid, '10001', 'server', 'asia')
            arsenal_orders.set_login_credentials(oid, '10001', 'leon@example.com', 'secret-password')
            arsenal_orders.confirm_payment(oid, '534612161', 'paid')

            dispatch = arsenal_orders.create_qqma_recharge_dispatch(oid, '534612161')

    assert dispatch['product_category'] == 'push'
    assert dispatch['ingame_shop_category_hint'] == 'push'
    assert dispatch['store_entry_hint'] == 'garage_right_promo_panel'


def test_qqma_recharge_dispatch_includes_product_family_from_catalog():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'advanced_pass',
                    'name': '进阶战令（Sierra Picada）',
                    'category': 'discount',
                    'family_key': 'sierra_picada_battle_order',
                    'family_label': 'Sierra Picada 战令',
                    'base_price_cny': 58,
                    'usd_price': 9.99,
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'extended_pass',
                    'name': '扩展战令（Sierra Picada）',
                    'category': 'discount',
                    'family_key': 'sierra_picada_battle_order',
                    'family_label': 'Sierra Picada 战令',
                    'base_price_cny': 88,
                    'usd_price': 14.99,
                    'status': 'available',
                    'order_enabled': True,
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'advanced_pass', 0)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')
            arsenal_orders.set_account_field(oid, '10001', 'server', 'asia')
            arsenal_orders.set_login_credentials(oid, '10001', 'leon@example.com', 'secret-password')
            arsenal_orders.confirm_payment(oid, '534612161', 'paid')

            dispatch = arsenal_orders.create_qqma_recharge_dispatch(oid, '534612161')

    assert dispatch['product_family'] == {
        'key': 'family:sierra_picada_battle_order',
        'label': 'Sierra Picada 战令',
        'members': ['进阶战令（Sierra Picada）', '扩展战令（Sierra Picada）'],
    }


def test_shop_front_perfect_offer_keeps_push_entry_contract():
    with tempfile.TemporaryDirectory() as d:
        shop_front_path = Path(d) / 'shop_front.json'
        payload = {
            'version': 1,
            'products': [{
                'sku': 'wotb_ingame_discount_the_perfect_offer_usd_20260713',
                'name': 'The Perfect Offer',
                'category': 'discount',
                'backend_tags': ['推送'],
                'ingame_shop_category_hint': 'push',
                'store_entry_hint': 'garage_right_promo_panel',
                'usd_price': 16.99,
                'base_price_cny': 87,
                'status': 'available',
                'order_enabled': True,
            }],
            'entries': [{
                'type': 'product',
                'slot': 1,
                'sku': 'wotb_ingame_discount_the_perfect_offer_usd_20260713',
            }],
        }
        shop_front_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        with Patch(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front_path):
            payload = arsenal_catalog.shop_front_config()
            product = arsenal_catalog.get_product('wotb_ingame_discount_the_perfect_offer_usd_20260713')

        assert product is not None
    assert product['name'] == 'The Perfect Offer'
    assert product['category'] == 'discount'
    assert product['backend_tags'] == ['推送']
    assert product['ingame_shop_category_hint'] == 'push'
    assert product['store_entry_hint'] == 'garage_right_promo_panel'
    assert product['usd_price'] == 16.99
    assert any(
        str(entry.get('sku') or '') == 'wotb_ingame_discount_the_perfect_offer_usd_20260713'
        or 'wotb_ingame_discount_the_perfect_offer_usd_20260713' in (entry.get('skus') or [])
        for entry in payload.get('entries', [])
        if isinstance(entry, dict)
    )


def test_qqma_recharge_prompt_makes_qqma_monitor_autonomous_runner():
    captured: dict[str, object] = {}

    def fake_generate_reply(payload, timeout_seconds=8):
        captured['content'] = str(payload.get('content') or '')
        captured['session_key'] = str(payload.get('persistent_session_key') or '')
        captured['persistent_submit_only'] = payload.get('persistent_submit_only')
        captured['timeout_seconds'] = timeout_seconds
        return {'run_id': 'sync-run-1', 'session_key': captured['session_key']}

    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': '进阶战令',
        'product_category': 'gold',
        'ingame_shop_category_hint': 'discount',
        'shop_category_candidates': ['discount', 'gold'],
        'product_family': {
            'key': 'family:sierra_picada_battle_order',
            'label': 'Sierra Picada 战令',
            'members': ['扩展战令（Sierra Picada）', '进阶战令（Sierra Picada）'],
        },
        'store_entry_hint': 'gold_balance_plus',
        'max_usd_price': '6.99',
        'qqma_runner_control': {
            'event_path': '/tmp/ARMTEST_runner_event.json',
            'command_path': '/tmp/ARMTEST_qqma_command.json',
            'intervention_report_path': '/tmp/ARMTEST_intervention_report.json',
            'flow_state_path': '/tmp/ARMTEST_flow_state.json',
            'purchase_planner_script': '/repo/scripts/steam_wotb_purchase_planner.py',
            'allowed_commands': ['advance_runner', 'select_product', 'select_product_variant'],
        },
    }
    from alyx_interaction_runtime.app import model_backend

    with Patch(model_backend, 'generate_reply', fake_generate_reply):
        result = qqma_recharge_dispatcher.submit_recharge_dispatch(dispatch, operator_user_id='534612161', runner_info={'started': True, 'pid': 123})

    assert result['submitted'] is True
    assert result['session_key'] == 'agent:qqmanageragent:recharge:ARMTEST'
    assert captured['session_key'] == 'agent:qqmanageragent:recharge:ARMTEST'
    assert captured['persistent_submit_only'] is True
    assert captured['timeout_seconds'] == qqma_recharge_dispatcher.RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS
    content = captured['content']
    assert '唯一会话：订单入口已启动 runner' in content, content
    assert f"tool_script: {ROOT / 'scripts' / 'qqma_recharge_tool.py'}" in content, content
    assert f'调用：{qqma_recharge_dispatcher.RECHARGE_TOOL_COMMAND_TEMPLATE}，stdin JSON。' in content, content
    assert 'tool_names: observe_page' not in content, content
    assert 'tool_names: start_login_runner' not in content, content
    assert '第一步必须调用 start_login_runner' not in content, content
    assert '默认只监控' in content, content
    assert 'status=needs_qqma_intervention' in content, content
    assert 'product_category:' not in content, content
    assert 'ingame_shop_category_hint: discount' in content, content
    assert "shop_category_candidates: ['discount', 'gold']" in content, content
    assert 'product_family: Sierra Picada 战令 => 扩展战令（Sierra Picada）, 进阶战令（Sierra Picada）' in content, content
    assert 'store_entry_hint: gold_balance_plus' in content, content
    assert 'runner 本地 OCR/视觉自主推进' in content, content
    assert 'skip_click_execution=true 后只允许 logout_account' not in content, content
    assert '提取 USD 候选' not in content, content
    assert content.count('DISPLAY/WAYLAND') == 0, content
    assert 'confirm_payment' not in content, content
    assert 'flow_state_path' not in content, content
    assert 'terminal report 出现后停止本单' in content, content
    assert '不要向 QQ 端输出内部状态' not in content, content
    assert 'qqma_task_accepted_runner_owned' not in content, content
    assert 'awaiting_runner_event' not in content, content
    assert content.count('## 内部工具') == 0, content
    assert content.count('## 决策') == 0, content
    assert len(content) < 2600, content


def test_qqma_runner_command_validation_blocks_payment_and_mismatched_order():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
    }
    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'confirm_steam_payment',
        'reason': 'bad',
    }, dispatch)
    assert not ok
    assert any('forbidden' in blocker for blocker in blockers), blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'OTHER',
        'action': 'abort_with_report',
        'reason': 'operator review',
    }, dispatch)
    assert not ok
    assert 'source_order_id does not match dispatch' in blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'continue_to_shop',
        'reason': 'open shop from current screenshot',
    }, dispatch)
    assert not ok
    assert 'action is not allowed: continue_to_shop' in blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'submit_login_controls',
        'reason': 'agent verified login field coordinates from screenshot',
    }, dispatch)
    assert not ok
    assert 'action is not allowed: submit_login_controls' in blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'submit_login_controls',
        'reason': 'agent verified login field coordinates from screenshot',
        'agent_decision': {
            'page_type': 'login_page',
            'email_point': [1302, 711],
            'password_point': [1279, 791],
            'login_button_point': [1279, 871],
        },
    }, dispatch)
    assert not ok
    assert 'action is not allowed: submit_login_controls' in blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'select_product',
        'reason': 'select verified card',
        'agent_decision': {'page_type': 'shop_page', 'relative_point': [500, 850]},
    }, {'task_id': 'qqma-recharge-ARMTEST', 'source_order_id': 'ARMTEST', 'target_product_name': '500金币'})
    assert not ok
    assert 'target_product_name is required for select_product' in blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'finalize_purchase_success',
        'reason': 'purchase success observed after logout',
    }, dispatch)
    assert not ok
    assert 'action is not allowed: finalize_purchase_success' in blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'finalize_purchase_success',
        'reason': 'purchase success observed after logout',
        'purchase_success_evidence': {'summary': 'Steam returned purchase complete and WOTB account was disconnected'},
    }, dispatch)
    assert not ok
    assert 'action is not allowed: finalize_purchase_success' in blockers


def test_login_worker_has_no_command_path_wait_loop():
    assert not hasattr(qqma_recharge_login_worker, '_wait_for_qqma_command')


def test_login_worker_preserves_new_resume_command_on_startup():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'command': root / 'command.json',
            'event': root / 'event.json',
            'intervention_report': root / 'intervention.json',
        }
        paths['event'].write_text('{}', encoding='utf-8')
        paths['intervention_report'].write_text('{}', encoding='utf-8')
        paths['command'].write_text(json.dumps({
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'action': 'abort_with_report',
            'reason': 'operator already inspected current blocker',
        }), encoding='utf-8')

        base = 1_800_000_000
        os.utime(paths['event'], (base, base))
        os.utime(paths['intervention_report'], (base + 1, base + 1))
        os.utime(paths['command'], (base + 2, base + 2))

        assert qqma_recharge_login_worker._startup_command_is_resumable(dispatch, paths)


def test_login_worker_rejects_old_resume_command_on_startup():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'command': root / 'command.json',
            'event': root / 'event.json',
            'intervention_report': root / 'intervention.json',
        }
        paths['event'].write_text('{}', encoding='utf-8')
        paths['intervention_report'].write_text('{}', encoding='utf-8')
        paths['command'].write_text(json.dumps({
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'action': 'abort_with_report',
            'reason': 'older than latest runner context',
        }), encoding='utf-8')

        base = 1_800_000_000
        os.utime(paths['command'], (base, base))
        os.utime(paths['event'], (base + 1, base + 1))
        os.utime(paths['intervention_report'], (base + 2, base + 2))

        assert not qqma_recharge_login_worker._startup_command_is_resumable(dispatch, paths)


def test_login_worker_requires_logout_before_abort_terminal():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
    }
    command = {
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'abort_with_report',
        'reason': 'target USD price not found',
        'report': {'summary': 'no USD dual signal'},
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {'event': root / 'event.json', 'command': root / 'command.json'}
        result = qqma_recharge_login_worker._execute_command(dispatch, paths, command)

        assert result['status'] == 'aborted_by_qqma'
        assert qqma_recharge_login_worker._is_terminal_command_result(result)


def test_login_worker_aborted_by_qqma_keeps_order_for_manual_handoff_after_logout():
    notified: list[tuple[str, str, str]] = []
    original_get_order = qqma_recharge_login_worker.arsenal_orders.get_order
    original_cancel_order = qqma_recharge_login_worker.arsenal_orders.cancel_order
    original_notify_masters = qqma_recharge_login_worker._notify_masters
    qqma_recharge_login_worker.arsenal_orders.get_order = lambda _order_id: {'order_id': 'ARMTEST', 'status': 'processing'}
    qqma_recharge_login_worker.arsenal_orders.cancel_order = (
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('abort handoff must not cancel order'))
    )
    qqma_recharge_login_worker._notify_masters = (
        lambda text, order_id='', source='': notified.append((text, order_id, source)) or [{'ok': True}]
    )
    try:
        dispatch = {
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'operator_user_id': '534612161',
        }
        command = {
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'action': 'abort_with_report',
            'reason': 'wrong offer boundary',
            'report': {'reason': 'wrong offer boundary after verified logout'},
        }
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            paths = {'event': root / 'event.json', 'command': root / 'command.json'}
            qqma_recharge_login_worker._logout_marker_path(paths).write_text(
                json.dumps({'status': 'store_page_action_executed', 'action': 'logout_account', 'verified_logout': True}),
                encoding='utf-8',
            )
            result = qqma_recharge_login_worker._execute_command(dispatch, paths, command)
    finally:
        qqma_recharge_login_worker.arsenal_orders.get_order = original_get_order
        qqma_recharge_login_worker.arsenal_orders.cancel_order = original_cancel_order
        qqma_recharge_login_worker._notify_masters = original_notify_masters

    assert result['status'] == 'aborted_by_qqma'
    assert result['order_status'] == 'processing'
    assert result['manual_handoff_required'] is True
    assert not notified
    assert result['notification_owner'] == 'air_lifecycle'
    assert 'next_queue_dispatch' not in result


def test_login_worker_suppresses_missing_order_abort_handoff_notification():
    notified: list[tuple[str, str, str]] = []
    original_get_order = qqma_recharge_login_worker.arsenal_orders.get_order
    original_notify_masters = qqma_recharge_login_worker._notify_masters
    qqma_recharge_login_worker.arsenal_orders.get_order = lambda _order_id: None
    qqma_recharge_login_worker._notify_masters = (
        lambda text, order_id='', source='': notified.append((text, order_id, source)) or [{'ok': True}]
    )
    try:
        dispatch = {
            'task_id': 'qqma-recharge-ARMSTALE',
            'source_order_id': 'ARMSTALE',
            'operator_user_id': '534612161',
        }
        command = {
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMSTALE',
            'source_order_id': 'ARMSTALE',
            'action': 'abort_with_report',
            'reason': 'stale tool-loop action',
            'report': {'reason': 'order missing from store'},
        }
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            paths = {'event': root / 'event.json', 'command': root / 'command.json'}
            qqma_recharge_login_worker._logout_marker_path(paths).write_text(
                json.dumps({'status': 'store_page_action_executed', 'action': 'logout_account', 'verified_logout': True}),
                encoding='utf-8',
            )
            result = qqma_recharge_login_worker._execute_command(dispatch, paths, command)
    finally:
        qqma_recharge_login_worker.arsenal_orders.get_order = original_get_order
        qqma_recharge_login_worker._notify_masters = original_notify_masters

    assert result['status'] == 'aborted_by_qqma'
    assert result['stale_order_missing'] is True
    assert result['manual_handoff_required'] is False
    assert result['master_notifications'] == []
    assert not notified


def test_login_worker_treats_missing_validation_order_abort_as_non_stale():
    notified: list[tuple[str, str, str]] = []
    original_get_order = qqma_recharge_login_worker.arsenal_orders.get_order
    original_notify_masters = qqma_recharge_login_worker._notify_masters
    qqma_recharge_login_worker.arsenal_orders.get_order = lambda _order_id: None
    qqma_recharge_login_worker._notify_masters = (
        lambda text, order_id='', source='': notified.append((text, order_id, source)) or [{'ok': True}]
    )
    try:
        dispatch = {
            'task_id': 'qqma-recharge-ARMVALTEST',
            'source_order_id': 'ARMVALTEST',
            'operator_user_id': '534612161',
            'credential_resolution': {'owner': 'validation_runtime_encrypted'},
        }
        command = {
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMVALTEST',
            'source_order_id': 'ARMVALTEST',
            'action': 'abort_with_report',
            'reason': 'validation runner terminal cleanup',
            'report': {'reason': 'runner reached terminal state'},
        }
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            paths = {'event': root / 'event.json', 'command': root / 'command.json'}
            qqma_recharge_login_worker._logout_marker_path(paths).write_text(
                json.dumps({'status': 'store_page_action_executed', 'action': 'logout_account', 'verified_logout': True}),
                encoding='utf-8',
            )
            result = qqma_recharge_login_worker._execute_command(dispatch, paths, command)
    finally:
        qqma_recharge_login_worker.arsenal_orders.get_order = original_get_order
        qqma_recharge_login_worker._notify_masters = original_notify_masters

    assert result['status'] == 'aborted_by_qqma'
    assert result['validation_dispatch_without_order'] is True
    assert result['stale_order_missing'] is False
    assert result['manual_handoff_required'] is False
    assert result['master_notifications'] == []
    assert result['reason'] == 'validation runner terminal cleanup'
    assert 'validation_runtime_encrypted dispatch has no persistent order record' in result['order_lifecycle_note']
    assert not notified


def test_login_worker_suppresses_terminal_order_abort_handoff_notification():
    notified: list[tuple[str, str, str]] = []
    original_get_order = qqma_recharge_login_worker.arsenal_orders.get_order
    original_notify_masters = qqma_recharge_login_worker._notify_masters
    qqma_recharge_login_worker.arsenal_orders.get_order = lambda _order_id: {'order_id': 'ARMCANCELLED', 'status': 'cancelled'}
    qqma_recharge_login_worker._notify_masters = (
        lambda text, order_id='', source='': notified.append((text, order_id, source)) or [{'ok': True}]
    )
    try:
        dispatch = {
            'task_id': 'qqma-recharge-ARMCANCELLED',
            'source_order_id': 'ARMCANCELLED',
            'operator_user_id': '534612161',
        }
        command = {
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMCANCELLED',
            'source_order_id': 'ARMCANCELLED',
            'action': 'abort_with_report',
            'reason': 'stale tool-loop action',
            'report': {'reason': 'order was already cancelled'},
        }
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            paths = {'event': root / 'event.json', 'command': root / 'command.json'}
            qqma_recharge_login_worker._logout_marker_path(paths).write_text(
                json.dumps({'status': 'store_page_action_executed', 'action': 'logout_account', 'verified_logout': True}),
                encoding='utf-8',
            )
            result = qqma_recharge_login_worker._execute_command(dispatch, paths, command)
    finally:
        qqma_recharge_login_worker.arsenal_orders.get_order = original_get_order
        qqma_recharge_login_worker._notify_masters = original_notify_masters

    assert result['status'] == 'aborted_by_qqma'
    assert result['non_actionable_order_status'] == 'cancelled'
    assert result['manual_handoff_required'] is False
    assert result['master_notifications'] == []
    assert not notified


def test_login_worker_abort_terminal_does_not_require_logout_marker():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
    }
    command = {
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'abort_with_report',
        'reason': 'stop test',
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {'event': root / 'event.json', 'command': root / 'command.json'}
        marker = qqma_recharge_login_worker._logout_marker_path(paths)
        marker.write_text(json.dumps({'status': 'store_page_action_executed', 'action': 'logout_account', 'verified_logout': False}), encoding='utf-8')

        result = qqma_recharge_login_worker._execute_command(dispatch, paths, command)

    assert result['status'] == 'aborted_by_qqma'


def test_login_worker_logout_capture_requires_login_page_visual():
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        login_path = root / 'login.png'
        login = Image.new('RGB', (1298, 1007), (70, 65, 55))
        draw = ImageDraw.Draw(login)
        draw.rectangle([421, 423, 876, 483], fill=(45, 45, 45))
        draw.rectangle([421, 503, 876, 563], fill=(42, 42, 42))
        draw.rectangle([421, 583, 876, 643], fill=(43, 165, 42))
        login.save(login_path)

        steam_path = root / 'steam_checkout.png'
        steam = Image.new('RGB', (1298, 1007), (5, 6, 8))
        draw = ImageDraw.Draw(steam)
        draw.rectangle([168, 158, 1128, 878], fill=(28, 42, 58))
        draw.rectangle([168, 202, 1128, 241], fill=(20, 28, 38))
        draw.line([40, 65, 60, 85], fill=(235, 235, 235), width=4)
        draw.line([60, 65, 40, 85], fill=(235, 235, 235), width=4)
        steam.save(steam_path)

        assert qqma_recharge_login_worker._logout_capture_verified({'post_action_capture': {'screenshot_path': str(login_path)}}) is True
        assert qqma_recharge_login_worker._logout_capture_verified({'post_action_capture': {'screenshot_path': str(steam_path)}}) is False


def test_login_worker_requires_logout_before_purchase_success_terminal():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
    }
    command = {
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'finalize_purchase_success',
        'reason': 'purchase success observed',
        'purchase_success_evidence': {'summary': 'Steam purchase succeeded'},
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {'event': root / 'event.json', 'command': root / 'command.json'}
        result = qqma_recharge_login_worker._execute_command(dispatch, paths, command)

    assert result['status'] == 'logout_required_before_terminal'
    assert result['preferred_tool'] == 'logout_account'
    assert result['pending_terminal_status'] == qqma_recharge_login_worker.TERMINAL_PURCHASE_COMPLETED_STATUS


def test_login_worker_consumes_store_command_with_agent_decision():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
    }
    calls: list[dict] = []

    def fake_store_page_action(paths, command_path):
        calls.append({
            'paths': {key: str(value) for key, value in paths.items()},
            'command_path': str(command_path),
        })
        return type('Result', (), {
            'returncode': 0,
            'stdout': '{"ok": true, "action": "continue_to_shop"}',
            'stderr': '',
        })()

    def fake_capture(paths):
        return type('Result', (), {
            'returncode': 0,
            'stdout': '{"metadata_path": "/tmp/current.json", "image_path": "/tmp/current.png", "page_type": "shop_page"}',
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'dispatch': root / 'dispatch.json',
            'command': root / 'command.json',
            'command_history': root / 'command_history',
            'event': root / 'event.json',
            'flow_state': root / 'flow_state.json',
        }
        paths['dispatch'].write_text(json.dumps(dispatch), encoding='utf-8')
        command = {
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'target_product_name': '500金币',
            'action': 'continue_to_shop',
            'reason': 'move to shop',
            'agent_decision': {
                'page_type': 'lobby_page',
                'relative_point': [1728, 98],
                'reason': 'green cart visible in current screenshot',
            },
        }
        command_path = paths['command_history'] / 'continue_to_shop.json'
        paths['command_history'].mkdir()
        command_path.write_text(json.dumps(command), encoding='utf-8')
        with Patch(qqma_recharge_login_worker, '_run_windows_store_page_action', fake_store_page_action), \
             Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, 'POST_ACTION_CAPTURE_DELAY_SECONDS', 0):
            result = qqma_recharge_login_worker._execute_command(dispatch, paths, command, command_path=command_path)
        assert result['status'] == 'store_page_action_executed'
        assert result['action'] == 'continue_to_shop'
        assert result['post_action_capture']['page_type'] == 'shop_page'
        assert calls and calls[0]['command_path'].endswith('continue_to_shop.json')


def test_login_worker_detects_shop_cart_point_from_current_window_size():
    from PIL import Image

    with tempfile.TemporaryDirectory() as d:
        image_path = Path(d) / 'lobby.png'
        image = Image.new('RGB', (1298, 1007), (20, 20, 20))
        for x in range(1120, 1160):
            for y in range(42, 75):
                image.putpixel((x, y), (20, 190, 35))
        for x in range(1184, 1224):
            for y in range(58, 92):
                image.putpixel((x, y), (240, 240, 240))
        for x in range(1222, 1260):
            for y in range(36, 74):
                image.putpixel((x, y), (230, 25, 25))
        image.save(image_path)

        point = qqma_recharge_login_worker._top_right_shop_cart_point(str(image_path))

    assert point is not None
    assert 1180 <= point[0] <= 1230
    assert 55 <= point[1] <= 95


def test_login_worker_detects_fullscreen_shop_cart_badge_at_top_edge():
    from PIL import Image

    with tempfile.TemporaryDirectory() as d:
        image_path = Path(d) / 'fullscreen_lobby.png'
        image = Image.new('RGB', (2560, 1440), (20, 20, 20))
        for x in range(2460, 2505):
            for y in range(0, 48):
                image.putpixel((x, y), (20, 190, 35))
        for x in range(2510, 2550):
            for y in range(6, 44):
                image.putpixel((x, y), (230, 25, 25))
        image.save(image_path)

        point = qqma_recharge_login_worker._top_right_shop_cart_point(str(image_path))

    assert point is not None
    assert 2460 <= point[0] <= 2535
    assert 15 <= point[1] <= 45


def test_login_worker_does_not_click_resource_plus_as_shop_cart():
    from PIL import Image

    with tempfile.TemporaryDirectory() as d:
        image_path = Path(d) / 'resource_plus.png'
        image = Image.new('RGB', (1298, 1007), (25, 30, 35))
        for x in range(1210, 1265):
            for y in range(36, 82):
                image.putpixel((x, y), (20, 190, 35))
        image.save(image_path)

        point = qqma_recharge_login_worker._top_right_shop_cart_point(str(image_path))

    assert point is None


def test_login_worker_skips_left_close_x_when_shop_cart_already_visible():
    calls = []

    def fake_capture(paths):
        calls.append(('capture', str(paths['flow_state'])))
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({'metadata_path': '/tmp/current.json', 'image_path': '/tmp/lobby.png', 'page_type': 'unknown'}),
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        paths = {'flow_state': Path(d) / 'flow_state.json'}
        with Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', lambda _path: [2480, 32]):
            report = qqma_recharge_login_worker._dismiss_post_login_close_x(paths)

    assert report['dismissed'] is False
    assert report['close_x_detected'] is False
    assert report['close_x_skipped_reason'] == 'shop_cart_already_visible'


def test_login_worker_clicks_post_login_news_close_x_then_recaptures():
    captured: dict[str, Any] = {}
    captures = [
        {'metadata_path': '/tmp/current.json', 'image_path': '/tmp/news_popup.png', 'page_type': 'unknown'},
        {'metadata_path': '/tmp/after.json', 'image_path': '/tmp/lobby.png', 'page_type': 'unknown'},
    ]

    def fake_capture(paths):
        payload = captures.pop(0)
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps(payload),
            'stderr': '',
        })()

    def fake_click(capture, point):
        captured['capture'] = dict(capture)
        captured['point'] = list(point)
        return type('Result', (), {'returncode': 0, 'stdout': '{}', 'stderr': ''})()

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {'flow_state': root / 'flow_state.json', 'event': root / 'qqma-recharge-ARMTEST_runner_event.json'}
        with Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: True), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', lambda _path: None), \
             Patch(qqma_recharge_login_worker, '_looks_like_wotb_login_page', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_left_close_point', lambda _path: [42, 43]), \
             Patch(qqma_recharge_login_worker, '_run_windows_click_capture_point', fake_click), \
             Patch(qqma_recharge_login_worker.time, 'sleep', lambda _seconds: None):
            report = qqma_recharge_login_worker._dismiss_post_login_close_x(paths)

    assert report['dismissed'] is True
    assert report.get('page_type_macro', '') == ''
    assert report['close_x_detected'] is True
    assert captured['point'] == [42, 43]
    assert captured['capture']['metadata_path'] == '/tmp/current.json'
    assert report['post_dismiss_capture']['screenshot_path'] == '/tmp/lobby.png'


def test_login_worker_auto_closes_news_popup_by_page_type_without_close_x_detection():
    captured: dict[str, Any] = {}
    captures = [
        {'metadata_path': '/tmp/current.json', 'image_path': '/tmp/news_popup.png', 'page_type': 'news_popup'},
        {'metadata_path': '/tmp/after.json', 'image_path': '/tmp/lobby.png', 'page_type': 'lobby_page'},
    ]

    def fake_capture(paths):
        payload = captures.pop(0)
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps(payload),
            'stderr': '',
        })()

    def fake_click(capture, point):
        captured['capture'] = dict(capture)
        captured['point'] = list(point)
        return type('Result', (), {'returncode': 0, 'stdout': '{}', 'stderr': ''})()

    with tempfile.TemporaryDirectory() as d:
        paths = {'flow_state': Path(d) / 'flow_state.json', 'event': Path(d) / 'runner_event.json'}
        def fake_shop_cart(path):
            return [1180, 40] if 'lobby' in str(path) else None

        with Patch(qqma_recharge_login_worker, '_observe_current_page', lambda _paths, *, target_product_name="", enrich_with_ocr=True: json.loads(fake_capture(_paths).stdout)), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', fake_shop_cart), \
             Patch(qqma_recharge_login_worker, '_looks_like_wotb_login_page', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_left_close_point', lambda _path: [58, 87]), \
             Patch(qqma_recharge_login_worker, '_run_windows_click_capture_point', fake_click), \
             Patch(qqma_recharge_login_worker.time, 'sleep', lambda _seconds: None):
            report = qqma_recharge_login_worker._dismiss_post_login_close_x(paths)

    assert report['dismissed'] is True
    assert report['runner_auto_dismiss'] is True
    assert report['page_type_macro'] == 'dismiss_popup'
    assert report['auto_dismiss_reason'] == 'page_type_macro'
    assert captured['point'] == [58, 87]
    assert captured['capture']['page_type'] == 'news_popup'
    assert report['post_dismiss_capture']['page_type'] == 'lobby_page'


def test_login_worker_auto_closes_green_confirm_popup_without_close_x():
    from PIL import Image, ImageDraw

    captured: dict[str, Any] = {}

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        popup_path = root / 'reward_popup.png'
        lobby_path = root / 'lobby.png'
        Image.new('RGB', (1280, 960), (40, 40, 40)).save(lobby_path)
        popup_image = Image.new('RGB', (1280, 960), (48, 48, 48))
        draw = ImageDraw.Draw(popup_image)
        draw.rectangle((545, 668, 735, 724), fill=(52, 173, 45))
        popup_image.save(popup_path)
        captures = [
            {'metadata_path': str(root / 'current.json'), 'image_path': str(popup_path), 'page_type': 'unknown'},
            {'metadata_path': str(root / 'after.json'), 'image_path': str(lobby_path), 'page_type': 'lobby_page'},
        ]

        def fake_capture(paths):
            payload = captures.pop(0)
            return type('Result', (), {
                'returncode': 0,
                'stdout': json.dumps(payload),
                'stderr': '',
            })()

        def fake_click(capture, point):
            captured['capture'] = dict(capture)
            captured['point'] = list(point)
            return type('Result', (), {'returncode': 0, 'stdout': '{}', 'stderr': ''})()

        paths = {'flow_state': root / 'flow_state.json', 'event': root / 'runner_event.json'}
        def fake_shop_cart(path):
            return [1180, 40] if 'lobby' in str(path) else None

        with Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', fake_shop_cart), \
             Patch(qqma_recharge_login_worker, '_looks_like_wotb_login_page', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_run_windows_click_capture_point', fake_click), \
             Patch(qqma_recharge_login_worker.time, 'sleep', lambda _seconds: None):
            report = qqma_recharge_login_worker._dismiss_post_login_close_x(paths)

    assert report['dismissed'] is True
    assert report['green_confirm_detected'] is True
    assert report['auto_dismiss_reason'] == 'visible_green_confirm'
    assert captured['capture']['page_type'] == 'task_popup'
    assert 620 <= captured['point'][0] <= 660
    assert 685 <= captured['point'][1] <= 710
    assert report['post_dismiss_capture']['page_type'] == 'lobby_page'


def test_login_worker_auto_closes_dual_button_green_confirm_popup_without_close_x():
    from PIL import Image, ImageDraw

    captured: dict[str, Any] = {}

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        popup_path = root / 'dual_button_popup.png'
        lobby_path = root / 'lobby.png'
        Image.new('RGB', (1280, 960), (40, 40, 40)).save(lobby_path)
        popup_image = Image.new('RGB', (1280, 960), (40, 40, 45))
        draw = ImageDraw.Draw(popup_image)
        draw.rounded_rectangle((362, 389, 922, 647), radius=24, fill=(22, 18, 24))
        draw.rectangle((390, 558, 626, 617), fill=(72, 72, 82))
        draw.rectangle((655, 558, 890, 617), fill=(55, 174, 37))
        popup_image.save(popup_path)
        captures = [
            {'metadata_path': str(root / 'current.json'), 'image_path': str(popup_path), 'page_type': 'unknown'},
            {'metadata_path': str(root / 'after.json'), 'image_path': str(lobby_path), 'page_type': 'lobby_page'},
        ]

        def fake_capture(paths):
            payload = captures.pop(0)
            return type('Result', (), {
                'returncode': 0,
                'stdout': json.dumps(payload),
                'stderr': '',
            })()

        def fake_click(capture, point):
            captured['capture'] = dict(capture)
            captured['point'] = list(point)
            return type('Result', (), {'returncode': 0, 'stdout': '{}', 'stderr': ''})()

        paths = {'flow_state': root / 'flow_state.json', 'event': root / 'runner_event.json'}

        def fake_shop_cart(path):
            return [1180, 40] if 'lobby' in str(path) else None

        with Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', fake_shop_cart), \
             Patch(qqma_recharge_login_worker, '_looks_like_wotb_login_page', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_run_windows_click_capture_point', fake_click), \
             Patch(qqma_recharge_login_worker.time, 'sleep', lambda _seconds: None):
            report = qqma_recharge_login_worker._dismiss_post_login_close_x(paths)

    assert report['dismissed'] is True
    assert report['green_confirm_detected'] is True
    assert report['auto_dismiss_reason'] == 'visible_green_confirm'
    assert captured['capture']['page_type'] == 'task_popup'
    assert 735 <= captured['point'][0] <= 810
    assert 570 <= captured['point'][1] <= 605
    assert report['post_dismiss_capture']['page_type'] == 'lobby_page'


def test_login_worker_does_not_auto_close_product_detail_page():
    with tempfile.TemporaryDirectory() as d:
        paths = {'flow_state': Path(d) / 'flow_state.json'}
        with Patch(qqma_recharge_login_worker, '_observe_current_page', lambda _paths, *, target_product_name="", enrich_with_ocr=True: {'image_path': '/tmp/product_detail_page.png', 'page_type': 'product_detail_page'}), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', lambda _path: None), \
             Patch(qqma_recharge_login_worker, '_looks_like_wotb_login_page', lambda _path: False):
            report = qqma_recharge_login_worker._dismiss_post_login_close_x(paths)

    assert report['dismissed'] is False
    assert report['close_x_detected'] is False
    assert report['close_x_skipped_reason'] == 'product_surface_requires_order_match_or_branch'


def test_login_worker_close_x_click_uses_safe_action_runner():
    captured: dict[str, Any] = {}

    def fake_run(args, **kwargs):
        captured['args'] = list(args)
        captured['kwargs'] = dict(kwargs)
        return type('Result', (), {'returncode': 0, 'stdout': '{}', 'stderr': ''})()

    with tempfile.TemporaryDirectory() as d:
        metadata_path = Path(d) / 'current.json'
        metadata_path.write_text(json.dumps({'window_title': 'WoT Blitz', 'window_rect': [10, 20, 100, 100]}), encoding='utf-8')
        with Patch(qqma_recharge_login_worker, '_powershell_bin', lambda: 'powershell.exe'), \
             Patch(qqma_recharge_login_worker.subprocess, 'run', fake_run):
            result = qqma_recharge_login_worker._run_windows_click_capture_point(
                {'metadata_path': str(metadata_path)},
                [42, 43],
            )

    assert result.returncode == 0
    command_text = captured['args'][-1]
    assert 'scripts\\steam_wotb_safe_action_plan.py' in command_text
    assert '--action "dismiss_popup"' in command_text
    assert '--relative-point "42,43"' in command_text


def test_login_worker_capture_payload_infers_unknown_page_type():
    result = type('Result', (), {
        'returncode': 0,
        'stdout': json.dumps({
            'page_type': 'unknown',
            'image_path': '/tmp/current.png',
            'metadata_path': '/tmp/current.json',
            'window_rect': [1, 2, 3, 4],
        }),
        'stderr': '',
    })()

    with Patch(
        qqma_recharge_login_worker,
        '_persist_capture_metadata_enrichment',
        lambda _payload, target_product_name='': {
            'page_type': 'training_room_page',
            'page_type': 'training_room_page',
            'image_path': '/tmp/current.png',
            'metadata_path': '/tmp/current.json',
            'ocr_text': '',
            'screen_inference': {},
        },
    ):
        payload = qqma_recharge_login_worker._capture_payload(result)

    assert payload['page_type'] == 'training_room_page'


def test_login_worker_treats_lobby_without_shop_cart_as_popup():
    class FakeRunner:
        @staticmethod
        def enrich_metadata_with_ocr(metadata):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            assert metadata['page_type'] == 'unknown'
            return {'page_type': 'lobby_page', 'page_type': 'lobby_page'}

    result = type('Result', (), {
        'returncode': 0,
        'stdout': json.dumps({
            'page_type': 'unknown',
            'image_path': '/tmp/lobby_covered.png',
            'metadata_path': '/tmp/lobby_covered.json',
            'window_rect': [1, 2, 3, 4],
        }),
        'stderr': '',
    })()

    with Patch(qqma_recharge_login_worker, '_load_store_page_runner', lambda: FakeRunner), \
         Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', lambda _path: None), \
         Patch(qqma_recharge_login_worker, '_looks_like_wotb_login_page', lambda _path: False), \
         Patch(qqma_recharge_login_worker, '_looks_like_wotb_logged_out_start_page', lambda _path: False), \
         Patch(qqma_recharge_login_worker, '_looks_like_wotb_human_verification_page', lambda _path: False), \
         Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: False):
        payload = qqma_recharge_login_worker._capture_payload(result)

    assert payload['page_type'] == 'news_popup'
    assert payload['page_type_inference'] == 'post_login_lobby_without_shop_cart'


def test_login_worker_does_not_click_login_page_back_arrow():
    def fake_capture(paths):
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({'metadata_path': '/tmp/current.json', 'image_path': '/tmp/login.png', 'page_type': 'unknown'}),
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        paths = {'flow_state': Path(d) / 'flow_state.json'}
        with Patch(qqma_recharge_login_worker, '_observe_current_page', lambda _paths, *, target_product_name='', enrich_with_ocr=True: {'metadata_path': '/tmp/current.json', 'image_path': '/tmp/login.png', 'screenshot_path': '/tmp/login.png', 'page_type': 'login_page'}), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', lambda _path: None), \
             Patch(qqma_recharge_login_worker, '_looks_like_wotb_login_page', lambda _path: True):
            report = qqma_recharge_login_worker._dismiss_post_login_close_x(paths)

    assert report['dismissed'] is False
    assert report['close_x_detected'] is False
    assert report['close_x_skipped_reason'] == 'login_page_back_arrow'


def test_login_worker_polls_until_shop_cart_visible_before_bootstrap():
    calls = []

    class FakeTime:
        def __init__(self):
            self.now = 0.0

        def monotonic(self):
            return self.now

        def time(self):
            return self.now

        def perf_counter(self):
            return self.now

        def sleep(self, seconds):
            calls.append(('sleep', seconds))
            self.now += float(seconds)

    def fake_capture(paths):
        calls.append(('capture', str(paths['flow_state'])))
        ready = sum(1 for call in calls if call[0] == 'capture') >= 2
        image_path = '/tmp/lobby.png' if ready else '/tmp/loading.png'
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({'metadata_path': '/tmp/current.json', 'image_path': image_path, 'page_type': 'unknown'}),
            'stderr': '',
        })()

    def fake_has_close_x(image_path):
        return False

    def fake_shop_cart_point(image_path):
        return [1210, 78] if image_path.endswith('lobby.png') else None

    def fake_observe(paths, **_kwargs):
        fake_time.sleep(qqma_recharge_login_worker.POST_ACTION_CAPTURE_DELAY_SECONDS)
        calls.append(('capture', str(paths['flow_state'])))
        ready = sum(1 for call in calls if call[0] == 'capture') >= 2
        screenshot_path = '/tmp/lobby.png' if ready else '/tmp/loading.png'
        return {
            'ok': True,
            'metadata_path': '/tmp/current.json',
            'screenshot_path': screenshot_path,
            'page_type': 'unknown',
        }

    with tempfile.TemporaryDirectory() as d:
        paths = {'flow_state': Path(d) / 'flow_state.json'}
        fake_time = FakeTime()
        with Patch(qqma_recharge_login_worker, 'time', fake_time), \
             Patch(qqma_recharge_login_worker, '_observe_current_page', fake_observe), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', fake_has_close_x), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', fake_shop_cart_point):
            report = qqma_recharge_login_worker._wait_for_post_login_observation({}, paths)

    assert sum(1 for call in calls if call[0] == 'capture') >= 2
    assert ('sleep', qqma_recharge_login_worker.POST_ACTION_CAPTURE_DELAY_SECONDS) in calls
    assert ('sleep', qqma_recharge_login_worker.POST_LOGIN_READY_POLL_INTERVAL_SECONDS) in calls
    assert report['ready_for_shop_bootstrap'] is True
    assert report['shop_cart_point'] == [1210, 78]


def test_login_worker_bootstraps_gold_balance_plus_via_visible_shop_cart():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'command': root / 'command.json',
            'event': root / 'qqma-recharge-ARMTEST_runner_event.json',
        }
        result = qqma_recharge_login_worker._write_post_login_bootstrap_command(
            {
                'task_id': 'qqma-recharge-ARMTEST',
                'source_order_id': 'ARMTEST',
                'store_entry_hint': 'gold_balance_plus',
            },
            paths,
            {
                'first_capture': {'screenshot_path': '/tmp/lobby.png'},
                'shop_cart_point': [1231, 73],
            },
        )
        command = json.loads(paths['command'].read_text(encoding='utf-8'))

    assert result['written'] is True
    assert result['reason'] == 'shop_cart_visible'
    assert command['action'] == 'coordinate_click'
    assert command['agent_decision']['relative_point'] == [1231, 73]
    assert command['agent_decision']['page_type'] == 'lobby_page'


def test_login_worker_bootstrap_uses_observed_shop_cart_page_type():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'command': root / 'command.json',
            'event': root / 'qqma-recharge-ARMTEST_runner_event.json',
        }
        result = qqma_recharge_login_worker._write_post_login_bootstrap_command(
            {
                'task_id': 'qqma-recharge-ARMTEST',
                'source_order_id': 'ARMTEST',
                'store_entry_hint': 'top_right_shop_cart',
            },
            paths,
            {
                'first_capture': {'screenshot_path': '/tmp/training_room.png', 'page_type': 'training_room_page'},
                'shop_cart_point': [1968, 112],
            },
        )
        command = json.loads(paths['command'].read_text(encoding='utf-8'))

    assert result['written'] is True
    assert command['agent_decision']['relative_point'] == [1968, 112]
    assert command['agent_decision']['page_type'] == 'training_room_page'


def test_login_worker_shop_bootstrap_does_not_auto_scroll_before_qqma_observe():
    executed_actions = []

    def fake_execute(dispatch, paths, command, *, command_path):
        executed_actions.append(str(command.get('action') or ''))
        return {
            'status': 'store_page_action_executed',
            'action': str(command.get('action') or ''),
            'post_action_capture': {'page_type': 'shop_page', 'screenshot_path': '/tmp/shop.png'},
        }

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'command': root / 'command.json',
            'command_history': root / 'command_history',
            'event': root / 'qqma-recharge-ARMTEST_runner_event.json',
        }
        with Patch(qqma_recharge_login_worker, '_execute_command', fake_execute):
            result = qqma_recharge_login_worker._run_post_login_shop_bootstrap(
                {
                    'task_id': 'qqma-recharge-ARMTEST',
                    'source_order_id': 'ARMTEST',
                    'store_entry_hint': 'top_right_shop_cart',
                },
                paths,
                {
                    'first_capture': {'screenshot_path': '/tmp/lobby.png', 'page_type': 'lobby_page'},
                    'shop_cart_point': [1968, 112],
                },
            )

    assert result['status'] == 'post_login_shop_bootstrap_executed'
    assert result['executed'] is True
    assert 'initial_store_scroll' not in result
    assert executed_actions == ['coordinate_click']


def test_login_worker_bootstraps_push_product_from_garage_panel():
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        image_path = root / 'lobby.png'
        Image.new('RGB', (1280, 768), (32, 37, 38)).save(image_path)
        paths = {
            'command': root / 'command.json',
            'event': root / 'qqma-recharge-ARMTEST_runner_event.json',
        }
        result = qqma_recharge_login_worker._write_post_login_bootstrap_command(
            {
                'task_id': 'qqma-recharge-ARMTEST',
                'source_order_id': 'ARMTEST',
                'store_entry_hint': 'garage_right_promo_panel',
            },
            paths,
            {'first_capture': {'screenshot_path': str(image_path)}},
        )
        command = json.loads(paths['command'].read_text(encoding='utf-8'))

    assert result['written'] is True
    assert result['reason'] == 'push_panel_visible'
    assert command['action'] == 'coordinate_click'
    assert command['agent_decision']['target_category'] == 'push'
    assert command['agent_decision']['selected_column'] == '推送'
    assert command['agent_decision']['relative_point'] == [1120, 296]


def test_login_worker_reports_post_login_not_ready_after_ready_poll_timeout():
    calls = []

    class FakeTime:
        def __init__(self):
            self.now = 0.0

        def monotonic(self):
            value = self.now
            self.now += 80.0
            return value

        def time(self):
            return self.now

        def perf_counter(self):
            return self.now

        def sleep(self, seconds):
            calls.append(('sleep', seconds))

    def fake_capture(paths):
        calls.append(('capture', str(paths['flow_state'])))
        return type('Result', (), {
            'returncode': 0,
            'stdout': '{"metadata_path": "/tmp/current.json", "image_path": "/tmp/loading.png", "page_type": "unknown"}',
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        paths = {'flow_state': Path(d) / 'flow_state.json'}
        with Patch(qqma_recharge_login_worker, 'time', FakeTime()), \
             Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', lambda _path: None):
            report = qqma_recharge_login_worker._wait_for_post_login_observation({}, paths)

    assert report['ready_for_shop_bootstrap'] is False
    assert report['timeout_seconds'] == qqma_recharge_login_worker.POST_LOGIN_READY_TIMEOUT_SECONDS
    assert ('sleep', qqma_recharge_login_worker.POST_ACTION_CAPTURE_DELAY_SECONDS) in calls
    assert sum(1 for call in calls if call[0] == 'sleep') == 1
    assert sum(1 for call in calls if call[0] == 'capture') == 1


def test_login_worker_post_login_observation_returns_immediately_on_login_page():
    calls = []

    class FakeTime:
        def monotonic(self):
            return 0.0

        def time(self):
            return 0.0

        def perf_counter(self):
            return 0.0

        def sleep(self, seconds):
            calls.append(('sleep', seconds))

    def fake_capture(paths):
        calls.append(('capture', str(paths['flow_state'])))
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({'metadata_path': '/tmp/current.json', 'image_path': '/tmp/login.png', 'page_type': 'unknown'}),
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        paths = {'flow_state': Path(d) / 'flow_state.json'}
        with Patch(qqma_recharge_login_worker, 'time', FakeTime()), \
             Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', lambda _path: None), \
             Patch(qqma_recharge_login_worker, '_looks_like_wotb_login_page', lambda _path: True):
            report = qqma_recharge_login_worker._wait_for_post_login_observation({}, paths)

    assert report['ready_for_shop_bootstrap'] is False
    assert report['login_page_detected'] is True
    assert report['attempts'] == 1
    assert [call[0] for call in calls] == ['sleep', 'capture']


def test_login_worker_has_no_resident_command_path_loop():
    assert not hasattr(qqma_recharge_login_worker, '_wait_for_qqma_command')


def test_login_worker_reveals_payment_authorize_once_before_runner_handoff():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': 'Titan JPanther II 集装箱 x20',
        'product_category': 'container',
        'max_usd_price': 49.99,
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        metadata_path = root / 'metadata.json'
        metadata_path.write_text(json.dumps({
            'page_type': 'payment_page',
            'metadata_path': str(metadata_path),
            'window_rect': [100, 200, 1200, 900],
        }), encoding='utf-8')
        paths = {'flow_state': root / 'flow_state.json'}
        paths['flow_state'].write_text(json.dumps({
            'flow_state': {
                'ok': True,
                'page_type': 'payment_page',
                'next_command': 'abort_with_report',
                'reason': 'payment page boundary',
            }
        }), encoding='utf-8')
        state: dict[str, Any] = {}
        command = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'page_type': 'payment_page', 'metadata_path': str(metadata_path)}},
            state,
        )
        second = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'page_type': 'payment_page', 'metadata_path': str(metadata_path)}},
            state,
        )
        third = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'page_type': 'payment_page', 'metadata_path': str(metadata_path)}},
            state,
        )
    assert command is None
    assert second is None
    assert third is None
    assert state['payment_confirmation_handoff']['required_agent_command'] == 'coordinate_click'


def test_login_worker_detects_human_verification_page_and_builds_handoff():
    from PIL import Image, ImageDraw

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        image_path = root / 'captcha.png'
        image = Image.new('RGB', (1280, 960), (24, 24, 24))
        draw = ImageDraw.Draw(image)
        draw.rectangle((82, 470, 360, 492), fill=(235, 235, 235))
        draw.rectangle((810, 400, 980, 460), fill=(235, 235, 235))
        draw.text((830, 415), 'fqph2Wz', fill=(40, 40, 40))
        draw.rectangle((1000, 400, 1250, 460), fill=(16, 16, 16))
        draw.rectangle((750, 500, 1250, 560), fill=(24, 132, 28))
        image.save(image_path)

        assert qqma_recharge_login_worker._looks_like_wotb_human_verification_page(str(image_path))
        points = qqma_recharge_login_worker._human_verification_default_points(str(image_path))
        assert points['captcha_input_point'] == [1126, 432]
        assert points['confirm_button_point'] == [998, 528]


def test_login_worker_human_verification_intervention_report_stays_in_same_session():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': '金币和强化器',
        'product_category': 'gold',
        'max_usd_price': 0.99,
        'qqma_runner_control': {
            'allowed_commands': ['advance_runner'],
            'command_contract': {'schema_version': 'qqma_visible_tool_contract_v1'},
        },
    }

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'event': root / 'qqma-recharge-ARMTEST_runner_event.json',
            'command': root / 'qqma-recharge-ARMTEST_qqma_command.json',
            'flow_state': root / 'qqma-recharge-ARMTEST_flow_state.json',
            'intervention_report': root / 'qqma-recharge-ARMTEST_intervention_report.json',
        }
        post_login = {
            'first_capture': {
                'page_type': 'unknown',
                'screenshot_path': '/tmp/captcha.png',
                'metadata_path': '/tmp/captcha.json',
            },
            'ready_for_shop_bootstrap': False,
        }
        result = qqma_recharge_login_worker._write_human_verification_intervention_report(dispatch, paths, post_login)

        report = json.loads(paths['intervention_report'].read_text(encoding='utf-8'))
        event = json.loads(paths['event'].read_text(encoding='utf-8'))

    assert result['status'] == 'needs_qqma_intervention'
    assert 'qqma_intervention_submission' not in report
    assert report['recommended_actions'] == ['abort_with_report']
    assert 'submit_human_verification' not in report['allowed_commands']
    assert 'submit_human_verification' not in report['candidate_report']['qqma_decision_options']
    assert report['candidate_report']['suggested_points']['captcha_input_point']
    assert event['screen_class'] == 'human_verification_page'
    assert event['awaiting_same_session_tool'] is True


def test_login_worker_does_not_resume_from_command_path_files():
    assert not hasattr(qqma_recharge_login_worker, '_wait_for_qqma_command')


def test_login_worker_candidate_report_describes_lucky_variant_family_entry():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'flow_state': root / 'flow_state.json',
            'page_fact': root / 'page_fact.json',
        }
        paths['page_fact'].write_text(json.dumps({
            'page_type': 'product_detail_page',
            'page_type': 'product_detail_page',
            'image_path': str(root / 'detail.png'),
            'metadata_path': str(root / 'detail.json'),
        }), encoding='utf-8')
        paths['flow_state'].write_text(json.dumps({'page_type': 'product_detail_page'}), encoding='utf-8')
        report = qqma_recharge_login_worker._candidate_report(
                {
                    'target_product_name': '幸运VI级',
                    'product_category': 'container',
                    'max_usd_price': 8.99,
                },
                paths,
                {
                    'page_type': 'product_detail_page',
                    'screenshot_path': '/tmp/lucky-family.png',
                    'metadata_path': '/tmp/lucky-family.json',
                },
                {'screenshot_path': '/tmp/lucky-family.png', 'metadata_path': '/tmp/lucky-family.json'},
                {
                    'page_type': 'product_detail_page',
                    'matched_target': {
                        'product_name': '幸运集装箱',
                        'relative_center': [610, 450],
                    },
                },
                {'generated_actions': 1},
                commands_processed=1,
            )
    assert report['target_product_name'] == '幸运VI级'
    assert report['screenshot_path'] == '/tmp/lucky-family.png'
    assert report['qqma_decision_options'] == ['waiting', 'coordinate_click', 'scroll_store', 'logout_account', 'abort_with_report']
    assert 'related_variant_entry' not in report


def test_login_worker_holds_lucky_container_scan_before_unrelated_categories():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': '幸运VI级',
        'product_category': 'container',
        'ingame_shop_category_hint': 'container',
        'max_usd_price': 8.99,
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        metadata_path = root / 'metadata.json'
        metadata_path.write_text(json.dumps({
            'page_type': 'shop_page',
            'image_path': str(root / 'shop.png'),
            'window_rect': [0, 0, 1280, 900],
        }), encoding='utf-8')
        paths = {
            'flow_state': root / 'flow_state.json',
        }
        paths['flow_state'].write_text(json.dumps({
            'flow_state': {
                'ok': True,
                'page_type': 'shop_page',
                'next_command': 'scroll_store',
                'reason': 'target not safely matched',
                'candidates': [],
            }
        }), encoding='utf-8')
        state = {
            'categories_entered': ['container'],
            'scrolls_by_category': {'container': qqma_recharge_login_worker.AUTONOMOUS_SCROLLS_PER_CATEGORY},
        }
        command = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'page_type': 'shop_page', 'metadata_path': str(metadata_path)}},
            state,
    )
    assert command is not None
    assert command['action'] == 'scroll_store'
    assert state['scrolls_by_category']['container'] == qqma_recharge_login_worker.AUTONOMOUS_SCROLLS_PER_CATEGORY + 1


def test_login_worker_holds_category_switch_for_agent_confirmed_coordinate():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': 'Titan JPanther II 集装箱 x1',
        'product_category': 'container',
        'ingame_shop_category_hint': 'discount',
        'max_usd_price': 2.99,
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        image_path = root / 'shop.png'
        metadata_path = root / 'metadata.json'
        metadata_path.write_text(json.dumps({
            'page_type': 'shop_page',
            'image_path': str(image_path),
            'metadata_path': str(metadata_path),
            'window_rect': [0, 0, 1280, 900],
        }), encoding='utf-8')
        paths = {'flow_state': root / 'flow_state.json'}
        paths['flow_state'].write_text(json.dumps({
            'flow_state': {
                'ok': True,
                'page_type': 'shop_page',
                'next_command': 'scroll_store',
                'reason': 'target not safely matched',
                'candidates': [],
            }
        }), encoding='utf-8')
        state: dict[str, Any] = {}
        command = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'page_type': 'shop_page', 'metadata_path': str(metadata_path)}},
            state,
        )
    assert command is None
    assert state['categories_entered'] == []
    assert state['category_switch_handoff']['target_category'] == 'discount'
    assert state['category_switch_handoff']['target_category_label'] == '优惠'
    assert 'percent-tag icon' in state['category_switch_handoff']['category_rail_visual_guide']['visual_anchor']
    assert state['category_switch_handoff']['required_agent_command'] == 'coordinate_click'
    assert 'fixed weak-vision category rail slots are disabled' not in state['category_switch_handoff']['reason']


def test_login_worker_autonomous_category_switches_stable_gold_rail_slot():
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': '6,000金币',
        'product_category': 'gold',
        'ingame_shop_category_hint': 'gold',
        'max_usd_price': 16.99,
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        image_path = root / 'shop.png'
        image = Image.new('RGB', (1200, 900), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 1200, 110], fill=(18, 22, 24))
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 110, 165, 900], fill=(68, 72, 72))
        for y in (190, 270, 350, 430, 510, 590, 690, 770):
            draw.ellipse([45, y, 90, y + 45], fill=(230, 232, 234))
        image.save(image_path)
        metadata_path = root / 'metadata.json'
        metadata_path.write_text(json.dumps({
            'page_type': 'shop_page',
            'image_path': str(image_path),
            'metadata_path': str(metadata_path),
            'window_rect': [0, 0, 1200, 900],
        }), encoding='utf-8')
        paths = {'flow_state': root / 'flow_state.json'}
        paths['flow_state'].write_text(json.dumps({
            'flow_state': {
                'ok': True,
                'page_type': 'shop_page',
                'next_command': 'scroll_store',
                'reason': 'target not safely matched',
                'candidates': [],
            }
        }), encoding='utf-8')
        state: dict[str, Any] = {}
        command = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'page_type': 'shop_page', 'metadata_path': str(metadata_path)}},
            state,
        )

    assert command is not None
    assert command['action'] == 'coordinate_click'
    assert command['agent_decision']['target_category'] == 'gold'
    assert command['agent_decision']['relative_point'] == [68, 612]
    assert state['categories_entered'] == ['gold']
    assert 'category_switch_handoff' not in state


def test_login_worker_autonomous_gold_detail_switches_purchase_page_before_buy():
    try:
        from PIL import Image
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': '6,000金币',
        'product_category': 'gold',
        'max_usd_price': 16.99,
        'expected_usd_price': '16.99',
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        image_path = root / 'detail.png'
        image = Image.new('RGB', (1298, 1007), (12, 14, 16))
        from PIL import ImageDraw
        draw = ImageDraw.Draw(image)
        draw.rectangle([900, 790, 1180, 905], fill=(12, 14, 16))
        draw.rectangle([980, 845, 1120, 895], fill=(20, 160, 45))
        draw.rectangle([990, 910, 1110, 940], fill=(210, 125, 20))
        image.save(image_path)
        metadata_path = root / 'metadata.json'
        metadata_path.write_text(json.dumps({
            'page_type': 'product_detail_page',
            'image_path': str(image_path),
            'metadata_path': str(metadata_path),
            'window_rect': [0, 0, 1298, 1007],
            'ocr_text': '6000金币 $16.99',
            'ocr_words': [
                {'text': '6000金币', 'left': 560, 'top': 135, 'width': 125, 'height': 32, 'confidence': 90},
                {'text': '$16.99', 'left': 1015, 'top': 805, 'width': 90, 'height': 30, 'confidence': 90},
            ],
        }), encoding='utf-8')
        paths = {'flow_state': root / 'flow_state.json'}
        paths['flow_state'].write_text(json.dumps({
            'flow_state': {
                'ok': True,
                'page_type': 'product_detail_page',
                'next_command': 'select_product',
                'reason': 'authorized USD product matched by name and price',
                'matched_candidate': {
                    'product_name': '6000金币',
                    'price_usd': 16.99,
                    'name_signal': True,
                    'price_signal': True,
                },
            }
        }), encoding='utf-8')
        command = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'page_type': 'product_detail_page', 'metadata_path': str(metadata_path)}},
            {},
        )

    assert command is not None
    assert command['action'] == 'switch_purchase_page'
    assert command['target_product_name'] == '6,000金币'
    assert command['agent_decision']['page_type'] == 'product_detail_page'
    assert command['agent_decision']['relative_point'] == [593, 870]
    assert command['agent_decision']['direction'] == 'next'


def test_login_worker_returns_to_shop_when_gold_detail_ocr_cannot_verify_target():
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': '250金币',
        'product_category': 'gold',
        'max_usd_price': '0.99',
        'expected_usd_price': '0.99',
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        image_path = root / 'detail.png'
        image = Image.new('RGB', (1298, 1007), (12, 14, 16))
        draw = ImageDraw.Draw(image)
        draw.rectangle([900, 790, 1180, 905], fill=(12, 14, 16))
        draw.rectangle([954, 843, 1168, 902], fill=(32, 157, 28))
        image.save(image_path)
        metadata_path = root / 'metadata.json'
        metadata_path.write_text(json.dumps({
            'page_type': 'product_detail_page',
            'image_path': str(image_path),
            'metadata_path': str(metadata_path),
            'window_rect': [0, 0, 1298, 1007],
            'ocr_text': '',
            'ocr_words': [],
        }), encoding='utf-8')
        command_path = root / 'select_product.json'
        command_path.write_text(json.dumps({
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'action': 'select_product',
            'target_product_name': '250金币',
            'agent_decision': {
                'page_type': 'shop_page',
                'product_name': '250金币',
                'price_text': '$0.99',
                'relative_point': [784, 850],
            },
        }), encoding='utf-8')
        paths = {'flow_state': root / 'flow_state.json'}
        last_result = {
            'status': 'store_page_action_executed',
            'action': 'select_product',
            'archived_command_path': str(command_path),
            'store_action': {'executed': True},
            'post_action_capture': {'page_type': 'product_detail_page', 'metadata_path': str(metadata_path)},
        }
        command = qqma_recharge_login_worker._build_autonomous_next_command(dispatch, paths, last_result, {})

    assert command is not None
    assert command['action'] == 'return_to_shop'
    assert command['target_product_name'] == '250金币'
    assert 'relative_point' not in command['agent_decision']
    assert 'no $/USD price marker is visible' in command['agent_decision']['reason']


def test_login_worker_marks_remaining_zero_detail_as_terminal_out_of_stock():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': 'Škoda T 56',
        'expected_usd_price': '8.99',
    }

    class FakeRunner:
        @staticmethod
        def enrich_metadata_with_ocr(metadata):
            return metadata

        @staticmethod
        def infer_page_type(metadata):
            metadata['page_type'] = 'product_detail_page'
            metadata['page_type'] = 'product_detail_page'
            return metadata

        @staticmethod
        def visual_detail_out_of_stock_marker(_dispatch, metadata):
            return {
                'marker': 'out_of_stock_remaining_zero',
                'target_product_name': 'Škoda T 56',
                'expected_usd_price': '$8.99',
                'page_type': 'product_detail_page',
                'screenshot_path': str(metadata.get('image_path') or ''),
                'evidence_text': '剩余 0',
            }

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        metadata_path = root / 'metadata.json'
        metadata_path.write_text(json.dumps({
            'page_type': 'product_detail_page',
            'image_path': str(root / 'detail.png'),
            'metadata_path': str(metadata_path),
        }), encoding='utf-8')
        paths = {'flow_state': root / 'flow_state.json'}
        with Patch(qqma_recharge_login_worker, '_load_store_page_runner', lambda: FakeRunner), \
             Patch(qqma_recharge_login_worker, '_current_flow_state', lambda _dispatch, _metadata, _paths=None: {}):
            command = qqma_recharge_login_worker._build_autonomous_next_command(
                dispatch,
                paths,
                {'post_action_capture': {'page_type': 'product_detail_page', 'metadata_path': str(metadata_path)}},
                {},
            )

    assert command is not None
    assert command['action'] == 'abort_with_report'
    assert command['terminal_status'] == qqma_recharge_login_worker.TERMINAL_OUT_OF_STOCK_STATUS
    assert command['report']['marker'] == 'out_of_stock_remaining_zero'


def test_login_worker_autonomous_scan_does_not_use_command_path_loop():
    assert not hasattr(qqma_recharge_login_worker, '_wait_for_qqma_command')




def test_login_worker_normalizes_windows_unc_wsl_artifact_paths():
    path = qqma_recharge_login_worker._local_artifact_path(
        r'\\\\wsl.localhost\\ReflexSAM-Ubuntu-24.04\\home\\leon\\OpenClawWorkspaces\\AlyxInteractionRuntime\\artifacts\\sample.png'
    )
    assert path == Path('/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/sample.png')


def test_non_master_order_detail_does_not_show_master_commands():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_gold_8500', 0)
        detail = ironblood_arsenal._order_detail(order)
        assert 'master可用指令：' not in detail, detail
        assert '礼品卡参考成本' not in detail, detail
        assert '完成订单' not in detail, detail


def test_giftcard_market_is_master_only_and_not_main_menu():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        reset_paths(root)
        sources = {
            'version': 1,
            'updated_at': '2026-06-03T00:00:00+08:00',
            'sources': [
                {
                    'source_id': 'unit_microsoft_xbox_100',
                    'platform': 'unit',
                    'card_type': 'Microsoft/Xbox',
                    'face_value_cny': 100,
                    'source_url': 'https://example.test/card',
                    'seller_name_masked': '单测源',
                    'seller_risk_level': 'medium',
                    'usable_for_pricing': False,
                    'enabled': True,
                    'notes': 'unit test',
                }
            ],
        }
        arsenal_giftcard_market.SOURCES_PATH.write_text(json.dumps(sources, ensure_ascii=False), encoding='utf-8')

        def fetch(url, *, timeout_seconds=6):
            assert url == 'https://example.test/card'
            return '<html>Microsoft Xbox 100 礼品卡 ￥92.50</html>'

        with Patch(arsenal_giftcard_market, '_fetch_text', fetch), \
             Patch(ironblood_arsenal, 'is_system_master', lambda user_id: str(user_id or '') == '534612161'):
            denied = assert_handled(route('礼品卡比价', user_id='10001'), '仅限 system master')
            assert '候选价' not in denied, denied
            assert_handled(route('刷新礼品卡比价', user_id='534612161'), '候选 1，阻塞 0')
            report = assert_handled(route('礼品卡比价', user_id='534612161'), '【礼品卡联网比价｜master】')
            assert 'unit｜Microsoft/Xbox｜面值¥100｜候选¥92.50'.replace('92.50', '92.5') in report, report
            assert '只给 master 做采购成本参考' in report, report
            sources_reply = assert_handled(route('礼品卡比价源', user_id='534612161'), 'unit_microsoft_xbox_100')
            assert str(arsenal_giftcard_market.SOURCES_PATH) in sources_reply, sources_reply
            group_report = assert_handled(route('礼品卡比价', user_id='534612161', scene='group', group_id='1072756612'), '【礼品卡联网比价｜master】')
            assert '只给 master 做采购成本参考' in group_report, group_report
            group_denied = assert_handled(route('礼品卡比价', user_id='10001', scene='group', group_id='1072756612'), '仅限 system master')
            assert '候选价' not in group_denied, group_denied
            group_menu = assert_handled(route('军火库', user_id='534612161', scene='group', group_id='1072756612'), '【铁血军火库】')
            assert '只支持私聊' not in group_menu, group_menu
            group_front = assert_handled(route('查看商品', user_id='534612161', scene='group', group_id='1072756612'), '【铁血军火库｜精选商品】')
            assert '只支持私聊' not in group_front, group_front
            group_products = assert_handled(route('金币商品', user_id='534612161', scene='group', group_id='1072756612'), '【金币/金券】')
            assert '回复数字选择商品' in group_products, group_products
            assert route('金币', user_id='534612161', scene='group', group_id='1072756612') is None
            group_product_safety = assert_handled(route('1', user_id='534612161', scene='group', group_id='1072756612'), '只支持私聊')
            assert '订单已创建' not in group_product_safety, group_product_safety
            group_order = assert_handled(route('军火库订单', user_id='534612161', scene='group', group_id='1072756612'), '只支持私聊')
            assert '待处理订单' not in group_order, group_order

        menu = ironblood_arsenal.private_main_menu_reply()
        assert '礼品卡' not in menu, menu
        assert '比价' not in menu, menu


def test_master_order_detail_includes_giftcard_cost_hint():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        market = {
            'version': 1,
            'updated_at': '2026-06-03T00:00:00+08:00',
            'candidates': [
                {
                    'source_id': 'unit_microsoft_xbox_100',
                    'platform': 'unit',
                    'card_type': 'Microsoft/Xbox',
                    'face_value_cny': 100,
                    'market_price_cny': 92.5,
                    'discount_rate': 0.925,
                    'seller_risk_level': 'medium',
                    'usable_for_pricing': False,
                    'checked_at': '2026-06-03T00:00:00+08:00',
                    'status': 'ok',
                }
            ],
            'blocked_sources': [],
        }
        arsenal_giftcard_market.MARKET_PATH.write_text(json.dumps(market, ensure_ascii=False), encoding='utf-8')
        order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_gold_8500', 0)
        detail = ironblood_arsenal._order_detail(order, include_master_actions=True)
        assert '礼品卡参考成本：' in detail, detail
        assert 'unit Microsoft/Xbox 面值¥100 候选¥92.5 风险medium' in detail, detail
        assert 'master可用指令：' in detail, detail


def test_giftcard_default_sources_are_microsoft_xbox_only():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        sources = arsenal_giftcard_market.load_sources(enabled_only=False)
        assert sources, sources
        assert all(row.get('card_type') == 'Microsoft/Xbox' for row in sources), sources
        assert not any('App Store' in json.dumps(row, ensure_ascii=False) for row in sources), sources


def test_legacy_appstore_default_sources_migrate_to_microsoft_xbox():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        legacy = {
            'version': 1,
            'updated_at': '2026-06-03T00:00:00+08:00',
            'sources': [
                {'source_id': 'taobao_appstore_100_search', 'platform': 'taobao', 'card_type': 'App Store', 'face_value_cny': 100, 'enabled': True},
                {'source_id': 'taobao_appstore_200_search', 'platform': 'taobao', 'card_type': 'App Store', 'face_value_cny': 200, 'enabled': True},
            ],
        }
        stale_market = {
            'version': 1,
            'updated_at': '2026-06-03T00:00:00+08:00',
            'candidates': [{'source_id': 'taobao_appstore_100_search', 'card_type': 'App Store'}],
            'blocked_sources': [],
        }
        arsenal_giftcard_market.SOURCES_PATH.write_text(json.dumps(legacy, ensure_ascii=False), encoding='utf-8')
        arsenal_giftcard_market.MARKET_PATH.write_text(json.dumps(stale_market, ensure_ascii=False), encoding='utf-8')
        sources = arsenal_giftcard_market.load_sources(enabled_only=False)
        assert {row.get('source_id') for row in sources} == {'taobao_microsoft_xbox_100_search', 'taobao_microsoft_xbox_200_search'}, sources
        assert all(row.get('card_type') == 'Microsoft/Xbox' for row in sources), sources
        market = arsenal_giftcard_market.load_market()
        assert market.get('candidates') == [], market


def test_non_microsoft_xbox_custom_sources_are_ignored_not_overwritten():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        custom = {
            'version': 1,
            'updated_at': '2026-06-03T00:00:00+08:00',
            'sources': [
                {'source_id': 'custom_appstore_audit_source', 'platform': 'unit', 'card_type': 'App Store', 'face_value_cny': 100, 'enabled': True},
            ],
        }
        arsenal_giftcard_market.SOURCES_PATH.write_text(json.dumps(custom, ensure_ascii=False), encoding='utf-8')
        sources = arsenal_giftcard_market.load_sources(enabled_only=False)
        assert sources == [], sources
        raw = json.loads(arsenal_giftcard_market.SOURCES_PATH.read_text(encoding='utf-8'))
        assert raw == custom, raw


def test_payment_reply_uses_configured_qr_image_paths():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        reset_paths(root)
        root.mkdir(parents=True, exist_ok=True)
        arsenal_catalog.PAYMENT_QR_PATH.write_text(json.dumps({
            'version': 1,
            'payment_qr': {
                'default': {
                    'payment_method': 'qr_alipay_wechat',
                    'payment_qr_id': 'master_qr_v1',
                    'display_text': '请使用下方支付宝或微信收款码付款。',
                    'image_paths': ['/tmp/alipay.jpg', '/tmp/wechat.jpg'],
                    'updated_at': '2026-06-02T00:00:00+08:00',
                }
            },
            'updated_at': '2026-06-02T00:00:00+08:00',
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
            assert_handled(route('金币/金券'), '金币/金券')
            discount = assert_handled(route('1'), '请选择下单方式')
            assert '首单九折' not in discount, discount
            payment = assert_handled(route('1'), '支付宝或微信收款码')
            assert '付款备注请填写登录邮箱' in payment, payment
            assert '订单号' not in payment.split('付款备注', 1)[1].split('\n', 1)[0], payment
            assert payment.count('MEDIA:') == 2, payment
            assert 'MEDIA:/tmp/alipay.jpg' in payment, payment
            assert 'MEDIA:/tmp/wechat.jpg' in payment, payment
            payment_qr = json.loads(arsenal_catalog.PAYMENT_QR_PATH.read_text(encoding='utf-8'))
            default_qr = payment_qr['payment_qr']['default']
            assert 'image_paths' in default_qr, default_qr
            assert 'image_path' not in default_qr, default_qr


def test_confirm_payment_user_notice_only_reports_processing():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        dispatch_patch = Patch(
            ironblood_arsenal,
            '_dispatch_confirmed_recharge_order',
            lambda *_args, **_kwargs: {
                'started': False,
                'queued': True,
                'reason': 'fixed_recharge_session_lane_busy',
                'notice': '',
            },
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, dispatch_patch:
            current = arsenal_orders.create_order('current-user', 'CurrentUser', 'wotb_gold_8500', 0)
            payment = ironblood_arsenal._payment_reply(current)  # noqa: SLF001
            assert '当前排队订单：' not in payment, payment
            assert '预计用时：' not in payment, payment

            arsenal_orders.declare_paid(str(current.get('order_id') or ''), 'current-user')
            assert_handled(route(f"确认收款 {current.get('order_id')}", user_id='534612161', dry_run=False), '已确认收款')
            notice = calls['private'][0][1]
            assert f"你的铁血军火库订单正在处理中：{current.get('order_id')}" in notice, notice
            assert '人工处理' not in notice, notice
            assert '当前排队订单：' not in notice, notice
            assert '预计用时：' not in notice, notice
            assert '尚未拉起' not in notice, notice
            assert 'fixed_recharge_session_lane_busy' not in notice, notice


def test_credentials_queue_reply_counts_orders_ahead_and_wait_time(monkeypatch):
    monkeypatch.setattr(arsenal_orders, 'get_wallet', lambda _uid: {'available': 0})
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        first = arsenal_orders.create_order('first-user', 'FirstUser', 'wotb_gold_8500', 0)
        second = arsenal_orders.create_order('second-user', 'SecondUser', 'wotb_gold_8500', 0)
        arsenal_orders.confirm_payment(str(first.get('order_id') or ''), '534612161')
        arsenal_orders.confirm_payment(str(second.get('order_id') or ''), '534612161')
        current = arsenal_orders.create_order('current-user', 'CurrentUser', 'wotb_gold_8500', 0)

        reply = ironblood_arsenal._credentials_received_queue_reply(current)

    assert reply == '当前排队订单：2单\n预计用时：约30分钟，Alyx 会盯着进度喵。'
    assert 'QQMA' not in reply
    assert '尚未拉起' not in reply


def test_master_confirm_complete_clears_credentials_and_deducts_merit():
    calls: dict = {}
    logout_evidence_calls: list[tuple[str, str]] = []
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        lifecycle_patch = Patch(
            qqma_recharge_session_lifecycle,
            'record_operator_logout_evidence',
            lambda order_id, operator_user_id: logout_evidence_calls.append((order_id, operator_user_id)) or {
                'ok': True,
                'recorded': True,
                'state': 'CLEANED',
            },
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, lifecycle_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_gold_8500', 50)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')
            arsenal_orders.set_account_field(oid, '10001', 'server', 'asia')
            arsenal_orders.set_login_credentials(oid, '10001', 'leon@example.com', 'secret-password')

            assert_handled(route(f'确认收款 {oid}', user_id='534612161'), '已确认收款')
            assert calls['deducts'][0][1] == 50
            assert_handled(route(f'完成订单 {oid}', user_id='534612161'), '订单已完成并清除凭据')

            done = arsenal_orders.get_order(oid)
            assert done and done['status'] == 'completed'
            acct = done.get('wotb_account') or {}
            pw = acct.get('account_passwords') or {}
            assert acct.get('login_account') == ''
            assert pw.get('login_account') == ''
            assert pw.get('password_ciphertext') == ''
            assert 'secret-password' not in arsenal_orders.ORDERS_PATH.read_text(encoding='utf-8')
            assert logout_evidence_calls == [(oid, '534612161')]


def test_group_arsenal_keyword_in_instruction_does_not_consume_qqma_prompt():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        result = ironblood_arsenal.try_handle('私聊告诉图中的用户，氪金代充可以找你低价购买', {'scene': 'group', 'user_id': '10001', 'group_id': '111'})
        assert result is None
        assert not (arsenal_orders.SESSIONS_PATH.exists() and json.loads(arsenal_orders.SESSIONS_PATH.read_text(encoding='utf-8')).get('sessions'))


def test_group_explicit_arsenal_safety_commands_still_prompt_private_chat():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        assert_handled(ironblood_arsenal.try_handle('功勋充值', {'scene': 'group', 'user_id': '10001', 'group_id': '111'}), '只支持私聊')
        assert_handled(ironblood_arsenal.try_handle('确认收款 ARM123', {'scene': 'group', 'user_id': '10001', 'group_id': '111'}), '只支持私聊')
        assert ironblood_arsenal.try_handle('我要代充金币', {'scene': 'group', 'user_id': '10001', 'group_id': '111'}) is None


def test_group_arsenal_session_ignores_invalid_numeric_chatter():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        ctx_group = {'scene': 'group', 'user_id': '10001', 'group_id': '111'}

        for session in (
            {'step': 'arsenal_menu'},
            {'step': 'shop_front'},
            {'step': 'shop_front_series', 'series_key': 'gold'},
            {'step': 'product'},
        ):
            arsenal_orders.set_session('10001', session)
            assert ironblood_arsenal.try_handle('666', ctx_group) is None

        arsenal_orders.set_session('10001', {'step': 'arsenal_menu'})
        assert_handled(ironblood_arsenal.try_handle('1', ctx_group), '回复数字选择商品')


def test_arsenal_category_menu_command_no_longer_opens_old_tabs():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        assert_handled(route('军火库'), '铁血军火库')
        menu = assert_handled(route('商品分类'), '【铁血军火库】')
        assert '请选择商品分类' not in menu, menu
        assert '1. 当红爆款\n2. 优惠\n3. 资源\n4. 坦克\n5. 金币\n6. 高级账号\n7. 集装箱\n8. 限时礼包\n9. 功勋充值\n0. 返回' not in menu, menu
        assert '坦克礼包' not in menu, menu
        assert '通行证' not in menu, menu
        assert '限时活动/其他' not in menu, menu


def test_shop_front_menu_is_curated_and_series_expandable():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.PAYMENT_QR_PATH.write_text(json.dumps({
            'version': 1,
            'payment_qr': {
                'default': {
                    'payment_method': 'qr_alipay_wechat',
                    'payment_qr_id': 'test_qr',
                    'display_text': '请使用下方支付宝或微信收款码付款。',
                    'image_paths': ['/tmp/payment_qr.png'],
                },
            },
        }, ensure_ascii=False), encoding='utf-8')
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'wotb_ingame_pass_advanced_usd',
                    'name': '进阶战令',
                    'category': 'discount',
                    'base_price_cny': 38,
                    'contents': ['本期行动进阶战令', '解锁进阶奖励线'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_essentials_bundle_cn',
                    'name': '必备礼包',
                    'category': 'hot',
                    'base_price_cny': 6,
                    'contents': ['1天高级账号', '500金币', '250,000银币'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_container_titan_jpanther_i_x1_usd',
                    'name': 'Titan JPanther II 集装箱 x1',
                    'category': 'container',
                    'base_price_cny': 18,
                    'contents': ['Titan JPanther II 集装箱 x1'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_gold_500_usd',
                    'name': '250金币',
                    'category': 'gold',
                    'base_price_cny': 6,
                    'contents': ['250金币'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_bundle_strangers_squad_usd',
                    'name': '陌生人小队',
                    'category': 'limited_bundle',
                    'base_price_cny': 181,
                    'contents': ['幸运VIII级集装箱 x1', '幸运VII级集装箱 x1', '幸运VI级集装箱 x1', '幸运V级集装箱 x1'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_container_lucky_tier_viii_usd',
                    'name': '幸运VIII级',
                    'category': 'container',
                    'base_price_cny': 89,
                    'contents': ['幸运VIII级集装箱 x1'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_container_lucky_tier_viii_x3_usd',
                    'name': '幸运VIII级 x3',
                    'category': 'container',
                    'base_price_cny': 233,
                    'contents': ['幸运VIII级集装箱 x3'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_container_lucky_tier_vii_usd',
                    'name': '幸运VII级',
                    'category': 'container',
                    'base_price_cny': 63,
                    'contents': ['幸运VII级集装箱 x1'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_container_lucky_tier_vi_usd',
                    'name': '幸运VI级',
                    'category': 'container',
                    'base_price_cny': 50,
                    'contents': ['幸运VI级集装箱 x1'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_container_lucky_tier_v_usd',
                    'name': '幸运V级',
                    'category': 'container',
                    'base_price_cny': 38,
                    'contents': ['幸运V级集装箱 x1'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_subscription_rewards_7d_usd',
                    'name': '订阅资',
                    'category': 'limited_bundle',
                    'base_price_cny': 27,
                    'contents': ['7天订阅奖励', '金币 1,750', '银币 600,000'],
                    'status': 'available',
                    'order_enabled': True,
                    'purchase_limit_remaining': 1,
                },
                {
                    'sku': 'wotb_ingame_subscription_essential_bundle_cn',
                    'name': '必备礼包订阅',
                    'category': 'limited_bundle',
                    'base_price_cny': 53,
                    'standard_price_cny': 68,
                    'usd_price': 9.99,
                    'contents': ['5天每日奖励', '金币 3,750', '活动代币 x25', '黑色集装箱 x6', '金色集装箱 x1', '蓝色集装箱 x1'],
                    'status': 'available',
                    'order_enabled': True,
                    'purchase_limit_remaining': 1,
                },
                {
                    'sku': 'wotb_ingame_bundle_glory_hunter_usd',
                    'name': '荣耀猎手',
                    'category': 'tank',
                    'base_price_cny': 155,
                    'contents': ['VIII Lansen C 坦克', 'VIII AMX CDA 105 坦克', '集装箱 x2'],
                    'status': 'available',
                    'order_enabled': True,
                    'purchase_limit_remaining': 1,
                },
                {
                    'sku': 'wotb_ingame_tank_ix_kanonenjagdpanzer_105_usd',
                    'name': 'IX Kanonenjagdpanzer 105',
                    'category': 'tank',
                    'base_price_cny': 125,
                    'standard_price_cny': 163,
                    'usd_price': 24.99,
                    'contents': ['IX Kanonenjagdpanzer 105 坦克', '页岩炫彩涂装', '车位 x1'],
                    'status': 'available',
                    'order_enabled': True,
                    'purchase_limit_remaining': 1,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x1_cn',
                    'name': '占卜机 x1',
                    'category': 'container',
                    'base_price_cny': 11,
                    'standard_price_cny': 12,
                    'usd_price': 1.99,
                    'contents': ['占卜机 x1'],
                    'image_paths': ['/tmp/fortune_machine_series.jpg'],
                    'status': 'available',
                    'order_enabled': True,
                    'purchase_limit_remaining': 1,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x3_cn',
                    'name': '占卜机 x3',
                    'category': 'container',
                    'base_price_cny': 22,
                    'standard_price_cny': 25,
                    'usd_price': 3.99,
                    'contents': ['占卜机 x3'],
                    'image_paths': ['/tmp/fortune_machine_series.jpg'],
                    'status': 'available',
                    'order_enabled': True,
                    'purchase_limit_remaining': 1,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x5_cn',
                    'name': '占卜机 x5',
                    'category': 'container',
                    'base_price_cny': 53,
                    'standard_price_cny': 68,
                    'usd_price': 9.99,
                    'contents': ['占卜机 x5'],
                    'image_paths': ['/tmp/fortune_machine_series.jpg'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x7_cn',
                    'name': '占卜机 x7',
                    'category': 'container',
                    'base_price_cny': 58,
                    'standard_price_cny': 73,
                    'usd_price': 10.99,
                    'contents': ['占卜机 x7'],
                    'image_paths': ['/tmp/fortune_machine_series.jpg'],
                    'status': 'available',
                    'order_enabled': True,
                    'purchase_limit_remaining': 1,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x10_cn',
                    'name': '占卜机 x10',
                    'category': 'container',
                    'base_price_cny': 100,
                    'standard_price_cny': 128,
                    'usd_price': 19.99,
                    'contents': ['占卜机 x10'],
                    'image_paths': ['/tmp/fortune_machine_series.jpg'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x20_cn',
                    'name': '占卜机 x20',
                    'category': 'container',
                    'base_price_cny': 180,
                    'standard_price_cny': 238,
                    'usd_price': 35.99,
                    'contents': ['占卜机 x20'],
                    'image_paths': ['/tmp/fortune_machine_series.jpg'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x50_cn',
                    'name': '占卜机 x50',
                    'category': 'container',
                    'base_price_cny': 400,
                    'standard_price_cny': 518,
                    'usd_price': 79.99,
                    'contents': ['占卜机 x50'],
                    'image_paths': ['/tmp/fortune_machine_series.jpg'],
                    'status': 'available',
                    'order_enabled': True,
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')

        assert_handled(route('军火库'), '铁血军火库')
        front = assert_handled(route('1'), '【铁血军火库｜精选商品】')
        assert '请选择商品分类' not in front, front
        assert front.index('--优惠--') < front.index('--坦克--') < front.index('--金币/金券--') < front.index('--集装箱--') < front.index('--限时礼包--'), front
        assert '1. 【进阶战令】¥38' in front, front
        assert '【必备礼包】' not in front, front
        assert 'Titan JPanther II 集装箱 系列' not in front, front
        assert '陌生人小队系列' not in front, front
        assert '【占卜机系列】' in front, front
        assert front.index('--集装箱--') < front.index('【占卜机系列】') < front.index('--限时礼包--') < front.index('【必备礼包订阅】'), front
        assert '【金币/金券】' in front, front
        assert '【订阅资】¥27' in front, front
        assert '【必备礼包订阅】¥57' in front, front
        assert '5天每日奖励；金币 3,750；活动代币 x25；黑色集装箱 x6；金色集装箱 x1；蓝色集装箱 x1' in front, front
        assert '商品收录标准：军火库优先录入金币:人民币比率≥50的礼包' in front, front

        gold = assert_handled(route('金币/金券'), '【金币/金券】')
        assert '250金币｜¥6' in gold, gold

        assert_handled(route('0'), '【铁血军火库｜精选商品】')
        gold = assert_handled(route('金币/金券'), '【金币/金券】')
        assert '250金币｜¥6' in gold, gold
        assert_handled(route('0'), '【铁血军火库｜精选商品】')
        fortune_entry = next(entry for entry in arsenal_catalog.shop_front_entries() if entry.get('title') == '占卜机系列')
        fortune = assert_handled(route(str(fortune_entry['slot'])), '【占卜机系列】')
        assert '1. 占卜机 x1｜¥12' in fortune, fortune
        assert '2. 占卜机 x3｜¥23' in fortune, fortune
        assert '3. 占卜机 x5｜¥57' in fortune, fortune
        assert '4. 占卜机 x7｜¥62' in fortune, fortune
        assert '5. 占卜机 x10｜¥112' in fortune, fortune
        assert '6. 占卜机 x20｜¥202' in fortune, fortune
        assert '7. 占卜机 x50｜¥448' in fortune, fortune
        selected = assert_handled(route('1'), '占卜机 x1')
        assert 'MEDIA:/tmp/fortune_machine_series.jpg' in selected, selected
        direct_order = assert_handled(route('下单'), '订单已创建')
        assert '请扫码付款' in direct_order, direct_order
        assert 'MEDIA:' in direct_order, direct_order
        order = only_order()
        assert order['sku'] == 'wotb_ingame_fortune_machine_x1_cn', order
        assert order['merit_used'] == 0, order


def test_fixed_usd_rate_formula_pricing_anchor():
    assert arsenal_catalog.FIXED_USD_PRICE_FORMULA_CEILING == 20.0
    assert arsenal_catalog.FIXED_USD_PRICE_K == 110 / 19
    assert arsenal_catalog.FIXED_USD_PRICE_D == 4 / 19
    assert arsenal_catalog.FIXED_USD_RATE_ABOVE_CEILING == 5.8
    assert arsenal_catalog.EUR_TO_USD_PRICE_DIVISOR == 1.20
    assert arsenal_catalog.EBAY_LISTING_EUR_DISCOUNT_RATE == 0.75
    assert arsenal_catalog.FIXED_USD_RATE_PRICING_ANCHOR == 'direct_usd_price_formula_v12'
    assert arsenal_catalog.usd_price_from_standard_cny(6) == 0.99
    assert arsenal_catalog.usd_price_from_standard_cny(30) == 4.99
    assert arsenal_catalog.usd_price_from_standard_cny(37.43) == 5.99
    assert arsenal_catalog.usd_price_from_standard_cny(50) == 7.99
    assert arsenal_catalog.usd_price_from_standard_cny(73) == 10.99
    assert arsenal_catalog.usd_price_from_standard_cny(92.52) == 14.99
    assert arsenal_catalog.usd_price_from_standard_cny(98) == 14.99
    assert arsenal_catalog.usd_price_from_standard_cny(263.27) == 39.99
    assert arsenal_catalog.usd_price_from_standard_cny(163) == 24.99
    assert arsenal_catalog.usd_price_from_standard_cny(155) == 24.99
    assert arsenal_catalog.usd_price_from_standard_cny(238) == 35.99
    assert arsenal_catalog.usd_price_from_standard_cny(518) == 79.99
    assert arsenal_catalog.usd_price_from_standard_cny(644.28) == 99.99
    # USD 20 and above continue the effective rate reached by the linear
    # portion at the ceiling; for the current anchors that rate is 5.8.
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(1) == 6
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(7) == 41
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(8) == 47
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(19.99) == 116
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(20) == 116
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(20.01) == 117
    assert arsenal_catalog.fixed_usd_rate_from_usd(20) == 5.8
    # Any fractional CNY result rounds upward; exact integers remain unchanged.
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(7.1) == 42
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(9.99) == 59
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(24.99) == 145
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(None) is None
    repriced = arsenal_catalog.apply_fixed_usd_pricing({'usd_price': 9.99})
    assert repriced['base_price_cny'] == 59
    assert repriced['pricing_anchor'] == 'direct_usd_price_formula_v12'
    assert arsenal_catalog.usd_price_from_eur(6.99) == 5.99
    assert arsenal_catalog.fixed_recharge_price_cny_from_eur(6.99) == 35
    assert arsenal_catalog.usd_price_from_eur(8.99) == 7.49
    assert arsenal_catalog.usd_price_from_eur(23.99) == 19.99
    assert arsenal_catalog.fixed_recharge_price_cny_from_eur(23.99) == 116
    assert arsenal_catalog.ebay_listing_price_eur_from_screenshot_eur(23.99) == 17.99
    assert arsenal_catalog.ebay_listing_price_eur_from_screenshot_eur(32.99) == 24.74
    assert arsenal_catalog.ebay_listing_price_eur_from_screenshot_eur(None) is None


def test_shop_front_series_uses_backend_category_ignoring_legacy_frontend_tag():
    assert ironblood_arsenal._shop_front_entry_section(
        {'type': 'series', 'series_key': 'awesome_container', 'category': 'discount', 'frontend_category': 'container'},
        None,
    ) == 'discount'


def test_shop_front_series_collapses_repeated_contents_once():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'entries': [
                {
                    'slot': 1,
                    'type': 'series',
                    'series_key': 'elc_amx_901_container_20260724',
                    'title': 'ELC AMX-901集装箱系列',
                    'frontend_category': 'container',
                    'skus': ['elc_x1', 'elc_x2', 'elc_x3'],
                },
            ],
            'products': [
                {
                    'sku': 'elc_x1',
                    'name': 'ELC AMX-901集装箱 x1',
                    'category': 'discount',
                    'frontend_category': 'container',
                    'base_price_cny': 16,
                    'contents': [
                        'ELC AMX-901集装箱 x1',
                        '3% 几率掉落法国 VIII 级收藏轻型坦克 ELC AMX-901',
                        '保底奖励进度 0/39',
                        '可能包含金币、银币、头像、强化器与奖励道具',
                    ],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'elc_x2',
                    'name': 'ELC AMX-901集装箱 x2',
                    'category': 'discount',
                    'frontend_category': 'container',
                    'base_price_cny': 27,
                    'contents': [
                        'ELC AMX-901集装箱 x2',
                        '3% 几率掉落法国 VIII 级收藏轻型坦克 ELC AMX-901',
                        '保底奖励进度 0/39',
                        '可能包含金币、银币、头像、强化器与奖励道具',
                    ],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'elc_x3',
                    'name': 'ELC AMX-901集装箱 x3',
                    'category': 'discount',
                    'frontend_category': 'container',
                    'base_price_cny': 37,
                    'contents': [
                        'ELC AMX-901集装箱 x3',
                        '3% 几率掉落法国 VIII 级收藏轻型坦克 ELC AMX-901',
                        '保底奖励进度 0/39',
                        '可能包含金币、银币、头像、强化器与奖励道具',
                    ],
                    'status': 'available',
                    'order_enabled': True,
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')

        with Patch(arsenal_catalog, '_self_heal_shop_front_from_live_catalog', lambda: None):
            menu = ironblood_arsenal._shop_series_menu('elc_amx_901_container_20260724', '10001')

        assert '内容：3% 几率掉落法国 VIII 级收藏轻型坦克 ELC AMX-901；保底奖励进度 0/39；可能包含金币、银币、头像、强化器与奖励道具' in menu, menu
        assert '1. ELC AMX-901集装箱 x1｜¥16' in menu, menu
        assert '2. ELC AMX-901集装箱 x2｜¥27' in menu, menu
        assert '3. ELC AMX-901集装箱 x3｜¥37' in menu, menu
        assert menu.count('保底奖励进度 0/39') == 1, menu
        assert 'ELC AMX-901集装箱 x1（3% 几率掉落' not in menu, menu


def test_product_menu_shows_contents_and_gold_ticket_category():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'gold_base',
                    'name': '15,500金币',
                    'category': 'gold',
                    'base_price_cny': 192.31,
                    'contents': ['15,500金币'],
                    'display_price_pending': True,
                    'order_enabled': False,
                    'status': 'available',
                },
                {
                    'sku': 'ticket_3',
                    'name': '金色票券 x3',
                    'category': 'gold',
                    'base_price_cny': 9.11,
                    'contents': ['金色票券 x3', '可用于特殊抽奖/拍卖'],
                    'display_price_pending': True,
                    'order_enabled': False,
                    'status': 'available',
                },
                {
                    'sku': 'surprise_1',
                    'name': '超级惊喜 x1',
                    'category': 'container',
                    'base_price_cny': 22.85,
                    'contents': ['超级惊喜集装箱 x1', '可能开出金币或对应载具'],
                    'display_price_pending': True,
                    'order_enabled': False,
                    'status': 'available',
                },
                {
                    'sku': 'british_x15_gold',
                    'name': '英国集装箱 x15',
                    'category': 'container',
                    'base_price_cny': 13500,
                    'price_currency': 'gold',
                    'display_price_pending': True,
                    'order_enabled': False,
                    'status': 'available',
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        assert_handled(route('军火库'), '铁血军火库')
        assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
        gold = assert_handled(route('金币/金券'), '金色票券 x3（可用于特殊抽奖/拍卖）｜待定')
        assert gold.index('【金币】') < gold.index('15,500金币｜待定') < gold.index('【金票】') < gold.index('金色票券 x3'), gold
        assert '15,500金币｜待定' in gold, gold
        assert '15,500金币=31,000金币' not in gold, gold
        assert '首次购买可能触发游戏内双倍活动' in gold, gold
        assert '内容：' not in gold, gold
        assert '15,500金币（' not in gold, gold

        assert all(p.get('price_currency') != 'gold' for p in arsenal_catalog.list_products('container'))
        assert_handled(route('0'), '【铁血军火库｜精选商品】')


def test_catalog_filters_expired_limited_products():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'limited_live',
                    'name': '仍在售限时礼包',
                    'category': 'limited_bundle',
                    'base_price_cny': 20,
                    'contents': ['限时商品'],
                    'status': 'available',
                    'expires_at': '2099-01-01T00:00:00+08:00',
                },
                {
                    'sku': 'limited_expired',
                    'name': '已过期限时礼包',
                    'category': 'limited_bundle',
                    'base_price_cny': 10,
                    'contents': ['限时商品'],
                    'status': 'available',
                    'expires_at': '2026-01-01T00:00:00+08:00',
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        rows = arsenal_catalog.list_products('limited_bundle')
        assert [row['sku'] for row in rows] == ['limited_live']
        all_rows = arsenal_catalog.list_products('limited_bundle', include_unavailable=True)
        assert {row['sku'] for row in all_rows} == {'limited_live', 'limited_expired'}


def test_catalog_stock_remaining_count_is_not_lifecycle_expiry():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'stock_limited_count',
                    'name': '仅限购次数商品',
                    'category': 'limited_bundle',
                    'base_price_cny': 20,
                    'contents': ['限购库存商品'],
                    'status': 'available',
                    'observed_remaining': '剩余1',
                    'order_enabled': True,
                },
                {
                    'sku': 'time_limited_expired',
                    'name': '真实倒计时商品',
                    'category': 'limited_bundle',
                    'base_price_cny': 10,
                    'contents': ['限时商品'],
                    'status': 'available',
                    'observed_remaining': '2天1时',
                    'expires_at': '2026-01-01T00:00:00+08:00',
                    'order_enabled': True,
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        rows = arsenal_catalog.list_products('limited_bundle')
        assert [row['sku'] for row in rows] == ['stock_limited_count']
        assert 'observed_remaining' not in rows[0]


def test_sweep_expired_products_updates_catalog_and_prunes_shop_front():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        products = [
            {
                'sku': 'expired_front_product',
                'name': '过期前台商品',
                'category': 'limited_bundle',
                'base_price_cny': 10,
                'contents': ['限时商品'],
                'status': 'available',
                'order_enabled': True,
                'expires_at': '2026-01-01T00:00:00+08:00',
            },
            {
                'sku': 'live_front_product',
                'name': '仍在售前台商品',
                'category': 'limited_bundle',
                'base_price_cny': 20,
                'contents': ['仍在售商品'],
                'status': 'available',
                'order_enabled': True,
                'expires_at': '2099-01-01T00:00:00+08:00',
            },
            {
                'sku': 'expired_series_only',
                'name': '过期系列商品',
                'category': 'discount',
                'base_price_cny': 30,
                'contents': ['系列商品'],
                'status': 'available',
                'order_enabled': True,
                'expires_at': '2026-01-02T00:00:00+08:00',
            },
        ]
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': products,
            'collection_standard': '测试精选',
            'entries': [
                {'slot': 1, 'type': 'product', 'sku': 'expired_front_product', 'show_contents': True},
                {'slot': 2, 'type': 'product', 'sku': 'live_front_product', 'show_contents': True},
                {'slot': 3, 'type': 'series', 'series_key': 'expired_series', 'title': '过期系列', 'skus': ['expired_series_only']},
                {'slot': 4, 'type': 'merit_recharge', 'title': '军团功勋充值'},
            ],
        }, ensure_ascii=False), encoding='utf-8')

        result = arsenal_catalog.sweep_expired_products(force=True)

        assert result['changed'] is True
        assert set(result['expired_skus']) == {'expired_front_product', 'expired_series_only'}
        assert result['removed_front_product_skus'] == ['expired_front_product']
        assert result['removed_front_series_keys'] == ['expired_series']
        assert set(result['removed_product_skus']) == {'expired_front_product', 'expired_series_only'}
        assert arsenal_catalog.get_product('expired_front_product') is None
        assert arsenal_catalog.get_product('expired_series_only') is None

        entries = arsenal_catalog.shop_front_entries()
        assert [entry['slot'] for entry in entries] == [1, 2]
        assert [entry.get('series_key') or entry.get('type') for entry in entries] == ['gold', 'merit_recharge']
        assert arsenal_catalog.get_product('live_front_product') is None


def test_prune_catalog_to_shop_front_deletes_non_front_products_but_keeps_front_reachable_series_and_gold() -> None:
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        products = [
            {
                'sku': 'advanced_pass',
                'name': '进阶战令',
                'category': 'discount',
                'base_price_cny': 36,
                'status': 'available',
                'order_enabled': True,
            },
            {
                'sku': 'gold_party_x1',
                'name': '黄金派对集装箱 x1',
                'category': 'discount',
                'base_price_cny': 30,
                'status': 'available',
                'order_enabled': True,
                'series_key': 'gold_party_container',
            },
            {
                'sku': 'gold_party_x5',
                'name': '黄金派对集装箱 x5',
                'category': 'discount',
                'base_price_cny': 98,
                'status': 'available',
                'order_enabled': True,
                'series_key': 'gold_party_container',
            },
            {
                'sku': 'wotb_gold_8500',
                'name': '8500金币',
                'category': 'gold',
                'base_price_cny': 68,
                'status': 'available',
                'order_enabled': True,
            },
            {
                'sku': 'anniversary_task',
                'name': '周年庆任务战令',
                'category': 'discount',
                'base_price_cny': 76,
                'status': 'expired',
                'order_enabled': True,
            },
            {
                'sku': 'off_front_hidden',
                'name': '旧隐藏礼包',
                'category': 'discount',
                'base_price_cny': 12,
                'status': 'available',
                'order_enabled': True,
            },
        ]
        entries = [
            {'slot': 1, 'type': 'product', 'sku': 'advanced_pass'},
            {'slot': 2, 'type': 'series', 'series_key': 'gold_party_container', 'title': '黄金派对集装箱系列', 'skus': ['gold_party_x1', 'gold_party_x5']},
            {'slot': 3, 'type': 'category_series', 'series_key': 'gold', 'title': '金币/金券', 'category': 'gold'},
            {'slot': 4, 'type': 'merit_recharge', 'title': '军团功勋充值'},
        ]
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': products,
            'entries': entries,
        }, ensure_ascii=False), encoding='utf-8')

        result = arsenal_catalog.prune_catalog_to_shop_front(entries=entries)

        assert result['changed'] is True
        assert set(result['removed_skus']) == {'anniversary_task', 'off_front_hidden'}
        raw = json.loads(arsenal_catalog.SHOP_FRONT_PATH.read_text(encoding='utf-8'))
        assert [row['sku'] for row in raw['products']] == [
            'gold_party_x1',
            'advanced_pass',
            'gold_party_x5',
            'wotb_gold_8500',
        ]


def test_shop_front_self_heals_when_only_static_entries_remain() -> None:
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        products = [
            {
                'sku': 'awesome_x1',
                'name': '“超赞！”集装箱 x1',
                'category': 'discount',
                'base_price_cny': 25,
                'price_currency': 'CNY',
                'order_enabled': True,
                'status': 'available',
            },
            {
                'sku': 'awesome_x3',
                'name': '“超赞！”集装箱 x3',
                'category': 'discount',
                'base_price_cny': 45,
                'price_currency': 'CNY',
                'order_enabled': True,
                'status': 'available',
            },
            {
                'sku': 'spht_x1',
                'name': 'SPHT集装箱 x1',
                'category': 'discount',
                'base_price_cny': 46,
                'price_currency': 'CNY',
                'order_enabled': True,
                'status': 'available',
            },
            {
                'sku': 'spht_x10',
                'name': 'SPHT集装箱 x10',
                'category': 'tank',
                'base_price_cny': 145,
                'price_currency': 'CNY',
                'order_enabled': True,
                'status': 'available',
            },
            {
                'sku': 'premium_7d',
                'name': '7天高级账号',
                'category': 'premium',
                'base_price_cny': 21,
                'contents': ['7天高级账号'],
                'price_currency': 'CNY',
                'order_enabled': True,
                'status': 'available',
            },
            {
                'sku': 'resource_pack',
                'name': '金币源泉',
                'category': 'resource',
                'base_price_cny': 46,
                'contents': ['3,500金币', '10个资源/强化类道具'],
                'price_currency': 'CNY',
                'order_enabled': True,
                'status': 'available',
            },
            {
                'sku': 'wotb_gold_8500',
                'name': '8500金币',
                'category': 'gold',
                'base_price_cny': 68,
                'price_currency': 'CNY',
                'order_enabled': True,
                'status': 'available',
            },
        ]
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': products,
            'entries': [
                {'slot': 1, 'type': 'category_series', 'series_key': 'gold', 'title': '金币/金券', 'category': 'gold'},
                {'slot': 2, 'type': 'merit_recharge', 'title': '军团功勋充值'},
            ],
        }, ensure_ascii=False), encoding='utf-8')

        entries = arsenal_catalog.shop_front_entries()

        assert [entry.get('series_key') or entry.get('sku') or entry.get('type') for entry in entries] == [
            'spht_x1',
            'spht_x10',
            'gold',
            'merit_recharge',
        ]
        assert not any(str(entry.get('sku') or '') in {'premium_7d', 'resource_pack'} for entry in entries), entries
        series_entries = [entry for entry in entries if str(entry.get('type') or '') == 'series']
        assert len(series_entries) == 0, entries
        front = ironblood_arsenal._shop_front_menu('heal-user')
        assert '“超赞！”集装箱系列' not in front, front
        assert 'SPHT集装箱 x1' in front and 'SPHT集装箱 x10' in front, front
        assert '--优惠--' in front and '--坦克--' in front, front
        assert '--集装箱--' not in front, front
        assert '金币/金券' in front, front
        assert arsenal_catalog._shop_front_needs_live_catalog_rebuild(arsenal_catalog.shop_front_entries()) is False


def test_shop_front_self_heals_when_live_products_exist_only_in_canonical_product_store() -> None:
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'updated_at': '',
            'products': [
                {
                    'sku': 'front_pass',
                    'name': '进阶战令',
                    'category': 'discount',
                    'base_price_cny': 36,
                    'contents': ['进阶战令'],
                    'price_currency': 'CNY',
                    'order_enabled': True,
                    'status': 'available',
                },
                {
                    'sku': 'push_offer',
                    'name': 'The Perfect Offer',
                    'category': 'discount',
                    'base_price_cny': 87,
                    'contents': ['限时推送礼包'],
                    'price_currency': 'CNY',
                    'order_enabled': True,
                    'status': 'available',
                    'backend_tags': ['推送'],
                    'ingame_shop_category_hint': 'push',
                    'store_entry_hint': 'garage_right_promo_panel',
                },
            ],
            'entries': [
                {'slot': 1, 'type': 'product', 'sku': 'front_pass', 'show_contents': True},
                {'slot': 2, 'type': 'category_series', 'series_key': 'gold', 'title': '金币/金券', 'category': 'gold'},
                {'slot': 3, 'type': 'merit_recharge', 'title': '军团功勋充值'},
            ],
        }, ensure_ascii=False), encoding='utf-8')

        entries = arsenal_catalog.shop_front_entries()

        assert any(str(entry.get('sku') or '') == 'push_offer' for entry in entries), entries
        front = ironblood_arsenal._shop_front_menu('heal-user')
        assert 'The Perfect Offer' in front, front


def test_shop_front_self_heals_when_series_were_split_into_products() -> None:
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'awesome_x1',
                    'name': '“超赞！”集装箱 x1',
                    'category': 'discount',
                    'base_price_cny': 25,
                    'price_currency': 'CNY',
                    'order_enabled': True,
                    'status': 'available',
                },
                {
                    'sku': 'awesome_x3',
                    'name': '“超赞！”集装箱 x3',
                    'category': 'discount',
                    'base_price_cny': 45,
                    'price_currency': 'CNY',
                    'order_enabled': True,
                    'status': 'available',
                },
                {
                    'sku': 'spht_x1',
                    'name': 'SPHT集装箱 x1',
                    'category': 'discount',
                    'base_price_cny': 46,
                    'price_currency': 'CNY',
                    'order_enabled': True,
                    'status': 'available',
                },
                {
                    'sku': 'spht_x10',
                    'name': 'SPHT集装箱 x10',
                    'category': 'tank',
                    'base_price_cny': 145,
                    'price_currency': 'CNY',
                    'order_enabled': True,
                    'status': 'available',
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': json.loads(arsenal_catalog.SHOP_FRONT_PATH.read_text(encoding='utf-8')).get('products', []),
            'entries': [
                {'slot': 1, 'type': 'product', 'sku': 'awesome_x1'},
                {'slot': 2, 'type': 'product', 'sku': 'awesome_x3'},
                {'slot': 3, 'type': 'product', 'sku': 'spht_x1'},
                {'slot': 4, 'type': 'product', 'sku': 'spht_x10'},
                {'slot': 5, 'type': 'category_series', 'series_key': 'gold', 'title': '金币/金券', 'category': 'gold'},
                {'slot': 6, 'type': 'merit_recharge', 'title': '军团功勋充值'},
            ],
        }, ensure_ascii=False), encoding='utf-8')

        entries = arsenal_catalog.shop_front_entries()

        assert [entry.get('series_key') or entry.get('sku') or entry.get('type') for entry in entries] == [
            'spht_x1',
            'spht_x10',
            'gold',
            'merit_recharge',
        ]


def test_shop_front_self_heal_restores_contents_for_front_products() -> None:
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'advanced_pass',
                    'name': '进阶战令',
                    'category': 'discount',
                    'base_price_cny': 38,
                    'contents': ['本期行动进阶战令', '解锁进阶奖励线'],
                    'price_currency': 'CNY',
                    'order_enabled': True,
                    'status': 'available',
                    'purchase_limit_remaining': 1,
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': json.loads(arsenal_catalog.SHOP_FRONT_PATH.read_text(encoding='utf-8')).get('products', []),
            'entries': [
                {'slot': 1, 'type': 'category_series', 'series_key': 'gold', 'title': '金币/金券', 'category': 'gold'},
                {'slot': 2, 'type': 'merit_recharge', 'title': '军团功勋充值'},
            ],
        }, ensure_ascii=False), encoding='utf-8')

        entries = arsenal_catalog.shop_front_entries()

        assert entries[0]['sku'] == 'advanced_pass', entries
        assert entries[0].get('show_contents') is True, entries
        front = ironblood_arsenal._shop_front_menu('heal-user')
        assert '解锁进阶奖励线' in front, front


def test_shop_front_self_heal_rebuilds_when_front_contains_non_frontworthy_products() -> None:
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'advanced_pass',
                    'name': '进阶战令',
                    'category': 'discount',
                    'base_price_cny': 38,
                    'contents': ['本期行动进阶战令', '解锁进阶奖励线'],
                    'price_currency': 'CNY',
                    'order_enabled': True,
                    'status': 'available',
                    'purchase_limit_remaining': 1,
                },
                {
                    'sku': 'premium_7d',
                    'name': '7天高级账号',
                    'category': 'premium',
                    'base_price_cny': 21,
                    'contents': ['7天高级账号'],
                    'price_currency': 'CNY',
                    'order_enabled': True,
                    'status': 'available',
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': json.loads(arsenal_catalog.SHOP_FRONT_PATH.read_text(encoding='utf-8')).get('products', []),
            'entries': [
                {'slot': 1, 'type': 'product', 'sku': 'advanced_pass'},
                {'slot': 2, 'type': 'product', 'sku': 'premium_7d'},
                {'slot': 3, 'type': 'category_series', 'series_key': 'gold', 'title': '金币/金券', 'category': 'gold'},
                {'slot': 4, 'type': 'merit_recharge', 'title': '军团功勋充值'},
            ],
        }, ensure_ascii=False), encoding='utf-8')

        entries = arsenal_catalog.shop_front_entries()

        assert [entry.get('sku') or entry.get('series_key') or entry.get('type') for entry in entries] == [
            'advanced_pass',
            'gold',
            'merit_recharge',
        ]
        assert entries[0].get('show_contents') is True, entries


def test_catalog_stock_fields_do_not_block_order_creation():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'account_scoped_stock_zero',
                    'name': '账号内剩余为零的商品',
                    'category': 'limited_bundle',
                    'base_price_cny': 20,
                    'usd_price': 3.99,
                    'contents': ['账号内库存信号只可由实机详情页判定'],
                    'status': 'available',
                    'observed_remaining': '剩余0',
                    'stock': 0,
                    'remaining_count': 0,
                    'available_count': 0,
                    'order_enabled': True,
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        rows = arsenal_catalog.list_products('limited_bundle')
        assert [row['sku'] for row in rows] == ['account_scoped_stock_zero']
        assert not any(field in rows[0] for field in {'observed_remaining', 'stock', 'remaining_count', 'available_count'})
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'account_scoped_stock_zero', 0)
        assert order['status'] == 'pending_pay'
        assert order['sku'] == 'account_scoped_stock_zero'


def test_expired_curated_product_cannot_display_order_or_dispatch():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'wotb_ingame_pass_advanced_usd',
                    'name': '进阶战令',
                    'category': 'discount',
                    'base_price_cny': 38,
                    'usd_price': 7.99,
                    'status': 'available',
                    'order_enabled': True,
                    'expires_at': '2099-01-01T00:00:00+08:00',
                },
                {
                    'sku': 'wotb_ingame_bundle_star_spangled_squad_usd',
                    'name': '星条旗小队',
                    'category': 'tank',
                    'base_price_cny': 129,
                    'usd_price': 24.99,
                    'status': 'available',
                    'order_enabled': True,
                    'expires_at': '2026-01-01T00:00:00+08:00',
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            assert_handled(route('军火库'), '铁血军火库')
            front = assert_handled(route('查看商品'), '进阶战令')
            assert '星条旗小队' not in front, front
            assert_handled(route('1'), '进阶战令')

            try:
                arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_ingame_bundle_star_spangled_squad_usd', 0)
            except arsenal_orders.ArsenalOrderError as exc:
                assert 'product unavailable' in str(exc)
            else:
                raise AssertionError('expired product created order')

            expired_order = {
                'order_id': 'ARMEXPIRED',
                'user_id': '10001',
                'sku': 'wotb_ingame_bundle_star_spangled_squad_usd',
                'item_name': '星条旗小队',
                'status': 'paid_confirmed',
                'paid_confirmed_at': '2026-06-07T18:00:00+08:00',
                'wotb_account': {
                    'server': 'asia',
                    'login_account': 'leon@example.com',
                    'account_passwords': {
                        'login_account': 'leon@example.com',
                        'password_ciphertext': 'cipher',
                    },
                },
            }
            try:
                arsenal_orders.build_qqma_recharge_dispatch(expired_order, '534612161')
            except arsenal_orders.ArsenalOrderError as exc:
                assert 'product unavailable' in str(exc)
            else:
                raise AssertionError('expired product dispatched to QQMA')


def test_retired_arsenal_entries_are_not_in_default_shop_front():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        entries = arsenal_catalog.shop_front_entries()
        skus = {str(entry.get('sku') or '') for entry in entries}
        series = {str(entry.get('series_key') or '') for entry in entries}
        assert 'wotb_ingame_bundle_high_alert_usd' not in skus
        assert 'wotb_ingame_bundle_steel_beast_usd' not in skus
        assert 'wotb_ingame_tank_skoda_t_56_usd' not in skus
        assert 'wotb_ingame_bundle_victory_path_usd' not in skus
        assert 'wotb_ingame_bundle_surprise_pack_usd' not in skus
        assert 'wotb_ingame_bundle_best_moment_usd' not in skus
        assert 'super_surprise' not in series
        assert 'titan_jpanther_ii' not in series
        assert 'strangers_squad' not in series


def test_arsenal_help_does_not_include_v1_internal_note():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        assert_handled(route('军火库'), '铁血军火库')
        help_reply = assert_handled(route('3'), '【铁血军火库帮助】')
        assert 'V1 不自动采购' not in help_reply, help_reply
        assert '说明：' not in help_reply, help_reply


def test_announced_reference_prices_render_without_pending_label():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'wotb_ingame_pass_advanced_usd',
                    'name': '进阶战令',
                    'category': 'discount',
                    'base_price_cny': 38,
                    'purchase_limit_remaining': 3,
                    'available_until_label': '11天17时',
                    'display_price_pending': False,
                    'order_enabled': False,
                    'status': 'available',
                },
                {
                    'sku': 'wotb_ingame_pass_extended_usd',
                    'name': '扩展战令',
                    'category': 'discount',
                    'base_price_cny': 105,
                    'display_price_pending': False,
                    'order_enabled': False,
                    'status': 'available',
                },
                {
                    'sku': 'wotb_ingame_tank_skoda_t_56_usd',
                    'name': 'Škoda T 56',
                    'category': 'tank',
                    'base_price_cny': 50,
                    'contents': ['Škoda T 56 坦克', '7天高级账号', '欧洲集装箱 x3', '超级惊喜集装箱 x3'],
                    'display_price_pending': False,
                    'order_enabled': False,
                    'status': 'available',
                },
                {
                    'sku': 'wotb_ingame_bundle_star_spangled_squad_usd',
                    'name': '星条旗小队',
                    'category': 'tank',
                    'base_price_cny': 129,
                    'display_price_pending': False,
                    'order_enabled': False,
                    'status': 'available',
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')

        assert_handled(route('军火库'), '铁血军火库')
        front = assert_handled(route('查看商品'), '1. 【进阶战令】¥38')
        assert '可购：剩余3' in front, front
        assert '有效期：11天17时' not in front, front
        assert '11天17时' not in front, front
        assert '2. 【扩展战令】¥105' in front, front

        assert '3. 【Škoda T 56】¥50' in front, front
        assert '7天高级账号；欧洲集装箱 x3；超级惊喜集装箱 x3' in front, front
        assert '内容：' not in front, front
        assert '4. 【星条旗小队】¥129' in front, front
        assert '钢铁巨兽' not in front, front


def test_zero_returns_to_previous_arsenal_menu_layer():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')

            assert_handled(route('金币/金券'), '金币/金券')
            back_to_front = assert_handled(route('0'), '【铁血军火库｜精选商品】')
            assert '请选择商品分类' not in back_to_front, back_to_front

            assert_handled(route('金币/金券'), '金币/金券')
            assert_handled(route('1'), '请选择下单方式')
            back_to_products = assert_handled(route('0'), '金币/金券')
            assert '请选择商品分类' not in back_to_products, back_to_products

            discount = assert_handled(route('1'), '请选择下单方式')
            assert '首单九折' not in discount, discount
            assert_handled(route('3'), '想抵扣多少功勋')
            back_to_discount = assert_handled(route('0'), '请选择下单方式')
            assert '首单九折' not in back_to_discount, back_to_discount
            assert '铁血军火库】\n请选择服务' not in back_to_discount, back_to_discount

            assert_handled(route('1'), '订单已创建')
            default_credentials = assert_handled(route('1'), '服务器默认：ASIA')
            assert '请选择服务器' not in default_credentials, default_credentials
            server_menu = assert_handled(route('3'), '请选择服务器')
            assert '1. ASIA' in server_menu, server_menu
            assert '2. EU' in server_menu, server_menu
            back_to_credentials = assert_handled(route('0'), '服务器默认：ASIA')
            assert '军团服务' not in back_to_credentials, back_to_credentials


def test_pending_price_products_are_display_only():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'wotb_web_18795',
                    'name': '6,000 Gold + 600 Gold',
                    'category': 'gold',
                    'base_price_cny': 91.67,
                    'display_price_pending': True,
                    'order_enabled': False,
                    'status': 'available',
                }
            ],
        }, ensure_ascii=False), encoding='utf-8')
        assert_handled(route('军火库'), '铁血军火库')
        assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
        products = assert_handled(route('金币/金券'), '6,000 Gold + 600 Gold｜待定')
        assert '¥91.67' not in products, products
        pending = assert_handled(route('1'), '当前报价待定')
        assert '最多可抵扣' not in pending, pending
        assert not (arsenal_orders.ORDERS_PATH.exists() and json.loads(arsenal_orders.ORDERS_PATH.read_text(encoding='utf-8')).get('orders'))


def test_private_default_menu_and_qqma_passthrough():
    from alyx_interaction_runtime.app import router

    calls = []
    model_calls = []

    def append_turn(*args, **kwargs):
        calls.append((args, kwargs))

    def generate_model_reply(*args, **kwargs):
        model_calls.append((args, kwargs))
        raise AssertionError('dry_run should not submit to QQMA persistent backend')

    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        patches = [
            Patch(router, 'check_rate_limit', lambda *args, **kwargs: True),
            Patch(router, 'get_recent', lambda *args, **kwargs: []),
            Patch(router, '_record_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', append_turn),
            Patch(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None),
            Patch(router, '_bot_self_id', lambda: ''),
            Patch(router, 'generate_model_reply', generate_model_reply),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
            reply, events = router.handle_message('private', '10001', '', '随便说点', message_id='m1', debug_skip_rate_limit=True, dry_run=True)
            assert '军团服务' in reply
            assert reply.startswith('你好呀！我是Alyx，你的军团助手 (≧ω≦)/~\n有什么需要帮助喵？\n\n')
            assert '\n\n☕️【军团服务】\n' in reply
            assert '1. Alyx聊天与养成\n2. 绑定WOTB账号\n3. WOTB战绩查询\n4. 兑换军团礼品码\n5. 猫猫士多店\n6. 军火库代充\n7. 基础指令\n\n🎮【军团小游戏】' in reply
            assert '\n\n🎮【军团小游戏】\n' in reply
            assert '\n\n📚【军团QA】\n' in reply
            assert reply.count('☕️【军团服务】') == 1
            assert reply.count('🎮【军团小游戏】') == 1
            assert reply.count('📚【军团QA】') == 1
            assert '【军团服务】🛠️' not in reply
            assert '🛠️【军团服务】' not in reply
            assert '【军团小游戏】🎮' not in reply
            assert '【军团QA】📚' not in reply
            assert '\n\n【军团服务】\n' not in reply
            assert '\n\n【军团小游戏】\n' not in reply
            assert '\n\n【军团QA】\n' not in reply
            assert '————————' not in reply
            assert '8. 铁血农场\n9. 牛牛决斗\n10. 末日生存' in reply
            assert '鹿管签到：发送 鹿管 / 签到' not in reply
            assert '11. 军团信条\n12. 军团编年史\n13. 军团功勋系统\n\n回复数字使用服务' in reply
            assert reply.count('军火库代充') == 1, reply
            assert '6. 铁血军火库' not in reply
            assert '铁血军火库代充' not in reply
            assert 'Alyx基础功能' not in reply
            assert '回复数字使用服务\n回复0或#返回当前主菜单\n回复88关闭聊天模式\n即将进入Alyx聊天模式❤️' in reply
            assert any(e.get('event_type') == 'arsenal_private_menu_default' for e in events)
            assert any(e.get('event_type') == 'admitted_message_terminal_handler_handled' and e.get('payload', {}).get('phase') == 'post_plugin' for e in events)
            assert not any(e.get('event_type') == 'post_primary_delivery_deferred' for e in events)
            assert ironblood_arsenal.is_passthrough_chat('10001')

            help_reply = assert_handled(route('7'), 'Alyx 基础指令')
            assert '📌【Alyx 基础指令】' in help_reply, help_reply
            assert '🎯 WOTB 战绩' in help_reply, help_reply
            assert '💎 资产与军团服务' in help_reply, help_reply
            assert 'Alyx 基础功能' not in help_reply, help_reply
            assert_handled(route('2'), '绑定')
            assert_handled(route('3'), 'WOTB 查询')
            assert_handled(route('4'), '请发送军团礼品码')
            assert_handled(route('#'), '军团服务')
            assert ironblood_arsenal.is_passthrough_chat('10001')
            with Patch(ironblood_arsenal.merit_system, 'try_handle', lambda text, ctx=None: {'handled': True, 'reply': '猫猫士多店指令返回内容'}):
                assert_handled(route('5'), '猫猫士多店指令返回内容')
            assert_handled(route('6', user_id='20001'), '铁血军火库')
            assert_handled(route('8', user_id='20002'), '铁血农场')
            assert_handled(route('10'), '末日生存')
            assert_handled(route('军火库', user_id='20001'), '铁血军火库')
            assert_handled(route('13'), '【军团功勋说明】')
            assert_handled(route('#'), '军团服务')
            assert_handled(route('1'), '需要先绑定 WOTB 账号')
            with Patch(ironblood_arsenal, '_has_wotb_binding', lambda *args, **kwargs: True), \
                 Patch(ironblood_arsenal, '_has_merit_account', lambda *args, **kwargs: False):
                assert_handled(route('1'), '需要先有功勋账户')
            with Patch(ironblood_arsenal, '_has_wotb_binding', lambda *args, **kwargs: True), \
                 Patch(ironblood_arsenal, '_has_merit_account', lambda *args, **kwargs: True):
                assert_handled(route('1'), '已进入 Alyx 对话模式。\n可发送 我的好感度 查看关系进度。\n【回复 0 或 # 返回主菜单｜回复 88 关闭聊天模式】')
                assert_handled(route('0'), '军团服务')
            reply2, events2 = router.handle_message('private', '10001', '', '继续聊天', message_id='m2', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '军团服务' not in reply2
            assert not any(e.get('event_type') == 'arsenal_private_menu_default' for e in events2)
            assert any(e.get('event_type') == 'persistent_dispatch_dry_run_skipped' for e in events2)
            assert not any(e.get('event_type') == 'persistent_direct_dispatch' for e in events2)
            assert model_calls == []
            close_reply, close_events = router.handle_message('private', '10001', '', '88', message_id='m-close', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '已关闭 Alyx 对话模式' in close_reply, close_reply
            assert not ironblood_arsenal.is_passthrough_chat('10001')
            assert not any(e.get('event_type') == 'persistent_dispatch_dry_run_skipped' for e in close_events)
            reply3, events3 = router.handle_message('private', '10001', '', '继续聊天', message_id='m3', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '军团服务' in reply3
            assert any(e.get('event_type') == 'arsenal_private_menu_default' for e in events3)
            assert len(model_calls) == 0


def test_private_arsenal_shop_front_normal_text_forwards_to_qqma():
    from alyx_interaction_runtime.app import router

    model_payloads = []

    def append_turn(*args, **kwargs):
        return None

    def generate_model_reply(payload, timeout_seconds):
        model_payloads.append((dict(payload), int(timeout_seconds)))
        return {
            'reply': 'QQMA收到普通消息',
            'safety': 'ok',
            'reason': '',
            'backend_used': 'test',
            'fallback_used': False,
            'metadata': {},
        }

    def charge_private(user_id, group_id, cost=1, quota_info=None, free_accesses=0):
        return {
            'ok': True,
            'amount': 0,
            'wallet_available': 10,
            'already_unlocked': True,
            'access_context': {'wallet_available': 10},
        }

    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        patches = [
            Patch(router, 'check_rate_limit', lambda *args, **kwargs: True),
            Patch(router, 'get_recent', lambda *args, **kwargs: []),
            Patch(router, '_record_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', append_turn),
            Patch(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None),
            Patch(router, '_bot_self_id', lambda: ''),
            Patch(router, 'generate_model_reply', generate_model_reply),
            Patch(router, 'charge_daily_qqma_access', charge_private),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            menu, _events1 = router.handle_message('private', '10001', '', '军火库', message_id='m-armory', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库】' in menu, menu
            front, _events2 = router.handle_message('private', '10001', '', '查看商品', message_id='m-shop-front', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库｜精选商品】' in front, front

            top_menu, top_events = router.handle_message('private', '10001', '', '军火库', message_id='m-armory-top', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库】' in top_menu, top_menu
            assert '【铁血军火库｜精选商品】' not in top_menu, top_menu
            assert not model_payloads, top_events
            session = arsenal_orders.get_session('10001') or {}
            assert session.get('step') == 'arsenal_menu', session

            front, _events2b = router.handle_message('private', '10001', '', '查看商品', message_id='m-shop-front-again', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库｜精选商品】' in front, front

            series, _events2c = router.handle_message('private', '10001', '', '金币/金券', message_id='m-series', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【金币/金券】' in series, series
            selected, _events2c2 = router.handle_message('private', '10001', '', '1', message_id='m-product', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert 'Alyx 已选中' in selected, selected
            top_menu_from_product, top_product_events = router.handle_message('private', '10001', '', '军火库', message_id='m-armory-product', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库】' in top_menu_from_product, top_menu_from_product
            assert 'Alyx 已选中' not in top_menu_from_product, top_menu_from_product
            assert not model_payloads, top_product_events
            session = arsenal_orders.get_session('10001') or {}
            assert session.get('step') == 'arsenal_menu', session

            local_command_expectations = [
                ('查看商品', '【铁血军火库｜精选商品】'),
                ('军火库代充', '【铁血军火库】'),
                ('功勋充值', '【功勋充值】'),
                ('金币/金券', '【金币/金券】'),
                ('限时礼包', '【限时礼包商品】'),
                ('当红爆款', '【当红爆款商品】'),
                ('我的订单', '暂无铁血军火库订单'),
                ('订单帮助', '【铁血军火库帮助】'),
                ('基础指令', 'Alyx 基础指令'),
                ('兑换军团礼品码', '请发送军团礼品码'),
            ]
            for idx, (command, expected) in enumerate(local_command_expectations, start=1):
                router.handle_message('private', '10001', '', '查看商品', message_id=f'm-local-front-{idx}', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
                local_reply, local_events = router.handle_message('private', '10001', '', command, message_id=f'm-local-command-{idx}', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
                assert expected in local_reply, (command, local_reply)
                assert not model_payloads, (command, local_events)

            front, _events2d = router.handle_message('private', '10001', '', '查看商品', message_id='m-shop-front-normal-chat', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库｜精选商品】' in front, front

            reply, events = router.handle_message('private', '10001', '', '今天正常聊天不要打开商品列表', message_id='m-normal', debug_skip_rate_limit=True, dry_run=False, debug_sync=True)
            assert reply == 'QQMA收到普通消息', reply
            assert model_payloads, events
            assert model_payloads[0][0].get('current_user_message') == '今天正常聊天不要打开商品列表', model_payloads[0][0]
            assert not reply.startswith('【铁血军火库｜精选商品】')
            assert not any(e.get('event_type') == 'arsenal_private_menu_default' for e in events), events
            assert ironblood_arsenal.is_passthrough_chat('10001')
            session = arsenal_orders.get_session('10001') or {}
            assert session.get('step') == 'qqma_chat', session
            assert (session.get('return_session') or {}).get('step') == 'shop_front', session

            back_reply, back_events = router.handle_message('private', '10001', '', '0', message_id='m-normal-back', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库】' in back_reply, back_reply
            assert not model_payloads[1:], back_events
            assert (arsenal_orders.get_session('10001') or {}).get('step') == 'arsenal_menu'

            router.handle_message('private', '10001', '', '查看商品', message_id='m-shop-front-series-back', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            series_reply, _series_events = router.handle_message('private', '10001', '', '金币/金券', message_id='m-series-back', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【金币/金券】' in series_reply, series_reply
            reply_series_chat, _series_chat_events = router.handle_message('private', '10001', '', '我要代充', message_id='m-series-chat', debug_skip_rate_limit=True, dry_run=False, debug_sync=True)
            assert reply_series_chat == 'QQMA收到普通消息', reply_series_chat
            session = arsenal_orders.get_session('10001') or {}
            assert session.get('step') == 'qqma_chat', session
            assert (session.get('return_session') or {}).get('step') == 'shop_front_series', session
            back_series_reply, back_series_events = router.handle_message('private', '10001', '', '0', message_id='m-series-back-zero', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库｜精选商品】' in back_series_reply, back_series_reply
            assert not model_payloads[2:], back_series_events
            assert (arsenal_orders.get_session('10001') or {}).get('step') == 'shop_front'


def test_private_arsenal_return_session_digit_keeps_shop_front_context():
    from alyx_interaction_runtime.app import router

    def generate_model_reply(payload, timeout_seconds):
        return {
            'reply': 'QQMA收到普通消息',
            'safety': 'ok',
            'reason': '',
            'backend_used': 'test',
            'fallback_used': False,
            'metadata': {},
        }

    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [
                {
                    'sku': 'slot_13_gold_coupon',
                    'name': '金币/金券',
                    'category': 'gold',
                    'base_price_cny': 30,
                    'contents': ['金币/金券'],
                    'status': 'available',
                    'order_enabled': True,
                },
            ],
        }, ensure_ascii=False), encoding='utf-8')
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': json.loads(arsenal_catalog.SHOP_FRONT_PATH.read_text(encoding='utf-8')).get('products', []),
            'collection_standard': '测试标准',
            'entries': [
                {'slot': 13, 'type': 'product', 'sku': 'slot_13_gold_coupon'},
            ],
        }, ensure_ascii=False), encoding='utf-8')
        patches = [
            Patch(router, 'check_rate_limit', lambda *args, **kwargs: True),
            Patch(router, 'get_recent', lambda *args, **kwargs: []),
            Patch(router, '_record_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', lambda *args, **kwargs: None),
            Patch(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None),
            Patch(router, '_bot_self_id', lambda: ''),
            Patch(router, 'generate_model_reply', generate_model_reply),
            Patch(router, 'charge_daily_qqma_access', lambda *args, **kwargs: {'ok': True, 'amount': 0, 'wallet_available': 10, 'already_unlocked': True}),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            front, _events1 = router.handle_message('private', '10001', '', '查看商品', message_id='m-shop-front-13', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            gold_entry = next(entry for entry in arsenal_catalog.shop_front_entries() if entry.get('sku') == 'slot_13_gold_coupon')
            gold_slot = int(gold_entry.get('slot') or 0)
            assert f'{gold_slot}. 【金币/金券】¥30' in front, front

            chat_reply, _events2 = router.handle_message('private', '10001', '', '普通咨询一句', message_id='m-chat-from-shop-front', debug_skip_rate_limit=True, dry_run=False, debug_sync=True)
            assert chat_reply == 'QQMA收到普通消息', chat_reply
            session = arsenal_orders.get_session('10001') or {}
            assert session.get('step') == 'qqma_chat', session
            assert (session.get('return_session') or {}).get('step') == 'shop_front', session

            selected, _events3 = router.handle_message('private', '10001', '', str(gold_slot), message_id='m-select-slot-13', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert 'Alyx 已选中：金币/金券' in selected, selected
            assert '【军团功勋说明】' not in selected, selected


def test_private_qq_auto_reply_does_not_disrupt_arsenal_discount_session():
    from alyx_interaction_runtime.app import router

    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls, available=80)
        patches = [
            Patch(router, 'check_rate_limit', lambda *args, **kwargs: True),
            Patch(router, 'get_recent', lambda *args, **kwargs: []),
            Patch(router, '_record_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', lambda *args, **kwargs: None),
            Patch(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None),
            Patch(router, '_bot_self_id', lambda: ''),
            wallet_patch,
            deduct_patch,
            grant_patch,
            send_patch,
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9]:
            menu, _events0 = router.handle_message('private', '10001', '', '军火库', message_id='m-auto-menu', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库】' in menu, menu
            front, _events1 = router.handle_message('private', '10001', '', '查看商品', message_id='m-auto-front', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库｜精选商品】' in front, front
            series, _events2 = router.handle_message('private', '10001', '', '金币/金券', message_id='m-auto-series', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【金币/金券】' in series, series
            discount, _events3 = router.handle_message('private', '10001', '', '1', message_id='m-auto-discount', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '请选择下单方式' in discount, discount
            assert (arsenal_orders.get_session('10001') or {}).get('step') == 'discount'

            suppressed, events4 = router.handle_message('private', '10001', '', '[自动回复]你好，我现在有事不在，一会再和你联系。', message_id='m-auto-reply', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert suppressed == '', suppressed
            assert any(e.get('event_type') == 'private_qq_auto_reply_suppressed' for e in events4), events4
            assert (arsenal_orders.get_session('10001') or {}).get('step') == 'discount'

            payment, _events5 = router.handle_message('private', '10001', '', '1', message_id='m-auto-order', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '订单已创建' in payment, payment
            assert '已进入 Alyx 对话模式' not in payment, payment
            assert '【军团功勋说明】' not in payment, payment


def test_private_arsenal_return_session_digit_keeps_discount_context():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls, available=80)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            assert_handled(route('军火库'), '【铁血军火库】')
            assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
            assert_handled(route('金币/金券'), '【金币/金券】')
            assert_handled(route('1'), '请选择下单方式')
            return_session = arsenal_orders.get_session('10001') or {}
            assert return_session.get('step') == 'discount', return_session
            arsenal_orders.set_session('10001', {'step': 'qqma_chat', 'return_session': return_session})

            payment = assert_handled(route('1'), '订单已创建')
            assert '已进入 Alyx 对话模式' not in payment, payment
            assert '【军团功勋说明】' not in payment, payment


def test_private_default_menu_returns_without_proactive_qqma_greeting():
    from alyx_interaction_runtime.app import router

    payloads = []
    sent = []

    def append_turn(*args, **kwargs):
        return None

    def generate_model_reply(payload, timeout_seconds):
        payloads.append((dict(payload), int(timeout_seconds)))
        return {'reply': '我在这里喵，想聊天或用菜单都可以。', 'safety': 'ok', 'reason': '', 'backend_used': 'test', 'fallback_used': False, 'run_id': 'run-proactive'}

    def send_private_reply(user_id, text, **kwargs):
        sent.append((str(user_id), str(text), dict(kwargs)))
        return {'success': True}

    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        patches = [
            Patch(router, 'check_rate_limit', lambda *args, **kwargs: True),
            Patch(router, 'get_recent', lambda *args, **kwargs: []),
            Patch(router, '_record_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', append_turn),
            Patch(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None),
            Patch(router, '_bot_self_id', lambda: ''),
            Patch(router, 'generate_model_reply', generate_model_reply),
            Patch(router, 'send_private_reply', send_private_reply),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            reply, events = router.handle_message('private', '10001', '', '随便说点', message_id='m-proactive', debug_skip_rate_limit=True, dry_run=False)
            assert '军团服务' in reply
            assert payloads == [], events
            assert sent == [], sent
            assert any(e.get('event_type') == 'arsenal_private_menu_default' for e in events), events
            assert any(e.get('event_type') == 'post_primary_delivery_deferred' for e in events), events


def test_private_hash_menu_return_returns_without_proactive_qqma_greeting():
    from alyx_interaction_runtime.app import router
    from plugins.arsenal import runtime as ironblood_arsenal

    payloads = []
    sent = []

    def append_turn(*args, **kwargs):
        return None

    def generate_model_reply(payload, timeout_seconds):
        payloads.append((dict(payload), int(timeout_seconds)))
        return {'reply': '我回来啦，继续聊还是选菜单都可以。', 'safety': 'ok', 'reason': '', 'backend_used': 'test', 'fallback_used': False, 'run_id': 'run-hash-menu'}

    def send_private_reply(user_id, text, **kwargs):
        sent.append((str(user_id), str(text), dict(kwargs)))
        return {'success': True}

    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        ironblood_arsenal.activate_private_main_menu_chat('10001')
        patches = [
            Patch(router, 'check_rate_limit', lambda *args, **kwargs: True),
            Patch(router, 'get_recent', lambda *args, **kwargs: []),
            Patch(router, '_record_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', append_turn),
            Patch(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None),
            Patch(router, '_bot_self_id', lambda: ''),
            Patch(router, 'generate_model_reply', generate_model_reply),
            Patch(router, 'send_private_reply', send_private_reply),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            reply, events = router.handle_message('private', '10001', '', '#', message_id='m-hash-menu', debug_skip_rate_limit=True, dry_run=False)
            assert '军团服务' in reply
            assert payloads == [], events
            assert sent == [], sent
            assert not any(e.get('event_type') == 'post_primary_delivery_deferred' for e in events), events
            assert ironblood_arsenal.is_passthrough_chat('10001')


def test_private_qa_menu_sends_creed_and_latest_chronicle_files():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        reset_paths(root / 'arsenal')
        creed_dir = root / '军团信条'
        chronicle_dir = root / '军团编年史'
        creed_dir.mkdir(parents=True)
        chronicle_dir.mkdir(parents=True)
        (creed_dir / '铁血信条_总览.md').write_text('总览', encoding='utf-8')
        (creed_dir / '铁血信条_二_委员会决策.md').write_text('二', encoding='utf-8')
        (creed_dir / '铁血信条_一_总篇.md').write_text('一', encoding='utf-8')
        (chronicle_dir / '铁血编年史_2015-2024版.md').write_text('2024', encoding='utf-8')
        (chronicle_dir / '铁血编年史_2015-2025版.md').write_text('2025', encoding='utf-8')

        def send_doc(user_id, file_path, **kwargs):
            calls.setdefault('docs', []).append((str(user_id), Path(file_path), dict(kwargs)))
            return {'success': True}

        with Patch(ironblood_arsenal, 'CREED_DIR', creed_dir), \
             Patch(ironblood_arsenal, 'CHRONICLE_DIR', chronicle_dir), \
             Patch(ironblood_arsenal, 'PRIVATE_DOCUMENT_DIR', root / 'private_documents'), \
             Patch(ironblood_arsenal, 'send_private_file', send_doc):
            menu = assert_handled(route('11'), '【军团信条目录】')
            assert '1. 铁血信条 一 总篇' in menu, menu
            assert '2. 铁血信条 二 委员会决策' in menu, menu
            assert '铁血信条 总览' not in menu, menu
            assert '0. 返回主菜单' in menu, menu
            assert calls.get('docs') is None

            reply = assert_handled(route('1', dry_run=False), '已发送：铁血信条 一 总篇')
            assert reply.count('已发送') == 1, reply
            assert calls['docs'][0][0] == '10001'
            assert calls['docs'][0][1].name == '铁血信条_一_总篇.txt'
            assert calls['docs'][0][1].parent == root / 'private_documents'
            assert calls['docs'][0][2]['name'] == '铁血信条_一_总篇.txt'
            assert calls['docs'][0][2]['context']['source_file_name'] == '铁血信条_一_总篇.md'

            assert_handled(route('#'), '军团服务')
            chronicle = assert_handled(route('12', dry_run=False), '已发送：铁血编年史 2015-2025版')
            assert '2015-2024版' not in chronicle, chronicle
            assert calls['docs'][1][1].name == '铁血编年史_2015-2025版.txt'
            assert calls['docs'][1][1].parent == root / 'private_documents'
            assert calls['docs'][1][2]['name'] == '铁血编年史_2015-2025版.txt'
            assert calls['docs'][1][2]['context']['source_file_name'] == '铁血编年史_2015-2025版.md'


def test_private_qa_file_failure_does_not_add_text_fallback_path():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        reset_paths(root / 'arsenal')
        chronicle_dir = root / '军团编年史'
        chronicle_dir.mkdir(parents=True)
        (chronicle_dir / '铁血编年史_2015-2025版.md').write_text('2025', encoding='utf-8')

        def send_doc(user_id, file_path, **kwargs):
            calls.setdefault('docs', []).append((str(user_id), Path(file_path), dict(kwargs)))
            return {'success': False, 'reason': 'snowluma_api_failed'}

        with Patch(ironblood_arsenal, 'CHRONICLE_DIR', chronicle_dir), \
             Patch(ironblood_arsenal, 'PRIVATE_DOCUMENT_DIR', root / 'private_documents'), \
             Patch(ironblood_arsenal, 'send_private_file', send_doc):
            result = route('12', dry_run=False)

        assert result['handled'] is True
        assert result['reply'] == '发送失败：铁血编年史 2015-2025版'
        assert 'file_text_fallback_sent' not in result
        assert len(calls['docs']) == 1


def test_private_main_menu_gift_code_redeems_once_per_user():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        reset_paths(root / 'arsenal')

        def grant(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'fund_grant'):
            calls.setdefault('grants', []).append((str(user_id), int(amount), str(reason), str(operator_user_id or ''), tx_type))
            return {'user_id': str(user_id), 'available': int(amount) + 7}, {'tx_id': 'gift-tx'}

        with Patch(ironblood_arsenal, 'LEGION_GIFT_CODE_PATH', root / 'legion_gift_codes.json'), \
             Patch(ironblood_arsenal, 'LEGION_GIFT_CODE_LOCK_PATH', root / 'legion_gift_codes.lock'), \
             Patch(ironblood_arsenal, 'fund_grant_user', grant):
            assert_handled(route('4'), '请发送军团礼品码')
            redeemed = assert_handled(route('ILOVEALYX'), '到账 50 功勋')
            assert '当前可用功勋：57' in redeemed, redeemed
            assert calls['grants'] == [('10001', 50, '军团礼品码兑换：ILOVEALYX', '10001', 'legion_gift_code')]

            duplicate = assert_handled(route('兑换军团礼品码 ILOVEALYX'), '已经兑换过')
            assert duplicate.count('已经兑换过') == 1, duplicate
            assert len(calls['grants']) == 1, calls

            other_user = assert_handled(route('兑换军团礼品码 【ilovealyx】', user_id='10002'), '到账 50 功勋')
            assert '当前可用功勋：57' in other_user, other_user
            assert len(calls['grants']) == 2, calls


def test_private_merit_menu_is_fixed_three_item_list():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        reply = assert_handled(route('13'), '【军团功勋说明】')
        assert '1. 功勋是什么' in reply, reply
        assert '2. 功勋有什么用' in reply, reply
        assert '3. 如何获取功勋' in reply, reply
        assert '0. 返回主菜单' in reply, reply
        assert reply.count('【军团功勋说明】') == 1, reply
        assert_handled(route('1'), '【功勋是什么】')
        merit_uses = assert_handled(route('2'), '【功勋有什么用】')
        assert '1. 军团服务：Alyx/QQMA 对话、WOTB 战绩查询等' in merit_uses, merit_uses
        assert '2. 铁血军火库抵扣' in merit_uses, merit_uses
        assert merit_uses.count('军团服务') == 1, merit_uses
        assert merit_uses.count('Alyx/QQMA') == 1, merit_uses
        assert merit_uses.count('WOTB 战绩查询') == 1, merit_uses
        assert '功勋可用于铁血军火库抵扣、猫猫士多店/道具消耗' not in merit_uses, merit_uses
        merit_sources = assert_handled(route('3'), '【如何获取功勋】')
        assert '4. 干部每周奖励' in merit_sources, merit_sources
        assert '5. 军团小游戏（如铁血农场农场币提现）' in merit_sources, merit_sources
        assert merit_sources.count('干部每周奖励') == 1, merit_sources
        assert merit_sources.count('军团小游戏') == 1, merit_sources
        assert '可通过每日签到、军团活动、周任务贡献奖励' not in merit_sources, merit_sources


def test_private_qqma_passthrough_uses_daily_free_access():
    from alyx_interaction_runtime.app import router

    charges = []
    payloads = []

    def charge(user_id, group_id, cost=1, quota_info=None, free_accesses=0):
        charges.append((str(user_id), str(group_id), int(cost), dict(quota_info or {}), int(free_accesses or 0)))
        return {
            'ok': True,
            'amount': 0,
            'wallet_available': None,
            'tx_id': '',
            'already_unlocked': True,
            'access_index': 1,
            'access_context': {'wallet_available': 10},
        }

    def generate_model_reply(payload, timeout_seconds):
        payloads.append(dict(payload))
        return {'reply': '收到喵', 'safety': 'ok', 'reason': '', 'backend_used': 'test', 'fallback_used': False}

    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        ironblood_arsenal._set_session('10001', 'qqma_chat')
        patches = [
            Patch(router, 'check_rate_limit', lambda *args, **kwargs: True),
            Patch(router, 'get_recent', lambda *args, **kwargs: []),
            Patch(router, '_record_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', lambda *args, **kwargs: None),
            Patch(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None),
            Patch(router, '_bot_self_id', lambda: ''),
            Patch(router, 'charge_daily_qqma_access', charge),
            Patch(router, 'generate_model_reply', generate_model_reply),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            reply, events = router.handle_message('private', '10001', '', '继续聊天', message_id='m-charge', debug_skip_rate_limit=True, debug_sync=True)
            assert reply.startswith('收到喵')
            assert charges == [('10001', '', 1, {}, 10)]
            assert payloads and not payloads[0].get('billing_note')
            assert any(e.get('event_type') == 'private_qqma_daily_access_reused' for e in events)
            assert not any(e.get('event_type') == 'private_qqma_daily_access_charged' for e in events)


def test_private_qqma_insufficient_merit_reply_includes_menu_return_hint():
    from alyx_interaction_runtime.app import router

    def charge(user_id, group_id, cost=1, quota_info=None, free_accesses=0):
        assert int(free_accesses or 0) == 10
        return {
            'ok': False,
            'error': 'insufficient_available',
            'amount': 1,
            'access_context': {'wallet_available': 0},
        }

    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        ironblood_arsenal._set_session('10001', 'qqma_chat')
        patches = [
            Patch(router, 'check_rate_limit', lambda *args, **kwargs: True),
            Patch(router, 'get_recent', lambda *args, **kwargs: []),
            Patch(router, '_record_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', lambda *args, **kwargs: None),
            Patch(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None),
            Patch(router, '_bot_self_id', lambda: ''),
            Patch(router, 'charge_daily_qqma_access', charge),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
            reply, events = router.handle_message('private', '10001', '', '继续聊天', message_id='m-insufficient', debug_skip_rate_limit=True, debug_sync=True)
            assert '功勋余额不足喵' in reply, reply
            assert reply.count('发送[我的资产]查看余额') == 1, reply
            assert reply.count('回复#返回主菜单') == 1, reply
            assert any(e.get('event_type') == 'private_qqma_daily_access_charge_failed' for e in events)


def test_private_qqma_master_bypasses_daily_access_charge():
    from alyx_interaction_runtime.app import router

    charges = []
    payloads = []

    def charge(user_id, group_id, cost=1, quota_info=None, free_accesses=0):
        charges.append((str(user_id), str(group_id), int(cost), dict(quota_info or {})))
        return {'ok': False, 'error': 'master_should_not_charge'}

    def generate_model_reply(payload, timeout_seconds):
        payloads.append(dict(payload))
        return {'reply': '主人免扣喵', 'safety': 'ok', 'reason': '', 'backend_used': 'test', 'fallback_used': False}

    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        ironblood_arsenal._set_session('534612161', 'qqma_chat')
        patches = [
            Patch(router, 'check_rate_limit', lambda *args, **kwargs: True),
            Patch(router, 'get_recent', lambda *args, **kwargs: []),
            Patch(router, '_record_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', lambda *args, **kwargs: None),
            Patch(router, '_resolve_pre_qqma_terminal_command', lambda *args, **kwargs: None),
            Patch(router, '_bot_self_id', lambda: ''),
            Patch(router, 'is_system_master', lambda user_id: str(user_id or '') == '534612161'),
            Patch(router, 'charge_daily_qqma_access', charge),
            Patch(router, 'generate_model_reply', generate_model_reply),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8]:
            reply, events = router.handle_message('private', '534612161', '', '继续聊天', message_id='m-master', debug_skip_rate_limit=True, debug_sync=True)
            assert reply.startswith('主人免扣喵')
            assert charges == []
            assert payloads and not payloads[0].get('billing_note')
            assert any(e.get('event_type') == 'private_qqma_master_quota_bypassed' for e in events)
            assert not any(e.get('event_type') in {'private_qqma_daily_access_charged', 'private_qqma_daily_access_reused'} for e in events)


def test_arsenal_auto_confirms_payment_and_dispatches_any_time_after_credentials():
    calls: dict = {}
    submissions: list[dict] = []
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [{
                'sku': 'wotb_auto_usd_test',
                'name': '自动确认测试礼包',
                'category': 'discount',
                'base_price_cny': 36,
                'usd_price': 6.99,
                'status': 'available',
                'order_enabled': True,
            }],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        submit_patch = Patch(
            qqma_recharge_dispatcher,
            'submit_recharge_dispatch',
            lambda dispatch, *, operator_user_id, runner_info=None: submissions.append({
                'dispatch': dict(dispatch),
                'operator_user_id': operator_user_id,
                'runner_info': dict(runner_info or {}),
            }) or {'submitted': True, 'session_key': 'auto-session', 'run_id': 'auto-run'},
        )
        time_patch = Patch(
            ironblood_arsenal,
            'berlin_now',
            lambda: datetime(2026, 6, 29, 11, 30, tzinfo=ZoneInfo('Europe/Berlin')),
        )
        runner_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_runner_launcher,
            'start_autonomous_login_runner',
            lambda dispatch, *, operator_user_id: {'started': True, 'pid': 456, 'mode': 'autonomous_login_bootstrap'},
        )
        lane_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_session_lifecycle,
            'lane_available',
            lambda: True,
        )
        lease_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_session_lifecycle,
            'acquire_submission',
            lambda *_args, **_kwargs: {'acquired': True},
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, submit_patch, time_patch, runner_patch, lane_patch, lease_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_auto_usd_test', 0)
            arsenal_orders.set_session('10001', {'step': 'payment', 'order_id': order['order_id']})
            paid_reply = assert_handled(route('1', dry_run=False), '请发送登录邮箱和登录密码')
            assert '订单状态：等待提交登录邮箱和密码，提交后进入处理。' in paid_reply, paid_reply

            reply = assert_handled(route('leon@example.com\nsecret-password', dry_run=False), '当前排队订单：0单')
            assert '正在拉起游戏内购买' not in reply, reply
            assert '预计用时：约10分钟' in reply, reply
            assert '自动执行窗口' not in reply, reply
            assert '已跳过 master 手动确认收款' not in reply, reply
            assert 'QQMA派发JSON' not in reply, reply
            assert 'QQMA主体执行会话' not in reply, reply
            assert 'runner工具宿主' not in reply, reply
            saved = arsenal_orders.get_order(order['order_id']) or {}
            assert saved['status'] == 'processing'
            assert saved['paid_confirmed_at']
            assert saved['master_note'].endswith('24小时自动确认收款'), saved
            deadline = time.monotonic() + 1.0
            while not submissions and time.monotonic() < deadline:
                time.sleep(0.01)
            assert submissions and submissions[0]['operator_user_id'] == ironblood_arsenal.AUTO_PAYMENT_CONFIRM_OPERATOR
            assert submissions[0]['runner_info']['started'] is True
            assert calls.get('private'), calls
            notice = calls['private'][0][1]
            assert '【铁血军火库订单已拉起】' in notice, notice
            assert '状态：订单已拉起，runner 正在自主执行。' in notice, notice
            assert '等待核验付款' not in notice, notice


def test_auto_confirmed_order_reports_busy_lane_as_queued():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [{
                'sku': 'wotb_busy_lane_test',
                'name': '固定会话占用测试礼包',
                'category': 'discount',
                'base_price_cny': 36,
                'usd_price': 6.99,
                'status': 'available',
                'order_enabled': True,
            }],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        dispatch_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue,
            'dispatch_order',
            lambda *_args, **_kwargs: {
                'started': False,
                'queued': True,
                'reason': 'fixed_recharge_session_lane_busy',
                'notice': '',
            },
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, dispatch_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_busy_lane_test', 0)
            arsenal_orders.set_session('10001', {'step': 'payment', 'order_id': order['order_id']})
            assert_handled(route('1', dry_run=False), '请发送登录邮箱和登录密码')

            result = route('leon@example.com\nsecret-password', dry_run=False)
            reply = assert_handled(result, '当前排队订单：')

    assert '正在拉起游戏内购买' not in reply
    assert '预计用时：' in reply
    assert '代充暂未启动' not in reply
    assert '尚未拉起' not in reply
    assert 'fixed_recharge_session_lane_busy' not in reply
    assert 'QQMA' not in reply
    assert result['action'] == 'arsenal_credentials_submitted_auto_confirmed_pending_dispatch'
    assert result['auto_dispatch']['dispatch']['started'] is False
    assert calls.get('private'), calls
    master_notice = calls['private'][0][1]
    assert '【铁血军火库订单已拉起】' not in master_notice
    assert '已确认收款，但代充流程尚未拉起' in master_notice


def test_auto_confirmed_native_session_uses_receipt_or_pending_not_false_failure():
    for session in [
        {'submitted': True, 'run_id': 'air-accepted'},
        {'submitted': False, 'pending': True},
        {'submitted': False, 'reason': 'submission_outcome_unknown'},
    ]:
        calls: dict = {}
        with tempfile.TemporaryDirectory() as d:
            reset_paths(Path(d))
            arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({'version': 1, 'products': [{
                'sku': 'receipt-test', 'name': '回执测试礼包', 'category': 'discount',
                'base_price_cny': 36, 'usd_price': 6.99, 'status': 'available', 'order_enabled': True,
            }]}, ensure_ascii=False), encoding='utf-8')
            wallet, deduct, grant, send = install_test_wallet_and_notices(calls)
            dispatch = Patch(ironblood_arsenal.qqma_recharge_queue, 'dispatch_order',
                             lambda *_a, **_k: {'started': False, 'queued': False, 'session': session, 'notice': ''})
            with wallet, deduct, grant, send, dispatch, Patch(ironblood_arsenal, '_auto_payment_confirm_window_open', lambda: True):
                order = arsenal_orders.create_order('10001', 'test', 'receipt-test', 0)
                arsenal_orders.set_session('10001', {'step': 'payment', 'order_id': order['order_id']})
                assert_handled(route('1', dry_run=False), '请发送登录邮箱和登录密码')
                result = route('leon@example.com\nsecret-password', dry_run=False)
                assert_handled(result, '当前排队订单：0单')
                assert '预计用时：约10分钟' in result['reply']
                assert '已拉起' not in result['reply']
                assert 'unknown_dispatch_failure' not in calls['private'][0][1]
                assert '启动失败' not in calls['private'][0][1]
                if session.get('submitted'):
                    assert '【铁血军火库订单已拉起】' not in calls['private'][0][1]
                    assert '代充任务已提交，等待 runner 初始化' in calls['private'][0][1]


def test_validation_recharge_never_sends_external_notices(monkeypatch):
    monkeypatch.setattr(qqma_recharge_login_worker, 'send_private_reply', lambda *a, **k: (_ for _ in ()).throw(AssertionError('unexpected send')))
    assert qqma_recharge_login_worker._notify_masters('test', order_id='ARMVALtest', source='test') == []
    assert qqma_recharge_login_worker._notify_order_user({'order_id': 'ARMVALtest', 'user_id': '1'}, 'test', source='test')['skipped']


def test_recharge_notice_transport_error_does_not_hide_desktop_result(monkeypatch):
    monkeypatch.setattr(qqma_recharge_login_worker, '_master_user_ids', lambda: ['1'])
    monkeypatch.setattr(qqma_recharge_login_worker, 'audit', lambda *a, **k: None)
    monkeypatch.setattr(qqma_recharge_login_worker, 'send_private_reply', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('adapter unavailable')))
    assert qqma_recharge_login_worker._notify_masters('test', order_id='ARM-real', source='test')[0]['success'] is False
    assert qqma_recharge_login_worker._notify_order_user({'order_id': 'ARM-real', 'user_id': '1'}, 'test', source='test')['success'] is False


def test_arsenal_auto_confirm_payment_window_is_always_open():
    def window_at(hour: int, minute: int = 0) -> bool:
        patch = Patch(
            ironblood_arsenal,
            'berlin_now',
            lambda: datetime(2026, 6, 29, hour, minute, tzinfo=ZoneInfo('Europe/Berlin')),
        )
        with patch:
            return ironblood_arsenal._auto_payment_confirm_window_open()

    assert window_at(0, 0) is True
    assert window_at(12, 0) is True
    assert window_at(11, 59) is True
    assert window_at(23, 59) is True


def test_qqma_recharge_queue_blocks_second_confirmed_order_until_active_finishes():
    calls: dict = {}
    submissions: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [{
                'sku': 'wotb_usd_test',
                'name': '占卜机',
                'category': 'push',
                'base_price_cny': 68,
                'usd_price': 10.99,
                'status': 'available',
                'order_enabled': True,
                'ingame_shop_category_hint': 'push',
            }],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        runner_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_runner_launcher,
            'start_autonomous_login_runner',
            lambda dispatch, *, operator_user_id: {'started': True, 'pid': 789, 'mode': 'autonomous_login_bootstrap'},
        )
        submit_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_dispatcher,
            'submit_recharge_dispatch',
            lambda dispatch, *, operator_user_id, runner_info=None: submissions.append({
                'dispatch': dict(dispatch),
                'operator_user_id': operator_user_id,
                'runner_info': dict(runner_info or {}),
            }) or {'submitted': True, 'session_key': 'test-session', 'run_id': 'test-run'},
        )
        lane_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_session_lifecycle,
            'lane_available',
            lambda: True,
        )
        lease_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_session_lifecycle,
            'acquire_submission',
            lambda *_args, **_kwargs: {'acquired': True},
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, runner_patch, submit_patch, lane_patch, lease_patch:
            first = arsenal_orders.create_order('u1', 'U1', 'wotb_usd_test', 0)
            second = arsenal_orders.create_order('u2', 'U2', 'wotb_usd_test', 0)
            for order in (first, second):
                oid = str(order.get('order_id') or '')
                user_id = str(order.get('user_id') or '')
                arsenal_orders.declare_paid(oid, user_id)
                arsenal_orders.set_account_field(oid, user_id, 'server', 'asia')
                arsenal_orders.set_login_credentials(oid, user_id, f'{user_id}@example.com', 'secret-password')

            first_reply = assert_handled(route(f"确认收款 {first['order_id']}", user_id='534612161', dry_run=False), 'QQMA派发JSON已生成')
            assert 'QQMA充值队列：当前已有订单处理中' not in first_reply, first_reply
            second_reply = assert_handled(route(f"确认收款 {second['order_id']}", user_id='534612161', dry_run=False), 'QQMA充值队列：当前已有订单处理中')

            saved_first = arsenal_orders.get_order(first['order_id']) or {}
            saved_second = arsenal_orders.get_order(second['order_id']) or {}
            assert saved_first['status'] == 'processing'
            assert saved_second['status'] == 'paid_confirmed'
            assert saved_second.get('processing_started_at') is None
            assert first['order_id'] in second_reply
            assert len(submissions) == 1
            assert submissions[0]['dispatch']['source_order_id'] == first['order_id']


def test_qqma_intervention_recharge_flow_submits_parallel_session_notice():
    calls: dict = {}
    submissions: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        reset_paths(root)
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [{
                'sku': 'wotb_usd_test',
                'name': '进阶战令',
                'category': 'discount',
                'base_price_cny': 38,
                'usd_price': 6.99,
                'status': 'available',
                'order_enabled': True,
            }],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        runner_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_runner_launcher,
            'start_autonomous_login_runner',
            lambda dispatch, *, operator_user_id: {'started': True, 'pid': 321, 'mode': 'autonomous_login_bootstrap'},
        )
        submit_patch = Patch(
            ironblood_arsenal.qqma_recharge_queue.qqma_recharge_dispatcher,
            'submit_recharge_dispatch',
            lambda dispatch, *, operator_user_id, runner_info=None: (
                submissions.append({
                    'dispatch': dispatch,
                    'operator_user_id': operator_user_id,
                    'runner_info': runner_info,
                })
                or {'submitted': True, 'session_key': 'agent:qqmanageragent:recharge:ARMTEST', 'run_id': 'run-qqma', 'reason': 'submitted_to_qqma_session'}
            ),
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, runner_patch, submit_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_usd_test', 0)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')
            arsenal_orders.set_account_field(oid, '10001', 'server', 'asia')
            arsenal_orders.set_login_credentials(oid, '10001', 'leon@example.com', 'secret-password')
            arsenal_orders.confirm_payment(oid, '534612161')

            result = ironblood_arsenal.qqma_recharge_queue.dispatch_qqma_intervention_order(
                oid,
                '534612161',
                include_runtime_notice=True,
            )

    assert result['started'] is True
    assert result['flow_mode'] == ironblood_arsenal.qqma_recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW
    assert result['session']['submitted'] is True
    assert submissions and submissions[0]['operator_user_id'] == '534612161'
    assert submissions[0]['runner_info']['pid'] == 321
    assert '当前流程线：QQMA介入代充流程' in result['notice']
    assert 'QQMA介入会话已提交' in result['notice']


def test_frontend_recharge_flow_parameter_switches_confirmed_order_entry() -> None:
    calls: dict[str, Any] = {}
    original_mode = ironblood_arsenal.AIR_FRONTEND_RECHARGE_FLOW_MODE
    try:
        ironblood_arsenal.AIR_FRONTEND_RECHARGE_FLOW_MODE = ironblood_arsenal.qqma_recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW

        def fake_dispatch_order(
            order_id: str,
            operator_user_id: str,
            *,
            skip_final_authorization_click: bool = False,
            dry_run: bool = False,
            include_runtime_notice: bool = True,
            flow_mode: str = '',
            submit_session_async: bool = False,
        ) -> dict[str, Any]:
            calls.update({
                'order_id': order_id,
                'operator_user_id': operator_user_id,
                'skip_final_authorization_click': skip_final_authorization_click,
                'dry_run': dry_run,
                'include_runtime_notice': include_runtime_notice,
                'flow_mode': flow_mode,
                'submit_session_async': submit_session_async,
            })
            return {'started': True, 'queued': False, 'notice': 'ok'}

        dispatch_patch = Patch(ironblood_arsenal.qqma_recharge_queue, 'dispatch_order', fake_dispatch_order)
        with dispatch_patch:
            result = ironblood_arsenal._dispatch_confirmed_recharge_order('ARMTEST', '534612161')
    finally:
        ironblood_arsenal.AIR_FRONTEND_RECHARGE_FLOW_MODE = original_mode

    assert result['notice'] == 'ok'
    assert calls['order_id'] == 'ARMTEST'
    assert calls['operator_user_id'] == '534612161'
    assert calls['flow_mode'] == ironblood_arsenal.qqma_recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW


def test_auto_confirmed_entry_submits_qqma_session_async() -> None:
    calls: dict[str, Any] = {}
    original_mode = ironblood_arsenal.AIR_FRONTEND_RECHARGE_FLOW_MODE
    try:
        ironblood_arsenal.AIR_FRONTEND_RECHARGE_FLOW_MODE = ironblood_arsenal.qqma_recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW

        def fake_dispatch_order(
            order_id: str,
            operator_user_id: str,
            *,
            skip_final_authorization_click: bool = False,
            dry_run: bool = False,
            include_runtime_notice: bool = True,
            flow_mode: str = '',
            submit_session_async: bool = False,
        ) -> dict[str, Any]:
            calls.update({
                'order_id': order_id,
                'operator_user_id': operator_user_id,
                'include_runtime_notice': include_runtime_notice,
                'flow_mode': flow_mode,
                'submit_session_async': submit_session_async,
            })
            return {'started': True, 'queued': False, 'notice': ''}

        dispatch_patch = Patch(ironblood_arsenal.qqma_recharge_queue, 'dispatch_order', fake_dispatch_order)
        with dispatch_patch:
            ironblood_arsenal._dispatch_confirmed_recharge_order(
                'ARMTEST',
                ironblood_arsenal.AUTO_PAYMENT_CONFIRM_OPERATOR,
                include_runtime_notice=False,
                submit_session_async=True,
            )
    finally:
        ironblood_arsenal.AIR_FRONTEND_RECHARGE_FLOW_MODE = original_mode

    assert calls['include_runtime_notice'] is False
    assert calls['flow_mode'] == ironblood_arsenal.qqma_recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW
    assert calls['submit_session_async'] is True


def test_frontend_recharge_flow_parameter_switches_next_queue_dispatch() -> None:
    calls: dict[str, Any] = {}
    original_mode = ironblood_arsenal.AIR_FRONTEND_RECHARGE_FLOW_MODE
    try:
        ironblood_arsenal.AIR_FRONTEND_RECHARGE_FLOW_MODE = ironblood_arsenal.qqma_recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW

        def fake_next_queue(
            *,
            operator_user_id: str,
            exclude_order_id: str = '',
            include_runtime_notice: bool = False,
            flow_mode: str = '',
        ) -> dict[str, Any]:
            calls.update({
                'operator_user_id': operator_user_id,
                'exclude_order_id': exclude_order_id,
                'include_runtime_notice': include_runtime_notice,
                'flow_mode': flow_mode,
            })
            return {'notice': 'queued'}

        next_patch = Patch(ironblood_arsenal.qqma_recharge_queue, 'dispatch_next_queued_order', fake_next_queue)
        with next_patch:
            result = ironblood_arsenal._dispatch_next_queued_recharge_order(
                operator_user_id='534612161',
                exclude_order_id='ARMDONE',
                include_runtime_notice=True,
            )
    finally:
        ironblood_arsenal.AIR_FRONTEND_RECHARGE_FLOW_MODE = original_mode

    assert result['notice'] == 'queued'
    assert calls['operator_user_id'] == '534612161'
    assert calls['exclude_order_id'] == 'ARMDONE'
    assert calls['include_runtime_notice'] is True
    assert calls['flow_mode'] == ironblood_arsenal.qqma_recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW


def test_arsenal_purchase_limit_display_is_static_and_not_order_scoped():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': [{
                'sku': 'limited_pass_one',
                'name': '限购战令',
                'category': 'discount',
                'base_price_cny': 30,
                'contents': ['本期战令'],
                'status': 'available',
                'order_enabled': True,
                'purchase_limit_remaining': 1,
            }],
        }, ensure_ascii=False), encoding='utf-8')
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            'version': 1,
            'products': json.loads(arsenal_catalog.SHOP_FRONT_PATH.read_text(encoding='utf-8')).get('products', []),
            'collection_standard': '测试精选',
            'entries': [{'slot': 1, 'type': 'product', 'sku': 'limited_pass_one', 'show_contents': True}],
        }, ensure_ascii=False), encoding='utf-8')
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            menu = assert_handled(route('查看商品', user_id='user-a'), '限购战令')
            assert '可购：剩余1' in menu, menu

            order = arsenal_orders.create_order('user-a', '用户A', 'limited_pass_one', 0)
            arsenal_orders.set_session('user-a', None)
            menu_after = assert_handled(route('查看商品', user_id='user-a'), '限购战令')
            assert '可购：剩余1' in menu_after, menu_after
            selected = assert_handled(route('1', user_id='user-a'), 'Alyx 已选中：限购战令')
            assert '可购买数量已经是 0' not in selected, selected

            other_user_menu = assert_handled(route('查看商品', user_id='user-b'), '限购战令')
            assert '可购：剩余1' in other_user_menu, other_user_menu

            other_user_order = arsenal_orders.create_order('user-b', '用户B', 'limited_pass_one', 0)
            assert other_user_order.get('order_id') != order.get('order_id')
            second = arsenal_orders.create_order('user-a', '用户A', 'limited_pass_one', 0)
            assert second.get('order_id') != order.get('order_id')

            arsenal_orders.cancel_order(str(order.get('order_id') or ''), 'user-a', '测试取消')
            arsenal_orders.set_session('user-a', None)
            released_menu = assert_handled(route('查看商品', user_id='user-a'), '限购战令')
            assert '可购：剩余1' in released_menu, released_menu


def test_live_shop_front_slots_are_the_product_update_sequence_contract():
    reset_paths(ROOT / 'alyx_interaction_runtime' / 'state' / 'merit' / 'arsenal')
    entries = arsenal_catalog.shop_front_entries()
    slots = [int(entry.get('slot') or 0) for entry in entries]
    assert slots == list(range(1, len(entries) + 1)), slots

    visible_slots: list[int] = []
    for entry in entries:
        entry_type = str(entry.get('type') or '').strip()
        if entry_type == 'product':
            product = arsenal_catalog.get_product(str(entry.get('sku') or ''))
            assert product and arsenal_catalog.product_is_available(product), entry
            visible_slots.append(int(entry.get('slot') or 0))
        elif entry_type in {'series', 'category_series'}:
            rows = arsenal_catalog.shop_front_series_products(str(entry.get('series_key') or ''))
            assert rows, entry
            visible_slots.append(int(entry.get('slot') or 0))
        elif entry_type == 'merit_recharge':
            visible_slots.append(int(entry.get('slot') or 0))
        else:
            raise AssertionError(entry)

    menu = ironblood_arsenal._shop_front_menu('sequence-test-user')
    displayed_slots = [int(match.group(1)) for match in re.finditer(r'^(\d+)\. 【', menu, flags=re.M)]
    assert displayed_slots == visible_slots == slots, menu

    m60 = arsenal_catalog.get_product('wotb_ingame_tank_x_m60_usd_20260703')
    assert not m60
    assert 'X M60' not in menu

    caernarvon = arsenal_catalog.get_product('wotb_ingame_tank_caernarvon_action_x_usd_20260707')
    assert caernarvon is None
    assert 'VIII Caernarvon Action X' not in menu
    assert 'IX ATAC' not in menu
    assert '黄金派对集装箱系列' not in menu
    assert '重坦集装箱系列' not in menu
    assert '重型坦克集装箱系列' not in menu
    assert '金币盒推送' not in menu
    assert '金币盒系列' not in menu
    assert '金币/金券' in menu

    lorraine = arsenal_catalog.get_product('wotb_auto_discount_lorraine_40_t_usd')
    assert lorraine
    assert lorraine['name'] == 'Lorraine 40 t'
    assert lorraine['category'] == 'discount'
    assert lorraine['usd_price'] == 8.99
    assert lorraine['base_price_cny'] == arsenal_catalog.fixed_recharge_price_cny_from_usd(8.99) == 51
    assert '【Lorraine 40 t】¥51' in menu

    kame_rows = arsenal_catalog.shop_front_series_products('kame_container_20260803')
    assert [row['base_price_cny'] for row in kame_rows] == [22, 58, 77, 125, 175, 325]
    assert 'Kame高级集装箱系列' in menu


if __name__ == '__main__':
    test_private_menu_and_full_order_flow()
    test_cancel_order_refunds_deducted_merit_once()
    test_fund_refund_reverses_spend_without_counting_new_earnings()
    test_wotb_order_defaults_asia_and_server_menu_is_explicit_only()
    test_arsenal_entry_menu_includes_discount_policy_once()
    test_arsenal_menu_session_expires_after_twelve_hours_idle()
    test_expired_arsenal_return_session_does_not_restore_old_menu_context()
    test_arsenal_payment_discount_cap_is_five_cny()
    test_first_order_discount_campaign_is_cancelled()
    test_old_category_menu_is_removed_and_shortcuts_still_work()
    test_hot_category_and_blitz_time_resource_catalog_entries()
    test_merit_recharge_fixed_and_custom_orders_complete_to_merit_grant()
    test_order_creation_rejects_insufficient_steam_balance_without_writing_order()
    test_order_creation_allows_price_equal_to_steam_balance()
    test_completed_non_master_order_deducts_steam_balance_once()
    test_completed_master_order_is_steam_balance_exempt()
    test_master_notice_includes_next_order_commands()
    test_arsenal_accepts_single_line_email_com_password_credentials()
    test_arsenal_single_line_email_com_without_password_is_rejected()
    test_non_master_order_detail_does_not_show_master_commands()
    test_giftcard_market_is_master_only_and_not_main_menu()
    test_master_order_detail_includes_giftcard_cost_hint()
    test_giftcard_default_sources_are_microsoft_xbox_only()
    test_legacy_appstore_default_sources_migrate_to_microsoft_xbox()
    test_non_microsoft_xbox_custom_sources_are_ignored_not_overwritten()
    test_payment_reply_uses_configured_qr_image_paths()
    test_master_confirm_complete_clears_credentials_and_deducts_merit()
    test_master_confirm_generates_qqma_dispatch_json_for_usd_product()
    test_push_tagged_product_uses_garage_promo_entry()
    test_qqma_recharge_prompt_makes_qqma_monitor_autonomous_runner()
    test_qqma_runner_command_validation_blocks_payment_and_mismatched_order()
    test_login_worker_consumes_store_command_with_agent_decision()
    test_login_worker_detects_shop_cart_point_from_current_window_size()
    test_login_worker_detects_fullscreen_shop_cart_badge_at_top_edge()
    test_login_worker_does_not_click_resource_plus_as_shop_cart()
    test_login_worker_skips_left_close_x_when_shop_cart_already_visible()
    test_login_worker_clicks_post_login_news_close_x_then_recaptures()
    test_login_worker_auto_closes_news_popup_by_page_type_without_close_x_detection()
    test_login_worker_does_not_auto_close_product_detail_page()
    test_login_worker_close_x_click_uses_safe_action_runner()
    test_login_worker_capture_payload_infers_unknown_page_type()
    test_login_worker_treats_lobby_without_shop_cart_as_popup()
    test_login_worker_does_not_click_login_page_back_arrow()
    test_login_worker_polls_until_shop_cart_visible_before_bootstrap()
    test_login_worker_bootstraps_gold_balance_plus_via_visible_shop_cart()
    test_login_worker_bootstrap_uses_observed_shop_cart_page_type()
    test_login_worker_shop_bootstrap_does_not_auto_scroll_before_qqma_observe()
    test_login_worker_bootstraps_push_product_from_garage_panel()
    test_login_worker_reports_post_login_not_ready_after_ready_poll_timeout()
    test_login_worker_post_login_observation_returns_immediately_on_login_page()
    test_login_worker_aborted_by_qqma_keeps_order_for_manual_handoff_after_logout()
    test_login_worker_reveals_payment_authorize_once_before_runner_handoff()
    test_login_worker_detects_human_verification_page_and_builds_handoff()
    test_login_worker_human_verification_intervention_report_stays_in_same_session()
    test_login_worker_candidate_report_describes_lucky_variant_family_entry()
    test_login_worker_holds_lucky_container_scan_before_unrelated_categories()
    test_login_worker_holds_category_switch_for_agent_confirmed_coordinate()
    test_login_worker_autonomous_category_switches_stable_gold_rail_slot()
    test_login_worker_autonomous_gold_detail_clicks_buy_instead_of_reselecting_product()
    test_login_worker_clicks_gold_detail_after_verified_select_when_ocr_misses_title_and_price()
    test_login_worker_marks_remaining_zero_detail_as_terminal_out_of_stock()
    test_login_worker_normalizes_windows_unc_wsl_artifact_paths()
    test_group_arsenal_keyword_in_instruction_does_not_consume_qqma_prompt()
    test_group_arsenal_keyword_instruction_routes_to_qqma()
    test_group_explicit_arsenal_safety_commands_still_prompt_private_chat()
    test_group_arsenal_session_ignores_invalid_numeric_chatter()
    test_arsenal_category_menu_command_no_longer_opens_old_tabs()
    test_shop_front_menu_is_curated_and_series_expandable()
    test_fixed_usd_rate_formula_pricing_anchor()
    test_product_menu_shows_contents_and_gold_ticket_category()
    test_catalog_filters_expired_limited_products()
    test_catalog_stock_remaining_count_is_not_lifecycle_expiry()
    test_catalog_stock_fields_do_not_block_order_creation()
    test_expired_curated_product_cannot_display_order_or_dispatch()
    test_retired_arsenal_entries_are_not_in_default_shop_front()
    test_arsenal_help_does_not_include_v1_internal_note()
    test_announced_reference_prices_render_without_pending_label()
    test_zero_returns_to_previous_arsenal_menu_layer()
    test_pending_price_products_are_display_only()
    test_private_default_menu_and_qqma_passthrough()
    test_private_arsenal_shop_front_normal_text_forwards_to_qqma()
    test_private_default_menu_returns_without_proactive_qqma_greeting()
    test_private_hash_menu_return_returns_without_proactive_qqma_greeting()
    test_private_qa_menu_sends_creed_and_latest_chronicle_files()
    test_private_qa_file_failure_does_not_add_text_fallback_path()
    test_private_merit_menu_is_fixed_three_item_list()
    test_private_qqma_passthrough_uses_daily_free_access()
    test_private_qqma_insufficient_merit_reply_includes_menu_return_hint()
    test_private_qqma_master_bypasses_daily_access_charge()
    test_arsenal_auto_confirms_payment_and_dispatches_any_time_after_credentials()
    test_arsenal_auto_confirm_payment_window_is_always_open()
    test_qqma_recharge_queue_blocks_second_confirmed_order_until_active_finishes()
    test_arsenal_purchase_limit_display_is_static_and_not_order_scoped()
    test_live_shop_front_slots_are_the_product_update_sequence_contract()
    print('ok')
