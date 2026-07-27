from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / "qq_agent_service"
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from qq_agent_service.app import arsenal_catalog, arsenal_catalog_sync


def _reset_paths(root: Path) -> None:
    arsenal_catalog.ARSENAL_DIR = root
    arsenal_catalog.SHOP_FRONT_PATH = root / "shop_front.json"
    arsenal_catalog.PAYMENT_QR_PATH = root / "payment_qr.json"


def test_weekly_scan_due_only_after_berlin_mwf_11() -> None:
    monday_before = datetime(2026, 7, 6, 10, 59, tzinfo=ZoneInfo("Europe/Berlin"))
    monday_after = datetime(2026, 7, 6, 11, 1, tzinfo=ZoneInfo("Europe/Berlin"))
    tuesday_after = datetime(2026, 7, 7, 11, 1, tzinfo=ZoneInfo("Europe/Berlin"))
    assert arsenal_catalog_sync.weekly_scan_due(monday_before, {"last_weekly_slot": ""}) is False
    assert arsenal_catalog_sync.weekly_scan_due(monday_after, {"last_weekly_slot": ""}) is True
    assert arsenal_catalog_sync.weekly_scan_due(tuesday_after, {"last_weekly_slot": ""}) is False
    assert arsenal_catalog_sync.weekly_scan_due(monday_after, {"last_weekly_slot": monday_after.replace(hour=11, minute=0, second=0, microsecond=0).isoformat()}) is False


def test_scan_candidates_path_is_canonical_single_file() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_paths(Path(d))
        assert arsenal_catalog_sync.scan_candidates_path() == Path(d) / "scan_candidates.json"
        assert arsenal_catalog_sync.scan_candidates_path().name == "scan_candidates.json"


def test_bundle_ratio_series_and_family_rules() -> None:
    series = arsenal_catalog_sync.ScanProduct(
        sku="series_x1",
        name="SPHT集装箱 x1",
        category="discount",
        category_label="优惠",
        usd_price=4.99,
        base_price_cny=26,
        image_path="",
        detail_screenshot_path="",
        detail_metadata_path="",
        contents=["SPHT集装箱 x1"],
        series_key="spht_container",
    )
    family = arsenal_catalog_sync.ScanProduct(
        sku="family_pass",
        name="进阶战令（Sierra Picada）",
        category="discount",
        category_label="优惠",
        usd_price=6.99,
        base_price_cny=36,
        image_path="",
        detail_screenshot_path="",
        detail_metadata_path="",
        contents=["Sierra Picada 进阶战令"],
        family_key="sierra_picada_battle_order",
    )
    bad_bundle = arsenal_catalog_sync.ScanProduct(
        sku="bad_bundle",
        name="普通礼包",
        category="hot",
        category_label="当红爆款",
        usd_price=9.99,
        base_price_cny=51,
        image_path="",
        detail_screenshot_path="",
        detail_metadata_path="",
        contents=["金币 2000", "银币 500000"],
    )
    good_bundle = arsenal_catalog_sync.ScanProduct(
        sku="good_bundle",
        name="金币礼包",
        category="hot",
        category_label="当红爆款",
        usd_price=9.99,
        base_price_cny=51,
        image_path="",
        detail_screenshot_path="",
        detail_metadata_path="",
        contents=["金币 3000", "银币 500000"],
    )
    assert arsenal_catalog_sync._should_include_candidate(series) == (True, "series:spht_container")
    assert arsenal_catalog_sync._should_include_candidate(family) == (True, "family:sierra_picada_battle_order")
    assert arsenal_catalog_sync._should_include_candidate(bad_bundle) == (False, "bundle_gold_ratio_le_50")
    assert arsenal_catalog_sync._should_include_candidate(good_bundle) == (True, "bundle_gold_ratio_gt_50")


