from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'qq_agent_service'
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from qq_agent_service.app import arsenal_catalog, arsenal_giftcard_market, arsenal_orders, qqma_recharge_dispatcher, qqma_recharge_login_worker, qqma_recharge_runner, router
from qq_agent_service.skills import ironblood_arsenal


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
    arsenal_catalog.CATALOG_PATH = root / 'catalog.json'
    arsenal_catalog.PAYMENT_QR_PATH = root / 'payment_qr.json'
    arsenal_catalog.SHOP_FRONT_PATH = root / 'shop_front.json'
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
            'beijing_now',
            lambda: datetime(2026, 6, 29, 15, 0, tzinfo=ZoneInfo('Asia/Shanghai')),
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, time_patch:
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
            assert_handled(route('金币/金券'), '金币/金券')
            discount = assert_handled(route('1'), '4. 首单九折购买')
            assert '最多可抵扣' not in discount, discount
            assert '预计实付' not in discount, discount
            payment = assert_handled(route('1'), '订单已创建')
            assert '应付：¥63' in payment, payment
            assert '付款备注请填写登录账号' in payment, payment
            assert '付款备注请填写登录账号或订单号' not in payment, payment
            order = only_order()
            assert order['status'] == 'pending_pay'
            assert order['merit_used'] == 50

            credential_prompt = assert_handled(route('1'), '请按两行发送登录账号和登录密码')
            assert '第一行：登录账号' in credential_prompt
            assert '第二行：登录密码' in credential_prompt
            assert '服务器默认：ASIA' in credential_prompt
            assert '切换服务器' in credential_prompt
            assert '请选择服务器' not in credential_prompt
            assert '534612161@qq.com' not in credential_prompt
            assert 'Leon123456q.' not in credential_prompt
            retry_prompt = assert_handled(route('leon@example.com'), '请按两行发送登录账号和登录密码')
            assert '第一行：登录账号' in retry_prompt
            assert '第二行：登录密码' in retry_prompt
            assert '534612161@qq.com' not in retry_prompt
            assert 'Leon123456q.' not in retry_prompt
            credentials_reply = assert_handled(route('leon@example.com\nsecret-password', dry_run=False), '账号信息已收到')
            assert '等待 master 核验付款' in credentials_reply, credentials_reply
            assert '人工处理' not in credentials_reply, credentials_reply

            order = only_order()
            assert order['status'] == 'credentials_submitted'
            assert order['wotb_account']['server'] == 'asia'
            assert arsenal_orders.get_session('10001') == {'step': 'qqma_chat', 'post_order_id': order['order_id']}
            raw = arsenal_orders.ORDERS_PATH.read_text(encoding='utf-8')
            assert 'secret-password' not in raw
            assert 'password_ciphertext' in raw
            assert calls['private'], calls
            assert 'secret-password' in calls['private'][0][1]
            assert '游戏昵称' not in calls['private'][0][1]
            assert '等待核验付款' in calls['private'][0][1]
            assert '人工代充' not in calls['private'][0][1]


def test_wotb_order_defaults_asia_and_server_menu_is_explicit_only():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        time_patch = Patch(
            ironblood_arsenal,
            'beijing_now',
            lambda: datetime(2026, 6, 29, 15, 0, tzinfo=ZoneInfo('Asia/Shanghai')),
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

            assert_handled(route('leon@example.com\nsecret-password', dry_run=False), '账号信息已收到')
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


def test_arsenal_payment_discount_cap_is_five_cny():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls, available=150)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
            assert_handled(route('金币/金券'), '金币/金券')
            discount = assert_handled(route('1'), '4. 首单九折购买')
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


def test_first_order_discount_option_uses_campaign_completed_orders_and_not_merit_stackable():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls, available=150)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
            assert_handled(route('金币/金券'), '金币/金券')
            discount = assert_handled(route('1'), '4. 首单九折购买')
            assert '最多可抵扣' not in discount, discount
            assert '预计实付' not in discount, discount

            payment = assert_handled(route('4'), '订单已创建')
            assert '应付：¥61.2' in payment, payment
            assert '首单九折：-¥6.8' in payment, payment
            assert '功勋抵扣' not in payment, payment
            order = only_order()
            assert order['pricing_strategy'] == arsenal_orders.FIRST_ORDER_DISCOUNT_STRATEGY
            assert order['first_order_discount'] is True
            assert order['merit_used'] == 0
            assert order['discount_cny'] == 6.8
            assert order['payable_cny'] == 61.2

            assert_handled(route('2'), '订单已取消')
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('查看商品'), '【铁血军火库｜精选商品】')
            assert_handled(route('金币/金券'), '金币/金券')
            second_discount = assert_handled(route('1'), '4. 首单九折购买')

            try:
                arsenal_orders.create_order(
                    '10001',
                    'LeonYellow',
                    'wotb_gold_8500',
                    50,
                    pricing_strategy=arsenal_orders.FIRST_ORDER_DISCOUNT_STRATEGY,
                )
            except arsenal_orders.ArsenalOrderError as exc:
                assert 'cannot combine with merit' in str(exc), exc
            else:
                raise AssertionError('first order discount accepted merit stack')

            arsenal_orders.create_merit_recharge_order('recharge-user', 'RechargeUser', 5)
            assert arsenal_orders.first_order_discount_available('recharge-user') is True
            pending_order = arsenal_orders.create_order('normal-user', 'NormalUser', 'wotb_gold_8500', 0)
            assert arsenal_orders.first_order_discount_available('normal-user') is True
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
                assert 'already used' in str(exc), exc
            else:
                raise AssertionError('first order discount accepted after campaign completed product order')

            before_campaign = arsenal_orders.create_order('old-user', 'OldUser', 'wotb_gold_8500', 0)
            before_campaign['status'] = 'completed'
            before_campaign['completed_at'] = '2026-06-27T23:59:59+08:00'
            arsenal_orders.update_order(before_campaign, 'test_completed_before_campaign')
            assert arsenal_orders.first_order_discount_available('old-user') is True

            after_campaign = arsenal_orders.create_order('late-user', 'LateUser', 'wotb_gold_8500', 0)
            after_campaign['status'] = 'completed'
            after_campaign['completed_at'] = '2026-07-06T00:00:00+08:00'
            arsenal_orders.update_order(after_campaign, 'test_completed_after_campaign')
            assert arsenal_orders.first_order_discount_available('late-user') is True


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
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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
            assert arsenal_orders.get_session('10001') == {'step': 'qqma_chat', 'post_order_id': order['order_id']}
            assert calls['private'], calls
            assert '充值功勋：100' in calls['private'][0][1], calls['private'][0][1]

            completed = assert_handled(route(f"完成订单 {order['order_id']}", user_id='534612161'), '订单已完成')
            assert '登录账号' not in completed, completed
            assert '账号凭据已清除' not in completed, completed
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


