from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'qq_agent_service'
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from qq_agent_service.app import arsenal_catalog, arsenal_giftcard_market, arsenal_orders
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
    arsenal_giftcard_market.MARKET_PATH = root / 'giftcard_market.json'
    arsenal_giftcard_market.SOURCES_PATH = root / 'giftcard_sources.json'
    arsenal_giftcard_market.LOCK_PATH = root / 'giftcard_market.lock'
    arsenal_orders.ARSENAL_DIR = root
    arsenal_orders.ORDERS_PATH = root / 'orders.json'
    arsenal_orders.SESSIONS_PATH = root / 'user_sessions.json'
    arsenal_orders.AUDIT_PATH = root / 'audit.jsonl'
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


def install_test_wallet_and_notices(calls: dict):
    def wallet(user_id: str):
        return {'user_id': str(user_id), 'available': 80}

    def deduct(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'deduct'):
        calls.setdefault('deducts', []).append((str(user_id), int(amount), str(reason), str(operator_user_id or ''), tx_type))
        return wallet(user_id), {'tx_id': 'tx-test'}

    def send_private(user_id: str, text: str, **kwargs):
        calls.setdefault('private', []).append((str(user_id), str(text), dict(kwargs)))
        return {'success': True}

    return (
        Patch(arsenal_orders, 'get_wallet', wallet),
        Patch(arsenal_orders, 'deduct_merit', deduct),
        Patch(ironblood_arsenal, 'send_private_reply', send_private),
    )


def test_private_menu_and_full_order_flow():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, send_patch:
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('1'), '请选择商品分类')
            assert_handled(route('1'), '金币商品')
            assert_handled(route('1'), '最多可抵扣')
            payment = assert_handled(route('1'), '订单已创建')
            assert '应付：¥63' in payment, payment
            order = only_order()
            assert order['status'] == 'pending_pay'
            assert order['merit_used'] == 50

            assert_handled(route('1'), '请选择服务器')
            assert_handled(route('1'), '请发送游戏昵称')
            assert_handled(route('LeonYellow'), '请发送登录账号')
            assert_handled(route('leon@example.com'), '请发送登录密码')
            assert_handled(route('secret-password', dry_run=False), '账号信息已收到')

            order = only_order()
            assert order['status'] == 'credentials_submitted'
            raw = arsenal_orders.ORDERS_PATH.read_text(encoding='utf-8')
            assert 'secret-password' not in raw
            assert 'password_ciphertext' in raw
            assert calls['private'], calls
            assert 'secret-password' in calls['private'][0][1]


def test_master_notice_includes_next_order_commands():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, send_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_gold_8500', 0)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')
            arsenal_orders.set_account_field(oid, '10001', 'server', 'asia')
            arsenal_orders.set_account_field(oid, '10001', 'nickname', 'LeonYellow')
            arsenal_orders.set_account_field(oid, '10001', 'login_account', 'leon@example.com')
            arsenal_orders.set_session('10001', {'step': 'collect_password', 'order_id': oid})
            result = route('secret-password', dry_run=False)
            assert result.get('action') == 'arsenal_credentials_submitted'
            assert calls['private'], calls
            notice = calls['private'][0][1]
            assert 'master可用指令：' in notice, notice
            assert f'确认收款 {oid}' in notice, notice
            assert f'开始处理 {oid}' in notice, notice
            assert f'完成订单 {oid}' in notice, notice
            assert notice.count('master可用指令：') == 1, notice
            assert '完成订单 <订单号>' not in notice, notice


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
            group_safety = assert_handled(route('军火库', user_id='534612161', scene='group', group_id='1072756612'), '只支持私聊')
            assert group_safety.startswith('铁血军火库涉及付款'), group_safety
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
        wallet_patch, deduct_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, send_patch:
            assert_handled(route('军火库'), '铁血军火库')
            assert_handled(route('1'), '请选择商品分类')
            assert_handled(route('1'), '金币商品')
            assert_handled(route('1'), '最多可抵扣')
            payment = assert_handled(route('1'), '支付宝或微信收款码')
            assert payment.count('MEDIA:') == 2, payment
            assert 'MEDIA:/tmp/alipay.jpg' in payment, payment
            assert 'MEDIA:/tmp/wechat.jpg' in payment, payment
            payment_qr = json.loads(arsenal_catalog.PAYMENT_QR_PATH.read_text(encoding='utf-8'))
            default_qr = payment_qr['payment_qr']['default']
            assert 'image_paths' in default_qr, default_qr
            assert 'image_path' not in default_qr, default_qr