def test_missing_detail_usd_price_is_not_selected() -> None:
    unresolved = arsenal_catalog_sync.ScanProduct(
        sku="pending_price",
        name="神秘礼包",
        category="hot",
        category_label="当红爆款",
        usd_price=0.0,
        base_price_cny=0,
        image_path="",
        detail_screenshot_path="",
        detail_metadata_path="",
        contents=["剩余 1"],
    )
    assert arsenal_catalog_sync._should_include_candidate(unresolved) == (False, "missing_detail_usd_price")


def test_notice_groups_cap_at_four_and_series_count_once() -> None:
    rows = [
        {"sku": "spht_x1", "name": "SPHT集装箱 x1", "series_key": "spht_container", "base_price_cny": 26, "image_paths": ["/tmp/spht.jpg"], "contents": ["SPHT x1"]},
        {"sku": "spht_x5", "name": "SPHT集装箱 x5", "series_key": "spht_container", "base_price_cny": 100, "image_paths": ["/tmp/spht.jpg"], "contents": ["SPHT x5"]},
        {"sku": "pass", "name": "进阶战令", "series_key": "", "base_price_cny": 36, "image_paths": ["/tmp/pass.jpg"], "contents": ["战令"]},
        {"sku": "tank", "name": "神车礼包", "series_key": "", "base_price_cny": 155, "image_paths": ["/tmp/tank.jpg"], "contents": ["坦克"]},
        {"sku": "box", "name": "占卜机 x10", "series_key": "fortune_machine", "base_price_cny": 100, "image_paths": ["/tmp/fortune.jpg"], "contents": ["占卜机 x10"]},
        {"sku": "other", "name": "第5条", "series_key": "", "base_price_cny": 50, "image_paths": ["/tmp/other.jpg"], "contents": ["额外"]},
    ]
    notices = arsenal_catalog_sync._notice_groups(rows)
    keys = [item["key"] for item in notices]
    assert "series:spht_container" in keys
    assert len(notices) == 4


def test_run_scan_and_update_silent_mode_skips_notice_sender(monkeypatch) -> None:
    calls: list[str] = []

    monkeypatch.setattr(arsenal_catalog_sync, "load_sync_state", lambda: {"version": 1, "last_weekly_slot": "", "sent_notice_keys": []})
    monkeypatch.setattr(arsenal_catalog_sync, "_build_scan_dispatch", lambda run_id: {"task_id": f"arsenal-sync-{run_id}", "source_order_id": f"ARSYNC{run_id}", "wotb_account": {"server": "asia"}})
    monkeypatch.setattr(arsenal_catalog_sync, "_runner_paths", lambda run_id: {"timing": Path("/tmp/timing.json")})
    monkeypatch.setattr(
        arsenal_catalog_sync,
        "run_recharge_login_dispatch",
        lambda dispatch, wait_launch_seconds=90, continue_local_first=False, launch_game_first_attempt=True: {
            "status": "login_runner_ready",
            "post_login_observation": {},
            "post_login_shop_bootstrap": {"result": {}},
            "post_login_target_category_bootstrap": {"result": {}},
        },
    )
    monkeypatch.setattr(arsenal_catalog_sync, "_metadata_from_login_dispatch_status", lambda status: {})
    monkeypatch.setattr(arsenal_catalog_sync, "_enriched_metadata", lambda metadata, target_product_name="": {"page_type": "shop_page"})
    monkeypatch.setattr(arsenal_catalog_sync, "_scan_category", lambda dispatch, paths, current, category, label, run_id: ([], current))
    monkeypatch.setattr(arsenal_catalog_sync, "_execute_local_first_runner_command", lambda dispatch, paths, command: {"status": "ok"})
    monkeypatch.setattr(arsenal_catalog_sync, "_merge_selected_products", lambda selected: {"catalog": {"products": []}, "new_notice_rows": [{"sku": "new", "name": "新品", "base_price_cny": 10, "contents": [], "image_paths": []}]})
    monkeypatch.setattr(arsenal_catalog_sync, "_rebuild_shop_front", lambda selected: [{"slot": 1, "sku": "foo"}])
    monkeypatch.setattr(arsenal_catalog, "sweep_expired_products", lambda force=False: {"expired_skus": []})
    monkeypatch.setattr(arsenal_catalog_sync, "_notice_groups", lambda rows: [{"key": "product:new", "text": "hello", "image_path": ""}])
    monkeypatch.setattr(arsenal_catalog_sync, "_send_new_product_notices", lambda notices, state: calls.append("sent") or [{"key": "product:new"}])
    monkeypatch.setattr(arsenal_catalog_sync, "save_sync_state", lambda state: None)
    monkeypatch.setattr(arsenal_catalog_sync, "_write_json", lambda path, data: None)
    monkeypatch.setattr(arsenal_catalog_sync, "scan_candidates_path", lambda: Path("/tmp/scan_candidates.json"))
    monkeypatch.setattr(arsenal_catalog_sync, "audit", lambda *args, **kwargs: None)

    result = arsenal_catalog_sync.run_scan_and_update(force=True, send_notices=False)
    assert result["submitted"] is True
    assert result["send_notices"] is False
    assert result["sent_notice_count"] == 0
    assert calls == []