def test_master_notice_includes_next_order_commands():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        time_patch = Patch(
            ironblood_arsenal,
            'beijing_now',
            lambda: datetime(2026, 6, 29, 15, 0, tzinfo=ZoneInfo('Asia/Shanghai')),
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
    submissions: list[dict] = []
    runners: list[dict] = []
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        reset_paths(root)
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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
        submit_patch = Patch(
            qqma_recharge_dispatcher,
            'submit_recharge_dispatch',
            lambda dispatch, *, operator_user_id, runner_info=None: submissions.append({'dispatch': dict(dispatch), 'operator_user_id': operator_user_id, 'runner_info': dict(runner_info or {})}) or {
                'submitted': True,
                'session_key': qqma_recharge_dispatcher._recharge_session_key_for_order(dispatch.get('source_order_id')),
                'run_id': 'test-run',
            },
        )
        runner_patch = Patch(
            qqma_recharge_runner,
            'start_login_runner',
            lambda dispatch, *, operator_user_id: runners.append({'dispatch': dict(dispatch), 'operator_user_id': operator_user_id}) or {
                'started': True,
                'pid': 12345,
            },
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, submit_patch, runner_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_usd_test', 0)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')
            arsenal_orders.set_account_field(oid, '10001', 'server', 'asia')
            arsenal_orders.set_login_credentials(oid, '10001', 'leon@example.com', 'secret-password')

            reply = assert_handled(route(f'确认收款 {oid}', user_id='534612161', dry_run=False), 'QQMA派发JSON已生成')
            assert f'qqma-recharge-{oid}' in reply, reply
            assert 'QQMA主体执行会话已提交' in reply, reply
            assert 'runner工具宿主已启动' in reply, reply
            assert submissions and submissions[0]['dispatch']['source_order_id'] == oid
            assert runners and runners[0]['dispatch']['source_order_id'] == oid
            assert submissions[0]['runner_info']['started'] is True
            assert submissions[0]['runner_info']['pid'] == 12345
            repeated = arsenal_orders.create_qqma_recharge_dispatch(oid, '534612161')
            assert repeated['task_id'] == f'qqma-recharge-{oid}'
            rows = arsenal_orders.QQMA_DISPATCHES_PATH.read_text(encoding='utf-8').splitlines()
            assert len(rows) == 1, rows
            envelope = json.loads(rows[0])
            dispatch = envelope['dispatch_json']
            assert envelope['event_type'] == 'qqma_recharge_dispatch_ready'
            assert dispatch['source_order_id'] == oid
            assert dispatch['product_category'] == 'discount'
            assert dispatch['ingame_shop_category_hint'] == 'discount'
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
            assert control['payment_gate_policy'] == 'qqma_verified_final_authorize'
            assert control['decision_sla_seconds'] == 15
            assert 'stale_event_seconds' not in control
            assert control['scroll_policy']['default_wheel_delta'] == -2400
            assert control['scroll_policy']['payment_page_scrolling'] == 'runner_bounded_reveal_only'
            assert control['scroll_policy']['payment_authorize_reveal_wheel_delta'] == -360
            assert str(control['command_history_dir']).endswith(f'qqma-recharge-{oid}_command_history')
            assert str(control['intervention_report_path']).endswith(f'qqma-recharge-{oid}_intervention_report.json')
            assert 'steam_authorize_button_visible' in control['terminal_requirements']
            assert 'steam_authorize_button_clicked_only_after_qqma_dual_signal_confirmation' in control['terminal_requirements']
            assert 'verified_logout_after_purchase_attempt' in control['terminal_requirements']
            assert 'continue_to_shop' in control['allowed_commands']
            assert 'submit_login_controls' in control['allowed_commands']
            assert 'scroll_store' in control['allowed_commands']
            assert 'reveal_payment_authorize' in control['allowed_commands']
            assert 'click_product_buy' in control['allowed_commands']
            assert 'confirm_payment' in control['allowed_commands']
            assert 'confirm_steam_payment' not in control['allowed_commands']
            assert control['command_contract']['schema_version'] == 'qqma_runner_command_v1'
            assert 'submit_login_controls' in control['command_contract']['agent_decision_required_for']
            assert 'continue_to_shop' in control['command_contract']['agent_decision_required_for']
            assert 'reveal_payment_authorize' in control['command_contract']['agent_decision_required_for']
            assert 'select_product' in control['command_contract']['target_product_name_required_for']
            assert str(control['event_path']).endswith(f'qqma-recharge-{oid}_runner_event.json')
            assert str(control['legacy_command_path']).endswith(f'qqma-recharge-{oid}_qqma_command.json')
            assert str(control['purchase_plan_path']).endswith(f'qqma-recharge-{oid}_purchase_plan.json')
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
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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
        assert strangers_dispatch['product_category'] == 'limited_bundle'
        assert strangers_dispatch['ingame_shop_category_hint'] == 'container'


def test_qqma_recharge_prompt_makes_qqma_controlled_runner_commander():
    captured: dict[str, str] = {}

    def fake_generate_reply(payload, timeout_seconds=8):
        captured['content'] = str(payload.get('content') or '')
        captured['session_key'] = str(payload.get('persistent_session_key') or '')
        return {'reply_suppressed': True, 'session_key': captured['session_key']}

    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': '进阶战令',
        'product_category': 'gold',
        'ingame_shop_category_hint': 'discount',
        'store_entry_hint': 'gold_balance_plus',
        'max_usd_price': '6.99',
        'qqma_runner_control': {
            'event_path': '/tmp/ARMTEST_runner_event.json',
            'command_path': '/tmp/ARMTEST_qqma_command.json',
            'intervention_report_path': '/tmp/ARMTEST_intervention_report.json',
            'purchase_plan_path': '/tmp/ARMTEST_purchase_plan.json',
            'purchase_planner_script': '/repo/scripts/steam_wotb_purchase_planner.py',
            'allowed_commands': ['submit_login_controls', 'continue_to_shop', 'scroll_store', 'reveal_payment_authorize', 'select_product', 'click_product_buy', 'confirm_payment', 'logout_account', 'finalize_purchase_success', 'pause_for_master'],
        },
    }
    from qq_agent_service.app import model_backend

    with Patch(model_backend, 'generate_reply', fake_generate_reply):
        result = qqma_recharge_dispatcher.submit_recharge_dispatch(dispatch, operator_user_id='534612161', runner_info={'started': True, 'pid': 123})

    assert result['submitted'] is True
    assert result['session_key'] == 'agent:qqmanageragent:recharge:ARMTEST'
    assert captured['session_key'] == 'agent:qqmanageragent:recharge:ARMTEST'
    content = captured['content']
    assert '## 任务' in content, content
    assert '登录由 QQA runner 准备；登录后的购买链路由你在本 session 内连续调用 recharge tool 完成。' in content, content
    assert '不要写 command_path，不要返回 qqma_runner_command_v1 给对话，不要输出 QQ 聊天 JSON。' in content, content
    assert '## 内部工具' in content, content
    assert 'tool_script: /home/leon/OpenClawWorkspaces/QQAgent/scripts/qqma_recharge_tool.py' in content, content
    assert 'tool_names: observe_page' in content, content
    assert '每个工具结果都会返回 terminal、suggested_next_tools、current_screen_summary。' in content, content
    assert 'product_category: gold' in content, content
    assert 'ingame_shop_category_hint: discount' in content, content
    assert 'store_entry_hint: gold_balance_plus' in content, content
    assert '购买链路唯一出口：先 logout_account' in content, content
    assert 'agent_decision.screen_id 必须使用 current_screen_summary.screen_id' in content, content
    assert '提取 USD 候选' not in content, content
    assert content.count('DISPLAY/WAYLAND') == 0, content
    assert 'confirm_payment 只允许在 Steam 授权页商品名、订单目标、USD、授权按钮全部一致且可见时调用。' in content, content
    assert '最终回复 NO_REPLY' in content, content
    assert '不要向 QQ 端输出内部状态' not in content, content
    assert 'qqma_task_accepted_runner_owned' not in content, content
    assert 'awaiting_runner_event' not in content, content
    assert content.count('## 内部工具') == 1, content
    assert content.count('## 决策') == 1, content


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
        'action': 'pause_for_master',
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
    assert 'agent_decision is required for continue_to_shop' in blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'submit_login_controls',
        'reason': 'agent verified login field coordinates from screenshot',
    }, dispatch)
    assert not ok
    assert 'agent_decision is required for submit_login_controls' in blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'submit_login_controls',
        'reason': 'agent verified login field coordinates from screenshot',
        'agent_decision': {
            'screen_id': 'login_page',
            'email_point': [1302, 711],
            'password_point': [1279, 791],
            'login_button_point': [1279, 871],
        },
    }, dispatch)
    assert ok, blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'select_product',
        'reason': 'select verified card',
        'agent_decision': {'screen_id': 'shop_page', 'relative_point': [500, 850]},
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
    assert 'purchase_success_evidence is required for finalize_purchase_success' in blockers

    ok, blockers, _ = qqma_recharge_runner.validate_runner_command({
        'schema_version': 'qqma_runner_command_v1',
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'action': 'finalize_purchase_success',
        'reason': 'purchase success observed after logout',
        'purchase_success_evidence': {'summary': 'Steam returned purchase complete and WOTB account was disconnected'},
    }, dispatch)
    assert ok, blockers


def test_login_worker_consumes_valid_pause_command_without_desktop_action():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
    }
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'command': root / 'command.json',
            'event': root / 'event.json',
        }
        paths['command'].write_text(json.dumps({
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'action': 'pause_for_master',
            'reason': 'payment gate or operator inspection',
        }), encoding='utf-8')
        result = qqma_recharge_login_worker._wait_for_qqma_command(dispatch, paths)
        assert result['status'] == 'paused_for_master'
        assert result['action'] == 'pause_for_master'
        assert result['archived_command_path'].endswith('_pause_for_master.json')
        event = json.loads(paths['event'].read_text(encoding='utf-8'))
    assert event['schema_version'] == 'qqma_runner_event_v1'
    assert event['status'] == 'paused_for_master'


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
            'action': 'pause_for_master',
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
            'action': 'pause_for_master',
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

        assert result['status'] == 'logout_required_before_terminal'
        assert result['required_next_action'] == 'logout_account'
        assert not qqma_recharge_login_worker._is_terminal_command_result(result)

        marker = qqma_recharge_login_worker._logout_marker_path(paths)
        marker.write_text(json.dumps({'status': 'store_page_action_executed', 'action': 'logout_account', 'verified_logout': True}), encoding='utf-8')
        terminal = qqma_recharge_login_worker._execute_command(dispatch, paths, command)
        assert terminal['status'] == 'aborted_by_qqma'


def test_login_worker_rejects_unverified_logout_marker_before_terminal():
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

    assert result['status'] == 'logout_required_before_terminal'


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
    assert result['required_next_action'] == 'logout_account'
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
        paths['command'].write_text(json.dumps({
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'action': 'pause_for_master',
            'reason': 'authorization button visible; stop before final payment',
        }), encoding='utf-8')
        return type('Result', (), {
            'returncode': 0,
            'stdout': '{"ok": true, "action": "continue_to_shop"}',
            'stderr': '',
        })()

    def fake_capture(paths):
        return type('Result', (), {
            'returncode': 0,
            'stdout': '{"metadata_path": "/tmp/current.json", "image_path": "/tmp/current.png", "screen_id": "shop_page"}',
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'dispatch': root / 'dispatch.json',
            'command': root / 'command.json',
            'command_history': root / 'command_history',
            'event': root / 'event.json',
            'purchase_plan': root / 'purchase_plan.json',
        }
        paths['dispatch'].write_text(json.dumps(dispatch), encoding='utf-8')
        paths['command'].write_text(json.dumps({
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'target_product_name': '500金币',
            'action': 'continue_to_shop',
            'reason': 'move to shop',
            'agent_decision': {
                'screen_id': 'lobby_page',
                'relative_point': [1728, 98],
                'reason': 'green cart visible in current screenshot',
            },
        }), encoding='utf-8')
        with Patch(qqma_recharge_login_worker, '_run_windows_store_page_action', fake_store_page_action), \
             Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, 'POST_ACTION_CAPTURE_DELAY_SECONDS', 0):
            result = qqma_recharge_login_worker._wait_for_qqma_command(dispatch, paths)
        assert result['status'] == 'paused_for_master'
        assert result['action'] == 'pause_for_master'
        assert calls and calls[0]['command_path'].endswith('_continue_to_shop.json')
        assert len(list(paths['command_history'].glob('*.json'))) == 2
        event = json.loads(paths['event'].read_text(encoding='utf-8'))
        assert event['status'] == 'paused_for_master'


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
        calls.append(('capture', str(paths['purchase_plan'])))
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({'metadata_path': '/tmp/current.json', 'image_path': '/tmp/lobby.png', 'screen_id': 'unknown'}),
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        paths = {'purchase_plan': Path(d) / 'purchase_plan.json'}
        with Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: True), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', lambda _path: [2480, 32]):
            report = qqma_recharge_login_worker._dismiss_post_login_close_x(paths)

    assert report['dismissed'] is False
    assert report['close_x_detected'] is False
    assert report['close_x_skipped_reason'] == 'shop_cart_already_visible'


def test_login_worker_does_not_auto_click_post_login_top_left_close_x():
    captured: dict[str, Any] = {}

    def fake_capture(paths):
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({'metadata_path': '/tmp/current.json', 'image_path': '/tmp/popup.png', 'screen_id': 'unknown'}),
            'stderr': '',
        })()

    def fake_safe_action(command):
        captured['command'] = command
        return type('Result', (), {'returncode': 0, 'stdout': '{}', 'stderr': ''})()

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {'purchase_plan': root / 'purchase_plan.json', 'event': root / 'qqma-recharge-ARMTEST_runner_event.json'}
        with Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: True), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', lambda _path: None), \
             Patch(qqma_recharge_login_worker, '_run_windows_safe_action', fake_safe_action):
            report = qqma_recharge_login_worker._dismiss_post_login_close_x(paths)

    assert report['dismissed'] is False
    assert report['close_x_detected'] is True
    assert report['close_x_skipped_reason'] == 'top_left_close_auto_dismiss_disabled'
    assert captured == {}