def test_master_confirm_complete_clears_credentials_and_deducts_merit():
    calls: dict = {}
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        wallet_patch, deduct_patch, send_patch = install_test_wallet_and_notices(calls)
        with wallet_patch, deduct_patch, send_patch:
            order = arsenal_orders.create_order('10001', 'LeonYellow', 'wotb_gold_8500', 50)
            oid = order['order_id']
            arsenal_orders.declare_paid(oid, '10001')
            arsenal_orders.set_account_field(oid, '10001', 'server', 'asia')
            arsenal_orders.set_account_field(oid, '10001', 'nickname', 'LeonYellow')
            arsenal_orders.set_account_field(oid, '10001', 'login_account', 'leon@example.com')
            arsenal_orders.set_account_field(oid, '10001', 'password', 'secret-password')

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


def test_group_intent_only_prompts_private_chat():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        result = ironblood_arsenal.try_handle('我要代充金币', {'scene': 'group', 'user_id': '10001', 'group_id': '111'})
        assert_handled(result, '只支持私聊')
        assert not (arsenal_orders.SESSIONS_PATH.exists() and json.loads(arsenal_orders.SESSIONS_PATH.read_text(encoding='utf-8')).get('sessions'))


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
            assert reply.startswith('你好呀！我是Alyx，你的军团助手~\n有什么需要帮助喵？\n\n')
            assert '\n\n【军团服务】\n' in reply
            assert '1. Alyx对话/养成\n2. WOTB战绩查询\n3. 猫猫士多店\n\n【军团小游戏】' in reply
            assert '\n\n【军团小游戏】\n' in reply
            assert '\n\n【军团QA】\n' in reply
            assert reply.count('【军团服务】') == 1
            assert reply.count('【军团小游戏】') == 1
            assert reply.count('【军团QA】') == 1
            assert '————————' not in reply
            assert '4. 铁血农场\n5. 牛牛决斗\n6. 末日生存' in reply
            assert '7. 军团信条\n8. 军团编年史\n9. 军团功勋系统\n\n回复数字使用服务' in reply
            assert '铁血军火库代充' not in reply
            assert 'Alyx基础功能' not in reply
            assert '回复数字使用服务\n回复#返回当前主菜单' in reply
            assert any(e.get('event_type') == 'private_main_menu_default' for e in events)

            assert_handled(route('2'), 'WOTB 查询')
            with Patch(ironblood_arsenal.merit_system, 'try_handle', lambda text, ctx=None: {'handled': True, 'reply': '猫猫士多店指令返回内容'}):
                assert_handled(route('3'), '猫猫士多店指令返回内容')
            assert_handled(route('4', user_id='20001'), '铁血农场')
            assert_handled(route('6'), '末日生存')
            assert_handled(route('军火库', user_id='20001'), '铁血军火库')
            assert_handled(route('9'), '【军团功勋说明】')
            assert_handled(route('#'), '军团服务')
            assert_handled(route('1'), '需要先绑定 WOTB 账号')
            with Patch(ironblood_arsenal, '_has_wotb_binding', lambda *args, **kwargs: True), \
                 Patch(ironblood_arsenal, '_has_merit_account', lambda *args, **kwargs: False):
                assert_handled(route('1'), '需要先有功勋账户')
            with Patch(ironblood_arsenal, '_has_wotb_binding', lambda *args, **kwargs: True), \
                 Patch(ironblood_arsenal, '_has_merit_account', lambda *args, **kwargs: True):
                assert_handled(route('1'), '已进入 Alyx 对话模式。\n可发送 我的好感度 查看关系进度。\n【回复 # 返回主菜单】')
            reply2, events2 = router.handle_message('private', '10001', '', '继续聊天', message_id='m2', debug_skip_rate_limit=True, dry_run=True, debug_sync=True)
            assert '军团服务' not in reply2
            assert not any(e.get('event_type') == 'private_main_menu_default' for e in events2)
            assert any(e.get('event_type') == 'persistent_dispatch_dry_run_skipped' for e in events2)
            assert not any(e.get('event_type') == 'persistent_direct_dispatch' for e in events2)
            assert model_calls == []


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
             Patch(ironblood_arsenal, 'send_private_file', send_doc):
            menu = assert_handled(route('7'), '【军团信条目录】')
            assert '1. 铁血信条 一 总篇' in menu, menu
            assert '2. 铁血信条 二 委员会决策' in menu, menu
            assert '铁血信条 总览' not in menu, menu
            assert '0. 返回主菜单' in menu, menu
            assert calls.get('docs') is None

            reply = assert_handled(route('1', dry_run=False), '已发送：铁血信条 一 总篇')
            assert reply.count('已发送') == 1, reply
            assert calls['docs'][0][0] == '10001'
            assert calls['docs'][0][1].name == '铁血信条_一_总篇.md'
            assert calls['docs'][0][2]['name'] == '铁血信条_一_总篇.md'

            assert_handled(route('#'), '军团服务')
            chronicle = assert_handled(route('8', dry_run=False), '已发送：铁血编年史 2015-2025版')
            assert '2015-2024版' not in chronicle, chronicle
            assert calls['docs'][1][1].name == '铁血编年史_2015-2025版.md'
            assert calls['docs'][1][2]['name'] == '铁血编年史_2015-2025版.md'