def test_run_scan_and_update_continues_after_category_failure(monkeypatch) -> None:
    monkeypatch.setattr(arsenal_catalog_sync, "load_sync_state", lambda: {"version": 1, "last_weekly_slot": "", "sent_notice_keys": []})
    monkeypatch.setattr(arsenal_catalog_sync, "_build_scan_dispatch", lambda run_id: {"task_id": f"arsenal-sync-{run_id}", "source_order_id": f"ARMVAL{run_id}SKU000", "wotb_account": {"server": "asia"}})
    monkeypatch.setattr(arsenal_catalog_sync, "_runner_paths", lambda run_id: {"timing": Path("/tmp/timing.json")})
    monkeypatch.setattr(
        arsenal_catalog_sync,
        "run_recharge_login_dispatch",
        lambda dispatch, wait_launch_seconds=90, continue_local_first=False, launch_game_first_attempt=True: {
            "status": "login_runner_ready",
            "post_login_observation": {},
            "post_login_shop_bootstrap": {"result": {}},
            "post_login_target_category_bootstrap": {"result": {}},
        },
    )
    monkeypatch.setattr(arsenal_catalog_sync, "_metadata_from_login_dispatch_status", lambda status: {})
    monkeypatch.setattr(arsenal_catalog_sync, "_enriched_metadata", lambda metadata, target_product_name="": {"page_type": "shop_page"})

    def fake_scan(_dispatch, _paths, current, category, label, _run_id):
        if category == "push":
            raise RuntimeError("category point unavailable for push")
        return ([], current)

    monkeypatch.setattr(arsenal_catalog_sync, "_scan_category", fake_scan)
    monkeypatch.setattr(arsenal_catalog_sync, "_execute_local_first_runner_command", lambda dispatch, paths, command: {"status": "ok"})
    monkeypatch.setattr(arsenal_catalog_sync, "_merge_selected_products", lambda selected: {"catalog": {"products": []}, "new_notice_rows": []})
    monkeypatch.setattr(arsenal_catalog_sync, "_rebuild_shop_front", lambda selected: [])
    monkeypatch.setattr(arsenal_catalog, "sweep_expired_products", lambda force=False: {"expired_skus": []})
    monkeypatch.setattr(arsenal_catalog_sync, "_notice_groups", lambda rows: [])
    monkeypatch.setattr(arsenal_catalog_sync, "_send_new_product_notices", lambda notices, state: [])
    monkeypatch.setattr(arsenal_catalog_sync, "save_sync_state", lambda state: None)
    monkeypatch.setattr(arsenal_catalog_sync, "_write_json", lambda path, data: None)
    monkeypatch.setattr(arsenal_catalog_sync, "scan_candidates_path", lambda: Path("/tmp/scan_candidates.json"))
    monkeypatch.setattr(arsenal_catalog_sync, "audit", lambda *args, **kwargs: None)

    result = arsenal_catalog_sync.run_scan_and_update(force=True, send_notices=False)
    push_outcome = next(item for item in result["category_outcomes"] if item["category"] == "push")
    assert result["submitted"] is True
    assert push_outcome["status"] == "RuntimeError: category point unavailable for push"


