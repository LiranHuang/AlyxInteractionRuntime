from __future__ import annotations

from qq_agent_service.app import telegram_recharge_bot as bot


def test_telegram_recharge_webhook_dry_run_route() -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    response = client.post(
        "/api/v1/webhooks/telegram/recharge?dry_run=1",
        json={
            "message": {
                "message_id": 1,
                "text": "/start",
                "chat": {"id": 123, "type": "private"},
                "from": {"id": 123},
            }
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["handled"] is True
    assert payload["method"] == "sendMessage"


def test_telegram_recharge_webhook_dispatches_through_declared_external_plugin() -> None:
    from fastapi.testclient import TestClient
    from app import main
    calls: list[tuple[str, object, object]] = []

    class Runtime:
        def dispatch_configured_external_webhook_legacy(self, webhook, body, query):
            calls.append((webhook, body, query))
            return {'decision': {'outcome': 'success', 'result': {'ok': True, 'handled': True, 'method': 'sendMessage', 'payload': {'chat_id': 123}}}}

    original = main.plugin_runtime
    try:
        main.plugin_runtime = lambda: Runtime()
        response = TestClient(main.app).post('/api/v1/webhooks/telegram/recharge?dry_run=1', json=['valid', 'nonmapping'])
        assert response.status_code == 200
        assert response.json()['payload'] == {'chat_id': 123}
        assert calls == [('telegram/recharge', ['valid', 'nonmapping'], {'dry_run': '1'})]
    finally:
        main.plugin_runtime = original
    source = (main.__file__ and __import__('pathlib').Path(main.__file__).read_text(encoding='utf-8')) or ''
    assert 'handle_telegram_update' not in source
    assert '_arsenal_telegram_recharge_update_decision' not in source
    assert 'arsenal.telegram_recharge_update.v1' not in source


def test_external_plugin_webhook_rejects_invalid_json_and_undeclared_route() -> None:
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    invalid = client.post('/api/v1/webhooks/telegram/recharge', content=b'{', headers={'content-type': 'application/json'})
    assert invalid.status_code == 400
    assert invalid.json()['detail'] == 'invalid_json'
    unknown = client.post('/api/v1/webhooks/not-declared/path', json={})
    assert unknown.status_code == 404
    assert unknown.json()['detail'] == 'external_webhook_not_found'


def test_external_plugin_webhook_rejects_malformed_plugin_receipt() -> None:
    from fastapi.testclient import TestClient
    from app import main

    class Runtime:
        def dispatch_configured_external_webhook_legacy(self, _webhook, _body, _query):
            return {'decision': {'outcome': 'bad'}}

    original = main.plugin_runtime
    try:
        main.plugin_runtime = lambda: Runtime()
        response = TestClient(main.app).post('/api/v1/webhooks/telegram/recharge', json={})
        assert response.status_code == 500
        assert response.json()['detail'] == 'external_plugin_webhook_failed'
    finally:
        main.plugin_runtime = original


def test_telegram_recharge_start_private_renders_menu() -> None:
    result = bot.handle_telegram_update(
        {
            "message": {
                "message_id": 1,
                "text": "/start",
                "chat": {"id": 123, "type": "private"},
                "from": {"id": 123},
            }
        },
        dry_run=True,
    )

    assert result["ok"] is True
    assert result["handled"] is True
    assert result["method"] == "sendMessage"
    payload = result["payload"]
    assert payload["chat_id"] == 123
    assert "铁血军火库" in payload["text"]
    buttons = payload["reply_markup"]["inline_keyboard"]
    assert any(button["callback_data"].startswith("ars:v1:cat:") for row in buttons for button in row)


def test_telegram_recharge_ignores_groups() -> None:
    result = bot.handle_telegram_update(
        {
            "message": {
                "message_id": 1,
                "text": "/start",
                "chat": {"id": -100, "type": "group"},
                "from": {"id": 123},
            }
        },
        dry_run=True,
    )

    assert result == {"ok": True, "handled": False, "reason": "non_private_chat"}


def test_telegram_recharge_category_callback_edits_message() -> None:
    result = bot.handle_telegram_update(
        {
            "callback_query": {
                "id": "cb-1",
                "data": "ars:v1:cat:gold:1",
                "message": {
                    "message_id": 9,
                    "chat": {"id": 123, "type": "private"},
                },
            }
        },
        dry_run=True,
    )

    assert result["ok"] is True
    assert result["handled"] is True
    assert result["method"] == "editMessageText"
    assert result["payload"]["chat_id"] == 123
    assert result["payload"]["message_id"] == 9
    assert "铁血军火库" in result["payload"]["text"]


def test_telegram_recharge_product_detail_has_buy_button() -> None:
    products = bot.arsenal_catalog.list_products()
    assert products
    sku = str(products[0]["sku"])

    rendered = bot.render_product_detail(sku)

    assert str(products[0]["name"]) in rendered["text"]
    buttons = rendered["reply_markup"]["inline_keyboard"]
    assert any(button["callback_data"] == f"ars:v1:buy:{sku}" for row in buttons for button in row)