def test_login_worker_polls_until_shop_cart_visible_before_bootstrap():
    calls = []

    class FakeTime:
        def __init__(self):
            self.now = 0.0

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            calls.append(('sleep', seconds))
            self.now += float(seconds)

    def fake_capture(paths):
        calls.append(('capture', str(paths['purchase_plan'])))
        ready = sum(1 for call in calls if call[0] == 'capture') >= 2
        image_path = '/tmp/lobby.png' if ready else '/tmp/loading.png'
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({'metadata_path': '/tmp/current.json', 'image_path': image_path, 'screen_id': 'unknown'}),
            'stderr': '',
        })()

    def fake_has_close_x(image_path):
        return False

    def fake_shop_cart_point(image_path):
        return [1210, 78] if image_path.endswith('lobby.png') else None

    with tempfile.TemporaryDirectory() as d:
        paths = {'purchase_plan': Path(d) / 'purchase_plan.json'}
        fake_time = FakeTime()
        with Patch(qqma_recharge_login_worker, 'time', fake_time), \
             Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', fake_has_close_x), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', fake_shop_cart_point):
            report = qqma_recharge_login_worker._wait_for_post_login_observation(paths)

    assert calls[0][0] == 'capture'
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
    assert command['action'] == 'continue_to_shop'
    assert command['agent_decision']['relative_point'] == [1231, 73]
    assert command['agent_decision']['screen_id'] == 'lobby_page'


def test_login_worker_reports_post_login_not_ready_after_ready_poll_timeout():
    calls = []

    class FakeTime:
        def __init__(self):
            self.now = 0.0

        def monotonic(self):
            value = self.now
            self.now += 80.0
            return value

        def sleep(self, seconds):
            calls.append(('sleep', seconds))

    def fake_capture(paths):
        calls.append(('capture', str(paths['purchase_plan'])))
        return type('Result', (), {
            'returncode': 0,
            'stdout': '{"metadata_path": "/tmp/current.json", "image_path": "/tmp/loading.png", "screen_id": "unknown"}',
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        paths = {'purchase_plan': Path(d) / 'purchase_plan.json'}
        with Patch(qqma_recharge_login_worker, 'time', FakeTime()), \
             Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, '_has_top_left_close_x', lambda _path: False), \
             Patch(qqma_recharge_login_worker, '_top_right_shop_cart_point', lambda _path: None):
            report = qqma_recharge_login_worker._wait_for_post_login_observation(paths)

    assert report['ready_for_shop_bootstrap'] is False
    assert report['timeout_seconds'] == qqma_recharge_login_worker.POST_LOGIN_READY_TIMEOUT_SECONDS
    assert not any(call[0] == 'sleep' for call in calls)


def test_login_worker_stays_resident_after_each_action():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
    }

    class FakeTime:
        def __init__(self, command_path: Path):
            self.command_path = command_path
            self.calls = 0

        def monotonic(self):
            values = [0.0, 10.0, 10.5, 10.7]
            value = values[min(self.calls, len(values) - 1)]
            self.calls += 1
            return value

        def sleep(self, seconds):
            if seconds > 0 and not self.command_path.exists():
                self.command_path.write_text(json.dumps({
                    'schema_version': 'qqma_runner_command_v1',
                    'task_id': 'qqma-recharge-ARMTEST',
                    'source_order_id': 'ARMTEST',
                    'action': 'pause_for_master',
                    'reason': 'next command arrived inside the reset wait window',
                }), encoding='utf-8')

    def fake_store_page_action(paths, command_path):
        return type('Result', (), {
            'returncode': 0,
            'stdout': '{"ok": true, "action": "continue_to_shop"}',
            'stderr': '',
        })()

    def fake_capture(paths):
        return type('Result', (), {
            'returncode': 0,
            'stdout': '{"metadata_path": "/tmp/current.json", "image_path": "/tmp/current.png", "screen_id": "shop_page"}',
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'dispatch': root / 'dispatch.json',
            'command': root / 'command.json',
            'command_history': root / 'command_history',
            'event': root / 'event.json',
            'purchase_plan': root / 'purchase_plan.json',
        }
        paths['command'].write_text(json.dumps({
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'target_product_name': '500金币',
            'action': 'continue_to_shop',
            'reason': 'move to shop',
            'agent_decision': {
                'screen_id': 'lobby_page',
                'relative_point': [1728, 98],
                'reason': 'green cart visible in current screenshot',
            },
        }), encoding='utf-8')
        fake_time = FakeTime(paths['command'])
        with Patch(qqma_recharge_login_worker, '_run_windows_store_page_action', fake_store_page_action), \
             Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, 'POST_ACTION_CAPTURE_DELAY_SECONDS', 0), \
             Patch(qqma_recharge_login_worker, 'time', fake_time):
            result = qqma_recharge_login_worker._wait_for_qqma_command(dispatch, paths)
        assert result['status'] == 'paused_for_master'
        assert result['action'] == 'pause_for_master'
        assert len(list(paths['command_history'].glob('*.json'))) == 2
        event = json.loads(paths['event'].read_text(encoding='utf-8'))
        assert event['status'] == 'paused_for_master'
        assert event['commands_processed'] == 2


def test_login_worker_default_command_wait_is_resident_until_terminal():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
    }

    class FakeTime:
        def __init__(self, command_path: Path):
            self.command_path = command_path
            self.sleeps = 0

        def monotonic(self):
            return 100.0

        def sleep(self, seconds):
            self.sleeps += 1
            if seconds > 0 and not self.command_path.exists():
                self.command_path.write_text(json.dumps({
                    'schema_version': 'qqma_runner_command_v1',
                    'task_id': 'qqma-recharge-ARMTEST',
                    'source_order_id': 'ARMTEST',
                    'action': 'pause_for_master',
                    'reason': 'operator paused the resident runner',
                }), encoding='utf-8')

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'command': root / 'command.json',
            'command_history': root / 'command_history',
            'event': root / 'event.json',
        }
        fake_time = FakeTime(paths['command'])
        with Patch(qqma_recharge_login_worker, 'time', fake_time):
            result = qqma_recharge_login_worker._wait_for_qqma_command(
                dispatch,
                paths,
            )
        event = json.loads(paths['event'].read_text(encoding='utf-8'))

    assert fake_time.sleeps == 1
    assert result['status'] == 'paused_for_master'
    assert result['action'] == 'pause_for_master'
    assert event['status'] == 'paused_for_master'


def test_login_worker_stays_resident_after_autonomous_intervention_report():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': 'Titan JPanther II 集装箱 x1',
        'product_category': 'container',
        'max_usd_price': 2.99,
        'qqma_runner_control': {
            'allowed_commands': ['continue_to_shop', 'scroll_store', 'select_product', 'click_product_buy', 'pause_for_master'],
            'command_contract': {'schema_version': 'qqma_runner_command_v1'},
        },
    }

    class FakeTime:
        def __init__(self, command_path: Path):
            self.value = 0.0
            self.command_path = command_path
            self.wrote_followup = False

        def monotonic(self):
            self.value += 0.1
            return self.value

        def sleep(self, seconds):
            if seconds > 0:
                self.value += float(seconds)
                if not self.wrote_followup:
                    self.command_path.write_text(json.dumps({
                        'schema_version': 'qqma_runner_command_v1',
                        'task_id': 'qqma-recharge-ARMTEST',
                        'source_order_id': 'ARMTEST',
                        'action': 'pause_for_master',
                        'reason': 'QQMA reviewed intervention report and stopped safely',
                    }), encoding='utf-8')
                    self.wrote_followup = True

    def fake_store_page_action(paths, command_path):
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({
                'ok': True,
                'action': 'continue_to_shop',
                'screen_id': 'lobby_page',
                'screenshot_path': '/tmp/lobby.png',
                'executed': True,
            }),
            'stderr': '',
        })()

    def fake_capture(paths):
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({
                'metadata_path': '/tmp/shop.json',
                'image_path': '/tmp/shop.png',
                'screen_id': 'shop_page',
            }),
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'dispatch': root / 'dispatch.json',
            'command': root / 'command.json',
            'command_history': root / 'command_history',
            'event': root / 'event.json',
            'purchase_plan': root / 'purchase_plan.json',
            'intervention_report': root / 'intervention_report.json',
        }
        paths['purchase_plan'].write_text(json.dumps({
            'purchase_plan': {
                'ok': False,
                'screen_id': 'shop_page',
                'next_command': 'pause_for_master',
                'reason': 'weak vision could not isolate target card',
                'blockers': ['target card not safely localized'],
            },
            'metadata_path': '/tmp/shop.json',
            'screenshot_path': '/tmp/shop.png',
        }), encoding='utf-8')
        paths['command'].write_text(json.dumps({
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'action': 'continue_to_shop',
            'reason': 'post-login bootstrap',
            'agent_decision': {
                'screen_id': 'lobby_page',
                'relative_point': [1968, 112],
                'reason': 'shop cart visible',
            },
        }), encoding='utf-8')
        with Patch(qqma_recharge_login_worker, '_run_windows_store_page_action', fake_store_page_action), \
             Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, 'POST_ACTION_CAPTURE_DELAY_SECONDS', 0), \
             Patch(qqma_recharge_login_worker, 'AUTONOMOUS_SCAN_MAX_ACTIONS', 0), \
             Patch(qqma_recharge_login_worker, '_write_terminal_intervention_report', lambda *args, **kwargs: None), \
             Patch(qqma_recharge_login_worker, 'time', FakeTime(paths['command'])):
            result = qqma_recharge_login_worker._wait_for_qqma_command(
                dispatch,
                paths,
                idle_intervention=True,
            )

        assert result['status'] == 'paused_for_master'
        assert result['action'] == 'pause_for_master'
        report = json.loads(paths['intervention_report'].read_text(encoding='utf-8'))
        assert report['status'] == 'needs_qqma_intervention'
        assert report['target_product_name'] == 'Titan JPanther II 集装箱 x1'
        assert report['screenshot_path'] == '/tmp/shop.png'
        assert report['metadata_path'] == '/tmp/shop.json'
        assert report['blockers'] == ['target card not safely localized']
        assert report['candidate_report']['target_product_name'] == 'Titan JPanther II 集装箱 x1'
        assert report['candidate_report']['qqma_decision_options'] == ['dismiss_popup', 'select_product', 'select_product_variant', 'switch_purchase_page', 'return_to_shop', 'click_product_buy', 'confirm_payment', 'adjust_view', 'logout_account', 'scroll_more', 'switch_category', 'pause_for_master']
        assert 'agent_decision.grid_json + agent_decision.grid_cell' in report['candidate_report']['qqma_command_mapping']['select_product']
        assert 'target variant label/tab' in report['candidate_report']['qqma_command_mapping']['click_product_buy']
        assert 'exact target variant label/tab' in report['candidate_report']['qqma_command_mapping']['click_product_buy']
        assert 'For Lucky V/VI/VII/VIII, exact tier text is mandatory' in report['candidate_report']['variant_price_evidence_guidance']['for_lucky_tier_products']
        assert report['candidate_report']['scan_summary']['commands_processed'] == 1
        event = json.loads(paths['event'].read_text(encoding='utf-8'))
        assert event['status'] == 'paused_for_master'
    assert report['intervention_report_path'] == str(paths['intervention_report'])
    assert event['commands_processed'] == 2