def test_run_scan_and_update_preserves_existing_shop_front_when_selected_empty(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_paths(Path(d))
        arsenal_catalog.ensure_defaults()
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            "version": 1,
            "updated_at": "",
            "entries": [
                {"slot": 1, "type": "product", "sku": "keep_me", "show_contents": True},
                {"slot": 2, "type": "category_series", "series_key": "gold", "title": "金币/金券", "category": "gold"},
                {"slot": 3, "type": "merit_recharge", "title": "军团功勋充值"},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            "version": 1,
            "products": [
                {
                    "sku": "keep_me",
                    "name": "保留商品",
                    "category": "discount",
                    "base_price_cny": 10,
                    "contents": ["测试内容"],
                    "status": "available",
                    "order_enabled": True,
                },
            ],
        }, ensure_ascii=False), encoding="utf-8")

        monkeypatch.setattr(arsenal_catalog_sync, "load_sync_state", lambda: {"version": 1, "last_weekly_slot": "", "sent_notice_keys": []})
        monkeypatch.setattr(arsenal_catalog_sync, "_build_scan_dispatch", lambda run_id: {"task_id": f"arsenal-sync-{run_id}", "source_order_id": f"ARMVAL{run_id}SKU000", "wotb_account": {"server": "asia"}})
        monkeypatch.setattr(arsenal_catalog_sync, "_runner_paths", lambda run_id: {"timing": Path("/tmp/timing.json")})
        monkeypatch.setattr(
            arsenal_catalog_sync,
            "run_recharge_login_dispatch",
            lambda dispatch, wait_launch_seconds=90, continue_local_first=False, launch_game_first_attempt=True: {
                "status": "login_runner_ready",
                "post_login_observation": {},
                "post_login_shop_bootstrap": {"result": {}},
                "post_login_target_category_bootstrap": {"result": {}},
            },
        )
        monkeypatch.setattr(arsenal_catalog_sync, "_metadata_from_login_dispatch_status", lambda status: {})
        monkeypatch.setattr(arsenal_catalog_sync, "_enriched_metadata", lambda metadata, target_product_name="": {"page_type": "shop_page"})
        monkeypatch.setattr(arsenal_catalog_sync, "_scan_category", lambda dispatch, paths, current, category, label, run_id: ([], current))
        monkeypatch.setattr(arsenal_catalog_sync, "_execute_local_first_runner_command", lambda dispatch, paths, command: {"status": "ok"})
        monkeypatch.setattr(arsenal_catalog_sync, "_merge_selected_products", lambda selected: {"catalog": {"products": []}, "new_notice_rows": []})
        monkeypatch.setattr(arsenal_catalog, "sweep_expired_products", lambda force=False: {"expired_skus": []})
        monkeypatch.setattr(arsenal_catalog_sync, "_notice_groups", lambda rows: [])
        monkeypatch.setattr(arsenal_catalog_sync, "_send_new_product_notices", lambda notices, state: [])
        monkeypatch.setattr(arsenal_catalog_sync, "save_sync_state", lambda state: None)
        monkeypatch.setattr(arsenal_catalog_sync, "scan_candidates_path", lambda: Path("/tmp/scan_candidates.json"))
        monkeypatch.setattr(arsenal_catalog_sync, "audit", lambda *args, **kwargs: None)

        result = arsenal_catalog_sync.run_scan_and_update(force=True, send_notices=False)

        assert result["submitted"] is True
        assert result["selected_count"] == 0
        assert result["preserved_existing_front"] is True
        entries = arsenal_catalog.shop_front_entries()
        assert [entry.get("sku") or entry.get("series_key") or entry.get("type") for entry in entries] == [
            "keep_me",
            "gold",
            "merit_recharge",
        ]


