"""Backend source categories own classification in storage and both renderers."""
import json

import pytest

from plugins.arsenal import runtime
from qq_agent_service.app import arsenal_catalog as catalog
from qq_agent_service.app import arsenal_catalog_update_recording as recording
from qq_agent_service.app import telegram_recharge_bot as telegram


@pytest.mark.parametrize('title', ['集装箱、金币和铁杯订阅', 'Brennos集装箱 x1', '坦克礼包'])
def test_reward_names_never_reclassify_the_source_category(title):
    assert recording._category_for_product('discount', title, ['坦克', '集装箱']) == 'discount'


def test_both_frontends_use_backend_categories_and_keep_gold(tmp_path, monkeypatch):
    path = tmp_path / 'shop_front.json'
    monkeypatch.setattr(catalog, 'SHOP_FRONT_PATH', path)
    monkeypatch.setattr(catalog, 'ensure_defaults', lambda: None)
    products = [
        {'sku': 'subscription', 'name': '集装箱、金币和铁杯订阅', 'category': 'discount',
         'frontend_category': 'container', 'usd_price': 7.99},
        {'sku': 'brennos_1', 'name': 'Brennos集装箱 x1', 'category': 'discount',
         'frontend_category': 'container', 'usd_price': 2.99},
        {'sku': 'brennos_3', 'name': 'Brennos集装箱 x3', 'category': 'discount',
         'frontend_category': 'container', 'usd_price': 7.99},
        {'sku': 'container', 'name': '普通集装箱', 'category': 'container', 'usd_price': 9.99},
    ] + [{'sku': f'gold_{i}', 'name': f'{i * 1000}金币', 'category': 'gold',
          'usd_price': i + 0.99} for i in range(1, 7)]
    for product in products:
        product.update(status='available', order_enabled=True)
    path.write_text(json.dumps({'products': products, 'entries': []}), encoding='utf-8')

    entries = catalog.shop_front_entries()
    menu = runtime._shop_front_menu()
    assert menu.index('--优惠--') < menu.index('--金币/金券--') < menu.index('--集装箱--')
    assert menu.index('Brennos集装箱系列') < menu.index('--金币/金券--')
    for retired in ('战令/礼包', '坦克/集装箱', '金币/其他'):
        assert f'--{retired}--' not in menu
    assert len(catalog.shop_front_series_products('gold')) == 6
    assert {p['sku'] for p in telegram._available_products_for_category('discount')} == {
        'subscription', 'brennos_1', 'brennos_3'}
    assert {p['sku'] for p in telegram._available_products_for_category('container')} == {'container'}
    assert len(telegram._available_products_for_category('gold')) == 6
    assert telegram.MAIN_CATEGORIES == catalog.CATEGORY_ORDER
    assert '分类：优惠' in telegram.render_product_detail('subscription')['text']
    saved = json.loads(path.read_text(encoding='utf-8'))
    assert {p['sku'] for p in saved['products']} == {p['sku'] for p in products}
    assert all('frontend_category' not in row for row in saved['products'] + saved['entries'])
    before = path.read_bytes()
    assert catalog._shop_front_needs_live_catalog_rebuild(entries) is False
    assert catalog.shop_front_entries() == entries
    assert path.read_bytes() == before