def test_login_worker_reveals_payment_authorize_once_before_pausing():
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
            'screen_id': 'payment_page',
            'metadata_path': str(metadata_path),
            'window_rect': [100, 200, 1200, 900],
        }), encoding='utf-8')
        paths = {'purchase_plan': root / 'purchase_plan.json'}
        paths['purchase_plan'].write_text(json.dumps({
            'purchase_plan': {
                'ok': True,
                'screen_id': 'payment_page',
                'next_command': 'pause_for_master',
                'reason': 'payment page boundary',
            }
        }), encoding='utf-8')
        state: dict[str, Any] = {}
        command = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'screen_id': 'payment_page', 'metadata_path': str(metadata_path)}},
            state,
        )
        second = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'screen_id': 'payment_page', 'metadata_path': str(metadata_path)}},
            state,
        )
        third = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'screen_id': 'payment_page', 'metadata_path': str(metadata_path)}},
            state,
        )
    assert command is not None
    assert command['action'] == 'reveal_payment_authorize'
    assert command['agent_decision']['screen_id'] == 'payment_page'
    assert command['agent_decision']['relative_point'] == [1115, 735]
    assert command['agent_decision']['wheel_delta'] == -360
    assert state['payment_authorize_reveal_attempted'] is True
    assert state['payment_authorize_reveal_attempts'] == 2
    assert second is not None
    assert second['action'] == 'reveal_payment_authorize'
    assert third is None
    assert state['payment_confirmation_handoff']['required_agent_command'] == 'confirm_payment'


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


def test_login_worker_human_verification_intervention_report_wakes_qqma():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': '金币和强化器',
        'product_category': 'gold',
        'max_usd_price': 0.99,
        'qqma_runner_control': {
            'allowed_commands': ['submit_human_verification', 'retry_login', 'abort_with_report'],
            'command_contract': {'schema_version': 'qqma_runner_command_v1'},
        },
    }

    submissions: list[dict[str, Any]] = []

    def fake_submit(report, *, operator_user_id):
        submissions.append({'report': report, 'operator_user_id': operator_user_id})
        return {'submitted': True, 'session_key': 'agent:qqmanageragent:recharge:ARMTEST'}

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'event': root / 'qqma-recharge-ARMTEST_runner_event.json',
            'command': root / 'qqma-recharge-ARMTEST_qqma_command.json',
            'purchase_plan': root / 'qqma-recharge-ARMTEST_purchase_plan.json',
            'intervention_report': root / 'qqma-recharge-ARMTEST_intervention_report.json',
        }
        post_login = {
            'first_capture': {
                'screen_id': 'unknown',
                'screenshot_path': '/tmp/captcha.png',
                'metadata_path': '/tmp/captcha.json',
            },
            'ready_for_shop_bootstrap': False,
        }
        with Patch(qqma_recharge_dispatcher, 'submit_intervention_report', fake_submit):
            result = qqma_recharge_login_worker._write_human_verification_intervention_report(dispatch, paths, post_login)

        report = json.loads(paths['intervention_report'].read_text(encoding='utf-8'))
        event = json.loads(paths['event'].read_text(encoding='utf-8'))

    assert result['status'] == 'needs_qqma_intervention'
    assert submissions and submissions[0]['report']['screen_id'] == 'human_verification_page'
    assert report['recommended_actions'][0] == 'submit_human_verification'
    assert report['candidate_report']['suggested_points']['captcha_input_point']
    assert event['screen_class'] == 'human_verification_page'
    assert event['awaiting_next_command'] is True


def test_login_worker_resumes_same_process_after_intervention_command_arrives():
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': 'Titan JPanther II 集装箱 x1',
        'product_category': 'container',
        'max_usd_price': 2.99,
        'qqma_runner_control': {
            'allowed_commands': ['continue_to_shop', 'scroll_store', 'select_product', 'click_product_buy', 'pause_for_master'],
            'command_contract': {'schema_version': 'qqma_runner_command_v1'},
        },
    }

    class FakeTime:
        def __init__(self, command_path: Path):
            self.value = 0.0
            self.command_path = command_path
            self.wrote_followup = False

        def monotonic(self):
            self.value += 0.1
            return self.value

        def sleep(self, seconds):
            self.value += max(0, float(seconds))
            if seconds > 0 and not self.wrote_followup:
                self.command_path.write_text(json.dumps({
                    'schema_version': 'qqma_runner_command_v1',
                    'task_id': 'qqma-recharge-ARMTEST',
                    'source_order_id': 'ARMTEST',
                    'action': 'pause_for_master',
                    'reason': 'QQMA reviewed intervention report and stopped safely',
                }), encoding='utf-8')
                self.wrote_followup = True

    def fake_store_page_action(paths, command_path):
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({
                'ok': True,
                'action': 'continue_to_shop',
                'screen_id': 'lobby_page',
                'screenshot_path': '/tmp/lobby.png',
                'executed': True,
            }),
            'stderr': '',
        })()

    def fake_capture(paths):
        return type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({
                'metadata_path': '/tmp/shop.json',
                'image_path': '/tmp/shop.png',
                'screen_id': 'shop_page',
            }),
            'stderr': '',
        })()

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'dispatch': root / 'dispatch.json',
            'command': root / 'command.json',
            'command_history': root / 'command_history',
            'event': root / 'event.json',
            'purchase_plan': root / 'purchase_plan.json',
            'intervention_report': root / 'intervention_report.json',
        }
        paths['purchase_plan'].write_text(json.dumps({
            'purchase_plan': {
                'ok': False,
                'screen_id': 'shop_page',
                'next_command': 'pause_for_master',
                'reason': 'weak vision could not isolate target card',
                'blockers': ['target card not safely localized'],
            },
            'metadata_path': '/tmp/shop.json',
            'screenshot_path': '/tmp/shop.png',
        }), encoding='utf-8')
        paths['command'].write_text(json.dumps({
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'action': 'continue_to_shop',
            'reason': 'post-login bootstrap',
            'agent_decision': {
                'screen_id': 'lobby_page',
                'relative_point': [1968, 112],
                'reason': 'shop cart visible',
            },
        }), encoding='utf-8')
        fake_time = FakeTime(paths['command'])
        with Patch(qqma_recharge_login_worker, '_run_windows_store_page_action', fake_store_page_action), \
             Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, 'POST_ACTION_CAPTURE_DELAY_SECONDS', 0), \
             Patch(qqma_recharge_login_worker, 'AUTONOMOUS_SCAN_MAX_ACTIONS', 0), \
             Patch(qqma_recharge_login_worker, 'time', fake_time):
            result = qqma_recharge_login_worker._wait_for_qqma_command(
                dispatch,
                paths,
                idle_intervention=True,
            )

        assert result['status'] == 'paused_for_master'
        assert result['action'] == 'pause_for_master'
        assert paths['intervention_report'].exists()
        assert len(list(paths['command_history'].glob('*.json'))) == 2
        event = json.loads(paths['event'].read_text(encoding='utf-8'))
        assert event['status'] == 'paused_for_master'
        assert event['commands_processed'] == 2