def test_run_scan_and_update_only_appends_missing_front_entries(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_paths(Path(d))
        arsenal_catalog.ensure_defaults()
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            "version": 1,
            "updated_at": "",
            "entries": [
                {"slot": 1, "type": "product", "sku": "keep_me", "show_contents": True},
                {"slot": 2, "type": "category_series", "series_key": "gold", "title": "金币/金券", "category": "gold"},
                {"slot": 3, "type": "merit_recharge", "title": "军团功勋充值"},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        arsenal_catalog.SHOP_FRONT_PATH.write_text(json.dumps({
            "version": 1,
            "products": [
                {
                    "sku": "keep_me",
                    "name": "保留商品",
                    "category": "discount",
                    "base_price_cny": 10,
                    "contents": ["测试内容"],
                    "status": "available",
                    "order_enabled": True,
                },
            ],
        }, ensure_ascii=False), encoding="utf-8")

        selected = [
            arsenal_catalog_sync.ScanProduct(
                sku="new_pass",
                name="新战令",
                category="discount",
                category_label="优惠",
                usd_price=6.99,
                base_price_cny=36,
                image_path="",
                detail_screenshot_path="",
                detail_metadata_path="",
                contents=["新战令内容"],
                family_key="new_battle_pass",
                include_reason="family:new_pass",
                order_enabled=True,
            )
        ]

        monkeypatch.setattr(arsenal_catalog_sync, "load_sync_state", lambda: {"version": 1, "last_weekly_slot": "", "sent_notice_keys": []})
        monkeypatch.setattr(arsenal_catalog_sync, "_build_scan_dispatch", lambda run_id: {"task_id": f"arsenal-sync-{run_id}", "source_order_id": f"ARMVAL{run_id}SKU000", "wotb_account": {"server": "asia"}})
        monkeypatch.setattr(arsenal_catalog_sync, "_runner_paths", lambda run_id: {"timing": Path("/tmp/timing.json")})
        monkeypatch.setattr(
            arsenal_catalog_sync,
            "run_recharge_login_dispatch",
            lambda dispatch, wait_launch_seconds=90, continue_local_first=False, launch_game_first_attempt=True: {
                "status": "login_runner_ready",
                "post_login_observation": {},
                "post_login_shop_bootstrap": {"result": {}},
                "post_login_target_category_bootstrap": {"result": {}},
            },
        )
        monkeypatch.setattr(arsenal_catalog_sync, "_metadata_from_login_dispatch_status", lambda status: {})
        monkeypatch.setattr(arsenal_catalog_sync, "_enriched_metadata", lambda metadata, target_product_name="": {"page_type": "shop_page"})
        monkeypatch.setattr(arsenal_catalog_sync, "_scan_category", lambda dispatch, paths, current, category, label, run_id: (selected if category == "discount" else [], current))
        monkeypatch.setattr(arsenal_catalog_sync, "_execute_local_first_runner_command", lambda dispatch, paths, command: {"status": "ok"})
        monkeypatch.setattr(arsenal_catalog_sync, "_merge_selected_products", lambda selected: {"catalog": {"products": []}, "new_notice_rows": []})
        monkeypatch.setattr(arsenal_catalog, "sweep_expired_products", lambda force=False: {"expired_skus": []})
        monkeypatch.setattr(arsenal_catalog_sync, "_notice_groups", lambda rows: [])
        monkeypatch.setattr(arsenal_catalog_sync, "_send_new_product_notices", lambda notices, state: [])
        monkeypatch.setattr(arsenal_catalog_sync, "save_sync_state", lambda state: None)
        monkeypatch.setattr(arsenal_catalog_sync, "scan_candidates_path", lambda: Path("/tmp/scan_candidates.json"))
        monkeypatch.setattr(arsenal_catalog_sync, "audit", lambda *args, **kwargs: None)

        result = arsenal_catalog_sync.run_scan_and_update(force=True, send_notices=False)

        assert result["submitted"] is True
        assert result["selected_count"] == 1
        assert result["preserved_existing_front"] is False
        assert result["added_front_entries"] == 1
        entries = arsenal_catalog.shop_front_entries()
        assert [entry.get("sku") or entry.get("series_key") or entry.get("type") for entry in entries] == [
            "keep_me",
            "new_pass",
            "gold",
            "merit_recharge",
        ]


def test_detail_usd_price_prefers_detail_page_when_list_card_has_no_price() -> None:
    candidate = {"product_name": "SPHT集装箱", "usd_price": 0.0, "price_text": ""}
    detail_metadata = {
        "ocr_text": "SPHT集装箱 $30.75 剩余1 2026年7月31日 12:00",
        "products": [{"product_name": "SPHT集装箱", "price_text": "$30.75"}],
    }
    assert arsenal_catalog_sync._detail_usd_price(detail_metadata, candidate) == 30.75


def test_detail_eur_price_is_converted_to_usd_before_catalog_pricing() -> None:
    candidate = {"product_name": "欧服礼包", "usd_price": 0.0, "price_text": ""}
    detail_metadata = {
        "ocr_text": "欧服礼包 €23.99 剩余1 2026年7月31日 12:00",
        "products": [{"product_name": "欧服礼包", "price_text": "23.99 EUR"}],
    }
    assert arsenal_catalog_sync._detail_usd_price(detail_metadata, candidate) == 19.99
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(arsenal_catalog_sync._detail_usd_price(detail_metadata, candidate)) == 100


def test_detail_eur_conversion_uses_point_99_tier_when_fraction_above_half() -> None:
    candidate = {"product_name": "订阅礼包", "usd_price": 0.0, "price_text": ""}
    detail_metadata = {
        "ocr_text": "订阅礼包 €6.99 剩余1 2026年7月31日 12:00",
        "products": [{"product_name": "订阅礼包", "price_text": "6.99 EUR"}],
    }
    assert arsenal_catalog_sync._detail_usd_price(detail_metadata, candidate) == 5.99
    assert arsenal_catalog.fixed_recharge_price_cny_from_usd(arsenal_catalog_sync._detail_usd_price(detail_metadata, candidate)) == 32


def test_scan_category_does_not_treat_shop_page_as_detail_success(monkeypatch) -> None:
    dispatch = {"task_id": "arsenal-sync-test", "source_order_id": "ARMVALTESTSKU000"}
    paths = {"timing": Path("/tmp/timing.json")}
    metadata = {"page_type": "shop_page"}
    category_result = {"post_action_capture": {"page_type": "shop_page"}}
    select_result = {"post_action_capture": {"page_type": "shop_page"}}
    scroll_result = {"post_action_capture": {"page_type": "shop_page"}}
    calls = iter([category_result, select_result, scroll_result, scroll_result])
    seen_actions: list[str] = []

    monkeypatch.setattr(arsenal_catalog_sync, "_category_switch_command", lambda dispatch, metadata, category: {"action": "continue_to_shop"})
    monkeypatch.setattr(
        arsenal_catalog_sync,
        "_execute_local_first_runner_command",
        lambda dispatch, paths, command: seen_actions.append(str(command.get("action") or "")) or next(calls),
    )
    monkeypatch.setattr(
        arsenal_catalog_sync,
        "_enriched_metadata",
        lambda metadata, target_product_name="": metadata,
    )
    monkeypatch.setattr(
        arsenal_catalog_sync,
        "_visible_shop_candidates",
        lambda metadata, category, category_label: [
            {"product_name": "SPHT集装箱", "usd_price": 0.0, "price_text": "", "relative_point": [100, 200], "category": category, "category_label": category_label}
        ] if str(metadata.get("page_type") or "") == "shop_page" else [],
    )
    monkeypatch.setattr(arsenal_catalog_sync, "_top_content_other_category_visible", lambda metadata, category_label: False)
    monkeypatch.setattr(arsenal_catalog_sync, "_autonomous_scroll_command", lambda dispatch, current: {"action": "scroll_store"})

    rows, current = arsenal_catalog_sync._scan_category(dispatch, paths, metadata, "hot", "当红爆款", "run1")
    assert rows == []
    assert "return_to_shop" not in seen_actions
    assert current["page_type"] == "shop_page"


def test_visible_shop_candidates_keep_title_only_card_for_detail_capture() -> None:
    metadata = {
        "page_type": "shop_page",
        "products": [
            {
                "product_name": "SPHT集装箱",
                "price_text": "",
                "relative_center": [544, 821],
                "requires_detail_usd_verification": True,
                "source": "visual_ocr_shop_title_anchor",
            },
            {
                "product_name": "SPHT集装箱",
                "price_text": "$30.75",
                "relative_center": [544, 714],
                "source": "visual_ocr_shop_title_usd_card",
            },
            {
                "product_name": "周年庆任务战令",
                "price_text": "",
                "relative_center": [1189, 1248],
                "requires_detail_usd_verification": True,
                "source": "visual_ocr_shop_title_anchor",
            },
        ],
    }
    rows = arsenal_catalog_sync._visible_shop_candidates(metadata, "discount", "优惠")
    by_name = {row["product_name"]: row for row in rows}
    assert by_name["SPHT集装箱"]["usd_price"] == 30.75
    assert by_name["周年庆任务战令"]["usd_price"] == 0.0


def test_copy_detail_screenshot_ignores_blank_or_directory_paths(tmp_path: Path) -> None:
    blank = arsenal_catalog_sync._copy_detail_screenshot("run1", "discount", "SPHT集装箱", 30.75, "")
    directory = arsenal_catalog_sync._copy_detail_screenshot("run1", "discount", "SPHT集装箱", 30.75, str(tmp_path))
    assert blank == ""
    assert directory == ""


def test_rebuild_shop_front_reindexes_slots_with_series_entries() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        _reset_paths(root)
        arsenal_catalog.ensure_defaults()
        selected = [
            arsenal_catalog_sync.ScanProduct(
                sku="pass",
                name="进阶战令（Sierra Picada）",
                category="discount",
                category_label="优惠",
                usd_price=6.99,
                base_price_cny=36,
                image_path="",
                detail_screenshot_path="",
                detail_metadata_path="",
                contents=["战令"],
            ),
            arsenal_catalog_sync.ScanProduct(
                sku="spht_x1",
                name="SPHT集装箱 x1",
                category="discount",
                category_label="优惠",
                usd_price=4.99,
                base_price_cny=26,
                image_path="",
                detail_screenshot_path="",
                detail_metadata_path="",
                contents=["箱子"],
                series_key="spht_container",
            ),
            arsenal_catalog_sync.ScanProduct(
                sku="spht_x5",
                name="SPHT集装箱 x5",
                category="discount",
                category_label="优惠",
                usd_price=19.99,
                base_price_cny=100,
                image_path="",
                detail_screenshot_path="",
                detail_metadata_path="",
                contents=["箱子"],
                series_key="spht_container",
            ),
        ]
        entries = arsenal_catalog_sync._rebuild_shop_front(selected)
        assert [entry["slot"] for entry in entries] == list(range(1, len(entries) + 1))
        assert any(str(entry.get("series_key") or "") == "spht_container" for entry in entries)
        payload = json.loads(arsenal_catalog.SHOP_FRONT_PATH.read_text(encoding="utf-8"))
        assert len(payload["entries"]) == len(entries)