def test_private_merit_menu_is_fixed_three_item_list():
    with tempfile.TemporaryDirectory() as d:
        reset_paths(Path(d))
        reply = assert_handled(route('9'), '【军团功勋说明】')
        assert '1. 功勋是什么' in reply, reply
        assert '2. 功勋有什么用' in reply, reply
        assert '3. 如何获取功勋' in reply, reply
        assert '0. 返回主菜单' in reply, reply
        assert reply.count('【军团功勋说明】') == 1, reply
        assert_handled(route('1'), '【功勋是什么】')
        assert_handled(route('2'), '【功勋有什么用】')
        assert_handled(route('3'), '【如何获取功勋】')


def test_private_qqma_passthrough_charges_daily_access():
    from qq_agent_service.app import router

    charges = []
    payloads = []

    def charge(user_id, group_id, cost=1, quota_info=None):
        charges.append((str(user_id), str(group_id), int(cost), dict(quota_info or {})))
        return {
            'ok': True,
            'amount': 1,
            'wallet_available': 9,
            'tx_id': 'tx-chat',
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
            assert charges == [('10001', '', 1, {})]
            assert payloads and payloads[0].get('billing_note')
            assert any(e.get('event_type') == 'private_qqma_daily_access_charged' for e in events)


def test_private_qqma_master_bypasses_daily_access_charge():
    from qq_agent_service.app import router

    charges = []
    payloads = []

    def charge(user_id, group_id, cost=1, quota_info=None):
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


if __name__ == '__main__':
    test_private_menu_and_full_order_flow()
    test_master_notice_includes_next_order_commands()
    test_non_master_order_detail_does_not_show_master_commands()
    test_giftcard_market_is_master_only_and_not_main_menu()
    test_master_order_detail_includes_giftcard_cost_hint()
    test_giftcard_default_sources_are_microsoft_xbox_only()
    test_legacy_appstore_default_sources_migrate_to_microsoft_xbox()
    test_non_microsoft_xbox_custom_sources_are_ignored_not_overwritten()
    test_payment_reply_uses_configured_qr_image_paths()
    test_master_confirm_complete_clears_credentials_and_deducts_merit()
    test_group_intent_only_prompts_private_chat()
    test_private_default_menu_and_qqma_passthrough()
    test_private_qa_menu_sends_creed_and_latest_chronicle_files()
    test_private_merit_menu_is_fixed_three_item_list()
    test_private_qqma_passthrough_charges_daily_access()
    test_private_qqma_master_bypasses_daily_access_charge()
    print('ok')