def test_login_worker_candidate_report_describes_lucky_variant_family_entry():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        paths = {
            'purchase_plan': root / 'purchase_plan.json',
        }
        report = qqma_recharge_login_worker._candidate_report(
            {
                'target_product_name': '幸运VI级',
                'product_category': 'container',
                'max_usd_price': 8.99,
            },
            paths,
            {
                'screen_id': 'shop_page',
                'screenshot_path': '/tmp/lucky-family.png',
                'metadata_path': '/tmp/lucky-family.json',
            },
            {'screenshot_path': '/tmp/lucky-family.png', 'metadata_path': '/tmp/lucky-family.json'},
            {
                'screen_id': 'shop_page',
                'matched_candidate': {
                    'product_name': '幸运集装箱',
                    'relative_center': [610, 450],
                    'purchase_page_marker': '1/4',
                    'variant_family_entry_signal': True,
                    'variant_family': 'lucky_tier_container',
                    'inferred_target_variant': '幸运VI级',
                    'variant_family_reason': '1/4 page marker plus 幸运 keyword matches Lucky V/VI/VII/VIII variant family',
                },
                'candidates': [
                    {
                        'product_name': '幸运集装箱',
                        'relative_center': [610, 450],
                        'purchase_page_marker': '1/4',
                        'variant_family_entry_signal': True,
                        'variant_family': 'lucky_tier_container',
                        'inferred_target_variant': '幸运VI级',
                        'variant_family_reason': '1/4 page marker plus 幸运 keyword matches Lucky V/VI/VII/VIII variant family',
                    }
                ],
            },
            {'generated_actions': 1},
            commands_processed=1,
        )
    assert report['related_variant_entry_found'] is True
    assert report['related_variant_entry']['variant_family'] == 'lucky_tier_container'
    assert report['related_variant_entry']['purchase_page_marker'] == '1/4'
    assert report['related_variant_entry']['inferred_target_variant'] == '幸运VI级'
    assert '1/4-4/4 Lucky family card' in report['suggested_agent_decision']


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
            'screen_id': 'shop_page',
            'image_path': str(root / 'shop.png'),
            'window_rect': [0, 0, 1280, 900],
        }), encoding='utf-8')
        paths = {
            'purchase_plan': root / 'purchase_plan.json',
        }
        paths['purchase_plan'].write_text(json.dumps({
            'purchase_plan': {
                'ok': True,
                'screen_id': 'shop_page',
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
            {'post_action_capture': {'screen_id': 'shop_page', 'metadata_path': str(metadata_path)}},
            state,
    )
    assert command is None
    assert state['category_entry_product_handoff']['required_agent_command'] == 'select_product'
    assert state['category_entry_product_handoff']['current_category'] == 'container'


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
            'screen_id': 'shop_page',
            'image_path': str(image_path),
            'metadata_path': str(metadata_path),
            'window_rect': [0, 0, 1280, 900],
        }), encoding='utf-8')
        paths = {'purchase_plan': root / 'purchase_plan.json'}
        paths['purchase_plan'].write_text(json.dumps({
            'purchase_plan': {
                'ok': True,
                'screen_id': 'shop_page',
                'next_command': 'scroll_store',
                'reason': 'target not safely matched',
                'candidates': [],
            }
        }), encoding='utf-8')
        state: dict[str, Any] = {}
        command = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'screen_id': 'shop_page', 'metadata_path': str(metadata_path)}},
            state,
        )
    assert command is None
    assert state['categories_entered'] == []
    assert state['category_switch_handoff']['target_category'] == 'discount'
    assert state['category_switch_handoff']['target_category_label'] == '优惠'
    assert 'percent-tag icon' in state['category_switch_handoff']['category_rail_visual_guide']['visual_anchor']
    assert state['category_switch_handoff']['required_agent_command'] == 'continue_to_shop'
    assert 'fixed weak-vision category rail slots are disabled' in state['category_switch_handoff']['reason']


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
        for y in (190, 270, 350, 430, 510, 590):
            draw.ellipse([45, y, 90, y + 45], fill=(230, 232, 234))
        image.save(image_path)
        metadata_path = root / 'metadata.json'
        metadata_path.write_text(json.dumps({
            'screen_id': 'shop_page',
            'image_path': str(image_path),
            'metadata_path': str(metadata_path),
            'window_rect': [0, 0, 1200, 900],
        }), encoding='utf-8')
        paths = {'purchase_plan': root / 'purchase_plan.json'}
        paths['purchase_plan'].write_text(json.dumps({
            'purchase_plan': {
                'ok': True,
                'screen_id': 'shop_page',
                'next_command': 'scroll_store',
                'reason': 'target not safely matched',
                'candidates': [],
            }
        }), encoding='utf-8')
        state: dict[str, Any] = {}
        command = qqma_recharge_login_worker._build_autonomous_next_command(
            dispatch,
            paths,
            {'post_action_capture': {'screen_id': 'shop_page', 'metadata_path': str(metadata_path)}},
            state,
        )

    assert command is not None
    assert command['action'] == 'continue_to_shop'
    assert command['agent_decision']['target_category'] == 'gold'
    assert command['agent_decision']['relative_point'] == [66, 528]
    assert state['categories_entered'] == ['gold']
    assert 'category_switch_handoff' not in state


def test_login_worker_autonomous_gold_detail_clicks_buy_instead_of_reselecting_product():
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
            'screen_id': 'product_detail_page',
            'image_path': str(image_path),
            'metadata_path': str(metadata_path),
            'window_rect': [0, 0, 1298, 1007],
            'ocr_text': '6000金币 $16.99',
            'ocr_words': [
                {'text': '6000金币', 'left': 560, 'top': 135, 'width': 125, 'height': 32, 'confidence': 90},
                {'text': '$16.99', 'left': 1015, 'top': 805, 'width': 90, 'height': 30, 'confidence': 90},
            ],
        }), encoding='utf-8')
        paths = {'purchase_plan': root / 'purchase_plan.json'}
        paths['purchase_plan'].write_text(json.dumps({
            'purchase_plan': {
                'ok': True,
                'screen_id': 'product_detail_page',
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
            {'post_action_capture': {'screen_id': 'product_detail_page', 'metadata_path': str(metadata_path)}},
            {},
        )

    assert command is not None
    assert command['action'] == 'click_product_buy'
    assert command['agent_decision']['screen_id'] == 'product_detail_page'
    assert command['agent_decision']['relative_point'] == [1050, 870]
    assert command['agent_decision']['product_name'] == '6,000金币'
    assert command['agent_decision']['variant_label'] == '6,000金币'


def test_login_worker_clicks_gold_detail_after_verified_select_when_ocr_misses_title_and_price():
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
            'screen_id': 'product_detail_page',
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
                'screen_id': 'shop_page',
                'product_name': '250金币',
                'price_text': '$0.99',
                'relative_point': [784, 850],
            },
        }), encoding='utf-8')
        paths = {'purchase_plan': root / 'purchase_plan.json'}
        last_result = {
            'status': 'store_page_action_executed',
            'action': 'select_product',
            'archived_command_path': str(command_path),
            'store_action': {'executed': True},
            'post_action_capture': {'screen_id': 'product_detail_page', 'metadata_path': str(metadata_path)},
        }
        command = qqma_recharge_login_worker._build_autonomous_next_command(dispatch, paths, last_result, {})

    assert command is not None
    assert command['action'] == 'click_product_buy'
    assert command['agent_decision']['relative_point'] == [1061, 872]
    assert command['agent_decision']['product_name'] == '250金币'
    assert command['agent_decision']['price_text'] == '$0.99'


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
        def infer_screen_id(metadata):
            metadata['screen_id'] = 'product_detail_page'
            return metadata

        @staticmethod
        def visual_detail_out_of_stock_marker(_dispatch, metadata):
            return {
                'marker': 'out_of_stock_remaining_zero',
                'target_product_name': 'Škoda T 56',
                'expected_usd_price': '$8.99',
                'screen_id': 'product_detail_page',
                'screenshot_path': str(metadata.get('image_path') or ''),
                'evidence_text': '剩余 0',
            }

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        metadata_path = root / 'metadata.json'
        metadata_path.write_text(json.dumps({
            'screen_id': 'product_detail_page',
            'image_path': str(root / 'detail.png'),
            'metadata_path': str(metadata_path),
        }), encoding='utf-8')
        paths = {'purchase_plan': root / 'purchase_plan.json'}
        with Patch(qqma_recharge_login_worker, '_load_store_page_runner', lambda: FakeRunner), \
             Patch(qqma_recharge_login_worker, '_current_purchase_plan', lambda _dispatch, _metadata: {}):
            command = qqma_recharge_login_worker._build_autonomous_next_command(
                dispatch,
                paths,
                {'post_action_capture': {'screen_id': 'product_detail_page', 'metadata_path': str(metadata_path)}},
                {},
            )

    assert command is not None
    assert command['action'] == 'abort_with_report'
    assert command['terminal_status'] == qqma_recharge_login_worker.TERMINAL_OUT_OF_STOCK_STATUS
    assert command['report']['marker'] == 'out_of_stock_remaining_zero'


def test_login_worker_autonomous_scan_holds_category_switch_before_intervention():
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        raise AssertionError(f'PIL is required for this test: {exc}') from exc

    actions: list[str] = []
    dispatch = {
        'task_id': 'qqma-recharge-ARMTEST',
        'source_order_id': 'ARMTEST',
        'target_product_name': 'Titan JPanther II 集装箱 x1',
        'product_category': 'container',
        'ingame_shop_category_hint': 'discount',
        'max_usd_price': 2.99,
    }

    class FakeTime:
        def __init__(self, command_path: Path):
            self.value = 0.0
            self.command_path = command_path
            self.wrote_followup = False

        def monotonic(self):
            self.value += 0.1
            return self.value

        def sleep(self, seconds):
            if seconds > 0:
                self.value += float(seconds)
                if not self.wrote_followup:
                    self.command_path.write_text(json.dumps({
                        'schema_version': 'qqma_runner_command_v1',
                        'task_id': 'qqma-recharge-ARMTEST',
                        'source_order_id': 'ARMTEST',
                        'action': 'pause_for_master',
                        'reason': 'QQMA reviewed category-switch handoff',
                    }), encoding='utf-8')
                    self.wrote_followup = True

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        image_path = root / 'shop.png'
        image = Image.new('RGB', (1200, 900), (20, 24, 28))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 1200, 110], fill=(18, 22, 24))
        draw.rectangle([180, 95, 1190, 210], fill=(80, 88, 96))
        draw.rectangle([0, 110, 165, 900], fill=(68, 72, 72))
        for y in (190, 270, 350, 430, 510, 590):
            draw.ellipse([45, y, 90, y + 45], fill=(230, 232, 234))
        image.save(image_path)
        metadata_path = root / 'shop.json'
        metadata_path.write_text(json.dumps({
            'screen_id': 'unknown',
            'image_path': str(image_path),
            'metadata_path': str(metadata_path),
            'window_rect': [10, 20, 1200, 900],
        }), encoding='utf-8')

        paths = {
            'dispatch': root / 'dispatch.json',
            'command': root / 'command.json',
            'command_history': root / 'command_history',
            'event': root / 'event.json',
            'purchase_plan': root / 'purchase_plan.json',
            'intervention_report': root / 'intervention_report.json',
        }
        paths['purchase_plan'].write_text(json.dumps({
            'purchase_plan': {
                'ok': False,
                'screen_id': 'shop_page',
                'next_command': 'pause_for_master',
                'reason': 'target not yet matched',
                'blockers': ['no dual-signal product match'],
            },
            'metadata_path': str(metadata_path),
            'screenshot_path': str(image_path),
        }), encoding='utf-8')
        paths['command'].write_text(json.dumps({
            'schema_version': 'qqma_runner_command_v1',
            'task_id': 'qqma-recharge-ARMTEST',
            'source_order_id': 'ARMTEST',
            'action': 'continue_to_shop',
            'reason': 'post-login bootstrap',
            'agent_decision': {
                'screen_id': 'lobby_page',
                'relative_point': [1968, 112],
                'reason': 'shop cart visible',
            },
        }), encoding='utf-8')

        def fake_store_page_action(paths_arg, command_path):
            command = json.loads(Path(command_path).read_text(encoding='utf-8'))
            actions.append(str(command.get('action')))
            return type('Result', (), {
                'returncode': 0,
                'stdout': json.dumps({
                    'ok': True,
                    'action': command.get('action'),
                    'screen_id': 'shop_page',
                    'screenshot_path': str(image_path),
                    'metadata_path': str(metadata_path),
                    'executed': True,
                }),
                'stderr': '',
            })()

        def fake_capture(paths_arg):
            return type('Result', (), {
                'returncode': 0,
                'stdout': json.dumps({
                    'metadata_path': str(metadata_path),
                    'image_path': str(image_path),
                    'screen_id': 'shop_page',
                }),
                'stderr': '',
            })()

        with Patch(qqma_recharge_login_worker, '_run_windows_store_page_action', fake_store_page_action), \
             Patch(qqma_recharge_login_worker, '_run_windows_capture_current_page', fake_capture), \
             Patch(qqma_recharge_login_worker, 'POST_ACTION_CAPTURE_DELAY_SECONDS', 0), \
             Patch(qqma_recharge_login_worker, 'AUTONOMOUS_SCAN_MAX_ACTIONS', 2), \
             Patch(qqma_recharge_login_worker, 'AUTONOMOUS_SCROLLS_PER_CATEGORY', 1), \
             Patch(qqma_recharge_login_worker, '_write_terminal_intervention_report', lambda *args, **kwargs: None), \
             Patch(qqma_recharge_login_worker, 'time', FakeTime(paths['command'])):
            result = qqma_recharge_login_worker._wait_for_qqma_command(
                dispatch,
                paths,
                idle_intervention=True,
            )

        assert result['status'] == 'paused_for_master'
        assert actions == ['continue_to_shop', 'continue_to_shop']
        history = [json.loads(p.read_text(encoding='utf-8')) for p in sorted(paths['command_history'].glob('*.json'))]
        report = json.loads(paths['intervention_report'].read_text(encoding='utf-8'))
        assert report['commands_processed'] == 2
        assert report['candidate_report']['scan_summary']['categories_entered'] == ['discount']
        assert report['candidate_report']['scan_summary']['scrolls_by_category'] == {}
        generated = report['candidate_report']['scan_summary']['generated_command_history']
        assert [item['action'] for item in generated] == ['continue_to_shop']
        assert generated[0]['agent_decision']['target_category'] == 'discount'
        assert generated[0]['agent_decision']['relative_point'] == [66, 282]
        assert report['candidate_report']['category_entry_product_handoff']['required_agent_command'] == 'select_product'
        assert report['candidate_report']['category_switch_handoff'] == {}


def test_login_worker_normalizes_windows_unc_wsl_artifact_paths():
    path = qqma_recharge_login_worker._local_artifact_path(
        r'\\\\wsl.localhost\\Ubuntu-22.04\\home\\leon\\OpenClawWorkspaces\\QQAgent\\artifacts\\sample.png'
    )
    assert path == Path('/home/leon/OpenClawWorkspaces/QQAgent/artifacts/sample.png')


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
            group_products = assert_handled(route('13', user_id='534612161', scene='group', group_id='1072756612'), '【金币/金券】')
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
            assert_handled(route('1'), '4. 首单九折购买')
            payment = assert_handled(route('1'), '支付宝或微信收款码')
            assert '付款备注请填写登录账号' in payment, payment
            assert '订单号' not in payment.split('付款备注', 1)[1].split('\n', 1)[0], payment
            assert payment.count('MEDIA:') == 2, payment
            assert 'MEDIA:/tmp/alipay.jpg' in payment, payment
            assert 'MEDIA:/tmp/wechat.jpg' in payment, payment
            payment_qr = json.loads(arsenal_catalog.PAYMENT_QR_PATH.read_text(encoding='utf-8'))
            default_qr = payment_qr['payment_qr']['default']
            assert 'image_paths' in default_qr, default_qr
            assert 'image_path' not in default_qr, default_qr


def test_confirm_payment_notice_includes_recharge_queue_and_eta():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
            first = arsenal_orders.create_order('first-user', 'FirstUser', 'wotb_gold_8500', 0)
            single_queue = arsenal_orders.recharge_queue_estimate(first)
            assert single_queue['queue_user_count'] == 1, single_queue
            assert single_queue['estimated_minutes'] == 15, single_queue
            arsenal_orders.cancel_order(str(first.get('order_id') or ''), 'first-user', 'test queue reset')

            arsenal_orders.create_order('queue-a', 'QueueA', 'wotb_gold_8500', 0)
            arsenal_orders.create_order('queue-b', 'QueueB', 'wotb_gold_8500', 0)
            arsenal_orders.create_order('queue-a', 'QueueA', 'wotb_gold_8500', 0)

            current = arsenal_orders.create_order('current-user', 'CurrentUser', 'wotb_gold_8500', 0)
            payment = ironblood_arsenal._payment_reply(current)  # noqa: SLF001
            assert '当前排队用户：' not in payment, payment
            assert '预计用时：' not in payment, payment

            arsenal_orders.declare_paid(str(current.get('order_id') or ''), 'current-user')
            assert_handled(route(f"确认收款 {current.get('order_id')}", user_id='534612161', dry_run=False), '已确认收款')
            notice = calls['private'][0][1]
            assert '人工处理' not in notice, notice
            assert '当前排队用户：3人' in notice, notice
            assert '预计用时：约45分钟' in notice, notice


def test_master_confirm_complete_clears_credentials_and_deducts_merit():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, grant_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, grant_patch, send_patch:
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


def test_group_arsenal_keyword_in_instruction_does_not_consume_qqma_prompt():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        result = ironblood_arsenal.try_handle('私聊告诉图中的用户，氪金代充可以找你低价购买', {'scene': 'group', 'user_id': '10001', 'group_id': '111'})
        assert result is None
        assert not (arsenal_orders.SESSIONS_PATH.exists() and json.loads(arsenal_orders.SESSIONS_PATH.read_text(encoding='utf-8')).get('sessions'))


def test_group_arsenal_keyword_instruction_routes_to_qqma():
    calls: list[dict[str, Any]] = []
    patches = [
        Patch(router, 'has_access', lambda user_id: True),
        Patch(router, 'is_feature_enabled', lambda group_id, feature: False),
        Patch(router, 'check_rate_limit', lambda *args, **kwargs: True),
        Patch(router, 'get_recent', lambda *args, **kwargs: []),
        Patch(router, 'update_user_seen', lambda *args, **kwargs: None),
        Patch(router, 'append_group_memory', lambda *args, **kwargs: True),
        Patch(router, 'load_user_profile', lambda uid: {'user_id': str(uid), 'groups_seen': {}, 'consolidation': {}}),
        Patch(router, 'summarize_user_profile', lambda *args, **kwargs: ''),
        Patch(router, 'get_user_recent_context', lambda *args, **kwargs: {'path': '', 'entries': []}),
        Patch(router, 'get_group_recent_context', lambda *args, **kwargs: {'path': '', 'entries': []}),
        Patch(router, 'get_affinity_context', lambda *args, **kwargs: {'level': 'neutral'}),
        Patch(router, 'record_user_recent_context', lambda *args, **kwargs: None),
        Patch(router, '_handle_group_quota_for_qqma', lambda group_id, user_id, content, message_id, audit_events: (True, None, {'allowed': True})),
        Patch(router, 'generate_model_reply', lambda payload, timeout_seconds=20: calls.append(payload) or {'reply': 'NO_REPLY'}),
    ]
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '私聊告诉图中的用户，氪金代充可以找你低价购买',
            message_id='route-recharge-instruction', display_name='Leon',
            raw_text='@Alyx 私聊告诉图中的用户，氪金代充可以找你低价购买',
        )
    assert reply == 'NO_REPLY'
    assert len(calls) == 1
    assert calls[0]['task_type'] == 'chat'
    assert '氪金代充' in calls[0]['current_user_message']
    assert not any(e.get('event_type') == 'skill_route_handled' for e in events)


def test_group_explicit_arsenal_safety_commands_still_prompt_private_chat():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        assert_handled(ironblood_arsenal.try_handle('功勋充值', {'scene': 'group', 'user_id': '10001', 'group_id': '111'}), '只支持私聊')
        assert_handled(ironblood_arsenal.try_handle('确认收款 ARM123', {'scene': 'group', 'user_id': '10001', 'group_id': '111'}), '只支持私聊')
        assert ironblood_arsenal.try_handle('我要代充金币', {'scene': 'group', 'user_id': '10001', 'group_id': '111'}) is None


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
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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
                    'base_price_cny': 30,
                    'contents': ['7天订阅奖励', '金币 1,750', '银币 600,000'],
                    'status': 'available',
                    'order_enabled': True,
                    'purchase_limit_remaining': 1,
                },
                {
                    'sku': 'wotb_ingame_subscription_essential_bundle_cn',
                    'name': '必备礼包订阅',
                    'category': 'limited_bundle',
                    'base_price_cny': 50,
                    'standard_price_cny': 68,
                    'usd_price': 9.99,
                    'low_price_cost_cny': 45.75,
                    'low_price_recharge_price_cny': 50,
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
                    'base_price_cny': 124,
                    'standard_price_cny': 163,
                    'usd_price': 24.99,
                    'low_price_cost_cny': 114.45,
                    'low_price_recharge_price_cny': 124,
                    'contents': ['IX Kanonenjagdpanzer 105 坦克', '页岩炫彩涂装', '车位 x1'],
                    'status': 'available',
                    'order_enabled': True,
                    'purchase_limit_remaining': 1,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x1_cn',
                    'name': '占卜机 x1',
                    'category': 'container',
                    'base_price_cny': 12,
                    'standard_price_cny': 12,
                    'usd_price': 1.99,
                    'low_price_cost_cny': 9.11,
                    'low_price_recharge_price_cny': 12,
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
                    'base_price_cny': 24,
                    'standard_price_cny': 25,
                    'usd_price': 3.99,
                    'low_price_cost_cny': 18.27,
                    'low_price_recharge_price_cny': 24,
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
                    'base_price_cny': 50,
                    'standard_price_cny': 68,
                    'usd_price': 9.99,
                    'low_price_cost_cny': 45.75,
                    'low_price_recharge_price_cny': 50,
                    'contents': ['占卜机 x5'],
                    'image_paths': ['/tmp/fortune_machine_series.jpg'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x7_cn',
                    'name': '占卜机 x7',
                    'category': 'container',
                    'base_price_cny': 54,
                    'standard_price_cny': 73,
                    'usd_price': 10.99,
                    'low_price_cost_cny': 50.33,
                    'low_price_recharge_price_cny': 54,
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
                    'base_price_cny': 99,
                    'standard_price_cny': 128,
                    'usd_price': 19.99,
                    'low_price_cost_cny': 91.55,
                    'low_price_recharge_price_cny': 99,
                    'contents': ['占卜机 x10'],
                    'image_paths': ['/tmp/fortune_machine_series.jpg'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x20_cn',
                    'name': '占卜机 x20',
                    'category': 'container',
                    'base_price_cny': 178,
                    'standard_price_cny': 238,
                    'usd_price': 35.99,
                    'low_price_cost_cny': 164.83,
                    'low_price_recharge_price_cny': 178,
                    'contents': ['占卜机 x20'],
                    'image_paths': ['/tmp/fortune_machine_series.jpg'],
                    'status': 'available',
                    'order_enabled': True,
                },
                {
                    'sku': 'wotb_ingame_fortune_machine_x50_cn',
                    'name': '占卜机 x50',
                    'category': 'container',
                    'base_price_cny': 396,
                    'standard_price_cny': 518,
                    'usd_price': 79.99,
                    'low_price_cost_cny': 366.35,
                    'low_price_recharge_price_cny': 396,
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
        assert front.index('--战令/礼包--') < front.index('--金币/其他--'), front
        assert '1. 【进阶战令】¥38' in front, front
        assert '【必备礼包】' not in front, front
        assert 'Titan JPanther II 集装箱 系列' not in front, front
        assert '陌生人小队系列' not in front, front
        assert '--坦克/集装箱--' not in front, front
        assert '5. 【占卜机系列】' in front, front
        assert front.index('4. 【必备礼包订阅】¥50') < front.index('5. 【占卜机系列】') < front.index('--金币/其他--'), front
        assert '7. 【金币/金券】' in front, front
        assert '3. 【订阅资】¥30' in front, front
        assert '4. 【必备礼包订阅】¥50' in front, front
        assert '5天每日奖励；金币 3,750；活动代币 x25；黑色集装箱 x6；金色集装箱 x1；蓝色集装箱 x1' in front, front
        assert '商品收录标准：军火库优先录入金币:人民币比率≥50的礼包' in front, front

        gold = assert_handled(route('7'), '【金币/金券】')
        assert '250金币｜¥6' in gold, gold

        assert_handled(route('0'), '【铁血军火库｜精选商品】')
        gold = assert_handled(route('金币/金券'), '【金币/金券】')
        assert '250金币｜¥6' in gold, gold
        assert_handled(route('0'), '【铁血军火库｜精选商品】')
        fortune = assert_handled(route('5'), '【占卜机系列】')
        assert '1. 占卜机 x1｜¥12' in fortune, fortune
        assert '2. 占卜机 x3｜¥24' in fortune, fortune
        assert '3. 占卜机 x5｜¥50' in fortune, fortune
        assert '4. 占卜机 x7｜¥54' in fortune, fortune
        assert '5. 占卜机 x10｜¥99' in fortune, fortune
        assert '6. 占卜机 x20｜¥178' in fortune, fortune
        assert '7. 占卜机 x50｜¥396' in fortune, fortune
        selected = assert_handled(route('1'), '占卜机 x1')
        assert 'MEDIA:/tmp/fortune_machine_series.jpg' in selected, selected


def test_low_price_usd_cost_and_recharge_pricing_anchor():
    assert arsenal_catalog.LOW_PRICE_USD_COST_CNY_PER_100_USD == 498.0
    assert arsenal_catalog.LOW_PRICE_RECHARGE_LINEAR_USD_CEILING == 4.99
    assert arsenal_catalog.LOW_PRICE_RECHARGE_CNY_PER_0_99_USD == 6.0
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
    assert arsenal_catalog.low_price_cost_cny_from_usd(100) == 498.0
    assert arsenal_catalog.low_price_cost_cny_from_usd(0.99) == 4.93
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(5.5, 4.53, 0.99) == 6
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(9, 9.11, 1.99) == 12
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(18, 13.69, 2.99) == 18
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(25, 18.27, 3.99) == 24
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(30, 22.85, 4.99) == 30
    assert arsenal_catalog.low_price_cost_cny_from_usd(6.99) == 34.81
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(45, 34.81, 6.99) == 39
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(60, 44.77, 8.99) == 49
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(68, 49.75, 9.99) == 55
    assert arsenal_catalog.low_price_cost_cny_from_usd(10.99) == 54.73
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(73, 54.73, 10.99) == 59
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(98, 74.65, 14.99) == 81
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(113, 84.61, 16.99) == 91
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(128, 99.55, 19.99) == 108
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(163, 124.45, 24.99) == 134
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(198, 149.35, 29.99) == 161
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(238, 179.23, 35.99) == 194
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(518, 398.35, 79.99) == 430
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(283, 224.05, 44.99) == 242
    assert arsenal_catalog.recharge_price_cny_from_standard_and_cost(45, 45) == 45
    assert arsenal_catalog.low_price_cost_cny_from_usd(None) is None


def test_product_menu_shows_contents_and_gold_ticket_category():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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
        gold = assert_handled(route('7'), '金色票券 x3（可用于特殊抽奖/拍卖）｜待定')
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
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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


def test_catalog_stock_fields_do_not_block_order_creation():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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

        assert 'Škoda T 56' not in front, front
        assert 'Škoda T 56 坦克' not in front, front
        assert '内容：' not in front, front
        assert '星条旗小队' not in front, front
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
            assert_handled(route('1'), '4. 首单九折购买')
            back_to_products = assert_handled(route('0'), '金币/金券')
            assert '请选择商品分类' not in back_to_products, back_to_products

            assert_handled(route('1'), '4. 首单九折购买')
            assert_handled(route('3'), '想抵扣多少功勋')
            back_to_discount = assert_handled(route('0'), '4. 首单九折购买')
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
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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
    from qq_agent_service.app import router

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
            Patch(router, 'update_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', append_turn),
            Patch(router, 'get_help_reply', lambda *args, **kwargs: ('', '')),
            Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *args, **kwargs: False),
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
            assert '回复数字使用服务\n回复#返回当前主菜单\n回复88关闭聊天模式\n即将进入Alyx聊天模式❤️' in reply
            assert any(e.get('event_type') == 'private_main_menu_default' for e in events)
            assert any(e.get('event_type') == 'private_main_menu_default' and e.get('payload', {}).get('auto_qqma_chat') for e in events)
            assert any(e.get('event_type') == 'private_main_menu_proactive_qqma_dry_run' for e in events)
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
                assert_handled(route('1'), '已进入 Alyx 对话模式。\n可发送 我的好感度 查看关系进度。\n【回复 # 返回主菜单｜回复 88 关闭聊天模式】')
            reply2, events2 = router.handle_message('private', '10001', '', '继续聊天', message_id='m2', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '军团服务' not in reply2
            assert not any(e.get('event_type') == 'private_main_menu_default' for e in events2)
            assert any(e.get('event_type') == 'persistent_dispatch_dry_run_skipped' for e in events2)
            assert not any(e.get('event_type') == 'persistent_direct_dispatch' for e in events2)
            assert model_calls == []
            close_reply, close_events = router.handle_message('private', '10001', '', '88', message_id='m-close', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '已关闭 Alyx 对话模式' in close_reply, close_reply
            assert not ironblood_arsenal.is_passthrough_chat('10001')
            assert not any(e.get('event_type') == 'persistent_dispatch_dry_run_skipped' for e in close_events)
            reply3, events3 = router.handle_message('private', '10001', '', '继续聊天', message_id='m3', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '军团服务' in reply3
            assert any(e.get('event_type') == 'private_main_menu_default' for e in events3)
            assert len(model_calls) == 0


def test_private_arsenal_shop_front_normal_text_forwards_to_qqma():
    from qq_agent_service.app import router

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
            Patch(router, 'update_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', append_turn),
            Patch(router, 'get_help_reply', lambda *args, **kwargs: ('', '')),
            Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *args, **kwargs: False),
            Patch(router, 'generate_model_reply', generate_model_reply),
            Patch(router, 'charge_daily_qqma_access', charge_private),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            menu, _events1 = router.handle_message('private', '10001', '', '军火库', message_id='m-armory', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库】' in menu, menu
            front, _events2 = router.handle_message('private', '10001', '', '查看商品', message_id='m-shop-front', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '【铁血军火库｜精选商品】' in front, front

            reply, events = router.handle_message('private', '10001', '', '今天正常聊天不要打开商品列表', message_id='m-normal', debug_skip_rate_limit=True, dry_run=False, debug_sync=True)
            assert reply == 'QQMA收到普通消息', reply
            assert model_payloads, events
            assert model_payloads[0][0].get('current_user_message') == '今天正常聊天不要打开商品列表', model_payloads[0][0]
            assert not reply.startswith('【铁血军火库｜精选商品】')
            assert not any(e.get('event_type') == 'private_main_menu_default' for e in events), events
            assert ironblood_arsenal.is_passthrough_chat('10001')


def test_private_default_menu_submits_proactive_qqma_greeting():
    from qq_agent_service.app import router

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
            Patch(router, 'update_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', append_turn),
            Patch(router, 'get_help_reply', lambda *args, **kwargs: ('', '')),
            Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *args, **kwargs: False),
            Patch(router, 'generate_model_reply', generate_model_reply),
            Patch(router, 'send_private_reply', send_private_reply),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            reply, events = router.handle_message('private', '10001', '', '随便说点', message_id='m-proactive', debug_skip_rate_limit=True, dry_run=False)
            assert '军团服务' in reply
            assert payloads, events
            payload = payloads[0][0]
            assert payload.get('private_main_menu_auto_greeting', {}).get('enabled') is True, payload
            current_user_message = str(payload.get('current_user_message') or '')
            assert 'QQA主动对话提醒' in current_user_message, current_user_message
            assert current_user_message.count('QQA主动对话提醒') == 1, current_user_message
            assert '用户私聊原文：随便说点' in current_user_message, current_user_message
            assert sent and sent[0][0] == '10001', sent
            assert '我在这里喵' in sent[0][1], sent
            assert sent[0][2].get('source') == 'private_main_menu_proactive_qqma', sent
            assert any(e.get('event_type') == 'private_main_menu_proactive_qqma_sent' for e in events), events


def test_private_hash_menu_return_submits_proactive_qqma_greeting():
    from qq_agent_service.app import router
    from qq_agent_service.skills import ironblood_arsenal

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
            Patch(router, 'update_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', append_turn),
            Patch(router, 'get_help_reply', lambda *args, **kwargs: ('', '')),
            Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *args, **kwargs: False),
            Patch(router, 'generate_model_reply', generate_model_reply),
            Patch(router, 'send_private_reply', send_private_reply),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            reply, events = router.handle_message('private', '10001', '', '#', message_id='m-hash-menu', debug_skip_rate_limit=True, dry_run=False)
            assert '军团服务' in reply
            assert payloads, events
            payload = payloads[0][0]
            assert payload.get('private_main_menu_auto_greeting', {}).get('enabled') is True, payload
            current_user_message = str(payload.get('current_user_message') or '')
            assert 'QQA主动对话提醒' in current_user_message, current_user_message
            assert current_user_message.count('QQA主动对话提醒') == 1, current_user_message
            assert '用户私聊原文：#' in current_user_message, current_user_message
            assert sent and sent[0][0] == '10001', sent
            assert '我回来啦' in sent[0][1], sent
            assert sent[0][2].get('source') == 'private_main_menu_proactive_qqma', sent
            assert any(e.get('event_type') == 'private_main_menu_return_proactive_qqma_result' for e in events), events
            assert any(e.get('event_type') == 'private_main_menu_proactive_qqma_sent' for e in events), events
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
            return {'success': False, 'reason': 'napcat_api_failed'}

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
    from qq_agent_service.app import router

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
            Patch(router, 'update_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', lambda *args, **kwargs: None),
            Patch(router, 'get_help_reply', lambda *args, **kwargs: ('', '')),
            Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *args, **kwargs: False),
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
    from qq_agent_service.app import router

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
            Patch(router, 'update_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', lambda *args, **kwargs: None),
            Patch(router, 'get_help_reply', lambda *args, **kwargs: ('', '')),
            Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *args, **kwargs: False),
            Patch(router, 'charge_daily_qqma_access', charge),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
            reply, events = router.handle_message('private', '10001', '', '继续聊天', message_id='m-insufficient', debug_skip_rate_limit=True, debug_sync=True)
            assert '功勋余额不足喵' in reply, reply
            assert reply.count('发送[我的资产]查看余额') == 1, reply
            assert reply.count('回复#返回主菜单') == 1, reply
            assert any(e.get('event_type') == 'private_qqma_daily_access_charge_failed' for e in events)


def test_private_qqma_master_bypasses_daily_access_charge():
    from qq_agent_service.app import router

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
            Patch(router, 'update_user_seen', lambda *args, **kwargs: None),
            Patch(router, '_append_conversation_turn', lambda *args, **kwargs: None),
            Patch(router, 'get_help_reply', lambda *args, **kwargs: ('', '')),
            Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *args, **kwargs: False),
            Patch(router, 'is_system_master', lambda user_id: str(user_id or '') == '534612161'),
            Patch(router, 'charge_daily_qqma_access', charge),
            Patch(router, 'generate_model_reply', generate_model_reply),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8]:
            reply, events = router.handle_message('private', '534612161', '', '继续聊天', message_id='m-master', debug_skip_rate_limit=True, debug_sync=True)
            assert reply.startswith('主人免扣喵')
            assert charges == []
            assert payloads and not payloads[0].get('billing_note')
            assert any(e.get('event_type') == 'private_qqma_master_bypassed' for e in events)
            assert not any(e.get('event_type') in {'private_qqma_daily_access_charged', 'private_qqma_daily_access_reused'} for e in events)


def test_arsenal_auto_confirms_payment_and_dispatches_during_beijing_morning_window():
    calls: dict = {}
    submissions: list[dict] = []
    runners: list[dict] = []
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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
        runner_patch = Patch(
            qqma_recharge_runner,
            'start_login_runner',
            lambda dispatch, *, operator_user_id: runners.append({'dispatch': dict(dispatch), 'operator_user_id': operator_user_id}) or {
                'started': True,
                'pid': 24680,
            },
        )
        time_patch = Patch(
            ironblood_arsenal,
            'beijing_now',
            lambda: datetime(2026, 6, 29, 7, 30, tzinfo=ZoneInfo('Asia/Shanghai')),
        )
        with wallet_patch, deduct_patch, grant_patch, send_patch, submit_patch, runner_patch, time_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_auto_usd_test', 0)
            arsenal_orders.set_session('10001', {'step': 'payment', 'order_id': order['order_id']})
            assert_handled(route('1', dry_run=False), '请按两行发送登录账号和登录密码')

            reply = assert_handled(route('leon@example.com\nsecret-password', dry_run=False), '正在拉起游戏内购买')
            assert '正在拉起游戏内购买' in reply, reply
            assert '当前排队用户：1人' in reply, reply
            assert '预计用时：约15分钟' in reply, reply
            assert '自动执行窗口' not in reply, reply
            assert '已跳过 master 手动确认收款' not in reply, reply
            assert 'QQMA派发JSON' not in reply, reply
            assert 'QQMA主体执行会话' not in reply, reply
            assert 'runner工具宿主' not in reply, reply
            saved = arsenal_orders.get_order(order['order_id']) or {}
            assert saved['status'] == 'paid_confirmed'
            assert saved['paid_confirmed_at']
            assert saved['master_note'].endswith('北京时间 06:00-14:00 自动确认收款'), saved
            assert runners and runners[0]['operator_user_id'] == ironblood_arsenal.AUTO_PAYMENT_CONFIRM_OPERATOR
            assert submissions and submissions[0]['operator_user_id'] == ironblood_arsenal.AUTO_PAYMENT_CONFIRM_OPERATOR
            assert not calls.get('private'), calls


def test_arsenal_purchase_limit_display_is_static_and_not_order_scoped():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        arsenal_catalog.CATALOG_PATH.write_text(json.dumps({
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


if __name__ == '__main__':
    test_private_menu_and_full_order_flow()
    test_wotb_order_defaults_asia_and_server_menu_is_explicit_only()
    test_arsenal_entry_menu_includes_discount_policy_once()
    test_arsenal_payment_discount_cap_is_five_cny()
    test_first_order_discount_option_uses_campaign_completed_orders_and_not_merit_stackable()
    test_old_category_menu_is_removed_and_shortcuts_still_work()
    test_hot_category_and_blitz_time_resource_catalog_entries()
    test_merit_recharge_fixed_and_custom_orders_complete_to_merit_grant()
    test_master_notice_includes_next_order_commands()
    test_non_master_order_detail_does_not_show_master_commands()
    test_giftcard_market_is_master_only_and_not_main_menu()
    test_master_order_detail_includes_giftcard_cost_hint()
    test_giftcard_default_sources_are_microsoft_xbox_only()
    test_legacy_appstore_default_sources_migrate_to_microsoft_xbox()
    test_non_microsoft_xbox_custom_sources_are_ignored_not_overwritten()
    test_payment_reply_uses_configured_qr_image_paths()
    test_master_confirm_complete_clears_credentials_and_deducts_merit()
    test_master_confirm_generates_qqma_dispatch_json_for_usd_product()
    test_qqma_recharge_prompt_makes_qqma_controlled_runner_commander()
    test_qqma_runner_command_validation_blocks_payment_and_mismatched_order()
    test_login_worker_consumes_valid_pause_command_without_desktop_action()
    test_login_worker_consumes_store_command_with_agent_decision()
    test_login_worker_detects_shop_cart_point_from_current_window_size()
    test_login_worker_detects_fullscreen_shop_cart_badge_at_top_edge()
    test_login_worker_does_not_click_resource_plus_as_shop_cart()
    test_login_worker_skips_left_close_x_when_shop_cart_already_visible()
    test_login_worker_does_not_auto_click_post_login_top_left_close_x()
    test_login_worker_polls_until_shop_cart_visible_before_bootstrap()
    test_login_worker_bootstraps_gold_balance_plus_via_visible_shop_cart()
    test_login_worker_reports_post_login_not_ready_after_ready_poll_timeout()
    test_login_worker_stays_resident_after_each_action()
    test_login_worker_default_command_wait_is_resident_until_terminal()
    test_login_worker_stays_resident_after_autonomous_intervention_report()
    test_login_worker_reveals_payment_authorize_once_before_pausing()
    test_login_worker_detects_human_verification_page_and_builds_handoff()
    test_login_worker_human_verification_intervention_report_wakes_qqma()
    test_login_worker_resumes_same_process_after_intervention_command_arrives()
    test_login_worker_candidate_report_describes_lucky_variant_family_entry()
    test_login_worker_holds_lucky_container_scan_before_unrelated_categories()
    test_login_worker_holds_category_switch_for_agent_confirmed_coordinate()
    test_login_worker_autonomous_category_switches_stable_gold_rail_slot()
    test_login_worker_autonomous_gold_detail_clicks_buy_instead_of_reselecting_product()
    test_login_worker_clicks_gold_detail_after_verified_select_when_ocr_misses_title_and_price()
    test_login_worker_marks_remaining_zero_detail_as_terminal_out_of_stock()
    test_login_worker_autonomous_scan_holds_category_switch_before_intervention()
    test_login_worker_normalizes_windows_unc_wsl_artifact_paths()
    test_group_arsenal_keyword_in_instruction_does_not_consume_qqma_prompt()
    test_group_arsenal_keyword_instruction_routes_to_qqma()
    test_group_explicit_arsenal_safety_commands_still_prompt_private_chat()
    test_arsenal_category_menu_command_no_longer_opens_old_tabs()
    test_shop_front_menu_is_curated_and_series_expandable()
    test_low_price_usd_cost_and_recharge_pricing_anchor()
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
    test_private_default_menu_submits_proactive_qqma_greeting()
    test_private_hash_menu_return_submits_proactive_qqma_greeting()
    test_private_qa_menu_sends_creed_and_latest_chronicle_files()
    test_private_qa_file_failure_does_not_add_text_fallback_path()
    test_private_merit_menu_is_fixed_three_item_list()
    test_private_qqma_passthrough_uses_daily_free_access()
    test_private_qqma_insufficient_merit_reply_includes_menu_return_hint()
    test_private_qqma_master_bypasses_daily_access_charge()
    test_arsenal_auto_confirms_payment_and_dispatches_during_beijing_morning_window()
    test_arsenal_purchase_limit_display_is_static_and_not_order_scoped()
    print('ok')
